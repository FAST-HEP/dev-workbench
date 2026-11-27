"""Dev Workbench command line."""

import json
import sys
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated

import tomlkit
import typer
from tomlkit.items import Table

from .issues import draft_issue, link_task
from .planning import check_planning, create_task, show_roadmap
from .providers import discover
from .workspace import (
    checkout,
    checkout_path,
    existing_repositories,
    find_manifest,
    identity,
    overlaps,
    save_manifest,
    status,
    validate_inventory,
    validate_url,
)

app = typer.Typer(add_completion=False, help=__doc__, pretty_exceptions_show_locals=False)
issue_app = typer.Typer(help="Draft or inspect tracking issues", no_args_is_help=True)
task_app = typer.Typer(help="Manage local task notes", no_args_is_help=True)
planning_app = typer.Typer(help="Inspect local task and roadmap files", no_args_is_help=True)
roadmap_app = typer.Typer(help="Inspect the workspace roadmap", no_args_is_help=True)
app.add_typer(task_app, name="task")
app.add_typer(issue_app, name="issue")
app.add_typer(planning_app, name="planning")
app.add_typer(roadmap_app, name="roadmap")

JsonOutput = Annotated[bool, typer.Option("--json", help="Write a machine-readable result.")]


class Auth(StrEnum):
    CLI = "cli"
    PROMPT = "prompt"


def review(path, document, original, source_name, bulk, credentials):
    sources = [source for source in document.get("sources", [])
               if source.get("name", source["namespace"]) == source_name]
    if len(sources) != 1:
        raise ValueError("Select exactly one configured source by name or namespace.")
    source = sources[0]
    if source.get("clone_protocol", "ssh") not in ("ssh", "https"):
        raise ValueError("clone_protocol must be ssh or https.")
    try:
        discovered = discover(source, credentials)
    except Exception as error:
        raise ValueError(f"Discovery failed ({type(error).__name__}). No repositories were imported.") from None
    location = source.get("host", f"{source['provider']}.com")
    return review_candidates(path, document, original, discovered, source_name=source_name,
                             bulk_location=f"{location}/{source['namespace']}" if bulk else None)


def review_candidates(path, document, original, discovered, *, source_name=None, bulk_location=None):
    repositories = document.setdefault("repositories", tomlkit.aot())
    known = {identity(repo["url"]): repo for repo in repositories}
    by_path = {checkout_path(path.parent, repo["path"]).resolve(): repo for repo in repositories}
    paths = validate_inventory(path.parent, repositories)
    seen = {identity(url) for _, url in discovered}
    additions = []
    for name, url in sorted(discovered):
        validate_url(url)
        if source_name is not None and identity(url) in known:
            continue
        destination = checkout_path(path.parent, name)
        target = destination.resolve()
        existing = by_path.get(target)
        if existing is not None and identity(existing["url"]) == identity(url):
            continue
        if overlaps(target, paths):
            print(f"Conflict: {name} ({url})")
            continue
        candidate = {"path": name, "url": url}
        if source_name is not None:
            candidate["source"] = source_name
        state = status(path.parent, candidate)["state"]
        empty_submodule = (source_name is None and state == "occupied"
                           and destination.is_dir() and not any(destination.iterdir()))
        if state not in {"missing", "present"} and not empty_submodule:
            print(f"Conflict: {name} ({url})")
            continue
        additions.append(candidate)
        paths.add(target)
        known[identity(url)] = candidate
    if source_name is not None:
        for repo in repositories:
            if repo.get("source") == source_name and identity(repo["url"]) not in seen:
                print(f"Missing from discovery: {repo['path']}")
    for candidate in additions:
        print(f"Add: {candidate['path']} ({candidate['url']})")
    if not additions:
        return 0
    if not sys.stdin.isatty():
        raise ValueError("Import confirmation requires a terminal.")
    accepted = []
    if bulk_location is not None:
        if input(f"Add all {len(additions)} repositories from {bulk_location} "
                 f"to {path.name}? Checkouts happen separately. [y/N] ").strip().lower() == "y":
            accepted = additions
    else:
        for candidate in additions:
            while True:
                answer = input(f"Import {candidate['path']}? [y/N/s] ").strip().lower() or "n"
                if answer in {"y", "n", "s"}:
                    break
            if answer == "s":
                break
            if answer == "y":
                accepted.append(candidate)
    if accepted:
        for candidate in accepted:
            repositories.append(candidate)
        save_manifest(path, document, original)
    return 0


def load_workspace():
    path = find_manifest(Path.cwd())
    original = path.read_text(encoding="utf-8")
    return path, tomlkit.parse(original), original


@contextmanager
def command_errors(*, json_errors=False):
    try:
        yield
    except (ValueError, OSError, KeyError, EOFError) as error:
        if json_errors:
            print(json.dumps({"error": str(error)}))
        else:
            print(f"dev-workbench: {error}", file=sys.stderr)
        raise typer.Exit(1) from error


def report_inventory(action, json_output):
    with command_errors():
        path, document, _ = load_workspace()
        repositories = document.get("repositories", [])
        validate_inventory(path.parent, repositories)
        reports = [action(path.parent, repository) for repository in repositories]
        if json_output:
            print(json.dumps(reports, indent=2))
        else:
            for report in reports:
                print(f"{report['path']}: {report['state']}")
        allowed = {"present", "missing"} if action is status else {"present"}
        if any(report["state"] not in allowed for report in reports):
            raise typer.Exit(1)


@app.command("status")
def status_command(json_output: JsonOutput = False):
    """Report the state of accepted checkouts."""
    report_inventory(status, json_output)


@app.command("checkout")
def checkout_command(json_output: JsonOutput = False):
    """Clone missing repositories and report existing checkouts."""
    report_inventory(checkout, json_output)


@app.command("discover")
def discover_command(
    source: str,
    bulk: Annotated[bool, typer.Option("--all")] = False,
    token_file: Annotated[Path | None, typer.Option("--token-file")] = None,
    auth: Annotated[Auth | None, typer.Option("--auth")] = None,
):
    """Discover and review repositories from a configured source."""
    if token_file is not None and auth is not None:
        typer.echo("Error: --token-file and --auth are mutually exclusive.", err=True)
        raise typer.Exit(2)
    credentials = SimpleNamespace(token_file=token_file, auth=auth)
    with command_errors():
        path, document, original = load_workspace()
        review(path, document, original, source, bulk, credentials)


@app.command("import-existing")
def import_existing_command():
    """Review local checkouts and declared submodules."""
    with command_errors():
        path, document, original = load_workspace()
        review_candidates(path, document, original, existing_repositories(path.parent))


@planning_app.command("check")
def planning_check(json_output: JsonOutput = False):
    """Validate the local task index and optional roadmap."""
    with command_errors():
        path = find_manifest(Path.cwd())
        report = check_planning(path.parent)
        if json_output:
            print(json.dumps(report, indent=2))
        elif report["diagnostics"]:
            for diagnostic in report["diagnostics"]:
                print(f"{diagnostic['path']}: {diagnostic['message']}")
        elif report["index_present"] or report["roadmap_present"]:
            print("Local planning files passed validation.")
        else:
            print("No local task index or roadmap found.")
        if report["diagnostics"]:
            raise typer.Exit(1)


@roadmap_app.command("show")
def roadmap_show(json_output: JsonOutput = False):
    """Show dependency order and ready work from the local roadmap."""
    with command_errors(json_errors=json_output):
        report = show_roadmap(find_manifest(Path.cwd()).parent)
        if json_output:
            print(json.dumps(report, indent=2))
        elif report["diagnostics"]:
            for diagnostic in report["diagnostics"]:
                print(f"{diagnostic['path']}: {diagnostic['message']}", file=sys.stderr)
        elif not report["roadmap_present"]:
            print("No local roadmap found.")
        else:
            print(f"Ready: {', '.join(report['ready']) or 'none'}")
            for item in report["items"]:
                state = item["status"]
                if item["ready"]:
                    state += ", ready"
                elif item["blocked_by"]:
                    state += f", waiting for {', '.join(item['blocked_by'])}"
                label = item["id"]
                if item["title"] != label:
                    label += f": {item['title']}"
                print(f"{label} [{state}]")
        if report["diagnostics"]:
            raise typer.Exit(1)


@task_app.command("new")
def task_new(
    title: str,
    repo: Annotated[str | None, typer.Option(help="Owning repository's path in the workspace inventory.")] = None,
    json_output: JsonOutput = False,
):
    """Create a local seed and index entry."""
    with command_errors(json_errors=json_output):
        path, document, _ = load_workspace()
        if repo is not None:
            repositories = document.get("repositories", [])
            if not any(repository["path"] == repo for repository in repositories):
                raise ValueError(f"Repository path is outside the accepted inventory: {repo}")
        task_config = document.get("task")
        if task_config is not None and not isinstance(task_config, Table):
            raise ValueError("Expected a [task] table in .dev-workbench.toml.")
        template_path = task_config.get("seed_template") if task_config is not None else None
        if template_path is not None and not isinstance(template_path, str):
            raise ValueError("task.seed_template must be a workspace-relative path.")
        result = create_task(path.parent, title, repo, template_path)
        if json_output:
            print(json.dumps(result, indent=2))
        else:
            print(f"Created {result['note']} and updated {result['index']}.")


@issue_app.command("draft")
def issue_draft(task_id: str, json_output: JsonOutput = False):
    """Render a reviewable issue draft from an indexed task note."""
    with command_errors(json_errors=json_output):
        root = find_manifest(Path.cwd()).parent
        result = draft_issue(root, task_id)
        if json_output:
            print(json.dumps(result, indent=2))
        else:
            print(f"# {result['title']}")
            if result["body"]:
                print(f"\n{result['body']}")


@task_app.command("link")
def task_link(task_id: str, issue_url: str, json_output: JsonOutput = False):
    """Record an existing issue in a task note and its index entry."""
    with command_errors(json_errors=json_output):
        root = find_manifest(Path.cwd()).parent
        result = link_task(root, task_id, issue_url)
        if json_output:
            print(json.dumps(result, indent=2))
        elif result["changed"]:
            print(f"Linked {task_id} to {result['issue_url']} in {result['note']} and {result['index']}.")
        else:
            print(f"{task_id} is already linked to {result['issue_url']}.")


def main(argv=None):
    try:
        app(args=argv, prog_name="dev-workbench")
    except SystemExit as error:
        return error.code
    return 0


if __name__ == "__main__":
    sys.exit(main())

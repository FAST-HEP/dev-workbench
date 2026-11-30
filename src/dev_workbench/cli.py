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
from rich import box
from rich.console import Console
from rich.table import Table as RichTable
from rich.text import Text
from tomlkit.items import Table

from .imports import ask, review_import
from .issues import draft_issue, link_task
from .planning import check_planning, create_task, list_tasks, show_roadmap
from .policy import ChangeSize, resolve_policy
from .providers import discover
from .workspace import (
    checkout,
    existing_repositories,
    status,
    validate_inventory,
)
from .worktrees import add_worktree, list_worktrees, resolve_workspace

app = typer.Typer(add_completion=False, help=__doc__, pretty_exceptions_show_locals=False)
issue_app = typer.Typer(help="Draft or inspect tracking issues", no_args_is_help=True)
task_app = typer.Typer(help="Manage local task notes", no_args_is_help=True)
planning_app = typer.Typer(help="Inspect local task and roadmap files", no_args_is_help=True)
roadmap_app = typer.Typer(help="Inspect the workspace roadmap", no_args_is_help=True)
policy_app = typer.Typer(help="Inspect workspace permissions", no_args_is_help=True)
worktree_app = typer.Typer(help="Create and inspect local worktrees", no_args_is_help=True)
app.add_typer(task_app, name="task")
app.add_typer(issue_app, name="issue")
app.add_typer(planning_app, name="planning")
app.add_typer(roadmap_app, name="roadmap")
app.add_typer(policy_app, name="policy")
app.add_typer(worktree_app, name="worktree")

JsonOutput = Annotated[bool, typer.Option("--json", help="Write a machine-readable result.")]
Preview = Annotated[bool, typer.Option("--preview", help="Show candidates without updating the inventory.")]


class Auth(StrEnum):
    CLI = "cli"
    PROMPT = "prompt"


def review(root, path, document, original, source_name, bulk, credentials, *, preview, json_output):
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
    review_import(root, path, document, original, discovered, source_name=source_name,
                  bulk_location=f"{location}/{source['namespace']}" if bulk else None,
                  preview=preview, json_output=json_output)


def load_workspace():
    root, path = resolve_workspace(Path.cwd())
    original = path.read_text(encoding="utf-8")
    return root, path, tomlkit.parse(original), original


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
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        repositories = document.get("repositories", [])
        validate_inventory(root, repositories)
        if action is checkout:
            can_checkout = resolve_policy(document).actions["checkout"]
            reports = [checkout(root, repository, allowed=can_checkout) for repository in repositories]
        else:
            reports = [status(root, repository) for repository in repositories]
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
    preview: Preview = False,
    json_output: JsonOutput = False,
):
    """Discover and review repositories from a configured source."""
    if token_file is not None and auth is not None:
        message = "--token-file and --auth are mutually exclusive."
        if json_output:
            print(json.dumps({"error": message}))
        else:
            typer.echo(f"Error: {message}", err=True)
        raise typer.Exit(2)
    credentials = SimpleNamespace(token_file=token_file, auth=auth,
                                  prompt=lambda message: ask(message, json_output),
                                  output=sys.stderr if json_output else sys.stdout)
    with command_errors(json_errors=json_output):
        root, path, document, original = load_workspace()
        if not preview:
            resolve_policy(document).require("inventory.import")
        review(root, path, document, original, source, bulk, credentials, preview=preview, json_output=json_output)


@app.command("import-existing")
def import_existing_command(preview: Preview = False, json_output: JsonOutput = False):
    """Review local checkouts and declared submodules."""
    with command_errors(json_errors=json_output):
        root, path, document, original = load_workspace()
        if not preview:
            resolve_policy(document).require("inventory.import")
        review_import(root, path, document, original, existing_repositories(root),
                      preview=preview, json_output=json_output)


@planning_app.command("check")
def planning_check(json_output: JsonOutput = False):
    """Validate the local task index and optional roadmap."""
    with command_errors(json_errors=json_output):
        root, _ = resolve_workspace(Path.cwd())
        report = check_planning(root)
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
        root, _ = resolve_workspace(Path.cwd())
        report = show_roadmap(root)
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


@task_app.command("list")
def task_list(json_output: JsonOutput = False):
    """List tasks from the workspace's local index."""
    with command_errors(json_errors=json_output):
        root, _ = resolve_workspace(Path.cwd())
        tasks = list_tasks(root)
        if json_output:
            print(json.dumps(tasks, indent=2))
        elif not tasks:
            print("No tasks in the local index.")
        else:
            table = RichTable(box=box.HORIZONTALS, show_edge=False, show_lines=True, border_style="dim")
            table.add_column("Task", overflow="fold", max_width=60)
            table.add_column("Status", style="cyan", max_width=24)
            show_tracking = any(task["tracked_in"] for task in tasks)
            if show_tracking:
                table.add_column("Tracked in", overflow="fold", max_width=32)
            for task in tasks:
                title = Text(task["title"])
                if task["id"] and task["id"] != task["title"]:
                    title.append(f"\nID: {task['id']}", style="dim")
                cells = [title, Text(task["status"] or "—")]
                if show_tracking:
                    cells.append(Text(task["tracked_in"] or ""))
                table.add_row(*cells)
            Console().print(table)


@task_app.command("new")
def task_new(
    title: str,
    repo: Annotated[str | None, typer.Option(help="Owning repository's path in the workspace inventory.")] = None,
    json_output: JsonOutput = False,
):
    """Create a local seed and index entry."""
    with command_errors(json_errors=json_output):
        root, path, document, _ = load_workspace()
        resolve_policy(document).require("task.new")
        if repo is not None:
            repositories = document.get("repositories", [])
            if not any(repository["path"] == repo for repository in repositories):
                raise ValueError(f"Repository path is outside the accepted inventory: {repo}")
        task_config = document.get("task")
        if task_config is not None and not isinstance(task_config, Table):
            raise ValueError(f"Expected a [task] table in {path.relative_to(root)}.")
        template_path = task_config.get("seed_template") if task_config is not None else None
        if template_path is not None and not isinstance(template_path, str):
            raise ValueError("task.seed_template must be a workspace-relative path.")
        result = create_task(root, title, repo, template_path)
        if json_output:
            print(json.dumps(result, indent=2))
        else:
            print(f"Created {result['note']} and updated {result['index']}.")


@issue_app.command("draft")
def issue_draft(task_id: str, json_output: JsonOutput = False):
    """Render a reviewable issue draft from an indexed task note."""
    with command_errors(json_errors=json_output):
        root, _ = resolve_workspace(Path.cwd())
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
        root, _, document, _ = load_workspace()
        resolve_policy(document).require("task.link")
        result = link_task(root, task_id, issue_url)
        if json_output:
            print(json.dumps(result, indent=2))
        elif result["changed"]:
            print(f"Linked {task_id} to {result['issue_url']} in {result['note']} and {result['index']}.")
        else:
            print(f"{task_id} is already linked to {result['issue_url']}.")


@policy_app.command("show")
def policy_show(
    change_size: Annotated[ChangeSize | None, typer.Option("--change-size")] = None,
    json_output: JsonOutput = False,
):
    """Show effective workspace permissions and worktree requirements."""
    with command_errors(json_errors=json_output):
        _, _, document, _ = load_workspace()
        report = resolve_policy(document).report(change_size)
        if json_output:
            print(json.dumps(report, indent=2))
            return
        print(f"Policy: {report['preset']}")
        for action, allowed in report["actions"].items():
            print(f"  {action}: {'allowed' if allowed else 'denied'}")
        print(f"  git.push: {report['push']}")
        required = "required" if report["worktree_required"] else "optional"
        print(f"Worktree: {required} for {report['change_size']} changes ({report['worktree_mode']})")
        print(f"Worktree directory: {report['worktree_dir']}")


@worktree_app.command("add")
def worktree_add(
    branch: str,
    repo: Annotated[str, typer.Option("--repo", help="Inventory path, or . for the workspace repository.")],
    base: Annotated[str, typer.Option("--base", help="Local branch, tag, or commit.")] = "HEAD",
    name: Annotated[str | None, typer.Option("--name", help="Override the derived directory name.")] = None,
    preview: Annotated[bool, typer.Option("--preview", help="Show the plan without changing files or refs.")] = False,
    json_output: JsonOutput = False,
):
    """Create a new branch and worktree in the workspace."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        report = add_worktree(root, document, repo, branch, base, name, preview=preview)
        if json_output:
            print(json.dumps(report, indent=2))
        else:
            print(f"{report['state']}: {report['repository']} / {report['branch']} from {report['base']} at {report['path']}")
            for conflict in report["conflicts"]:
                print(f"  {conflict}")
            if "error" in report:
                print(report["error"], file=sys.stderr)
                if "git_exit_code" in report:
                    print(f"Git exit code: {report['git_exit_code']}", file=sys.stderr)
                print(f"Branch exists: {report['branch_exists']}. Worktree exists: {report['worktree_exists']}.")
                print(f"Destination exists: {report['path_exists']}.")
        if not preview and report["state"] != "created":
            raise typer.Exit(1)


@worktree_app.command("list")
def worktree_list(json_output: JsonOutput = False):
    """List registered worktrees and their local state."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        entries = list_worktrees(root, document)
        if json_output:
            print(json.dumps(entries, indent=2))
        elif not entries:
            print("No registered worktrees.")
        else:
            for entry in entries:
                branch = "branch present" if entry["branch_exists"] else "branch absent"
                worktree = "checkout present" if entry["worktree_exists"] else "checkout absent"
                print(f"{entry['path']}: {entry['state']} ({entry['repository']} / {entry['branch']}, {branch}, {worktree})")


def main(argv=None):
    prog_name = "dev" if Path(sys.argv[0]).stem == "dev" else "dev-workbench"
    try:
        app(args=argv, prog_name=prog_name)
    except SystemExit as error:
        return error.code
    return 0


if __name__ == "__main__":
    sys.exit(main())

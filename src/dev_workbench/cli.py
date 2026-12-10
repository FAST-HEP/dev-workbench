"""Dev Workbench command line."""

import json
import sys
from contextlib import contextmanager
from datetime import date
from enum import StrEnum
from functools import partial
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

from .imports import review_import
from .issues import draft_issue, link_task
from .planning import (
    TASK_STATES,
    TaskSort,
    check_planning,
    create_task,
    edit_task,
    list_tasks,
    regenerate_index,
    show_roadmap,
)
from .planning_migration import migrate_planning
from .policy import ChangeSize, resolve_policy
from .prompts import ask
from .providers import discover
from .quality import QualityCheck, quality_lines, run_quality
from .repository_index import index_lines, index_repository
from .task_completion import complete_task, completion_failed
from .task_git import add_task_worktree, remove_worktree, worktree_file_lines
from .task_purge import purge_task
from .work_log import (
    append_entry,
    compact_line,
    compact_logs,
    day_entries,
    log_directory,
    markdown_report,
    parse_day,
    recent_entries,
    utc_now,
)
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
planning_app = typer.Typer(help="Manage local task and roadmap files", no_args_is_help=True)
roadmap_app = typer.Typer(help="Inspect the workspace roadmap", no_args_is_help=True)
policy_app = typer.Typer(help="Inspect workspace permissions", no_args_is_help=True)
worktree_app = typer.Typer(help="Manage local worktrees", no_args_is_help=True)
log_app = typer.Typer(help="Record and read workspace checkpoints", no_args_is_help=True)
app.add_typer(task_app, name="task")
app.add_typer(issue_app, name="issue")
app.add_typer(planning_app, name="planning")
app.add_typer(roadmap_app, name="roadmap")
app.add_typer(policy_app, name="policy")
app.add_typer(worktree_app, name="worktree")
app.add_typer(log_app, name="log")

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
    except ModuleNotFoundError as error:
        if error.name in {"github", "gitlab"}:
            raise ValueError(f"Install fasthep-dev-workbench[{error.name}] to use this discovery method.") from None
        raise ValueError("Discovery failed (ModuleNotFoundError). No repositories were imported.") from None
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


def confirm_prompt(message: str) -> str:
    return ask(message, True, keys="yn", default="n")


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


def checkout_status_line(report: dict) -> str:
    summary = f"{report['path']}: {report['state']}"
    details = report.get("git")
    if details is None:
        return summary

    if details["head_state"] == "detached":
        head = "detached HEAD"
    else:
        head = f"branch {details['branch']}"
    if details["head"]:
        head += f" at {details['head'][:12]}"
    else:
        head += " (unborn HEAD)"

    tracked = details["tracked_changes"]
    untracked = details["untracked_files"]
    changes = f"{tracked} tracked, {untracked} untracked"
    upstream = details["upstream"]
    if details["sync"] == "available":
        sync = f"{upstream}: ahead {details['ahead']}, behind {details['behind']}"
    elif details["sync"] == "no-upstream":
        sync = "no upstream"
    elif upstream:
        sync = f"{upstream}: comparison unavailable"
    else:
        sync = "upstream comparison unavailable"
    return f"{summary} | {head} | {changes} | {sync}"


def report_inventory(action, json_output):
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        repositories = document.get("repositories", [])
        validate_inventory(root, repositories)
        if action is checkout:
            can_checkout = resolve_policy(document).actions["checkout"]
            reports = [checkout(root, repository, allowed=can_checkout) for repository in repositories]
        else:
            reports = [status(root, repository, details=True) for repository in repositories]
        if json_output:
            print(json.dumps(reports, indent=2))
        else:
            for report in reports:
                print(checkout_status_line(report))
        allowed = {"present", "missing"} if action is status else {"present"}
        if any(report["state"] not in allowed for report in reports):
            raise typer.Exit(1)


@app.command("status")
def status_command(json_output: JsonOutput = False):
    """Report checkout state, local Git changes, and upstream comparison."""
    report_inventory(status, json_output)


@app.command("checkout")
def checkout_command(json_output: JsonOutput = False):
    """Clone missing repositories and report existing checkouts."""
    report_inventory(checkout, json_output)


@app.command("index")
def index_command(json_output: JsonOutput = False):
    """List declared package metadata and Pixi tasks in accepted checkouts."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        repositories = document.get("repositories", [])
        validate_inventory(root, repositories)
        reports = [index_repository(root, repository) for repository in repositories]
        if json_output:
            print(json.dumps(reports, indent=2))
        elif reports:
            for report in reports:
                print("\n".join(index_lines(report)))
        else:
            print("No accepted repositories.")
        if any(report["state"] not in {"present", "missing"} or report["diagnostics"] for report in reports):
            raise typer.Exit(1)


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
                                  prompt=partial(ask, json_output=json_output),
                                  menu_prompt=partial(ask, json_output=json_output, keys="123"),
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


def accepted_repository_paths(document) -> set[str]:
    return {repository["path"] for repository in document.get("repositories", [])}


def affected_repository_paths(values: list[str], document) -> list[str]:
    accepted = accepted_repository_paths(document)
    for path in values:
        if path not in accepted:
            raise ValueError(f"Repository path is outside the accepted inventory: {path}")
    return list(dict.fromkeys(values))


def print_migration(report: dict, *, err: bool = False) -> None:
    typer.echo(f"Planning migration: {report['state'].replace('_', ' ')}", err=err)
    for task in report["tasks"]:
        review = [field for field in ("id", "state", "tracking") if task[f"{field}_review"]]
        detail = f" (review {', '.join(review)})" if review else ""
        status = task.get("status_detail")
        state = task["state"]
        summary = f"{status} → {state}" if status else state
        typer.echo(f"  {task['id']}: {task['title']} [{summary}]{detail}", err=err)
        if task["normalized_priority"]:
            typer.echo("    Priority: normal → medium", err=err)
        if task["index_references"] or task["note_references"]:
            index = ", ".join(task["index_references"]) or "none"
            note = ", ".join(task["note_references"]) or "none"
            typer.echo(f"    Issues from index: {index}. From note: {note}.", err=err)
    for link in report["links"]:
        target = link["task"] or f"keep source (choices: {', '.join(link['candidates'])})"
        review_note = " (review manual status)" if link["manual_status_review"] else ""
        typer.echo(f"  {link['node']} source {link['source']} → {target}{review_note}", err=err)
    for node in report["priorities"]:
        typer.echo(f"  {node} priority: normal → medium", err=err)
    if report["state"] != "up_to_date":
        for node, previous in report["before"]["statuses"].items():
            current = report["after"]["statuses"].get(node)
            if current is not None and current != previous:
                typer.echo(f"  {node} status: {previous} → {current}", err=err)
        before = ", ".join(report["before"]["ready"]) or "none"
        after = ", ".join(report["after"]["ready"]) or "none"
        typer.echo(f"Ready before: {before}. Ready after: {after}.", err=err)
    for update in report["tracking_updates"]:
        previous = ", ".join(update["before"]) or "none"
        current = ", ".join(update["after"]) or "none"
        typer.echo(f"  {update['note']} tracking marker: {previous} → {current}", err=err)
    for diagnostic in report["diagnostics"] + report["after"]["diagnostics"]:
        typer.echo(f"  {diagnostic['path']}: {diagnostic['message']}", err=err)
    if report["projection_error"]:
        typer.echo(report["projection_error"], err=err)
    if report["files"]:
        typer.echo(f"Index or note updates: {', '.join(report['files'])}", err=err)


@planning_app.command("migrate")
def planning_migrate(
    preview: Annotated[bool, typer.Option("--preview", help="Show the migration without writing files.")] = False,
    json_output: JsonOutput = False,
):
    """Review migration to YAML or finish a previously interrupted migration."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        if not preview:
            resolve_policy(document).require("planning.migrate")
        report = migrate_planning(root, preview=preview, show=lambda report: print_migration(report, err=True),
                                  prompt=partial(ask, json_output=True), confirm=confirm_prompt)
        if json_output:
            print(json.dumps(report, indent=2))
        else:
            print_migration(report)


@planning_app.command("render-index")
def planning_render_index(json_output: JsonOutput = False):
    """Regenerate the local Markdown index from task records in YAML."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        resolve_policy(document).require("planning.render-index")
        result = regenerate_index(root)
        if json_output:
            print(json.dumps(result, indent=2))
        else:
            verb = "Regenerated" if result["changed"] else "Already current:"
            print(f"{verb} {result['index']}.")


@planning_app.command("check")
def planning_check(json_output: JsonOutput = False):
    """Validate local task records, their index and the roadmap."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        report = check_planning(root, accepted_repository_paths(document))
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
def task_list(
    order: Annotated[TaskSort | None, typer.Option("--sort", help="Sort YAML tasks. Default: oldest.")] = None,
    affected_repo: Annotated[str | None, typer.Option("--affected-repo", help="Filter by affected repository path.")] = None,
    done: Annotated[bool, typer.Option("--done", help="Show completed tasks, including archives.")] = False,
    seed: Annotated[bool, typer.Option("--seed", help="Show open tasks still labelled Seed.")] = False,
    all_tasks: Annotated[bool, typer.Option("--all", help="Show all lifecycle states.")] = False,
    state: Annotated[list[str] | None, typer.Option("--state", help="Select open, in_progress, or done. Repeat to combine.")] = None,
    json_output: JsonOutput = False,
):
    """List unfinished tasks by default or select a lifecycle filter."""
    with command_errors(json_errors=json_output):
        root, _ = resolve_workspace(Path.cwd())
        if sum((done, seed, all_tasks, bool(state))) > 1:
            raise ValueError("Use one of --done, --seed, --all, or repeatable --state.")
        if state and any(value not in TASK_STATES for value in state):
            raise ValueError("--state accepts open, in_progress, or done.")
        states = tuple(state) if state else None
        if done:
            states = ("done",)
        elif seed:
            states = ("open",)
        elif all_tasks:
            states = TASK_STATES
        tasks = list_tasks(root, order, affected_repo, states=states, seed_only=seed)
        if json_output:
            print(json.dumps(tasks, indent=2))
        elif not tasks:
            print("No tasks found.")
        else:
            table = RichTable(box=box.HORIZONTALS, show_edge=False, show_lines=True, border_style="dim")
            table.add_column("Task", overflow="fold", max_width=60)
            table.add_column("Status", style="cyan", max_width=24)
            show_tracking = any(task["tracked_in"] for task in tasks)
            show_repos = any(task.get("affected_repos") for task in tasks)
            if show_tracking:
                table.add_column("Tracked in", overflow="fold", max_width=32)
            if show_repos:
                table.add_column("Affected repositories", overflow="fold", max_width=32)
            if order in (TaskSort.PRIORITY, TaskSort.MILESTONE, TaskSort.SIZE):
                table.add_column(order.value.capitalize(), overflow="fold")
            for task in tasks:
                title = Text(task["title"])
                if task["id"] and task["id"] != task["title"]:
                    title.append(f"\nID: {task['id']}", style="dim")
                cells = [title, Text(task["status"] or "—")]
                if show_tracking:
                    cells.append(Text(task["tracked_in"] or ""))
                if show_repos:
                    cells.append(Text(", ".join(task.get("affected_repos", []))))
                if order == TaskSort.PRIORITY:
                    cells.append(Text(task.get("priority") or ""))
                elif order == TaskSort.MILESTONE:
                    cells.append(Text(task.get("milestone") or ""))
                elif order == TaskSort.SIZE:
                    cells.append(Text(task.get("size") or ""))
                table.add_row(*cells)
            Console().print(table)


@task_app.command("new")
def task_new(
    title: str,
    repo: Annotated[str | None, typer.Option(help="Owning repository's path in the workspace inventory.")] = None,
    affected_repo: Annotated[list[str] | None, typer.Option("--affected-repo", help="Affected inventory path.")] = None,
    json_output: JsonOutput = False,
):
    """Create a local task and its seed note."""
    with command_errors(json_errors=json_output):
        root, path, document, _ = load_workspace()
        resolve_policy(document).require("task.new")
        if repo is not None and repo not in accepted_repository_paths(document):
            raise ValueError(f"Repository path is outside the accepted inventory: {repo}")
        affected = affected_repository_paths(affected_repo or [], document)
        task_config = document.get("task")
        if task_config is not None and not isinstance(task_config, Table):
            raise ValueError(f"Expected a [task] table in {path.relative_to(root)}.")
        template_path = task_config.get("seed_template") if task_config is not None else None
        if template_path is not None and not isinstance(template_path, str):
            raise ValueError("task.seed_template must be a workspace-relative path.")
        result = create_task(root, title, repo, template_path, affected)
        if json_output:
            print(json.dumps(result, indent=2))
        else:
            print(f"Created {result['note']} and updated {result['index']}.")


class TaskEditField(StrEnum):
    STATUS_DETAIL = "status-detail"
    PRIORITY = "priority"
    MILESTONE = "milestone"
    SIZE = "size"
    AFFECTED_REPOS = "affected-repos"


@task_app.command("edit")
def task_edit(
    task_id: str,
    state: Annotated[str | None, typer.Option(help="Lifecycle state: open, in_progress, or done.")] = None,
    status_detail: Annotated[str | None, typer.Option(help="Display wording for the current state.")] = None,
    priority: Annotated[str | None, typer.Option(help="Task priority: high, medium, or low.")] = None,
    milestone: Annotated[str | None, typer.Option(help="Workspace-defined milestone.")] = None,
    size: Annotated[str | None, typer.Option(help="Task size: S, M, L, or XL.")] = None,
    affected_repo: Annotated[list[str] | None, typer.Option("--affected-repo", help="Replace affected inventory paths.")] = None,
    clear: Annotated[list[TaskEditField] | None, typer.Option("--clear", help="Clear an optional field.")] = None,
    json_output: JsonOutput = False,
):
    """Update task state and metadata in YAML."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        resolve_policy(document).require("task.edit")
        changes: dict = {field: value for field, value in {
            "state": state, "status_detail": status_detail, "priority": priority, "milestone": milestone, "size": size,
        }.items() if value is not None}
        if affected_repo:
            changes["affected_repos"] = affected_repository_paths(affected_repo, document)
        for field in dict.fromkeys(clear or []):
            key = field.value.replace("-", "_")
            if key in changes:
                raise ValueError(f"Choose either a new value or --clear {field.value}.")
            changes[key] = None
        if not changes:
            raise ValueError("Supply at least one task change.")
        result = edit_task(root, task_id, changes)
        if json_output:
            print(json.dumps(result, indent=2))
        else:
            print(f"Updated {task_id} [{result['status']}].")


@issue_app.command("draft")
def issue_draft(task_id: str, json_output: JsonOutput = False):
    """Render a reviewable issue draft from a task note."""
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
    """Record an existing issue on a task and its note when present."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        resolve_policy(document).require("task.link")
        result = link_task(root, task_id, issue_url)
        if json_output:
            print(json.dumps(result, indent=2))
        elif result["changed"]:
            print(f"Linked {task_id} to {result['issue_url']}.")
        else:
            print(f"{task_id} is already linked to {result['issue_url']}.")


@task_app.command("done")
def task_done(
    task_id: str,
    preview: Annotated[bool, typer.Option("--preview", help="Show archive and cleanup actions without changing state.")] = False,
    token_file: Annotated[Path | None, typer.Option("--token-file", help="Read this credential after issue confirmation.")] = None,
    auth: Annotated[Auth | None, typer.Option("--auth", help="Select a credential after issue confirmation.")] = None,
    json_output: JsonOutput = False,
):
    """Archive a task and review optional local Git and issue cleanup."""
    with command_errors(json_errors=json_output):
        if token_file is not None and auth is not None:
            raise ValueError("--token-file and --auth are mutually exclusive.")
        root, _, document, _ = load_workspace()
        credentials = SimpleNamespace(token_file=token_file, auth=auth, output=sys.stderr,
                                      prompt=partial(ask, json_output=True),
                                      menu_prompt=partial(ask, json_output=True, keys="123"))
        report = complete_task(root, document, task_id, preview=preview, interactive=sys.stdin.isatty(),
                               prompt=confirm_prompt, credentials=credentials)
        if json_output:
            print(json.dumps(report, indent=2))
        else:
            archive = report["archive"]
            archive_state = archive["state"].replace("_", " ")
            print(f"Archive {task_id} [{archive_state}]")
            if archive.get("source"):
                print(f"  {archive['source']} → {archive['destination']}")
            if archive.get("reason"):
                print(f"  {archive['reason']}")
            for entry in report["cleanup"]:
                label = entry.get("issue", entry.get("path", ""))
                state = entry["state"].replace("_", " ")
                print(f"{entry['action']} {label} [{state}]")
                if entry.get("integration_ref"):
                    integration = entry.get("integration_commit") or "unavailable"
                    print(f"  {entry['integration_ref']} at {integration}, branch tip {entry.get('branch_commit')}")
                if entry.get("reason"):
                    print(f"  {entry['reason']}")
                if entry.get("files"):
                    print("\n".join(worktree_file_lines(entry["files"])))
        if completion_failed(report):
            raise typer.Exit(1)


def print_task_removal(report: dict, *, discard: bool, err: bool = False) -> None:
    operation = "Discard" if discard else "Purge"
    state = report["state"]
    typer.echo(f"{operation} {report['id']} [{state}]", err=err)
    if report["folder"]:
        label = "Task folder" if discard else "Archive"
        typer.echo(f"  {label} {report['folder']} ({report['entries']} entries)", err=err)
    if report["issue"]:
        label = "Linked issue" if discard else "Permanent issue record"
        typer.echo(f"  {label}: {report['issue']}", err=err)
    elif report["delete_task_record"] and not report["blockers"]:
        typer.echo(f"  No linked issue. {operation} removes the last task record.", err=err)
    for node in report["roadmap_nodes"]:
        if discard:
            typer.echo(f"  Referenced by roadmap node {node['id']}", err=err)
            for source in node["sources"]:
                typer.echo(f"    Local source {source}", err=err)
            continue
        typer.echo(f"  Keep completed roadmap node {node['id']}", err=err)
        for source in node["removed_sources"]:
            typer.echo(f"    Remove local source {source}", err=err)
        if node["detached_tasks"]:
            ids = ", ".join(node["detached_tasks"])
            typer.echo(f"    Detach task links {ids}", err=err)
    for path in report["detach_worktrees"]:
        typer.echo(f"  Detach the task association for {path}", err=err)
    for path in report.get("worktree_references", []):
        typer.echo(f"  Worktree association {path}", err=err)
    for reason in report["blockers"]:
        typer.echo(f"  {reason}", err=err)


@task_app.command("purge")
def task_purge(
    task_id: str,
    preview: Annotated[bool, typer.Option("--preview", help="Show what would be permanently removed.")] = False,
    json_output: JsonOutput = False,
):
    """Permanently remove an archived task after interactive review."""
    task_removal_command(task_id, preview=preview, json_output=json_output, discard=False)


@task_app.command("discard")
def task_discard(
    task_id: str,
    preview: Annotated[bool, typer.Option("--preview", help="Show what would be permanently removed.")] = False,
    json_output: JsonOutput = False,
):
    """Permanently remove an unlinked open seed after interactive review."""
    task_removal_command(task_id, preview=preview, json_output=json_output, discard=True)


def task_removal_command(task_id: str, *, preview: bool, json_output: bool, discard: bool) -> None:
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        report = purge_task(root, document, task_id, preview=preview, interactive=sys.stdin.isatty(), discard=discard,
                            show=lambda result: print_task_removal(result, discard=discard, err=True),
                            prompt=confirm_prompt)
        if json_output:
            print(json.dumps(report, indent=2))
        else:
            print_task_removal(report, discard=discard)
        if not preview and report["state"] == "blocked":
            raise typer.Exit(1)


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
    task: Annotated[str | None, typer.Option("--task", help="Associate this worktree with a task ID.")] = None,
    integration_ref: Annotated[str | None, typer.Option("--integration-ref", help="Local ref used to verify branch cleanup.")] = None,
    preview: Annotated[bool, typer.Option("--preview", help="Show the plan without changing files or refs.")] = False,
    json_output: JsonOutput = False,
):
    """Create a new branch and worktree in the workspace."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        if task is None:
            if integration_ref is not None:
                raise ValueError("--integration-ref requires --task.")
            report = add_worktree(root, document, repo, branch, base, name, preview=preview)
        else:
            report = add_task_worktree(root, document, repo, branch, base, name, task, integration_ref, preview=preview)
        if json_output:
            print(json.dumps(report, indent=2))
        else:
            print(f"{report['state']}: {report['repository']} / {report['branch']} from {report['base']} at {report['path']}")
            if task is not None:
                integration = report["integration_ref"] or "unset"
                print(f"  Task {task}, integration ref {integration}")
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


def print_worktree_removal(report: dict, *, err: bool = False) -> None:
    typer.echo(f"{report['path']} [{report['state'].replace('_', ' ')}] ({report['branch']})", err=err)
    if report.get("reason"):
        typer.echo(f"  {report['reason']}", err=err)
    if report.get("files") and report["state"] != "removed":
        for line in worktree_file_lines(report["files"]):
            typer.echo(line, err=err)


@worktree_app.command("remove")
def worktree_remove(
    path: Annotated[str, typer.Argument(help="Workspace-relative path from dev worktree list.")],
    preview: Annotated[bool, typer.Option("--preview", help="Show what would be removed.")] = False,
    json_output: JsonOutput = False,
):
    """Remove a registered worktree after interactive review."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        report = remove_worktree(root, document, path, preview=preview, interactive=sys.stdin.isatty(),
                                 show=lambda result: print_worktree_removal(result, err=True),
                                 prompt=confirm_prompt)
        if json_output:
            print(json.dumps(report, indent=2))
        else:
            print_worktree_removal(report)
        if not preview and report["state"] in {"kept", "failed"}:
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


@log_app.command("add")
def log_add(
    summary: Annotated[str, typer.Argument(help="One short checkpoint summary.")],
    task: Annotated[str | None, typer.Option("--task", help="Stable workspace task ID.")] = None,
    commands: Annotated[list[str] | None, typer.Option("--command", help="Significant command, without secrets.")] = None,
    tools: Annotated[list[str] | None, typer.Option("--tool", help="Tool used.")] = None,
    skills: Annotated[list[str] | None, typer.Option("--skill", help="Skill used.")] = None,
    refs: Annotated[list[str] | None, typer.Option("--ref", help="Git reference as REPOSITORY=COMMIT.")] = None,
    quiet: Annotated[bool, typer.Option("--quiet", help="Suppress successful output.")] = False,
    json_output: JsonOutput = False,
):
    """Append a checkpoint to the workspace log."""
    with command_errors(json_errors=json_output):
        if quiet and json_output:
            raise ValueError("--quiet and --json are mutually exclusive.")
        root, _, document, _ = load_workspace()
        resolve_policy(document).require("log.add")
        entry = append_entry(root, document, summary, task=task, commands=commands or [],
                             tools=tools or [], skills=skills or [], refs=refs or [])
        if json_output:
            print(json.dumps(entry))
        elif not quiet:
            print(f"Logged {compact_line(entry)}")


@log_app.command("show")
def log_show(
    last: Annotated[int, typer.Option("--last", min=1, help="Maximum number of entries.")] = 10,
    task: Annotated[str | None, typer.Option("--task", help="Only entries for this task ID.")] = None,
    day: Annotated[str | None, typer.Option("--day", help="Read one UTC date (YYYY-MM-DD).")] = None,
    since: Annotated[str | None, typer.Option("--since", help="First UTC date to include.")] = None,
    until: Annotated[str | None, typer.Option("--until", help="Last UTC date to include.")] = None,
    json_output: JsonOutput = False,
):
    """Show newest workspace checkpoints first."""
    with command_errors(json_errors=json_output):
        if day is not None and (since is not None or until is not None):
            raise ValueError("--day cannot be combined with --since or --until.")
        start: date | None = parse_day(since) if since is not None else None
        end: date | None = parse_day(until) if until is not None else None
        if day is not None:
            start = end = parse_day(day)
        root, _, _, _ = load_workspace()
        entries = recent_entries(root, limit=last, task=task, since=start, until=end)
        if json_output:
            print(json.dumps(entries, indent=2))
        elif entries:
            for entry in entries:
                print(compact_line(entry))
        else:
            print("No log entries.")


@log_app.command("report")
def log_report(
    day: Annotated[str | None, typer.Argument(help="UTC date (YYYY-MM-DD). Defaults to today.")] = None,
    json_output: JsonOutput = False,
):
    """Render a day's checkpoints in chronological order."""
    with command_errors(json_errors=json_output):
        root, _, _, _ = load_workspace()
        selected = parse_day(day) if day is not None else utc_now().date()
        entries = day_entries(log_directory(root), selected)
        if json_output:
            print(json.dumps(entries, indent=2))
        else:
            print(markdown_report(selected, entries))


@log_app.command("compact")
def log_compact(
    preview: Annotated[bool, typer.Option("--preview", help="Show days eligible for compaction.")] = False,
    json_output: JsonOutput = False,
):
    """Compress older log days while preserving their entries."""
    with command_errors(json_errors=json_output):
        root, _, document, _ = load_workspace()
        if not preview:
            resolve_policy(document).require("log.compact")
        reports = compact_logs(root, preview=preview)
        if json_output:
            print(json.dumps(reports, indent=2))
        elif reports:
            for report in reports:
                print(f"{report['day']} [{report['state']}] {report['source']} → {report['archive']}")
                if "reason" in report:
                    print(f"  {report['reason']}", file=sys.stderr)
        else:
            print("No log days eligible for compaction.")
        if any(report["state"] == "failed" for report in reports):
            raise typer.Exit(1)


@app.command()
def quality(
    check: QualityCheck,
    root: Annotated[Path, typer.Option(help="Repository root with quality configuration.")] = Path("."),
    update: Annotated[bool, typer.Option("--update", help="Rewrite the baseline after checks pass.")] = False,
    allow_growth: Annotated[bool, typer.Option("--allow-growth", help="Accept new findings with --update.")] = False,
    json_output: JsonOutput = False,
):
    """Check for new maintainability findings in a Python repository."""
    with command_errors(json_errors=json_output):
        result = run_quality(root, check, update=update, allow_growth=allow_growth)
        if json_output:
            print(json.dumps(result))
        else:
            print("\n".join(quality_lines(result)))
        if any(report["regressions"] for report in result["checks"].values()) and not result["accepted"]:
            raise typer.Exit(1)


def main(argv=None):
    prog_name = "dev" if Path(sys.argv[0]).stem == "dev" else "dev-workbench"
    try:
        app(args=argv, prog_name=prog_name)
    except SystemExit as error:
        return error.code
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Review and remove task records and their local notes."""

import hashlib
import json
import os
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from yaml import safe_dump  # type: ignore[import-untyped]

from .issues import TRACKING
from .planning import (
    TASKS,
    TaskDocument,
    is_seed_task,
    linked_node_status,
    read_local_text,
    replace_local_text,
    require_task_document,
    save_task_document,
    task_folder,
    task_write_lock,
    tracking_reference,
)
from .policy import resolve_policy
from .task_archive import FINISHED, local_directory, move_folder, pending_moves
from .task_git import CURRENT, associations, workspace_config

JOURNAL = TASKS / ".purge-pending.json"
STAGING = FINISHED / ".purging"


@dataclass
class PurgePlan:
    document: TaskDocument
    journal_text: str | None
    journal: dict
    entry: dict
    staged: Path | None
    folder: Path | None
    contents: str | None
    nodes: dict
    worktree_text: str | None
    worktrees: dict
    report: dict

    def signature(self) -> str:
        payload = (self.document.original, self.journal_text, self.worktree_text, self.entry, self.contents, self.report)
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def inventory(path: Path) -> tuple[list[int], int, str]:
    identity = path.stat()
    digest = hashlib.sha256()
    count = 0

    def inaccessible(error: OSError) -> None:
        raise error

    for directory, dirs, files in os.walk(path, onerror=inaccessible):
        dirs.sort()
        for name in sorted(dirs + files):
            target = Path(directory) / name
            info = target.lstat()
            if name.lower() == ".git" or info.st_dev != identity.st_dev or (not target.is_symlink() and target.is_mount()):
                raise ValueError(f"Archive contains a Git checkout or mount: {target.relative_to(path)}.")
            count += 1
            digest.update(repr((target.relative_to(path).as_posix(), info.st_mode, info.st_dev, info.st_ino,
                                info.st_size, info.st_mtime_ns, info.st_ctime_ns)).encode())
    return [identity.st_dev, identity.st_ino], count, digest.hexdigest()


def source_in_folder(root: Path, source: str, folder: Path) -> bool:
    path = Path(source)
    if path.is_absolute() or ".." in path.parts:
        return False
    candidates = (root / TASKS / path, root / path)
    for candidate in candidates:
        if candidate.exists():
            return candidate.is_relative_to(folder) or candidate.resolve().is_relative_to(folder)
    return any(candidate.is_relative_to(folder) or candidate.resolve().is_relative_to(folder) for candidate in candidates)


def roadmap_changes(
    document: TaskDocument, task_id: str, folder: Path | None, *, discard: bool,
) -> tuple[dict, list[dict], list[str]]:
    updates = {}
    affected = []
    blockers = []
    for node_id, node in document.graph["nodes"].items():
        if not isinstance(node_id, str) or not isinstance(node, dict):
            raise ValueError(f"Invalid roadmap node: {node_id}.")
        links, sources = node.get("tasks", []), node.get("sources", [])
        if any(not isinstance(values, list) or any(not isinstance(value, str) for value in values)
               for values in (links, sources)):
            raise ValueError(f"Invalid task links or sources for roadmap node {node_id}.")
        removed = [source for source in sources
                   if folder is not None and source_in_folder(document.root, source, folder)]
        if task_id not in links and not removed:
            continue
        if discard:
            affected.append({"id": node_id, "task_link": task_id in links, "sources": removed})
            blockers.append(f"Roadmap node {node_id} uses this task or its notes.")
            continue
        if any(link not in document.tasks for link in links):
            raise ValueError(f"Roadmap node {node_id} has missing task links.")
        status = linked_node_status([document.tasks[link]["state"] for link in links]) if links else node.get("status")
        if status != "done":
            blockers.append(f"Roadmap node {node_id} still uses this task or its notes ({status or 'open'}).")
            continue
        updated = node.copy()
        detached = links if task_id in links else []
        if detached:
            updated["status"] = "done"
            updated.pop("tasks")
        if removed:
            updated["sources"] = [source for source in sources if source not in removed]
            if not updated["sources"]:
                updated.pop("sources")
        updates[node_id] = updated
        affected.append({"id": node_id, "detached_tasks": detached, "removed_sources": removed})
    return updates, affected, blockers


def removal_folder(root: Path, note: str | None, *, discard: bool) -> Path | None:
    if note is None:
        return None
    path = Path(note)
    if not path.is_relative_to(TASKS) or ".." in path.parts:
        raise ValueError("The note must be in the workspace planning directory.")
    folder = task_folder(path.relative_to(TASKS))
    if discard:
        if folder is None or len(folder.parts) != 1:
            raise ValueError("Discard requires a seed in an active dated task folder.")
    elif folder is None or len(folder.parts) != 2:
        raise ValueError("Archive the task with 'dev task done' before purging it.")
    return root / TASKS / folder


def plan_purge(root: Path, config: Mapping, task_id: str, *, discard: bool) -> PurgePlan:
    document = require_task_document(root)
    journal_text = read_local_text(root / JOURNAL)
    journal = json.loads(journal_text) if journal_text is not None else {}
    if not isinstance(journal, dict) or (task_id in journal and not isinstance(journal[task_id], dict)):
        raise ValueError(f"Invalid purge journal at {JOURNAL}.")
    pending = journal.get(task_id)
    operation = "discard" if discard else "purge"
    if pending is not None:
        pending_operation = pending.get("operation", "purge")
        if pending_operation not in ("purge", "discard"):
            raise ValueError(f"Invalid removal journal at {JOURNAL}.")
        if pending_operation != operation:
            raise ValueError(f"Resume with 'dev task {pending_operation} {task_id}' before making another removal plan.")
    record = document.tasks.get(task_id)
    if record is None and pending is None:
        raise ValueError(f"Unknown task: {task_id}.")
    if record is not None:
        if discard and not is_seed_task(record):
            raise ValueError(f"Task {task_id} must be an open seed before it can be discarded.")
        if not discard and record["state"] != "done":
            raise ValueError(f"Task {task_id} must be done before it can be purged.")
    if task_id in pending_moves(root)[1]:
        raise ValueError(f"Finish the recorded archive with 'dev task done {task_id}' first.")
    if record is not None:
        note = record.get("note")
        issue = record.get("tracked_in")
    else:
        assert pending is not None
        note, issue = pending.get("note"), pending.get("issue")
    if any(value is not None and not isinstance(value, str) for value in (note, issue)):
        raise ValueError(f"Invalid purge journal at {JOURNAL}.")
    folder = removal_folder(root, note, discard=discard)
    staged = root / STAGING / folder.name if folder is not None else None
    if pending is not None and (pending.get("note"), pending.get("issue")) != (note, issue):
        raise ValueError(f"The task record has changed since the recorded {operation}.")
    files, contents, identity = 0, None, None
    marker = None
    if folder is not None and staged is not None:
        assert note is not None
        exists, parked = local_directory(folder), local_directory(staged)
        if exists and (parked or record is None):
            raise ValueError("An unexpected folder occupies the task path.")
        if pending is None and parked:
            raise ValueError("An unrecorded folder occupies the removal staging path.")
        if exists or parked:
            location = folder if exists else staged
            identity, files, contents = inventory(location)
            note_path = location / (root / note).relative_to(folder)
            if exists and (not note_path.exists() or note_path.resolve() != note_path):
                raise ValueError("The task note is missing or uses a symlink.")
            if discard:
                markdown = note_path / "seed.md" if note_path.is_dir() else note_path
                if markdown.resolve() == markdown and markdown.is_file():
                    marker = TRACKING.search(read_local_text(markdown) or "")
        elif record is not None:
            raise ValueError("The task folder is missing.")
        if pending is not None and identity is not None and identity != pending.get("identity"):
            raise ValueError("The task folder no longer matches the recorded removal.")
        for other_id, other in document.tasks.items():
            if other_id == task_id or not other.get("note"):
                continue
            other_note = root / other["note"]
            if other_note.is_relative_to(folder) or other_note.resolve().is_relative_to(folder):
                raise ValueError(f"Another task uses the folder: {other_id}.")

    nodes, affected, blockers = roadmap_changes(document, task_id, folder, discard=discard)
    if not resolve_policy(config).actions[f"task.{operation}"]:
        blockers.append(f"Workspace policy denies task.{operation}.")
    worktree_text, worktrees, linked = associations(root)
    worktree_paths = sorted(path for path, link in linked.items() if link["task"] == task_id)
    if discard:
        if issue or marker is not None or (record is not None and record.get("tracking_detail")):
            blockers.append("The task has an issue reference. Review the tracking link separately.")
        if worktree_paths:
            blockers.append("The task has recorded worktree associations.")
    report = {
        "id": task_id, "state": "blocked" if blockers else ("resume" if pending is not None else "ready"),
        "folder": folder.relative_to(root).as_posix() if folder is not None else None,
        "entries": files, "issue": issue, "delete_task_record": record is not None, "roadmap_nodes": affected,
        "detach_worktrees": [] if discard else worktree_paths,
        "blockers": blockers,
    }
    if discard:
        report["worktree_references"] = worktree_paths
        if marker is not None and issue is None:
            report["issue"] = tracking_reference(marker[1].strip())
    entry = pending or {"operation": operation, "note": note, "issue": issue, "identity": identity}
    return PurgePlan(document, journal_text, journal, entry,
                     staged, folder, contents, nodes, worktree_text, worktrees, report)


def apply_purge(plan: PurgePlan) -> None:
    root = plan.document.root
    task_id = plan.report["id"]
    if task_id not in plan.journal:
        plan.journal[task_id] = plan.entry
        replace_local_text(root / JOURNAL, plan.journal_text, json.dumps(plan.journal, indent=2) + "\n")
    if plan.folder is not None and plan.staged is not None and local_directory(plan.folder):
        if not local_directory(root / FINISHED):
            (root / FINISHED).mkdir()
        if not local_directory(root / STAGING):
            (root / STAGING).mkdir(mode=0o700)
        move_folder(plan.folder, plan.staged)
    plan.document.tasks.pop(task_id, None)
    plan.document.graph["nodes"].update(plan.nodes)
    if plan.report["delete_task_record"] or plan.nodes:
        save_task_document(plan.document)
    else:
        plan.document.render_index()

    if plan.report["detach_worktrees"]:
        for path in plan.report["detach_worktrees"]:
            del plan.worktrees["worktrees"][path]
        replace_local_text(root / CURRENT, plan.worktree_text, safe_dump(plan.worktrees, sort_keys=False))
    if plan.staged is not None and local_directory(plan.staged):
        identity, _, contents = inventory(plan.staged)
        if identity != plan.entry["identity"] or contents != plan.contents:
            raise ValueError("Task folder contents changed during removal. Review the remaining files before retrying.")
        shutil.rmtree(plan.staged)
    del plan.journal[task_id]
    replace_local_text(root / JOURNAL, read_local_text(root / JOURNAL), json.dumps(plan.journal, indent=2) + "\n")


def purge_task(
    root: Path, config: Mapping, task_id: str, *, preview: bool, interactive: bool,
    show: Callable[[dict], None], prompt: Callable[[str], str], discard: bool = False,
) -> dict:
    operation = "discard" if discard else "purge"
    plan = plan_purge(root, config, task_id, discard=discard)
    if preview or plan.report["blockers"]:
        return plan.report
    if not interactive:
        raise ValueError(f"{operation.capitalize()} confirmation requires a terminal. Use --preview to inspect the plan.")
    show(plan.report)
    try:
        if prompt(f"Permanently {operation} task {task_id}? [y/N] ").strip().lower() != "y":
            return dict(plan.report, state="cancelled")
    except (EOFError, KeyboardInterrupt):
        return dict(plan.report, state="cancelled")
    with NamedTemporaryFile(mode="w+", encoding="utf-8", prefix=f"dev-workbench-{operation}-") as decision:
        decision.write(plan.signature())
        decision.seek(0)
        with task_write_lock(root / TASKS):
            current = plan_purge(root, workspace_config(root), task_id, discard=discard)
            if decision.read() != current.signature():
                raise ValueError(f"The {operation} plan changed. Review it again before applying.")
            try:
                apply_purge(current)
            except (OSError, ValueError, KeyboardInterrupt) as error:
                raise ValueError(f"{operation.capitalize()} did not finish. Review and retry 'dev task {operation} {task_id}': {error}") from None
    return dict(plan.report, state="discarded" if discard else "purged")

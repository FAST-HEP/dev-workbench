"""Preview and apply the conversion from a Workbench task index to YAML."""

import copy
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from .issues import HEADING, TRACKING, record_note, set_tracking_marker
from .planning import (
    INDEX,
    ROADMAP,
    TASK_STATES,
    TASKS,
    Diagnostic,
    TaskDocument,
    legacy_task_rows,
    linked_node_status,
    load_roadmap,
    read_local_text,
    render_task_index,
    replace_local_text,
    roadmap_items,
    roadmap_source,
    string_list,
    task_folder,
    task_index,
    task_slug,
    task_write_lock,
    tracking_reference,
    validate_task_records,
    yaml_task_paths,
)

STATUS_MAP = {"seed": "open", "open": "open", "in progress": "in_progress", "done": "done"}
ISSUE_TEXT = re.compile(r"https?://[^\s<>()\[\],]+|[\w./-]+#\d+")
URL_TEXT = re.compile(r"https?://[^\s<>()\[\],]+")


def safe_tracking_cell(text: str) -> str:
    return URL_TEXT.sub(lambda match: match[0] if tracking_reference(match[0]) else "[redacted URL]", text)


def references(text: str) -> list[str]:
    return list(dict.fromkeys(
        reference for match in ISSUE_TEXT.finditer(text)
        if (reference := tracking_reference(match[0])) is not None
    ))


@dataclass
class LegacyTask:
    id: str
    record: dict
    state_review: bool = False
    id_review: bool = False
    tracking_review: bool = False
    index_references: list[str] = field(default_factory=list)
    note_references: list[str] = field(default_factory=list)
    normalized_priority: bool = False


@dataclass
class MigrationPlan:
    document: TaskDocument
    index_text: str | None
    files: dict[Path, str | None] = field(default_factory=dict)
    notes: dict[int, Path] = field(default_factory=dict)
    legacy: list[LegacyTask] = field(default_factory=list)
    links: dict[str, dict[str, list[int]]] = field(default_factory=dict)
    priorities: list[str] = field(default_factory=list)
    recovery: bool = False

    @property
    def root(self) -> Path:
        return self.document.root


def track_note(plan: MigrationPlan, number: int, task_id: str, record: dict) -> str | None:
    path = record.get("note")
    if path is None:
        return None
    target = plan.root / path
    if not target.exists() or (target.is_file() and target.suffix.lower() != ".md"):
        return None
    try:
        note = record_note(plan.root, task_id, record)
    except ValueError:
        # A directory-only legacy entry can represent a task with several notes.
        if (plan.root / path).is_dir():
            return None
        raise
    if note is None:
        return None
    seed = read_local_text(note)
    plan.files[note] = seed
    plan.notes[number] = note
    return seed


NOTE_FIELDS = {
    "Repository": "repository", "Affected repositories": "affected_repos",
    "Priority": "priority", "Milestone": "milestone", "Size": "size",
}


def task_note_metadata(seed: str) -> dict:
    heading = HEADING.search(seed)
    if heading is None or seed[:heading.start()].strip():
        return {}
    metadata: dict = {}
    for line in seed[heading.end():].splitlines():
        if not line.strip() or TRACKING.fullmatch(line):
            continue
        label, _, value = line.partition(":")
        if label not in NOTE_FIELDS:
            break
        value = value.strip()
        if value:
            key = NOTE_FIELDS[label]
            if key == "affected_repos":
                metadata[key] = list(dict.fromkeys(path.strip().strip("`") for path in value.split(",") if path.strip()))
            else:
                metadata[key] = value.strip("`")
    return metadata


def propose_tasks(plan: MigrationPlan) -> None:
    rows = legacy_task_rows(plan.root, plan.index_text)
    reserved = {row["id"] for row, _ in rows if row["id"] is not None}
    used: set[str] = set()
    for number, (row, tracked) in enumerate(rows):
        base = row["id"] or task_slug(row["title"])[:120] or "task"
        task_id = base
        suffix = 2
        while task_id in used or (task_id != row["id"] and task_id in reserved):
            task_id = f"{base}-{suffix}"
            suffix += 1
        used.add(task_id)
        state = STATUS_MAP.get(row["status"].casefold().replace("_", " "))
        record = {"title": row["title"], "state": state or "open"}
        if row["note"] is not None:
            record["note"] = row["note"]
        if row["status"]:
            record["status_detail"] = row["status"]
        if row["id"] is not None:
            try:
                record["created_on"] = date.fromisoformat(row["id"][:10]).isoformat()
            except ValueError:
                pass
        if tracked not in {"", "-", "—"}:
            record["tracking_detail"] = safe_tracking_cell(tracked)
        seed = track_note(plan, number, task_id, record)
        record.update(task_note_metadata(seed or ""))
        normalized_priority = record.get("priority") == "normal"
        if normalized_priority:
            record["priority"] = "medium"
        markers = TRACKING.findall(seed or "")
        note_refs = references(" ".join(markers))
        index_refs = [row["tracked_in"]] if row["tracked_in"] else references(tracked)
        choices = list(dict.fromkeys(index_refs + note_refs))
        if choices:
            record["tracked_in"] = choices[0]
        plan.legacy.append(LegacyTask(
            task_id, record, state_review=state is None, id_review=task_id != base,
            tracking_review=(len(choices) > 1 or len(markers) > 1
                             or (bool(markers) and markers[0].strip() not in choices)
                             or (tracked not in {"", "-", "—"} and not index_refs)),
            index_references=index_refs, note_references=note_refs, normalized_priority=normalized_priority,
        ))


def source_rows(plan: MigrationPlan, source: str) -> list[int]:
    try:
        target = roadmap_source(plan.root, source)
    except ValueError:
        return []
    if target is None:
        return []
    exact, related = [], []
    tasks = plan.root / TASKS
    for number, task in enumerate(plan.legacy):
        if (note := task.record.get("note")) is None:
            continue
        note_path = plan.root / note
        if target.resolve() == note_path.resolve():
            exact.append(number)
        if target.is_relative_to(tasks):
            folder = task_folder(target.relative_to(tasks))
            if folder is not None and folder == task_folder(note_path.relative_to(tasks)):
                related.append(number)
    return exact or related


def propose_links(plan: MigrationPlan) -> None:
    hints: dict[int, set[str]] = {}
    for node_id, node in plan.document.graph["nodes"].items():
        if not isinstance(node_id, str) or not isinstance(node, dict):
            raise ValueError("Expected named roadmap node mappings.")
        if node.get("priority") == "normal":
            plan.priorities.append(node_id)
        diagnostics: list[Diagnostic] = []
        links = {}
        for source in string_list(node, "sources", node_id, diagnostics):
            candidates = source_rows(plan, source)
            if not candidates:
                continue
            links[source] = candidates
        state = node.get("status", "open")
        linked = {row for candidates in links.values() for row in candidates}
        if len(linked) == 1 and state in TASK_STATES:
            hints.setdefault(next(iter(linked)), set()).add(state)
        if diagnostics:
            raise ValueError(f"Node {node_id}: {diagnostics[0]['message']}")
        if links:
            plan.links[node_id] = links
    for number, task in enumerate(plan.legacy):
        states = hints.get(number, set())
        if task.state_review and len(states) == 1:
            task.record["state"] = next(iter(states))
            task.state_review = False
        elif states and states != {task.record["state"]}:
            task.state_review = True


def prepare_migration(root: Path) -> MigrationPlan:
    original, graph = load_roadmap(root)
    if original is None:
        raise ValueError(f"Migration requires an existing {ROADMAP}.")
    index_text = read_local_text(task_index(root, allow_missing=True))
    plan = MigrationPlan(TaskDocument(root, original, graph), index_text, {root / ROADMAP: original, root / INDEX: index_text})
    if "tasks" in graph:
        validate_task_records(root, graph["tasks"])
        plan.recovery = True
        for number, (task_id, record) in enumerate(plan.document.tasks.items()):
            track_note(plan, number, task_id, record)
    else:
        propose_tasks(plan)
        propose_links(plan)
    return plan


def default_decisions(plan: MigrationPlan) -> dict:
    return {
        "tasks": [
            {"id": task.id, "state": task.record["state"], "tracking": 0 if task.record.get("tracked_in") else None}
            for task in plan.legacy
        ],
        "links": {node_id: {source: rows[0] if len(rows) == 1 else None for source, rows in sources.items()}
                  for node_id, sources in plan.links.items()},
    }


def accepted_graph(plan: MigrationPlan, decisions: dict) -> dict:
    graph = copy.deepcopy(plan.document.graph)
    if plan.recovery:
        return graph
    records = {}
    for task, decision in zip(plan.legacy, decisions["tasks"], strict=True):
        record = dict(task.record, state=decision["state"])
        refs = list(dict.fromkeys(task.index_references + task.note_references))
        index = decision["tracking"]
        if index is None:
            record.pop("tracked_in", None)
        else:
            record["tracked_in"] = refs[index]
        if decision["id"] in records:
            raise ValueError(f"Duplicate task ID: {decision['id']}.")
        records[decision["id"]] = record
    graph["tasks"] = records
    for node_id in plan.priorities:
        graph["nodes"][node_id] = dict(graph["nodes"][node_id], priority="medium")
    for node_id, choices in decisions["links"].items():
        node = graph["nodes"][node_id] = graph["nodes"][node_id].copy()
        accepted = {source: decisions["tasks"][row]["id"] for source, row in choices.items() if row is not None}
        if accepted:
            node["tasks"] = list(dict.fromkeys(node.get("tasks", []) + list(accepted.values())))
            remaining = [source for source in node.get("sources", []) if source not in accepted]
            if remaining:
                node["sources"] = remaining
            else:
                node.pop("sources", None)
    validate_task_records(plan.root, graph["tasks"])
    return graph


def readiness(root: Path, graph: dict, indexed: set[Path]) -> dict:
    diagnostics: list[Diagnostic] = []
    items = roadmap_items(root, graph, indexed, diagnostics)
    return {"ready": [item["id"] for item in items if item["ready"]],
            "statuses": {item["id"]: item["status"] for item in items}, "diagnostics": diagnostics}


def projection_updates(plan: MigrationPlan, graph: dict) -> dict[Path, str]:
    updates = {}
    index = render_task_index(graph["tasks"])
    if index != plan.index_text:
        updates[plan.root / INDEX] = index
    note_updates: dict[Path, str] = {}
    for number, (task_id, record) in enumerate(graph["tasks"].items()):
        if (note := plan.notes.get(number)) is None:
            continue
        seed = plan.files[note]
        if seed is None:
            continue
        try:
            updated = set_tracking_marker(seed, record.get("tracked_in"))
        except ValueError as error:
            raise ValueError(f"Task {task_id} ({note.relative_to(plan.root)}): {error}") from error
        if note in note_updates and note_updates[note] != updated:
            raise ValueError(f"Multiple task records disagree about the tracking marker in {note.relative_to(plan.root)}.")
        note_updates[note] = updated
    updates.update({file: text for file, text in note_updates.items() if text != plan.files[file]})
    return updates


def migration_report(plan: MigrationPlan, decisions: dict, state: str) -> dict:
    graph = accepted_graph(plan, decisions)
    diagnostics: list[Diagnostic] = []
    indexed = yaml_task_paths(plan.root, graph["tasks"], diagnostics)
    before = readiness(plan.root, plan.document.graph, indexed)
    after = readiness(plan.root, graph, indexed)
    files = []
    tracking_updates = []
    projection_error = None
    try:
        updates = projection_updates(plan, graph)
        files = [path.relative_to(plan.root).as_posix() for path in updates]
        tracking_updates = [
            {"note": path.relative_to(plan.root).as_posix(),
             "before": [safe_tracking_cell(value) for value in TRACKING.findall(plan.files[path] or "")],
             "after": [safe_tracking_cell(value) for value in TRACKING.findall(text)]}
            for path, text in updates.items() if path != plan.root / INDEX
        ]
    except ValueError as error:
        projection_error = str(error)
    tasks = []
    for task, resolved in zip(plan.legacy, decisions["tasks"], strict=True):
        task_id = resolved["id"]
        record = graph["tasks"][task_id]
        tasks.append({"id": task_id, **record, "id_review": task.id_review, "state_review": task.state_review,
                      "tracking_review": task.tracking_review, "index_references": task.index_references,
                      "note_references": task.note_references, "normalized_priority": task.normalized_priority})
    links = []
    for node_id, sources in plan.links.items():
        old_status = plan.document.graph["nodes"][node_id].get("status", "open")
        for source, rows in sources.items():
            row = decisions["links"][node_id][source]
            links.append({"node": node_id, "source": source,
                          "candidates": [decisions["tasks"][number]["id"] for number in rows],
                          "task": decisions["tasks"][row]["id"] if row is not None else None,
                          "manual_status_review": old_status not in TASK_STATES})
    return {"state": state, "roadmap": ROADMAP.as_posix(), "tasks": tasks, "links": links,
            "priorities": plan.priorities, "tracking_updates": tracking_updates,
            "before": before, "after": after, "files": files, "diagnostics": diagnostics,
            "projection_error": projection_error}


def choose(prompt: Callable[[str], str], question: str, options: list[str], default: str) -> str:
    while True:
        answer = prompt(f"{question} [{'/'.join(options)}, default {default}] ").strip()
        if not answer:
            return default
        if answer in options:
            return answer


def review_migration(
    plan: MigrationPlan, decisions: dict, prompt: Callable[[str], str], confirm: Callable[[str], str],
) -> None:
    for task, decision in zip(plan.legacy, decisions["tasks"], strict=True):
        if task.id_review:
            value = prompt(f"Stable ID for {task.record['title']} [{task.id}] ").strip()
            decision["id"] = value or task.id
        if task.state_review:
            decision["state"] = choose(prompt, f"Lifecycle for {decision['id']}", list(TASK_STATES), decision["state"])
        if task.tracking_review:
            refs = list(dict.fromkeys(task.index_references + task.note_references))
            choices = [str(number) for number in range(1, len(refs) + 1)]
            labels = ", ".join(f"{number}={ref}" for number, ref in zip(choices, refs))
            selection = choose(prompt, f"Primary issue for {decision['id']} ({labels or 'no recognized references'})",
                               ["none", *choices], "none")
            decision["tracking"] = None if selection == "none" else int(selection) - 1
    for node_id, sources in plan.links.items():
        for source, rows in sources.items():
            if len(rows) == 1:
                continue
            choices = [str(number) for number in range(1, len(rows) + 1)]
            labels = ", ".join(f"{number}={decisions['tasks'][row]['id']}" for number, row in zip(choices, rows))
            selection = choose(prompt, f"Link {node_id} source {source} ({labels})", ["keep", *choices], "keep")
            decisions["links"][node_id][source] = None if selection == "keep" else rows[int(selection) - 1]
        node = plan.document.graph["nodes"][node_id]
        previous = node.get("status", "open")
        states = [decisions["tasks"][row]["state"] for row in decisions["links"][node_id].values() if row is not None]
        if states and previous not in TASK_STATES:
            status = linked_node_status(states)
            if confirm(f"Use task links for {node_id} and change {previous} to {status}? [y/N] ") != "y":
                decisions["links"][node_id] = dict.fromkeys(sources)


def apply_migration(plan: MigrationPlan, decisions: dict) -> None:
    graph = accepted_graph(plan, decisions)
    updates = projection_updates(plan, graph)
    with task_write_lock(plan.root / TASKS):
        for file, original in plan.files.items():
            if read_local_text(file) != original:
                raise ValueError(f"{file.relative_to(plan.root)} changed during review. Start a fresh migration review.")
        if not plan.recovery:
            TaskDocument(plan.root, plan.document.original, graph).save()
        pending = list(updates)
        for file, updated in updates.items():
            try:
                replace_local_text(file, plan.files[file], updated)
            except (OSError, ValueError) as error:
                paths = ", ".join(path.relative_to(plan.root).as_posix() for path in pending)
                raise ValueError(f"YAML is saved. Still pending: {paths}. {error} "
                                 "Run 'dev planning migrate' to review recovery or "
                                 "'dev planning render-index' to repair the index.") from error
            pending.remove(file)


def migrate_planning(
    root: Path, *, preview: bool, show: Callable[[dict], None], prompt: Callable[[str], str],
    confirm: Callable[[str], str],
) -> dict:
    plan = prepare_migration(root)
    decisions = default_decisions(plan)
    proposed = migration_report(plan, decisions, "recovery_preview" if plan.recovery else "preview")
    if preview:
        return proposed
    if plan.recovery and not proposed["files"] and not proposed["projection_error"]:
        return dict(proposed, state="up_to_date")
    if not sys.stdin.isatty():
        raise ValueError("Migration confirmation requires a terminal. Use --preview to inspect the plan.")
    show(proposed)
    try:
        with NamedTemporaryFile(mode="w+", encoding="utf-8", prefix="dev-workbench-migration-") as reviewed:
            review_migration(plan, decisions, prompt, confirm)
            report = migration_report(plan, decisions, "reviewed")
            show(report)
            if report["projection_error"]:
                raise ValueError(report["projection_error"])
            if confirm("Apply the reviewed planning changes? [y/N] ") != "y":
                return dict(report, state="cancelled")
            json.dump(decisions, reviewed)
            reviewed.seek(0)
            apply_migration(plan, json.load(reviewed))
    except (EOFError, KeyboardInterrupt):
        # An interruption during application is handled by a fresh recovery review.
        raise ValueError("Migration interrupted. Run 'dev planning migrate --preview' before retrying.") from None
    return dict(report, state="recovered" if plan.recovery else "migrated")

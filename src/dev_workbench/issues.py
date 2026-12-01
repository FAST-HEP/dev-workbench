"""Prepare issue drafts and link tasks to issues in the local workspace."""

import re
from pathlib import Path

from .planning import (
    INDEX,
    INDEX_PIPE,
    ROADMAP,
    TASKS,
    TaskDocument,
    index_reference,
    index_table_bounds,
    issue_url,
    local_target,
    read_local_text,
    replace_local_text,
    task_document,
    task_folder,
    task_index,
    task_write_lock,
)

TASK_ID = re.compile(r"\d{4}-\d{2}-\d{2}-[^/\\]+")
HEADING = re.compile(r"^#[ \t]+(\S[^\r\n]*)", re.MULTILINE)
TRACKING = re.compile(r"^> Tracked in:[ \t]*([^\r\n]*)\r?$", re.MULTILINE)


def indexed_task(tasks: Path, task_id: str, lines: list[str]) -> tuple[Path, int, list[str]]:
    if not TASK_ID.fullmatch(task_id) or not task_id.isprintable():
        raise ValueError(f"Use the dated task ID from {TASKS}/INDEX.md.")
    _, start, end = index_table_bounds(lines)
    matches = []
    for number in range(start, end):
        cells = INDEX_PIPE.split(lines[number], maxsplit=3)
        if len(cells) < 4:
            continue
        reference = index_reference(cells[1])
        folder = task_folder(Path(reference)) if reference is not None else None
        if folder is not None and folder.name == task_id:
            matches.append((reference, number, cells))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one index entry for task {task_id}.")
    reference, number, cells = matches[0]
    assert reference is not None
    return markdown_task_note(tasks, reference, task_id), number, cells


def markdown_task_note(tasks: Path, reference: str, task_id: str) -> Path:
    target = local_target(tasks, reference)
    if target is not None and target.is_dir():
        seed = target / "seed.md"
        if seed.is_file():
            target = seed
        else:
            notes = list(target.glob("*.md"))
            if len(notes) != 1:
                raise ValueError(f"Link the task's main Markdown note directly for {task_id}.")
            target = notes[0]
    if (target is None or target.is_symlink() or not target.is_file()
            or target.suffix.lower() != ".md" or not target.resolve().is_relative_to(tasks)):
        raise ValueError(f"Expected a local Markdown note for task {task_id}.")
    return target


def draft_issue(root: Path, task_id: str) -> dict[str, str]:
    document = task_document(root)
    note: Path | None
    if document is None:
        index = task_index(root)
        note, _, _ = indexed_task(index.parent, task_id, index.read_text(encoding="utf-8").splitlines())
    else:
        if task_id not in document.tasks:
            raise ValueError(f"Unknown task: {task_id}.")
        record = document.tasks[task_id]
        if record.get("tracked_in"):
            raise ValueError(f"Task {task_id} is already linked. Use the tracking issue for shared work.")
        note = record_note(root, task_id, record)
        if note is None:
            raise ValueError(f"Task {task_id} has no local note.")
    seed = note.read_text(encoding="utf-8")
    if TRACKING.search(seed):
        raise ValueError(f"Task {task_id} is already linked. Use the tracking issue for shared work.")
    title = HEADING.search(seed)
    if title is None or seed[:title.start()].strip():
        raise ValueError("Start the task note with a Markdown level-one heading for the issue title.")
    return {"id": task_id, "note": note.relative_to(root).as_posix(),
            "title": title[1].strip(), "body": seed[title.end():].strip("\r\n")}


def record_note(root: Path, task_id: str, record: dict) -> Path | None:
    if (reference := record.get("note")) is None:
        return None
    return markdown_task_note(root / TASKS, Path(reference).relative_to(TASKS).as_posix(), task_id)


def set_tracking_marker(seed: str, reference: str | None) -> str:
    markers = list(TRACKING.finditer(seed))
    if markers:
        parts = []
        offset = 0
        for position, marker in enumerate(markers):
            parts.append(seed[offset:marker.start()])
            offset = marker.end()
            if position == 0 and reference is not None:
                ending = "\r" if marker[0].endswith("\r") else ""
                parts.append(f"> Tracked in: {reference}{ending}")
            elif seed[offset:offset + 1] == "\n":
                offset += 1
        parts.append(seed[offset:])
        return "".join(parts)
    if reference is None:
        return seed
    title = HEADING.search(seed)
    if title is None or seed[:title.start()].strip():
        raise ValueError("Start the task note with a Markdown level-one heading before linking.")
    newline = "\r\n" if "\r\n" in seed else "\n"
    suffix = seed[title.end():]
    if suffix.lstrip("\r\n") and not suffix.startswith(newline * 2):
        suffix = newline + suffix
    return seed[:title.end()] + newline * 2 + f"> Tracked in: {reference}" + (suffix or newline)


def link_yaml_task(document: TaskDocument, task_id: str, url: str) -> dict[str, str | bool | None]:
    if task_id not in document.tasks:
        raise ValueError(f"Unknown task: {task_id}.")
    record = document.tasks[task_id] = document.tasks[task_id].copy()
    note = record_note(document.root, task_id, record)
    seed = read_local_text(note) if note is not None else None
    tracking = TRACKING.findall(seed) if seed is not None else []
    previous = record.get("tracked_in")
    if previous not in {None, url} or (tracking and [entry.strip() for entry in tracking] != [url]):
        raise ValueError(f"Task {task_id} is already linked. Review its note and YAML record before changing the link.")
    updated = set_tracking_marker(seed, url) if seed is not None else None
    if previous != url:
        record["tracked_in"] = url
        document.save()
    try:
        if note is not None and updated is not None:
            replace_local_text(note, seed, updated)
        index_changed = document.render_index()
    except (OSError, ValueError) as error:
        raise ValueError(f"The issue link is saved in {ROADMAP}: {error} Retry with the same issue URL. "
                         "Use 'dev planning render-index' to repair the index.") from error
    return {"id": task_id, "issue_url": url, "note": note.relative_to(document.root).as_posix() if note else None,
            "index": INDEX.as_posix(), "changed": previous != url or updated != seed or index_changed}


def link_task(root: Path, task_id: str, url: str) -> dict[str, str | bool | None]:
    url = issue_url(url)
    task_index(root, allow_missing=True)
    if not (root / TASKS).exists():
        raise ValueError(f"No planning files under {TASKS}.")
    with task_write_lock(root / TASKS):
        document = task_document(root)
        if document is not None:
            return link_yaml_task(document, task_id, url)
        index = task_index(root)
        original = index.read_text(encoding="utf-8", newline="")
        lines = original.splitlines(keepends=True)
        note, number, cells = indexed_task(index.parent, task_id, lines)
        seed = note.read_text(encoding="utf-8", newline="")
        tracking = TRACKING.findall(seed)
        tracked_cell = cells[2].strip()
        markdown_link = re.fullmatch(r"\[[^\]]*\]\(([^)]*)\)", tracked_cell)
        tracked_url = markdown_link[1] if markdown_link else tracked_cell.removeprefix("<").removesuffix(">")
        same_link = tracked_url == url
        if (tracking and [entry.strip() for entry in tracking] != [url]) or (
            tracked_cell not in {"", "-", "—"} and not same_link
        ):
            raise ValueError(f"Task {task_id} is already linked. Review its note and index before changing the link.")

        updated_seed = seed if tracking else set_tracking_marker(seed, url)
        if not same_link:
            cells[2] = f" <{url}> "
            lines[number] = "|".join(cells)
        updated_index = "".join(lines)

        try:
            replace_local_text(note, seed, updated_seed)
            replace_local_text(index, original, updated_index)
        except (OSError, ValueError) as error:
            raise ValueError(
                f"Could not finish linking task {task_id}: {error} Review the note and index, "
                "then retry with the same issue URL."
            ) from error
    return {"id": task_id, "issue_url": url, "note": note.relative_to(root).as_posix(),
            "index": index.relative_to(root).as_posix(), "changed": (seed, original) != (updated_seed, updated_index)}

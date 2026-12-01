"""Archive a task folder and resume a previously recorded move."""

import ctypes
import json
import os
from pathlib import Path
from typing import TypedDict

from .planning import (
    INDEX,
    ROADMAP,
    TASKS,
    TaskDocument,
    read_local_text,
    replace_local_text,
    require_task_document,
    save_task_document,
    task_folder,
    task_write_lock,
)

FINISHED = TASKS / ".finished"
JOURNAL = TASKS / ".archive-pending.json"


class Move(TypedDict):
    source: str
    destination: str
    device: int
    inode: int


def task_record(document: TaskDocument, task_id: str) -> dict:
    if task_id not in document.tasks:
        raise ValueError(f"Unknown task: {task_id}.")
    return document.tasks[task_id]


def pending_moves(root: Path) -> tuple[str | None, dict[str, Move]]:
    original = read_local_text(root / JOURNAL)
    moves = json.loads(original) if original is not None else {}
    if not isinstance(moves, dict):
        raise ValueError(f"Expected task moves in {JOURNAL}.")
    return original, moves


def record_moves(root: Path, original: str | None, moves: dict[str, Move]) -> None:
    replace_local_text(root / JOURNAL, original, json.dumps(moves, indent=2, sort_keys=True) + "\n")


def local_directory(path: Path) -> bool:
    if path.resolve() != path or (path.exists() and not path.is_dir()):
        raise ValueError(f"Expected a workspace-local directory at {path}.")
    return path.is_dir()


def move_folder(source: Path, destination: Path) -> None:
    # Linux renameat2 with RENAME_NOREPLACE keeps even an empty competing folder.
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise ValueError("This platform cannot move a task directory without replacing an existing destination.")
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    at_fdcwd = -100
    rename_noreplace = 1
    if rename(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), rename_noreplace) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(source), None, str(destination))


def move_matches(path: Path, move: Move) -> bool:
    identity = path.stat()
    return (identity.st_dev, identity.st_ino) == (move.get("device"), move.get("inode"))


def archive_plan(document: TaskDocument, task_id: str, move: Move | None) -> dict:
    record = task_record(document, task_id)
    note = record.get("note")
    archive = {"state": "ready", "source": None, "destination": None, "note": note}
    if note is None:
        if move is not None:
            raise ValueError(f"Task {task_id} has a recorded move but no note.")
        if record["state"] == "done":
            archive["state"] = "already_archived"
        return archive
    path = Path(note)
    folder = task_folder(path.relative_to(TASKS))
    if folder is None:
        raise ValueError(f"Task {task_id} must point to a dated task folder before it can be archived.")
    root = document.root
    if path.is_relative_to(FINISHED):
        archived_note = root / path
        if (not local_directory(root / TASKS / folder) or not archived_note.exists()
                or archived_note.resolve() != archived_note):
            raise ValueError(f"The archived note is missing or uses a symlink: {note}.")
        if local_directory(root / TASKS / folder.name):
            raise ValueError(f"Archive conflict: both {TASKS / folder.name} and {TASKS / folder} exist.")
        if move is not None and (
            not isinstance(move, dict) or move.get("destination") != (TASKS / folder).as_posix()
            or move.get("source") != (TASKS / folder.name).as_posix()
            or not move_matches(root / TASKS / folder, move)
        ):
            raise ValueError(f"The saved archive move for {task_id} conflicts with the current folders.")
        return dict(archive, state="already_archived" if record["state"] == "done" else "ready",
                    destination=(TASKS / folder).as_posix())

    source = TASKS / folder
    destination = FINISHED / folder.name
    target_note = destination / path.relative_to(source)
    there = local_directory(root / destination)
    here = local_directory(root / source)
    if here and there:
        raise ValueError(f"Archive conflict: both {source} and {destination} exist.")
    if move is not None:
        if (not isinstance(move, dict) or move.get("source") != source.as_posix()
                or move.get("destination") != destination.as_posix()):
            raise ValueError(f"The recorded archive move for {task_id} no longer matches its note.")
        actual = root / (source if here else destination)
        if not (here or there) or not move_matches(actual, move):
            raise ValueError(f"The recorded task folder for {task_id} has changed.")
    elif there:
        raise ValueError(f"Archive destination exists without a recorded move: {destination}.")
    actual_note = root / (path if here else target_note)
    if not actual_note.exists() or actual_note.resolve() != actual_note:
        raise ValueError(f"Task note is missing or uses a symlink: {note}.")
    if any(other_id != task_id and other.get("note")
           and (Path(other["note"]).is_relative_to(source) or Path(other["note"]).is_relative_to(destination))
           for other_id, other in document.tasks.items()):
        raise ValueError(f"Another task uses {source} or {destination}. Resolve its note path first.")
    return {"state": "resume" if there else "ready", "source": source.as_posix(),
            "destination": destination.as_posix(), "note": target_note.as_posix()}


def move_roadmap_sources(document: TaskDocument, source: Path, destination: Path) -> None:
    for node_id, node in document.graph["nodes"].items():
        if not isinstance(node, dict) or not isinstance(node.get("sources"), list):
            continue
        sources = []
        for reference in node["sources"]:
            if isinstance(reference, str):
                path = Path(reference)
                for base in (Path(), TASKS):
                    if not path.is_absolute() and ".." not in path.parts and (base / path).is_relative_to(source):
                        reference = (destination / (base / path).relative_to(source)).relative_to(base).as_posix()
                        break
            sources.append(reference)
        if sources != node["sources"]:
            document.graph["nodes"][node_id] = dict(node, sources=sources)


def archive_task(root: Path, task_id: str, *, preview: bool) -> dict:
    if preview:
        return archive_plan(require_task_document(root), task_id, pending_moves(root)[1].get(task_id))
    with task_write_lock(root / TASKS):
        document = require_task_document(root)
        original, moves = pending_moves(root)
        plan = archive_plan(document, task_id, moves.get(task_id))
        if plan["source"] is not None:
            source = Path(plan["source"])
            destination = Path(plan["destination"])
            if plan["state"] != "resume":
                (root / FINISHED).mkdir(exist_ok=True)
                if not local_directory(root / FINISHED):
                    raise ValueError(f"Expected an archive directory at {FINISHED}.")
                if task_id not in moves:
                    identity = (root / source).stat()
                    moves[task_id] = {"source": source.as_posix(), "destination": destination.as_posix(),
                                      "device": identity.st_dev, "inode": identity.st_ino}
                    record_moves(root, original, moves)
                    original = read_local_text(root / JOURNAL)
                if local_directory(root / destination):
                    raise ValueError(f"Archive destination now exists: {destination}.")
                move_folder(root / source, root / destination)
            move_roadmap_sources(document, source, destination)
        record = document.tasks[task_id] = task_record(document, task_id).copy()
        if plan["state"] != "already_archived":
            if record["state"] != "done":
                record.pop("status_detail", None)
            record["state"] = "done"
            if plan["note"] is not None:
                record["note"] = plan["note"]
            try:
                save_task_document(document)
            except (OSError, ValueError) as error:
                raise ValueError(f"Could not finish archiving {task_id}: {error} Retry 'dev task done {task_id}'.") from error
            plan["state"] = "archived"
        else:
            try:
                document.render_index()
            except (OSError, ValueError) as error:
                raise ValueError(f"Task {task_id} is archived in {ROADMAP}. Could not rebuild {INDEX}: {error}") from error
        if task_id in moves:
            del moves[task_id]
            record_moves(root, original, moves)
        return plan

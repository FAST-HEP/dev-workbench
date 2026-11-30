"""Prepare issue drafts and link tasks to issues in the local workspace."""

import os
import re
import stat
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .planning import (
    TASKS,
    index_reference,
    index_table_bounds,
    local_target,
    task_folder,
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
        cells = re.split(r"(?<!\\)\|", lines[number], maxsplit=3)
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
    target = local_target(tasks, reference)
    if target is not None and target.is_dir():
        seed = target / "seed.md"
        if seed.is_file():
            target = seed
        else:
            notes = list(target.glob("*.md"))
            if len(notes) != 1:
                raise ValueError(f"Link the task's main Markdown note directly in the index for {task_id}.")
            target = notes[0]
    if (target is None or target.is_symlink() or not target.is_file()
            or target.suffix.lower() != ".md" or not target.resolve().is_relative_to(tasks)):
        raise ValueError(f"Expected a local Markdown note for task {task_id}.")
    return target, number, cells


def task_index(root: Path) -> Path:
    tasks = root / TASKS
    index = tasks / "INDEX.md"
    if tasks.is_symlink() or not tasks.resolve().is_relative_to(root) or index.is_symlink() or not index.is_file():
        raise ValueError(f"Expected a regular local {TASKS}/INDEX.md.")
    return index


def draft_issue(root: Path, task_id: str) -> dict[str, str]:
    index = task_index(root)
    note, _, _ = indexed_task(index.parent, task_id, index.read_text(encoding="utf-8").splitlines())
    seed = note.read_text(encoding="utf-8")
    if TRACKING.search(seed):
        raise ValueError(f"Task {task_id} is already linked. Use the tracking issue for shared work.")
    title = HEADING.search(seed)
    if title is None or seed[:title.start()].strip():
        raise ValueError("Start the task note with a Markdown level-one heading for the issue title.")
    return {"id": task_id, "note": note.relative_to(root).as_posix(),
            "title": title[1].strip(), "body": seed[title.end():].strip("\r\n")}


def issue_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in {"https", "http"} and parsed.hostname and parsed.path.strip("/")
                 and parsed.username is None and not parsed.query and not parsed.fragment)
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid or any(not char.isprintable() or char.isspace() or char in "<>|\\" for char in url):
        raise ValueError("Provide an HTTP(S) issue URL without credentials, query parameters, or a fragment.")
    return url


def replace_local_text(path: Path, original: str, updated: str) -> None:
    if updated == original:
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                     prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(updated)
            stream.close()
            if path.is_symlink() or path.read_text(encoding="utf-8", newline="") != original:
                raise ValueError(f"{path.name} changed during task linking.")
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def link_task(root: Path, task_id: str, url: str) -> dict[str, str | bool]:
    url = issue_url(url)
    index = task_index(root)
    with task_write_lock(index.parent):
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

        updated_seed = seed
        if not tracking:
            title = HEADING.search(seed)
            if title is None or seed[:title.start()].strip():
                raise ValueError("Start the task note with a Markdown level-one heading before linking.")
            newline = "\r\n" if "\r\n" in seed else "\n"
            suffix = seed[title.end():]
            if suffix.lstrip("\r\n") and not suffix.startswith(newline * 2):
                suffix = newline + suffix
            updated_seed = seed[:title.end()] + newline * 2 + f"> Tracked in: {url}" + (suffix or newline)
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

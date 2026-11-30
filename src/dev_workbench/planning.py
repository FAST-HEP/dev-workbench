"""Validation and creation of workspace-local planning files."""

import os
import re
import stat
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import date
from graphlib import CycleError, TopologicalSorter
from importlib.resources import files
from pathlib import Path
from typing import TypedDict
from urllib.parse import unquote, urlsplit

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment
from yaml import YAMLError, safe_load  # type: ignore[import-untyped]

TASKS = Path(".dev/tasks")
TASK_FOLDER = re.compile(r"^\d{4}-\d{2}-\d{2}-")
INDEX_HEADER = ("Notes", "Tracked in", "Status")
INDEX_LINK = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
INDEX_PIPE = re.compile(r"(?<!\\)\|")
EMPTY_INDEX = "# Local tasks\n\n| Notes | Tracked in | Status |\n| --- | --- | --- |\n"
ISSUE_REFERENCE = re.compile(r"[^\s#]+#\d+(?:\s.*)?$")


class Diagnostic(TypedDict):
    code: str
    path: str
    message: str


class PlanningReport(TypedDict):
    index_present: bool
    roadmap_present: bool
    diagnostics: list[Diagnostic]


class RoadmapItem(TypedDict):
    id: str
    title: str
    status: str
    depends_on: list[str]
    soft_depends_on: list[str]
    blocked_by: list[str]
    ready: bool


class RoadmapReport(TypedDict):
    roadmap_present: bool
    diagnostics: list[Diagnostic]
    items: list[RoadmapItem]
    ready: list[str]


class TaskListItem(TypedDict):
    id: str | None
    title: str
    note: str | None
    status: str
    tracked_in: str | None


def add_diagnostic(diagnostics: list[Diagnostic], code: str, path: str, message: str) -> None:
    diagnostics.append({"code": code, "path": path, "message": message})


def local_target(tasks: Path, reference: str) -> Path | None:
    path = Path(reference)
    if not reference or path.is_absolute() or ".." in path.parts:
        return None
    target = tasks / path
    return target if target.resolve().is_relative_to(tasks) else None


def task_folder(reference: Path) -> Path | None:
    """Return the task directory portion of a path relative to the planning directory."""
    parts = reference.parts
    offset = 1 if parts and parts[0] == ".finished" else 0
    if len(parts) > offset and TASK_FOLDER.match(parts[offset]):
        return Path(*parts[:offset + 1])
    return None


def index_reference(notes: str) -> str | None:
    code = re.fullmatch(r"`([^`]+)`", notes.strip())
    if code:
        return code[1]
    link = INDEX_LINK.fullmatch(notes.strip())
    return unquote(link[2].split("#", 1)[0]) if link else None


def index_paths(index: Path, tasks: Path, diagnostics: list[Diagnostic]) -> set[Path]:
    indexed: set[Path] = set()
    in_table = False
    found_table = False
    for number, line in enumerate(index.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line.startswith("|"):
            in_table = False
            continue
        cells = INDEX_PIPE.split(line)
        if tuple(cell.strip() for cell in cells[1:4]) == INDEX_HEADER:
            found_table = in_table = True
            continue
        if not in_table:
            continue
        reference = index_reference(cells[1])
        if reference is None:
            continue
        target = local_target(tasks, reference)
        location = f"{TASKS}/INDEX.md:{number}"
        if target is None:
            add_diagnostic(diagnostics, "invalid-index-path", location, f"Expected a local notes path: {reference}")
            continue
        if not target.exists():
            add_diagnostic(diagnostics, "missing-index-path", location, f"Notes path is missing: {reference}")
            continue
        folder = task_folder(target.relative_to(tasks))
        if folder is not None:
            indexed.add(folder)
    if not found_table:
        add_diagnostic(diagnostics, "missing-index-table", f"{TASKS}/INDEX.md",
                       "Expected an index table with Notes, Tracked in, and Status columns.")
    return indexed


def string_list(node, field: str, location: str, diagnostics: list[Diagnostic]) -> list[str]:
    values = node.get(field, [])
    if isinstance(values, list) and all(isinstance(value, str) and value for value in values):
        return values
    add_diagnostic(diagnostics, "invalid-roadmap-field", location, f"{field} must be a list of strings.")
    return []


def check_roadmap(root: Path, roadmap: Path, indexed: set[Path], diagnostics: list[Diagnostic]) -> list[RoadmapItem]:
    tasks = roadmap.parent
    path = roadmap.relative_to(root).as_posix()
    try:
        graph = safe_load(roadmap.read_text(encoding="utf-8"))
    except YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        if mark is not None:
            path += f":{mark.line + 1}"
        add_diagnostic(diagnostics, "invalid-roadmap-yaml", path, "Could not parse the roadmap YAML.")
        return []
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    if not isinstance(nodes, dict):
        add_diagnostic(diagnostics, "invalid-roadmap", path, "Expected a roadmap with a nodes mapping.")
        return []
    sorter: TopologicalSorter[str] = TopologicalSorter()
    items: dict[str, RoadmapItem] = {}
    for name, node in nodes.items():
        if not isinstance(name, str) or not isinstance(node, dict):
            add_diagnostic(diagnostics, "invalid-roadmap-node", path, "Expected named roadmap node mappings.")
            continue
        location = f"{path} ({name})"
        sorter.add(name)
        status = node.get("status", "open")
        title = node.get("title")
        hard = string_list(node, "depends_on", location, diagnostics)
        soft = string_list(node, "soft_depends_on", location, diagnostics)
        items[name] = {
            "id": name,
            "title": title if isinstance(title, str) and title.strip() else name,
            "status": status if isinstance(status, str) else "unknown",
            "depends_on": hard,
            "soft_depends_on": soft,
            "blocked_by": [],
            "ready": False,
        }
        for dependency in (*hard, *soft):
            if dependency not in nodes:
                add_diagnostic(diagnostics, "unknown-dependency", location, f"Unknown dependency: {dependency}")
            else:
                sorter.add(name, dependency)
        for source in string_list(node, "sources", location, diagnostics):
            if source.startswith(("https://", "http://")) or ISSUE_REFERENCE.fullmatch(source):
                continue
            target = local_target(tasks, source)
            if target is None or not target.exists():
                workspace_target = local_target(root, source)
                if workspace_target is None or not workspace_target.exists():
                    add_diagnostic(diagnostics, "missing-roadmap-source", location,
                                   f"Local source path is missing or invalid: {source}")
                    continue
                target = workspace_target
            folder = task_folder(target.relative_to(tasks)) if target.is_relative_to(tasks) else None
            if folder is not None and folder not in indexed:
                add_diagnostic(diagnostics, "unindexed-roadmap-source", location, f"Source task is not indexed: {source}")
    try:
        order = list(sorter.static_order())
    except CycleError as error:
        cycle = " -> ".join(error.args[1])
        add_diagnostic(diagnostics, "dependency-cycle", path, f"Dependency cycle: {cycle}")
        return []
    if diagnostics:
        return []
    for item in items.values():
        item["blocked_by"] = [dependency for dependency in item["depends_on"] if items[dependency]["status"] != "done"]
        item["ready"] = item["status"] in {"open", "in_progress"} and not item["blocked_by"]
    return [items[name] for name in order]


def inspect_planning(root: Path) -> tuple[PlanningReport, list[RoadmapItem]]:
    tasks = root / TASKS
    diagnostics: list[Diagnostic] = []
    index = tasks / "INDEX.md"
    roadmap = tasks / "roadmap.yaml"
    report: PlanningReport = {"index_present": False, "roadmap_present": False, "diagnostics": diagnostics}
    if tasks.is_symlink() or not tasks.resolve().is_relative_to(root):
        add_diagnostic(diagnostics, "invalid-task-directory", TASKS.as_posix(), "Expected a workspace-local tasks directory.")
        return report, []
    for file in (index, roadmap):
        if file.is_symlink() or (file.exists() and not file.is_file()):
            add_diagnostic(diagnostics, "invalid-planning-file", str(file.relative_to(root)), "Expected a regular local file.")
    report["index_present"] = index.is_file() and not index.is_symlink()
    report["roadmap_present"] = roadmap.is_file() and not roadmap.is_symlink()
    indexed = index_paths(index, tasks, diagnostics) if report["index_present"] else set()
    for parent in (tasks, tasks / ".finished"):
        if parent.is_symlink() or not parent.is_dir():
            continue
        for child in sorted(parent.iterdir()):
            folder = child.relative_to(tasks)
            if child.is_symlink() or not child.is_dir() or task_folder(folder) is None or folder in indexed:
                continue
            add_diagnostic(diagnostics, "unindexed-task", f"{TASKS}/{folder}", "Task directory has no index entry.")
    items = check_roadmap(root, roadmap, indexed, diagnostics) if report["roadmap_present"] else []
    return report, items


def check_planning(root: Path) -> PlanningReport:
    report, _ = inspect_planning(root)
    return report


def show_roadmap(root: Path) -> RoadmapReport:
    report, items = inspect_planning(root)
    return {
        "roadmap_present": report["roadmap_present"],
        "diagnostics": report["diagnostics"],
        "items": items,
        "ready": [item["id"] for item in items if item["ready"]],
    }


def index_table_bounds(lines: list[str]) -> tuple[int, int, int]:
    headers = [
        number for number, line in enumerate(lines)
        if line.lstrip().startswith("|")
        and tuple(cell.strip() for cell in line.split("|")[1:4]) == INDEX_HEADER
    ]
    if len(headers) != 1:
        raise ValueError(f"Expected one Notes, Tracked in, and Status table in {TASKS}/INDEX.md.")
    header = headers[0]
    separator = lines[header + 1].strip() if header + 1 < len(lines) else ""
    if not re.fullmatch(r"\|(?:\s*:?-+:?\s*\|){3}", separator):
        raise ValueError(f"The {TASKS}/INDEX.md table needs a Markdown separator row.")
    end = header + 2
    while end < len(lines) and lines[end].lstrip().startswith("|"):
        end += 1
    return header, header + 2, end


def task_index(root: Path, *, allow_missing: bool = False) -> Path:
    tasks = root / TASKS
    index = tasks / "INDEX.md"
    if (tasks.is_symlink() or not tasks.resolve().is_relative_to(root) or index.is_symlink()
            or (tasks.exists() and not tasks.is_dir())
            or (not index.is_file() and (not allow_missing or index.exists()))):
        raise ValueError(f"Expected a regular local {TASKS}/INDEX.md.")
    return index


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


def tracking_reference(value: str) -> str | None:
    link = INDEX_LINK.fullmatch(value)
    target = link[2] if link else value.removeprefix("<").removesuffix(">")
    if re.fullmatch(r"[\w./-]+#\d+", target):
        return target
    try:
        return issue_url(target)
    except ValueError:
        return None


def list_tasks(root: Path) -> list[TaskListItem]:
    index = task_index(root, allow_missing=True)
    if not index.exists():
        return []
    content = index.read_text(encoding="utf-8")
    if not content.strip():
        return []
    lines = content.splitlines()
    _, start, end = index_table_bounds(lines)
    items: list[TaskListItem] = []
    for number in range(start, end):
        cells = INDEX_PIPE.split(lines[number])
        if len(cells) < 4:
            raise ValueError(f"Expected three columns in {TASKS}/INDEX.md:{number + 1}.")
        notes, tracked, status = (cell.strip().replace(r"\|", "|") for cell in cells[1:4])
        reference = index_reference(notes)
        target = local_target(index.parent, reference) if reference is not None else None
        if reference is not None and target is None:
            raise ValueError(f"Expected a local notes path in {TASKS}/INDEX.md:{number + 1}.")
        folder = task_folder(target.relative_to(index.parent)) if target is not None else None
        label = INDEX_LINK.fullmatch(notes)
        items.append({
            "id": folder.name if folder is not None else None,
            "title": label[1] if label else (reference if reference is not None else notes),
            "note": target.relative_to(root).as_posix() if target is not None else None,
            "status": status,
            "tracked_in": tracking_reference(tracked),
        })
    return items


def insert_index_row(index: str, row: str) -> str:
    lines = (index if index.strip() else EMPTY_INDEX).splitlines(keepends=True)
    header, _, end = index_table_bounds(lines)
    newline = "\r\n" if lines[header].endswith("\r\n") else "\n"
    prefix = "".join(lines[:end])
    if not prefix.endswith("\n"):
        prefix += newline
    return prefix + row + newline + "".join(lines[end:])


def write_task(root: Path, tasks: Path, task_id: str, seed: str, repository: str | None) -> dict[str, str | None]:
    index = tasks / "INDEX.md"
    note = tasks / task_id / "seed.md"
    relative_note = note.relative_to(root).as_posix()
    if note.parent.exists() or note.parent.is_symlink():
        raise ValueError(f"Task already exists: {task_id}. Choose a different title.")
    if index.is_symlink() or (index.exists() and not index.is_file()):
        raise ValueError(f"Expected {TASKS}/INDEX.md to be a regular local file.")
    original = index.read_text(encoding="utf-8", newline="") if index.is_file() else None
    row = f"| [{task_id}]({task_id}/seed.md) | | Seed |"
    updated = insert_index_row(original or "", row)
    if original is not None and f"{task_id}/seed.md)" in original:
        raise ValueError(f"Task already exists in the index: {task_id}.")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=tasks,
                                     prefix=".INDEX.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(updated)
            stream.close()
            if original is not None:
                temporary.chmod(stat.S_IMODE(index.stat().st_mode))
            note.parent.mkdir()
            try:
                with note.open("x", encoding="utf-8") as output:
                    output.write(seed)
                current = index.read_text(encoding="utf-8", newline="") if index.is_file() else None
                if index.is_symlink() or current != original:
                    raise ValueError("The index changed during task creation.")
                os.replace(temporary, index)
            except (OSError, ValueError) as error:
                raise ValueError(
                    f"Could not finish creating {relative_note}: {error} "
                    "Check the task folder and add its index row if the seed was written."
                ) from error
        finally:
            temporary.unlink(missing_ok=True)
    return {"id": task_id, "note": relative_note, "index": index.relative_to(root).as_posix(), "repository": repository}


def render_task_seed(root: Path, template_path: str | None, **context: str | None) -> str:
    if template_path is None:
        source = files("dev_workbench").joinpath("templates", "task-seed.md.jinja").read_text(encoding="utf-8")
    else:
        path = local_target(root, template_path)
        if path is None or not path.is_file():
            raise ValueError("task.seed_template must name an existing file inside the workspace.")
        source = path.read_text(encoding="utf-8")
    environment = SandboxedEnvironment(undefined=StrictUndefined, keep_trailing_newline=True)
    try:
        return environment.from_string(source).render(**context)
    except TemplateError as error:
        raise ValueError(f"Could not render the task seed template: {error}") from error


def create_task(
    root: Path, title: str, repository: str | None, template_path: str | None = None,
) -> dict[str, str | None]:
    title = title.strip()
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")
    if not slug or not title.isprintable():
        raise ValueError("Provide a single-line task title with letters or numbers usable in a folder name.")
    if len(slug) > 120:
        raise ValueError("Choose a shorter task title.")
    created = date.today().isoformat()
    task_id = f"{created}-{slug}"
    seed = render_task_seed(root, template_path, title=title, task_id=task_id, date=created, repository=repository)
    tasks = root / TASKS
    if tasks.is_symlink() or not tasks.resolve().is_relative_to(root) or (tasks.exists() and not tasks.is_dir()):
        raise ValueError("Expected a workspace-local tasks directory.")
    tasks.mkdir(parents=True, exist_ok=True)
    with task_write_lock(tasks):
        return write_task(root, tasks, task_id, seed, repository)


@contextmanager
def task_write_lock(tasks: Path):
    lock = tasks / ".task-new.lock"
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise ValueError(
            f"Another task update holds {TASKS}/.task-new.lock. "
            "If a previous run stopped, check its seed and index before removing the stale lock."
        ) from error
    try:
        yield
    finally:
        lock.rmdir()

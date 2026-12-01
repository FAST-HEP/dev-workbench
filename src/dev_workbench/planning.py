"""Validation and creation of workspace-local planning files."""

import fcntl
import os
import re
import stat
import tempfile
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from importlib.resources import files
from pathlib import Path
from typing import NotRequired, TypedDict
from urllib.parse import quote, unquote, urlsplit

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment
from yaml import SafeLoader, YAMLError, load, safe_dump  # type: ignore[import-untyped]

TASKS = Path(".dev/tasks")
TASK_FOLDER = re.compile(r"^\d{4}-\d{2}-\d{2}-")
INDEX_HEADER = ("Notes", "Tracked in", "Status")
INDEX_LINK = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
INDEX_PIPE = re.compile(r"(?<!\\)\|")
EMPTY_INDEX = "# Local tasks\n\n| Notes | Tracked in | Status |\n| --- | --- | --- |\n"
ROADMAP = TASKS / "roadmap.yaml"
INDEX = TASKS / "INDEX.md"
TASK_STATES = ("open", "in_progress", "done")
PRIORITIES = ("high", "medium", "low")
SIZES = ("S", "M", "L", "XL")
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

    state: NotRequired[str]
    created_on: NotRequired[str | None]
    priority: NotRequired[str | None]
    milestone: NotRequired[str | None]
    size: NotRequired[str | None]
    affected_repos: NotRequired[list[str]]


class TaskSort(StrEnum):
    OLDEST = "oldest"
    NEWEST = "newest"
    PRIORITY = "priority"
    MILESTONE = "milestone"
    SIZE = "size"


def read_local_text(path: Path) -> str | None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Expected a regular local file: {path}")
    return path.read_text(encoding="utf-8", newline="") if path.is_file() else None


def replace_local_text(path: Path, original: str | None, updated: str) -> None:
    if read_local_text(path) != original:
        raise ValueError(f"{path.name} changed during the planning update.")
    if updated == original:
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                     prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(updated)
            stream.close()
            if original is not None:
                temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            if read_local_text(path) != original:
                raise ValueError(f"{path.name} changed during the planning update.")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def roadmap_text(root: Path) -> str | None:
    tasks = root / TASKS
    if tasks.is_symlink() or not tasks.resolve().is_relative_to(root) or (tasks.exists() and not tasks.is_dir()):
        raise ValueError("Expected a workspace-local tasks directory.")
    return read_local_text(root / ROADMAP)


class RoadmapLoader(SafeLoader):  # type: ignore[misc]
    def construct_mapping(self, node, deep=False):
        if isinstance(node.value, list):
            seen = set()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                key = (key_node.value if key_node.tag == "tag:yaml.org,2002:value"
                       else self.construct_object(key_node, deep=deep))
                try:
                    if key in seen:
                        raise YAMLError("Duplicate key in the roadmap.")
                    seen.add(key)
                except TypeError as error:
                    raise YAMLError("Invalid key in the roadmap.") from error
        return super().construct_mapping(node, deep=deep)


def parse_roadmap(content: str) -> dict:
    graph = load(content, Loader=RoadmapLoader)
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), dict):
        raise ValueError("Expected a roadmap with a nodes mapping.")
    return graph


def load_roadmap(root: Path) -> tuple[str | None, dict]:
    content = roadmap_text(root)
    if content is None:
        return None, {"nodes": {}}
    try:
        return content, parse_roadmap(content)
    except YAMLError as error:
        raise ValueError(f"Could not parse {ROADMAP}.") from error


@dataclass
class TaskDocument:
    root: Path
    original: str | None
    graph: dict

    @property
    def tasks(self) -> dict[str, dict]:
        return self.graph["tasks"]

    def save(self) -> None:
        validate_task_records(self.root, self.tasks)
        replace_local_text(self.root / ROADMAP, self.original,
                           safe_dump(self.graph, sort_keys=False, allow_unicode=True))

    def render_index(self) -> bool:
        index = task_index(self.root, allow_missing=True)
        original = read_local_text(index)
        updated = render_task_index(self.tasks)
        replace_local_text(index, original, updated)
        return original != updated


def task_document(root: Path) -> TaskDocument | None:
    original, graph = load_roadmap(root)
    if "tasks" not in graph:
        return None
    validate_task_records(root, graph["tasks"])
    return TaskDocument(root, original, graph)


def require_task_document(root: Path) -> TaskDocument:
    document = task_document(root)
    if document is None:
        raise ValueError(f"Expected a tasks mapping in {ROADMAP}. See 'dev planning migrate --preview'.")
    return document


def validate_task_records(root: Path, records: object) -> None:
    if not isinstance(records, dict):
        raise ValueError("Expected a tasks mapping.")
    for task_id, record in records.items():
        if (not isinstance(task_id, str) or not task_id or task_id in {".", ".."}
                or not task_id.isprintable() or any(char in task_id for char in "/\\")
                or not isinstance(record, dict)):
            raise ValueError("Expected named task mappings with local task IDs.")
        try:
            if not isinstance(record.get("title"), str) or not record["title"].strip():
                raise ValueError("title must be a nonempty string.")
            if record.get("state") not in TASK_STATES:
                raise ValueError("state must be open, in_progress, or done.")
            for key in ("title", "note", "status_detail", "tracked_in", "tracking_detail", "priority",
                        "milestone", "size", "repository"):
                value = record.get(key)
                if value is not None and (not isinstance(value, str) or not value.strip() or not value.isprintable()):
                    raise ValueError(f"{key} must be a nonempty single-line string.")
            note = record.get("note")
            if note is not None:
                target = local_target(root, note)
                if target is None or target == root / TASKS or not target.is_relative_to(root / TASKS):
                    raise ValueError("note must be a path within .dev/tasks.")
            if record.get("tracked_in") is not None and tracking_reference(record["tracked_in"]) != record["tracked_in"]:
                raise ValueError("tracked_in must be an issue URL or repository issue reference.")
            for key, choices in (("priority", PRIORITIES), ("size", SIZES)):
                if record.get(key) is not None and record[key] not in choices:
                    raise ValueError(f"{key} must be one of {', '.join(choices)}.")
            created = record.get("created_on")
            if created is not None and date.fromisoformat(str(created)).isoformat() != str(created):
                raise ValueError("created_on must be an ISO calendar date.")
            repos = record.get("affected_repos", [])
            if (not isinstance(repos, list)
                    or any(not isinstance(repo, str) or not repo.strip() or not repo.isprintable() for repo in repos)
                    or len(repos) != len(set(repos))):
                raise ValueError("affected_repos must list distinct repository paths.")
        except ValueError as error:
            raise ValueError(f"Task {task_id}: {error}") from error


def sort_tasks(items: list[TaskListItem], order: TaskSort) -> list[TaskListItem]:
    dated = sorted((item for item in items if item["created_on"]), key=lambda item: item["id"] or "")
    undated = sorted((item for item in items if not item["created_on"]), key=lambda item: item["id"] or "")
    dated.sort(key=lambda item: item["created_on"] or "", reverse=order == TaskSort.NEWEST)
    ordered = dated + undated
    if order == TaskSort.PRIORITY:
        ordered.sort(key=lambda item: PRIORITIES.index(item["priority"]) if item["priority"] else len(PRIORITIES))
    elif order == TaskSort.SIZE:
        ordered.sort(key=lambda item: SIZES.index(item["size"]) if item["size"] else len(SIZES))
    elif order == TaskSort.MILESTONE:
        ordered.sort(key=lambda item: (item["milestone"] is None, (item["milestone"] or "").casefold()))
    return ordered


def yaml_task_item(task_id: str, record: dict) -> TaskListItem:
    state = record["state"]
    created = record.get("created_on")
    return {
        "id": task_id, "title": record["title"], "note": record.get("note"),
        "status": record.get("status_detail") or state.replace("_", " ").capitalize(),
        "tracked_in": record.get("tracked_in"), "state": state,
        "created_on": str(created) if created is not None else None, "priority": record.get("priority"),
        "milestone": record.get("milestone"), "size": record.get("size"),
        "affected_repos": record.get("affected_repos", []),
    }


def render_task_index(records: dict[str, dict]) -> str:
    items = sort_tasks([yaml_task_item(task_id, record) for task_id, record in records.items()], TaskSort.OLDEST)
    show_repos = any(item["affected_repos"] for item in items)
    header = EMPTY_INDEX
    if show_repos:
        header = header.replace("Status |", "Status | Affected repositories |").replace(
            "| --- | --- | --- |", "| --- | --- | --- | --- |")
    rows = []
    for item in items:
        task_id = item["id"]
        assert task_id is not None
        title = re.sub(r"([\[\]<>])", r"\\\1", item["title"])
        if item["note"] is not None:
            target = quote(Path(item["note"]).relative_to(TASKS).as_posix(), safe="/")
            title = f"[{title}]({target})"
        primary = item["tracked_in"] or ""
        detail = records[task_id].get("tracking_detail")
        tracked = f"<{primary}>" if primary.startswith(("http://", "https://")) else primary
        if detail and tracking_reference(detail) == primary:
            tracked = detail
        elif detail:
            tracked = f"{tracked} (legacy: {detail})" if tracked else detail
        cells = [title, tracked, item["status"]]
        if show_repos:
            cells.append(", ".join(item["affected_repos"]))
        rows.append("| " + " | ".join(cell.replace("|", r"\|") for cell in cells) + " |\n")
    return header + "".join(rows)


def save_task_document(document: TaskDocument) -> None:
    document.save()
    try:
        document.render_index()
    except (OSError, ValueError) as error:
        raise ValueError(f"Saved {ROADMAP}. Could not regenerate {INDEX}: {error} "
                         "Run 'dev planning render-index' to repair the index.") from error


def regenerate_index(root: Path) -> dict[str, str | bool]:
    tasks = root / TASKS
    require_task_document(root)
    with task_write_lock(tasks):
        changed = require_task_document(root).render_index()
    return {"index": INDEX.as_posix(), "changed": changed}


def edit_task(root: Path, task_id: str, changes: dict) -> TaskListItem:
    require_task_document(root)
    with task_write_lock(root / TASKS):
        document = require_task_document(root)
        if task_id not in document.tasks:
            raise ValueError(f"Unknown task: {task_id}.")
        record = document.tasks[task_id] = document.tasks[task_id].copy()
        if "state" in changes and changes["state"] != record["state"] and "status_detail" not in changes:
            record.pop("status_detail", None)
        for key, value in changes.items():
            if value is None or value == []:
                record.pop(key, None)
            else:
                record[key] = value
        save_task_document(document)
        return yaml_task_item(task_id, record)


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


def roadmap_source(root: Path, source: str) -> Path | None:
    if source.startswith(("https://", "http://")) or ISSUE_REFERENCE.fullmatch(source):
        return None
    for base in (root / TASKS, root):
        target = local_target(base, source)
        if target is not None and target.exists():
            return target
    raise ValueError(f"Local source path is missing or invalid: {source}")


def linked_node_status(states: list[str]) -> str:
    if all(state == "done" for state in states):
        return "done"
    if "in_progress" in states:
        return "in_progress"
    return "on_hold" if "done" in states else "open"


def roadmap_items(
    root: Path, graph: dict, indexed: set[Path], diagnostics: list[Diagnostic],
) -> list[RoadmapItem]:
    tasks = root / TASKS
    path = ROADMAP.as_posix()
    nodes = graph["nodes"]
    records = graph.get("tasks")
    sorter: TopologicalSorter[str] = TopologicalSorter()
    items: dict[str, RoadmapItem] = {}
    for name, node in nodes.items():
        if not isinstance(name, str) or not isinstance(node, dict):
            add_diagnostic(diagnostics, "invalid-roadmap-node", path, "Expected named roadmap node mappings.")
            continue
        location = f"{path} ({name})"
        sorter.add(name)
        status = node.get("status", "open")
        if records is not None:
            links = string_list(node, "tasks", location, diagnostics)
            missing = [task_id for task_id in links if task_id not in records]
            for task_id in missing:
                add_diagnostic(diagnostics, "unknown-task", location, f"Unknown linked task: {task_id}")
            if links and not missing:
                status = linked_node_status([records[task_id]["state"] for task_id in links])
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
            try:
                target = roadmap_source(root, source)
            except ValueError as error:
                add_diagnostic(diagnostics, "missing-roadmap-source", location, str(error))
                continue
            if target is None:
                continue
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


def yaml_task_paths(root: Path, records: dict, diagnostics: list[Diagnostic]) -> set[Path]:
    indexed = set()
    for task_id, record in records.items():
        if (note := record.get("note")) is None:
            continue
        if not (root / note).exists():
            add_diagnostic(diagnostics, "missing-task-note", note, f"Note for task {task_id} is missing.")
            continue
        folder = task_folder(Path(note).relative_to(TASKS))
        if folder is not None:
            indexed.add(folder)
    return indexed


def inspect_planning(
    root: Path, *, check_index: bool = True, repositories: set[str] | None = None,
) -> tuple[PlanningReport, list[RoadmapItem]]:
    tasks = root / TASKS
    diagnostics: list[Diagnostic] = []
    index = root / INDEX
    roadmap = root / ROADMAP
    report: PlanningReport = {"index_present": False, "roadmap_present": False, "diagnostics": diagnostics}
    if tasks.is_symlink() or not tasks.resolve().is_relative_to(root):
        add_diagnostic(diagnostics, "invalid-task-directory", TASKS.as_posix(), "Expected a workspace-local tasks directory.")
        return report, []
    report["index_present"] = index.is_file() and not index.is_symlink()
    report["roadmap_present"] = roadmap.is_file() and not roadmap.is_symlink()
    graph = None
    if roadmap.is_symlink() or (roadmap.exists() and not roadmap.is_file()):
        add_diagnostic(diagnostics, "invalid-planning-file", ROADMAP.as_posix(), "Expected a regular local file.")
    elif report["roadmap_present"]:
        try:
            graph = parse_roadmap(roadmap.read_text(encoding="utf-8"))
            if "tasks" in graph:
                validate_task_records(root, graph["tasks"])
        except YAMLError as error:
            mark = getattr(error, "problem_mark", None)
            location = f"{ROADMAP}:{mark.line + 1}" if mark is not None else ROADMAP.as_posix()
            add_diagnostic(diagnostics, "invalid-roadmap-yaml", location, "Could not parse the roadmap YAML.")
        except ValueError as error:
            add_diagnostic(diagnostics, "invalid-roadmap", ROADMAP.as_posix(), str(error))
            return report, []
    records = graph.get("tasks") if graph is not None else None
    if records is None or check_index:
        if index.is_symlink() or (index.exists() and not index.is_file()):
            add_diagnostic(diagnostics, "invalid-planning-file", INDEX.as_posix(), "Expected a regular local file.")
        elif records is not None and read_local_text(index) != render_task_index(records):
            code = "stale-task-index" if report["index_present"] else "missing-task-index"
            add_diagnostic(diagnostics, code, INDEX.as_posix(),
                           "Run 'dev planning render-index' to regenerate the index from YAML.")
    if records is None:
        indexed = index_paths(index, tasks, diagnostics) if report["index_present"] else set()
    else:
        indexed = yaml_task_paths(root, records, diagnostics)
        if repositories is not None:
            for task_id, record in records.items():
                for repo in record.get("affected_repos", []):
                    if repo not in repositories:
                        add_diagnostic(diagnostics, "unknown-affected-repo", f"{ROADMAP} ({task_id})",
                                       f"Affected repository is outside the accepted inventory: {repo}")
    for parent in (tasks, tasks / ".finished"):
        if parent.is_symlink() or not parent.is_dir():
            continue
        for child in sorted(parent.iterdir()):
            folder = child.relative_to(tasks)
            if child.is_symlink() or not child.is_dir() or task_folder(folder) is None or folder in indexed:
                continue
            message = "Task directory has no index entry." if records is None else "Task directory has no YAML task record."
            add_diagnostic(diagnostics, "unindexed-task", f"{TASKS}/{folder}", message)
    items = roadmap_items(root, graph, indexed, diagnostics) if graph is not None else []
    return report, items


def check_planning(root: Path, repositories: set[str] | None = None) -> PlanningReport:
    report, _ = inspect_planning(root, repositories=repositories)
    return report


def show_roadmap(root: Path) -> RoadmapReport:
    report, items = inspect_planning(root, check_index=False)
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


def is_seed_task(record: dict) -> bool:
    return record["state"] == "open" and (record.get("status_detail") or "").casefold() == "seed"


def list_tasks(
    root: Path, order: TaskSort | None = None, affected_repo: str | None = None, *,
    states: tuple[str, ...] | None = None, seed_only: bool = False,
) -> list[TaskListItem]:
    document = task_document(root)
    if document is None:
        if order is not None or affected_repo is not None or states is not None or seed_only:
            raise ValueError("Task filters and sorting require the YAML planning format.")
        index = task_index(root, allow_missing=True)
        return [item for item, _ in legacy_task_rows(root, read_local_text(index))]
    selected_states = ("open", "in_progress") if states is None else states
    items = [yaml_task_item(task_id, record) for task_id, record in document.tasks.items()
             if record["state"] in selected_states
             and (not seed_only or is_seed_task(record))
             and (affected_repo is None or affected_repo in record.get("affected_repos", []))]
    return sort_tasks(items, order or TaskSort.OLDEST)


def legacy_task_rows(root: Path, content: str | None) -> list[tuple[TaskListItem, str]]:
    index = root / INDEX
    if content is None:
        return []
    if not content.strip():
        return []
    lines = content.splitlines()
    _, start, end = index_table_bounds(lines)
    items: list[tuple[TaskListItem, str]] = []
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
        items.append(({
            "id": folder.name if folder is not None else None,
            "title": label[1] if label else (reference if reference is not None else notes),
            "note": target.relative_to(root).as_posix() if target is not None else None,
            "status": status,
            "tracked_in": tracking_reference(tracked),
        }, tracked))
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


def task_slug(title: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")


def create_task(
    root: Path, title: str, repository: str | None, template_path: str | None = None,
    affected_repos: list[str] | None = None,
) -> dict[str, str | None]:
    title = title.strip()
    slug = task_slug(title)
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
        document = task_document(root)
        if document is None:
            index = task_index(root, allow_missing=True)
            if roadmap_text(root) is None and not index.exists():
                document = TaskDocument(root, None, {"nodes": {}, "tasks": {}})
            else:
                if affected_repos:
                    raise ValueError("Affected repositories require the YAML planning format.")
                return write_task(root, tasks, task_id, seed, repository)
        note = tasks / task_id / "seed.md"
        relative_note = note.relative_to(root).as_posix()
        if task_id in document.tasks or note.parent.is_symlink():
            raise ValueError(f"Task already exists: {task_id}. Choose a different title.")
        resume_seed = note.parent.is_dir() and not note.is_symlink() and read_local_text(note) == seed
        if note.parent.exists() and not resume_seed:
            raise ValueError(f"Task already exists: {task_id}. Choose a different title.")
        record: dict = {"title": title, "note": relative_note, "state": "open", "status_detail": "Seed",
                  "created_on": created}
        if repository is not None:
            record["repository"] = repository
        if affected_repos:
            record["affected_repos"] = affected_repos
        document.tasks[task_id] = record
        validate_task_records(root, document.tasks)
        try:
            if not resume_seed:
                note.parent.mkdir()
                with note.open("x", encoding="utf-8") as output:
                    output.write(seed)
            save_task_document(document)
        except (OSError, ValueError) as error:
            raise ValueError(f"Could not finish creating {relative_note}: {error}") from error
        return {"id": task_id, "note": relative_note, "index": INDEX.as_posix(), "repository": repository}


@contextmanager
def task_write_lock(tasks: Path):
    lock = tasks / ".planning.lock"
    descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f"Expected a regular lock file under {TASKS}.")
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Another local planning update is running.") from error
        yield

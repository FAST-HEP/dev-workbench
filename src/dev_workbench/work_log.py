"""Store and read workspace checkpoint logs."""

import fcntl
import gzip
import html
import json
import os
import re
import stat
import zlib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import NotRequired, TypedDict, cast

from .planning import replace_local_text
from .workspace import checkout_path

LOG = Path(".dev/log")
RECENT_DAYS = 7
DAILY_FILE = re.compile(r"(\d{4}-\d{2}-\d{2})\.jsonl(?:\.gz)?")
METADATA = ("commands", "tools", "skills")


class GitReference(TypedDict):
    repository: str
    commit: str


class Entry(TypedDict):
    timestamp: str
    summary: str
    task: NotRequired[str]
    commands: NotRequired[list[str]]
    tools: NotRequired[list[str]]
    skills: NotRequired[list[str]]
    refs: NotRequired[list[GitReference]]


def utc_now() -> datetime:
    return datetime.now(UTC)


def log_directory(root: Path) -> Path:
    directory = root / LOG
    if directory.resolve() != directory or (directory.exists() and not directory.is_dir()):
        raise ValueError(f"Expected a workspace-local directory at {LOG}.")
    return directory


@contextmanager
def write_lock(directory: Path) -> Iterator[None]:
    directory.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(directory / ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "wb") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ValueError("Expected a regular workspace log lock.")
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def parse_day(value: str) -> date:
    try:
        day = date.fromisoformat(value)
        if value == day.isoformat():
            return day
    except ValueError:
        pass
    raise ValueError(f"Expected a date in YYYY-MM-DD format: {value!r}.")


def dated_files(directory: Path) -> list[date]:
    try:
        filenames = [path.name for path in directory.iterdir()]
    except FileNotFoundError:
        return []
    days = set()
    for name in filenames:
        if match := DAILY_FILE.fullmatch(name):
            days.add(parse_day(match[1]))
    return sorted(days, reverse=True)


def day_paths(directory: Path, day: date) -> tuple[Path, Path]:
    plain = directory / f"{day}.jsonl"
    return plain, plain.with_suffix(".jsonl.gz")


def read_file(path: Path, *, compressed: bool = False, limit: int = -1) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError(f"Expected a regular log file: {path.name}.")
            if compressed:
                with gzip.GzipFile(fileobj=stream) as archive:
                    return archive.read(limit)
            return stream.read(limit)
    except (OSError, EOFError, zlib.error) as error:
        raise ValueError(f"Could not read log file {path.name}.") from error


def day_contents(directory: Path, day: date) -> bytes:
    plain, archived = day_paths(directory, day)
    data = read_file(plain)
    if data is None:
        return read_file(archived, compressed=True) or b""
    if archived.exists() or archived.is_symlink():
        archive = read_file(archived, compressed=True)
        if archive is not None and archive != data:
            raise ValueError(f"Plain and compressed logs for {day} differ.")
    return data


def single_line(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def day_entries(directory: Path, day: date) -> list[Entry]:
    records: list[Entry] = []
    for line_number, line in enumerate(day_contents(directory, day).split(b"\n"), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            if not isinstance(entry, dict) or not all(single_line(entry.get(key)) for key in ("timestamp", "summary")):
                raise ValueError
            timestamp = datetime.fromisoformat(entry["timestamp"])
            if timestamp.utcoffset() != UTC.utcoffset(timestamp) or timestamp.date() != day:
                raise ValueError
            if "task" in entry and not single_line(entry["task"]):
                raise ValueError
            for key in METADATA:
                if key in entry and (not isinstance(entry[key], list) or not all(map(single_line, entry[key]))):
                    raise ValueError
            if "refs" in entry and (
                not isinstance(entry["refs"], list)
                or not all(isinstance(ref, dict) and all(single_line(ref.get(key)) for key in ("repository", "commit"))
                           for ref in entry["refs"])
            ):
                raise ValueError
        except ValueError as error:
            raise ValueError(f"Invalid log entry in {day}.jsonl at line {line_number}.") from error
        records.append(cast(Entry, entry))
    return records


def append_entry(
    root: Path, config: Mapping, summary: str, *, task: str | None, commands: list[str],
    tools: list[str], skills: list[str], refs: list[str],
) -> Entry:
    values = [summary, *commands, *tools, *skills]
    if task is not None:
        values.append(task)
    if not all(map(single_line, values)):
        raise ValueError("Log fields must contain nonempty single-line text.")
    references: list[GitReference] = []
    if refs:
        repositories = {repo["path"] for repo in config.get("repositories", [])}
        for value in refs:
            repository, _, commit = value.rpartition("=")
            if (not single_line(repository) or (repository != "." and repository not in repositories)
                    or not re.fullmatch(r"[0-9a-fA-F]{7,64}", commit)):
                raise ValueError("Git references must use REPOSITORY=COMMIT with an accepted repository path or '.'.")
            if repository != ".":
                checkout_path(root, repository)
            references.append({"repository": repository, "commit": commit.lower()})

    directory = log_directory(root)
    with write_lock(directory):
        timestamp = utc_now()
        entry: Entry = {"timestamp": timestamp.isoformat(timespec="microseconds").replace("+00:00", "Z"),
                        "summary": summary.strip()}
        if task is not None:
            entry["task"] = task.strip()
        if commands:
            entry["commands"] = [value.strip() for value in commands]
        if tools:
            entry["tools"] = [value.strip() for value in tools]
        if skills:
            entry["skills"] = [value.strip() for value in skills]
        if references:
            entry["refs"] = references
        plain, archived = day_paths(directory, timestamp.date())
        if archived.exists() or archived.is_symlink():
            raise ValueError(f"The active log day {timestamp.date()} is already compressed.")
        data = read_file(plain)
        original = data.decode("utf-8") if data is not None else None
        if original and not original.endswith("\n"):
            raise ValueError(f"The active log {plain.name} ends with an incomplete line.")
        updated = (original or "") + json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        replace_local_text(plain, original, updated)
    return entry


def recent_entries(
    root: Path, *, limit: int, task: str | None, since: date | None, until: date | None,
) -> list[Entry]:
    directory = log_directory(root)
    results: list[Entry] = []
    if since is not None and until is not None and since > until:
        raise ValueError("The start date must be on or before the end date.")
    if since == until and since is not None:
        days = [since]
    else:
        days = dated_files(directory)
    dates = 0
    for day in days:
        if since is not None and day < since:
            break
        if until is not None and day > until:
            continue
        entries = day_entries(directory, day)
        if not entries:
            continue
        dates += 1
        results.extend(entry for entry in reversed(entries) if task is None or entry.get("task") == task)
        if len(results) >= limit or (since is None and until is None and dates == RECENT_DAYS):
            break
    return results[:limit]


def compact_candidates(directory: Path, today: date) -> Iterator[tuple[date, Path, Path]]:
    dates = 0
    for day in dated_files(directory):
        plain, archive = day_paths(directory, day)
        if dates >= RECENT_DAYS and (day >= today or not (plain.exists() or plain.is_symlink())):
            continue
        first = read_file(plain, limit=1)
        if first is None:
            first = read_file(archive, compressed=True, limit=1)
        if not first or (not first.strip() and not day_contents(directory, day).strip()):
            continue
        dates += 1
        if dates > RECENT_DAYS and day < today and plain.exists():
            yield day, plain, archive


def sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def compact_day(plain: Path, archive: Path) -> None:
    data = read_file(plain)
    if data is None:
        raise ValueError("The plain log changed during compaction.")
    if read_file(archive, compressed=True) is None:
        with NamedTemporaryFile(dir=plain.parent, prefix=".compact-", delete=False) as file:
            temporary = Path(file.name)
            try:
                file.write(gzip.compress(data, mtime=0))
                file.flush()
                os.fsync(file.fileno())
                if read_file(temporary, compressed=True) != data:
                    raise ValueError("The new gzip archive could not be verified.")
                os.link(temporary, archive)
            finally:
                temporary.unlink(missing_ok=True)
    if read_file(archive, compressed=True) != data:
        raise ValueError("The existing gzip archive differs from the plain log.")
    sync_directory(plain.parent)
    if read_file(plain) != data:
        raise ValueError("The plain log changed during compaction.")
    plain.unlink()
    sync_directory(plain.parent)


def compact_logs(root: Path, *, preview: bool) -> list[dict[str, str]]:
    directory = log_directory(root)
    if not directory.exists():
        return []

    def review() -> list[dict[str, str]]:
        reports = []
        candidates = list(compact_candidates(directory, utc_now().date()))
        for day, plain, archive in candidates:
            report = {"day": day.isoformat(), "source": plain.name, "archive": archive.name, "state": "ready"}
            if not preview:
                try:
                    compact_day(plain, archive)
                    report["state"] = "compacted"
                except (ValueError, OSError) as error:
                    report.update(state="failed", reason=str(error))
            reports.append(report)
        return reports

    if preview:
        return review()
    with write_lock(directory):
        return review()


def entry_label(entry: Entry) -> str:
    task = f"[{entry['task']}] " if "task" in entry else ""
    refs = ", ".join(f"{ref['repository']}@{ref['commit']}" for ref in entry.get("refs", []))
    return f"{task}{entry['summary']}" + (f" ({refs})" if refs else "")


def compact_line(entry: Entry) -> str:
    return f"{entry['timestamp'][:16].replace('T', ' ')}Z  {entry_label(entry)}"


def markdown_report(day: date, entries: list[Entry]) -> str:
    def escape(value: str) -> str:
        return re.sub(r"([\\`*_{}\[\]|])", r"\\\1", html.escape(value, quote=False))

    lines = [f"# Workspace work log for {day} (UTC)", ""]
    if not entries:
        lines.append("No log entries.")
    for entry in entries:
        lines.append(f"- **{entry['timestamp'][11:16]}Z** {escape(entry_label(entry))}")
        for label, values in (("Commands", entry.get("commands")), ("Tools", entry.get("tools")),
                              ("Skills", entry.get("skills"))):
            if values:
                lines.append(f"  - {label} — {', '.join(map(escape, values))}")
    return "\n".join(lines)

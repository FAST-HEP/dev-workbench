"""Plan, create, and identify workspace-owned Git worktrees."""

import json
import os
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from .policy import resolve_policy, worktree_directory
from .workspace import (
    CONFIG,
    checkout_path,
    find_workspace,
    git,
    overlaps,
    status,
    validate_inventory,
)

REGISTRY = ".registry.json"
LOCK = ".add.lock"
WORKSPACE_SLOT = ".workspace"


class Record(TypedDict):
    repository: str
    branch: str
    base: str
    state: str


@dataclass(frozen=True)
class WorktreePlan:
    repository: str
    branch: str
    base: str
    path: str
    directory: Path
    source: Path
    conflicts: list[str]

    def report(self, mode: str) -> dict:
        return {
            "mode": mode,
            "repository": self.repository,
            "base": self.base,
            "branch": self.branch,
            "path": self.path,
            "conflicts": self.conflicts,
            "state": "blocked" if self.conflicts else "ready",
        }


def configured_directory(root: Path, document: Mapping) -> Path:
    directory = root / worktree_directory(document)
    if directory.resolve() != directory or not directory.is_relative_to(root):
        raise ValueError("workspace.worktree_dir must resolve directly inside the workspace.")
    if directory.exists() and not directory.is_dir():
        raise ValueError("workspace.worktree_dir is occupied by a file.")
    return directory


def read_registry(root: Path, directory: Path) -> dict[str, Record]:
    registry = directory / REGISTRY
    try:
        if registry.is_symlink():
            raise ValueError("The worktree registry must be a regular local file.")
        document = json.loads(registry.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid worktree registry: {registry}") from error

    if not isinstance(document, dict) or document.get("version") != 1 or not isinstance(document.get("entries"), dict):
        raise ValueError(f"Invalid worktree registry: {registry}")
    entries = document["entries"]
    for path, entry in entries.items():
        location = root / path
        if (Path(path).is_absolute() or ".." in Path(path).parts or not path.isprintable()
                or not location.is_relative_to(directory) or location == directory
                or not isinstance(entry, dict)
                or any(not isinstance(entry.get(key), str) for key in ("repository", "branch", "base"))
                or entry.get("state") not in ("active", "pending")):
            raise ValueError(f"Invalid worktree registry entry: {path!r}")
    return entries


def write_registry(directory: Path, entries: dict[str, Record]) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, prefix=".registry-", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump({"version": 1, "entries": entries}, file, indent=2, sort_keys=True)
            file.write("\n")
            file.close()
            os.replace(temporary, directory / REGISTRY)
        finally:
            temporary.unlink(missing_ok=True)


def repo_path(root: Path, repository: str) -> Path:
    return root if repository == "." else checkout_path(root, repository)


def git_directory(checkout: Path) -> Path | None:
    if not checkout.is_dir():
        return None
    result = git("-C", checkout, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) != 2 or Path(lines[0]).resolve() != checkout.resolve():
        return None
    return Path(lines[1]).resolve()


def git_worktree_paths(source: Path) -> set[Path]:
    result = git("-C", source, "worktree", "list", "--porcelain", "-z")
    if result.returncode:
        raise ValueError("Could not read Git's worktree list.")
    return {Path(field.removeprefix("worktree ")) for field in result.stdout.split("\0") if field.startswith("worktree ")}


def registered_in_git(source: Path | None, destination: Path) -> bool:
    if source is None or destination.resolve() != destination:
        return False
    common = git_directory(destination)
    if common is None or common != git_directory(source):
        return False
    try:
        return destination in git_worktree_paths(source)
    except ValueError:
        return False


def branch_exists(source: Path, branch: str) -> bool:
    return git("-C", source, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0


def recorded_source(root: Path, record: Record) -> Path | None:
    try:
        source = repo_path(root, record["repository"])
    except ValueError:
        return None
    return source if git_directory(source) is not None else None


def plan_worktree(root: Path, document: Mapping, repository: str, branch: str, base: str, name: str | None) -> WorktreePlan:
    policy = resolve_policy(document)
    directory = configured_directory(root, document)
    repositories = document.get("repositories", [])
    checkout_paths = validate_inventory(root, repositories)
    if overlaps(directory, checkout_paths):
        raise ValueError("workspace.worktree_dir overlaps a managed checkout.")

    if repository != ".":
        entry = next((item for item in repositories if item["path"] == repository), None)
        if entry is None:
            raise ValueError(f"Repository path is outside the accepted inventory: {repository}")
        current = status(root, entry)["state"]
        if current != "present":
            raise ValueError(f"Repository {repository} is not a matching checkout ({current}).")
        slot = Path(repository)
        if slot.parts[0] in {WORKSPACE_SLOT, REGISTRY, LOCK}:
            raise ValueError(f"Repository path uses a reserved worktree directory name: {repository}")
    else:
        slot = Path(WORKSPACE_SLOT)

    source = repo_path(root, repository)
    if git_directory(source) is None:
        raise ValueError(f"Expected a Git checkout at {repository}.")
    checked_branch = git("-C", source, "check-ref-format", "--branch", branch)
    if checked_branch.returncode or checked_branch.stdout.rstrip("\n") != branch:
        raise ValueError(f"Invalid new branch name: {branch!r}")
    revision = git("-C", source, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
    if revision.returncode:
        raise ValueError(f"Base {base!r} does not resolve to a local commit in {repository}.")

    name = branch.replace("/", "-") if name is None else name
    if not name or not name.strip() or not name.isprintable() or name in {".", ".."} or "/" in name or "\\" in name:
        raise ValueError("The worktree name must be a single directory name.")
    destination = directory / slot / name
    if destination.resolve() != destination or overlaps(destination, checkout_paths):
        raise ValueError("The worktree destination escapes its directory or overlaps a managed checkout.")
    path = destination.relative_to(root).as_posix()
    conflicts = []
    if not policy.actions["worktree.add"]:
        conflicts.append("Workspace policy denies worktree.add.")
    if branch_exists(source, branch):
        conflicts.append(f"Branch already exists: {branch}")
    if (destination.exists() or destination in git_worktree_paths(source)
            or any(parent.exists() and not parent.is_dir() for parent in destination.parents)):
        conflicts.append(f"Worktree destination is occupied: {path}")
    for other, record in read_registry(root, directory).items():
        retry = other == path and record["state"] == "pending" and (record["repository"], record["branch"]) == (repository, branch)
        if not retry and overlaps(destination, (root / other,)):
            conflicts.append(f"Worktree destination overlaps a registry entry: {other}")
    return WorktreePlan(repository, branch, revision.stdout.strip(), path, directory, source, conflicts)


@contextmanager
def registry_lock(root: Path, directory: Path):
    lock = directory / LOCK
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise ValueError(f"Another worktree update holds {lock.relative_to(root)}. Inspect worktree list before clearing a stale lock.") from error
    try:
        yield
    finally:
        lock.rmdir()


def add_worktree(
    root: Path, document: Mapping, repository: str, branch: str, base: str, name: str | None, *,
    preview: bool, before_add: Callable[[WorktreePlan], None] | None = None,
) -> dict:
    plan = plan_worktree(root, document, repository, branch, base, name)
    if preview or plan.conflicts:
        if before_add is not None and not plan.conflicts:
            before_add(plan)
        return plan.report("preview" if preview else "add")

    plan.directory.mkdir(parents=True, exist_ok=True)
    with registry_lock(root, plan.directory):
        current = tomllib.loads((root / CONFIG).read_text(encoding="utf-8"))
        updated = plan_worktree(root, current, repository, branch, base, name)
        report = updated.report("add")
        if (updated.directory, updated.source, updated.path, updated.base) != (plan.directory, plan.source, plan.path, plan.base):
            report["conflicts"].append("The worktree plan changed. Review it again before applying.")
            report["state"] = "blocked"
        if report["conflicts"]:
            return report

        if before_add is not None:
            before_add(updated)
        records = read_registry(root, plan.directory)
        record: Record = {"repository": repository, "branch": branch, "base": plan.base, "state": "pending"}
        records[plan.path] = record
        write_registry(plan.directory, records)
        destination = root / plan.path
        try:
            result = git("-C", plan.source, "worktree", "add", "-b", branch, "--", destination, plan.base)
            verified = registered_in_git(plan.source, destination)
            if result.returncode or not verified:
                report["error"] = "Git did not complete worktree creation. Inspect worktree list."
                report["git_exit_code"] = result.returncode
            else:
                record["state"] = "active"
                write_registry(plan.directory, records)
        except (OSError, ValueError) as error:
            report["error"] = f"Worktree creation could not finish: {error}. Inspect worktree list."
        report["branch_exists"] = branch_exists(plan.source, branch)
        report["worktree_exists"] = registered_in_git(plan.source, destination)
        report["path_exists"] = destination.exists() or destination.is_symlink()
        report["state"] = "failed" if "error" in report else "created"
        return report


def list_worktrees(root: Path, document: Mapping) -> list[dict]:
    directory = configured_directory(root, document)
    result = []
    for path, record in sorted(read_registry(root, directory).items()):
        source = recorded_source(root, record)
        registered = registered_in_git(source, root / path)
        state = record["state"] if registered or record["state"] == "pending" else "stale"
        result.append({
            **record, "path": path, "state": state, "worktree_exists": registered,
            "branch_exists": source is not None and branch_exists(source, record["branch"]),
        })
    return result


def resolve_workspace(start: Path) -> tuple[Path, Path]:
    nearest = find_workspace(start)
    for root in start.parents:
        config = root / CONFIG
        if not config.is_file():
            continue
        try:
            document = tomllib.loads(config.read_text(encoding="utf-8"))
            if not start.is_relative_to(root / worktree_directory(document)):
                continue
            directory = configured_directory(root, document)
        except (OSError, ValueError):
            continue
        for path, record in read_registry(root, directory).items():
            destination = root / path
            if start.is_relative_to(destination) and registered_in_git(recorded_source(root, record), destination):
                return root, config
    return nearest

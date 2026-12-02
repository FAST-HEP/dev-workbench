"""Associate task worktrees and review their local Git cleanup."""

import hashlib
import json
import shlex
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import NotRequired, TypedDict

from yaml import YAMLError, safe_dump, safe_load  # type: ignore[import-untyped]

from .planning import (
    TASKS,
    read_local_text,
    replace_local_text,
    require_task_document,
    task_write_lock,
)
from .policy import resolve_policy
from .task_archive import task_record
from .workspace import CONFIG, git, overlaps, status, status_git, validate_inventory
from .worktrees import (
    Record,
    WorktreePlan,
    add_worktree,
    configured_directory,
    git_directory,
    read_registry,
    recorded_source,
    registered_in_git,
    registry_lock,
    write_registry,
)

CURRENT = TASKS / "current.yml"


class Association(TypedDict):
    task: str
    repository: str
    branch: str
    base: str
    integration_ref: str | None
    resolved: NotRequired[bool]


def workspace_config(root: Path) -> dict:
    return tomllib.loads((root / CONFIG).read_text(encoding="utf-8"))


def associations(root: Path) -> tuple[str | None, dict, dict[str, Association]]:
    original = read_local_text(root / CURRENT)
    try:
        data = safe_load(original) if original else {}
    except YAMLError as error:
        raise ValueError(f"Could not parse {CURRENT}.") from error
    if not isinstance(data, dict) or not isinstance(data.get("worktrees", {}), dict):
        raise ValueError(f"Expected a worktrees mapping in {CURRENT}.")
    records = data.setdefault("worktrees", {})
    for path, record in records.items():
        if (not isinstance(path, str) or not isinstance(record, dict)
                or any(not isinstance(record.get(key), str) for key in ("task", "repository", "branch", "base"))
                or (record.get("integration_ref") is not None and not isinstance(record["integration_ref"], str))
                or not isinstance(record.get("resolved", False), bool)):
            raise ValueError(f"Invalid worktree association in {CURRENT}.")
    return original, data, records


def named_ref(source: Path, ref: str) -> str:
    if ref == "HEAD":
        raise ValueError("Name an integration branch, remote-tracking branch, or tag.")
    result = git("-C", source, "rev-parse", "--symbolic-full-name", "--verify", "--end-of-options", ref)
    full = result.stdout.strip()
    if (result.returncode or not full.startswith(("refs/heads/", "refs/remotes/", "refs/tags/"))
            or not ref_oid(source, f"{full}^{{commit}}")):
        raise ValueError(f"Integration ref {ref!r} must name an existing local branch, remote-tracking branch, or tag.")
    return full


def ref_oid(source: Path, ref: str) -> str | None:
    result = git("-C", source, "rev-parse", "--verify", "--end-of-options", ref)
    return result.stdout.strip() if result.returncode == 0 else None


def add_task_worktree(
    root: Path, document: Mapping, repository: str, branch: str, base: str, name: str | None,
    task_id: str, ref: str | None, *, preview: bool,
) -> dict:
    details: Association | None = None

    def association(plan: WorktreePlan) -> Association:
        record = task_record(require_task_document(root), task_id)
        if record["state"] == "done":
            raise ValueError(f"Task {task_id} is done. Reopen it before creating a worktree.")
        integration_ref = named_ref(plan.source, ref) if ref is not None else None
        if integration_ref == f"refs/heads/{branch}":
            raise ValueError("Choose an integration ref distinct from the worktree branch.")
        return {"task": task_id, "repository": repository, "branch": branch,
                "base": plan.base, "integration_ref": integration_ref}

    def capture(plan: WorktreePlan) -> None:
        nonlocal details
        details = association(plan)
        original, data, records = associations(root)
        if plan.path in records and records[plan.path] != details:
            raise ValueError(f"{plan.path} is already associated with another cleanup. Resolve it before reusing the path.")
        records[plan.path] = details
        if not preview:
            replace_local_text(root / CURRENT, original, safe_dump(data, sort_keys=False))

    if preview:
        report = add_worktree(root, document, repository, branch, base, name, preview=True, before_add=capture)
    else:
        require_task_document(root)
        with task_write_lock(root / TASKS):
            report = add_worktree(root, document, repository, branch, base, name, preview=False, before_add=capture)
    report["task"] = task_id
    report["integration_ref"] = details["integration_ref"] if details is not None else ref
    return report


def git_worktrees(source: Path) -> dict[Path, dict[str, str]]:
    result = git("-C", source, "worktree", "list", "--porcelain", "-z")
    if result.returncode:
        raise ValueError("Could not inspect Git worktrees.")
    entries = {}
    for block in result.stdout.split("\0\0"):
        fields = dict(field.partition(" ")[::2] for field in block.split("\0") if field)
        if "worktree" in fields:
            entries[Path(fields["worktree"])] = fields
    return entries


def worktree_in_use(path: Path) -> bool:
    if Path.cwd().is_relative_to(path):
        return True
    proc = Path("/proc")
    if proc.is_dir():
        for entry in proc.iterdir():
            if entry.name.isdecimal():
                try:
                    if (entry / "cwd").readlink().is_relative_to(path):
                        return True
                except OSError:
                    continue
    return False


def cleanup_source(root: Path, document: Mapping, entry: Record) -> Path | None:
    source = recorded_source(root, entry)
    if source is None or entry["repository"] == ".":
        return source
    inventory = next((repo for repo in document.get("repositories", [])
                      if repo["path"] == entry["repository"]), None)
    return source if inventory is not None and status(root, inventory, details=True)["state"] == "present" else None


def worktree_files(target: Path) -> dict[str, list]:
    report: dict[str, list] = {"tracked": [], "untracked": [], "ignored": []}
    result = status_git("-C", target, "status", "--porcelain=v1", "-z", "--renames",
                        "--untracked-files=all", "--ignored=matching", "--ignore-submodules=none")
    if result.returncode or (result.stdout and not result.stdout.endswith("\0")):
        raise ValueError("Could not read the worktree file status.")
    fields = iter(result.stdout.split("\0")[:-1])
    for field in fields:
        if len(field) < 4 or field[2] != " ":
            raise ValueError("Could not read the worktree file status.")
        code, path = field[:2], field[3:]
        if code == "??":
            report["untracked"].append(path)
        elif code == "!!":
            report["ignored"].append(path)
        else:
            entry = {"path": path, "index": code[0], "worktree": code[1]}
            if "R" in code or "C" in code:
                original = next(fields, "")
                if not original:
                    raise ValueError("Could not read the worktree file status.")
                entry["original_path"] = original
            report["tracked"].append(entry)
    return report


def worktree_file_lines(files: dict[str, list]) -> list[str]:
    lines = []
    if files["tracked"]:
        lines.append("  Tracked changes (index, working tree)")
        for entry in files["tracked"]:
            path = repr(entry["path"])
            if "original_path" in entry:
                path = f"{entry['original_path']!r} → {path}"
            lines.append(f"    {entry['index']}{entry['worktree']} {path}")
    for category, label in (("untracked", "Untracked items"), ("ignored", "Ignored items")):
        if files[category]:
            lines.append(f"  {label}")
            lines.extend(f"    {path!r}" for path in files[category])
    return lines


def git_cleanup_plan(root: Path, document: Mapping, task_id: str) -> list[dict]:
    directory = configured_directory(root, document)
    registry = read_registry(root, directory)
    linked = associations(root)[2]
    policy = resolve_policy(document)
    result: list[dict] = []
    for path, association in sorted(linked.items()):
        if association["task"] != task_id or association.get("resolved"):
            continue
        entry = registry.get(path)
        repository = association["repository"]
        branch = association["branch"]
        worktree: dict = {"action": "worktree.remove", "state": "kept", "path": path,
                    "repository": repository, "branch": branch}
        deletion = dict(worktree, action="git.branch.delete", integration_ref=association["integration_ref"],
                        integration_commit=None, integration_oid=None, branch_commit=None)
        result.extend((worktree, deletion))
        if entry is None or any(entry[field] != association[field] for field in ("repository", "branch", "base")):
            worktree["reason"] = deletion["reason"] = "Association does not match the worktree registry."
            continue
        source = cleanup_source(root, document, entry)
        if source is None:
            worktree["reason"] = deletion["reason"] = "Repository is unavailable or outside the accepted inventory."
            continue
        common = git_directory(source)
        if common is None:
            worktree["reason"] = deletion["reason"] = "Could not verify the Git repository."
            continue
        identity = common.stat()
        worktree.update(common_dir=str(common), repository_identity=[identity.st_dev, identity.st_ino], base=entry["base"])
        deletion.update(common_dir=worktree["common_dir"], repository_identity=worktree["repository_identity"], base=entry["base"])
        target = root / path
        trees = git_worktrees(source)
        current = trees.get(target)
        branch_ref = f"refs/heads/{branch}"
        worktree["branch_commit"] = ref_oid(source, branch_ref)
        removal_state(policy.actions["worktree.remove"], source, target, current, branch_ref, worktree)
        branch_state(source, policy.actions["git.branch.delete"], branch_ref, trees, target, worktree, deletion)
    return result


def removal_state(
    allowed: bool, source: Path, target: Path, current: dict[str, str] | None,
    branch_ref: str, report: dict, *, allow_local_files: bool = False,
) -> None:
    if current is None and not target.exists() and not target.is_symlink():
        report["state"] = "already_removed"
    elif not allowed:
        report["reason"] = "Workspace policy denies worktree.remove."
    elif current is None or not registered_in_git(source, target):
        report["reason"] = "Path is occupied, missing, or no longer matches the registered worktree."
    elif "locked" in current or "prunable" in current or worktree_in_use(target):
        report["reason"] = "Worktree is locked, prunable, or in use."
    elif current.get("branch") != branch_ref or current["worktree"] != str(target):
        report["reason"] = "Worktree is detached or on a different branch."
    else:
        try:
            files = worktree_files(target)
        except ValueError as error:
            report["reason"] = str(error)
            return
        if any(files.values()):
            report["files"] = files
        if "files" in report and not allow_local_files:
            command = f"dev worktree remove {shlex.quote(report['path'])} --preview"
            report["reason"] = f"Worktree has local changes or files. Review removal with {command}."
            return
        flags = status_git("-C", target, "ls-files", "-v", "-z")
        if flags.returncode or any(field and (field[0] == "S" or field[0].islower())
                                   for field in flags.stdout.split("\0")):
            report["reason"] = "Git index flags prevent verifying all worktree files."
            return
        report["state"] = "ready"
        identity = target.stat()
        report["worktree_identity"] = [identity.st_dev, identity.st_ino]


def plan_removal(root: Path, document: Mapping, path: str) -> tuple[dict, Path | None]:
    directory = configured_directory(root, document)
    entry = read_registry(root, directory).get(path)
    if entry is None:
        raise ValueError(f"Select a registered workspace-relative path from dev worktree list: {path!r}.")
    report: dict = {"path": path, "repository": entry["repository"], "branch": entry["branch"],
                    "base": entry["base"], "state": "kept"}
    if not resolve_policy(document).actions["worktree.remove"]:
        return dict(report, reason="Workspace policy denies worktree.remove."), None
    target = root / path
    accepted = validate_inventory(root, document.get("repositories", []))
    if overlaps(target.resolve(), accepted):
        return dict(report, reason="Worktree overlaps an accepted checkout."), None
    source = cleanup_source(root, document, entry)
    if source is None:
        return dict(report, reason="Repository is unavailable or outside the accepted inventory."), None
    common = git_directory(source)
    if common is None:
        return dict(report, reason="Could not verify the Git repository."), None
    info = common.stat()
    report["repository_identity"] = [info.st_dev, info.st_ino]
    current = git_worktrees(source).get(target)
    branch_ref = f"refs/heads/{entry['branch']}"
    report["branch_commit"] = ref_oid(source, branch_ref)
    removal_state(True, source, target, current, branch_ref, report, allow_local_files=True)
    if report["state"] == "ready" and "files" in report:
        # Git protects initialized submodules during ordinary worktree removal.
        # Keep that protection when forcing removal of local files.
        tracked = status_git("-C", target, "ls-files", "--stage", "-z")
        if tracked.returncode:
            report.update(state="kept", reason="Could not inspect the worktree for initialized submodules.")
        elif any(
            row.startswith("160000 ") and (target / row.partition("\t")[2] / ".git").exists()
            for row in tracked.stdout.split("\0")
        ):
            report.update(state="kept", reason="The worktree contains an initialized submodule.")
    return report, source


def remove_worktree(
    root: Path, document: Mapping, path: str, *, preview: bool, interactive: bool,
    show: Callable[[dict], None], prompt: Callable[[str], str],
) -> dict:
    def signature(report: dict) -> str:
        return hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()

    reviewed, _ = plan_removal(root, document, path)
    mode = "preview" if preview else "apply"
    report = dict(reviewed, mode=mode)
    if preview or reviewed["state"] not in {"ready", "already_removed"}:
        return report
    if reviewed["state"] == "already_removed" and path in associations(root)[2]:
        return report
    if not interactive:
        return dict(report, state="kept", reason="Worktree removal requires terminal confirmation.")
    show(report)
    action = "Permanently remove" if reviewed["state"] == "ready" else "Clear the missing worktree registration for"
    note = " The files listed above will be deleted." if "files" in reviewed else ""
    try:
        confirmed = prompt(f"{action} {path}?{note} [y/N] ").strip().lower() == "y"
    except (EOFError, KeyboardInterrupt):
        confirmed = False
    if not confirmed:
        return dict(report, state="skipped", reason="Removal was declined or interrupted.")
    with NamedTemporaryFile(mode="w+", encoding="utf-8", prefix="dev-workbench-worktree-") as decision:
        decision.write(signature(reviewed))
        decision.seek(0)
        directory = configured_directory(root, document)
        with registry_lock(root, directory):
            current_document = workspace_config(root)
            if configured_directory(root, current_document) != directory:
                return dict(report, state="kept", reason="The worktree registry changed.")
            current, source = plan_removal(root, current_document, path)
            if signature(current) != decision.read() or source is None:
                return dict(current, mode=mode, state="kept", reason="The reviewed worktree or file list changed.")
            linked = associations(root)[2]
            records = read_registry(root, directory) if path not in linked else None
            if current["state"] == "ready":
                force = ["--force"] if "files" in current else []
                result = git("-C", source, "worktree", "remove", *force, "--", root / path)
                if result.returncode:
                    return dict(report, state="failed", reason="Git could not remove the worktree. Review before retrying.")
            if records is not None:
                del records[path]
                write_registry(directory, records)
            return dict(report, state="removed" if current["state"] == "ready" else "already_removed")


def branch_state(
    source: Path, allowed: bool, branch_ref: str, trees: dict[Path, dict[str, str]], target: Path,
    removal: dict, report: dict,
) -> None:
    ref = report["integration_ref"]
    tip = removal.get("branch_commit")
    report["branch_commit"] = tip
    if tip is None:
        report["state"] = "already_removed"
        return
    if not allowed:
        report["reason"] = "Workspace policy denies git.branch.delete."
        return
    if git("-C", source, "symbolic-ref", "--quiet", branch_ref).returncode == 0:
        report["reason"] = "The local branch is a symbolic ref."
        return
    if not ref or ref == branch_ref or not ref.startswith(("refs/heads/", "refs/remotes/", "refs/tags/")):
        report["reason"] = "No distinct integration ref was recorded."
        return
    if git("-C", source, "check-ref-format", ref).returncode:
        report["reason"] = "The recorded integration ref is invalid."
        return
    integration_oid = ref_oid(source, ref)
    integration = ref_oid(source, f"{integration_oid}^{{commit}}") if integration_oid else None
    report["integration_oid"] = integration_oid
    report["integration_commit"] = integration
    if integration is None:
        report["reason"] = "The integration ref is unavailable locally."
        return
    occupied = {path for path, entry in trees.items() if entry.get("branch") == branch_ref}
    if occupied and (occupied != {target} or removal["state"] != "ready"):
        report["reason"] = "The branch is checked out in a worktree."
    elif git("-C", source, "merge-base", "--is-ancestor", tip, integration).returncode:
        report["reason"] = "Git could not prove the branch tip is an ancestor of the integration ref."
    else:
        report["state"] = "after_worktree" if occupied else "ready"


def apply_git_cleanup(root: Path, task_id: str, reviewed: dict) -> dict:
    with task_write_lock(root / TASKS):
        document = workspace_config(root)
        directory = configured_directory(root, document)
        if not directory.exists():
            return dict(reviewed, state="skipped", reason="The worktree registry is unavailable.")
        with registry_lock(root, directory):
            current = next((item for item in git_cleanup_plan(root, document, task_id)
                            if item["path"] == reviewed["path"] and item["action"] == reviewed["action"]), None)
            if current != dict(reviewed, state="ready"):
                return dict(reviewed, state="skipped", reason="The reviewed target or its safety checks changed.")
            assert current is not None
            source = recorded_source(root, read_registry(root, directory)[current["path"]])
            if source is None:
                return dict(reviewed, state="skipped", reason="The repository is no longer available.")
            if current["action"] == "worktree.remove":
                result = git("-C", source, "worktree", "remove", "--", root / current["path"])
            else:
                transaction = (
                    f"verify {current['integration_ref']} {current['integration_oid']}\n"
                    "option no-deref\n"
                    f"delete refs/heads/{current['branch']} {current['branch_commit']}\n"
                )
                result = git("-C", source, "update-ref", "--stdin", input_text=transaction)
            if result.returncode:
                return dict(reviewed, state="failed", reason="Git could not apply the confirmed cleanup.")
            return dict(reviewed, state="removed")


def retire_resolved_worktrees(root: Path, task_id: str) -> None:
    with task_write_lock(root / TASKS):
        document = workspace_config(root)
        directory = configured_directory(root, document)
        if not directory.exists():
            return
        with registry_lock(root, directory):
            original, data, linked = associations(root)
            plan = git_cleanup_plan(root, document, task_id)
            removed = {path for path, association in linked.items()
                       if association["task"] == task_id and association.get("resolved")}
            removed.update(
                item["path"] for item in plan if item["state"] == "already_removed"
                and all(other["state"] == "already_removed" for other in plan if other["path"] == item["path"])
            )
            if not removed:
                return
            registry = read_registry(root, directory)
            for path in removed:
                linked[path]["resolved"] = True
            replace_local_text(root / CURRENT, original, safe_dump(data, sort_keys=False))
            original = read_local_text(root / CURRENT)
            for path in removed:
                entry = registry.get(path)
                if entry is None or any(entry[key] != linked[path][key] for key in ("repository", "branch", "base")):
                    continue
                source = recorded_source(root, entry)
                target = root / path
                if (source is not None and ref_oid(source, f"refs/heads/{entry['branch']}") is None
                        and target not in git_worktrees(source) and not target.exists() and not target.is_symlink()):
                    del registry[path]
            write_registry(directory, registry)
            for path in removed:
                linked.pop(path)
            replace_local_text(root / CURRENT, original, safe_dump(data, sort_keys=False))

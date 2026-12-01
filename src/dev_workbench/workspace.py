"""Manifest and local Git operations."""

import os
import posixpath
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

import tomlkit

CONFIG = Path(".dev/config.toml")


def find_workspace(start: Path) -> tuple[Path, Path]:
    for directory in (start, *start.parents):
        config = directory / CONFIG
        if config.is_file():
            return directory, config
    raise ValueError(f"No {CONFIG} found above {start}")


def identity(url):
    if "://" in url:
        parsed = urlsplit(url)
        if parsed.hostname:
            return parsed.hostname.lower(), parsed.path.strip("/").removesuffix(".git")
    match = re.fullmatch(r"(?:[^@/:]+@)?([^/:]+):(.+)", url)
    if match:
        return match[1].lower(), match[2].strip("/").removesuffix(".git")
    return str(Path(url).resolve())


def checkout_path(root, path):
    relative = Path(path)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise ValueError(f"Expected a workspace-relative checkout path: {path}")
    destination = root / relative
    if destination.resolve() == root or not destination.resolve().is_relative_to(root):
        raise ValueError(f"Checkout path escapes the workspace: {path}")
    return destination


def overlaps(path, paths):
    return any(path == other or path in other.parents or other in path.parents for other in paths)


def validate_inventory(root, repositories):
    paths: set[Path] = set()
    for repository in repositories:
        path = checkout_path(root, repository["path"]).resolve()
        if overlaps(path, paths):
            raise ValueError(f"Overlapping repository paths: {repository['path']}")
        validate_url(repository["url"])
        paths.add(path)
    return paths


def validate_url(url):
    if not url:
        raise ValueError("Repository URL is empty.")
    if "://" in url:
        remote = urlsplit(url)
        if remote.password is not None or (
            remote.scheme in {"http", "https"} and (remote.username is not None or remote.query)
        ):
            raise ValueError("Use a repository URL without embedded credentials.")

def git(
    *args, input_text: str | None = None, env: dict[str, str] | None = None, errors: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *map(str, args)], capture_output=True, text=True,
                          input=input_text, env=env, errors=errors)


def status_git(*args) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    return git("--no-optional-locks", "-c", "core.fsmonitor=false", *args,
               env=environment, errors="surrogateescape")


def resolve_submodule_url(root, url):
    if not url.startswith(("./", "../")):
        return url
    branch = git("-C", root, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    remote = git("-C", root, "config", "--get", f"branch.{branch}.remote").stdout.strip() if branch else ""
    base = git("-C", root, "remote", "get-url", remote or "origin").stdout.strip()
    if "://" in base:
        parsed = urlsplit(base)
        return parsed._replace(path=posixpath.normpath(posixpath.join(parsed.path or "/", url))).geturl()
    scp = re.fullmatch(r"([^/:]+:)(.+)", base)
    if scp:
        return scp[1] + posixpath.normpath(posixpath.join(scp[2], url))
    return str((root / base / url).resolve())


def existing_repositories(root):
    declared: dict[str, str] = {}
    modules = root / ".gitmodules"
    if modules.is_file():
        config = git("config", "--file", modules, "--null", "--get-regexp", r"^submodule\..*\.(path|url)$")
        if config.returncode not in {0, 1}:
            raise ValueError("Could not read .gitmodules.")
        sections: dict[str, dict[str, str]] = {}
        for entry in config.stdout.split("\0")[:-1]:
            key, value = entry.split("\n", 1)
            section, field = key.rsplit(".", 1)
            fields = sections.setdefault(section, {})
            if field in fields:
                raise ValueError("Duplicate path or URL in a .gitmodules entry.")
            fields[field] = value
        for fields in sections.values():
            if not fields.get("path") or not fields.get("url"):
                raise ValueError("Each .gitmodules entry needs a path and URL.")
            path = checkout_path(root, fields["path"]).relative_to(root).as_posix()
            if path in declared:
                raise ValueError(f"Duplicate submodule path: {path}")
            validate_url(fields["url"])
            declared[path] = resolve_submodule_url(root, fields["url"])
    for child in root.iterdir():
        if child.name in declared or child.is_symlink() or not (child / ".git").exists():
            continue
        top = git("-C", child, "rev-parse", "--show-toplevel")
        if top.returncode or Path(top.stdout.strip()).resolve() != child:
            continue
        remote = git("-C", child, "remote", "get-url", "origin")
        if remote.returncode or not remote.stdout.strip():
            print(f"Skipping {child.name}: no origin remote.", file=sys.stderr)
            continue
        declared[child.name] = remote.stdout.strip()
    return list(declared.items())


class GitStatus(TypedDict):
    branch: str | None
    head: str | None
    head_state: str
    tracked_changes: int
    untracked_files: int
    upstream: str | None
    sync: str
    ahead: int | None
    behind: int | None


def porcelain_status(output: str) -> tuple[dict[str, str], int, int] | None:
    headers: dict[str, str] = {}
    tracked = untracked = 0
    # A rename or copy consumes a second NUL-delimited field for its original path.
    fields = iter(output.split("\0"))
    for record in fields:
        kind, _, value = record.partition(" ")
        if not record:
            continue
        if kind == "#":
            key, _, header_value = value.partition(" ")
            headers[key] = header_value
        elif kind in {"1", "2", "u"}:
            tracked += 1
            if kind == "2" and not next(fields, None):
                return None
        elif kind == "?":
            untracked += 1
        elif kind != "!":
            return None
    return headers, tracked, untracked


def git_status_details(checkout: Path) -> GitStatus | None:
    result = status_git("-C", checkout, "status", "--porcelain=v2", "--branch", "--ahead-behind",
                        "-z", "--untracked-files=all", "--find-renames=50%")
    parsed = porcelain_status(result.stdout) if result.returncode == 0 else None
    if parsed is None:
        return None
    headers, tracked, untracked = parsed
    head, branch = headers.get("branch.oid"), headers.get("branch.head")
    if not head or not branch:
        return None
    if branch == "(detached)":
        # Git also permits a branch literally named "(detached)".
        symbolic_head = status_git("-C", checkout, "symbolic-ref", "--quiet", "HEAD")
        branch = symbolic_head.stdout.rstrip("\n").removeprefix("refs/heads/") if not symbolic_head.returncode else None

    unborn = head == "(initial)"
    head_state = "unborn" if unborn else ("detached" if branch is None else "branch")
    upstream = headers.get("branch.upstream")
    comparison = re.fullmatch(r"\+(\d+) -(\d+)", headers.get("branch.ab", ""))
    ahead: int | None = None
    behind: int | None = None
    if comparison is not None and upstream is not None:
        sync = "available"
        ahead, behind = int(comparison[1]), int(comparison[2])
    else:
        sync = "unavailable" if upstream is not None else "no-upstream"
        if upstream is None and branch is not None:
            # An explicit merge config without a resolvable ref is unavailable.
            merge = status_git("-C", checkout, "config", "--get-all", f"branch.{branch}.merge")
            if merge.returncode != 1:
                sync = "unavailable"
    return {"branch": branch, "head": None if unborn else head, "head_state": head_state,
            "tracked_changes": tracked, "untracked_files": untracked, "upstream": upstream,
            "sync": sync, "ahead": ahead, "behind": behind}


def status(root, repository, *, details: bool = False):
    path = repository["path"]
    url = repository["url"]
    destination = checkout_path(root, path)
    report = {"path": path, "url": url, "state": "missing"}
    if not destination.exists() and not destination.is_symlink():
        return report
    probe = status_git if details else git
    top = probe("-C", destination, "rev-parse", "--show-toplevel")
    if top.returncode or Path(top.stdout.removesuffix("\n")).resolve() != destination.resolve():
        return dict(report, state="occupied")
    remote = probe("-C", destination, "remote", "get-url", "origin")
    if remote.returncode or identity(remote.stdout.strip()) != identity(url):
        return dict(report, state="remote-mismatch")
    if details:
        counts = git_status_details(destination)
        if counts is None:
            return dict(report, state="git-error")
        return dict(report, state="present", dirty=bool(counts["tracked_changes"] or counts["untracked_files"]), git=counts)
    changes = git("--no-optional-locks", "-C", destination, "status", "--porcelain")
    if changes.returncode:
        return dict(report, state="git-error")
    return dict(report, state="present", dirty=bool(changes.stdout))


def checkout(root, repository, *, allowed=True):
    report = status(root, repository)
    if report["state"] != "missing":
        return report
    if not allowed:
        return dict(report, state="policy-denied")
    destination = checkout_path(root, repository["path"])
    result = git("clone", "--", repository["url"], destination)
    if result.returncode:
        return dict(report, state="clone-failed")
    return status(root, repository)


def save_manifest(path, document, original, *, changed_message="Manifest changed during review. Run discovery again."):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(tomlkit.dumps(document))
            stream.close()
            if path.read_text(encoding="utf-8") != original:
                raise ValueError(changed_message)
            temporary.chmod(path.stat().st_mode & 0o777)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

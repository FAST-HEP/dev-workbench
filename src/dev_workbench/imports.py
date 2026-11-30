"""Plan inventory imports and apply reviewed decisions."""

import json
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TypedDict

import tomlkit

from .workspace import (
    checkout_path,
    identity,
    overlaps,
    save_manifest,
    status,
    validate_inventory,
    validate_url,
)


class ImportReport(TypedDict):
    mode: str
    candidates: list[dict[str, str]]
    existing: list[dict[str, str]]
    conflicts: list[dict[str, str]]
    missing: list[dict[str, str]]
    accepted: list[dict[str, str]]
    skipped: list[dict[str, str]]
    unreviewed: list[dict[str, str]]
    stopped: bool


def inventory_entry(repository) -> dict[str, str]:
    return {key: repository[key] for key in ("path", "url", "source") if key in repository}


def plan_import(root: Path, repositories, discovered, source_name: str | None, preview: bool) -> ImportReport:
    report: ImportReport = {
        "mode": "preview" if preview else "import",
        "candidates": [], "existing": [], "conflicts": [], "missing": [],
        "accepted": [], "skipped": [], "unreviewed": [], "stopped": False,
    }
    paths = validate_inventory(root, repositories)
    by_url = {identity(repo["url"]): repo for repo in repositories}
    by_path = {checkout_path(root, repo["path"]).resolve(): repo for repo in repositories}
    seen = {identity(url) for _, url in discovered}
    registered_matches: set[str] = set()
    candidate_urls: set[str | tuple[str, str]] = set()
    for name, url in sorted(discovered):
        validate_url(url)
        remote = identity(url)
        destination = checkout_path(root, name)
        target = destination.resolve()
        existing = by_url.get(remote) if source_name is not None else by_path.get(target)
        if existing is not None and identity(existing["url"]) == remote:
            if existing["path"] not in registered_matches:
                report["existing"].append(inventory_entry(existing))
                registered_matches.add(existing["path"])
            continue
        candidate = {"path": name, "url": url}
        if source_name is not None:
            candidate["source"] = source_name
        reason: str | None
        if overlaps(target, paths):
            reason = "path-overlap"
        elif source_name is not None and remote in candidate_urls:
            reason = "duplicate-repository"
        else:
            state = status(root, candidate)["state"]
            empty_submodule = (source_name is None and state == "occupied"
                               and destination.is_dir() and not any(destination.iterdir()))
            reason = state if state not in {"missing", "present"} and not empty_submodule else None
        if reason is not None:
            report["conflicts"].append({**candidate, "reason": reason})
            continue
        report["candidates"].append(candidate)
        paths.add(target)
        candidate_urls.add(remote)
    if source_name is not None:
        report["missing"] = [
            inventory_entry(repo) for repo in repositories
            if repo.get("source") == source_name and identity(repo["url"]) not in seen
        ]
    return report


def ask(message: str, json_output: bool) -> str:
    if json_output:
        print(message, end="", file=sys.stderr, flush=True)
        return input("")
    return input(message)


def review_import(
    root: Path, path: Path, document, original, discovered, *,
    source_name=None, bulk_location=None, preview=False, json_output=False,
):
    report = plan_import(root, document.get("repositories", []), discovered, source_name, preview)
    if not json_output:
        for conflict in report["conflicts"]:
            print(f"Conflict: {conflict['path']} ({conflict['url']}, {conflict['reason']})")
        for existing in report["existing"]:
            print(f"Already registered: {existing['path']} ({existing['url']})")
        for missing in report["missing"]:
            print(f"Missing from discovery: {missing['path']}")
        label = "Would add" if preview else "Add"
        for candidate in report["candidates"]:
            print(f"{label}: {candidate['path']} ({candidate['url']})")

    candidates = report["candidates"]
    if not preview and candidates:
        if not sys.stdin.isatty():
            raise ValueError("Import confirmation requires a terminal. Use --preview to list candidates.")
        with NamedTemporaryFile(mode="w+", encoding="utf-8", prefix="dev-workbench-decisions-") as decisions:
            if bulk_location is not None:
                reply = ask(f"Add all {len(candidates)} repositories from {bulk_location} "
                            f"to {path.relative_to(root)}? Checkouts happen separately. [y/N] ", json_output)
                decision = "y" if reply.strip().lower() == "y" else "n"
                decisions.write(f"{decision}\n" * len(candidates))
            else:
                for candidate in candidates:
                    while True:
                        decision = ask(f"Import {candidate['path']}? [y/N/s] ", json_output).strip().lower() or "n"
                        if decision in {"y", "n", "s"}:
                            break
                    decisions.write(f"{decision}\n")
                    decisions.flush()
                    if decision == "s":
                        break
            decisions.seek(0)
            reviewed = 0
            for candidate, reply in zip(candidates, decisions):
                decision = reply.rstrip()
                if decision == "s":
                    report["stopped"] = True
                    break
                report["accepted" if decision == "y" else "skipped"].append(candidate)
                reviewed += 1
            report["unreviewed"] = candidates[reviewed:]
            if report["accepted"]:
                repositories = document.setdefault("repositories", tomlkit.aot())
                for candidate in report["accepted"]:
                    repositories.append(candidate)
                save_manifest(path, document, original)
        if not json_output:
            print(f"Imported {len(report['accepted'])}. Skipped {len(report['skipped'])}. "
                  f"Unreviewed {len(report['unreviewed'])}.")

    if json_output:
        print(json.dumps(report, indent=2))

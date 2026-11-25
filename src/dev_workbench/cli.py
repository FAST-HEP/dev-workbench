"""Dev Workbench command line."""

import argparse
import json
import sys
from pathlib import Path

import tomlkit
from tomlkit.items import Table

from .planning import check_planning, create_task
from .providers import discover
from .workspace import (
    checkout,
    checkout_path,
    existing_repositories,
    find_manifest,
    identity,
    overlaps,
    save_manifest,
    status,
    validate_inventory,
    validate_url,
)


def review(path, document, original, args):
    sources = [source for source in document.get("sources", [])
               if source.get("name", source["namespace"]) == args.source]
    if len(sources) != 1:
        raise ValueError("Select exactly one configured source by name or namespace.")
    source = sources[0]
    if source.get("clone_protocol", "ssh") not in ("ssh", "https"):
        raise ValueError("clone_protocol must be ssh or https.")
    try:
        discovered = discover(source, args)
    except Exception as error:
        raise ValueError(f"Discovery failed ({type(error).__name__}). No repositories were imported.") from None
    location = source.get("host", f"{source['provider']}.com")
    return review_candidates(path, document, original, discovered, source_name=args.source,
                             bulk_location=f"{location}/{source['namespace']}" if args.all else None)


def review_candidates(path, document, original, discovered, *, source_name=None, bulk_location=None):
    repositories = document.setdefault("repositories", tomlkit.aot())
    known = {identity(repo["url"]): repo for repo in repositories}
    by_path = {checkout_path(path.parent, repo["path"]).resolve(): repo for repo in repositories}
    paths = validate_inventory(path.parent, repositories)
    seen = {identity(url) for _, url in discovered}
    additions = []
    for name, url in sorted(discovered):
        validate_url(url)
        if source_name is not None and identity(url) in known:
            continue
        destination = checkout_path(path.parent, name)
        target = destination.resolve()
        existing = by_path.get(target)
        if existing is not None and identity(existing["url"]) == identity(url):
            continue
        if overlaps(target, paths):
            print(f"Conflict: {name} ({url})")
            continue
        candidate = {"path": name, "url": url}
        if source_name is not None:
            candidate["source"] = source_name
        state = status(path.parent, candidate)["state"]
        empty_submodule = (source_name is None and state == "occupied"
                           and destination.is_dir() and not any(destination.iterdir()))
        if state not in {"missing", "present"} and not empty_submodule:
            print(f"Conflict: {name} ({url})")
            continue
        additions.append(candidate)
        paths.add(target)
        known[identity(url)] = candidate
    if source_name is not None:
        for repo in repositories:
            if repo.get("source") == source_name and identity(repo["url"]) not in seen:
                print(f"Missing from discovery: {repo['path']}")
    for candidate in additions:
        print(f"Add: {candidate['path']} ({candidate['url']})")
    if not additions:
        return 0
    if not sys.stdin.isatty():
        raise ValueError("Import confirmation requires a terminal.")
    accepted = []
    if bulk_location is not None:
        if input(f"Add all {len(additions)} repositories from {bulk_location} "
                 f"to {path.name}? Checkouts happen separately. [y/N] ").strip().lower() == "y":
            accepted = additions
    else:
        for candidate in additions:
            while True:
                answer = input(f"Import {candidate['path']}? [y/N/s] ").strip().lower() or "n"
                if answer in {"y", "n", "s"}:
                    break
            if answer == "s":
                break
            if answer == "y":
                accepted.append(candidate)
    if accepted:
        for candidate in accepted:
            repositories.append(candidate)
        save_manifest(path, document, original)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dev-workbench", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("status", "checkout"):
        commands.add_parser(command).add_argument("--json", action="store_true")
    commands.add_parser("import-existing", help="Review local checkouts and declared submodules")
    planning = commands.add_parser("planning", help="Inspect local task and roadmap files")
    planning_commands = planning.add_subparsers(dest="planning_command", required=True)
    planning_commands.add_parser("check").add_argument("--json", action="store_true")
    task = commands.add_parser("task", help="Manage local task notes")
    task_commands = task.add_subparsers(dest="task_command", required=True)
    new_task = task_commands.add_parser("new", help="Create a local seed and index entry")
    new_task.add_argument("title")
    new_task.add_argument("--repo", help="Owning repository's path in the workspace inventory")
    new_task.add_argument("--json", action="store_true")
    discovery = commands.add_parser("discover")
    discovery.add_argument("source")
    discovery.add_argument("--all", action="store_true")
    auth = discovery.add_mutually_exclusive_group()
    auth.add_argument("--token-file", type=Path)
    auth.add_argument("--auth", choices=("cli", "prompt"))
    args = parser.parse_args(argv)
    try:
        path = find_manifest(Path.cwd())
        if args.command == "planning":
            report = check_planning(path.parent)
            if args.json:
                print(json.dumps(report, indent=2))
            elif report["diagnostics"]:
                for diagnostic in report["diagnostics"]:
                    print(f"{diagnostic['path']}: {diagnostic['message']}")
            elif report["index_present"] or report["roadmap_present"]:
                print("Local planning files passed validation.")
            else:
                print("No local task index or roadmap found.")
            return int(bool(report["diagnostics"]))
        original = path.read_text(encoding="utf-8")
        document = tomlkit.parse(original)
        if args.command == "task":
            if args.repo is not None:
                repositories = document.get("repositories", [])
                if not any(repository["path"] == args.repo for repository in repositories):
                    raise ValueError(f"Repository path is outside the accepted inventory: {args.repo}")
            task_config = document.get("task")
            if task_config is not None and not isinstance(task_config, Table):
                raise ValueError("Expected a [task] table in .dev-workbench.toml.")
            template_path = task_config.get("seed_template") if task_config is not None else None
            if template_path is not None and not isinstance(template_path, str):
                raise ValueError("task.seed_template must be a workspace-relative path.")
            result = create_task(path.parent, args.title, args.repo, template_path)
            if args.json:
                print(json.dumps(result, indent=2))
            else:
                print(f"Created {result['note']} and updated {result['index']}.")
            return 0
        if args.command == "discover":
            return review(path, document, original, args)
        if args.command == "import-existing":
            return review_candidates(path, document, original, existing_repositories(path.parent))
        action = status if args.command == "status" else checkout
        repositories = document.get("repositories", [])
        validate_inventory(path.parent, repositories)
        reports = [action(path.parent, repository) for repository in repositories]
        if args.json:
            print(json.dumps(reports, indent=2))
        else:
            for report in reports:
                print(f"{report['path']}: {report['state']}")
        allowed = {"present", "missing"} if action is status else {"present"}
        return int(any(report["state"] not in allowed for report in reports))
    except (ValueError, OSError, KeyError, EOFError) as error:
        if args.command == "task" and args.json:
            print(json.dumps({"error": str(error)}))
        else:
            print(f"dev-workbench: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

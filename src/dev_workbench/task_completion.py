"""Coordinate task archiving and separately confirmed cleanup actions."""

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from tempfile import NamedTemporaryFile

from .issue_cleanup import IssueTarget, close_confirmed_issue, issue_target
from .planning import require_task_document
from .policy import resolve_policy
from .task_archive import archive_task, task_record
from .task_git import (
    apply_git_cleanup,
    git_cleanup_plan,
    retire_resolved_worktrees,
    workspace_config,
)


def issue_cleanup_plan(root: Path, document: Mapping, task_id: str) -> tuple[dict | None, IssueTarget | None]:
    record = task_record(require_task_document(root), task_id)
    reference = record.get("tracked_in")
    if reference is None:
        if record.get("tracking_detail"):
            return {"action": "issue.close", "state": "kept",
                    "reason": "No primary issue is assigned. Review the task's tracking references."}, None
        return None, None
    candidate = {"action": "issue.close", "state": "kept", "issue": reference}
    target = issue_target(document, reference)
    if not resolve_policy(document).actions["issue.close"]:
        candidate["reason"] = "Workspace policy denies issue.close."
    elif target is None:
        candidate["reason"] = "The reference is ambiguous or its forge is unsupported. Review it manually."
    else:
        candidate["state"] = "ready"
    return candidate, target


def cleanup_prompt(action: dict) -> str:
    match action["action"]:
        case "worktree.remove":
            label = f"Remove worktree {action['path']} on {action['branch']}?"
        case "git.branch.delete":
            label = (f"Delete local branch {action['branch']} ({action['branch_commit']}) in {action['repository']}? "
                     f"Integration ref {action['integration_ref']} is at {action['integration_commit']}.")
        case _:
            label = f"Close issue {action['issue']}?"
    return f"{label} [y/N] "


def review_cleanup(actions: list[dict], prompt: Callable[[str], str]) -> list[int]:
    approved: list[int] = []
    approved_worktrees: set[str] = set()
    try:
        for number, action in enumerate(actions):
            if action["state"] == "after_worktree" and action["path"] not in approved_worktrees:
                action.update(state="kept", reason="Branch deletion requires removing its worktree first.")
                continue
            if action["state"] not in {"ready", "after_worktree"}:
                continue
            if prompt(cleanup_prompt(action)).strip().lower() != "y":
                action.update(state="skipped", reason="Declined.")
                continue
            approved.append(number)
            if action["action"] == "worktree.remove":
                approved_worktrees.add(action["path"])
    except (EOFError, KeyboardInterrupt):
        for action in actions:
            if action["state"] in {"ready", "after_worktree"}:
                action.update(state="skipped", reason="Review was interrupted.")
        return []
    return approved


def apply_issue_cleanup(root: Path, task_id: str, reviewed: dict, target: IssueTarget, credentials) -> dict:
    def recheck() -> bool:
        current, verified = issue_cleanup_plan(root, workspace_config(root), task_id)
        return current == reviewed and verified == target

    result = close_confirmed_issue(target, credentials, recheck)
    match result:
        case "unavailable":
            return dict(reviewed, state="skipped", reason="Credentials or issue access are unavailable. Follow up manually.")
        case "changed":
            return dict(reviewed, state="skipped", reason="The reviewed issue or policy changed.")
        case "not_issue":
            return dict(reviewed, state="skipped", reason="The reference identifies a pull request.")
        case "failed":
            return dict(reviewed, state="failed", reason="The forge could not close the issue. Follow up manually.")
        case _:
            return dict(reviewed, state=result)


def complete_task(
    root: Path, document: Mapping, task_id: str, *, preview: bool, interactive: bool,
    prompt: Callable[[str], str], credentials,
) -> dict:
    report: dict = {"id": task_id, "mode": "preview" if preview else "apply", "archive": {}, "cleanup": []}
    try:
        report["archive"] = archive_task(root, task_id, preview=True)
        if not resolve_policy(document).actions["task.done"]:
            report["archive"].update(state="blocked", reason="Workspace policy denies task.done.")
            if not preview:
                return report
    except (OSError, ValueError) as error:
        report["archive"] = {"state": "failed", "reason": str(error)}
        return report

    if not preview:
        try:
            document = workspace_config(root)
            resolve_policy(document).require("task.done")
            report["archive"] = archive_task(root, task_id, preview=False)
        except (OSError, ValueError) as error:
            report["archive"].update(state="failed", reason=str(error))
            return report

    actions = report["cleanup"]
    try:
        actions.extend(git_cleanup_plan(root, document, task_id))
    except (OSError, ValueError, KeyError) as error:
        actions.append({"action": "git.cleanup", "state": "failed", "reason": str(error)})
    target = None
    try:
        issue, target = issue_cleanup_plan(root, document, task_id)
        if issue is not None:
            actions.append(issue)
    except (OSError, ValueError, KeyError) as error:
        actions.append({"action": "issue.close", "state": "failed", "reason": str(error)})
    if preview:
        return report
    if not interactive:
        for action in actions:
            if action["state"] in {"ready", "after_worktree"}:
                action.update(state="skipped", reason="Cleanup confirmation requires a terminal. Follow up manually.")
        return report

    approved = review_cleanup(actions, prompt)
    if approved:
        try:
            with NamedTemporaryFile(mode="w+", encoding="utf-8", prefix="dev-workbench-cleanup-") as decisions:
                json.dump(approved, decisions)
                decisions.seek(0)
                pending = json.load(decisions)
                for position, number in enumerate(pending):
                    action = actions[number]
                    try:
                        if action["action"] == "issue.close" and target is not None:
                            actions[number] = apply_issue_cleanup(root, task_id, action, target, credentials)
                        else:
                            actions[number] = apply_git_cleanup(root, task_id, action)
                    except (OSError, ValueError, KeyError) as error:
                        actions[number] = dict(action, state="failed", reason=str(error))
                    except KeyboardInterrupt:
                        actions[number] = dict(action, state="failed", reason="Cleanup was interrupted. Review before retrying.")
                        for remaining in pending[position + 1:]:
                            actions[remaining].update(state="skipped", reason="Cleanup was interrupted.")
                        break
        except OSError:
            for action in actions:
                if action["state"] in {"ready", "after_worktree"}:
                    action.update(state="failed", reason="Could not record cleanup decisions.")
    try:
        retire_resolved_worktrees(root, task_id)
    except (OSError, ValueError) as error:
        actions.append({"action": "worktree.registry", "state": "failed", "reason": str(error)})
    return report


def completion_failed(report: dict) -> bool:
    if report["archive"]["state"] == "failed" or (
        report["archive"]["state"] == "blocked" and report["mode"] == "apply"
    ):
        return True
    return any(action["state"] == "failed" for action in report["cleanup"])

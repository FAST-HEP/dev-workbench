"""Workspace permissions and worktree requirements."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

DEFAULT_WORKTREE_DIR = ".dev/worktrees"
ACTIONS = (
    "edit", "test", "git.add", "git.commit", "checkout", "inventory.import", "task.new", "task.link",
    "task.edit", "task.done", "task.purge", "task.discard", "planning.migrate", "planning.render-index",
    "worktree.add", "worktree.remove", "git.branch.delete", "issue.close", "log.add", "log.compact",
)


class ChangeSize(StrEnum):
    SMALL = "small"
    LARGE = "large"


def config_table(config: Mapping, key: str, label: str) -> Mapping:
    value = config.get(key, {})
    if not isinstance(value, Mapping):
        raise ValueError(f"Expected a [{label}] table.")
    return value


def worktree_directory(document: Mapping) -> Path:
    workspace = config_table(document, "workspace", "workspace")
    value = workspace.get("worktree_dir", DEFAULT_WORKTREE_DIR)
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or "\\" in value:
        raise ValueError("workspace.worktree_dir must be a workspace-relative directory.")
    path = Path(value)
    if path.anchor or not path.parts or any(part in {"..", ".git"} for part in path.parts):
        raise ValueError("workspace.worktree_dir must be a workspace-relative directory.")
    return path


@dataclass(frozen=True)
class Policy:
    preset: str
    actions: dict[str, bool]
    worktree_mode: str
    worktree_dir: Path

    def require(self, action: str) -> None:
        if not self.actions[action]:
            raise ValueError(f"Workspace policy denies {action}.")

    def report(self, size: ChangeSize | None) -> dict:
        return {
            "preset": self.preset,
            "actions": self.actions,
            "push": "human-review",
            "worktree_mode": self.worktree_mode,
            "worktree_dir": self.worktree_dir.as_posix(),
            "change_size": size or "unknown",
            "worktree_required": self.worktree_mode == "always" or (
                self.worktree_mode == "skip-for-small" and size != ChangeSize.SMALL
            ),
        }


def resolve_policy(document: Mapping) -> Policy:
    settings = config_table(document, "policy", "policy")
    preset = settings.get("preset", "local-development")
    if preset not in ("local-development", "read-only"):
        raise ValueError("policy.preset must be local-development or read-only.")
    mode = settings.get("worktree_mode", "skip-for-small")
    if mode not in ("always", "skip-for-small", "optional"):
        raise ValueError("policy.worktree_mode must be always, skip-for-small, or optional.")
    overrides = config_table(settings, "actions", "policy.actions")
    actions = dict.fromkeys(ACTIONS, preset == "local-development")
    for action, allowed in overrides.items():
        if action not in actions:
            raise ValueError(f"Unknown policy action {action!r}.")
        if not isinstance(allowed, bool):
            raise ValueError(f"Policy action {action!r} must be a boolean.")
        actions[action] = allowed
    return Policy(preset, actions, mode, worktree_directory(document))

# Workspace policy and worktrees

Workbench reads policy from the owning workspace's `.dev/config.toml`.
It checks permissions before writing through any Workbench command, including
when a human runs it. Agent runtimes and forge permissions govern direct Git
commands. Hand off a local commit and its verification results for a human to
review and push.

## Configure the policy

```toml
[workspace]
worktree_dir = ".dev/worktrees"

[policy]
preset = "local-development"
worktree_mode = "skip-for-small"

[policy.actions]
"git.commit" = false
```

`local-development` allows the actions below by default. `read-only` denies
them by default. Use boolean overrides to allow or deny individual actions.
Omitting `[policy]` selects `local-development` and `skip-for-small`. Use a
workspace-relative `worktree_dir` whose path has no symlinks. Git ignores the
default directory in the starter. Add your own ignore rule for a custom path.

| Action | What it controls |
| --- | --- |
| `edit`, `test`, `git.add`, `git.commit` | Reported for the agent runtime to enforce |
| `checkout` | Cloning missing repositories through `dev checkout` |
| `inventory.import` | Applying `dev discover` and `dev import-existing` |
| `task.new`, `task.link`, `task.edit` | Creating tasks, linking issues, and editing task metadata |
| `planning.migrate` | Applying a reviewed planning migration or recovery |
| `planning.render-index` | Explicitly regenerating the Markdown task index |
| `worktree.add` | Creating a local branch and worktree |

Pushing is always a human review step. It has no override. Discovery and
import previews and read-only planning commands remain available under `read-only`. A denied missing clone in
`checkout` appears as `policy-denied` in the existing report and exits 1.

Run `pixi run dev policy show --change-size small` before editing. `always`
requires a worktree for every repository edit. `skip-for-small` requires one
for larger or unclassified changes, including broad refactors, multi-step
features, and changes across repos. `optional` lets the caller choose. Read-only
commands and workspace planning files can be used directly in every mode.

`policy show --json` returns `preset`, `actions`, `push`, `worktree_mode`,
`worktree_dir`, `change_size`, and `worktree_required`. It exits 0 when it can
display the policy and 1 on an invalid config.

## Create and inspect worktrees

```sh
pixi run dev worktree add --repo repos/flow fix/import-preview --preview
pixi run dev worktree add --repo repos/flow fix/import-preview
pixi run dev worktree list --json
```

Use the inventory path for `--repo`, or `--repo .` for a workspace that is
itself a Git checkout. Use one call per repo for a multi-repo change. The new
branch starts at the selected checkout's local `HEAD`. Use `--base` to select
another local ref or commit. Uncommitted source changes stay in the source
checkout. The default directory name replaces `/` with `-`, so the example
uses `.dev/worktrees/repos/flow/fix-import-preview`. For `--repo .`, the
repository directory is `.workspace`. Use `--name` to choose a different name
if a directory already exists.

`worktree add --json` returns `mode`, `repository`, `base` (a commit ID),
`branch`, `path` (workspace-relative), `conflicts`, and `state`. Preview exits
0 when it can display a plan, including a `blocked` plan, and leaves Git and
the workspace untouched. Apply exits 0 for `created` and 1 for `blocked` or
`failed`. A failure after starting Git includes `error`, `branch_exists`,
`worktree_exists`, and `path_exists`, plus `git_exit_code` when available.
Input or config errors that prevent planning produce an `error` object and
exit 1. Human output uses the same outcomes and exit codes.

`worktree list --json` returns an array. Each entry has `repository`, `branch`
at creation, `base`, `path`, `state`, `branch_exists`, and `worktree_exists`.
States are `active`, `pending`, and `stale`. Listing exits 0 with an empty array
when there are no records and 1 if it cannot read the registry. A verified
linked worktree uses the owning workspace's policy, inventory, and planning
files even if the linked checkout contains its own config.

After an interrupted creation, inspect `dev worktree list` and Git's worktree
list before retrying. Existing branches and destinations need manual review.
If an interrupted process left the add lock behind, clear it only after
confirming no add is running. Workbench lists records and leaves cleanup to
Git and the user.

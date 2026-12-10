# Manage repositories

Dev Workbench uses the accepted inventory in `.dev/config.toml`. Run the CLI
from the workspace, a child checkout, or a registered Workbench worktree.

## Workspace status

`dev status` shows each accepted checkout's current branch or detached HEAD,
tracked changes, untracked files, and ahead/behind counts. Counts use the Git
worktree and refs available locally. Status reads the workspace without
fetching or refreshing the Git index.

A staged and unstaged change to the same tracked path counts once. Git's
porcelain rename or copy entries count once, and a reported submodule change
counts as one tracked path in its parent. Untracked directories count by
their untracked files, excluding ignored files.
[Git porcelain format](https://git-scm.com/docs/git-status#_porcelain_format_version_2)

Add `--json` to `status` or `checkout` for an array of per-repository results.
Each entry has `path`, `url`, and `state`. A `present` entry also has `dirty`.
For `status`, a `present` entry includes a `git` object:

- `head_state` is `branch`, `detached`, or `unborn`. `branch` is null for a
  detached HEAD and `head` is the full commit ID or null for an unborn HEAD.
- `tracked_changes` and `untracked_files` are integer counts.
- `upstream` is the upstream name Git reports, or null. `sync` is
  `available`, `no-upstream`, or `unavailable`. `ahead` and `behind` are
  integers when available, including zero for an up-to-date branch.
  Both are null when comparison data is unavailable or no upstream is configured.

`status` exits 0 for `present` and `missing` rows and 1 if any checkout is
`occupied`, has a `remote-mismatch`, or reports a `git-error`. Human output
uses the same result data and exit rules. A failure that prevents a report
exits 1 and returns an `error` object in JSON mode.

## Workspace repository index

Run `pixi run dev index` to find declared package metadata and Pixi tasks
across the accepted inventory. The index reads repository-root
`pyproject.toml` and `pixi.toml` in matching local checkouts. It reads the
working copy without running tasks, building projects, fetching Git refs, or
writing reports.

Package entries identify Python projects, Pixi packages, and Pixi workspaces.
They show their declared name, description, version, and Python requirement
where available. A Python version declared dynamic is shown as dynamic.
Each Pixi task declaration appears with its source and scope, including
feature, platform target, or inline environment where applicable. Use Pixi
to resolve which tasks are available in a particular environment.
[Pixi task declarations](https://pixi.prefix.dev/v0.72.2/reference/pixi_manifest/#the-tasks-table)

`dev index --json` emits an array in inventory order. Each entry contains
`path`, `state` (the checkout state from `status`), and three arrays:

- `packages` entries have `source`, `kind` (`python-project`, `pixi-package`,
  or `pixi-workspace`), nullable `name`, `description`, `version`, and
  `requires_python`, plus the boolean `version_dynamic`.
- `tasks` entries have `source`, `name`, nullable `feature`, `target`, and
  `environment`, and `depends_on` entries with `task` and nullable
  `environment`. These describe task relationships. Task commands, arguments,
  and environment variable values stay in the source manifest.
- `diagnostics` entries have `source` and `message`.

An empty inventory returns `[]`. Missing checkouts and absent metadata files
are normal and exit 0. Occupied paths, remote mismatches, Git errors, or
unreadable or malformed metadata exit 1 while preserving available results.
An error that prevents the entire report returns an `error` object and
exits 1. Both output formats use the same results and exit codes.

## Inspect external repositories

For reviews and research that need to read code across files, reuse a managed
checkout or clone the repository into the workspace's external directory.
Set the location in the workspace config if it differs from the default:

```toml
[workspace]
external_dir = "external"
```

The directory is relative to the workspace root. This setting guides local
inspection. External clones are added to the managed inventory only through
explicit import or registration.

## Import local checkouts

After creating the manifest, run:

```sh
pixi run dev-workbench import-existing
pixi run dev-workbench status
```

The import offers submodules declared in the root `.gitmodules`, including
uninitialized ones, and Git checkouts in immediate child directories that have
an `origin` remote. Review candidates with `y` to accept, Enter to skip, or
`s` to save earlier choices and stop. Import writes accepted entries to the
manifest and leaves the checkouts in place. Use Git's submodule commands when
you want to initialize declared paths as submodules.

## Preview and report imports

Add `--preview` to either import command to list proposed changes without
editing the manifest. Remote discovery still requires an explicit credential
choice. Use `--json` for structured output in preview or interactive mode:

```sh
pixi run dev-workbench import-existing --preview --json
pixi run dev-workbench discover lab --preview --json --token-file /path/to/token
```

The report includes `mode`, `candidates`, matching `existing` entries,
`conflicts` with reasons, and entries `missing` from remote discovery.
Interactive results also list `accepted`, `skipped`, and `unreviewed`
candidates and indicate whether review `stopped` early. Prompts and
progress use stderr in JSON mode. Interactive import still requires a
terminal. It saves the reviewed choices in a private temporary file,
applies them in one manifest update, and removes the temporary file
when the run ends.

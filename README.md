# Dev Workbench

Bootstrap and manage multi-repository development workspaces with Pixi. Dev Workbench records the repositories you choose in `.dev/config.toml`, discovers projects on GitHub and GitLab, and reports the state of local checkouts. Run the CLI as `dev-workbench` or use the shorter `dev` alias, for example `pixi run dev status`.

In a terminal, press a displayed single-key choice such as `y`, `n`, or `s`
to answer immediately. Press Enter to use the displayed default. Submit text
answers such as task IDs and token file paths with Enter.

## Start a workspace

Once a release tag is available, generate a workspace with Copier.

```sh
copier copy --vcs-ref <release-tag> https://github.com/FAST-HEP/dev-workbench.git <workspace-dir>
```

When prompted, use `https://github.com/FAST-HEP/dev-workbench.git` as the package repository. Leave the package revision blank to pin the exact template commit, or enter an explicit tag or commit. Copier creates a Pixi manifest, an empty repository inventory, and starter `AGENTS.md` guidance. You can override the Conventional Commits and `AI` review label defaults during setup.

If a workspace has a saved package revision, use `copier update --data package_ref=` to switch it to the template commit on update.

## Adopt an existing workspace

Add `fasthep-dev-workbench` to your Pixi manifest under `[pypi-dependencies]`, using the Git URL and a pinned `rev`. Existing tasks, guidance, and checkout paths can stay in place. When upgrading, add `extras = ["github", "gitlab"]` to keep both Python forge clients, or select the extra for the forge you use. GitHub discovery and issue closure use the `github` extra. GitLab token-based discovery and closure use the `gitlab` extra. GitLab's `glab` credential route uses the CLI directly.

When upgrading a workspace with the old layout, move `.dev-workbench.toml` to
`.dev/config.toml` and `tasks/` to `.dev/tasks/`. Keep the existing inventory
and notes. Inventory paths still start at the workspace root.

For a workspace without a config, create one from the workspace root:

```sh
mkdir -p .dev
[ -f .dev/config.toml ] || touch .dev/config.toml
```

You can populate the manifest manually, discover repositories from a configured
source, or import existing checkouts.

```toml
[[repositories]]
path = "analysis"
url = "git@codeberg.org:example/analysis.git"

[[sources]]
name = "lab"
provider = "gitlab"
host = "gitlab.example.org"
namespace = "research/physics"
include_subgroups = true
```

Use `provider = "github"` and the organisation name as `namespace` for GitHub discovery. Individual repositories can use any Git host.
Discovery uses SSH clone URLs by default. Set `clone_protocol = "https"` on a
source to import HTTPS URLs. Existing inventory URLs keep their current protocol.

```sh
pixi run dev-workbench discover lab --token-file /path/to/token
pixi run dev-workbench checkout
pixi run dev-workbench status
```

Discovery prompts you to accept (`y`), skip (`n` or Enter), or stop and save earlier choices (`s`) at each candidate. Use `--all` for a single confirmation. Discovery updates the inventory. Checkout is a separate step that clones missing repositories using your normal Git credentials. With `--token-file`, discovery works without `gh` or `glab`.

### Quality ratchet

Install the `quality` extra in a Python 3.13 or newer environment. It installs Ruff and
Vulture. Run from the package repository or pass `--root PATH`. A Pixi consumer
can pin a release that includes the command.

```toml
[pypi-dependencies]
fasthep-dev-workbench = { git = "https://github.com/FAST-HEP/dev-workbench.git", rev = "<release-tag>", extras = ["quality"] }

[tasks]
quality = "dev-workbench quality all"
```

The command reads these optional settings from the repository's `pyproject.toml`
and uses the values shown by default.

```toml
[tool.fasthep-quality]
source = "src"
tests = "tests"
baseline = ".quality-baseline.json"
file-lines = 600
function-lines = 80
complexity = 15
```

- `dead-code` runs Vulture at 60% confidence over the source tree.
- `repeated-helpers` counts private function names defined in at least three files
  within each tree independently.
- `budgets` checks source file length, function length, and Ruff C901 complexity.
- `all` runs the three checks.

Use `--update --allow-growth` to create an initial baseline and review the
resulting file before committing it. Later, `--update` can shrink the baseline.
If any selected check finds new or larger findings, the update leaves the
whole file untouched unless you pass `--allow-growth`. Select an individual
check to update only its findings. The baseline stores `schema_version` and
the findings grouped by check.

`--json` returns the baseline path, schema version, and a `checks` object keyed by
check name. Each check reports current `findings` and their values, `regressions`
with their previous values (or `null` for new findings), and `resolved` keys.
`accepted` records whether a baseline update was accepted, and `updated` records
whether the file changed. Both formats exit 1 for unaccepted regressions or
execution errors. JSON execution errors contain an `error` string.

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

### Workspace repository index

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

### Workspace work log

Record a short checkpoint when a decision, change, verification result, or
blocker would help someone resume. A managed worktree writes to its owning
workspace's log. The CLI stores entries by UTC date under `.dev/log/`. Add
`/.dev/log/` to your ignore file if adopting the log in an existing workspace.

```sh
pixi run dev log add 'Verified the workspace index on both output formats' \
  --task 2026-11-25-workspace-index --command 'pixi run --locked test' --ref .=909e703
pixi run dev log show --last 10 --task 2026-11-25-workspace-index
pixi run dev log report 2026-12-04
pixi run dev log compact --preview
pixi run dev log compact
```

For agent writes, `log add --quiet` is silent on success. The command writes
only the summary and the metadata you supply. Use repeatable `--command`,
`--tool`, `--skill`, and `--ref` options as needed. A Git reference uses an
accepted workspace-relative repository path, or `.` for the workspace
repository, followed by `=` and a commit ID. Keep credentials, sensitive
arguments, and raw command output out of entries.

`log show` returns up to 10 entries by default from the seven latest dates
with entries. It shows newest entries first and applies `--task` within
that window. Use `--day` or an inclusive `--since` / `--until` range to read
other dates. `log report [DAY]` renders all entries for one day as Markdown,
in chronological order. It uses the current UTC date by default.

`log compact` compresses completed days older than the latest seven dates
with entries. Preview shows eligible days. The command verifies the gzip
archive before removing the plain copy and can resume when both copies
exist and match. All days stay readable through the same commands.

With `--json`, `log add` returns one record and `log show` and `log report`
return arrays of records. Each record has `timestamp` and `summary` and can
include `task`, `commands`, `tools`, `skills`, and `refs`. Each reference
has `repository` and `commit`. `log compact --json` returns an array with
`day`, `source`, `archive`, and `state` for each eligible day, with
`reason` on failures. Commands exit 0 on success, including empty results,
and 1 on errors. Errors that prevent a result return an `error` object.

### Inspect external repositories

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

### Import local checkouts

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

### Preview and report imports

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

## Local planning

Keep task notes and planning files local under `.dev/tasks/` and use issues to
share work. `roadmap.yaml` holds the task records and roadmap dependencies.
`INDEX.md` is generated from it.

Run `pixi run dev task new "Describe the work"` to start a task and
`pixi run dev task list` to list tasks. Use `dev planning check` to validate
the plan and `dev roadmap show` to see ready work. Add `--json` for structured
output. For existing planning files, start with
`dev planning migrate --preview`. See the [local planning guide](docs/planning.md).

## Workspace policy and worktrees

Run `pixi run dev policy show --change-size large` to see effective permissions
and whether the change needs a worktree. Use `dev worktree add --preview` to
inspect a creation plan before applying it. See the [policy and worktree guide](docs/workspace-policy.md)
for configuration and command examples.

## Development

The package requires Python 3.13 or newer. The development and CI environment uses Python 3.13 to test the minimum supported version.

In this repository, `pixi run roadmap` shows the local roadmap. Add `--json` for structured output.

Run `pixi run --locked lint`, `pixi run --locked typecheck`, and `pixi run --locked test`. GitHub Actions runs the same checks on pull requests and pushes to `main`. See the [deployment design](docs/superpowers/specs/2026-11-24-dev-workbench-design.md) for pilot scope and verification criteria.

## Releases

Use calendar versions in `YYYY.MM.N` format, with a two-digit month and a
release counter starting at `0` each month. Update `project.version` in
`pyproject.toml`, refresh `pixi.lock`, and wait for CI to pass on the release
commit. Push a matching tag such as `2026.11.0`. The release workflow checks
the tag against the package metadata, builds a wheel and source distribution,
and publishes both to PyPI.

Before pushing the first tag, configure a
[pending Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
for the PyPI project `fasthep-dev-workbench`. Set the GitHub owner to `FAST-HEP`, the
repository to `dev-workbench`, the workflow filename to `release.yml`, and the
environment to `pypi`.

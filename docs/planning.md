# Local planning setup

Use the [shared planning guidance](../template/.dev/tasks/AGENTS.md) when creating
task notes, updating the task index or roadmap, or working with issue mirrors.
Copier installs that same guidance as `.dev/tasks/AGENTS.md`.

## Bootstrap and adoption

Copier creates workspace-owned guidance, an empty `.dev/tasks/roadmap.yaml`,
and its generated `INDEX.md`. Commit `.dev/tasks/AGENTS.md` so collaborators can
use and customize it. Copier updates preserve local planning files. Existing
workspaces enter the YAML format through the reviewed migration below.

Existing workspaces can keep their planning files and use these root
`.gitignore` rules:

```gitignore
/.dev/tasks/*
!/.dev/tasks/AGENTS.md
```

Replace any whole-directory ignore rule for `.dev/tasks/` so Git can see the
exception. If the workspace needs planning guidance, copy the
[starter guidance](../template/.dev/tasks/AGENTS.md) to `.dev/tasks/AGENTS.md` and
add a pointer to it in the root `AGENTS.md`.

## Planning data

In `.dev/tasks/roadmap.yaml`, `tasks` contains records keyed by stable task ID.
Use workspace-relative `note` paths. Leave `note` absent for a task without
local notes. The lifecycle `state` is `open`, `in_progress`, or `done`.
The optional `status_detail` supplies the display wording. Dates use ISO
format. Priority values are `high`, `medium`, and `low`. Sizes are `S`,
`M`, `L`, and `XL`. A milestone is a workspace-defined name. `repository`
identifies the owner and `affected_repos` lists affected inventory paths.

```yaml
tasks:
  2026-11-30-workflow-review:
    title: Review the workflow
    note: .dev/tasks/2026-11-30-workflow-review/seed.md
    state: in_progress
    status_detail: Smoke tests running
    created_on: "2026-11-30"
    priority: medium
    size: S
    milestone: Release 1
    affected_repos: [flow, cli]
nodes:
  review:
    title: Workflow review
    tasks: [2026-11-30-workflow-review]
  release:
    depends_on: [review]
```

Node `depends_on` and `soft_depends_on` refer to node IDs. `sources` can contain
local paths or issue references. Local sources resolve against `.dev/tasks/`
first and then the workspace root. When a node has linked tasks, its status
is `done` if all tasks are done, `in_progress` if any is in progress,
`on_hold` if the tasks are a mix of done and open, or `open` if all are open.
A node without links uses its own status, which defaults to `open`. Open and
in-progress nodes are ready when every hard dependency is done. Soft
dependencies affect ordering.

## Migrate existing planning files

Migration requires an existing `.dev/tasks/roadmap.yaml`. Until migration
adds a `tasks` map, the legacy commands continue to use the old index.
Migration preserves explicit fields directly under a note's title, including
`Repository:`, `Affected repositories:` (comma-separated paths),
`Priority:`, `Milestone:`, and `Size:`.

1. Run `dev planning migrate --preview`. Check proposed IDs, lifecycle
   states, source links, issue references, priority conversions, and
   roadmap readiness.
2. Run `dev planning migrate` in a terminal. Resolve ambiguous IDs,
   states, tracking references, and links. Review the resulting plan and
   confirm it. Existing task rows carry forward into a fresh generated
   index. Node metadata and hard and soft dependencies carry forward.
3. Run `dev planning check`. If application was interrupted, start again
   with a preview. Once the YAML has been saved, a rerun reviews the index
   and tracking-marker updates using the saved task records. To repair just
   the index, run `dev planning render-index`.

Migration JSON includes `state`, `roadmap`, proposed `tasks` and `links`,
node IDs in `priorities` for the conversion to `medium`, `before` and
`after` readiness reports, affected index and note `files`,
`tracking_updates`, `diagnostics`, and a nullable `projection_error`. Preview
and a declined confirmation exit 0 with their respective state. Application
failures exit 1 with an `error` field. In JSON mode review output and prompts
go to stderr.

## Task commands

- `dev task new "Describe the work"` creates a seed and records it in YAML.
  Use `--repo <path>` and repeatable `--affected-repo <path>` with inventory
  paths. JSON returns `id`, `note`, `index`, and `repository`.
- `dev task list` shows `open` and `in_progress` tasks by default, oldest
  creation date first. Use `--done` for completed tasks, `--seed` for open
  tasks labelled `Seed`, `--all` for every lifecycle state, or repeat
  `--state <state>` to select explicit states. Choose one of these filter
  forms. Scripts that need completed and active tasks together can use
  `--all`. Use `--sort oldest|newest|priority|milestone|size`. Priority is highest first,
  milestone alphabetical, and size smallest first. Unassigned values come
  last. Metric ties use oldest-first order, with ID breaking date ties.
  `--affected-repo <path>` filters before sorting. JSON returns an array
  with `id`, `title`, `note`, `status`, `tracked_in`, `state`, `created_on`,
  `priority`, `milestone`, `size`, and `affected_repos`. Absent optional
  scalars are `null` and absent affected repositories are an empty array.
  The legacy listing retains its original five fields and index order.
- `dev task edit <id>` accepts `--state`, `--status-detail`, `--priority`,
  `--milestone`, `--size`, and repeatable `--affected-repo`. Supplied
  affected paths replace the current list. Use `--clear <field>` for an
  optional field. A state change clears the former detail unless the same
  edit supplies replacement wording. JSON returns the updated list entry.
- `dev issue draft <id>` returns `id`, `note`, `title`, and `body` in JSON.
  `dev task link <id> <issue-url>` returns `id`, `issue_url`, `note`, `index`,
  and `changed`. `note` can be `null` for a task without local notes.
- `dev planning render-index` returns `index` and `changed` in JSON.
  `dev planning check` returns `index_present`, `roadmap_present`, and
  `diagnostics`. It checks missing notes, unregistered affected
  repositories, graph references, dependency cycles, and a missing or
  stale generated index. `dev roadmap show` reads readiness from YAML
  independently of the generated index. Its JSON reports `roadmap_present`,
  `diagnostics`, dependency-ordered `items`, and ready node IDs in `ready`.
  Diagnostics contain `code`, `path`, and `message`. Validation
  diagnostics exit 1. A failure that prevents a result returns an `error`
  object and exits 1.

## Complete a task and review cleanup

```sh
dev worktree add --repo . --task <id> --integration-ref main feat/topic
dev task done <id> --preview
dev task done <id>
```

Preview reads local state and shows the archive and cleanup plan. Running
`task done` explicitly moves the task folder to `.dev/tasks/.finished/`, keeps
the task ID, sets its state to `done`, and regenerates the index. A task
without a note is marked done in YAML. When a run is interrupted, preview
again and retry the same command. Workbench can resume the recorded move.
Inspect both folders if it reports a conflict.

Cleanup uses the worktrees explicitly associated with this task and its
primary issue. A terminal is required for cleanup, and each action requires
its own confirmation. Without one, the local archive completes and the report
lists actions for manual follow-up. Workbench removes clean worktrees on their
recorded branch. It keeps worktrees with tracked, untracked, or ignored changes,
and shows the affected paths in the removal result. It also keeps worktrees that
are locked, detached, or in use. To review permanent removal of a worktree
with local files, use `dev worktree remove <path> --preview` first. Rerun
`dev task done` after removing the worktree to review branch cleanup. Run
cleanup from outside the worktree you intend to remove.

Branch cleanup uses the named local integration ref. Workbench shows the ref
and both commits during review and checks again before deleting. The branch
must be free of worktrees, and Git must prove its tip is an ancestor of the
integration commit. Squash merges require manual follow-up when that proof
is unavailable. Fetch a remote-tracking integration ref separately if needed.

Issue cleanup supports HTTPS issue URLs on GitHub, GitLab, and hosts configured
for those providers under `[[sources]]`. Workbench displays the exact URL
before asking to close it. Select a credential after confirming, or supply
`--token-file`, `--auth cli`, or `--auth prompt` for use after confirmation.
The CLI option uses the active `gh` or `glab` credential. Workbench leaves
issue links in the task record for follow-up. A retry reviews cleanup again.
[GitLab CLI API reference](https://docs.gitlab.com/cli/api/)

`dev task done --json` returns an object with `id`, `mode`, `archive`, and
`cleanup`. An archive result has a `state` and can include `source`,
`destination`, `note`, and `reason`. Archive preview shows `ready` or `resume`
when work remains. A successful apply reports `archived` or
`already_archived`. Cleanup entries include `action` and
`state`, with worktree or issue details and a reason when applicable.
Branch entries include `integration_ref`, `integration_commit`, and
`branch_commit` when known. The cleanup array is empty when there are no
candidates. A completed local archive with declined or unavailable cleanup
exits 0. A failed archive or attempted cleanup exits 1. An archive remains
complete if cleanup fails. Prompts and credential selection go to stderr.

## Discard an unlinked seed

Run `dev task discard <id> --preview` to review removal of an `open` task
labelled `Seed`. Run `dev task discard <id>` in a terminal and confirm the
preview to remove its local notes and YAML record in one operation. The
task never enters the completed list or gets an archive entry. Workbench
regenerates the index.

Preview reports roadmap references, tracking issues, and worktree
associations. Resolve those references separately before discarding.
If interrupted, preview the remaining work and confirm another run of
`dev task discard`.

JSON uses the purge report fields below, with `worktree_references` listing
associated paths and `roadmap_nodes` listing the referencing node IDs,
task links, and matching `sources`. Apply reports `discarded` on success.
Preview and cancellation exit 0. A blocked or failed apply exits 1.

## Purge an archived task

Run `dev task purge <id> --preview` to inspect permanent removal of an
archived task's folder and YAML record. A done task without notes has only
its YAML record to remove. Preview identifies the linked issue, when
present, and shows any archived sources or task links to detach. The issue
remains the permanent record. Purging a task without an issue removes its
last task record.

If an unfinished roadmap node still uses the task or its notes, keep the
archive until the node is complete. Purge preserves completed roadmap
nodes and their dependencies. A completed node that loses its task links
keeps its own `done` status. Any recorded task-worktree associations are
detached while the worktrees and branches stay in the Git registry.

Run `dev task purge <id>` in a terminal and confirm the reviewed plan.
Purge regenerates `INDEX.md`. When a run is interrupted, preview and
confirm again to resume. JSON reports `id`, `state`, `folder`, `entries`,
`issue`, `delete_task_record`, `roadmap_nodes`, `detach_worktrees`, and
`blockers`. Preview and cancellation exit 0. A blocked apply exits 1,
as do failures, which report an `error` field if the plan cannot complete.
Prompts and the interactive review go to stderr.

## Customize task seeds

New Copier workspaces include an editable Jinja template. Existing workspaces
can use the package's built-in template or set a workspace-relative path in
`.dev/config.toml`:

```toml
[task]
seed_template = ".dev/templates/task-seed.md.jinja"
```

The template receives `title`, `task_id`, `date` (ISO format), and
`repository` (the inventory path, or `none`). A missing file or template error
stops creation before any planning files are written. Copier preserves edits to
the workspace template.

If an existing workspace keeps its seed under `.workbench/templates/`, move
the seed to `.dev/templates/` and update `task.seed_template` to match.

## Dev Workbench development

Read the [shared planning guidance](../template/.dev/tasks/AGENTS.md) on a fresh
checkout. Edit that source when the common workflow changes.

Run `pixi run copier-refresh` to render the current working-tree template,
including uncommitted changes. It generates `.dev/tasks/AGENTS.md` and
`.dev/templates/task-seed.md.jinja` and initializes a missing local manifest
and the YAML and index for a fresh planning directory. It points the manifest at the generated seed unless you selected
a custom one. Git ignores the generated files in this repository.
It also adds or updates starter tasks in this repository's `pixi.toml` and adds
missing starter dependencies. It preserves local dependency versions, the
editable package install, and entries outside the current starter. Existing
planning files and repository inventory are preserved. Run it again after
editing the Copier template, then exercise the result with
`pixi run dev-workbench task new "Describe the work"`.

Run `pixi run --locked copier-check` for the template checks. They render a
fresh Git snapshot of the working tree, including uncommitted template changes.
When adding a starter Pixi task, dependency, script, or workspace rule, use it in
this repository too. Run `copier-refresh` to sync the starter tasks and
dependencies. Mirror the default rule text under `Shared workspace rules` in
`AGENTS.md`. Shared planning
guidance comes from `template/.dev/tasks/AGENTS.md` in both workspaces. Repository
development and Copier maintenance tasks can stay in the repository manifest.

CI also installs the pinned package in a fresh rendered workspace and exercises
the starter commands. To run that check locally, use
`DEV_WORKBENCH_TEST_PINNED=1 pixi run --locked copier-check`.

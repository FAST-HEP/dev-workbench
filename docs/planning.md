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
- `dev task list` defaults to oldest creation date first. Use
  `--sort oldest|newest|priority|milestone|size`. Priority is highest first,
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

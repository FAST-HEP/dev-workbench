# Local planning

Track this guidance so collaborators can customize it. Keep task notes, the
index, roadmap data, and issue mirrors local under `.dev/tasks/`. Put shared work
in its owning repository's issue. The
issue becomes authoritative once a local task has a tracking issue. Keep
durable designs and documentation in the appropriate repository.

| Path | Purpose |
| --- | --- |
| `.dev/tasks/AGENTS.md` | Workspace-specific guidance for planning work |
| `.dev/tasks/YYYY-MM-DD-<slug>/` | Local notes and supporting material. Include a repository name in the slug when the workspace uses that convention. |
| `.dev/tasks/INDEX.md` | A Markdown table with `Notes`, `Tracked in`, and `Status` columns |
| `.dev/tasks/roadmap.yaml` | Optional dependency graph for work that needs sequencing |
| `.dev/tasks/ROADMAP.md` | Generated roadmap, when the workspace uses one |
| `.dev/tasks/issues/` | Generated local issue mirror, when configured |

When a task has a tracking issue, add its URL to the index and put
`> Tracked in: <URL>` near the top of the task note. Record the current status
in the index. Update the index if a task moves, including into `.dev/tasks/.finished/`.
For generated mirrors, use the workspace's sync command.

## Start a task

Run `dev-workbench task new "Describe the work"` to create a dated seed
and add it to `.dev/tasks/INDEX.md`. Use `--repo <path>` to name the owning
repository by its path in the workspace inventory. Leave the option out
for workspace-wide work. Use `--json` for a result with `id`, `note`,
`index`, and `repository` fields, or an `error` field if creation fails.

Tasks with the same normalized title on the same day share an identifier.
Choose a different title if that path is already in use. If the seed was
written but the index could not be saved, follow the recovery message and
check the index with `dev-workbench planning check`.

## List tasks

Run `dev task list` for a table of task titles, status, and tracking references
in index order. The command reads `.dev/tasks/INDEX.md` and works in a read-only
workspace. It includes entries in `.finished/` and entries with plain-text
descriptions.

Use `--json` for an array of entries with `id`, `title`, `note`, `status`, and
`tracked_in`. The ID and workspace-relative note path are `null` when absent.
`tracked_in` contains an issue URL or a reference such as `repo#42` when
available. A missing or empty index returns `[]` and exits 0. If the index
cannot be read or parsed, the command exits 1 with an `error` object.

## Draft and link a tracking issue

Run `dev-workbench issue draft <task-id>` to review the title and Markdown body
from the task's indexed note. Start the note with a level-one heading. Review
the draft before filing the issue in its owning repository. Add `--json` for
`id`, `note`, `title`, and `body`.

After filing, run `dev-workbench task link <task-id> <issue-url>` to record
the issue in the note and index. The same URL can be linked again safely.
If a write was interrupted, review both files and retry with that URL.
A different link requires manual review. With `--json`, the result includes
`id`, `issue_url`, `note`, `index`, and whether anything `changed`. Both
commands report failures as an `error` field in JSON mode.

## Validate the local files

Run `dev-workbench planning check` for a terminal report or
`dev-workbench planning check --json` for structured results. The command uses
the workspace containing the nearest manifest and reads local files only.

Use a backticked folder name or a relative Markdown link in the index's
`Notes` column. For a work item without local notes, use a plain-text
description. The check reports missing referenced paths and dated task folders
that have no index entry. Additional tables are supported alongside the index.

A roadmap uses a top-level `nodes` mapping keyed by task ID. Each node can
declare `depends_on` and `soft_depends_on` as lists of node IDs, and `sources`
as a list of local paths or issue references. Local paths resolve relative to
`.dev/tasks/` first, then the workspace root. Issue URLs and references such as
`repo#42` are accepted without contacting the provider. Node metadata such as
title, status, priority, and issue remains workspace-owned. The check detects unknown
dependency IDs, cycles, and missing or unindexed local task sources. It does
not require a roadmap from workspaces that only use an index.

JSON reports contain `index_present`, `roadmap_present`, and a `diagnostics`
array with `code`, `path`, and `message` fields. Exit status is 0 for a
valid plan and 1 for validation errors. If the command cannot produce a
report, it exits with status 1 and writes a JSON object with an `error` field.

## View the roadmap

Run `dev-workbench roadmap show` to see ready work and the order implied by
the dependency graph. Open and in-progress nodes are ready once all their
hard dependencies are marked `done`. Soft dependencies affect order.
Nodes without a status default to `open`.

Use `--json` for `roadmap_present`, `diagnostics`, dependency-ordered
`items`, and `ready` (a list of node IDs). Each item contains its ID, title,
status, hard and soft dependencies, unfinished hard dependencies
(`blocked_by`), and a `ready` flag. With validation errors the command returns
the planning diagnostics and exits with status 1. An absent optional roadmap
returns an empty result and exits successfully. The command reads local
files and does not regenerate `ROADMAP.md`.

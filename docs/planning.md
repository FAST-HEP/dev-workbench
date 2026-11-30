# Local planning setup

Use the [shared planning guidance](../template/.dev/tasks/AGENTS.md) when creating
task notes, updating the task index or roadmap, or working with issue mirrors.
Copier installs that same guidance as `.dev/tasks/AGENTS.md`.

## Bootstrap and adoption

Copier creates a workspace-owned `.dev/tasks/AGENTS.md` and an empty local
`.dev/tasks/INDEX.md`. Commit the guidance so collaborators can use and customize
it. Copier updates preserve both files when they already exist.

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
and index. It points the manifest at the generated seed unless you selected
a custom one. Git ignores the generated files in this repository.
It also adds or updates starter tasks in this repository's `pixi.toml` and adds
missing starter dependencies. It preserves local dependency versions, the
editable package install, and entries outside the current starter. Existing
index content and repository inventory are preserved. Run it again after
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

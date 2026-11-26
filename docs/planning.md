# Local planning setup

Use the [shared planning guidance](../template/tasks/AGENTS.md) when creating
task notes, updating the task index or roadmap, or working with issue mirrors.
Copier installs that same guidance as `tasks/AGENTS.md`.

## Bootstrap and adoption

Copier creates a workspace-owned `tasks/AGENTS.md` and an empty local
`tasks/INDEX.md`. Commit the guidance so collaborators can use and customize
it. Copier updates preserve both files when they already exist.

Existing workspaces can keep their planning files and use these root
`.gitignore` rules:

```gitignore
/tasks/*
!/tasks/AGENTS.md
```

Replace any whole-directory ignore rule for `tasks/` so Git can see the
exception. If the workspace needs planning guidance, copy the
[starter guidance](../template/tasks/AGENTS.md) to `tasks/AGENTS.md` and
add a pointer to it in the root `AGENTS.md`.

## Customize task seeds

New Copier workspaces include an editable Jinja template. Existing workspaces
can use the package's built-in template or set a workspace-relative path in
`.dev-workbench.toml`:

```toml
[task]
seed_template = ".workbench/templates/task-seed.md.jinja"
```

The template receives `title`, `task_id`, `date` (ISO format), and
`repository` (the inventory path, or `none`). A missing file or template error
stops creation before any planning files are written. Copier preserves edits to
the workspace template.

## Dev Workbench development

This repository's `tasks/AGENTS.md` points to the shared template. Update
that template when the common workflow changes.

Run `pixi run copier-refresh` to render the current working-tree template,
including uncommitted changes. The task refreshes the rendered seed under
`build/copier-local/`, initializes a missing local manifest and index, and
points the manifest at the generated seed unless you selected a custom one.
Existing index content and repository inventory are preserved. Run it again
after editing the Copier template, then exercise the result with
`pixi run dev-workbench task new "Describe the work"`.

Run `pixi run copier-check` for the template checks. They render a fresh
snapshot of the working tree, so they also exercise uncommitted changes.

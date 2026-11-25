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

## Dev Workbench development

This repository tracks `tasks/AGENTS.md` as a symlink to the shared template.
Update the template when the shared workflow changes. To seed a local index:

```sh
[ -e tasks/INDEX.md ] || cp template/tasks/INDEX.md tasks/INDEX.md
```

# Local planning setup

Use the [shared planning guidance](../template/tasks/AGENTS.md) when creating
task notes, updating the task index or roadmap, or working with issue mirrors.
Copier installs that same guidance as `tasks/AGENTS.md`.

## Bootstrap and adoption

Copier creates `tasks/AGENTS.md` and an empty `tasks/INDEX.md`. Its ignore
rules keep both files local, and template updates preserve existing copies.
The root guidance points agents to `tasks/AGENTS.md`. Existing workspaces can
keep their planning files, add `/tasks/` to their root `.gitignore`, and copy
the [starter guidance](../template/tasks/AGENTS.md) into `tasks/AGENTS.md`
if they have no local guidance yet. Add a pointer in the root `AGENTS.md` to
read it before creating or updating tasks.

## Dev Workbench development

Use the tracked guidance directly in this repo's ignored planning area:

```sh
mkdir -p tasks
[ -e tasks/AGENTS.md ] || ln -s ../template/tasks/AGENTS.md tasks/AGENTS.md
[ -e tasks/INDEX.md ] || cp template/tasks/INDEX.md tasks/INDEX.md
```

Update the tracked template when the shared workflow changes. Keep task notes
and index entries under the local `tasks/` directory.

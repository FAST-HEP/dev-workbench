# Plan and track work

## Local planning

Keep task notes and planning files local under `.dev/tasks/` and use issues to
share work. `roadmap.yaml` holds the task records and roadmap dependencies.
`INDEX.md` is generated from it.

Run `pixi run dev task new "Describe the work"` to start a task and
`pixi run dev task list` to list tasks. Use `dev planning check` to validate
the plan and `dev roadmap show` to see ready work. Add `--json` for structured
output. For existing planning files, start with
`dev planning migrate --preview`.

```sh
pixi run dev task new "Add a validation check"
pixi run dev task list
pixi run dev planning check
pixi run dev roadmap show
```

After filing a tracking issue, associate it with a task using
`dev task link TASK_ID ISSUE_URL`. Use `dev task done TASK_ID --preview`
to review archive and cleanup actions.

## Workspace policy and worktrees

Run `pixi run dev policy show --change-size large` to see effective permissions
and whether the change needs a worktree. Use `dev worktree add --preview` to
inspect a creation plan before applying it. Run `dev worktree add --help` for the available options.

## Workspace work log

Record a short checkpoint when a decision, change, verification result, or
blocker would help someone resume. A managed worktree writes to its owning
workspace's log. The CLI stores entries by UTC date under `.dev/log/`. Add
`/.dev/log/` to your ignore file if adopting the log in an existing workspace.

```sh
pixi run dev log add 'Verified the workspace index on both output formats' \
  --task 2026-12-01-example-task --command 'pixi run --locked test' --ref .=abcdef1
pixi run dev log show --last 10 --task 2026-12-01-example-task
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

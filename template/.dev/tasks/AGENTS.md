# Local planning

Keep planning data, task notes, and issue mirrors local under `.dev/tasks/`.
Track this guidance so collaborators can customize it. Put shared work in its
owning repository's issue. Keep durable designs in the relevant repository.

| Path | Purpose |
| --- | --- |
| `roadmap.yaml` | Task records and roadmap dependencies |
| `INDEX.md` | Generated task index |
| `YYYY-MM-DD-<slug>/` | Task notes and supporting material |
| `.finished/` | Archived task notes |
| `issues/` | Issue mirror, when configured |

## Create, update, and link tasks

- Run `dev task new "Describe the work"` to create the seed and task record.
  Use `--repo <path>` for the owning repository and repeat
  `--affected-repo <path>` for affected repositories from the inventory.
- Use `dev task list` to find unfinished tasks and their stable IDs.
  Use `--done` for completed tasks, `--seed` for open task seeds, and
  `--all` for all tasks. Use `--sort` for other orders and
  `--affected-repo` to filter.
- Run `dev task edit <id>` to set lifecycle state, status detail, metrics, or
  affected repositories. See `dev task edit --help` for clearing fields.
- Run `dev issue draft <id>` to review the note before filing an issue. Start
  the note with a level-one heading. After filing, run
  `dev task link <id> <issue-url>`. The task record and the note's
  `> Tracked in:` marker use the primary tracking reference. Retry an
  interrupted link with the same URL.
- Use the stable task ID in roadmap links. If a task note moves, update its
  workspace-relative path in the task record and keep the ID.

## Complete a task

- Associate worktrees with `dev worktree add --task <id>` and record the
  intended integration target with `--integration-ref <ref>`.
- Review `dev task done <id> --preview` before running `dev task done <id>`.
  The command archives the task and separately confirms any optional Git
  or issue cleanup. Keep declined items for manual follow-up.
- If an archive was interrupted, preview and rerun it before editing paths.
  It resumes the recorded move. Run `dev planning check` after completion.

- Review `dev task purge <id> --preview` before permanently removing an
  archived task with `dev task purge <id>`. Keep records used by unfinished
  roadmap nodes until those nodes complete. The tracking issue, when
  present, is the permanent record.

- To abandon an unlinked seed, review `dev task discard <id> --preview`
  and confirm `dev task discard <id>`. Resolve roadmap, issue, and
  worktree references before discarding.

## Check the plan

- Run `dev planning check` after changing the YAML or moving a note. If it
  reports a missing or stale index, run `dev planning render-index` and
  validate again. Edit the YAML to change index content.
- Run `dev roadmap show` to check readiness. Node `depends_on` and
  `soft_depends_on` entries refer to node IDs. Node `tasks` entries refer to
  task IDs. Use `sources` for other local file and issue references.
- When `roadmap.yaml` has no `tasks` map, use
  `dev planning migrate --preview` to review conversion from the legacy
  index. Run `dev planning migrate` in a terminal to review and confirm the
  changes. If application is interrupted, start with a fresh preview.
- Add `--json` to task and planning commands for structured output.

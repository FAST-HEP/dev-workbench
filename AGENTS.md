# Dev Workbench development

When available, read the local deployment design at `.dev/docs/superpowers/specs/2026-11-24-dev-workbench-design.md` before changing bootstrap, discovery, authentication, import, or checkout.

## Shared workspace rules

- Resolve the workspace from the nearest enclosing root with `.dev/config.toml`, or from the owning workspace in a registered Workbench worktree. Use its accepted inventory to scope operations. Preserve dirty checkouts and untracked files.
- Use `dev policy show` to review workspace permissions and worktree requirements before editing. Hand off commits and verification results for a human to review and push.
- For reviews or research that inspect code across files on a forge, reuse the registered local checkout. If none is available, clone into `[workspace].external_dir` from the workspace config (default `external/`, relative to the workspace root). Inspect the relevant ref locally and preserve existing branches and uncommitted changes.
- Read `.dev/tasks/AGENTS.md` before creating or updating local planning notes.
- On resuming work, read relevant checkpoints with `dev log show`. Record meaningful checkpoints with `dev log add --quiet` and include a task ID when available.
- Follow Conventional Commits for commits.
- Apply the `AI` label to pull requests and merge requests with AI-assisted changes.

## Workspace operations

- Keep status and discovery previews read-only. Import writes the manifest. Checkout clones missing repositories and reports existing matches or conflicts.
- For commands that ask for decisions before applying changes, record those decisions in a private temporary file and apply from that file. Delete it after successful application or cancellation. Keep credentials out of the file and require fresh review before retrying a failed or interrupted action.
- Exercise Git operations against temporary repositories in tests. If destructive commands are added later, provide a dry run and require interactive confirmation before execution.
- Require explicit credential selection for authenticated discovery. Keep tokens out of command arguments, logs, manifests, and commits. Follow the [documented credential options](docs/getting-started.md#choose-credentials).

## Command output

- Give every operational command human-readable output by default and a documented `--json` mode. Render both from the same result data and preserve exit codes across formats.
- In JSON mode, emit one parseable result on stdout. Send prompts, progress, and diagnostics to stderr. Preserve interactive confirmation requirements.

## Development and planning

- Once Pixi tasks exist, use the relevant tasks for verification. For packaging changes, verify the pinned package from a separate consumer workspace.
- Keep internal designs in `.dev/docs/` and local planning notes in `.dev/tasks/`. Before creating task notes or changing the index, roadmap, or issue mirrors, read the planning guidance. On a fresh checkout, read the [template source](template/.dev/tasks/AGENTS.md). The `copier-refresh` task generates the local copy. Update the relevant command documentation when behaviour changes.
- Consult the local roadmap at `.dev/docs/roadmap.md` when planning new commands or adapting FAST-HEP scripts.

## Commits

- Keep each commit to one logical change.

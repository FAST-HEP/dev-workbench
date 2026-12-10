# Get started

Use Pixi to install and run Dev Workbench in a Python 3.13 or newer environment.
Git handles cloning and checkout authentication. Use Copier if you want to
generate a workspace.

## Start a workspace

Generate a workspace with Copier using a release tag that supports the layout below.

```sh
copier copy --vcs-ref <release-tag> https://github.com/FAST-HEP/dev-workbench.git <workspace-dir>
```

When prompted, use `https://github.com/FAST-HEP/dev-workbench.git` as the package repository. Leave the package revision blank to pin the exact template commit, or enter an explicit tag or commit. Copier creates a Pixi manifest, an empty repository inventory, and starter `AGENTS.md` guidance. You can override the Conventional Commits and `AI` review label defaults during setup.

If a workspace has a saved package revision, use `copier update --data package_ref=` to switch it to the template commit on update.

## Adopt an existing workspace

Add `fasthep-dev-workbench` to your Pixi manifest under `[pypi-dependencies]`, using the Git URL and a pinned `rev`. Existing tasks, guidance, and checkout paths can stay in place. When upgrading, add `extras = ["github", "gitlab"]` to keep both Python forge clients, or select the extra for the forge you use. GitHub discovery and issue closure use the `github` extra. GitLab token-based discovery and closure use the `gitlab` extra. GitLab's `glab` credential route uses the CLI directly.

For example, add or merge these entries into `pixi.toml`.

```toml
[pypi-dependencies]
fasthep-dev-workbench = { git = "https://github.com/FAST-HEP/dev-workbench.git", rev = "<release-tag>", extras = ["github", "gitlab"] }
```

When upgrading a workspace with the old layout, move `.dev-workbench.toml` to
`.dev/config.toml` and `tasks/` to `.dev/tasks/`. Keep the existing inventory
and notes. Inventory paths still start at the workspace root.

For a workspace without a config, create one from the workspace root:

```sh
mkdir -p .dev
[ -f .dev/config.toml ] || touch .dev/config.toml
```

You can populate the manifest manually, discover repositories from a configured
source, or import existing checkouts.

```toml
[[repositories]]
path = "analysis"
url = "git@codeberg.org:example/analysis.git"

[[sources]]
name = "lab"
provider = "gitlab"
host = "gitlab.example.org"
namespace = "research/physics"
include_subgroups = true
```

Use `provider = "github"` and the organisation name as `namespace` for GitHub discovery. Individual repositories can use any Git host.
Discovery uses SSH clone URLs by default. Set `clone_protocol = "https"` on a
source to import HTTPS URLs. Existing inventory URLs keep their current protocol.

```sh
pixi run dev-workbench discover lab --token-file /path/to/token
pixi run dev-workbench checkout
pixi run dev-workbench status
```

Discovery prompts you to accept (`y`), skip (`n` or Enter), or stop and save earlier choices (`s`) at each candidate. Use `--all` for a single confirmation. Discovery updates the inventory. Checkout is a separate step that clones missing repositories using your normal Git credentials. With `--token-file`, discovery works without `gh` or `glab`.

## Choose credentials

For remote discovery, select a token file with `--token-file`, enter a token with
`--auth prompt`, or use the active `gh` or `glab` credential with `--auth cli`.
The command offers these choices in an interactive terminal. Keep tokens out of
the inventory and command arguments.

In a terminal, press a displayed single-key choice such as `y`, `n`, or `s`
to answer immediately. Press Enter to use the displayed default. Submit text
answers such as task IDs and token file paths with Enter.

See [Manage repositories](workspace.md#import-local-checkouts) to register
existing checkouts and preview inventory changes.

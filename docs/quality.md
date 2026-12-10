# Quality ratchet

Install the `quality` extra in a Python 3.13 or newer environment. It installs Ruff and
Vulture. Run from the package repository or pass `--root PATH`. A Pixi consumer
can pin a release that includes the command.

```toml
[pypi-dependencies]
fasthep-dev-workbench = { git = "https://github.com/FAST-HEP/dev-workbench.git", rev = "<release-tag>", extras = ["quality"] }

[tasks]
quality = "dev-workbench quality all"
```

The command reads these optional settings from the repository's `pyproject.toml`
and uses the values shown by default.

```toml
[tool.fasthep-quality]
source = "src"
tests = "tests"
baseline = ".quality-baseline.json"
file-lines = 600
function-lines = 80
complexity = 15
test-budgets = false
```

- `dead-code` runs Vulture at 60% confidence over the source tree.
- `repeated-helpers` counts private function names defined in at least three files
  within each tree independently.
- `budgets` checks source file length, function length, and Ruff C901 complexity.
  Set `test-budgets = true` to include test file and function lengths. Complexity
  applies to the source tree.
- `test-imports` flags private names imported in tests through relative imports
  or absolute imports from the configured test tree. Give shared helpers public names.
- `all` runs all four checks.

Use `--update --allow-growth` to create an initial baseline and review the
resulting file before committing it. Later, `--update` can shrink the baseline.
If any selected check finds new or larger findings, the update leaves the
whole file untouched unless you pass `--allow-growth`. Select an individual
check to update only its findings. The baseline stores `schema_version` and
the findings grouped by check.

`--json` returns the baseline path, schema version, and a `checks` object keyed by
check name. Each check reports current `findings` and their values, `regressions`
with their previous values (or `null` for new findings), and `resolved` keys.
`accepted` records whether a baseline update was accepted, and `updated` records
whether the file changed. Both formats exit 1 for unaccepted regressions or
execution errors. JSON execution errors contain an `error` string.

## Configure an isolated Pixi environment

When generating a workspace with Copier, set `quality_ratchet=true` to add
a quality-only Python 3.13 environment, the ratchet tasks, and contributor
guidance. Copier creates a `[tool.fasthep-quality]` table in `pyproject.toml`
when the file is absent. If you already have a `pyproject.toml`, add the table
there if you want settings other than the defaults shown above.

Run `pixi run --locked -e quality quality` after locking the environment.
The separate environment lets a package retain its existing supported Python
versions. Repository-specific layer checks can continue to run in the
package's own environment.

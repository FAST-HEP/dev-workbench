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
```

- `dead-code` runs Vulture at 60% confidence over the source tree.
- `repeated-helpers` counts private function names defined in at least three files
  within each tree independently.
- `budgets` checks source file length, function length, and Ruff C901 complexity.
- `all` runs the three checks.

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

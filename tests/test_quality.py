import json

import pytest
from typer.testing import CliRunner

from dev_workbench.cli import app


def test_quality_baseline_growth_and_shrink(tmp_path):
    (tmp_path / "pyproject.toml").write_text("""
[tool.fasthep-quality]
source = "lib"
baseline = "baseline.json"
file-lines = 3
function-lines = 2
complexity = 1
""")
    source = tmp_path / "lib"
    source.mkdir()
    module = source / "module.py"
    module.write_text("def choose(flag):\n    if flag:\n        return 1\n    return 0\n")
    runner = CliRunner()

    def run(*args, code=0):
        result = runner.invoke(app, ["quality", "all", "--root", str(tmp_path), *args])
        assert result.exit_code == code, result.output
        return result

    report = json.loads(run("--json", code=1).stdout)
    budgets = report["checks"]["budgets"]
    assert budgets["findings"] == {
        "complexity::lib/module.py::choose": 2,
        "file::lib/module.py": 5,
        "lines::lib/module.py::choose": 4,
    }
    assert budgets["regressions"] == dict.fromkeys(budgets["findings"])
    assert "budgets: 3 new or grown findings" in run(code=1).stdout
    baseline = tmp_path / "baseline.json"
    assert not baseline.exists()
    assert not json.loads(run("--update", "--json", code=1).stdout)["updated"]
    assert not baseline.exists()
    assert json.loads(run("--update", "--allow-growth", "--json").stdout)["updated"]
    original = baseline.read_bytes()
    assert json.loads(original)["schema_version"] == 1

    module.write_text("def choose(flag):\n    if flag:\n        return 1\n    return 0\n\n")
    assert not json.loads(run("--update", "--json", code=1).stdout)["updated"]
    assert baseline.read_bytes() == original

    module.write_text("")
    assert json.loads(run("--update", "--json").stdout)["updated"]
    assert json.loads(baseline.read_bytes())["checks"]["budgets"] == {}


def test_repeated_helpers_count_files_per_tree(tmp_path):
    (tmp_path / "pyproject.toml").touch()
    for tree, count in (("src", 3), ("tests", 2)):
        directory = tmp_path / tree
        directory.mkdir()
        for index in range(count):
            (directory / f"module_{index}.py").write_text(
                "def _helper(): pass\nasync def _helper(): pass\ndef __dunder__(): pass\n"
            )
    result = CliRunner().invoke(app, ["quality", "repeated-helpers", "--root", str(tmp_path), "--json"])
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["checks"]["repeated-helpers"]["findings"] == {"src::_helper": 3}


@pytest.mark.parametrize("error", ["invalid source", "invalid baseline"])
def test_quality_errors_preserve_baseline(tmp_path, error):
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / "src").mkdir()
    baseline = tmp_path / ".quality-baseline.json"
    original = (
        '{"schema_version": 1, "checks": {}}' if error == "invalid source"
        else '{"schema_version": 2, "checks": {}}'
    )
    baseline.write_text(original)
    (tmp_path / "src/broken.py").write_text("def broken(")
    result = CliRunner().invoke(
        app, ["quality", "all", "--root", str(tmp_path), "--update", "--allow-growth", "--json"],
    )
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]
    assert baseline.read_text() == original

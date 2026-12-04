import gzip
import json
from datetime import UTC, datetime

import pytest

from dev_workbench import work_log
from dev_workbench.cli import main


@pytest.fixture
def workspace(tmp_path, monkeypatch, capsys):
    dev = tmp_path / ".dev"
    dev.mkdir()
    (dev / "config.toml").write_text('[[repositories]]\npath = "flow"\nurl = "https://example.org/flow.git"\n')
    monkeypatch.chdir(tmp_path)

    def run(*args, code=0):
        assert main(["log", *args]) == code
        return capsys.readouterr()

    return dev, run


def test_log_append_and_reports_share_one_entry(workspace, monkeypatch):
    dev, run = workspace
    monkeypatch.setattr(work_log, "utc_now", lambda: datetime(2026, 12, 4, 15, 21, tzinfo=UTC))
    assert json.loads(run("show", "--json").out) == []
    assert json.loads(run("compact", "--preview", "--json").out) == []
    assert not (dev / "log").exists()

    result = run(
        "add", "Verified the change", "--quiet", "--task", "workspace-index",
        "--command", "pixi run --locked test", "--tool", "rg", "--skill", "review",
        "--ref", "flow=909e703", "--ref", ".=8a50a00",
    )
    assert (result.out, result.err) == ("", "")
    result = run("add", "Asked for review", "--json")
    assert json.loads(result.out)["summary"] == "Asked for review"

    result = run("show", "--task", "workspace-index", "--json")
    [entry] = json.loads(result.out)
    assert entry == {
        "timestamp": "2026-12-04T15:21:00.000000Z",
        "summary": "Verified the change",
        "task": "workspace-index",
        "commands": ["pixi run --locked test"],
        "tools": ["rg"],
        "skills": ["review"],
        "refs": [{"repository": "flow", "commit": "909e703"}, {"repository": ".", "commit": "8a50a00"}],
    }
    assert run("show", "--last", "1").out.endswith("Asked for review\n")
    report = run("report", "2026-12-04").out
    assert report.startswith("# Workspace work log for 2026-12-04 (UTC)")
    assert report.index("Verified the change") < report.index("Asked for review")
    assert "Commands — pixi run --locked test" in report
    assert run("add", "Bad reference", "--ref", "outside=909e703", code=1).err


def test_sparse_dates_compact_and_resume_without_duplicate_entries(workspace, monkeypatch):
    dev, run = workspace
    for day in (1, 3, 4, 8, 9, 12, 17, 23, 27):
        monkeypatch.setattr(work_log, "utc_now", lambda day=day: datetime(2026, 1, day, tzinfo=UTC))
        run("add", f"Day {day}", "--quiet")
    monkeypatch.setattr(work_log, "utc_now", lambda: datetime(2026, 2, 1, tzinfo=UTC))
    directory = dev / "log"
    (directory / "2026-01-26.jsonl").write_text("\n")
    eighth = directory / "2026-01-08.jsonl"
    eighth.with_suffix(".jsonl.gz").write_bytes(gzip.compress(eighth.read_bytes()))
    eighth.unlink()

    assert [entry["summary"] for entry in json.loads(run("show", "--json").out)] == [
        "Day 27", "Day 23", "Day 17", "Day 12", "Day 9", "Day 8", "Day 4",
    ]
    assert [entry["summary"] for entry in json.loads(
        run("show", "--since", "2026-01-01", "--until", "2026-01-04", "--json").out,
    )] == ["Day 4", "Day 3", "Day 1"]
    before = run("report", "2026-01-01").out
    report = json.loads(run("compact", "--preview", "--json").out)
    assert [result["day"] for result in report] == ["2026-01-03", "2026-01-01"]
    assert all(result["state"] == "ready" for result in report)
    first = directory / "2026-01-01.jsonl"
    third = directory / "2026-01-03.jsonl"
    first_archive = first.with_suffix(".jsonl.gz")
    third_archive = third.with_suffix(".jsonl.gz")
    assert not first_archive.exists()
    first_archive.write_bytes(gzip.compress(first.read_bytes()))
    third_archive.write_bytes(gzip.compress(b"different content"))
    assert run("report", "2026-01-01").out == before

    result = json.loads(run("compact", "--json", code=1).out)
    assert [day["state"] for day in result] == ["failed", "compacted"]
    assert third.is_file() and not first.exists()
    assert run("report", "2026-01-01").out == before
    third_archive.unlink()
    assert json.loads(run("compact", "--json").out)[0]["state"] == "compacted"
    assert not third.exists() and third_archive.exists()
    assert json.loads(run("compact", "--json").out) == []
    assert json.loads(run("show", "--day", "2026-01-03", "--json").out)[0]["summary"] == "Day 3"


def test_read_only_log_policy_and_external_symlink(workspace, tmp_path):
    dev, run = workspace
    (dev / "config.toml").write_text('[policy]\npreset = "read-only"\n')
    assert json.loads(run("show", "--json").out) == []
    assert "policy denies log.add" in run("add", "--quiet", "Checkpoint", code=1).err
    assert "policy denies log.compact" in run("compact", code=1).err
    assert not (dev / "log").exists()
    outside = tmp_path / "outside"
    outside.mkdir()
    (dev / "log").symlink_to(outside)
    assert "workspace-local directory" in run("show", code=1).err

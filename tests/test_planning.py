import json

import pytest

from dev_workbench.cli import main


@pytest.fixture(autouse=True)
def workspace_config(tmp_path):
    config = tmp_path / ".dev/config.toml"
    config.parent.mkdir()
    config.touch()


def test_task_list_reads_index_in_order_under_read_only_policy(tmp_path, monkeypatch, capsys):
    (tmp_path / ".dev/config.toml").write_text('[policy]\npreset = "read-only"\n')
    index = tmp_path / ".dev/tasks/INDEX.md"
    index.parent.mkdir()
    original = (
        "| Notes | Tracked in | Status |\n| --- | --- | --- |\n"
        "| [Research \\| review](2026-11-25-research/plan.md#details) | <https://example.org/issues/1> | In progress |\n"
        "| `.finished/2026-11-25-closed` | project#42 | Done |\n"
        "| Follow up | [Issue](https://token@example.org/issues/2) | Open |\n"
        "\n| Repository | Status |\n| --- | --- |\n| example | unrelated |\n"
    )
    index.write_text(original)
    monkeypatch.chdir(index.parent)

    assert main(["task", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {"id": "2026-11-25-research", "title": "Research | review", "note": ".dev/tasks/2026-11-25-research/plan.md",
         "status": "In progress", "tracked_in": "https://example.org/issues/1"},
        {"id": "2026-11-25-closed", "title": ".finished/2026-11-25-closed", "note": ".dev/tasks/.finished/2026-11-25-closed",
         "status": "Done", "tracked_in": "project#42"},
        {"id": None, "title": "Follow up", "note": None, "status": "Open", "tracked_in": None},
    ]
    monkeypatch.setenv("COLUMNS", "90")
    assert main(["task", "list"]) == 0
    output = capsys.readouterr().out
    assert output.splitlines()[0].split() == ["Task", "Status", "Tracked", "in"]
    assert "Research | review" in output and "ID: 2026-11-25-research" in output
    between_tasks = output.split("ID: 2026-11-25-research", 1)[1].split(".finished/2026-11-25-closed", 1)[0]
    assert any(set(line.strip()) == {"─"} for line in between_tasks.splitlines())
    assert "In progress" in output and "https://example.org/issues/1" in output
    assert "Follow up" in output and "Open" in output and "token@example.org" not in output
    assert index.read_text() == original


def test_task_list_handles_missing_and_invalid_index(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["task", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(["task", "list"]) == 0
    assert "No tasks" in capsys.readouterr().out
    index = tmp_path / ".dev/tasks/INDEX.md"
    assert not index.parent.exists()
    index.parent.mkdir()
    index.write_text("# Broken index\n")
    assert main(["task", "list", "--json"]) == 1
    assert ".dev/tasks/INDEX.md" in json.loads(capsys.readouterr().out)["error"]
    assert main(["task", "list"]) == 1
    assert ".dev/tasks/INDEX.md" in capsys.readouterr().err


def test_planning_check_supports_both_index_forms(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    first = tasks / "2026-11-25-first"
    second = tasks / ".finished/2026-11-25-second"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (second / "notes.md").touch()
    index = tasks / "INDEX.md"
    index.write_text(
        "| Notes | Tracked in | Status |\n"
        "| --- | --- | --- |\n"
        "| `2026-11-25-first` | | draft |\n"
        "| [Second](.finished/2026-11-25-second/notes.md) | | done |\n"
        "| No local notes | | done |\n\n"
        "| Repository | Notes |\n"
        "| --- | --- |\n"
        "| repo | ignored |\n"
    )
    monkeypatch.chdir(first)
    assert main(["planning", "check", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "index_present": True,
        "roadmap_present": False,
        "diagnostics": [],
    }


def test_planning_check_reports_local_defects(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    (tmp_path / "notes.md").touch()
    (tasks / "2026-11-25-unindexed").mkdir(parents=True)
    (tasks / "INDEX.md").write_text(
        "| Notes | Tracked in | Status |\n"
        "| --- | --- | --- |\n"
        "| [Missing](2026-11-25-missing/notes.md) | | draft |\n"
    )
    (tasks / "roadmap.yaml").write_text(
        "nodes:\n"
        "  first:\n"
        "    depends_on: [second, unknown]\n"
        "    sources: [2026-11-25-unindexed]\n"
        "  second:\n"
        "    soft_depends_on: [first]\n"
        "    sources: [missing.md, notes.md, repo#42]\n"
    )
    monkeypatch.chdir(tmp_path)
    assert main(["planning", "check", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["roadmap_present"]
    assert {issue["code"] for issue in report["diagnostics"]} == {
        "missing-index-path",
        "unindexed-task",
        "unknown-dependency",
        "dependency-cycle",
        "unindexed-roadmap-source",
        "missing-roadmap-source",
    }
    assert sum(issue["code"] == "missing-roadmap-source" for issue in report["diagnostics"]) == 1
    assert main(["planning", "check"]) == 1
    summary = capsys.readouterr().out
    assert all(issue["message"] in summary for issue in report["diagnostics"])


def test_task_new_creates_first_seed_and_index(tmp_path, monkeypatch, capsys):
    (tmp_path / ".dev/config.toml").write_text(
        '[[repositories]]\npath = "repos/flow"\nurl = "git@example.org:flow.git"\n'
    )
    (tmp_path / "repos/flow").mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "repos/flow")

    assert main(["task", "new", "Inspect café | pipeline", "--repo", "repos/flow", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["id"].endswith("-inspect-cafe-pipeline")
    assert result["repository"] == "repos/flow"
    note = tmp_path / result["note"]
    assert note.read_text().startswith("# Inspect café | pipeline\n")
    assert "repos/flow" in note.read_text()
    index = tmp_path / result["index"]
    assert result["id"] in index.read_text()
    assert main(["planning", "check", "--json"]) == 0
    assert not json.loads(capsys.readouterr().out)["diagnostics"]


def test_task_new_preserves_existing_index_and_rejects_duplicate(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    tasks.mkdir()
    index = tasks / "INDEX.md"
    original = (
        "# My tasks\n\n"
        "| Notes | Tracked in | Status |\n"
        "| --- | --- | --- |\n"
        "| Issue only | | done |\n\n"
        "| Repository | Notes |\n"
        "| --- | --- |\n"
        "| flow | preserve |\n"
    )
    index.write_text(original)
    monkeypatch.chdir(tmp_path)

    assert main(["task", "new", "Write notes"]) == 0
    assert "seed.md" in capsys.readouterr().out
    updated = index.read_text()
    seed_row = next(line for line in updated.splitlines() if "write-notes/seed.md" in line)
    assert updated.replace(seed_row + "\n", "") == original
    note = next(tasks.glob("*/seed.md"))
    note.write_text("Keep my edits\n")
    assert main(["task", "new", "Write notes", "--json"]) == 1
    assert "already exists" in json.loads(capsys.readouterr().out)["error"]
    assert note.read_text() == "Keep my edits\n"
    assert index.read_text() == updated


def test_task_new_rejects_unregistered_repository(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["task", "new", "New task", "--repo", "missing", "--json"]) == 1
    assert "accepted inventory" in json.loads(capsys.readouterr().out)["error"]
    assert not (tmp_path / ".dev/tasks").exists()


def test_task_new_reports_recovery_if_index_write_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    def fail_replace(*args):
        raise OSError("simulated write failure")

    monkeypatch.setattr("os.replace", fail_replace)
    assert main(["task", "new", "Recover this task", "--json"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    note, = (tmp_path / ".dev/tasks").glob("*/seed.md")
    assert str(note.relative_to(tmp_path)) in error
    assert not (tmp_path / ".dev/tasks/INDEX.md").exists()
    assert not (tmp_path / ".dev/tasks/.task-new.lock").exists()


def test_task_new_renders_workspace_template(tmp_path, monkeypatch, capsys):
    (tmp_path / ".dev/config.toml").write_text(
        '[task]\nseed_template = "templates/task.md.jinja"\n'
    )
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "task.md.jinja").write_text(
        "# {{ title }}\n\n"
        "ID: {{ task_id }}\n"
        "Date: {{ date }}\n"
        "Owner: {{ repository or 'workspace' }}\n"
    )
    monkeypatch.chdir(tmp_path)
    assert main(["task", "new", "Custom seed", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (tmp_path / result["note"]).read_text() == (
        f"# Custom seed\n\nID: {result['id']}\nDate: {result['id'][:10]}\nOwner: workspace\n"
    )


def test_task_new_invalid_template_leaves_planning_files_untouched(tmp_path, monkeypatch, capsys):
    (tmp_path / ".dev/config.toml").write_text('[task]\nseed_template = "seed.jinja"\n')
    (tmp_path / "seed.jinja").write_text("{{ misspelled }}\n")
    monkeypatch.chdir(tmp_path)
    assert main(["task", "new", "Invalid template", "--json"]) == 1
    assert "misspelled" in json.loads(capsys.readouterr().out)["error"]
    assert not (tmp_path / ".dev/tasks").exists()


def test_issue_draft_and_task_link_complete_local_flow(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["task", "new", "Plan the first issue", "--json"]) == 0
    task = json.loads(capsys.readouterr().out)
    note = tmp_path / task["note"]
    index = tmp_path / task["index"]
    seed = "# Plan the first issue\n\n## Goal\n\nReview the import flow.\n"
    note.write_text(seed)
    original_index = index.read_text()
    (note.parent / "private.md").write_text("Exclude this unrelated note.\n")

    assert main(["issue", "draft", task["id"], "--json"]) == 0
    draft = json.loads(capsys.readouterr().out)
    assert draft["title"] == "Plan the first issue"
    assert draft["body"] == "## Goal\n\nReview the import flow."
    assert main(["issue", "draft", task["id"]]) == 0
    assert capsys.readouterr().out == f"# {draft['title']}\n\n{draft['body']}\n"
    assert note.read_text() == seed
    assert index.read_text() == original_index

    url = "https://gitlab.example.org/team/project/-/issues/42"
    assert main(["task", "link", task["id"], url, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"]
    linked_note = note.read_text()
    linked_index = index.read_text()
    assert f"> Tracked in: {url}" in linked_note
    assert f"| <{url}> | Seed |" in linked_index

    assert main(["task", "link", task["id"], url, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"] is False
    assert main(["task", "link", task["id"], url.replace("42", "43"), "--json"]) == 1
    assert "already linked" in json.loads(capsys.readouterr().out)["error"]
    assert note.read_text() == linked_note
    assert index.read_text() == linked_index


def test_task_link_recovers_when_only_the_note_was_updated(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    task_id = "2026-11-25-existing"
    note = tasks / ".finished" / task_id / "notes.md"
    note.parent.mkdir(parents=True)
    url = "https://github.com/example/project/issues/10"
    note.write_text(f"# Existing task\n\n> Tracked in: {url}\n\nKeep the note.\n")
    index = tasks / "INDEX.md"
    index.write_text(
        "| Notes | Tracked in | Status |\n"
        "| --- | --- | --- |\n"
        f"| [Existing task](.finished/{task_id}/notes.md) | | done \\| verified |\n"
    )
    monkeypatch.chdir(tmp_path)
    assert main(["task", "link", task_id, url, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"]
    assert f"| <{url}> | done \\| verified |" in index.read_text()
    assert note.read_text().count("> Tracked in:") == 1


def test_task_link_rejects_credentials_before_writing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["task", "new", "Safe issue link", "--json"]) == 0
    task = json.loads(capsys.readouterr().out)
    note = tmp_path / task["note"]
    index = tmp_path / task["index"]
    before = (note.read_bytes(), index.read_bytes())

    assert main(["task", "link", task["id"], "https://token@example.org/repo/issues/1", "--json"]) == 1
    response = capsys.readouterr()
    assert "credentials" in json.loads(response.out)["error"]
    assert "token@example.org" not in response.out + response.err
    assert (note.read_bytes(), index.read_bytes()) == before


def test_roadmap_show_orders_dependencies_without_blocking_on_soft_ones(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    tasks.mkdir()
    (tmp_path / "workspace-design.md").touch()
    roadmap = tasks / "roadmap.yaml"
    roadmap.write_text(
        "nodes:\n"
        "  blocked-work:\n"
        "    depends_on: [open-dependency]\n"
        "  soft-work:\n"
        "    title: Soft dependency example\n"
        "    sources: [workspace-design.md]\n"
        "    depends_on: [completed]\n"
        "    soft_depends_on: [open-dependency]\n"
        "  future:\n"
        "    status: deferred\n"
        "  open-dependency: {}\n"
        "  completed:\n"
        "    status: done\n"
    )
    before = roadmap.read_bytes()
    monkeypatch.chdir(tmp_path)

    assert main(["roadmap", "show", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["roadmap_present"] and not report["diagnostics"]
    assert report["ready"] == ["open-dependency", "soft-work"]
    items = {item["id"]: item for item in report["items"]}
    order = list(items)
    assert order.index("open-dependency") < order.index("blocked-work")
    assert order.index("open-dependency") < order.index("soft-work")
    assert items["blocked-work"]["blocked_by"] == ["open-dependency"]
    assert items["soft-work"]["blocked_by"] == []
    assert items["soft-work"]["soft_depends_on"] == ["open-dependency"]

    assert main(["roadmap", "show"]) == 0
    human = capsys.readouterr().out
    assert "Ready: open-dependency, soft-work" in human
    assert "Soft dependency example" in human
    assert "waiting for open-dependency" in human
    assert roadmap.read_bytes() == before


def test_roadmap_show_reuses_planning_diagnostics(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    tasks.mkdir()
    (tasks / "roadmap.yaml").write_text(
        "nodes:\n"
        "  one:\n"
        "    depends_on: [missing, two]\n"
        "  two:\n"
        "    soft_depends_on: [one]\n"
    )
    monkeypatch.chdir(tmp_path)
    assert main(["planning", "check", "--json"]) == 1
    validated = json.loads(capsys.readouterr().out)
    assert main(["roadmap", "show", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["diagnostics"] == validated["diagnostics"]
    assert report["items"] == report["ready"] == []


def test_roadmap_show_handles_workspace_without_roadmap(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["roadmap", "show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "roadmap_present": False, "diagnostics": [], "items": [], "ready": [],
    }
    assert not (tmp_path / ".dev/tasks").exists()

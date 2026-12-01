import json
import os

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

    replace = os.replace
    monkeypatch.setattr("os.replace", fail_replace)
    assert main(["task", "new", "Recover this task", "--json"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    note, = (tmp_path / ".dev/tasks").glob("*/seed.md")
    assert str(note.relative_to(tmp_path)) in error
    assert not (tmp_path / ".dev/tasks/INDEX.md").exists()
    monkeypatch.setattr("os.replace", replace)
    assert main(["task", "new", "Recover this task", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["note"] == str(note.relative_to(tmp_path))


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


def test_yaml_tasks_drive_readiness_after_edit_and_archive(tmp_path, monkeypatch, capsys):
    config = tmp_path / ".dev/config.toml"
    config.write_text('[[repositories]]\npath = "flow"\nurl = "git@example.org:flow.git"\n')
    tasks = tmp_path / ".dev/tasks"
    tasks.mkdir()
    roadmap = tasks / "roadmap.yaml"
    roadmap.write_text(
        "nodes:\n"
        "  milestone:\n"
        "    tasks: [review]\n"
        "  downstream:\n"
        "    depends_on: [milestone]\n"
        "tasks:\n"
        "  review:\n"
        "    title: Standalone review\n"
        "    state: done\n"
        "    size: XL\n"
        "    priority: low\n"
    )
    monkeypatch.chdir(tmp_path)
    assert main(["task", "new", "Test workflows", "--affected-repo", "flow", "--json"]) == 0
    created = json.loads(capsys.readouterr().out)
    task_id = created["id"]
    roadmap.write_text(roadmap.read_text().replace("- review\n", f"- review\n    - {task_id}\n"))
    assert main(["roadmap", "show", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ready"] == []
    assert report["items"][0]["status"] == "on_hold"

    assert main(["task", "edit", task_id, "--state", "in_progress", "--status-detail", "Testing",
                 "--size", "S", "--priority", "high", "--milestone", "Release", "--json"]) == 0
    task = json.loads(capsys.readouterr().out)
    assert task["status"] == "Testing"
    assert main(["task", "list", "--all", "--sort", "size", "--json"]) == 0
    assert [task["id"] for task in json.loads(capsys.readouterr().out)] == [task_id, "review"]
    assert main(["task", "list", "--sort", "priority", "--affected-repo", "flow", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [task]
    assert main(["roadmap", "show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ready"] == ["milestone"]

    assert main(["task", "edit", task_id, "--state", "done", "--clear", "size", "--json"]) == 0
    edited = json.loads(capsys.readouterr().out)
    assert edited["status"] == "Done" and edited["size"] is None
    archive = tasks / ".finished" / task_id
    archive.parent.mkdir()
    (tmp_path / created["note"]).parent.rename(archive)
    roadmap.write_text(roadmap.read_text().replace(created["note"], f".dev/tasks/.finished/{task_id}/seed.md"))
    assert main(["planning", "check", "--json"]) == 1
    assert [diagnostic["code"] for diagnostic in json.loads(capsys.readouterr().out)["diagnostics"]] == [
        "stale-task-index",
    ]
    assert main(["roadmap", "show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ready"] == ["downstream"]
    assert main(["planning", "render-index", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"]
    index = (tasks / "INDEX.md").read_text()
    assert f".finished/{task_id}/seed.md" in index and "Affected repositories" in index
    assert main(["planning", "check", "--json"]) == 0
    capsys.readouterr()
    config.write_text('[policy]\npreset = "read-only"\n')
    assert main(["task", "list", "--done", "--affected-repo", "flow", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["affected_repos"] == ["flow"]
    assert main(["planning", "check", "--json"]) == 1
    assert [diagnostic["code"] for diagnostic in json.loads(capsys.readouterr().out)["diagnostics"]] == [
        "unknown-affected-repo",
    ]
    assert main(["planning", "render-index", "--json"]) == 1
    assert "policy denies" in json.loads(capsys.readouterr().out)["error"]


def test_migration_reviews_tracking_and_recovers_partial_write(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    task_id = "2026-11-30-implement"
    note = tasks / task_id / "seed.md"
    note.parent.mkdir(parents=True)
    note_url = "https://github.com/org/project/issues/2"
    index_url = "https://github.com/org/project/issues/1"
    note.write_text(
        f"# Implement\n\n> Tracked in: {note_url}\n\n"
        "Repository: `flow`\nAffected repositories: `flow`, `cli`\nPriority: normal\nMilestone: Release\nSize: XL\n"
    )
    (tmp_path / ".dev/config.toml").write_text(
        '[[repositories]]\npath = "flow"\nurl = "git@example.org:flow.git"\n'
        '[[repositories]]\npath = "cli"\nurl = "git@example.org:cli.git"\n'
    )
    roadmap = tasks / "roadmap.yaml"
    roadmap.write_text(
        f"version: 1\nnodes:\n  milestone:\n    area: tooling\n    kind: epic\n    priority: normal\n"
        f"    status: done\n    sources: [{task_id}, repo#3]\n"
        "  later:\n    depends_on: [milestone]\n"
    )
    index = tasks / "INDEX.md"
    index.write_text(
        "Legacy notes\n\n| Notes | Tracked in | Status |\n| --- | --- | --- |\n"
        f"| [Implement]({task_id}/seed.md) | [issue #1]({index_url}), repo#3 | Implemented locally |\n"
        "| Follow up | | Seed |\n"
    )
    monkeypatch.chdir(tmp_path)
    original = (roadmap.read_bytes(), index.read_bytes(), note.read_bytes())
    assert main(["planning", "migrate", "--preview", "--json"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["tasks"][0]["tracking_review"]
    assert preview["tasks"][0]["state"] == "done"
    assert preview["tasks"][0]["normalized_priority"]
    assert preview["tasks"][0]["affected_repos"] == ["flow", "cli"]
    assert preview["tasks"][1]["id"] == "follow-up"
    assert preview["links"][0]["task"] == task_id
    assert preview["priorities"] == ["milestone"]
    assert (roadmap.read_bytes(), index.read_bytes(), note.read_bytes()) == original

    assert main(["planning", "migrate", "--json"]) == 1
    assert "requires a terminal" in json.loads(capsys.readouterr().out)["error"]
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["1", "yes", "y"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    replace = os.replace

    def fail_note(source, target):
        if target == note:
            raise OSError("simulated note write failure")
        replace(source, target)

    monkeypatch.setattr("os.replace", fail_note)
    assert main(["planning", "migrate", "--json"]) == 1
    assert str(note.relative_to(tmp_path)) in json.loads(capsys.readouterr().out)["error"]
    saved = roadmap.read_text()
    assert "priority: medium" in saved
    assert "area: tooling" in saved and "kind: epic" in saved
    assert "Legacy notes" not in index.read_text()
    assert f"[issue #1]({index_url}), repo#3" in index.read_text()
    assert note_url in note.read_text()

    monkeypatch.setattr("os.replace", replace)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert main(["planning", "migrate", "--preview", "--json"]) == 0
    recovery = json.loads(capsys.readouterr().out)
    assert recovery["state"] == "recovery_preview"
    assert recovery["tracking_updates"][0]["after"] == [index_url]
    assert main(["planning", "migrate", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "recovered"
    assert index_url in note.read_text()
    assert roadmap.read_text() == saved
    assert main(["planning", "check", "--json"]) == 0
    capsys.readouterr()
    assert main(["task", "list", "--all", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed[0]["tracked_in"] == index_url and listed[1]["note"] is None
    assert main(["roadmap", "show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ready"] == ["later"]



def test_migration_cancellation_and_source_change_leave_legacy_roadmap(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    tasks.mkdir()
    roadmap = tasks / "roadmap.yaml"
    index = tasks / "INDEX.md"
    legacy = "| Notes | Tracked in | Status |\n| --- | --- | --- |\n| Deploy | | Done |\n"
    index.write_text(legacy)
    monkeypatch.chdir(tmp_path)
    assert main(["planning", "migrate", "--preview", "--json"]) == 1
    assert "requires an existing" in json.loads(capsys.readouterr().out)["error"]

    roadmap.write_text("nodes: {}\n")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert main(["planning", "migrate", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "cancelled"
    assert (roadmap.read_text(), index.read_text()) == ("nodes: {}\n", legacy)

    def change_during_review(_):
        index.write_text(legacy + "| Follow up | | Open |\n")
        return "y"

    monkeypatch.setattr("builtins.input", change_during_review)
    assert main(["planning", "migrate", "--json"]) == 1
    assert "changed during review" in json.loads(capsys.readouterr().out)["error"]
    assert roadmap.read_text() == "nodes: {}\n"
    assert "Follow up" in index.read_text()


def test_yaml_task_filters_share_order_and_output(tmp_path, monkeypatch, capsys):
    tasks = tmp_path / ".dev/tasks"
    tasks.mkdir()
    (tasks / "roadmap.yaml").write_text(
        "nodes: {}\n"
        "tasks:\n"
        "  seed: {title: Seed item, state: open, status_detail: Seed, priority: high}\n"
        "  agreed: {title: Agreed item, state: open, status_detail: Design agreed}\n"
        "  active: {title: Active item, state: in_progress}\n"
        "  finished: {title: Finished item, state: done, status_detail: Implemented locally}\n"
    )
    monkeypatch.chdir(tmp_path)

    def listing(*options):
        assert main(["task", "list", *options, "--json"]) == 0
        return [entry["id"] for entry in json.loads(capsys.readouterr().out)]

    assert listing() == ["active", "agreed", "seed"]
    assert listing("--done") == ["finished"]
    assert listing("--seed") == ["seed"]
    assert listing("--state", "open", "--state", "done", "--sort", "priority") == ["seed", "agreed", "finished"]
    assert listing("--all") == ["active", "agreed", "finished", "seed"]
    assert main(["task", "list", "--seed"]) == 0
    output = capsys.readouterr().out
    assert "Seed item" in output and "Agreed item" not in output
    assert main(["task", "list", "--seed", "--done", "--json"]) == 1
    assert "Use one of" in json.loads(capsys.readouterr().out)["error"]

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import github
import gitlab
import pytest
from github import GithubException

from dev_workbench import issue_cleanup, task_archive, task_purge
from dev_workbench.cli import main
from dev_workbench.planning import read_local_text

TASK = "2026-11-30-release"
FLOW = "https://github.com/org/flow/issues/12"


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.fixture
def workspace(tmp_path, monkeypatch, capsys):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "test@example.org")
    git(tmp_path, "config", "user.name", "Workbench tests")
    (tmp_path / "content.txt").write_text("base\n")
    git(tmp_path, "add", "content.txt")
    git(tmp_path, "commit", "-qm", "base")
    task_dir = tmp_path / ".dev/tasks"
    note = task_dir / TASK / "seed.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Release\n")
    (tmp_path / ".dev/config.toml").touch()
    (task_dir / "roadmap.yaml").write_text(
        f"nodes:\n  release:\n    tasks: [{TASK}]\n  supporting:\n    sources: [{TASK}/seed.md]\n"
        f"tasks:\n  {TASK}:\n    title: Release\n    state: in_progress\n    status_detail: Preparing\n"
        f"    note: .dev/tasks/{TASK}/seed.md\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    def run(*args, code=0):
        assert main([*args, "--json"]) == code
        return json.loads(capsys.readouterr().out)

    run("planning", "render-index")
    return tmp_path, task_dir, note, run


def confirm(monkeypatch, answers):
    prompts = []
    replies = iter(answers)

    def input_reply(prompt):
        prompts.append(prompt)
        return next(replies)

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("dev_workbench.cli.ask", lambda prompt, _, **kwargs: input_reply(prompt))
    return prompts


def test_task_done_previews_locally_and_updates_plan(workspace):
    root, tasks, note, run = workspace
    before = {path: path.read_bytes() for path in tasks.rglob("*") if path.is_file()}
    preview = run("task", "done", TASK, "--preview")
    assert preview["archive"]["state"] == "ready"
    assert preview["cleanup"] == []
    assert before == {path: path.read_bytes() for path in tasks.rglob("*") if path.is_file()}

    result = run("task", "done", TASK)
    assert result["archive"]["state"] == "archived"
    destination = root / result["archive"]["note"]
    assert destination == tasks / ".finished" / TASK / "seed.md"
    assert not note.exists() and destination.read_text() == "# Release\n"
    [task] = run("task", "list", "--done")
    assert task["id"] == TASK and task["state"] == "done" and task["status"] == "Done"
    assert task["note"] == result["archive"]["note"]
    assert run("planning", "check")["diagnostics"] == []
    assert run("roadmap", "show")["items"][0]["status"] == "done"
    assert run("task", "done", TASK)["archive"]["state"] == "already_archived"


def test_task_done_recovers_only_its_recorded_move(workspace, monkeypatch):
    _, tasks, note, run = workspace
    destination = tasks / ".finished" / TASK / "seed.md"
    destination.parent.mkdir(parents=True)
    destination.write_text("Foreign note\n")
    assert run("task", "done", TASK, code=1)["archive"]["state"] == "failed"
    assert note.exists() and destination.read_text() == "Foreign note\n"
    destination.unlink()
    destination.parent.rmdir()

    save = task_archive.save_task_document

    def fail_save(document):
        raise OSError("simulated interruption")

    monkeypatch.setattr(task_archive, "save_task_document", fail_save)
    assert run("task", "done", TASK, code=1)["archive"]["state"] == "failed"
    assert not note.exists() and destination.exists()
    monkeypatch.setattr(task_archive, "save_task_document", save)
    assert run("task", "done", TASK, "--preview")["archive"]["state"] == "resume"
    assert run("task", "done", TASK)["archive"]["state"] == "archived"
    assert run("planning", "check")["diagnostics"] == []


def add_worktree(run, name, ref="main"):
    return run("worktree", "add", "--repo", ".", "--task", TASK, f"feat/{name}", "--integration-ref", ref)


def test_cleanup_confirms_each_action_and_keeps_unmerged_branch(workspace, monkeypatch):
    root, tasks, _, run = workspace
    preview = run("worktree", "add", "--repo", ".", "--task", TASK, "feat/merged", "--integration-ref", "main", "--preview")
    assert preview["integration_ref"] == "refs/heads/main" and not (tasks / "current.yml").exists()
    merged = add_worktree(run, "merged")
    tree = root / merged["path"]
    preview = run("task", "done", TASK, "--preview")
    assert [action["state"] for action in preview["cleanup"]] == ["ready", "after_worktree"]

    unmerged = add_worktree(run, "unmerged")
    other = root / unmerged["path"]
    git(other, "commit", "--allow-empty", "-qm", "unmerged")
    untracked = tree / "keep.txt"
    untracked.write_text("local\n")
    preview = run("task", "done", TASK, "--preview")
    assert [action["state"] for action in preview["cleanup"]] == ["kept", "kept", "ready", "kept"]

    prompts = confirm(monkeypatch, ["y"])
    archived = run("task", "done", TASK)
    assert archived["archive"]["state"] == "archived"
    assert len(prompts) == 1 and unmerged["path"] in prompts[0]
    assert not other.exists()
    assert git(root, "branch", "--list", "feat/unmerged") == "feat/unmerged"
    assert untracked.read_text() == "local\n"

    untracked.unlink()
    prompts = confirm(monkeypatch, ["y", ""])
    completed = run("task", "done", TASK)
    assert [action["state"] for action in completed["cleanup"][:2]] == ["removed", "skipped"]
    assert len(prompts) == 2 and "refs/heads/main" in prompts[1]
    assert not tree.exists() and git(root, "branch", "--list", "feat/merged") == "feat/merged"

    confirm(monkeypatch, ["y"])
    assert run("task", "done", TASK)["cleanup"][1]["state"] == "removed"
    assert git(root, "branch", "--list", "feat/merged") == ""
    assert "feat/merged" not in read_local_text(tasks / "current.yml")
    assert "feat/unmerged" in read_local_text(tasks / "current.yml")


def test_cleanup_revalidates_branch_after_confirmation(workspace, monkeypatch):
    root, _, _, run = workspace
    outcome = add_worktree(run, "changed")
    tree = root / outcome["path"]
    prompts = []

    def move_integration(prompt, _, **kwargs):
        prompts.append(prompt)
        if len(prompts) == 2:
            git(root, "commit", "--allow-empty", "-qm", "changed integration")
        return "y"

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("dev_workbench.cli.ask", move_integration)
    actions = run("task", "done", TASK)["cleanup"]
    assert [action["state"] for action in actions] == ["removed", "skipped"]
    assert not tree.exists()
    assert git(root, "branch", "--list", "feat/changed") == "feat/changed"


@pytest.mark.parametrize("state, denial, outcome, exit_code", [
    ("open", False, "closed", 0),
    ("open", True, "failed", 1),
    ("closed", False, "already_closed", 0),
])
def test_issue_cleanup_preview_decline_and_confirm(workspace, monkeypatch, state, denial, outcome, exit_code):
    root, _, _, run = workspace
    run("task", "link", TASK, FLOW)
    token_file = root / "token"
    token_file.write_text("example-secret")
    calls = []

    def select(provider, host, credentials):
        calls.append(("credential", provider, host))
        return Path(credentials.token_file).read_text()

    def edit(**kwargs):
        calls.append(("edit", kwargs))
        if denial:
            raise GithubException(403, {"message": "example-secret"}, {})
        issue.state = "closed"

    issue = SimpleNamespace(state=state, html_url=FLOW, pull_request=None, edit=edit)

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def get_repo(self, name):
            assert name == "org/flow"

            def get_issue(number):
                assert number == 12
                return issue

            return SimpleNamespace(get_issue=get_issue)

    monkeypatch.setattr(issue_cleanup, "credential", select)
    monkeypatch.setattr(github, "Github", lambda **_: Client())
    assert run("task", "done", TASK, "--preview", "--token-file", str(token_file))["cleanup"][0]["state"] == "ready"
    assert not calls
    assert run("task", "done", TASK)["cleanup"][0]["state"] == "skipped"
    confirm(monkeypatch, [""])
    assert run("task", "done", TASK)["cleanup"][0]["state"] == "skipped"
    assert not calls

    prompts = confirm(monkeypatch, ["y"])
    result = run("task", "done", TASK, "--token-file", str(token_file), code=exit_code)
    assert result["archive"]["state"] == "already_archived"
    assert result["cleanup"][0]["state"] == outcome
    assert "example-secret" not in json.dumps(result)
    assert FLOW in prompts[0]
    assert calls[0] == ("credential", "github", "github.com")
    assert len(calls) == (1 if state == "closed" else 2)
    assert run("task", "list", "--done")[0]["tracked_in"] == FLOW


def test_issue_cleanup_handles_unavailable_credential(workspace, monkeypatch):
    _, _, _, run = workspace
    run("task", "link", TASK, FLOW)
    confirm(monkeypatch, ["y"])

    def missing(*args):
        raise OSError("credential unavailable")

    monkeypatch.setattr(issue_cleanup, "credential", missing)
    result = run("task", "done", TASK)
    assert result["archive"]["state"] == "archived"
    assert result["cleanup"][0]["state"] == "skipped"


def test_archive_keeps_an_empty_destination_created_during_apply(workspace, monkeypatch):
    _, tasks, note, run = workspace
    move_folder = task_archive.move_folder

    def competing_move(source, destination):
        destination.mkdir()
        move_folder(source, destination)

    monkeypatch.setattr(task_archive, "move_folder", competing_move)
    result = run("task", "done", TASK, code=1)
    assert result["archive"]["state"] == "failed"
    assert note.exists()
    assert list((tasks / ".finished" / TASK).iterdir()) == []


def test_task_cleanup_keeps_a_worktree_in_use_or_with_ignored_files(workspace, monkeypatch):
    root, _, _, run = workspace
    entry = add_worktree(run, "in-use")
    tree = root / entry["path"]
    monkeypatch.chdir(tree)
    action = run("task", "done", TASK, "--preview")["cleanup"][0]
    assert action["state"] == "kept" and "in use" in action["reason"]

    monkeypatch.chdir(root)
    (root / ".git/info/exclude").write_text("scratch.cache\n")
    scratch = tree / "scratch.cache"
    scratch.write_text("keep this ignored file\n")
    action = run("task", "done", TASK, "--preview")["cleanup"][0]
    assert action["state"] == "kept" and "local changes or files" in action["reason"]
    assert action["files"] == {"tracked": [], "untracked": [], "ignored": ["scratch.cache"]}
    scratch.unlink()
    git(tree, "update-index", "--assume-unchanged", "content.txt")
    (tree / "content.txt").write_text("hidden local change\n")
    action = run("task", "done", TASK, "--preview")["cleanup"][0]
    assert action["state"] == "kept" and "index flags" in action["reason"]


def test_explicit_worktree_removal_preserves_task_branch_cleanup(workspace, monkeypatch):
    root, _, _, run = workspace
    entry = add_worktree(run, "remove-separately")
    tree = root / entry["path"]
    (tree / "scratch").touch()
    confirm(monkeypatch, ["y"])
    assert run("worktree", "remove", entry["path"])["state"] == "removed"
    assert not tree.exists()
    assert git(root, "branch", "--list", entry["branch"]) == entry["branch"]
    assert run("worktree", "remove", entry["path"])["state"] == "already_removed"
    actions = run("task", "done", TASK, "--preview")["cleanup"]
    assert [action["state"] for action in actions] == ["already_removed", "ready"]
    confirm(monkeypatch, ["y"])
    assert run("task", "done", TASK)["cleanup"][1]["state"] == "removed"
    assert git(root, "branch", "--list", entry["branch"]) == ""


def test_cleanup_policy_denies_each_disabled_action(workspace, monkeypatch):
    root, _, note, run = workspace
    entry = add_worktree(run, "policy")
    run("task", "link", TASK, FLOW)
    config = root / ".dev/config.toml"
    config.write_text('[policy]\npreset = "read-only"\n')
    preview = run("task", "done", TASK, "--preview")
    assert preview["archive"]["state"] == "blocked"
    assert [action["state"] for action in preview["cleanup"]] == ["kept", "kept", "kept"]
    assert run("task", "done", TASK, code=1)["archive"]["state"] == "blocked"
    assert note.exists()

    config.write_text('[policy]\npreset = "read-only"\n[policy.actions]\n"task.done" = true\n')
    confirm(monkeypatch, [])
    result = run("task", "done", TASK)
    assert result["archive"]["state"] == "archived"
    assert (root / entry["path"]).is_dir()
    assert [action["state"] for action in result["cleanup"]] == ["kept", "kept", "kept"]


def test_gitlab_cleanup_requires_a_configured_host(workspace, monkeypatch):
    root, _, _, run = workspace
    url = "https://gitlab.example.org/group/subgroup/project/-/issues/7"
    run("task", "link", TASK, url)
    confirm(monkeypatch, [])
    assert run("task", "done", TASK)["cleanup"][0]["state"] == "kept"

    (root / ".dev/config.toml").write_text(
        '[[sources]]\nprovider = "gitlab"\nhost = "gitlab.example.org"\nnamespace = "group"\n'
    )
    token_path = root / "token"
    token_path.write_text("example-secret")
    calls = []

    def save(**kwargs):
        assert not kwargs["allow_redirects"]
        assert issue.state_event == "close"
        issue.state = "closed"
        calls.append("closed")

    issue = SimpleNamespace(state="opened", web_url=url, save=save)

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def get_project(self, repository, *, lazy):
            assert repository == "group/subgroup/project" and lazy

            def get_issue(number, *, allow_redirects):
                assert number == 7 and not allow_redirects
                return issue

            return SimpleNamespace(issues=SimpleNamespace(get=get_issue))

        @property
        def projects(self):
            return SimpleNamespace(get=self.get_project)

    def gitlab_client(host, *, private_token, timeout):
        assert host == "https://gitlab.example.org" and private_token == "example-secret"
        assert timeout > 0
        return Client()

    monkeypatch.setattr(gitlab, "Gitlab", gitlab_client)
    confirm(monkeypatch, ["y"])
    result = run("task", "done", TASK, "--token-file", str(token_path))
    assert result["cleanup"][0]["state"] == "closed"
    assert calls == ["closed"]


def test_purge_waits_for_completed_nodes_and_retains_their_readiness(workspace, monkeypatch):
    root, tasks, note, run = workspace
    worktree = add_worktree(run, "retained")
    run("task", "link", TASK, FLOW)
    run("task", "done", TASK)
    destination = tasks / ".finished" / TASK / "seed.md"
    roadmap = tasks / "roadmap.yaml"
    assert not note.exists() and destination.exists()
    preview = run("task", "purge", TASK, "--preview")
    assert preview["state"] == "blocked"
    assert "supporting" in preview["blockers"][0]
    assert run("task", "purge", TASK, code=1)["state"] == "blocked"

    yaml = roadmap.read_text().replace("  supporting:\n", "  supporting:\n    status: done\n")
    yaml = yaml.replace("  release:\n", "  downstream:\n    depends_on: [release, supporting]\n  release:\n")
    roadmap.write_text(yaml)
    before = run("roadmap", "show")
    preview = run("task", "purge", TASK, "--preview")
    assert preview["state"] == "ready"
    assert preview["issue"] == FLOW
    assert preview["detach_worktrees"] == [worktree["path"]]
    assert [node["id"] for node in preview["roadmap_nodes"]] == ["release", "supporting"]
    assert destination.exists() and roadmap.read_text() == yaml
    assert run("task", "purge", TASK, code=1)["error"].startswith("Purge confirmation requires a terminal.")

    confirm(monkeypatch, [""])
    assert run("task", "purge", TASK)["state"] == "cancelled"
    assert destination.exists() and roadmap.read_text() == yaml
    confirm(monkeypatch, ["y"])
    assert run("task", "purge", TASK)["state"] == "purged"
    assert not destination.parent.exists()
    assert run("task", "list", "--all") == []
    assert run("roadmap", "show") == before
    assert run("planning", "check")["diagnostics"] == []
    assert (root / worktree["path"]).is_dir()
    assert "feat/retained" in git(root, "branch")
    assert TASK not in (tasks / "current.yml").read_text()


def test_purge_keeps_task_if_archive_changes_during_review(workspace, monkeypatch):
    _, tasks, _, run = workspace
    roadmap = tasks / "roadmap.yaml"
    roadmap.write_text(roadmap.read_text().replace("  supporting:\n", "  supporting:\n    status: done\n"))
    run("task", "done", TASK)
    note = tasks / ".finished" / TASK / "seed.md"
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def change_archive(*args, **kwargs):
        note.write_text("A new note after review.\n")
        return "y"

    monkeypatch.setattr("dev_workbench.cli.ask", change_archive)
    assert "changed" in run("task", "purge", TASK, code=1)["error"]
    assert note.read_text() == "A new note after review.\n"
    assert run("task", "list", "--done")[0]["id"] == TASK
    assert not (tasks / ".purge-pending.json").exists()


def test_purge_retries_staged_notes_and_keeps_an_unfinished_multi_task_node(workspace, monkeypatch):
    _, tasks, _, run = workspace
    roadmap = tasks / "roadmap.yaml"
    graph = roadmap.read_text().replace("  supporting:\n", "  supporting:\n    status: done\n")
    graph = graph.replace(f"tasks: [{TASK}]", f"tasks: [{TASK}, remaining]")
    roadmap.write_text(graph + "  remaining: {title: Remaining, state: open}\n")
    run("task", "done", TASK)
    assert run("task", "purge", TASK, "--preview")["state"] == "blocked"
    run("task", "edit", "remaining", "--state", "done")

    save = task_purge.save_task_document

    def fail_save(document):
        raise OSError("simulated interruption")

    monkeypatch.setattr(task_purge, "save_task_document", fail_save)
    confirm(monkeypatch, ["y"])
    assert "did not finish" in run("task", "purge", TASK, code=1)["error"]
    assert not (tasks / ".finished" / TASK).exists()
    assert (tasks / ".finished/.purging" / TASK / "seed.md").exists()
    journal = tasks / ".purge-pending.json"
    pending = json.loads(journal.read_text())
    del pending[TASK]["operation"]
    journal.write_text(json.dumps(pending))
    assert run("task", "purge", TASK, "--preview")["state"] == "resume"
    monkeypatch.setattr(task_purge, "save_task_document", save)
    confirm(monkeypatch, ["y"])
    assert run("task", "purge", TASK)["state"] == "purged"
    assert [task["id"] for task in run("task", "list", "--done")] == ["remaining"]
    assert run("planning", "check")["diagnostics"] == []
    assert run("roadmap", "show")["items"][0]["status"] == "done"


def test_discard_can_remove_an_unlinked_seed_without_marking_it_done(workspace, monkeypatch):
    _, tasks, note, run = workspace
    roadmap = tasks / "roadmap.yaml"
    original = roadmap.read_text()
    roadmap.write_text("nodes: {}\ntasks:\n" + original.split("\ntasks:\n", 1)[1])
    assert "open seed" in run("task", "discard", TASK, "--preview", code=1)["error"]
    run("task", "edit", TASK, "--state", "open", "--status-detail", "Seed")
    before = roadmap.read_bytes()
    preview = run("task", "discard", TASK, "--preview")
    assert preview["state"] == "ready"
    assert preview["folder"] == f".dev/tasks/{TASK}"
    assert roadmap.read_bytes() == before and note.exists()
    assert not (tasks / ".finished").exists()
    assert "requires a terminal" in run("task", "discard", TASK, code=1)["error"]

    confirm(monkeypatch, [""])
    assert run("task", "discard", TASK)["state"] == "cancelled"
    assert roadmap.read_bytes() == before and note.exists()

    confirm(monkeypatch, ["y"])
    assert run("task", "discard", TASK)["state"] == "discarded"
    assert not note.parent.exists()
    assert not (tasks / ".finished" / TASK).exists()
    assert run("task", "list", "--all") == []
    assert run("planning", "check")["diagnostics"] == []


def test_discard_reports_and_preserves_seed_references(workspace, monkeypatch):
    root, _, note, run = workspace
    run("task", "edit", TASK, "--state", "open", "--status-detail", "Seed")
    worktree = add_worktree(run, "keep")
    run("task", "link", TASK, FLOW)
    (root / ".dev/config.toml").write_text('[policy.actions]\n"task.discard" = false\n')
    preview = run("task", "discard", TASK, "--preview")
    assert preview["state"] == "blocked"
    assert preview["issue"] == FLOW
    assert preview["worktree_references"] == [worktree["path"]]
    assert preview["roadmap_nodes"] == [
        {"id": "release", "task_link": True, "sources": []},
        {"id": "supporting", "task_link": False, "sources": [f"{TASK}/seed.md"]},
    ]
    assert any("policy denies" in reason for reason in preview["blockers"])
    confirm(monkeypatch, [])
    assert run("task", "discard", TASK, code=1)["state"] == "blocked"
    assert (root / worktree["path"]).is_dir() and note.exists()


def test_discard_resume_requires_new_review_for_the_same_operation(workspace, monkeypatch):
    _, tasks, note, run = workspace
    roadmap = tasks / "roadmap.yaml"
    roadmap.write_text("nodes: {}\ntasks:\n" + roadmap.read_text().split("\ntasks:\n", 1)[1])
    run("task", "edit", TASK, "--state", "open", "--status-detail", "Seed")
    save = task_purge.save_task_document

    def fail_save(document):
        raise OSError("simulated interruption")

    monkeypatch.setattr(task_purge, "save_task_document", fail_save)
    confirm(monkeypatch, ["y"])
    assert "Discard did not finish" in run("task", "discard", TASK, code=1)["error"]
    assert not note.exists() and (tasks / ".finished/.purging" / TASK / "seed.md").exists()
    assert "Resume with 'dev task discard" in run("task", "purge", TASK, "--preview", code=1)["error"]
    assert run("task", "discard", TASK, "--preview")["state"] == "resume"

    monkeypatch.setattr(task_purge, "save_task_document", save)
    confirm(monkeypatch, ["y"])
    assert run("task", "discard", TASK)["state"] == "discarded"
    assert run("task", "list", "--all") == []

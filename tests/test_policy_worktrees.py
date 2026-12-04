import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from dev_workbench import worktrees
from dev_workbench.cli import main
from dev_workbench.policy import ChangeSize, resolve_policy


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *map(str, args)], text=True).strip()


def init_repo(root):
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-b", "main")
    (root / "tracked").write_text("committed\n")
    git(root, "add", "tracked")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "Initial")


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / ".dev/config.toml"
    path.parent.mkdir()
    path.touch()
    monkeypatch.chdir(tmp_path)
    return path


def test_parallel_log_writers_use_owning_workspace(tmp_path, config, capsys):
    init_repo(tmp_path)
    worktrees = []
    for branch in ("writer-one", "writer-two"):
        assert main(["worktree", "add", "--repo", ".", branch, "--json"]) == 0
        worktrees.append(tmp_path / json.loads(capsys.readouterr().out)["path"])

    def record(number):
        return subprocess.run(
            [sys.executable, "-m", "dev_workbench.cli", "log", "add", "--quiet", f"Checkpoint {number}"],
            cwd=worktrees[number % 2], check=True, capture_output=True,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(record, range(12)))
    assert all(result.stdout == b"" and result.stderr == b"" for result in results)
    assert all(not (tree / ".dev/log").exists() for tree in worktrees)
    assert main(["log", "show", "--last", "12", "--json"]) == 0
    entries = json.loads(capsys.readouterr().out)
    assert {entry["summary"] for entry in entries} == {f"Checkpoint {number}" for number in range(12)}
    assert len(entries) == 12


def test_remove_worktree_reviews_local_files_and_rechecks_before_deleting(tmp_path, config, monkeypatch, capsys):
    init_repo(tmp_path)
    assert main(["worktree", "add", "--repo", ".", "remove-me", "--json"]) == 0
    path = json.loads(capsys.readouterr().out)["path"]
    target = tmp_path / path
    (tmp_path / ".git/info/exclude").write_text(".pixi/\n")
    (target / ".pixi").mkdir()
    (target / ".pixi/local-env").touch()
    git(target, "mv", "tracked", "renamed")
    (target / "untracked").touch()
    command = ["worktree", "remove", path]

    assert main([*command, "--preview", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["files"] == {
        "tracked": [{"path": "renamed", "original_path": "tracked", "index": "R", "worktree": " "}],
        "untracked": ["untracked"],
        "ignored": [".pixi/"],
    }
    assert main([*command, "--preview"]) == 0
    review = capsys.readouterr().out
    assert "Ignored items\n    '.pixi/'" in review
    assert "local-env" not in review
    assert main([*command, "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["state"] == "kept"
    assert target.exists()

    def change_after_review(_prompt):
        (target / "new file").touch()
        return "y"

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", change_after_review)
    assert main([*command, "--json"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["reason"] == "The reviewed worktree or file list changed."
    assert "The files listed above will be deleted." in output.err
    assert (target / "new file").exists()

    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert main([*command, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "skipped"
    assert target.exists()

    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert main([*command, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "removed"
    assert not target.exists()
    assert git(tmp_path, "branch", "--list", "remove-me") == "remove-me"
    assert main(["worktree", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_remove_worktree_denies_policy_and_confines_target(tmp_path, config, monkeypatch, capsys):
    init_repo(tmp_path)
    assert main(["worktree", "add", "--repo", ".", "keep-me", "--json"]) == 0
    path = json.loads(capsys.readouterr().out)["path"]
    config.write_text('[policy.actions]\n"worktree.remove" = false\n')
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("must not prompt"))
    assert main(["worktree", "remove", path, "--preview", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "kept"
    assert main(["worktree", "remove", path, "--json"]) == 1
    assert "policy denies" in json.loads(capsys.readouterr().out)["reason"]
    assert main(["worktree", "remove", ".", "--json"]) == 1
    assert "registered workspace-relative path" in json.loads(capsys.readouterr().out)["error"]
    assert (tmp_path / path).is_dir()


@pytest.mark.parametrize("mode,required", [
    ("always", [True, True, True]),
    ("skip-for-small", [False, True, True]),
    ("optional", [False, False, False]),
])
def test_worktree_requirement(mode, required):
    policy = resolve_policy({"policy": {"worktree_mode": mode}})
    assert [policy.report(size)["worktree_required"] for size in (ChangeSize.SMALL, ChangeSize.LARGE, None)] == required


@pytest.mark.parametrize("content,message", [
    ('policy = true', '[policy] table'),
    ('[policy]\npreset = "unknown"', 'policy.preset'),
    ('[policy]\nworktree_mode = "never"', 'policy.worktree_mode'),
    ('[policy.actions]\n"git.push" = true', 'Unknown policy action'),
    ('[policy.actions]\n"git.add" = 1', 'must be a boolean'),
    ('[workspace]\nworktree_dir = "../elsewhere"', 'workspace-relative'),
])
def test_policy_validation_reports_json_error(config, capsys, content, message):
    config.write_text(content)
    assert main(["policy", "show", "--json"]) == 1
    assert message in json.loads(capsys.readouterr().out)["error"]


def test_policy_show_and_check_checkout_per_repository(tmp_path, config, capsys):
    repo = tmp_path / "present"
    init_repo(repo)
    git(repo, "remote", "add", "origin", "https://example.org/present.git")
    config.write_text(
        '[policy]\npreset = "read-only"\n[policy.actions]\n"git.add" = true\n'
        '[[repositories]]\npath = "present"\nurl = "https://example.org/present.git"\n'
        '[[repositories]]\npath = "missing"\nurl = "https://example.org/missing.git"\n'
    )
    assert main(["policy", "show", "--change-size", "small", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["actions"]["git.add"] and not report["actions"]["git.commit"]
    assert report["push"] == "human-review" and not report["worktree_required"]
    assert main(["policy", "show", "--change-size", "small"]) == 0
    assert "git.push: human-review" in capsys.readouterr().out
    assert main(["checkout", "--json"]) == 1
    assert [row["state"] for row in json.loads(capsys.readouterr().out)] == ["present", "policy-denied"]
    assert main(["checkout"]) == 1
    assert "missing: policy-denied" in capsys.readouterr().out
    assert not (tmp_path / "missing").exists()
    config.write_text(config.read_text().replace('preset = "read-only"', 'preset = "local-development"')
                      .replace('"git.add" = true', 'checkout = false'))
    assert main(["checkout", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)[1]["state"] == "policy-denied"


def test_read_only_policy_allows_previews_and_denies_writes(tmp_path, config, monkeypatch, capsys):
    config.write_text(
        '[policy]\npreset = "read-only"\n[policy.actions]\n"task.new" = true\n'
        '[[sources]]\nprovider = "github"\nnamespace = "example"\n'
    )
    original = config.read_bytes()
    calls = []

    def discover(*args):
        calls.append(args)
        return [("example", "https://example.org/example.git")]

    monkeypatch.setattr("dev_workbench.cli.discover", discover)
    assert main(["discover", "example", "--json"]) == 1
    assert "policy denies" in json.loads(capsys.readouterr().out)["error"]
    assert not calls
    assert main(["discover", "example", "--preview", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["candidates"][0]["path"] == "example"
    assert main(["import-existing", "--preview", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "preview"
    assert main(["import-existing", "--json"]) == 1
    assert "policy denies" in json.loads(capsys.readouterr().out)["error"]
    assert config.read_bytes() == original
    assert main(["task", "new", "Test permissions", "--json"]) == 0
    task_id = json.loads(capsys.readouterr().out)["id"]
    assert main(["task", "link", task_id, "https://example.org/issues/1", "--json"]) == 1
    assert "policy denies task.link" in json.loads(capsys.readouterr().out)["error"]
    assert not (tmp_path / ".dev/tasks/.task-new.lock").exists()


def test_standalone_worktree_preview_apply_and_owner(tmp_path, config, monkeypatch, capsys):
    init_repo(tmp_path)
    config.write_text('[policy]\nworktree_mode = "optional"\n')
    git(tmp_path, "add", ".dev/config.toml")
    git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "Config")
    (tmp_path / "tracked").write_text("local edit\n")
    (tmp_path / "untracked").touch()
    start = git(tmp_path, "status", "--porcelain", "--", "tracked", "untracked")
    refs = git(tmp_path, "show-ref")
    command = ["worktree", "add", "--repo", ".", "fix/import-preview", "--json"]

    assert main([*command, "--preview"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["state"] == "ready" and plan["base"] == git(tmp_path, "rev-parse", "HEAD")
    assert plan["path"] == ".dev/worktrees/.workspace/fix-import-preview"
    assert not (tmp_path / ".dev/worktrees").exists()
    assert git(tmp_path, "show-ref") == refs
    assert main(command) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "created"
    tree = tmp_path / plan["path"]
    assert (tree / "tracked").read_text() == "committed\n" and not (tree / "untracked").exists()
    assert git(tmp_path, "status", "--porcelain", "--", "tracked", "untracked") == start

    git(tree, "switch", "-c", "alternate")
    (tree / ".dev/config.toml").write_text('[policy]\npreset = "read-only"\n')
    monkeypatch.chdir(tree / ".dev")
    assert main(["policy", "show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["preset"] == "local-development"
    assert main(["task", "new", "Owned task", "--json"]) == 0
    task = json.loads(capsys.readouterr().out)
    assert (tmp_path / task["note"]).is_file() and not (tree / task["note"]).exists()
    assert main(["worktree", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["state"] == "active"

    monkeypatch.chdir(tmp_path)
    assert main(command) == 1
    assert any("Branch already exists" in line for line in json.loads(capsys.readouterr().out)["conflicts"])
    git(tmp_path, "worktree", "remove", "--force", tree)
    assert main(["worktree", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["state"] == "stale"


def test_inventory_worktree_base_name_and_read_only_preview(tmp_path, config, capsys):
    repo = tmp_path / "repos/flow"
    init_repo(repo)
    git(repo, "remote", "add", "origin", "https://example.org/flow.git")
    git(repo, "tag", "base")
    (repo / "tracked").write_text("later\n")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-am", "Later")
    inventory = (
        '[workspace]\nworktree_dir = "local/trees"\n'
        '[[repositories]]\npath = "repos/flow"\nurl = "https://example.org/flow.git"\n'
    )
    config.write_text(inventory + '[policy]\npreset = "read-only"\n')
    command = ["worktree", "add", "--repo", "repos/flow", "topic", "--base", "base", "--name", "chosen", "--json"]
    assert main([*command, "--preview"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["state"] == "blocked" and report["conflicts"] == ["Workspace policy denies worktree.add."]
    assert report["base"] == git(repo, "rev-parse", "base")
    assert main(command) == 1
    assert json.loads(capsys.readouterr().out)["state"] == "blocked"
    assert not (tmp_path / "local").exists()

    config.write_text(inventory)
    assert main(command) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["path"] == "local/trees/repos/flow/chosen"
    assert (tmp_path / report["path"] / "tracked").read_text() == "committed\n"
    assert main(["worktree", "add", "--repo", "repos/flow", "different", "--name", "chosen", "--json"]) == 1
    assert "destination is occupied" in json.loads(capsys.readouterr().out)["conflicts"][0]


def test_changed_destination_and_interrupted_add_are_reported(tmp_path, config, monkeypatch, capsys):
    init_repo(tmp_path)
    command = ["worktree", "add", "--repo", ".", "topic", "--json"]
    plan_worktree = worktrees.plan_worktree
    git_command = worktrees.git
    calls = 0

    def occupy_after_plan(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            destination = tmp_path / ".dev/worktrees/.workspace/topic"
            destination.mkdir(parents=True)
            (destination / "keep").touch()
        return plan_worktree(*args)

    monkeypatch.setattr(worktrees, "plan_worktree", occupy_after_plan)
    assert main(command) == 1
    assert json.loads(capsys.readouterr().out)["state"] == "blocked"
    assert (tmp_path / ".dev/worktrees/.workspace/topic/keep").is_file()

    def fail_after_branch(*args):
        if args[2:4] == ("worktree", "add"):
            git(tmp_path, "branch", args[5])
            return subprocess.CompletedProcess(args, 1, "", "simulated Git interruption")
        return git_command(*args)

    monkeypatch.setattr(worktrees, "git", fail_after_branch)
    assert main([*command, "--name", "partial"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["state"] == "failed" and report["branch_exists"] and not report["worktree_exists"]
    assert main(["worktree", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["state"] == "pending"


def test_normal_worktree_keeps_nearest_config(tmp_path, config, monkeypatch, capsys):
    init_repo(tmp_path)
    tree = tmp_path / ".dev/worktrees/ordinary"
    git(tmp_path, "worktree", "add", "-b", "ordinary", tree)
    (tree / ".dev").mkdir()
    (tree / ".dev/config.toml").write_text('[policy]\npreset = "read-only"\n')
    monkeypatch.chdir(tree)
    assert main(["policy", "show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["preset"] == "read-only"

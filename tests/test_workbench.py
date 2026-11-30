import json
import subprocess

import pytest

from dev_workbench.cli import main


def git(*args):
    return subprocess.run(["git", *map(str, args)], check=True, capture_output=True, text=True)


def config_path(root):
    path = root / ".dev/config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_checkout_is_repeatable_and_status_finds_parent(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source"
    git("init", "--bare", source)
    root = tmp_path / "workspace"
    manifest = config_path(root)
    manifest.write_text(
        f'[[repositories]]\nurl = "{source}"\npath = "repos/example"\n'
    )
    monkeypatch.chdir(root)
    assert main(["checkout"]) == 0
    assert (root / "repos/example/.git").is_dir()
    assert main(["checkout"]) == 0
    monkeypatch.chdir(root / "repos/example")
    capsys.readouterr()
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["state"] == "present"


def test_checkout_preserves_occupied_destination(tmp_path, monkeypatch, capsys):
    config_path(tmp_path).write_text(
        '[[repositories]]\npath = "local"\nurl = "https://example.org/a/b.git"\n'
    )
    (tmp_path / "local").mkdir()
    note = tmp_path / "local/note"
    note.write_text("keep")
    monkeypatch.chdir(tmp_path)
    assert main(["checkout"]) == 1
    capsys.readouterr()
    assert main(["checkout", "--json"]) == 1
    assert json.loads(capsys.readouterr().out) == [
        {"path": "local", "url": "https://example.org/a/b.git", "state": "occupied"}
    ]
    assert note.read_text() == "keep"


@pytest.mark.parametrize("command", [("status",), ("checkout",), ("planning", "check")])
def test_missing_manifest_errors_use_requested_output_format(command, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".dev-workbench.toml").touch()
    message = f"No .dev/config.toml found above {tmp_path}"

    assert main([*command, "--json"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"error": message}
    assert output.err == ""

    assert main(list(command)) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == f"dev-workbench: {message}\n"


def test_nearest_workspace_wins(tmp_path, monkeypatch, capsys):
    config_path(tmp_path).write_text("invalid outer config")
    inner = tmp_path / "inner"
    config_path(inner).touch()
    monkeypatch.chdir(inner / ".dev")

    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_discovery_stop_saves_earlier_choices(tmp_path, monkeypatch):
    manifest = config_path(tmp_path)
    manifest.write_text('[[sources]]\nprovider = "github"\nnamespace = "example"\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    answers = iter(["", "y", "s"])
    monkeypatch.setattr("dev_workbench.cli.discover", lambda *args: [
        ("earliest", "https://github.com/example/earliest.git"),
        ("first", "https://github.com/example/first.git"),
        ("second", "https://github.com/example/second.git"),
    ])
    assert main(["discover", "example", "--token-file", "token"]) == 0
    assert 'path = "earliest"' not in manifest.read_text()
    assert 'path = "first"' in manifest.read_text()
    assert 'path = "second"' not in manifest.read_text()


def test_bulk_import_requires_confirmation(tmp_path, monkeypatch):
    manifest = config_path(tmp_path)
    original = '[[sources]]\nprovider = "github"\nnamespace = "example"\n'
    manifest.write_text(original)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("dev_workbench.cli.discover", lambda *args: [
        ("first", "https://github.com/example/first.git"),
    ])
    assert main(["discover", "example", "--all", "--token-file", "token"]) == 1
    assert manifest.read_text() == original


def test_discovery_failure_discards_partial_results(tmp_path, monkeypatch, capsys):
    manifest = config_path(tmp_path)
    original = '[[sources]]\nprovider = "github"\nnamespace = "example"\n'
    manifest.write_text(original)
    monkeypatch.chdir(tmp_path)

    def fail(*args):
        raise RuntimeError("unexpected secret")

    monkeypatch.setattr("dev_workbench.cli.discover", fail)
    assert main(["discover", "example", "--token-file", "token"]) == 1
    assert manifest.read_text() == original
    assert "unexpected secret" not in capsys.readouterr().err


def test_normalizes_ssh_and_https():
    from dev_workbench.workspace import identity

    assert identity("git@github.com:org/repo.git") == identity("https://github.com/org/repo")


def test_rejects_colliding_manifest_paths_before_checkout(tmp_path, monkeypatch):
    config_path(tmp_path).write_text(
        '[[repositories]]\npath = "repos/example"\nurl = "git@example.org:repo.git"\n'
        '[[repositories]]\npath = "repos/example/nested"\nurl = "git@example.org:nested.git"\n'
    )
    monkeypatch.chdir(tmp_path)

    def unexpected(*args):
        raise AssertionError("checkout ran before inventory validation")

    monkeypatch.setattr("dev_workbench.cli.checkout", unexpected)
    assert main(["checkout"]) == 1


def test_import_existing_offers_declared_submodules_and_direct_checkouts(tmp_path, monkeypatch):
    root = tmp_path
    git("init", root)
    git("-C", root, "remote", "add", "origin", "https://example.org/team/workspace.git")
    (root / ".gitmodules").write_text(
        '[submodule "declared"]\n'
        '  path = nested/declared\n'
        '  url = ../declared.git\n'
    )
    (root / "nested/declared").mkdir(parents=True)
    nested_repo = root / "nested/ignored"
    git("init", nested_repo)
    git("-C", nested_repo, "remote", "add", "origin", "https://example.org/team/ignored.git")
    direct = root / "direct"
    git("init", direct)
    git("-C", direct, "remote", "add", "origin", "git@example.org:team/direct.git")
    (direct / "untracked").write_text("keep")
    manifest = config_path(root)
    manifest.touch()
    prompts = []

    def accept(prompt):
        prompts.append(prompt)
        return "y"

    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", accept)
    assert main(["import-existing"]) == 0
    assert prompts == ["Import direct? [y/N/s] ", "Import nested/declared? [y/N/s] "]
    imported = manifest.read_text()
    assert 'url = "git@example.org:team/direct.git"' in imported
    assert 'path = "nested/declared"' in imported
    assert 'url = "https://example.org/team/declared.git"' in imported
    assert (direct / "untracked").read_text() == "keep"
    assert not (root / "nested/declared/.git").exists()
    assert main(["import-existing"]) == 0
    assert len(prompts) == 2
    assert manifest.read_text() == imported


def test_import_existing_preview_reports_candidates_existing_and_conflicts(tmp_path, monkeypatch, capsys):
    git("init", tmp_path)
    manifest = config_path(tmp_path)
    original = '[[repositories]]\npath = "managed"\nurl = "git@example.org:team/managed.git"\n'
    manifest.write_text(original)
    for name in ("managed", "candidate", "conflict"):
        repo = tmp_path / name
        git("init", repo)
        git("-C", repo, "remote", "add", "origin", f"git@example.org:team/{name}.git")
    (tmp_path / ".gitmodules").write_text(
        '[submodule "conflict"]\n  path = conflict\n  url = git@example.org:other/conflict.git\n'
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    git("init", tmp_path / "no-origin")
    assert main(["import-existing", "--preview", "--json"]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert "no-origin" in captured.err
    assert result["mode"] == "preview"
    assert [entry["path"] for entry in result["candidates"]] == ["candidate"]
    assert [entry["path"] for entry in result["existing"]] == ["managed"]
    assert [(entry["path"], entry["reason"]) for entry in result["conflicts"]] == [
        ("conflict", "remote-mismatch")
    ]
    assert manifest.read_text() == original


def test_import_existing_applies_private_decisions_and_removes_file(tmp_path, monkeypatch, capsys):
    from dev_workbench.workspace import save_manifest

    manifest = config_path(tmp_path)
    manifest.touch()
    for name in ("accept", "skip", "stop"):
        repo = tmp_path / name
        git("init", repo)
        git("-C", repo, "remote", "add", "origin", f"git@example.org:team/{name}.git")
    answers = iter(("y", "", "s"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))

    def inspect_decisions(*args):
        journal, = tmp_path.glob("dev-workbench-decisions-*")
        assert journal.stat().st_mode & 0o077 == 0
        assert journal.read_text().splitlines() == ["y", "n", "s"]
        save_manifest(*args)

    monkeypatch.setattr("dev_workbench.imports.save_manifest", inspect_decisions)
    assert main(["import-existing", "--json"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert "Import accept? [y/N/s]" in captured.err
    assert [entry["path"] for entry in report["accepted"]] == ["accept"]
    assert [entry["path"] for entry in report["skipped"]] == ["skip"]
    assert [entry["path"] for entry in report["unreviewed"]] == ["stop"]
    assert report["stopped"]
    assert 'path = "accept"' in manifest.read_text()
    assert list(tmp_path.glob("dev-workbench-decisions-*")) == []


def test_discovery_preview_is_read_only_and_reports_missing(tmp_path, monkeypatch, capsys):
    manifest = config_path(tmp_path)
    original = (
        '[[sources]]\nprovider = "github"\nnamespace = "example"\n'
        '[[repositories]]\npath = "old"\nurl = "git@github.com:example/old.git"\nsource = "example"\n'
    )
    manifest.write_text(original)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("dev_workbench.cli.discover", lambda *args: [
        ("new", "git@github.com:example/new.git"),
    ])
    assert main(["discover", "example", "--preview", "--json", "--token-file", "token"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [entry["path"] for entry in report["candidates"]] == ["new"]
    assert [entry["path"] for entry in report["missing"]] == ["old"]
    assert manifest.read_text() == original


def test_discover_json_routes_credential_prompts_to_stderr(tmp_path, monkeypatch, capsys):
    from dev_workbench.providers import credential

    manifest = config_path(tmp_path)
    manifest.write_text('[[sources]]\nprovider = "gitlab"\nnamespace = "example"\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "1")

    def discover(source, credentials):
        assert credential(source["provider"], "gitlab.com", credentials) is None
        return [("new", "git@gitlab.com:example/new.git")]

    monkeypatch.setattr("dev_workbench.cli.discover", discover)
    assert main(["discover", "example", "--preview", "--json"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["candidates"][0]["path"] == "new"
    assert "Credentials for gitlab.com" in output.err
    assert "Choose 1, 2, or 3:" in output.err

import json
import os
import pty
import select
import subprocess
import sys
import termios
from textwrap import dedent

import pytest

from dev_workbench.cli import main


def git(*args):
    return subprocess.run(["git", *map(str, args)], check=True, capture_output=True, text=True)


def config_path(root):
    path = root / ".dev/config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_single_key_prompts_advance_immediately_and_restore_terminal():
    command = dedent("""
        import json
        from dev_workbench.prompts import ask

        first = ask("First? [y/N] ", True, keys="yn", default="n")
        second = ask("Second? [y/N] ", True, keys="yn", default="n")
        menu = ask("Choose 1, 2, or 3: ", True, keys="123")
        try:
            ask("More? [y/N] ", True, keys="yn", default="n")
        except EOFError:
            path = ask("Token file: ", True)
        print(json.dumps([first, second, menu, path]))
    """)
    master, terminal = pty.openpty()
    try:
        original = termios.tcgetattr(terminal)
        with subprocess.Popen([sys.executable, "-c", command], stdin=terminal,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            assert child.stderr is not None

            def respond(prompt, keys):
                seen = b""
                while prompt not in seen:
                    ready, _, _ = select.select([child.stderr], [], [], 5)
                    assert ready, f"Timed out waiting for {prompt!r}. Received {seen!r}."
                    chunk = os.read(child.stderr.fileno(), 4096)
                    assert chunk, f"Prompt {prompt!r} missing from {seen!r}."
                    seen += chunk
                os.write(master, keys)

            try:
                respond(b"First? [y/N] ", b"xYY")
                respond(b"Second? [y/N] ", b"\n")
                respond(b"Choose 1, 2, or 3: ", b"3")
                respond(b"More? [y/N] ", b"\x04")
                respond(b"Token file: ", b"local token path\n")
                stdout, _ = child.communicate(timeout=5)
                assert child.returncode == 0
                assert json.loads(stdout) == ["y", "n", "3", "local token path"]
                assert termios.tcgetattr(terminal) == original
            finally:
                if child.poll() is None:
                    child.kill()
    finally:
        os.close(master)
        os.close(terminal)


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
    capsys.readouterr()
    assert main(["checkout", "--json"]) == 0
    checkout_report = json.loads(capsys.readouterr().out)
    assert checkout_report == [{"path": "repos/example", "url": str(source), "state": "present", "dirty": False}]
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


@pytest.mark.parametrize("command", [("status",), ("checkout",), ("index",), ("planning", "check")])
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


def status_repository(root, name="repo", *, remote="https://example.invalid/team/repo.git"):
    repository = root / name
    git("init", "-b", "main", repository)
    git("-C", repository, "config", "user.name", "Status Test")
    git("-C", repository, "config", "user.email", "test@example.invalid")
    git("-C", repository, "remote", "add", "origin", remote)
    return repository


def test_index_reads_root_declarations_and_preserves_pixi_scopes(tmp_path, monkeypatch, capsys):
    url = "https://example.invalid/team/repo.git"
    config_path(tmp_path).write_text(f'[[repositories]]\npath = "repo"\nurl = "{url}"\n')
    repo = status_repository(tmp_path)
    (repo / "pyproject.toml").write_text("""
[project]
name = "example"
description = "A package"
dynamic = ["version"]
requires-python = ">=3.13"

[tool.pixi.tasks]
test = { cmd = "do not run", env = { PASSWORD = "do not print" } }

[tool.pixi.feature.dev.target.linux-64.tasks]
test = [{ task = "build", environment = "ci", args = ["do not print"] }]
""")
    (repo / "pixi.toml").write_text("""
[workspace]
name = "example-workspace"

[package]
name = "example-conda"
version = "1.2"

[feature.dev.tasks]
test = { depends-on = "format" }

[target.osx.tasks]
test = "do not run"

[environments.ci.tasks]
test = "do not run"
""")
    nested = repo / "nested"
    nested.mkdir()
    (nested / "pixi.toml").write_text("[[[ignore nested manifests")
    monkeypatch.chdir(nested)
    files_before = sorted(repo.rglob("*"))

    assert main(["index", "--json"]) == 0
    output = capsys.readouterr()
    assert not output.err
    assert "do not print" not in output.out
    [report] = json.loads(output.out)
    assert report["path"] == "repo"
    assert report["state"] == "present"
    assert report["diagnostics"] == []
    python, workspace, package = report["packages"]
    assert python == {
        "kind": "python-project", "source": "pyproject.toml", "name": "example",
        "description": "A package", "requires_python": ">=3.13", "version": None,
        "version_dynamic": True,
    }
    assert (workspace["kind"], workspace["name"]) == ("pixi-workspace", "example-workspace")
    assert (package["kind"], package["version"]) == ("pixi-package", "1.2")
    assert {task["name"] for task in report["tasks"]} == {"test"}
    assert [
        (task["source"], task["feature"], task["target"], task["environment"], task["depends_on"])
        for task in report["tasks"]
    ] == [
        ("pyproject.toml", None, None, None, []),
        ("pyproject.toml", "dev", "linux-64", None, [{"task": "build", "environment": "ci"}]),
        ("pixi.toml", None, "osx", None, []),
        ("pixi.toml", "dev", None, None, [{"task": "format", "environment": None}]),
        ("pixi.toml", None, None, "ci", []),
    ]
    assert main(["index"]) == 0
    output = capsys.readouterr()
    assert "dynamic version" in output.out
    assert "feature dev, target linux-64] | depends on build (ci)" in output.out
    assert "do not print" not in output.out
    assert sorted(repo.rglob("*")) == files_before


def test_index_reports_partial_results_in_both_formats(tmp_path, monkeypatch, capsys):
    url = "https://example.invalid/team/repo.git"
    names = ("missing", "empty", "occupied", "mismatch", "broken", "bad-metadata", "good")
    config_path(tmp_path).write_text(
        "".join(f'[[repositories]]\npath = "{name}"\nurl = "{url}"\n' for name in names)
    )
    status_repository(tmp_path, "empty")
    (tmp_path / "occupied").mkdir()
    (tmp_path / "occupied/pyproject.toml").write_text('[project]\nname = "ignore me"\n')
    status_repository(tmp_path, "mismatch", remote="https://example.invalid/team/other.git")
    broken = status_repository(tmp_path, "broken")
    (broken / ".git/index").write_bytes(b"corrupt")
    bad = status_repository(tmp_path, "bad-metadata")
    (bad / "pyproject.toml").write_text("[[broken")
    (bad / "pixi.toml").write_text('[tasks]\ncheck = "do not run"\ninvalid = 42\n')
    good = status_repository(tmp_path, "good")
    (good / "pixi.toml").write_text('[project]\nname = "legacy-pixi"\n')
    monkeypatch.chdir(tmp_path)

    assert main(["index", "--json"]) == 1
    output = capsys.readouterr()
    assert not output.err
    reports = json.loads(output.out)
    assert [report["path"] for report in reports] == list(names)
    assert [report["state"] for report in reports] == [
        "missing", "present", "occupied", "remote-mismatch", "git-error", "present", "present",
    ]
    assert all(not report["packages"] and not report["tasks"] for report in reports[:5])
    assert reports[5]["diagnostics"] == [
        {"source": "pyproject.toml", "message": "Invalid TOML."},
        {"source": "pixi.toml", "message": "Invalid declaration for Pixi task 'invalid'."},
    ]
    assert [task["name"] for task in reports[5]["tasks"]] == ["check"]
    assert reports[6]["packages"][0]["name"] == "legacy-pixi"

    assert main(["index"]) == 1
    output = capsys.readouterr().out
    assert "empty: present\n  No package or Pixi task declarations." in output
    assert "occupied: occupied" in output
    assert "bad-metadata: present" in output
    assert "pyproject.toml: Invalid TOML." in output
    assert "legacy-pixi" in output
    assert "ignore me" not in output


def test_index_skips_absent_metadata_and_rejects_external_manifest_link(tmp_path, monkeypatch, capsys):
    url = "https://example.invalid/team/repo.git"
    config_path(tmp_path).write_text(
        f'[[repositories]]\npath = "missing"\nurl = "{url}"\n'
        f'[[repositories]]\npath = "repo"\nurl = "{url}"\n'
    )
    repo = status_repository(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert main(["index", "--json"]) == 0
    assert [report["state"] for report in json.loads(capsys.readouterr().out)] == ["missing", "present"]
    external = tmp_path / "external.toml"
    external.write_text('[project]\nname = "out of scope"\n')
    (repo / "pyproject.toml").symlink_to(external)
    assert main(["index", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)[1]
    assert report["packages"] == []
    assert report["diagnostics"] == [{
        "source": "pyproject.toml", "message": "Metadata must be a regular file inside the checkout.",
    }]


def test_status_counts_changes_and_compares_local_refs(tmp_path, monkeypatch, capsys):
    url = "https://example.invalid/team/repo.git"
    config_path(tmp_path).write_text(f'[[repositories]]\npath = "repo"\nurl = "{url}"\n')
    repo = status_repository(tmp_path, remote=url)
    original_name = repo / "? original\nname"
    original_name.write_text("A tracked file.\n")
    tracked = repo / "tracked"
    tracked.write_text("Original contents.\n")
    (repo / ".gitignore").write_text("ignored\n")
    git("-C", repo, "add", ".")
    git("-C", repo, "commit", "-m", "base")
    base = git("-C", repo, "rev-parse", "HEAD").stdout.strip()
    git("-C", repo, "update-ref", "refs/remotes/origin/main", base)
    git("-C", repo, "branch", "--set-upstream-to=origin/main")
    monkeypatch.chdir(repo)

    def get_status():
        assert main(["status", "--json"]) == 0
        return json.loads(capsys.readouterr().out)[0]

    clean = get_status()
    assert clean == {
        "path": "repo", "url": url, "state": "present", "dirty": False,
        "git": {"head_state": "branch", "branch": "main", "head": base, "tracked_changes": 0, "untracked_files": 0,
                "upstream": "origin/main", "sync": "available", "ahead": 0, "behind": 0},
    }
    git("-C", repo, "checkout", "-b", "upstream")
    git("-C", repo, "commit", "--allow-empty", "-m", "upstream one")
    git("-C", repo, "commit", "--allow-empty", "-m", "upstream two")
    git("-C", repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git("-C", repo, "checkout", "main")
    git("-C", repo, "commit", "--allow-empty", "-m", "local one")
    git("-C", repo, "mv", "--", original_name.name, "renamed")
    tracked.write_text("Staged edit.\n")
    git("-C", repo, "add", "tracked")
    tracked.write_text("Additional unstaged edit.\n")
    (repo / "new").mkdir()
    (repo / "new/first").write_text("First")
    with open(os.fsencode(repo / "new") + b"/second-\xff", "wb") as stream:
        stream.write(b"Second")
    (repo / "ignored").write_text("Ignored")
    git("-C", repo, "config", "status.showUntrackedFiles", "no")
    git("-C", repo, "config", "status.renames", "false")
    marker = tmp_path / "fsmonitor-ran"
    hook = tmp_path / "fsmonitor"
    # A read-only status must not start the configured filesystem monitor.
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o700)
    git("-C", repo, "config", "core.fsmonitor", hook)
    index = repo / ".git/index"
    index_before = index.read_bytes(), index.stat().st_mtime_ns
    local_ref = repo / ".git/refs/remotes/origin/main"
    ref_before = local_ref.read_bytes(), local_ref.stat().st_mtime_ns

    dirty = get_status()
    assert dirty["dirty"]
    assert dirty["git"]["tracked_changes"] == 2
    assert dirty["git"]["untracked_files"] == 2
    assert dirty["git"]["ahead"] == 1 and dirty["git"]["behind"] == 2
    assert main(["status"]) == 0
    output = capsys.readouterr().out
    assert "repo: present" in output and f"branch main at {dirty['git']['head'][:12]}" in output
    assert "2 tracked, 2 untracked" in output and "origin/main: ahead 1, behind 2" in output
    assert not marker.exists()
    assert (index.read_bytes(), index.stat().st_mtime_ns) == index_before
    assert (local_ref.read_bytes(), local_ref.stat().st_mtime_ns) == ref_before
    assert tracked.read_text() == "Additional unstaged edit.\n"


def test_status_distinguishes_no_upstream_unavailable_and_detached(tmp_path, monkeypatch, capsys):
    config_path(tmp_path).write_text('[[repositories]]\npath = "repo"\nurl = "https://example.invalid/team/repo.git"\n')
    repo = status_repository(tmp_path)
    monkeypatch.chdir(tmp_path)

    def details():
        assert main(["status", "--json"]) == 0
        return json.loads(capsys.readouterr().out)[0]["git"]

    unborn = details()
    assert unborn["branch"] == "main" and unborn["head_state"] == "unborn" and unborn["head"] is None
    git("-C", repo, "commit", "--allow-empty", "-m", "base")
    unconfigured = details()
    assert unconfigured["sync"] == "no-upstream"
    git("-C", repo, "config", "branch.main.remote", "origin")
    git("-C", repo, "config", "branch.main.merge", "refs/heads/main")
    missing = details()
    assert missing["sync"] == "unavailable" and missing["upstream"] == "origin/main"
    assert missing["ahead"] is None and missing["behind"] is None
    assert main(["status"]) == 0
    assert "origin/main: comparison unavailable" in capsys.readouterr().out

    git("-C", repo, "config", "branch.main.remote", "undefined")
    unavailable = details()
    assert unavailable["sync"] == "unavailable" and unavailable["upstream"] is None
    git("-C", repo, "checkout", "-b", "(detached)")
    assert details()["branch"] == "(detached)"
    git("-C", repo, "checkout", "--detach", "HEAD")
    detached = details()
    assert detached["head_state"] == "detached" and detached["branch"] is None
    assert detached["sync"] == "no-upstream" and detached["head"] == unconfigured["head"]
    assert main(["status"]) == 0
    assert f"detached HEAD at {detached['head'][:12]}" in capsys.readouterr().out


def test_status_preserves_inventory_error_rows_and_exit_codes(tmp_path, monkeypatch, capsys):
    url = "https://example.invalid/team/repo.git"
    names = ["missing", "occupied", "mismatch", "broken", "present"]
    config_path(tmp_path).write_text("".join(f'[[repositories]]\npath = "{name}"\nurl = "{url}"\n' for name in names))
    (tmp_path / "occupied").mkdir()
    status_repository(tmp_path, "mismatch", remote="https://example.invalid/team/other.git")
    broken = status_repository(tmp_path, "broken")
    (broken / ".git/index").write_bytes(b"bad Git index")
    status_repository(tmp_path, "present")
    monkeypatch.chdir(tmp_path)

    assert main(["status", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    states = ["missing", "occupied", "remote-mismatch", "git-error", "present"]
    assert report[:-1] == [{"path": name, "url": url, "state": state}
                           for name, state in zip(names[:-1], states[:-1], strict=True)]
    assert report[-1]["state"] == "present" and "git" in report[-1]
    assert main(["status"]) == 1
    output = capsys.readouterr().out
    assert all(f"{name}: {state}" in output for name, state in zip(names, states, strict=True))

    config_path(tmp_path).write_text(
        f'[[repositories]]\npath = "missing"\nurl = "{url}"\n'
        f'[[repositories]]\npath = "present"\nurl = "{url}"\n'
    )
    assert main(["status", "--json"]) == 0
    assert [row["state"] for row in json.loads(capsys.readouterr().out)] == ["missing", "present"]

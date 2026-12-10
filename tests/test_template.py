import json
import os
import subprocess
import tomllib
from pathlib import Path
from shutil import copy2, copytree, ignore_patterns

import pytest
from copier import run_copy, run_update

from dev_workbench.policy import resolve_policy
from scripts.refresh_copier import refresh

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def template_repository(tmp_path_factory):
    source = tmp_path_factory.mktemp("template-source")
    for name in ("copier.yml", "pyproject.toml", "README.md"):
        copy2(ROOT / name, source)
    for name in ("template", "src"):
        copytree(ROOT / name, source / name, ignore=ignore_patterns("__pycache__", "*.egg-info"))

    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()

    git("init", "-q")
    git("add", ".")
    git(
        "-c", "user.name=Copier Test", "-c", "user.email=copier@example.org",
        "commit", "-qm", "test: snapshot Copier source", "--no-gpg-sign",
    )
    return source, git("rev-parse", "HEAD")


@pytest.fixture(scope="module")
def rendered_workspace(template_repository, tmp_path_factory):
    source, revision = template_repository
    workspace = tmp_path_factory.mktemp("rendered-workspace")
    run_copy(
        str(source), workspace, vcs_ref=revision, defaults=True, quiet=True,
        data={"workspace_name": "consumer", "package_repository": source.as_uri()},
    )
    return workspace


def test_default_guidance_and_pinned_package(rendered_workspace, template_repository):
    source, revision = template_repository
    manifest = tomllib.loads((rendered_workspace / ".dev/config.toml").read_text())
    assert manifest["workspace"]["external_dir"] == "external"
    assert resolve_policy(manifest) == resolve_policy({})
    assert manifest["policy"] == {"preset": "local-development", "worktree_mode": "skip-for-small"}
    assert manifest["workspace"]["worktree_dir"] == ".dev/worktrees"
    assert manifest["task"]["seed_template"] == ".dev/templates/task-seed.md.jinja"
    assert (rendered_workspace / manifest["task"]["seed_template"]).is_file()
    assert (rendered_workspace / ".dev/tasks/roadmap.yaml").read_text() == "nodes: {}\ntasks: {}\n"
    pixi = tomllib.loads((rendered_workspace / "pixi.toml").read_text())
    assert pixi["pypi-dependencies"]["fasthep-dev-workbench"] == {"git": source.as_uri(), "rev": revision, "extras": ["github", "gitlab"]}
    assert "quality" not in pixi.get("environments", {})
    assert not (rendered_workspace / "pyproject.toml").exists()


def test_starter_matches_repository(rendered_workspace):
    starter = tomllib.loads((rendered_workspace / "pixi.toml").read_text())
    repository = tomllib.loads((ROOT / "pixi.toml").read_text())
    repo_features = repository.get("feature", {})
    sections = [("default", starter, repository)]
    sections.extend((name, section, repo_features.get(name, {})) for name, section in starter.get("feature", {}).items())
    for feature, starter_section, repo_section in sections:
        for name, task in starter_section.get("tasks", {}).items():
            assert repo_section.get("tasks", {}).get(name) == task, f"Sync shared Pixi task {feature}.{name}"
        for table in ("dependencies", "pypi-dependencies"):
            missing = starter_section.get(table, {}).keys() - repo_section.get(table, {}).keys()
            assert not missing, f"Install starter {feature} {table} in this repository: {sorted(missing)}"

    starter_rules = (rendered_workspace / "AGENTS.md").read_text().partition("\n\n")[2]
    repo_rules = (ROOT / "AGENTS.md").read_text().split("## Shared workspace rules\n", 1)[1]
    assert repo_rules.split("\n## ", 1)[0].strip() == starter_rules.strip(), "Sync shared rules in AGENTS.md"
    assert (rendered_workspace / ".dev/tasks/AGENTS.md").read_bytes() == (ROOT / "template/.dev/tasks/AGENTS.md").read_bytes()

    for script in (rendered_workspace / "scripts").rglob("*"):
        if script.is_file():
            relative = script.relative_to(rendered_workspace)
            repo_script = ROOT / relative
            assert repo_script.is_file() and repo_script.read_bytes() == script.read_bytes(), (
                f"Sync shared script {relative}"
            )


def test_custom_commit_convention_and_disabled_label(template_repository, tmp_path):
    source, revision = template_repository
    run_copy(
        str(source), tmp_path, vcs_ref=revision, defaults=True, quiet=True,
        data={
            "workspace_name": "test",
            "package_repository": source.as_uri(),
            "package_ref": "custom-tag",
            "commit_convention": "project commit style",
            "ai_label": "",
        },
    )
    guidance = (tmp_path / "AGENTS.md").read_text()
    assert "project commit style" in guidance
    assert "label" not in guidance
    pixi = tomllib.loads((tmp_path / "pixi.toml").read_text())
    assert pixi["pypi-dependencies"]["fasthep-dev-workbench"]["rev"] == "custom-tag"


@pytest.mark.skipif(os.environ.get("DEV_WORKBENCH_TEST_PINNED") != "1", reason="requires fresh Pixi resolution")
def test_starter_runs_with_pinned_package(rendered_workspace):
    def run(*args):
        return subprocess.check_output(
            ["pixi", "run", "--manifest-path", str(rendered_workspace / "pixi.toml"), *args],
            cwd=rendered_workspace,
            text=True,
            stdin=subprocess.DEVNULL,
        )

    assert json.loads(run("status", "--json")) == []
    assert json.loads(run("--locked", "checkout", "--json")) == []
    assert json.loads(run("--locked", "dev", "status", "--json")) == []
    run("--locked", "discover", "--help")
    assert json.loads(run("--locked", "dev-workbench", "planning", "check", "--json"))["diagnostics"] == []
    assert json.loads(run("--locked", "dev-workbench", "roadmap", "show", "--json"))["ready"] == []
    task = json.loads(run("--locked", "dev-workbench", "task", "new", "Smoke test", "--json"))
    tasks = json.loads(run("--locked", "dev", "task", "list", "--json"))
    assert tasks[0]["id"] == task["id"] and tasks[0]["note"] == task["note"]
    assert tasks[0]["state"] == "open"
    edited = json.loads(run("--locked", "dev", "task", "edit", task["id"], "--size", "M", "--json"))
    assert edited["size"] == "M"
    assert not json.loads(run("--locked", "dev", "planning", "render-index", "--json"))["changed"]
    draft = json.loads(run("--locked", "dev-workbench", "issue", "draft", task["id"], "--json"))
    assert draft["title"] == "Smoke test"
    link = json.loads(run(
        "--locked", "dev-workbench", "task", "link", task["id"],
        "https://github.com/example/project/issues/1", "--json",
    ))
    assert link["changed"]
    preview = json.loads(run("--locked", "dev", "task", "done", task["id"], "--preview", "--json"))
    assert preview["archive"]["state"] == "ready" and preview["cleanup"][0]["state"] == "ready"
    done = json.loads(run("--locked", "dev", "task", "done", task["id"], "--json"))
    assert done["archive"]["state"] == "archived" and done["cleanup"][0]["state"] == "skipped"
    assert json.loads(run("--locked", "dev", "task", "list", "--json")) == []
    archived = json.loads(run("--locked", "dev", "task", "list", "--done", "--json"))
    assert archived[0]["id"] == task["id"] and archived[0]["state"] == "done"
    purge = json.loads(run("--locked", "dev", "task", "purge", task["id"], "--preview", "--json"))
    assert purge["state"] == "ready" and purge["issue"] == link["issue_url"]
    seed = json.loads(run("--locked", "dev", "task", "new", "Discard preview", "--json"))
    discard = json.loads(run("--locked", "dev", "task", "discard", seed["id"], "--preview", "--json"))
    assert discard["state"] == "ready" and (rendered_workspace / seed["note"]).is_file()
    assert json.loads(run("--locked", "dev", "planning", "check", "--json"))["diagnostics"] == []
    policy = json.loads(run("--locked", "dev", "policy", "show", "--change-size", "large", "--json"))
    assert policy["worktree_required"] and policy["push"] == "human-review"
    subprocess.run(["git", "init", "-q"], cwd=rendered_workspace, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Copier Test", "-c", "user.email=copier@example.org",
         "commit", "--allow-empty", "-qm", "Starter", "--no-gpg-sign"],
        cwd=rendered_workspace, check=True,
    )
    arguments = ("--locked", "dev", "worktree", "add", "--repo", ".", "feat/consumer", "--json")
    plan = json.loads(run(*arguments, "--preview"))
    assert plan["state"] == "ready" and not (rendered_workspace / plan["path"]).exists()
    assert json.loads(run(*arguments))["state"] == "created"
    entries = json.loads(run("--locked", "dev", "worktree", "list", "--json"))
    assert entries[0]["path"] == plan["path"] and entries[0]["state"] == "active"


def test_copier_refresh_syncs_template_and_preserves_local_settings(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    copy2(ROOT / "copier.yml", source)
    copytree(ROOT / "template", source / "template")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manifest = workspace / ".dev/config.toml"
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_text(
        '[task]\nseed_template = "build/copier-local/previous-task-seed.md.jinja"\n'
        '[workspace]\nworktree_dir = "isolated"\n'
        '[policy]\npreset = "read-only"\n[policy.actions]\n"task.new" = true\n'
        '[[repositories]]\npath = "flow"\nurl = "git@example.org:flow.git"\n'
    )
    local_pixi = workspace / "pixi.toml"
    local_pixi.write_text(
        '[workspace]\nname = "local"\n'
        '[dependencies]\npython = "3.13.*"  # Keep the development constraint.\n'
        '[pypi-dependencies]\nfasthep-dev-workbench = { path = ".", editable = true }\n'
        '[tasks]\nstatus = "old command"\ncopier-check = "pytest"\n'
    )

    refresh(source, workspace)
    config = tomllib.loads(manifest.read_text())
    seed = workspace / config["task"]["seed_template"]
    assert seed == workspace / ".dev/templates/task-seed.md.jinja"
    assert config["repositories"][0]["path"] == "flow"
    assert config["workspace"]["worktree_dir"] == "isolated"
    assert config["policy"] == {"preset": "read-only", "worktree_mode": "skip-for-small", "actions": {"task.new": True}}
    assert seed.read_text() == (ROOT / "src/dev_workbench/templates/task-seed.md.jinja").read_text()
    pixi = tomllib.loads(local_pixi.read_text())
    assert pixi["workspace"]["name"] == "local"
    assert pixi["dependencies"] == {"python": "3.13.*", "git": "*", "jq": "*", "ripgrep": "*"}
    assert pixi["pypi-dependencies"] == {"fasthep-dev-workbench": {"path": ".", "editable": True}}
    assert pixi["tasks"] == {
        "status": "dev-workbench status",
        "copier-check": "pytest",
        "discover": "dev-workbench discover",
        "checkout": "dev-workbench checkout",
    }
    assert "# Keep the development constraint." in local_pixi.read_text()
    index = workspace / ".dev/tasks/INDEX.md"
    index.write_text("Keep the existing index\n")
    guidance = workspace / ".dev/tasks/AGENTS.md"
    copier_guidance = source / "template/.dev/tasks/AGENTS.md"
    assert guidance.read_bytes() == copier_guidance.read_bytes()

    copier_seed = source / "template/.dev/templates/task-seed.md.jinja.jinja"
    copier_seed.write_text(copier_seed.read_text().replace("# {{ title }}", "# Next: {{ title }}"))
    copier_guidance.write_text(copier_guidance.read_text().replace("# Local planning", "# Updated planning"))
    copier_pixi = source / "template/pixi.toml.jinja"
    copier_pixi.write_text(
        copier_pixi.read_text().replace('status = "dev-workbench status"', 'status = "dev-workbench status --json"')
        + '\n[feature.quality.dependencies]\nruff = "*"\n[feature.quality.tasks]\nquality = "ruff check"\n'
    )
    refresh(source, workspace)
    assert seed.read_text().startswith("# Next: {{ title }}")
    assert guidance.read_bytes() == copier_guidance.read_bytes()
    assert index.read_text() == "Keep the existing index\n"
    refreshed_pixi = local_pixi.read_bytes()
    pixi = tomllib.loads(refreshed_pixi.decode())
    assert pixi["tasks"]["status"] == "dev-workbench status --json"
    assert pixi["feature"]["quality"] == {"dependencies": {"ruff": "*"}, "tasks": {"quality": "ruff check"}}

    manifest.write_text('[task]\nseed_template = "custom.jinja"\n')
    refresh(source, workspace)
    assert tomllib.loads(manifest.read_text())["task"]["seed_template"] == "custom.jinja"
    assert local_pixi.read_bytes() == refreshed_pixi



def test_copier_update_keeps_legacy_planning_files(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    copytree(ROOT / "template", source / "template")
    config = (ROOT / "copier.yml").read_text()
    roadmap = source / "template/.dev/tasks/roadmap.yaml"
    starter = roadmap.read_bytes()
    roadmap.unlink()
    old_config = "\n".join(
        line for line in config.splitlines()
        if "roadmap.yaml" not in line
    )
    (source / "copier.yml").write_text(old_config + "\n")

    def git(path, *args):
        subprocess.run(["git", "-C", str(path), "-c", "user.name=Copier Test",
                        "-c", "user.email=copier@example.org", *args], check=True)

    def snapshot(path, title):
        git(path, "add", ".")
        git(path, "commit", "-qm", title, "--no-gpg-sign")

    git(source, "init", "-q")
    snapshot(source, "Old scaffold")
    git(source, "tag", "v1.0.0")
    workspace = tmp_path / "consumer"
    run_copy(str(source), workspace, vcs_ref="v1.0.0", defaults=True, quiet=True,
             data={"workspace_name": "consumer", "package_repository": source.as_uri()})
    git(workspace, "init", "-q")
    snapshot(workspace, "Old workspace")

    index = workspace / ".dev/tasks/INDEX.md"
    legacy_index = index.read_text() + "| Existing task | | Seed |\n"
    index.write_text(legacy_index)
    (source / "copier.yml").write_text(config)
    roadmap.write_bytes(starter)
    snapshot(source, "YAML scaffold")
    git(source, "tag", "v2.0.0")

    run_update(workspace, vcs_ref="v2.0.0", defaults=True, overwrite=True, quiet=True)
    assert index.read_text() == legacy_index
    assert not (workspace / ".dev/tasks/roadmap.yaml").exists()


@pytest.mark.parametrize("existing", [False, True])
def test_quality_scaffold_opt_in(template_repository, tmp_path, existing):
    source, revision = template_repository
    manifest = tmp_path / "pyproject.toml"
    if existing:
        manifest.write_text("[project]\nname = 'preserved'\n")
    run_copy(
        str(source), tmp_path, vcs_ref=revision, defaults=True, quiet=True,
        data={
            "workspace_name": "quality-consumer",
            "package_repository": source.as_uri(),
            "quality_ratchet": True,
        },
    )
    pixi = tomllib.loads((tmp_path / "pixi.toml").read_text())
    assert pixi["environments"]["quality"] == {"features": ["quality"], "no-default-feature": True}
    feature = pixi["feature"]["quality"]
    assert feature["pypi-dependencies"]["fasthep-dev-workbench"] == {
        "git": source.as_uri(), "rev": revision, "extras": ["quality"],
    }
    for check in ("dead-code", "repeated-helpers", "budgets", "test-imports"):
        assert feature["tasks"][check] == f"dev-workbench quality {check}"
    assert feature["tasks"]["quality"] == "dev-workbench quality all"
    project = tomllib.loads(manifest.read_text())
    if existing:
        assert project == {"project": {"name": "preserved"}}
    else:
        assert project["tool"]["fasthep-quality"]["test-budgets"] is True
    assert "pixi run --locked -e quality quality" in (tmp_path / "AGENTS.md").read_text()

import tomllib
from pathlib import Path
from shutil import copy2, copytree

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from scripts.refresh_copier import refresh

ROOT = Path(__file__).resolve().parents[1]


def test_default_guidance_and_pinned_package():
    config = yaml.safe_load((ROOT / "copier.yml").read_text())
    defaults = {name: config[name]["default"] for name in ("commit_convention", "ai_label", "package_ref")}
    env = Environment(loader=FileSystemLoader(ROOT / "template"), undefined=StrictUndefined)
    answers = dict(defaults, workspace_name="lz", package_repository="https://example.org/dev-workbench.git")
    guidance = env.get_template("AGENTS.md.jinja").render(**answers)
    assert "Conventional Commits" in guidance
    assert "`AI` label" in guidance
    assert "`[workspace].external_dir`" in guidance
    manifest = tomllib.loads((ROOT / "template/.dev-workbench.toml").read_text())
    assert manifest["workspace"]["external_dir"] == "external"
    pixi = tomllib.loads(env.get_template("pixi.toml.jinja").render(**answers))
    assert pixi["pypi-dependencies"]["fasthep-dev-workbench"]["rev"] == "2026.11.0"


def test_custom_commit_convention_and_disabled_label():
    env = Environment(loader=FileSystemLoader(ROOT / "template"), undefined=StrictUndefined)
    guidance = env.get_template("AGENTS.md.jinja").render(
        workspace_name="test", commit_convention="project commit style", ai_label=""
    )
    assert "project commit style" in guidance
    assert "label" not in guidance


def test_copier_refresh_renders_current_seed_and_preserves_local_index(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    copy2(ROOT / "copier.yml", source)
    copytree(ROOT / "template", source / "template")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manifest = workspace / ".dev-workbench.toml"
    manifest.write_text(
        '[task]\nseed_template = "template/.workbench/templates/task-seed.md.jinja.jinja"\n'
        '[[repositories]]\npath = "flow"\nurl = "git@example.org:flow.git"\n'
    )

    refresh(source, workspace)
    config = tomllib.loads(manifest.read_text())
    seed = workspace / config["task"]["seed_template"]
    assert config["repositories"][0]["path"] == "flow"
    assert seed.read_text() == (ROOT / "src/dev_workbench/templates/task-seed.md.jinja").read_text()
    index = workspace / "tasks/INDEX.md"
    index.write_text("Keep the existing index\n")

    copier_seed = source / "template/.workbench/templates/task-seed.md.jinja.jinja"
    copier_seed.write_text(copier_seed.read_text().replace("# {{ title }}", "# Next: {{ title }}"))
    refresh(source, workspace)
    assert seed.read_text().startswith("# Next: {{ title }}")
    assert index.read_text() == "Keep the existing index\n"

    manifest.write_text('[task]\nseed_template = "custom.jinja"\n')
    refresh(source, workspace)
    assert tomllib.loads(manifest.read_text())["task"]["seed_template"] == "custom.jinja"

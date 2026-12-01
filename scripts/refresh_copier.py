"""Refresh this repository's local inputs from the current Copier template."""

from pathlib import Path
from shutil import copy2, copytree
from tempfile import TemporaryDirectory

import tomlkit
from copier import run_copy
from tomlkit.items import InlineTable, Table
from tomlkit.toml_document import TOMLDocument

from dev_workbench.planning import ROADMAP, TASKS, render_task_index, task_document
from dev_workbench.workspace import CONFIG, save_manifest


def merge_pixi_section(starter: TOMLDocument | Table | InlineTable, local: TOMLDocument | Table | InlineTable) -> None:
    for table in ("tasks", "dependencies", "pypi-dependencies"):
        entries = starter.get(table, {})
        if not entries:
            continue
        destination = local.setdefault(table, tomlkit.table())
        for name, value in entries.items():
            if name in destination:
                if table == "tasks" and destination[name] != value:
                    destination[name] = value
                continue
            if table == "pypi-dependencies" and name == "fasthep-dev-workbench":
                value = tomlkit.inline_table()
                value.update({"path": ".", "editable": True})
            destination[name] = value


def refresh_pixi(starter_path: Path, local_path: Path) -> None:
    if local_path.is_symlink():
        raise ValueError("Expected pixi.toml to be a regular local file.")
    if not local_path.exists():
        return

    starter = tomlkit.parse(starter_path.read_text(encoding="utf-8"))
    original = local_path.read_text(encoding="utf-8")
    local = tomlkit.parse(original)
    merge_pixi_section(starter, local)
    for name, feature in starter.get("feature", {}).items():
        local_feature = local.setdefault("feature", tomlkit.table()).setdefault(name, tomlkit.table())
        merge_pixi_section(feature, local_feature)

    if tomlkit.dumps(local) != original:
        save_manifest(local_path, local, original, changed_message="pixi.toml changed during refresh. Run copier-refresh again.")


def refresh(source: Path, workspace: Path) -> Path:
    workspace = workspace.resolve()
    with TemporaryDirectory(prefix="dev-workbench-copier-") as directory:
        temporary = Path(directory)
        snapshot = temporary / "source"
        snapshot.mkdir()
        copy2(source / "copier.yml", snapshot)
        copytree(source / "template", snapshot / "template")

        rendered = temporary / "rendered"
        run_copy(
            str(snapshot),
            rendered,
            data={
                "workspace_name": "dev-workbench",
                "package_repository": "https://github.com/FAST-HEP/dev-workbench.git",
                # The local Pixi manifest uses the editable package dependency.
                "package_ref": "HEAD",
            },
            defaults=True,
            quiet=True,
        )
        starter = (rendered / CONFIG).read_text(encoding="utf-8")
        defaults = tomlkit.parse(starter)
        seed_path = Path(defaults["task"]["seed_template"])
        if seed_path.is_absolute() or ".." in seed_path.parts:
            raise ValueError("The Copier seed template path must be relative to the rendered workspace.")
        seed = workspace / seed_path
        if not seed.resolve().is_relative_to(workspace):
            raise ValueError("The generated seed destination escapes the repository.")

        manifest = workspace / CONFIG
        if manifest.is_symlink() or not manifest.resolve().is_relative_to(workspace):
            raise ValueError(f"Expected {manifest.relative_to(workspace)} to be a regular local file.")
        original = manifest.read_text(encoding="utf-8") if manifest.exists() else None
        document = tomlkit.parse(original if original is not None else starter)
        for section, keys in (("workspace", ("worktree_dir",)), ("policy", ("preset", "worktree_mode"))):
            settings = document.setdefault(section, tomlkit.table())
            if not isinstance(settings, Table | InlineTable):
                raise ValueError(f"Expected a [{section}] table in {manifest.relative_to(workspace)}.")
            for key in keys:
                settings.setdefault(key, defaults[section][key])
        task = document.setdefault("task", tomlkit.table())
        if not isinstance(task, Table):
            raise ValueError(f"Expected a [task] table in {manifest.relative_to(workspace)}.")
        configured = task.get("seed_template")
        raw_template = (Path("template") / seed_path).as_posix() + ".jinja"
        # Switch configs that still point to the old generated directory or raw Copier source.
        if configured is None or configured == raw_template or str(configured).startswith("build/copier-local/"):
            task["seed_template"] = seed_path.as_posix()

        seed.parent.mkdir(parents=True, exist_ok=True)
        seed.write_bytes((rendered / seed_path).read_bytes())
        updated = tomlkit.dumps(document)
        if original is None:
            manifest.parent.mkdir(parents=True, exist_ok=True)
            with manifest.open("x", encoding="utf-8") as output:
                output.write(updated)
        elif updated != original:
            save_manifest(manifest, document, original)

        index = workspace / TASKS / "INDEX.md"
        if not index.resolve().is_relative_to(workspace):
            raise ValueError("The task index destination escapes the repository.")
        guidance = index.with_name("AGENTS.md")
        if guidance.is_symlink():
            raise ValueError(f"Expected {guidance.relative_to(workspace)} to be a regular local file.")
        index.parent.mkdir(exist_ok=True)
        rendered_guidance = (rendered / TASKS / guidance.name).read_bytes()
        if not guidance.exists() or guidance.read_bytes() != rendered_guidance:
            guidance.write_bytes(rendered_guidance)
        roadmap = workspace / ROADMAP
        if not index.exists() and not index.is_symlink() and not roadmap.exists() and not roadmap.is_symlink():
            with roadmap.open("xb") as output:
                output.write((rendered / ROADMAP).read_bytes())
        if not index.exists() and not index.is_symlink():
            planning = task_document(workspace)
            if planning is not None:
                with index.open("x", encoding="utf-8") as output:
                    output.write(render_task_index(planning.tasks))
        refresh_pixi(rendered / "pixi.toml", workspace / "pixi.toml")
    return seed_path


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    seed = refresh(root, root)
    print(f"Refreshed {seed.as_posix()}, {TASKS}/AGENTS.md, and shared Pixi entries from the current Copier template.")

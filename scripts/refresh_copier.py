"""Refresh this repository's local inputs from the current Copier template."""

from pathlib import Path
from shutil import copy2, copytree
from tempfile import TemporaryDirectory

import tomlkit
from copier import run_copy
from tomlkit.items import Table

from dev_workbench.workspace import save_manifest

GENERATED = Path("build/copier-local")
MANIFEST = ".dev-workbench.toml"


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
            },
            defaults=True,
            quiet=True,
        )
        starter = (rendered / MANIFEST).read_text(encoding="utf-8")
        seed_path = Path(tomlkit.parse(starter)["task"]["seed_template"])
        if seed_path.is_absolute() or ".." in seed_path.parts:
            raise ValueError("The Copier seed template path must be relative to the rendered workspace.")
        generated = GENERATED / seed_path
        seed = workspace / generated
        if not seed.resolve().is_relative_to(workspace):
            raise ValueError("The generated seed destination escapes the repository.")

        manifest = workspace / MANIFEST
        if manifest.is_symlink():
            raise ValueError(f"Expected {MANIFEST} to be a regular local file.")
        original = manifest.read_text(encoding="utf-8") if manifest.exists() else None
        document = tomlkit.parse(original if original is not None else starter)
        task = document.setdefault("task", tomlkit.table())
        if not isinstance(task, Table):
            raise ValueError(f"Expected a [task] table in {MANIFEST}.")
        configured = task.get("seed_template")
        raw_template = (Path("template") / seed_path).as_posix() + ".jinja"
        # Existing local manifests may point to the raw Copier source.
        if (configured is None or configured == raw_template
                or str(configured).startswith(f"{GENERATED.as_posix()}/")
                or (original is None and configured == seed_path.as_posix())):
            task["seed_template"] = generated.as_posix()

        seed.parent.mkdir(parents=True, exist_ok=True)
        seed.write_bytes((rendered / seed_path).read_bytes())
        updated = tomlkit.dumps(document)
        if original is None:
            with manifest.open("x", encoding="utf-8") as output:
                output.write(updated)
        elif updated != original:
            save_manifest(manifest, document, original)

        index = workspace / "tasks/INDEX.md"
        if not index.resolve().is_relative_to(workspace):
            raise ValueError("The task index destination escapes the repository.")
        index.parent.mkdir(exist_ok=True)
        try:
            with index.open("xb") as output:
                output.write((rendered / "tasks/INDEX.md").read_bytes())
        except FileExistsError:
            pass
    return generated


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    seed = refresh(root, root)
    print(f"Refreshed {seed.as_posix()} from the current Copier template.")

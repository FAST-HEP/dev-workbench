"""Read package and task declarations from accepted checkouts."""

import stat
import tomllib
from pathlib import Path
from typing import TypedDict

from .workspace import checkout_path, status


class Package(TypedDict):
    source: str
    kind: str
    name: str | None
    description: str | None
    version: str | None
    version_dynamic: bool
    requires_python: str | None


class Dependency(TypedDict):
    task: str
    environment: str | None


class Task(TypedDict):
    source: str
    name: str
    feature: str | None
    target: str | None
    environment: str | None
    depends_on: list[Dependency]


class Diagnostic(TypedDict):
    source: str
    message: str


class RepositoryIndex(TypedDict):
    path: str
    state: str
    packages: list[Package]
    tasks: list[Task]
    diagnostics: list[Diagnostic]


class Manifest:
    def __init__(self, source: str, result: RepositoryIndex):
        self.source = source
        self.result = result

    def diagnose(self, message: str) -> None:
        self.result["diagnostics"].append({"source": self.source, "message": message})

    def table(self, parent: dict, key: str) -> dict:
        value = parent.get(key, {})
        if isinstance(value, dict):
            return value
        self.diagnose(f"Expected a table for {key}.")
        return {}

    def read(self, checkout: Path) -> None:
        path = checkout / self.source
        try:
            path.lstat()
        except FileNotFoundError:
            return
        except OSError:
            self.diagnose("Could not read metadata.")
            return
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(checkout) or not stat.S_ISREG(resolved.stat().st_mode):
                self.diagnose("Metadata must be a regular file inside the checkout.")
                return
            with resolved.open("rb") as stream:
                document = tomllib.load(stream)
        except tomllib.TOMLDecodeError:
            self.diagnose("Invalid TOML.")
            return
        except UnicodeDecodeError:
            self.diagnose("Metadata is not valid UTF-8.")
            return
        except OSError:
            self.diagnose("Could not read metadata.")
            return

        pixi = document
        workspace_key = "workspace" if "workspace" in document else "project"
        if self.source == "pyproject.toml":
            self.package(document, "project", "python-project")
            pixi = self.table(self.table(document, "tool"), "pixi")
            workspace_key = "workspace"
        self.package(pixi, workspace_key, "pixi-workspace")
        self.package(pixi, "package", "pixi-package")
        self.task_scope(pixi)
        for feature in sorted(self.table(pixi, "feature")):
            self.task_scope(self.table(pixi["feature"], feature), feature=feature)
        for environment, scope in sorted(self.table(pixi, "environments").items()):
            if isinstance(scope, dict):
                self.task_scope(scope, environment=environment)

    def package(self, document: dict, section: str, kind: str) -> None:
        if section not in document:
            return
        package = self.table(document, section)

        def read_field(key: str) -> str | None:
            value = package.get(key)
            if value is None or isinstance(value, str):
                return value
            self.diagnose(f"Expected a string for {section}.{key}.")
            return None

        python = kind == "python-project"
        dynamic = package.get("dynamic", []) if python else []
        if not isinstance(dynamic, list) or not all(isinstance(key, str) for key in dynamic):
            self.diagnose(f"Expected an array of strings for {section}.dynamic.")
            dynamic = []
        self.result["packages"].append({
            "source": self.source,
            "kind": kind,
            "name": read_field("name"),
            "description": read_field("description"),
            "version": read_field("version"),
            "version_dynamic": "version" in dynamic,
            "requires_python": read_field("requires-python") if python else None,
        })

    def task_scope(
        self, scope: dict, *, feature: str | None = None, environment: str | None = None,
    ) -> None:
        self.tasks(scope, feature, None, environment)
        targets = self.table(scope, "target")
        for target in sorted(targets):
            self.tasks(self.table(targets, target), feature, target, environment)

    def tasks(
        self, scope: dict, feature: str | None, target: str | None, environment: str | None,
    ) -> None:
        for name, declaration in sorted(self.table(scope, "tasks").items()):
            match declaration:
                case str():
                    dependencies = []
                case dict():
                    dependencies = declaration.get("depends-on", [])
                case list():
                    dependencies = declaration
                case _:
                    self.diagnose(f"Invalid declaration for Pixi task {name!r}.")
                    continue
            if not isinstance(dependencies, list):
                dependencies = [dependencies]
            declared: list[Dependency] = []
            for dependency in dependencies:
                match dependency:
                    case str(task):
                        declared.append({"task": task, "environment": None})
                    case {"task": str(task)} if isinstance(dependency.get("environment", ""), str):
                        declared.append({"task": task, "environment": dependency.get("environment")})
                    case _:
                        self.diagnose(f"Invalid dependency for Pixi task {name!r}.")
            self.result["tasks"].append({
                "source": self.source,
                "name": name,
                "feature": feature,
                "target": target,
                "environment": environment,
                "depends_on": declared,
            })


def index_repository(root: Path, repository: dict) -> RepositoryIndex:
    checkout_status = status(root, repository, details=True)
    result: RepositoryIndex = {
        "path": checkout_status["path"],
        "state": checkout_status["state"],
        "packages": [],
        "tasks": [],
        "diagnostics": [],
    }
    if result["state"] == "present":
        checkout = checkout_path(root, result["path"]).resolve()
        for source in ("pyproject.toml", "pixi.toml"):
            Manifest(source, result).read(checkout)
    return result


def index_lines(report: RepositoryIndex) -> list[str]:
    lines = [f"{report['path']}: {report['state']}"]
    for package in report["packages"]:
        name = package["name"] or "(unnamed)"
        version = "dynamic version" if package["version_dynamic"] else package["version"]
        details = [value for value in (version, package["requires_python"]) if value]
        suffix = f" | {', '.join(details)}" if details else ""
        lines.append(f"  {package['kind']} {name} [{package['source']}]{suffix}")
        if package["description"]:
            lines.append(f"    {' '.join(package['description'].split())}")
    for task in report["tasks"]:
        scope = [task["source"]]
        for field in ("feature", "target", "environment"):
            if value := task[field]:
                scope.append(f"{field} {value}")
        dependencies = [
            f"{item['task']} ({item['environment']})" if item["environment"] else item["task"]
            for item in task["depends_on"]
        ]
        suffix = f" | depends on {', '.join(dependencies)}" if dependencies else ""
        lines.append(f"  task {task['name']} [{', '.join(scope)}]{suffix}")
    for diagnostic in report["diagnostics"]:
        lines.append(f"  {diagnostic['source']}: {diagnostic['message']}")
    if report["state"] == "present" and len(lines) == 1:
        lines.append("  No package or Pixi task declarations.")
    return lines

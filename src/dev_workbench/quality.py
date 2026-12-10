"""Compare local Python maintainability findings with a checked-in baseline."""

import ast
import json
import re
import shutil
import subprocess
import sys
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum
from importlib.util import find_spec
from pathlib import Path
from typing import TypedDict

from .planning import read_local_text, replace_local_text

SCHEMA_VERSION = 1
VULTURE = re.compile(
    r"^(?P<path>.+?):\d+: unused (?P<kind>\w+) '(?P<name>.+)' \(\d+% confidence\)$"
)
COMPLEXITY = re.compile(r"`(?P<name>.+)` is too complex \((?P<value>\d+) > ")


class QualityCheck(StrEnum):
    DEAD_CODE = "dead-code"
    REPEATED_HELPERS = "repeated-helpers"
    BUDGETS = "budgets"
    TEST_IMPORTS = "test-imports"
    ALL = "all"


@dataclass(frozen=True)
class QualityConfig:
    root: Path
    source: Path
    tests: Path
    baseline: Path
    file_lines: int
    function_lines: int
    complexity: int
    test_budgets: bool


class CheckReport(TypedDict):
    findings: dict[str, int]
    regressions: dict[str, int | None]
    resolved: list[str]


class QualityResult(TypedDict):
    baseline: str
    schema_version: int
    checks: dict[str, CheckReport]
    accepted: bool
    updated: bool


def _local_path(root: Path, settings: dict, key: str, default: str) -> Path:
    value = settings.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a repository-relative path.")
    path = Path(value)
    if (path.is_absolute() or ".." in path.parts or path == Path(".")
            or not (root / path).resolve().is_relative_to(root)):
        raise ValueError(f"{key} must be a repository-relative path.")
    return path


def _limit(settings: dict, key: str, default: int) -> int:
    value = settings.get(key, default)
    if type(value) is not int or value < 1:
        raise ValueError(f"{key} must be a positive integer.")
    return value


def _config(root: Path) -> QualityConfig:
    manifest = root / "pyproject.toml"
    with manifest.open("rb") as stream:
        document = tomllib.load(stream)
    tools = document.get("tool", {})
    if not isinstance(tools, dict):
        raise ValueError("Expected a [tool] table in pyproject.toml.")
    settings = tools.get("fasthep-quality", {})
    if not isinstance(settings, dict):
        raise ValueError("Expected a [tool.fasthep-quality] table.")
    source = _local_path(root, settings, "source", "src")
    tests = _local_path(root, settings, "tests", "tests")
    baseline = _local_path(root, settings, "baseline", ".quality-baseline.json")
    if not (root / source).is_dir():
        raise ValueError(f"Source tree does not exist: {source}")
    if (root / tests).exists() and not (root / tests).is_dir():
        raise ValueError(f"Expected a test directory: {tests}")
    test_budgets = settings.get("test-budgets", False)
    if not isinstance(test_budgets, bool):
        raise ValueError("test-budgets must be a boolean.")
    return QualityConfig(
        root, source, tests, baseline,
        _limit(settings, "file-lines", 600),
        _limit(settings, "function-lines", 80),
        _limit(settings, "complexity", 15),
        test_budgets,
    )


def _run_tool(config: QualityConfig, name: str, arguments: list[str], findings_code: int) -> str:
    if find_spec(name) is not None:
        command = [sys.executable, "-m", name]
    elif executable := shutil.which(name):
        command = [executable]
    else:
        raise ValueError(f"Install fasthep-dev-workbench[quality] to run {name}.")
    result = subprocess.run(
        [*command, *arguments], cwd=config.root,
        capture_output=True, text=True, check=False,
    )
    if result.returncode not in {0, findings_code}:
        detail = (result.stderr.strip() or result.stdout.strip()).splitlines()
        message = f" {detail[0]}" if detail else ""
        raise ValueError(f"{name} failed (exit {result.returncode}).{message}")
    if result.stderr.strip():
        raise ValueError(f"{name}: {result.stderr.strip()}")
    return result.stdout


def _dead_code(config: QualityConfig) -> dict[str, int]:
    found = {}
    stdout = _run_tool(config, "vulture", [config.source.as_posix(), "--min-confidence", "60"], 3)
    for line in stdout.splitlines():
        match = VULTURE.fullmatch(line)
        if match is None:
            raise ValueError(f"Unexpected vulture output: {line}")
        found[f"{match['path']}::{match['kind']} {match['name']}"] = 1
    return found


def _parse(source: str, path: Path) -> ast.Module:
    try:
        return ast.parse(source, filename=str(path))
    except SyntaxError as error:
        raise ValueError(str(error)) from error


def _functions(source: str, path: Path):
    return (node for node in ast.walk(_parse(source, path)) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef))


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _repeated_helpers(config: QualityConfig) -> dict[str, int]:
    found = {}
    for tree in dict.fromkeys((config.source, config.tests)):
        files: dict[str, set[Path]] = defaultdict(set)
        for path in sorted((config.root / tree).rglob("*.py")):
            for node in _functions(path.read_text(encoding="utf-8"), path):
                if _private(node.name):
                    files[node.name].add(path)
        found.update({f"{tree}::{name}": len(paths) for name, paths in files.items() if len(paths) >= 3})
    return found


def _budgets(config: QualityConfig) -> dict[str, int]:
    found = {}
    paths = set((config.root / config.source).rglob("*.py"))
    if config.test_budgets:
        paths.update((config.root / config.tests).rglob("*.py"))
    for path in sorted(paths):
        relative = path.relative_to(config.root)
        source = path.read_text(encoding="utf-8")
        if (lines := source.count("\n") + 1) > config.file_lines:
            found[f"file::{relative}"] = lines
        for node in _functions(source, path):
            assert node.end_lineno is not None
            if (length := node.end_lineno - node.lineno + 1) > config.function_lines:
                found[f"lines::{relative}::{node.name}"] = length
    stdout = _run_tool(config, "ruff", [
        "check", config.source.as_posix(), "--isolated", "--select", "C901", "--output-format", "json",
        "--config", f"lint.mccabe.max-complexity={config.complexity}",
    ], 1)
    for item in json.loads(stdout):
        match = COMPLEXITY.search(item["message"])
        if item["code"] != "C901" or match is None:
            raise ValueError(f"Unexpected Ruff diagnostic: {item['message']}")
        relative = Path(item["filename"]).relative_to(config.root)
        found[f"complexity::{relative}::{match['name']}"] = int(match["value"])
    return found


def _test_imports(config: QualityConfig) -> dict[str, int]:
    found = {}
    test_package = ".".join(config.tests.parts)
    for path in sorted((config.root / config.tests).rglob("*.py")):
        relative = path.relative_to(config.root)
        tree = _parse(path.read_text(encoding="utf-8"), path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            module = node.module or ""
            if not node.level and module != test_package and not module.startswith(test_package + "."):
                continue
            for alias in node.names:
                if _private(alias.name):
                    found[f"{relative}::{alias.name}"] = 1
    return found


CHECKS = {
    QualityCheck.DEAD_CODE: _dead_code,
    QualityCheck.REPEATED_HELPERS: _repeated_helpers,
    QualityCheck.BUDGETS: _budgets,
    QualityCheck.TEST_IMPORTS: _test_imports,
}


def _read_baseline(original: str | None) -> dict[str, dict[str, int]]:
    if original is None:
        return {}
    data = json.loads(original)
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"Expected baseline schema_version {SCHEMA_VERSION}.")
    checks = data.get("checks")
    if not isinstance(checks, dict):
        raise ValueError("Expected a baseline checks object.")
    for name, findings in checks.items():
        if (name not in CHECKS or not isinstance(findings, dict)
                or any(type(value) is not int or value < 1 for value in findings.values())):
            raise ValueError(f"Invalid baseline findings for {name}.")
    return checks


def run_quality(root: Path, check: QualityCheck, *, update: bool, allow_growth: bool) -> QualityResult:
    if allow_growth and not update:
        raise ValueError("--allow-growth requires --update.")
    config = _config(root.resolve())
    baseline = config.root / config.baseline
    original = read_local_text(baseline)
    saved = _read_baseline(original)
    reports: dict[str, CheckReport] = {}
    for name in CHECKS if check == QualityCheck.ALL else (check,):
        previous = saved.get(name, {})
        findings = dict(sorted(CHECKS[name](config).items()))
        reports[name] = {
            "findings": findings,
            "regressions": {key: previous.get(key) for key, count in findings.items() if count > previous.get(key, 0)},
            "resolved": sorted(previous.keys() - findings.keys()),
        }
    growth = any(report["regressions"] for report in reports.values())
    accepted = update and (allow_growth or not growth)
    updated = False
    if accepted:
        saved.update({name: report["findings"] for name, report in reports.items()})
        rendered = json.dumps({"schema_version": SCHEMA_VERSION, "checks": saved}, indent=2, sort_keys=True) + "\n"
        replace_local_text(baseline, original, rendered)
        updated = rendered != original
    return {
        "baseline": config.baseline.as_posix(), "schema_version": SCHEMA_VERSION, "checks": reports,
        "accepted": accepted, "updated": updated,
    }


def quality_lines(result: QualityResult) -> list[str]:
    lines = []
    for name, report in result["checks"].items():
        findings = report["findings"]
        regressions = report["regressions"]
        resolved = report["resolved"]
        if result["accepted"]:
            lines.append(f"{name}: baseline has {len(findings)} findings")
        elif regressions:
            lines.append(f"{name}: {len(regressions)} new or grown findings")
            for key, previous in regressions.items():
                detail = f"{findings[key]} > baseline {previous}" if previous is not None else str(findings[key])
                lines.append(f"  {key} ({detail})")
        else:
            suffix = f", {len(resolved)} resolved" if resolved else ""
            lines.append(f"{name}: ok ({len(findings)} baselined{suffix})")
    return lines

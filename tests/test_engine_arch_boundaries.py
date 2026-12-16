"""Static dependency-boundary tests for gipler_engine."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "gipler_engine"


def _module_name(path: Path) -> str:
    relative = path.relative_to(ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    module = _module_name(path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package
                for _ in range(node.level - 1):
                    base = base.rpartition(".")[0]
                target = f"{base}.{node.module}" if node.module else base
            else:
                target = node.module or ""
            if target:
                found.add(target)
    return found


def _engine_modules() -> list[Path]:
    return sorted(ENGINE.rglob("*.py"))


def _prefix(name: str, part: str) -> bool:
    return name == f"gipler_engine.{part}" or name.startswith(f"gipler_engine.{part}.")


def test_no_legacy_imports_or_qt() -> None:
    violations: list[str] = []
    for path in _engine_modules():
        for imported in _imports(path):
            if imported == "gipler" or imported.startswith("gipler."):
                violations.append(f"{path}: legacy import {imported}")
            if imported.startswith(("PySide6", "PyQt5", "PyQt6")):
                violations.append(f"{path}: Qt import {imported}")
    assert not violations, "\n".join(violations)


def test_domain_does_not_import_outer_layers() -> None:
    violations: list[str] = []
    for path in (ENGINE / "domain").rglob("*.py"):
        for imported in _imports(path):
            if any(_prefix(imported, part) for part in (
                "contracts", "application", "infrastructure",
                "presentation_adapters", "composition",
            )):
                violations.append(f"{path}: domain imports {imported}")
    assert not violations, "\n".join(violations)


def test_contracts_do_not_import_outer_layers() -> None:
    violations: list[str] = []
    for path in (ENGINE / "contracts").rglob("*.py"):
        for imported in _imports(path):
            if any(_prefix(imported, part) for part in (
                "domain", "application", "infrastructure",
                "presentation_adapters", "composition",
            )):
                violations.append(f"{path}: contracts imports {imported}")
    assert not violations, "\n".join(violations)


def test_application_does_not_import_infrastructure_or_adapters() -> None:
    violations: list[str] = []
    for path in (ENGINE / "application").rglob("*.py"):
        for imported in _imports(path):
            if any(_prefix(imported, part) for part in (
                "infrastructure", "presentation_adapters", "composition",
            )):
                violations.append(f"{path}: application imports {imported}")
    assert not violations, "\n".join(violations)


def test_infrastructure_does_not_import_domain_or_application() -> None:
    violations: list[str] = []
    for path in (ENGINE / "infrastructure").rglob("*.py"):
        for imported in _imports(path):
            if any(_prefix(imported, part) for part in (
                "domain", "application", "presentation_adapters", "composition",
            )):
                violations.append(f"{path}: infrastructure imports {imported}")
    assert not violations, "\n".join(violations)


def test_identity_imports_only_contracts_and_self() -> None:
    identity_root = ENGINE / "identity"
    violations: list[str] = []
    for path in identity_root.rglob("*.py"):
        for imported in _imports(path):
            if imported.startswith("gipler_engine.") and not (
                _prefix(imported, "contracts")
                or _prefix(imported, "identity")
            ):
                violations.append(
                    f"{path}: identity imports {imported}"
                )
    assert not violations, "\n".join(violations)


def test_presentation_depends_only_on_contracts() -> None:
    violations: list[str] = []
    for path in (ENGINE / "presentation_adapters").rglob("*.py"):
        for imported in _imports(path):
            if imported.startswith("gipler_engine.") and not (
                _prefix(imported, "contracts")
                or _prefix(imported, "presentation_adapters")
            ):
                violations.append(f"{path}: presentation imports {imported}")
    assert not violations, "\n".join(violations)


def test_no_circular_dependencies_between_engine_modules() -> None:
    nodes = {path for path in _engine_modules()}
    names = {path: _module_name(path) for path in nodes}
    name_to_path = {name: path for path, name in names.items()}
    graph: dict[str, set[str]] = {name: set() for name in name_to_path}
    for path in nodes:
        source = names[path]
        for imported in _imports(path):
            if not imported.startswith("gipler_engine."):
                continue
            target = imported
            if target not in name_to_path:
                parent = target.rpartition(".")[0]
                if parent in name_to_path:
                    target = parent
                else:
                    continue
            graph[source].add(target)

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visited:
            return
        if node in visiting:
            raise AssertionError(f"circular dependency at {node}")
        visiting.add(node)
        for target in graph[node]:
            visit(target)
        visiting.remove(node)
        visited.add(node)

    for node in sorted(graph):
        visit(node)

"""Static import boundaries for the production pipeline (ADR-0008)."""

import ast
from pathlib import Path

import pytest


SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
COMPOSITION = Path("orchestration/infrastructure/composition.py")
SHARED_LAYERS = {
    "archive_core": {"domain", "application", "interfaces"},
    "infrastructure": {"infrastructure", "interfaces"},
}
OUTER_LAYERS = {
    "domain": {"application", "infrastructure", "interfaces"},
    "application": {"infrastructure", "interfaces"},
}


def imported_paths(path, source):
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, tuple(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            package = path.parts[:-node.level] if node.level else ()
            module = tuple(node.module.split(".")) if node.module else ()
            for alias in node.names:
                yield node.lineno, package + module + (alias.name,)


def allows_import(path, target, packages):
    if target[0] == "src":
        target = target[1:]
    if not target:
        return True

    package = target[0]
    target_layer = target[1] if len(target) > 1 else None
    source_package = path.parts[0]
    source_layer = path.parts[1] if len(path.parts) > 2 else None

    if package == "tests":
        return False
    if package == source_package:
        return target_layer not in OUTER_LAYERS.get(source_layer, ())
    if package not in packages:
        return True

    if any(part.startswith("_") or part == "*" for part in target[1:]):
        return False
    if package in SHARED_LAYERS:
        if package == "infrastructure" and source_layer in OUTER_LAYERS:
            return target_layer == "interfaces"
        return target_layer in SHARED_LAYERS[package]
    return path == COMPOSITION and target_layer == "interfaces"


def test_production_imports_respect_architecture_boundaries():
    packages = {path.name for path in SRC_ROOT.iterdir() if path.is_dir()}
    violations = []
    for source in sorted(SRC_ROOT.rglob("*.py")):
        path = source.relative_to(SRC_ROOT)
        for line, target in imported_paths(path, source.read_bytes()):
            if not allows_import(path, target, packages):
                violations.append(f"src/{path}:{line}: {'.'.join(target)}")
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize(
    "path, source, expected",
    [
        ("translation/domain/rules.py", "import tests.conftest as fixtures", False),
        ("translation/domain/rules.py", "from src import srt_processing", False),
        ("translation/domain/rules.py", "from .. import infrastructure as adapters", False),
        ("translation/domain/rules.py", "from archive_core.interfaces import bilingual", True),
        ("translation/application/workflow.py", "from infrastructure.infrastructure import process", False),
        ("translation/infrastructure/provider.py", "from infrastructure.infrastructure import process", True),
        ("translation/infrastructure/provider.py", "from archive_core.infrastructure import storage", False),
        ("orchestration/infrastructure/local.py", "from translation.interfaces import handler", False),
        (COMPOSITION, "from translation import interfaces", True),
        (COMPOSITION, "from translation.interfaces import build_translation_handler", True),
        (COMPOSITION, "from translation.interfaces import _private_handler", False),
        (COMPOSITION, "from translation.infrastructure import composition", False),
    ],
)
def test_static_import_forms_enforce_the_boundary(path, source, expected):
    packages = {"archive_core", "infrastructure", "orchestration", "srt_processing", "translation"}
    path = Path(path)
    [(_, target)] = imported_paths(path, source)
    assert allows_import(path, target, packages) is expected

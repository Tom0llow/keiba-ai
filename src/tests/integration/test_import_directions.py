"""Enforce allowed import directions between top-level source packages."""

import ast
from graphlib import TopologicalSorter
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

SOURCE_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_IMPORTS: dict[str, frozenset[str]] = {
    "domain": frozenset(),
    "configuration": frozenset(),
    "data": frozenset({"configuration", "domain"}),
    "jra_van_retriever": frozenset({"configuration", "domain"}),
    "make_features": frozenset({"configuration", "data"}),
    "make_datamart": frozenset({"data", "make_features"}),
    "models": frozenset({"configuration", "data", "make_features"}),
    "purchasing": frozenset({"data", "models"}),
    "cli": frozenset(
        {
            "configuration",
            "data",
            "domain",
            "jra_van_retriever",
            "make_datamart",
            "make_features",
            "models",
            "purchasing",
        }
    ),
    "main": frozenset({"cli"}),
}
TYPER_IMPORTERS = frozenset({"cli", "main"})
UPDATE_HINT = "Update ADR-057, the ARCHITECTURE.md table, and ALLOWED_IMPORTS in the same PR."


def _imported_names(node: ast.AST) -> tuple[tuple[int, str], ...]:
    if isinstance(node, ast.Import):
        return tuple((node.lineno, alias.name.partition(".")[0]) for alias in node.names)
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
        return ((node.lineno, node.module.partition(".")[0]),)
    return ()


def find_import_direction_violations(package: str, source: str, location: str) -> list[str]:
    """Return import-direction violations in source for one top-level package.

    A package that is not listed in ALLOWED_IMPORTS may import no other listed package.
    """
    allowed_packages = ALLOWED_IMPORTS.get(package, frozenset())
    violations: list[str] = []
    for node in ast.walk(ast.parse(source)):
        for line_number, imported_name in _imported_names(node):
            if (
                imported_name == "tests"
                or (imported_name == "typer" and package not in TYPER_IMPORTERS)
                or (
                    imported_name in ALLOWED_IMPORTS
                    and imported_name != package
                    and imported_name not in allowed_packages
                )
            ):
                violations.append(
                    f"{location}:{line_number}: {package} must not import {imported_name}"
                )
    return violations


def _source_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if path.relative_to(root).parts[0] != "tests")


def _source_package(root: Path, path: Path) -> str:
    relative_path = path.relative_to(root)
    return relative_path.stem if len(relative_path.parts) == 1 else relative_path.parts[0]


def _source_packages(root: Path) -> set[str]:
    return {_source_package(root, path) for path in _source_files(root)}


def test_source_imports_follow_allowed_directions() -> None:
    violations = [
        violation
        for path in _source_files(SOURCE_ROOT)
        for violation in find_import_direction_violations(
            _source_package(SOURCE_ROOT, path),
            path.read_text(encoding="utf-8"),
            path.relative_to(SOURCE_ROOT).as_posix(),
        )
    ]
    assert not violations, "Import direction violations; see ADR-057:\n" + "\n".join(violations)


def test_allowed_imports_match_source_packages() -> None:
    source_packages = _source_packages(SOURCE_ROOT)
    listed_packages = set(ALLOWED_IMPORTS).union(*ALLOWED_IMPORTS.values())
    unlisted = sorted(source_packages - set(ALLOWED_IMPORTS))
    missing = sorted(listed_packages - source_packages)
    assert (unlisted, missing) == ([], []), (
        f"Names missing from the list: {unlisted}; listed names missing from src/: {missing}. "
        f"{UPDATE_HINT}"
    )


def test_source_packages_include_every_top_level_name_except_tests(tmp_path: Path) -> None:
    for name in (
        "__init__.py",
        "main.py",
        "extra.py",
        "package/nested/module.py",
        "tests/test_a.py",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / "removed" / "__pycache__").mkdir(parents=True)

    assert _source_packages(tmp_path) == {"__init__", "main", "extra", "package"}


def test_allowed_imports_are_acyclic() -> None:
    TopologicalSorter(ALLOWED_IMPORTS).prepare()


@pytest.mark.parametrize(
    ("package", "source", "expected_violation"),
    [
        (
            "data",
            "import models.dataset.rows\n",
            "synthetic.py:1: data must not import models",
        ),
        (
            "data",
            "from models.dataset import rows\n",
            "synthetic.py:1: data must not import models",
        ),
        (
            "make_datamart",
            "def load() -> None:\n    import models\n",
            "synthetic.py:2: make_datamart must not import models",
        ),
        (
            "make_datamart",
            "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    import models\n",
            "synthetic.py:4: make_datamart must not import models",
        ),
        (
            "data",
            "import json, cli.options\n",
            "synthetic.py:1: data must not import cli",
        ),
        ("data", "import typer\n", "synthetic.py:1: data must not import typer"),
        ("data", "from typer import Option\n", "synthetic.py:1: data must not import typer"),
        (
            "data",
            "import tests.reference_fixtures\n",
            "synthetic.py:1: data must not import tests",
        ),
        ("models", "import main\n", "synthetic.py:1: models must not import main"),
        ("unlisted", "import data\n", "synthetic.py:1: unlisted must not import data"),
    ],
)
def test_find_import_direction_violations_reports_disallowed_imports(
    package: str, source: str, expected_violation: str
) -> None:
    assert find_import_direction_violations(package, source, "synthetic.py") == [expected_violation]


def test_find_import_direction_violations_reports_every_violation() -> None:
    source = "import models\n\n\ndef load() -> None:\n    import cli\n"

    assert find_import_direction_violations("data", source, "synthetic.py") == [
        "synthetic.py:1: data must not import models",
        "synthetic.py:5: data must not import cli",
    ]


@pytest.mark.parametrize(
    ("package", "source"),
    [
        ("data", "import json\n"),
        ("data", "import numpy\n"),
        ("models", "import models.dataset.rows\n"),
        ("make_datamart", "import data.saver\n"),
        ("data", "from .models import rows\n"),
        ("cli", "from typer import Option\n"),
        ("data", "import models_extra\n"),
    ],
)
def test_find_import_direction_violations_ignores_allowed_imports(
    package: str, source: str
) -> None:
    assert not find_import_direction_violations(package, source, "synthetic.py")

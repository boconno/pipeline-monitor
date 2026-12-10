"""The Pi-side modules run on the Pi's system Python: stdlib imports only."""

import ast
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "src" / "pipeline_monitor"
PI_MODULES = ["contract.py", "health.py", "report.py", "collect.py", "summary.py"]


def _imports(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


@pytest.mark.parametrize("module", PI_MODULES)
def test_pi_modules_import_only_stdlib(module):
    path = SRC / module
    if not path.exists():
        pytest.skip(f"{module} not written yet")
    allowed = set(sys.stdlib_module_names) | {"__future__", "pipeline_monitor"}
    assert _imports(path) <= allowed

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

# Fixed "now": a few hours after the fixture's latest successful run.
NOW = datetime(2026, 1, 10, 22, 0, tzinfo=UTC)


@pytest.fixture
def status_doc() -> dict:
    """A fresh, editable copy of the synthetic status document."""
    return copy.deepcopy(json.loads((FIXTURES / "status_ok.json").read_text()))

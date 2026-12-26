import json
from pathlib import Path

import pytest

from robocoder.types import RunResult


def _base():
    p = sorted(Path("tests/fixtures/legacy_results").glob("*.json"))[0]
    return json.loads(p.read_text())


@pytest.mark.parametrize("audit", [
    {"status": "flagged", "flagged_attempts": "1", "categories": "x", "findings": 1, "flagged_agent_errors": 5},
    {"status": "flagged", "flagged_attempts": ["1"]},
    {"status": "flagged", "flagged_attempts": [True]},
    {"status": "flagged", "categories": [1]},
    {"status": "flagged", "categories": "x"},
    {"status": "flagged", "flagged_agent_errors": 5},
    {"status": "flagged", "flagged_agent_errors": ["a"]},
])
def test_bad_summary_rejected(audit):
    d = _base()
    d["leak_audit"] = audit
    with pytest.raises(ValueError):
        RunResult.from_json(json.dumps(d))


def test_good_summary_accepted():
    d = _base()
    d["leak_audit"] = {"status": "flagged", "flagged_attempts": [1], "categories": ["x"], "flagged_agent_errors": [2], "findings": 1}
    assert RunResult.from_json(json.dumps(d)).leak_audit["flagged_attempts"] == [1]

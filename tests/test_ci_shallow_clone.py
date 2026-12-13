"""CI uses a shallow (depth-1) actions/checkout clone, so tests must not read
git history (e.g. ``git show <sha>:path``). Regression guard for #28."""

from __future__ import annotations

import re
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

_HISTORY_READ = re.compile(r"""["']git["']\s*,\s*["'](show|log|cat-file|rev-parse)["']""")


def test_no_test_reads_git_history() -> None:
    offenders = []
    for path in sorted(TESTS_DIR.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        if _HISTORY_READ.search(path.read_text()):
            offenders.append(path.name)
    assert offenders == [], f"tests read git history (breaks shallow CI clones): {offenders}"

"""The 2026-12-13 public-dev rows are archived: off the public board, still readable in results/archive/."""
from __future__ import annotations

import json
from pathlib import Path

from robocoder.leaderboard import generate, load_results

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "results"
ARCHIVE = RESULTS / "archive" / "public-dev-2026-12-13"
ARCHIVED_IDS = {
    "033bbe3d", "40137d50", "41ee9505", "45749348", "63fde086", "70586a67", "7e220524", "a012a578", "ac163ed3", "f8931613",
}


def test_archive_keeps_all_ten_rows_with_controllers_and_clips() -> None:
    runs = load_results(ARCHIVE)
    assert {r.run_id for r in runs} == ARCHIVED_IDS
    assert {r["run_id"] for r in json.loads((ARCHIVE / "index.json").read_text())} == ARCHIVED_IDS
    for p in ARCHIVE.glob("2026-12-13_*.json"):
        assert (ARCHIVE / "controllers" / f"{p.stem}.py").is_file()
    clips = [a.clip for r in runs for a in r.attempts if a.clip]
    assert clips and all((ARCHIVE / c).is_file() for c in clips)


def test_public_board_files_do_not_show_archived_rows() -> None:
    assert not ARCHIVED_IDS & {r.run_id for r in load_results(RESULTS)}
    assert not ARCHIVED_IDS & {r["run_id"] for r in json.loads((RESULTS / "index.json").read_text())}
    ledger = (REPO / "runs.csv").read_text()
    assert not [i for i in ARCHIVED_IDS if i in ledger]
    assert "2 att, 38s" not in (REPO / "LEADERBOARD.md").read_text()  # a cell of the old claude arm_reach row


def test_a_new_board_ignores_the_archive(tmp_path: Path) -> None:
    results = tmp_path / "results"
    (results / "archive").mkdir(parents=True)
    (results / "archive" / "old").symlink_to(ARCHIVE)
    assert generate(results, tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html") == []
    assert json.loads((results / "index.json").read_text()) == []

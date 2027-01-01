"""Missing trials (incomplete, excluded or never run) count as not solved in the rank order, in both tables."""
from dataclasses import replace

import pytest

from robocoder import integrity, leaderboard
from tests.test_leaderboard import make_run


@pytest.fixture(autouse=True)
def eligible(monkeypatch):
    monkeypatch.setattr(integrity, "provenance_complete", lambda run: True)


def trials(agent, task, solved, failed=0, incomplete=0):
    out = []
    for i in range(solved + failed + incomplete):
        r = replace(make_run(agent, task, i < solved, 1, 1.0, f"{agent}-{task}-{i}"), heldout_mode="salted", score=1.0 if i < solved else 0.5)
        out.append(replace(r, stopped_reason="agent_limit") if i >= solved + failed else r)
    return out


def test_perfect_rate_over_few_jobs_does_not_outrank_more_solves():
    runs = trials("few", "a", 2, incomplete=3) + trials("few", "b", 0, incomplete=5) + trials("many", "a", 4, 1) + trials("many", "b", 4, 1)
    header, rows = leaderboard.ranking_table(runs)
    assert header[4:7] == ["completed / jobs", "solved / jobs (rank order)", "pass rate of completed (95% CI)"]
    assert [(r[1], r[4], r[5]) for r in rows] == [("many", "10 / 10", "8 / 10 (80%)"), ("few", "2 / 10", "2 / 10 (20%)")]
    assert rows[1][6].startswith("100% ")
    (_, overall), _ = leaderboard.tables(runs)
    assert [r[0] for r in overall] == ["many", "few"]
    assert overall[1][1] == "2 / 2" and overall[1][4] == "100%"  # the shown rate itself is unchanged


def test_incomplete_trials_replaced_by_a_rerun_cost_nothing():
    runs = trials("a", "t", 5, incomplete=4)
    assert leaderboard.ranking_table(runs)[1][0][4:6] == ["5 / 5", "5 / 5 (100%)"]


def test_more_than_five_trials_all_count():
    assert leaderboard.ranking_table(trials("a", "t", 6, 2))[1][0][4:6] == ["8 / 8", "6 / 8 (75%)"]


def test_the_board_explains_the_rule(tmp_path):
    res = tmp_path / "results"
    res.mkdir()
    for r in trials("few", "a", 1):
        (res / f"{r.run_id}.json").write_text(r.to_json())
    leaderboard.generate(res, tmp_path / "L.md", tmp_path / "i.html", verify=False)
    for f in ("L.md", "i.html"):
        text = (tmp_path / f).read_text()
        assert leaderboard.RANKING_RULE in text and leaderboard.ORDER_NOTE in text

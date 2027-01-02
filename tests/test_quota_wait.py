"""`robocoder suite` waits for an account limit to reset instead of storing an incomplete row. Fake CLIs only."""
from __future__ import annotations

import dataclasses
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from robocoder import quota
from robocoder.agents import make_agent
from robocoder.chain import result_digest
from robocoder.loop import solve
from robocoder.quota import QuotaGuard, parse_pools, parse_reset
from robocoder.suite import run_suite
from robocoder.tasks import get_task
from robocoder.types import RunResult
from robocoder.verify import verify_result

NOW = datetime(2027, 1, 2, 15, 0, 20, tzinfo=timezone.utc)
AGY_429 = ("error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in {}.\n"
           'AGY_ERROR: {{"short_error":"RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in {}.","error_code":429}}')


def after(**kw) -> datetime:
    return NOW + timedelta(**kw)


@pytest.mark.parametrize("text,want", [
    ("Individual quota reached. Resets in 52m15s.", after(minutes=52, seconds=15)),
    ("Resets in 2h3m", after(hours=2, minutes=3)),
    ("resets in 1 day 2 hours", after(days=1, hours=2)),
    ("You've hit your session limit · resets 6pm (UTC)", datetime(2027, 1, 2, 18, tzinfo=timezone.utc)),
    ("You've hit your session limit · resets 11:30am (America/New_York)", datetime(2027, 1, 2, 16, 30, tzinfo=timezone.utc)),
    ("weekly limit · resets Jan 5 at 3pm (UTC)", datetime(2027, 1, 5, 15, tzinfo=timezone.utc)),
    ("weekly limit · resets Jan 5, 12am (UTC)", datetime(2027, 1, 5, 0, tzinfo=timezone.utc)),
    ("limit · resets 3pm (UTC)", datetime(2027, 1, 2, 15, tzinfo=timezone.utc)),  # just passed: not tomorrow
    ("limit · resets 2pm (UTC)", datetime(2027, 1, 3, 14, tzinfo=timezone.utc)),
    (f"Claude AI usage limit reached|{int(after(hours=1).timestamp())}", after(hours=1)),
    ("resets at 2027-01-02T16:00:00Z", datetime(2027, 1, 2, 16, tzinfo=timezone.utc)),
    ("quota reached", None), ("resets 3pm (Mars/Base)", None), ("resets Feb 31 at 3pm (UTC)", None), ("resets 99pm (UTC)", None),
    ("resets in 999999999999999999d", None), ("", None),
])
def test_parse_reset(text: str, want: datetime | None) -> None:
    assert parse_reset(text, NOW) == want


def usage_text(five: str, weekly: str = "90%", reset: datetime | None = None, other: str = "100%") -> str:
    iso = (reset or after(hours=1)).isoformat().replace("+00:00", "Z")
    return (f"Gemini Models\tFive Hour Limit Remaining\t{five}\t{iso}\nGemini Models\tWeekly Limit Remaining\t{weekly}\t2027-01-08T00:00:00Z\n"
            f"Claude and GPT Models\tFive Hour Limit Remaining\t{other}\t{iso}\n")


def test_parse_pools() -> None:
    rows = parse_pools(usage_text("2.5%") + "quota info unavailable\nX\tY\tn/a\t\n")
    assert [(r.pool, r.left) for r in rows] == [("Gemini Models", 2.5), ("Gemini Models", 90.0), ("Claude and GPT Models", 100.0)]
    assert rows[0].limit == "Five Hour Limit Remaining" and rows[0].resets == after(hours=1)


class Clock:
    def __init__(self) -> None:
        self.now, self.slept = NOW, 0.0

    def sleep(self, s: float) -> None:
        self.now, self.slept = self.now + timedelta(seconds=s), self.slept + s


def guard(*usage: str, **kw) -> tuple[QuotaGuard, Clock]:
    c, left = Clock(), list(usage)
    return QuotaGuard(now=lambda: c.now, sleep=c.sleep, usage=lambda agent: left.pop(0) if len(left) > 1 else left[0], **kw), c


def agy(model: str = "gemini-4-neon-high"):
    return make_agent("agy", model, 20.0, jail="none")


def test_low_pool_waits_until_its_reset(capsys) -> None:
    g, c = guard(usage_text("2%"), usage_text("100%"))
    [w] = g.before_job(agy())
    assert c.slept == pytest.approx(3600 + quota.MARGIN_S, abs=1)
    assert w["reason"] == "pool_low" and w["before_attempt"] == 1 and w["waited_s"] == pytest.approx(c.slept, abs=1)
    assert w["resets_at"] == after(hours=1).isoformat(timespec="seconds") and "Gemini Models" in w["detail"]
    out = capsys.readouterr().out
    assert "waiting" in out and "Gemini Models" in out


@pytest.mark.parametrize("usage,model", [
    (usage_text("50%"), "gemini-4-neon-high"), (usage_text("100%", other="0%"), "gemini-4-neon-high"), (usage_text("0%"), "claude-opus-5-6"),
    (usage_text("0%"), "default"), ("", "gemini-4-neon-high"), ("garbage\t\t\n", "gemini-4-neon-high"),
    (usage_text("0%", reset=after(hours=-1)), "gemini-4-neon-high"),
])
def test_other_pools_and_unreadable_usage_do_not_hold_a_job(usage: str, model: str) -> None:
    g, c = guard(usage)
    assert g.before_job(agy(model)) == [] and c.slept == 0


def test_reset_after_the_cap_is_not_waited_for(capsys) -> None:
    g, c = guard(usage_text("50%", weekly="1%"))
    assert g.before_job(agy()) == [] and c.slept == 0
    assert g.after_limit("quota. Resets in 99h0m0s", 1) is None
    assert capsys.readouterr().out.count("not waiting") == 2


def test_waits_of_one_job_are_bounded() -> None:
    g, c = guard("")
    got = [g.after_limit("quota. Resets in 10m0s", 1) for _ in range(quota.MAX_WAITS + 1)]
    assert all(got[:-1]) and got[-1] is None
    g.before_job(agy())  # a new job has its own count
    assert g.after_limit("quota. Resets in 10m0s", 1)


def test_cancel_ends_a_wait() -> None:
    g, c = guard("")
    g.after_limit("quota. Resets in 50m0s", 1, lambda: c.slept > 60)
    assert c.slept < 300


# ---- solve and suite with a fake agy

def fake_agy(tmp_path: Path, monkeypatch, limited_calls: str, reset: str = "1s", usage: str = "") -> Path:
    """Call numbers in `limited_calls` (a bash pattern) fail with the 429 of agy; the others edit controller.py."""
    d = tmp_path / "bin"
    d.mkdir()
    (tmp_path / "usage").write_text(usage)
    (d / "agy").write_text(f"""#!/bin/bash
[ "$1" = --version ] && {{ echo 1.6.7; exit 0; }}
[ "$1" = usage ] && {{ echo usage >> {tmp_path}/calls; cat {tmp_path}/usage; exit 0; }}
echo x >> {tmp_path}/n; n=$(wc -l < {tmp_path}/n)
echo call $n >> {tmp_path}/calls; cat FEEDBACK.md TASK.md controller.py > {tmp_path}/seen_$n
case $n in {limited_calls}) cat {tmp_path}/err >&2; exit 3;; esac
echo "# call $n" >> controller.py
echo '{{"event":"result","result":{{"status":"SUCCESS","response":"ok","usage":{{"input_tokens":5,"output_tokens":6}}}}}}'
""")
    (d / "agy").chmod(0o755)
    (tmp_path / "err").write_text(AGY_429.format(reset, reset) + "\n")
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(quota, "MARGIN_S", 1.0)
    return tmp_path


def run(tmp_path: Path, attempts: int = 2, **kw) -> RunResult:
    return solve(get_task("arm_reach"), agy(), attempts, tmp_path / "runs", tmp_path / "results", render=False, jail="none", **kw)


def test_limited_call_is_retried_after_the_reset_with_the_same_input(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, "2")
    r = run(tmp_path, quota=QuotaGuard())
    assert r.stopped_reason is None and r.attempts_used == 2 and [e.reason for e in r.agent_errors] == ["agent_limit"]
    [w] = r.quota_waits
    assert w["before_attempt"] == 2 and w["reason"] == "usage_limit" and 1.5 <= w["waited_s"] < 10
    assert (tmp_path / "seen_2").read_bytes() == (tmp_path / "seen_3").read_bytes()  # the limit leaves no trace for the model
    spent = sum(a.agent_seconds + a.eval_seconds for a in r.attempts)
    assert spent <= r.total_wall_seconds + 0.1
    assert all(a.agent_seconds < 1.5 for a in r.attempts)
    saved = RunResult.from_json(next((tmp_path / "results").glob("*.json")).read_text())
    assert saved.quota_waits == r.quota_waits
    assert result_digest(saved) != result_digest(dataclasses.replace(saved, quota_waits=None))
    assert not [p for p in verify_result(saved, tmp_path / "results", replay=False).problems if "stopped_reason" in p or "wall" in p or "digest" in p]


def test_the_wait_is_not_in_the_wall_time(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, "1")
    monkeypatch.setattr(quota, "MARGIN_S", 8.0)
    plain = QuotaGuard()
    r = run(tmp_path, 1, quota=plain)
    assert r.quota_waits[0]["waited_s"] >= 8.5
    spent = sum(a.agent_seconds + a.eval_seconds for a in r.attempts) + sum(e.agent_seconds for e in r.agent_errors)
    assert r.total_wall_seconds < spent + 8


def test_cancelled_after_a_wait_still_verifies_its_stop_reason(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, "2")
    done: list = []
    r = run(tmp_path, 3, quota=QuotaGuard(sleep=lambda s: done.append(s)), cancel=lambda: bool(done))
    assert r.stopped_reason == "cancelled" and r.agent_errors[-1].reason == "agent_limit"
    assert not [p for p in verify_result(r, tmp_path / "results", replay=False).problems if "stopped_reason" in p]


def test_without_a_guard_or_a_reset_time_a_limit_stops_the_run_as_before(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, "*")
    r = run(tmp_path)
    assert r.stopped_reason == "agent_limit" and len(r.agent_errors) == 1 and r.quota_waits is None
    assert "quota_waits" not in json.loads(r.to_json())
    (tmp_path / "err").write_text("429 RESOURCE_EXHAUSTED\n")
    r = run(tmp_path, quota=QuotaGuard())
    assert r.stopped_reason == "agent_limit" and not r.quota_waits


def suite(tmp_path: Path, monkeypatch, trials: int = 1) -> int:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "s.toml").write_text(f'max_attempts = 1\njail = "none"\ntrials = {trials}\n[[job]]\nagent = "agy"\nmodel = "gemini-4-neon-high"\ntasks = ["arm_reach"]\n')
    return run_suite(Path("s.toml"))


def test_suite_checks_the_pool_before_each_job_and_retries_a_limited_call(tmp_path, monkeypatch, capsys) -> None:
    fake_agy(tmp_path, monkeypatch, "1", usage=usage_text("80%"))
    assert suite(tmp_path, monkeypatch, 2) == 1  # graded and not solved, nothing incomplete
    assert (tmp_path / "calls").read_text().split("\n")[:-1] == ["usage", "call 1", "call 2", "usage", "call 3"]
    rows = [RunResult.from_json(p.read_text()) for p in (tmp_path / "results").glob("*agy*.json")]
    assert len(rows) == 2 and all(r.stopped_reason is None for r in rows)
    assert sorted(len(r.quota_waits or ()) for r in rows) == [0, 1]
    out = capsys.readouterr().out
    assert "waiting" in out and "quota_wait=" in out and "0 incomplete" in out


def test_suite_waits_for_a_low_pool_before_the_first_call(tmp_path, monkeypatch) -> None:
    soon = datetime.now(timezone.utc) + timedelta(seconds=3)
    fake_agy(tmp_path, monkeypatch, "none", usage=usage_text("1%", reset=soon))
    suite(tmp_path, monkeypatch)
    [row] = [RunResult.from_json(p.read_text()) for p in (tmp_path / "results").glob("*agy*.json")]
    assert row.quota_waits[0]["reason"] == "pool_low" and datetime.fromisoformat(row.started_at) >= soon - timedelta(seconds=1)


def test_waiting_can_be_turned_off(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(quota.MAX_WAIT_ENV, "0")
    fake_agy(tmp_path, monkeypatch, "*", usage=usage_text("0%"))
    assert suite(tmp_path, monkeypatch) == 2
    assert (tmp_path / "calls").read_text() == "call 1\n"


def test_claude_session_limit_is_waited_for(tmp_path, monkeypatch) -> None:
    d = tmp_path / "bin"
    d.mkdir()
    doc = json.dumps({"type": "result", "is_error": True, "api_error_status": 429, "result": "You've hit your session limit · resets 3pm (UTC)"})
    (d / "claude").write_text(f"#!/bin/bash\n[ \"$1\" = --version ] && exit 0\n[ -e {tmp_path}/one ] && {{ echo '#' >> controller.py; echo '{{}}'; exit 0; }}\n"
                              f"touch {tmp_path}/one\ncat {tmp_path}/doc\nexit 1\n")
    (tmp_path / "doc").write_text(doc)
    (d / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    c = Clock()
    c.now -= timedelta(hours=1)
    r = solve(get_task("arm_reach"), make_agent("claude", "m", 20.0, jail="none"), 1, tmp_path / "runs", render=False, jail="none",
              quota=QuotaGuard(now=lambda: c.now, sleep=c.sleep))
    assert r.attempts_used == 1 and c.slept == pytest.approx(3580 + quota.MARGIN_S, abs=2)


def test_low_five_hour_limit_is_waited_for_when_the_weekly_one_is_low_too() -> None:
    g, c = guard(usage_text("2%", weekly="1%"), usage_text("100%", weekly="1%"))
    [w] = g.before_job(agy())
    assert "Five Hour" in w["detail"] and c.slept == pytest.approx(3600 + quota.MARGIN_S, abs=1)


def test_unchecked_default_model_is_said(capsys) -> None:
    g, _ = guard(usage_text("0%"))
    g.before_job(agy("default"))
    assert "without a check" in capsys.readouterr().out


def test_reset_at_the_end_of_time_is_not_waited_for() -> None:
    g, c = guard("")
    assert g.after_limit("quota reached. resets 9999-12-31T23:59:30Z", 1) is None and c.slept == 0

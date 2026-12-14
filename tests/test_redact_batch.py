"""Regression tests for the redaction bug batch (#46 #47 #48 #50 #53 #61 #62 #67)."""
import json
import pytest
from robocoder.redact import redact, redact_obj, scrub_tree
from robocoder.loop import _redact_report
from robocoder.types import EpisodeReport, RunResult


def test_53_json_escaped_key_in_error_body():
    k = 'mykey/with"quote-12345678'
    for body in (json.dumps({"error": "bad key " + k}), json.dumps({"error": k}, ensure_ascii=True).replace("/", "\\/")):
        assert "quote-12345678" not in redact(body, [k])
    k2 = "kéy-ünï-12345678"
    assert "12345678" not in redact(json.dumps({"e": k2}), [k2])  # \uXXXX form


def test_61_redact_obj_keeps_dict_keys():
    assert redact_obj({"task": "my task sk-abcdefgh1234"}, ["task"]) == {"task": "my [REDACTED] [REDACTED]"}


def test_61_report_redaction_does_not_fall_back_to_unredacted():
    from robocoder.types import SeedResult
    sr = SeedResult(seed=0, passed=False, failure_reason="x", message="boom sk-leakleak12345 task", metrics={}, sim_time=0.0, steps=1)
    rep = EpisodeReport(task="task", controller_sha256="abc", passed=False, seeds=[sr], wall_seconds=0.1, isolation="none")
    out = _redact_report(rep, ["task"])
    assert "sk-leakleak12345" not in out.to_json()
    assert out.seeds[0].message == "boom [REDACTED] [REDACTED]"


@pytest.mark.parametrize("k", ['"', "a\"b-123456", "back\\slash-123456"])
def test_62_scrub_tree_keeps_json_valid(tmp_path, k):
    d = {"seeds": [{"seed": 0, "message": f"err {k} end"}], "n": 1}
    (tmp_path / "report.json").write_text(json.dumps(d))
    (tmp_path / "x.json").write_text(json.dumps(d, indent=2))
    scrub_tree(tmp_path, [k])
    for n in ("report.json", "x.json"):
        got = json.loads((tmp_path / n).read_text())
        assert k not in got["seeds"][0]["message"]
        assert "[REDACTED]" in got["seeds"][0]["message"]
        assert got["n"] == 1

import json
import pytest
from robocoder.agents.http_llm import HttpLlmAgent
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult

OK = "```python\ndef control(obs,t):\n return [0.0]\n```"


@pytest.mark.parametrize("k", ["custom\\secret-12345", '"', "custom\"quote-12345"])
def test_saved_json_redacts_escaped_and_parses(tmp_path, k):
    tr = lambda *a: (200, json.dumps({"model": f"m-{k}", "content": [{"type": "text", "text": OK}]}).encode())
    solve(get_task("cartpole_balance"), HttpLlmAgent("anthropic", "m", k, transport=tr), 1, tmp_path / "o", tmp_path / "r", render=False)
    [j] = list((tmp_path / "r").glob("*.json"))
    run = RunResult.from_json(j.read_text())  # must parse
    assert k not in (run.reported_model or "")


@pytest.mark.parametrize("k", ["custom\\secret-12345", '"', "custom\"quote-12345", "a/b\\c\"d-9999"])
def test_save_result_redacts_json_escaped_secret_everywhere(tmp_path, k):
    """save_result itself (not the in-loop redaction) must scrub secrets from every string value yet emit valid JSON."""
    from robocoder.loop import save_result
    r = RunResult(agent="ag", model=f"m-{k}", task="cartpole_balance", solved=False, attempts_used=0, attempts=[],
                  total_wall_seconds=0.0, started_at="2026-01-01T00:00:00", harness_version="x", git_commit=None,
                  run_id="rid", stopped_reason=f"stop {k} end", reported_model=f"rep-{k}")
    p = save_result(r, f"# {k}\n", tmp_path, (k,))
    d = json.loads(p.read_text())  # still valid JSON
    for fld in ("model", "stopped_reason", "reported_model"):
        assert k not in d[fld], fld
        assert "[REDACTED]" in d[fld], fld
    RunResult.from_json(p.read_text())
    assert k not in next((tmp_path / "controllers").glob("*.py")).read_text()

import json
from pathlib import Path

from robocoder.agents.base import AgentCallResult
from robocoder.agents.http_llm import HttpLlmAgent
from robocoder.loop import solve
from robocoder.redact import redact_obj, scrub_tree
from robocoder.tasks import get_task
from robocoder.types import RunResult

GOOD = "def control(obs,t):\n return [0.0]\n"


def _http(code):
    return lambda *a: (200, json.dumps({"content": [{"type": "text", "text": f"```python\n{code}```"}]}).encode())


def test_59_previous_eval_symlink_not_dereferenced(tmp_path):
    ext = tmp_path / "outside.txt"
    ext.write_text("OUTSIDE")

    class A:
        name, model, secrets, n = "a", "m", ("sk-unused-12345678",), 0

        def write_controller(self, wd, p):
            self.n += 1
            (wd / "controller.py").write_text(GOOD)
            (wd / "agent.log").write_text("ok")
            if self.n == 1:
                (wd / "eval").mkdir(exist_ok=True)
                (wd / "eval/leak.txt").symlink_to(ext)
            return AgentCallResult(True, 0.0, wd / "agent.log")

    solve(get_task("cartpole_balance"), A(), 2, tmp_path / "out", render=False)
    p = tmp_path / "out/attempt_2/feedback/leak.txt"
    assert not p.exists() and not p.is_symlink()


def test_60_symlinked_controller_and_log(tmp_path):
    s = "sk-ant-api03-SYMLINK123456"
    (tmp_path / "c.py").write_text(f"# {s}\n{GOOD}")
    (tmp_path / "l.log").write_text(f"log {s}\n")

    class A:
        name, model, secrets = "a", "m", (s,)

        def write_controller(self, wd, p):
            (wd / "controller.py").unlink(missing_ok=True)
            (wd / "controller.py").symlink_to(tmp_path / "c.py")
            (wd / "agent.log").symlink_to(tmp_path / "l.log")
            return AgentCallResult(True, 0.0, wd / "agent.log")

    run = solve(get_task("cartpole_balance"), A(), 1, tmp_path / "out", render=False)
    assert not run.attempts
    assert run.agent_errors and run.agent_errors[0].reason == "controller_unreadable"
    assert s not in run.to_json()


def test_61_redact_obj_keeps_keys():
    assert redact_obj({"sk-ant-api03-ABCDEFGH12345678": "x", "k": "sk-ant-api03-ABCDEFGH12345678"}, ("zzzzzzzz",)).keys() == {
        "sk-ant-api03-ABCDEFGH12345678", "k"}
    assert list(redact_obj({"a": "secret-12345"}, ("secret-12345",))) == ["a"]


def test_61_quote_secret_keeps_json_valid_and_no_leak(tmp_path):
    code = "def control(obs, t):\n    raise RuntimeError(\"ta\" + \"sk \" + \"sk-\" + \"CANARY99999999\")\n"
    bodies = []

    def tr(u, h, b, t):
        bodies.append(b.decode())
        return _http(code)()

    run = solve(get_task("cartpole_balance"), HttpLlmAgent("anthropic", "m", "task", transport=tr), 2, tmp_path / "out", tmp_path / "res", render=False)
    assert "sk-CANARY99999999" not in run.attempts[0].message
    assert "sk-CANARY99999999" not in bodies[1]
    [j] = list((tmp_path / "res").glob("*.json"))
    RunResult.from_json(j.read_text())
    run = solve(get_task("cartpole_balance"), HttpLlmAgent("anthropic", "m", '"', transport=_http(GOOD)), 1, tmp_path / "o2", tmp_path / "r2", render=False)
    json.loads((tmp_path / "o2/attempt_1/eval/report.json").read_text())
    assert run.attempts[0].replay["status"] != "unreadable"


def test_61_backslash_secret_report(tmp_path):
    s = r"custom\secret-12345"
    code = "def control(obs, t):\n    raise RuntimeError(\"custom\\\\\" + \"secret-12345\")\n"
    solve(get_task("cartpole_balance"), HttpLlmAgent("anthropic", "m", s, transport=_http(code)), 1, tmp_path / "out", tmp_path / "res", render=False)
    assert s not in json.loads((tmp_path / "out/attempt_1/eval/report.json").read_text())["seeds"][0]["message"]


def test_62_scrub_tree_json_structural(tmp_path):
    f = tmp_path / "r.json"
    f.write_text(json.dumps({"m": 'a"b secret"x', "n": [1, 2.5, None]}))
    scrub_tree(tmp_path, ('"',))
    d = json.loads(f.read_text())
    assert '"' not in d["m"] and d["n"] == [1, 2.5, None]
    g = tmp_path / "bad.json"
    g.write_text("not json secret-abcdefgh")
    scrub_tree(tmp_path, ("secret-abcdefgh",))
    assert "secret-abcdefgh" not in g.read_text()

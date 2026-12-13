import os
from robocoder.agents.base import AgentCallResult
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.redact import scrub_tree


def test_scrub_binary_readonly_symlink(tmp_path):
    secret = "sk-ant-api03-LEAKME1234567890"
    ext = tmp_path / "ext.txt"; ext.write_text(secret)

    class A:
        name, model, secrets = "a", "m", (secret,)
        def write_controller(self, wd, prompt):
            (wd / "controller.py").write_text("def control(obs,t):\n return [0.0]\n")
            (wd / "agent.log").write_text("ok")
            (wd / "latin1.txt").write_bytes(b"\xff " + secret.encode())
            ro = wd / "ro.txt"; ro.write_text(secret); os.chmod(ro, 0o444)
            (wd / "sym.txt").symlink_to(ext)
            return AgentCallResult(True, 0.0, wd / "agent.log")

    solve(get_task("cartpole_balance"), A(), 1, tmp_path / "out", render=False)
    for p in (tmp_path / "out").rglob("*"):
        if p.is_file():
            assert secret.encode() not in p.read_bytes(), p
    assert not (tmp_path / "out/attempt_1/sym.txt").is_symlink()

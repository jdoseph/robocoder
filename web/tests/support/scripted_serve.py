"""Test-only: `robocoder serve` with a scripted LLM transport, so Playwright can drive POST /api/runs, SSE and Stop.

Usage: python scripted_serve.py <mode>   (mode: solve = bad controller then the reference one; slow = never solves,
and with the model claude-test-held attempt 1 lasts until Stop;
badkey, badmodel = the provider refuses every call the way api.anthropic.com does;
thinking = the model thinks until the token limit and writes no text; html = a long reply with HTML in it;
nojail, nojail-mac = no sandbox can start for a CLI agent, on Linux without bubblewrap or on a Mac; noagy = a sandbox, but no agy)
Prints the served URL on one line. Each fake provider call takes DELAY seconds.
"""
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from robocoder import sandbox  # noqa: E402
from robocoder.agents import base  # noqa: E402
from robocoder.serve import make_server  # noqa: E402
from tests.fake_llm import BAD, REF, FakeTransport  # noqa: E402

DELAY = 1.2


class Slow(FakeTransport):
    def __call__(self, url, headers, body, timeout):
        time.sleep(DELAY)
        if json.loads(body)["model"] == "claude-test-held":  # still writing attempt 1 until the run is stopped
            server.manager.active.cancel.wait(120)
        return super().__call__(url, headers, body, timeout)


def refuse(url, headers, body, timeout):
    status, kind, message = ((401, "authentication_error", "invalid x-api-key") if mode == "badkey"
                             else (404, "not_found_error", f"model: {json.loads(body)['model']}"))
    return status, json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()


def answer(url, headers, body, timeout):
    asked = json.loads(body)
    text = '<img src=x onerror="window.pwned=1">\n' + "Why it should work.\n" * 60 + f"```python\n{BAD}```"
    content, stop = (([{"type": "thinking", "thinking": "", "signature": "x"}], "max_tokens") if mode == "thinking"
                     else ([{"type": "text", "text": text}], "end_turn"))
    used = asked["max_tokens"] if mode == "thinking" else 340
    return 200, json.dumps({"model": asked["model"], "content": content, "stop_reason": stop,
                            "usage": {"input_tokens": 1200, "output_tokens": used}}).encode()


mode = sys.argv[1] if len(sys.argv) > 1 else "solve"
if mode in ("nojail", "nojail-mac"):
    sandbox.bwrap_available = lambda: False
    sandbox.shutil = SimpleNamespace(**{**vars(sandbox.shutil), "which": lambda name: None})
    sandbox.sys = SimpleNamespace(platform="darwin" if mode == "nojail-mac" else "linux", executable=sys.executable, base_prefix=sys.base_prefix)
    if hasattr(sandbox, "seatbelt_available"):
        sandbox.seatbelt_available = lambda: False
elif mode == "noagy":
    sandbox.bwrap_available = lambda: True

    def missing(cmd0, workdir):
        raise FileNotFoundError(cmd0)
    base._resolve_command = missing
transport = refuse if mode in ("badkey", "badmodel") else answer if mode in ("thinking", "html") else Slow(codes=(BAD, REF) if mode == "solve" else (BAD,))
server = make_server(root=REPO, port=0, transport=transport)
print(f"http://127.0.0.1:{server.server_address[1]}", flush=True)
try:
    server.serve_forever(poll_interval=0.05)
finally:
    server.server_close()

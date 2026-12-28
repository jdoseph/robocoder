"""Test-only: `robocoder serve` with a scripted LLM transport, so Playwright can drive POST /api/runs, SSE and Stop.

Usage: python scripted_serve.py <mode>   (mode: solve = bad controller then the reference one; slow = never solves;
badkey, badmodel = the provider refuses every call the way api.anthropic.com does)
Prints the served URL on one line. Each fake provider call takes DELAY seconds.
"""
import json
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from robocoder.serve import make_server  # noqa: E402
from tests.fake_llm import BAD, REF, FakeTransport  # noqa: E402

DELAY = 1.2


class Slow(FakeTransport):
    def __call__(self, url, headers, body, timeout):
        time.sleep(DELAY)
        return super().__call__(url, headers, body, timeout)


def refuse(url, headers, body, timeout):
    status, kind, message = ((401, "authentication_error", "invalid x-api-key") if mode == "badkey"
                             else (404, "not_found_error", f"model: {json.loads(body)['model']}"))
    return status, json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()


mode = sys.argv[1] if len(sys.argv) > 1 else "solve"
transport = refuse if mode in ("badkey", "badmodel") else Slow(codes=(BAD, REF) if mode == "solve" else (BAD,))
server = make_server(root=REPO, port=0, transport=transport)
print(f"http://127.0.0.1:{server.server_address[1]}", flush=True)
try:
    server.serve_forever(poll_interval=0.05)
finally:
    server.server_close()

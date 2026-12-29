"""Fake LLM transport for tests only (never imported by robocoder/): replies like the Anthropic API with a controller."""
from __future__ import annotations

import json
import threading
from pathlib import Path

REF = (Path(__file__).resolve().parent.parent / "robocoder/tasks/cartpole_balance/reference_controller.py").read_text()
BAD = "def control(obs, t):\n    return [0.0]\n"


def reply(code: str, in_tok: int = 10, out_tok: int = 20) -> tuple[int, bytes]:
    body = {"content": [{"type": "text", "text": f"```python\n{code}```"}], "usage": {"input_tokens": in_tok, "output_tokens": out_tok}}
    return 200, json.dumps(body).encode()


class FakeTransport:
    """codes: controller per call (last repeats). gate: if set, each call waits for it (lets tests cancel mid-run).
    mode 'echo_error' / 'echo_auth': HTTP 401 whose body echoes the x-api-key / Authorization header, as a misbehaving provider might."""

    def __init__(self, codes=(REF,), gate: threading.Event | None = None, mode: str = "ok") -> None:
        self.codes, self.gate, self.mode = list(codes), gate, mode
        self.calls = 0
        self.started = threading.Event()
        self.seen_headers: list[dict] = []

    def __call__(self, url: str, headers: dict, body: bytes, timeout: float):
        self.seen_headers.append(dict(headers))
        i = min(self.calls, len(self.codes) - 1)
        self.calls += 1
        self.started.set()
        if self.gate is not None:
            self.gate.wait(30)
        if self.mode == "echo_error":
            return 401, json.dumps({"error": f"bad key {headers.get('x-api-key')}"}).encode()
        if self.mode == "echo_auth":
            return 401, json.dumps({"error": f"bad key {headers.get('Authorization')}"}).encode()
        if self.mode == "raise":
            raise RuntimeError(f"boom with {headers.get('x-api-key')}")
        return reply(self.codes[i])

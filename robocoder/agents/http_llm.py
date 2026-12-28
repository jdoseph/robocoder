"""Zero-tool agent: sends TASK.md + FEEDBACK.md (+ previous controller) to an LLM over HTTPS and writes the reply's code block.

The API key is a constructor argument, kept on the instance only: never read from or written to os.environ, never put in a
URL, never logged. Only the fixed provider endpoints below are reachable (no base_url parameter)."""
from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from robocoder.agents.base import AgentCallResult, AgentFailure
from robocoder.redact import redact

# provider -> (url, auth style)
ENDPOINTS = {
    "anthropic": "https://api.anthropic.com/v1/messages",
    "openai": "https://api.openai.com/v1/chat/completions",
}
ALLOWED_HOSTS = ("api.anthropic.com", "api.openai.com")
Transport = Callable[[str, dict, bytes, float], "tuple[int, bytes]"]

SYSTEM = (
    "You write a robot controller as a single Python file. Reply with the complete controller.py in one fenced "
    "```python code block and nothing the harness needs outside it."
)
_FENCE = re.compile(r"```[ \t]*([A-Za-z0-9_+-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)


def check_url(url: str) -> None:
    """Raises ValueError unless url is https on an allowlisted provider host (default port, no userinfo)."""
    parts = urlsplit(url)
    if "@" in parts.netloc or parts.netloc.endswith(":") or parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS or parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError(f"URL not allowed: host must be one of {', '.join(ALLOWED_HOSTS)} over https")


def extract_controller(reply: str) -> str | None:
    """Code of the last fenced block that defines control(); else of the last python/untagged block; None without a closed fence."""
    blocks = [(lang.lower(), body) for lang, body in _FENCE.findall(reply)]
    for _, body in reversed(blocks):
        if "def control" in body:
            return body
    for lang, body in reversed(blocks):
        if lang in ("", "python", "py"):
            return body
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # a redirect could carry the key header to another host
        return None


def urllib_transport(url: str, headers: dict, body: bytes, timeout: float) -> tuple[int, bytes]:
    check_url(url)
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)  # env proxies must never see the key
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read(8_000_000)
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read(100_000)


def _is_timeout(exc: Exception) -> bool:
    return isinstance(exc, TimeoutError) or (isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError))


class HttpLlmAgent:
    jail = "none"  # no subprocess is started

    def __init__(self, provider: str, model: str, api_key: str, transport: Transport | None = None,
                 timeout: float = 120.0, max_tokens: int = 8192) -> None:
        if provider not in ENDPOINTS:
            raise ValueError(f"unknown provider {provider!r}; allowed: {', '.join(ENDPOINTS)}")
        if not api_key or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in api_key):
            raise ValueError("api_key must be a non-empty string of printable characters without whitespace")
        self.provider, self.model, self.name = provider, model, f"http-{provider}"
        self._api_key = api_key
        self._transport = transport or urllib_transport
        self._timeout, self._max_tokens = timeout, max_tokens

    @property
    def secrets(self) -> tuple[str, ...]:
        return (self._api_key,)

    def __repr__(self) -> str:
        return f"HttpLlmAgent(provider={self.provider!r}, model={self.model!r})"

    def _request(self, user: str, system: str = SYSTEM) -> tuple[str, dict, bytes]:
        url = ENDPOINTS[self.provider]
        if self.provider == "anthropic":
            headers = {"x-api-key": self._api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
            body = {"model": self.model, "max_tokens": self._max_tokens, "system": system,
                    "messages": [{"role": "user", "content": user}]}
        else:
            headers = {"Authorization": f"Bearer {self._api_key}", "content-type": "application/json"}
            body = {"model": self.model, "max_completion_tokens": self._max_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        return url, headers, json.dumps(body).encode()

    def _parse(self, data: dict) -> tuple[str, int | None, int | None]:
        usage = data.get("usage") or {}
        if self.provider == "anthropic":
            text = "".join(b.get("text", "") for b in data.get("content") or [] if isinstance(b, dict) and b.get("type") == "text")
            return text, usage.get("input_tokens"), usage.get("output_tokens")
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return text, usage.get("prompt_tokens"), usage.get("completion_tokens")

    def complete(self, system: str, user: str) -> str:
        """One plain text completion (no files). Raises RuntimeError with the key redacted on any failure."""
        try:
            url, headers, body = self._request(user, system)
            check_url(url)
            status, raw = self._transport(url, headers, body, self._timeout)
            text = raw.decode("utf-8", errors="replace")
            if status != 200:
                raise RuntimeError(f"HTTP {status}: {redact(text, self.secrets)[:300]}")  # redact first: a cut key matches nothing
            return self._parse(json.loads(text))[0]
        except Exception as exc:
            raise RuntimeError(redact(f"{type(exc).__name__}: {exc}", self.secrets)) from None

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        log_path = workdir / "agent.log"
        start = time.monotonic()

        def finish(ok: bool, log: str, **kw) -> AgentCallResult:
            log_path.write_text(redact(log, self.secrets) + "\n", encoding="utf-8")
            return AgentCallResult(ok, round(time.monotonic() - start, 2), log_path, **kw)

        def read(name: str) -> str:
            try:
                return (workdir / name).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return ""

        user = (f"{prompt}\n\n=== TASK.md ===\n{read('TASK.md')}\n\n=== FEEDBACK.md ===\n{read('FEEDBACK.md')}\n\n"
                f"=== current controller.py ===\n```python\n{read('controller.py')}```\n")
        try:
            url, headers, body = self._request(user)
            check_url(url)
            status, raw = self._transport(url, headers, body, self._timeout)
        except Exception as exc:
            problem = "timeout" if _is_timeout(exc) else "network" if isinstance(exc, (OSError, http.client.HTTPException)) else None
            return finish(False, f"http_llm: request failed: {type(exc).__name__}: {exc}", failure=AgentFailure(problem, limit_s=self._timeout))
        text = raw.decode("utf-8", errors="replace")
        if status != 200:
            return finish(False, f"http_llm: HTTP {status}: {redact(text, self.secrets)[:1000]}", failure=AgentFailure(http_status=status))
        try:
            data = json.loads(text)
            reply, tin, tout = self._parse(data)
        except (ValueError, AttributeError, IndexError, TypeError) as exc:
            return finish(False, f"http_llm: unparseable response ({type(exc).__name__}): {redact(text, self.secrets)[:500]}",
                          failure=AgentFailure("bad_reply"))
        usage = dict(input_tokens=tin if isinstance(tin, int) and not isinstance(tin, bool) else None,
                     output_tokens=tout if isinstance(tout, int) and not isinstance(tout, bool) else None,
                     reported_model=redact(data["model"], self.secrets) if isinstance(data.get("model"), str) else None)
        code = extract_controller(reply)
        if code is None:
            return finish(False, f"http_llm: reply had no closed fenced code block with controller.py; reply was:\n{redact(reply, self.secrets)[:2000]}",
                          failure=AgentFailure("bad_reply"), **usage)
        (workdir / "controller.py").write_text(redact(code, self.secrets), encoding="utf-8")
        return finish(True, f"http_llm: wrote controller.py ({len(code)} chars)\n{reply}", **usage)

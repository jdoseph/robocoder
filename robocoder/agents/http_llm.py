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
from urllib.parse import quote, urlsplit

from robocoder.agents.base import LIMIT_STOPS, REFUSED_STOPS, AgentCallResult, AgentFailure, ModelReply
from robocoder.redact import redact

# provider -> URL; for google the model id and the method name go behind it
ENDPOINTS = {
    "anthropic": "https://api.anthropic.com/v1/messages",
    "openai": "https://api.openai.com/v1/chat/completions",
    "google": "https://generativelanguage.googleapis.com/v1beta/models/",
    "xai": "https://api.grok.com/v1/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
}
ALLOWED_HOSTS = ("api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com", "api.grok.com", "api.mistral.ai",
                 "api.deepseek.com", "api.groq.com", "openrouter.ai")
# Chat Completions providers whose token limit is still "max_tokens"; the others deprecated it for "max_completion_tokens".
_MAX_TOKENS = ("mistral", "deepseek", "openrouter")  # openrouter documents both, but not every model there takes the new one
Transport = Callable[[str, dict, bytes, float], "tuple[int, bytes]"]

SYSTEM = (
    "You write a robot controller as a single Python file. Reply with the complete controller.py in one fenced "
    "```python code block and nothing the harness needs outside it."
)
# A label can go on (```python title="controller.py"), but only at the start of a line: in prose, "```x``` is ok" opens no block.
_FENCE = re.compile(r"```([ \t]*[A-Za-z0-9_+-]*[ \t]*\r?|(?<=^```)[^\n`]*)\n(.*?)```", re.DOTALL | re.MULTILINE)
_LABEL_END = re.compile(r"[\s:,{]")
MAX_TOKENS = 16000  # the model's thinking counts too: at 8192, claude-haiku-5-5 could think until the limit and write nothing
TIMEOUT_S = 300.0  # time to write that many tokens


def check_url(url: str) -> None:
    """Raises ValueError unless url is https on an allowlisted provider host (default port, no userinfo)."""
    parts = urlsplit(url)
    if "@" in parts.netloc or parts.netloc.endswith(":") or parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS or parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError(f"URL not allowed: host must be one of {', '.join(ALLOWED_HOSTS)} over https")


def extract_controller(reply: str) -> str | None:
    """Code of the last fenced block that defines control(); else of the last python/untagged block; None without a closed fence."""
    blocks = [(_LABEL_END.split(label.strip().lower())[0], body) for label, body in _FENCE.findall(reply)]
    for _, body in reversed(blocks):
        if "def control" in body:
            return body
    for lang, body in reversed(blocks):
        if lang in ("", "python", "python3", "py") or lang.endswith("controller.py"):
            return body
    return None


def why_no_controller(reply: str, stop: str | None, limit: int, other: list[str], thought: bool) -> str:
    """Why a reply holds no controller.py. `other`: the types of its blocks that are not text; `thought`: it spent tokens on thinking."""
    empty, cut = not reply.strip(), (stop or "").lower() in LIMIT_STOPS
    is_open = "```" in _FENCE.sub("", reply)
    if (stop or "").lower() in REFUSED_STOPS:
        why = "the model declined to answer"
    elif cut and empty:
        why = f"the model used its whole {limit}-token limit on thinking and wrote no text" if thought else f"the reply hit the {limit}-token limit before it wrote any text"
    elif cut:
        why = f"the reply hit the {limit}-token limit before " + ("the code block closed" if is_open else "it wrote the code")
    elif empty:
        why = f"the reply had no text, only {', '.join(other)}" if other else "the reply was empty"
    elif is_open:
        why = "the reply opened a code block but never closed it"
    else:
        why = "none of the code blocks in the reply is Python" if _FENCE.search(reply) else "the reply had no fenced code block"
    return why + (f" (stop reason: {stop})" if stop else "")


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
                 timeout: float = TIMEOUT_S, max_tokens: int = MAX_TOKENS) -> None:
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
        elif self.provider == "google":  # its own API: the OpenAI-compatible one documents no token limit
            url += quote(self.model, safe="") + ":generateContent"
            headers = {"x-goog-api-key": self._api_key, "content-type": "application/json"}
            body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": user}]}],
                    "generationConfig": {"maxOutputTokens": self._max_tokens}}
        else:
            headers = {"Authorization": f"Bearer {self._api_key}", "content-type": "application/json"}
            body = {"model": self.model, "max_tokens" if self.provider in _MAX_TOKENS else "max_completion_tokens": self._max_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        return url, headers, json.dumps(body).encode()

    def _parse(self, data: dict) -> tuple[str, int | None, int | None]:
        usage = data.get("usage") or {}
        if self.provider == "anthropic":
            text = "".join(b.get("text", "") for b in data.get("content") or [] if isinstance(b, dict) and b.get("type") == "text")
            return text, usage.get("input_tokens"), usage.get("output_tokens")
        if self.provider == "google":
            usage = data.get("usageMetadata") or {}
            parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            counts = [n for n in (usage.get("candidatesTokenCount"), usage.get("thoughtsTokenCount")) if type(n) is int]
            return text, usage.get("promptTokenCount"), sum(counts) if counts else None  # thinking is billed as output
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        if isinstance(text, list):  # mistral: chunks, the thinking of a reasoning model among them
            text = "".join(c.get("text", "") for c in text if c.get("type") == "text")
        if not isinstance(text, str):
            raise TypeError("the content is not text")
        return text, usage.get("prompt_tokens"), usage.get("completion_tokens")

    def _stop(self, data: dict) -> tuple[str | None, list[str], bool]:
        """(stop reason, types of the blocks that are not text, the model spent tokens on thinking)"""
        if self.provider == "anthropic":
            stop = data.get("stop_reason")
            types = [str(b.get("type")) for b in data.get("content") or [] if isinstance(b, dict)]
            other = list(dict.fromkeys(t for t in types if t != "text"))
            thought = any("thinking" in t for t in other)
        elif self.provider == "google":
            stop = (data.get("candidates") or [{}])[0].get("finishReason") or (data.get("promptFeedback") or {}).get("blockReason")
            other, thought = [], bool((data.get("usageMetadata") or {}).get("thoughtsTokenCount"))
        else:
            choice = (data.get("choices") or [{}])[0]
            stop, other = choice.get("finish_reason"), ["tool_calls"] if (choice.get("message") or {}).get("tool_calls") else []
            details = (data.get("usage") or {}).get("completion_tokens_details")
            thought = bool(isinstance(details, dict) and details.get("reasoning_tokens"))
        return stop if isinstance(stop, str) else None, other, thought

    def _send(self, url: str, headers: dict, body: bytes) -> tuple[int, bytes]:
        check_url(url)
        status, raw = self._transport(url, headers, body, self._timeout)
        if status == 200 and self.provider == "openrouter":  # an error after the model started comes as a 200 with the real code inside
            try:
                data = json.loads(raw)
                error = data.get("error") or (data.get("choices") or [{}])[0].get("error")
            except (ValueError, AttributeError, LookupError, TypeError, RecursionError):
                return status, raw  # the caller says that it is unreadable
            if error:
                code = error.get("code") if isinstance(error, dict) else None
                return (code if type(code) is int and 400 <= code <= 599 else 502), raw
        return status, raw

    def complete(self, system: str, user: str) -> str:
        """One plain text completion (no files). Raises RuntimeError with the key redacted on any failure, an empty or cut reply included."""
        try:
            url, headers, body = self._request(user, system)
            status, raw = self._send(url, headers, body)
            text = raw.decode("utf-8", errors="replace")
            if status != 200:
                raise RuntimeError(f"HTTP {status}: {redact(text, self.secrets)[:300]}")  # redact first: a cut key matches nothing
            data = json.loads(text)
            reply = self._parse(data)[0]
            stop, other, thought = self._stop(data)
        except Exception as exc:
            raise RuntimeError(redact(f"{type(exc).__name__}: {exc}", self.secrets)) from None
        if not reply.strip():
            why = why_no_controller(reply, stop, self._max_tokens, other, thought)
            raise RuntimeError(redact(f"{self.name} gave no text reply: {why}", self.secrets))
        if (stop or "").lower() in LIMIT_STOPS:
            raise RuntimeError(f"{self.name} gave no complete reply: it was cut at the {self._max_tokens}-token limit (stop reason: {stop})")
        return reply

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
            status, raw = self._send(url, headers, body)
        except Exception as exc:
            problem = "timeout" if _is_timeout(exc) else "network" if isinstance(exc, (OSError, http.client.HTTPException)) else None
            return finish(False, f"http_llm: request failed: {type(exc).__name__}: {exc}", failure=AgentFailure(problem, limit_s=self._timeout))
        text = raw.decode("utf-8", errors="replace")
        if status != 200:
            return finish(False, f"http_llm: HTTP {status}: {redact(text, self.secrets)[:1000]}", failure=AgentFailure(http_status=status))
        try:
            data = json.loads(text)
            reply, tin, tout = self._parse(data)
            stop, other, thought = self._stop(data)
            reply = reply.encode("utf-8", errors="replace").decode()  # a lone surrogate is valid JSON but cannot be written to a file
            served = data.get("modelVersion" if self.provider == "google" else "model")
        except (ValueError, AttributeError, LookupError, TypeError, RecursionError) as exc:
            return finish(False, f"http_llm: unparseable response ({type(exc).__name__}): {redact(text, self.secrets)[:500]}",
                          failure=AgentFailure("bad_reply"), reply=ModelReply(text, problem="the provider's answer could not be read"))
        usage = dict(input_tokens=tin if isinstance(tin, int) and not isinstance(tin, bool) else None,
                     output_tokens=tout if isinstance(tout, int) and not isinstance(tout, bool) else None,
                     reported_model=redact(served, self.secrets) if isinstance(served, str) else None)
        code = extract_controller(reply)
        cut = (stop or "").lower() in LIMIT_STOPS
        if code is None or (cut and "def control" not in code):  # cut short: a block before the cut is not the controller
            why = why_no_controller(reply, stop, self._max_tokens, other, thought)
            shown = f"; reply was:\n{redact(reply, self.secrets)[:2000]}" if reply.strip() else ""
            return finish(False, f"http_llm: no controller.py: {why}{shown}",
                          failure=AgentFailure("token_limit", token_limit=self._max_tokens) if cut else AgentFailure("bad_reply"),
                          reply=ModelReply(reply, stop, self._max_tokens, why), **usage)
        (workdir / "controller.py").write_text(redact(code, self.secrets), encoding="utf-8")
        return finish(True, f"http_llm: wrote controller.py ({len(code)} chars)\n{reply}", reply=ModelReply(reply, stop, self._max_tokens), **usage)

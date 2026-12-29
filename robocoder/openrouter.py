"""Connect OpenRouter: OAuth PKCE from the local web app, the key it gives us, and OpenRouter's public models list.

The flow is https://openrouter.ai/docs/guides/overview/auth/oauth (read 2026-12-29): the browser goes to AUTH_URL with a
callback on this server, OpenRouter sends it back with a code, and the server exchanges that code for a key at KEYS_URL.
The browser never gets the code verifier or the key. The verifier is in memory only. The key is stored in two halves, a random
one in the OS keychain (robocoder/keychain.py) and the key XOR that one in a file of the user's config directory, mode 0600. On a
computer without a keychain the file has the whole key. It is read again for every run, and is not in results/, in a log or in a reply.
Why two halves: a jailed coding CLI can read the keychain in which its own login is, but no jail lets it read the file (issue #150).
Models: https://openrouter.ai/docs/api/api-reference/models/get-models. That request has no key in it."""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import secrets
import stat
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlencode

from robocoder import keychain
from robocoder.agents.http_llm import Transport, _NoRedirect, check_url, urllib_transport
from robocoder.agents.models import MODELS
from robocoder.runs import MODEL_RE

AUTH_URL = "https://openrouter.ai/auth"
KEYS_URL = "https://openrouter.ai/api/v1/auth/keys"
MODELS_URL = "https://openrouter.ai/api/v1/models"
CALLBACK_PATH = "/api/openrouter/callback"
CHAT_PATH = "/api/v1/chat/completions"  # what HttpLlmAgent uses; a model without it (batch only) cannot run here
PENDING_S = 600.0  # an authorization code expires after 10 minutes
MAX_PENDING = 8
MAX_KEY_LEN = 4096
EXCHANGE_TIMEOUT_S = 30.0
MODELS_TTL_S = 3600.0
MODELS_RETRY_S = 60.0
MODELS_TIMEOUT_S = 8.0
MAX_MODELS_BYTES = 8_000_000
# Shown first, in this order; the other makers follow by name.
MAKERS = {"anthropic": "Anthropic (Claude)", "openai": "OpenAI (GPT)", "google": "Google (Gemini)", "x-ai": "xAI (Grok)", "deepseek": "DeepSeek"}


# ---- the key: in two halves, or in a file

_lock = threading.Lock()  # one change of the stored key at a time
Chain = keychain.MacKeychain | keychain.SecretService


@contextmanager
def _locked() -> Iterator[None]:
    """One user of the halves at a time, also among several robocoder programs: new halves are written one after the other."""
    with _lock:
        fd = -1
        try:
            with suppress(OSError):  # what needs the directory fails by itself later
                key_path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd = os.open(key_path().parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fd >= 0:
                os.close(fd)


def key_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", "")
    return (Path(base) if os.path.isabs(base) else Path.home() / ".config") / "robocoder" / "openrouter.json"


def _key_ok(key: object) -> bool:
    return isinstance(key, str) and 0 < len(key) <= MAX_KEY_LEN and all(33 <= ord(c) <= 126 for c in key)


def load_key() -> str:
    """The stored key, or "". The system may ask the user to unlock the keychain first."""
    with _locked():
        key, half = _read_file()
        if key:  # a whole key in the file is newer than the keychain, or could not be moved
            return key
        chain = keychain.find()
        try:
            key = (_joined(chain, half) or chain.get(keychain.WHOLE)) if chain else None
        except keychain.KeychainError:
            key = None
        return key if _key_ok(key) else ""


def kept_in() -> str | None:
    """Where a key is: "macos_keychain" or "secret_service" (with the other half in the file), "file" or None. For every page
    load: it reads nothing from a keychain, so the user is not asked to unlock it, and it does not wait for a run that asks."""
    key, half = _read_file()
    if key:
        return "file"
    chain = keychain.find()
    try:
        return chain.kept_in if chain and chain.has(keychain.HALF if half else keychain.WHOLE) else None
    except keychain.KeychainError:
        return None


def move_file() -> None:
    """Splits a key that an older version, or a time without a keychain, left whole in the file or the keychain. If that fails, it
    stays in use where it is."""
    with _locked():
        chain = keychain.find()
        if not chain:
            return
        with suppress(OSError):  # the next server start or CLI agent tries again
            (key, half), old = _read_file(), chain.has(keychain.WHOLE)
            if not key and old and not _joined(chain, half):
                key = chain.get(keychain.WHOLE) or ""
            if _key_ok(key):
                _split(chain, key)
            if old:
                chain.delete(keychain.WHOLE)


def whole_key_in_keychain() -> bool:
    """Whether a CLI agent that can reach the keychain would find the whole key there. Moves it first, if it can.
    With ROBOCODER_KEYCHAIN=off it only looks."""
    chain = keychain.find(even_if_off=True)
    try:
        if not chain or not chain.has(keychain.WHOLE):
            return False
        move_file()
        return chain.has(keychain.WHOLE)
    except keychain.KeychainError:
        return True


def save_key(key: str) -> None:
    """Raises OSError if the key cannot be saved. A keychain that refuses does not get a plain file instead."""
    with _locked():
        chain = keychain.find()
        if chain:
            _split(chain, key)
            with suppress(keychain.KeychainError):  # the new key is saved; whole_key_in_keychain() tries again
                chain.delete(keychain.WHOLE)
        else:
            _write_file({"key": key})


def delete_key() -> None:
    with _locked():
        chain = keychain.find()
        steps: list[Callable[[], None]] = [_delete_file]
        if chain:
            steps += [lambda: chain.delete(keychain.WHOLE), lambda: chain.delete(keychain.HALF)]
        failed = None
        for step in steps:  # all of them, also when one fails
            try:
                step()
            except OSError as exc:
                failed = exc
        if failed:
            raise failed


def _split(chain: Chain, key: str) -> None:
    """A one-time pad: each half alone is random and says nothing about the key but its length."""
    pad = secrets.token_bytes(len(key))
    text = base64.b64encode(pad).decode()
    before = chain.get(keychain.HALF)
    try:
        chain.set(keychain.HALF, text)
        if chain.get(keychain.HALF) != text:  # the exit status of `security -i` alone does not prove it
            raise keychain.KeychainError("the keychain did not keep the key")
        _write_file({"half": base64.b64encode(bytes(a ^ b for a, b in zip(pad, key.encode("ascii"), strict=True))).decode()})
    except OSError:
        if before:  # it fits the half that is still in the file
            with suppress(keychain.KeychainError):
                chain.set(keychain.HALF, before)
        raise


def _joined(chain: Chain, half: str) -> str:
    """The key from the half in the file and the one in the keychain, or "" if they do not fit."""
    other = chain.get(keychain.HALF) if half else None
    if not other:
        return ""
    try:
        a, b = (base64.b64decode(x, validate=True) for x in (half, other))
        key = bytes(x ^ y for x, y in zip(a, b, strict=True)).decode("ascii")
    except ValueError:
        return ""
    return key if _key_ok(key) else ""


def _read_file() -> tuple[str, str]:
    """(whole key, half) of the file; one of them or both are "". A symlink, or a file that is not ours or that others can read, does not count."""
    try:
        fd = os.open(key_path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return "", ""
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            return "", ""
        try:
            data = json.loads(fh.read(2 * MAX_KEY_LEN))
        except (OSError, ValueError, RecursionError):
            return "", ""
    key, half = (data.get("key"), data.get("half")) if isinstance(data, dict) else (None, None)
    return key if _key_ok(key) else "", half if isinstance(half, str) else ""


def _write_file(data: dict[str, str]) -> None:
    path = key_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".openrouter-")  # mode 0600 from the start
    try:
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _delete_file() -> None:
    path = key_path()
    path.unlink(missing_ok=True)
    for left in path.parent.glob(".openrouter-*"):  # from a _write_file() that was killed
        left.unlink(missing_ok=True)


# ---- the models list

def _fetch_models() -> bytes:
    check_url(MODELS_URL)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    with opener.open(MODELS_URL, timeout=MODELS_TIMEOUT_S) as resp:
        return resp.read(MAX_MODELS_BYTES)


def _grouped(rows: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """[(id, name)] by the maker in front of the "/"; a name such as "OpenAI: GPT-6 Luna" gives the label and an unknown maker's name."""
    groups: dict[str, dict[str, Any]] = {}
    for model, name in rows:
        maker = model.partition("/")[0]
        before, colon, after = name.partition(": ")
        group = groups.setdefault(maker, {"maker": MAKERS.get(maker) or (before if colon else maker), "models": []})
        group["models"].append({"id": model, "label": (after if colon else name)[:120]})
    order = list(MAKERS)
    return [groups[m] for m in sorted(groups, key=lambda m: (order.index(m) if m in MAKERS else len(order), groups[m]["maker"].lower()))]


def _parse_models(raw: bytes) -> list[dict[str, Any]]:
    rows = []
    for m in json.loads(raw)["data"]:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not MODEL_RE.fullmatch(m["id"]) or "/" not in m["id"]:
            continue
        endpoints, created = m.get("endpoints"), m.get("created")
        if isinstance(endpoints, list) and CHAT_PATH not in endpoints:
            continue
        name = m["name"].strip() if isinstance(m.get("name"), str) else ""
        rows.append((-created if isinstance(created, (int, float)) else 0, m["id"], name or m["id"]))
    return _grouped([(model, name) for _, model, name in sorted(rows)])  # newest first


# ---- the flow

class OpenRouter:
    """One per server. `transport` and `fetch` are test seams."""

    def __init__(self, transport: Transport | None = None, fetch: Callable[[], bytes] | None = None) -> None:
        self._transport = transport or urllib_transport
        self.fetch = fetch or _fetch_models
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, str, float]] = {}  # state -> (code verifier, origin of the page, deadline)
        self._models_lock = threading.Lock()
        self._models: tuple[dict[str, Any], float] | None = None

    def start(self, origin: str, port: int) -> str:
        """The URL that the browser goes to. OpenRouter documents http://localhost:<any port> as a callback for local apps."""
        verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        with self._lock:
            now = time.monotonic()
            self._pending = {s: p for s, p in self._pending.items() if p[2] > now}
            while len(self._pending) >= MAX_PENDING:
                del self._pending[next(iter(self._pending))]
            self._pending[state] = (verifier, origin, now + PENDING_S)
        return AUTH_URL + "?" + urlencode({"callback_url": f"http://localhost:{port}{CALLBACK_PATH}", "code_challenge": challenge,
                                           "code_challenge_method": "S256", "state": state, "key_label": "robocoder"})

    def finish(self, query: str) -> str:
        """Handles the callback and returns where the browser goes next: an address of ours, with the outcome as one fixed word."""
        try:
            args = parse_qs(query, keep_blank_values=True, max_num_fields=10)
        except ValueError:
            args = {}
        states, codes = args.get("state", []), args.get("code", [])
        pending = None
        if len(states) == 1:
            with self._lock:
                pending = self._pending.pop(states[0], None)  # good for one try
        if pending and pending[2] <= time.monotonic():
            pending = None
        verifier, origin = pending[:2] if pending else ("", "")
        if not codes and "error" in args:  # no state comes back after a refusal
            outcome = "cancelled"
        elif not pending or len(codes) != 1 or not _key_ok(codes[0]):
            outcome = "failed"
        else:
            outcome = self._exchange(codes[0], verifier)
        return f"{origin}/web/index.html#/new?agent=openrouter&openrouter={outcome}"

    def _exchange(self, code: str, verifier: str) -> str:
        body = json.dumps({"code": code, "code_verifier": verifier, "code_challenge_method": "S256"}).encode()
        try:
            status, raw = self._transport(KEYS_URL, {"content-type": "application/json"}, body, EXCHANGE_TIMEOUT_S)
            key = json.loads(raw)["key"] if status == 200 else None
        except Exception:  # nothing is said about it: the text could have the code or the key
            return "failed"
        if not _key_ok(key):
            return "failed"
        try:
            save_key(key)
        except OSError:
            return "not_saved"
        return "connected"

    def models(self) -> dict[str, Any]:
        """`GET /api/openrouter/models`: {"live", "groups": [{"maker", "models": [{"id", "label"}]}]}, from OpenRouter or, if that fails, from models.py."""
        with self._models_lock:  # one download at a time
            if self._models and time.monotonic() < self._models[1]:
                return self._models[0]
            try:
                groups = _parse_models(self.fetch())
            except Exception:
                groups = []
            if groups:
                self._models = {"live": True, "groups": groups}, time.monotonic() + MODELS_TTL_S
            else:
                self._models = self._models[0] if self._models else static_models(), time.monotonic() + MODELS_RETRY_S
            return self._models[0]


def static_models() -> dict[str, Any]:
    return {"live": False, "groups": _grouped(list(MODELS["openrouter"]))}

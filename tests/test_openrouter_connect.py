"""Connect OpenRouter: PKCE start, loopback callback, the key file, its use in runs, and the audit that the key never gets out.

Nothing here calls openrouter.ai: the token exchange and the models list are stubs, and every key is made up."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from robocoder import openrouter
from robocoder.serve import make_server
from tests.fake_llm import FakeTransport
from tests.test_serve import post, req
from tests.test_serve_runs import sse, start_run, wait_done

KEY = "sk-or-v1-CANARY0123456789abcdefCANARY0123456789"
ODD_KEY = "plain.ORCANARY.no-known-prefix"  # only an exact match can redact this one
RUN = {"task_id": "cartpole_balance", "provider": "openrouter", "model": "anthropic/claude-test", "max_attempts": 1}


class Exchange:
    """Answers the code exchange; every other request goes to a fake model."""

    def __init__(self, answer=(200, {"key": KEY}), llm=None):
        self.answer, self.llm, self.seen = answer, llm or FakeTransport(), []

    def __call__(self, url, headers, body, timeout):
        if url != openrouter.KEYS_URL:
            return self.llm(url, headers, body, timeout)
        self.seen.append((headers, json.loads(body)))
        if isinstance(self.answer, Exception):
            raise self.answer
        status, data = self.answer
        return status, data if isinstance(data, bytes) else json.dumps(data).encode()


@pytest.fixture()
def config(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    return tmp_path / "cfg" / "robocoder" / "openrouter.json"


@pytest.fixture()
def mk(tmp_path, config):
    servers = []

    def make(transport=None, **kw):
        root = tmp_path / "root"
        (root / "web").mkdir(parents=True, exist_ok=True)
        s = make_server(root=root, port=0, transport=transport or Exchange(), render=False, **kw)
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def connect(srv, **kw):
    status, _, data = post(srv, path="/api/openrouter/connect", **kw)
    assert status == 200, data
    url = json.loads(data)["auth_url"]
    return url, {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def callback(srv, query, **kw):
    return req(srv, "GET", f"/api/openrouter/callback?{query}", **kw)


def connected(srv) -> dict:
    return json.loads(req(srv, "GET", "/api/session")[2])["openrouter"]


def test_connect_builds_the_documented_url_and_keeps_the_verifier(mk):
    t = Exchange()
    srv = mk(t)
    url, q = connect(srv)
    assert url.startswith("https://openrouter.ai/auth?")
    assert set(q) == {"callback_url", "code_challenge", "code_challenge_method", "state", "key_label"}
    assert q["callback_url"] == f"http://localhost:{srv.server_address[1]}/api/openrouter/callback"
    assert q["code_challenge_method"] == "S256" and len(q["state"]) >= 32
    assert callback(srv, f"code=abc123&state={q['state']}")[0] == 302
    (headers, body), = t.seen
    assert set(body) == {"code", "code_verifier", "code_challenge_method"} and body["code"] == "abc123"
    digest = hashlib.sha256(body["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == q["code_challenge"]
    assert body["code_verifier"] not in url and len(body["code_verifier"]) >= 43
    assert connect(srv)[1]["code_challenge"] != q["code_challenge"]  # a new one for every attempt


def test_the_key_is_saved_private_and_never_shown(mk, config, tmp_path, capfd):
    srv = mk()
    assert connected(srv) == {"available": True, "connected": False, "kept_in": None}
    _, q = connect(srv)
    status, headers, body = callback(srv, f"code=SECRETCODE&state={q['state']}", host=f"localhost:{srv.server_address[1]}")
    assert status == 302 and body == b""
    # back to the origin the user started from, without the code or the state
    assert headers["location"] == f"http://127.0.0.1:{srv.server_address[1]}/web/index.html#/new?agent=openrouter&openrouter=connected"
    assert json.loads(config.read_text())["key"] == KEY
    assert stat.S_IMODE(config.stat().st_mode) == 0o600 and stat.S_IMODE(config.parent.stat().st_mode) == 0o700
    assert os.listdir(config.parent) == ["openrouter.json"]  # no temporary file is left
    assert connected(srv) == {"available": True, "connected": True, "kept_in": "file"}
    for path in ("/api/session", "/api/agents", "/api/health", "/api/openrouter/models"):
        assert KEY.encode() not in req(srv, "GET", path)[2]
    out = capfd.readouterr()
    for secret in (KEY, "SECRETCODE", q["state"]):
        assert secret not in out.out + out.err + str(headers)
    assert not [p for p in (tmp_path / "root").rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()]


@pytest.mark.parametrize("query", ["code=abc", "code=abc&state=wrong", "code=abc&state=", "state={s}&state={s}&code=abc", "code=a&code=b&state={s}", ""])
def test_a_callback_without_our_state_exchanges_nothing(mk, config, query):
    t = Exchange()
    srv = mk(t)
    _, q = connect(srv)
    status, headers, _ = callback(srv, query.format(s=q["state"]))
    assert status == 302 and "openrouter=connected" not in headers["location"]
    assert t.seen == [] and not config.exists()


def test_a_state_works_once_and_expires(mk, config, monkeypatch):
    t = Exchange()
    srv = mk(t)
    _, q = connect(srv)
    assert "openrouter=connected" in callback(srv, f"code=a&state={q['state']}")[1]["location"]
    assert "openrouter=failed" in callback(srv, f"code=b&state={q['state']}")[1]["location"]
    _, q = connect(srv)
    now = openrouter.time.monotonic()
    monkeypatch.setattr(openrouter.time, "monotonic", lambda: now + openrouter.PENDING_S + 1)
    assert "openrouter=failed" in callback(srv, f"code=c&state={q['state']}")[1]["location"]
    assert len(t.seen) == 1


def test_a_head_request_does_not_use_up_the_state(mk, config):
    srv = mk()
    _, q = connect(srv)
    assert req(srv, "HEAD", f"/api/openrouter/callback?code=a&state={q['state']}")[0] == 405
    assert "openrouter=connected" in callback(srv, f"code=a&state={q['state']}")[1]["location"]


def test_the_user_says_no(mk, config):
    t = Exchange()
    srv = mk(t)
    _, q = connect(srv)
    for query in ("error=access_denied", f"error=access_denied&state={q['state']}"):
        assert callback(srv, query)[1]["location"].endswith("#/new?agent=openrouter&openrouter=cancelled")
    assert t.seen == [] and not config.exists()


@pytest.mark.parametrize("answer", [(403, {"error": f"bad {KEY}"}), (200, b"not json"), (200, {}), (200, {"key": 5}), (200, {"key": "a b"}),
                                    (200, {"key": ""}), (200, []), (200, {"key": "k" * 5000}), OSError(f"down {KEY}")])
def test_a_failed_exchange_saves_nothing_and_says_no_more(mk, config, answer, capfd):
    srv = mk(Exchange(answer))
    _, q = connect(srv)
    status, headers, body = callback(srv, f"code=a&state={q['state']}")
    assert status == 302 and headers["location"].endswith("openrouter=failed") and body == b""
    assert not config.exists() and KEY not in "".join(capfd.readouterr())


def test_a_key_that_cannot_be_saved_is_reported(mk, config):
    config.parent.parent.mkdir()
    config.parent.write_text("a file, not a directory")
    srv = mk()
    _, q = connect(srv)
    assert callback(srv, f"code=a&state={q['state']}")[1]["location"].endswith("openrouter=not_saved")


def test_disconnect_deletes_the_file(mk, config):
    openrouter.save_key(KEY)
    srv = mk()
    assert connected(srv)["connected"] is True
    for _ in range(2):  # again: already gone is fine
        status, _, data = post(srv, path="/api/openrouter/disconnect")
        assert (status, json.loads(data)) == (200, {"connected": False})
        assert not config.exists() and connected(srv)["connected"] is False
    assert start_run(srv, body=RUN, key=None)[0] == 400


@pytest.mark.parametrize("path", ["/api/openrouter/connect", "/api/openrouter/disconnect"])
def test_connect_and_disconnect_have_the_post_guards(mk, config, path):
    openrouter.save_key(KEY)
    srv = mk()
    assert post(srv, path=path, csrf="wrong")[0] == 403
    assert post(srv, path=path, origin="http://evil.test")[0] == 403
    assert post(srv, path=path, origin=None)[0] == 403
    assert post(srv, path=path, host="evil.test")[0] == 403
    assert post(srv, path=path, body=b'{"callback_url": "https://evil.test"}')[0] == 400
    assert req(srv, "GET", path)[0] == 404
    assert config.exists()
    assert callback(srv, "code=a&state=b", host="evil.test")[0] == 403


def test_non_loopback_servers_refuse_and_never_use_the_key(mk, config):
    openrouter.save_key(KEY)
    t = Exchange()
    srv = mk(t, allow_non_loopback=True)
    assert connected(srv) == {"available": False, "connected": False, "kept_in": None}
    for path in ("/api/openrouter/connect", "/api/openrouter/disconnect"):
        assert post(srv, path=path)[0] == 403
    assert callback(srv, "code=a&state=b")[0] == 403
    assert start_run(srv, body=RUN, key=None)[0] == 400
    assert json.loads(req(srv, "GET", "/api/openrouter/models")[2])["live"] is False
    assert t.seen == [] and t.llm.calls == 0 and config.exists()


@pytest.mark.parametrize("key", [KEY, ODD_KEY])
def test_a_run_uses_the_stored_key_and_it_never_leaves(mk, config, tmp_path, key, capfd):
    openrouter.save_key(key)
    llm = FakeTransport(mode="echo_auth")
    srv = mk(Exchange(llm=llm))
    status, d = start_run(srv, body=RUN, key=None)
    assert status == 202
    events = sse(srv, d["run_id"])
    wait_done(srv, d["run_id"])
    assert llm.seen_headers[0]["Authorization"] == f"Bearer {key}"
    assert key not in json.dumps(events) and key.encode() not in req(srv, "GET", f"/api/runs/{d['run_id']}")[2]
    assert not [p for p in (tmp_path / "root").rglob("*") if p.is_file() and key.encode() in p.read_bytes()]
    assert key not in "".join(capfd.readouterr())


def test_a_typed_key_wins_and_other_providers_never_get_the_stored_one(mk, config, monkeypatch):
    openrouter.save_key(KEY)
    llm = FakeTransport()
    srv = mk(Exchange(llm=llm))
    status, d = start_run(srv, body=RUN, key="sk-typed-0123456789")
    wait_done(srv, d["run_id"])
    assert status == 202 and llm.seen_headers[0]["Authorization"] == "Bearer sk-typed-0123456789"
    assert start_run(srv, body={**RUN, "provider": "openai"}, key=None)[0] == 400


def test_a_key_file_that_others_can_read_or_a_symlink_is_not_used(config, tmp_path):
    openrouter.save_key(KEY)
    assert openrouter.load_key() == KEY
    config.chmod(0o644)
    assert openrouter.load_key() == ""
    openrouter.save_key(KEY)  # a new file, private again
    assert openrouter.load_key() == KEY
    config.rename(tmp_path / "elsewhere.json")
    config.symlink_to(tmp_path / "elsewhere.json")
    assert openrouter.load_key() == ""
    config.unlink()
    config.write_text('{"key": "a b"}')
    config.chmod(0o600)
    assert openrouter.load_key() == ""


def listing(*rows):
    return json.dumps({"data": [{"id": i, "name": n, "created": c, **({"endpoints": e} if e else {})} for i, n, c, e in rows]}).encode()


CHAT, BATCH = ["/api/v1/chat/completions", "/api/v1/responses"], ["/api/v1/batches"]


def test_models_are_grouped_by_maker_and_cached(mk, monkeypatch):
    srv = mk()
    calls = []

    def fetch():
        calls.append(1)
        return listing(("zeta/z-1", "Zeta: Z 1", 9, CHAT), ("deepseek/d", "DeepSeek: D", 1, CHAT), ("x-ai/grok", "SpaceXAI: Grok", 1, CHAT),
                       ("google/gem", "Google: Gem", 1, CHAT), ("openai/old", "OpenAI: Old", 1, None), ("openai/new", "OpenAI: New", 5, CHAT),
                       ("anthropic/c", "Anthropic: C", 1, CHAT), ("anthropic/c:batch", "Anthropic: C (batch)", 1, BATCH),
                       ("~openai/latest", "Latest", 1, CHAT), ("bad id", "x", 1, CHAT), ("a/" + "m" * 70, "long", 1, CHAT))
    srv.openrouter.fetch = fetch
    data = json.loads(req(srv, "GET", "/api/openrouter/models")[2])
    assert data["live"] is True
    assert [g["maker"] for g in data["groups"]] == ["Anthropic (Claude)", "OpenAI (GPT)", "Google (Gemini)", "xAI (Grok)", "DeepSeek", "Zeta"]
    assert data["groups"][1]["models"] == [{"id": "openai/new", "label": "New"}, {"id": "openai/old", "label": "Old"}]
    assert [m["id"] for m in data["groups"][0]["models"]] == ["anthropic/c"]  # a run cannot use a batch-only model
    assert json.loads(req(srv, "GET", "/api/openrouter/models")[2]) == data and len(calls) == 1
    now = openrouter.time.monotonic()
    monkeypatch.setattr(openrouter.time, "monotonic", lambda: now + openrouter.MODELS_TTL_S + 1)

    def down():
        raise OSError("down")
    srv.openrouter.fetch = down
    assert json.loads(req(srv, "GET", "/api/openrouter/models")[2]) == data  # the last good list, not the short one


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"data": 5}', b'{"data": [5, {"id": 5}]}', b'{"data": []}', None])
def test_models_fall_back_to_the_static_list(mk, raw):
    from robocoder.agents.models import MODELS
    srv = mk()
    calls = []

    def fetch():
        calls.append(1)
        if raw is None:
            raise OSError("down")
        return raw
    srv.openrouter.fetch = fetch
    for _ in range(2):
        data = json.loads(req(srv, "GET", "/api/openrouter/models")[2])
        assert data["live"] is False
        assert {m["id"] for g in data["groups"] for m in g["models"]} == {i for i, _ in MODELS["openrouter"]}
    assert len(calls) == 1  # a failure is remembered for a short time too


def test_every_url_is_on_the_allowlist():
    from robocoder.agents.http_llm import check_url
    for url in (openrouter.AUTH_URL, openrouter.KEYS_URL, openrouter.MODELS_URL):
        check_url(url)


def test_disconnect_also_deletes_what_a_killed_save_left(config):
    openrouter.save_key(KEY)
    (config.parent / ".openrouter-abc123").write_text(KEY)
    openrouter.delete_key()
    assert os.listdir(config.parent) == []

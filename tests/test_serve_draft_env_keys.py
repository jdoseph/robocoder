"""`POST /api/spec/draft` under `robocoder serve --use-env-keys`: when the server's key drafts, and that it never gets out."""
from __future__ import annotations

import json
import threading

import pytest

from robocoder.serve import make_server
from tests.test_serve import post, req
from tests.test_serve_env_keys import KEY, OTHER, cli_serve  # noqa: F401 (fixture)
from tests.test_serve_spec import ARM_GOOD, Provider, draft_post

TYPED = "typed.HEADERKEY.0123456789"
GOOD = (200, json.dumps(ARM_GOOD))
NO_KEY = (400, {"error": "missing or malformed api key"})


def sent_keys(provider):
    return [h.get("x-api-key") or h["Authorization"].removeprefix("Bearer ") for _, h, _ in provider.calls]


@pytest.mark.parametrize("drafter, key", [("anthropic", KEY), ("openai", OTHER)], ids=["anthropic", "openai"])
def test_the_named_drafter_uses_its_own_server_key(cli_serve, drafter, key):  # noqa: F811
    srv = cli_serve("--use-env-keys", transport=None)
    provider = Provider(srv, GOOD)
    st, data = draft_post(srv, {"goal": "reach out", "drafter": drafter})
    assert st == 200 and data["source"] == "llm"
    assert drafter in provider.calls[0][0] and sent_keys(provider) == [key]


def test_a_typed_key_wins_and_a_bad_one_does_not_fall_back(cli_serve):  # noqa: F811
    srv = cli_serve("--use-env-keys", transport=None)
    provider = Provider(srv, GOOD)
    ask = {"goal": "reach out", "drafter": "anthropic"}
    assert draft_post(srv, ask, key=TYPED)[0] == 200
    for bad in ("", "has space"):
        assert draft_post(srv, ask, key=bad) == NO_KEY
    two = post(srv, path="/api/spec/draft", body=json.dumps(ask).encode(), extra={"X-Api-Key": TYPED, "x-api-key": TYPED})
    assert two[0] == 400
    assert sent_keys(provider) == [TYPED]


def test_no_drafter_named_means_keywords_and_no_key(cli_serve):  # noqa: F811
    srv = cli_serve("--use-env-keys", transport=None)
    provider = Provider(srv)
    for extra in ({}, {"drafter": "keywords"}):
        st, data = draft_post(srv, {"goal": "push the block to the left", **extra})
        assert st == 200 and data["source"] == "keywords"
    st, data = draft_post(srv, {"goal": "reach"}, key=TYPED)
    assert st == 400 and data["error"].startswith("name the drafter")
    assert provider.calls == []


@pytest.mark.parametrize("value", [None, "", "has space"])
def test_no_usable_server_key_for_the_drafter(cli_serve, monkeypatch, value):  # noqa: F811
    srv = cli_serve("--use-env-keys", transport=None)
    if value is None:
        monkeypatch.delenv("OPENAI_API_KEY")
    else:
        monkeypatch.setenv("OPENAI_API_KEY", value)
    provider = Provider(srv)
    assert draft_post(srv, {"goal": "reach", "drafter": "openai"}) == NO_KEY  # never the anthropic key instead
    assert provider.calls == []


def test_without_the_flag_a_model_needs_a_typed_key(cli_serve):  # noqa: F811
    srv = cli_serve(transport=None)
    provider = Provider(srv, GOOD)
    ask = {"goal": "reach out", "drafter": "anthropic"}
    assert draft_post(srv, ask) == NO_KEY and provider.calls == []
    assert draft_post(srv, ask, key=TYPED)[0] == 200 and sent_keys(provider) == [TYPED]


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_never_with_allow_non_loopback(tmp_path, monkeypatch, host):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    (tmp_path / "web").mkdir()
    srv = make_server(root=tmp_path, host=host, port=0, allow_non_loopback=True)
    srv.use_env_keys = True  # make_server refuses this pair; the request must not use the key on its own either
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        provider = Provider(srv, GOOD)
        ask = {"goal": "reach out", "drafter": "anthropic"}
        assert draft_post(srv, ask) == NO_KEY and provider.calls == []
        assert draft_post(srv, ask, key=TYPED)[0] == 200 and sent_keys(provider) == [TYPED]
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("drafter, key", [("anthropic", KEY), ("openai", OTHER)], ids=["anthropic", "openai"])
def test_the_server_key_is_in_no_reply_log_or_file(cli_serve, tmp_path, capfd, drafter, key):  # noqa: F811
    srv = cli_serve("--use-env-keys", transport=None)
    ask = {"goal": "reach out", "drafter": drafter}
    escaped = f"\\u{ord(key[0]):04x}{key[1:]}"
    quoting = json.dumps({**ARM_GOOD, "rig": key})
    seen = []
    for want, *replies in (
        (200, GOOD),
        (502, (401, json.dumps({"error": f"invalid key {key}"}))),
        (502, (401, "x" * 285 + key)),  # the error is cut at 300 characters, in the middle of the key
        (502, (401, f'{{"error": "invalid key {escaped}"}}')),
        (400, *[(200, quoting)] * 3),
        (502, (200, quoting.replace(key, escaped))),
    ):
        provider = Provider(srv, *replies)
        st, data = draft_post(srv, ask)
        assert st == want, data
        assert set(sent_keys(provider)) == {key}  # the canary was really in use
        seen.append(json.dumps(data))

    def fails(url, headers, body, timeout):
        raise RuntimeError(f"boom with {headers}")
    srv.manager.transport = fails
    st, data = draft_post(srv, ask)
    assert st == 502
    seen.append(json.dumps(data))
    for path in ("/api/session", "/api/runs", "/api/agents", "/api/tasks", "/web/index.html"):
        status, headers, body = req(srv, "GET", path)
        assert status == 200
        seen.append(f"{headers} {body.decode()}")
    out = capfd.readouterr()
    assert "POST /api/spec/draft" in out.out + out.err  # the access log was captured
    text = "".join(seen) + out.out + out.err
    assert key[1:9] not in text and key[-9:] not in text and "ENVCANARY" not in text
    assert [p for p in tmp_path.rglob("*") if p.is_file() and b"ENVCANARY" in p.read_bytes()] == []

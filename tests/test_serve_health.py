"""Tests for web-first slice W10a: `GET /api/health` (agents, env-check, isolation mode, held-out salt fingerprint)."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from robocoder import envlock, heldout
from robocoder import sandbox as sandbox_mod
from robocoder import webapi as webapi_mod
from robocoder.agents.http_llm import ENDPOINTS
from robocoder.serve import make_server
from tests.test_serve import post, req

SALT = "SALT-CANARY-0123456789abcdef"


@pytest.fixture()
def root(tmp_path: Path, monkeypatch) -> Path:
    """A server root that is also the cwd, with no salt configured (the developer's own salt is out of reach)."""
    for name in ("web", "results", "docs", ".robocoder"):
        (tmp_path / name).mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(heldout, "REPO_ROOT", tmp_path)
    monkeypatch.delenv(heldout.SALT_ENV_VAR, raising=False)
    return tmp_path


def _serve(root: Path, **kw):
    server = make_server(root=root, port=0, **kw)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


@pytest.fixture()
def srv(root: Path):
    server = _serve(root)
    yield server
    server.shutdown()
    server.server_close()


def health(srv) -> dict:
    status, headers, body = req(srv, "GET", "/api/health")
    assert status == 200 and headers["content-type"] == "application/json"
    return json.loads(body)


def test_health_reports_agents_env_check_isolation_and_no_salt(srv, monkeypatch):
    monkeypatch.setattr(sandbox_mod, "isolation_mode", lambda: "unshare+audit_hook")
    data = health(srv)
    assert set(data) == {"agents", "env_check", "isolation_mode", "salt"}
    assert data["agents"] == json.loads(req(srv, "GET", "/api/agents")[2])["agents"]
    assert {"claude", *ENDPOINTS} <= {a["name"] for a in data["agents"]}
    assert data["isolation_mode"] == "unshare+audit_hook"
    assert data["salt"] == {"fingerprint": None, "error": None}
    entries = envlock.check_lock()
    assert data["env_check"] == {
        "ok": envlock.all_locked_ok(entries), "packages": [e.to_dict() for e in entries], "error": None}


def test_health_env_check_fails_on_a_wrong_pin(srv, root):
    (root / "requirements.lock").write_text("numpy==0.0.1\n", encoding="utf-8")
    env = health(srv)["env_check"]
    assert env["ok"] is False and env["error"] is None
    row = next(p for p in env["packages"] if p["package"] == "numpy")
    assert row["locked"] == "0.0.1" and row["status"] == "mismatch"


def test_health_env_check_bad_lock_is_reported_without_its_text_or_path(srv, root):
    (root / "requirements.lock").write_text("LOCK-CANARY not a pin\n", encoding="utf-8")
    status, _, body = req(srv, "GET", "/api/health")
    env = json.loads(body)["env_check"]
    assert status == 200 and env["ok"] is False and env["packages"] == [] and "robocoder env-check" in env["error"]
    assert b"LOCK-CANARY" not in body and str(root).encode() not in body


@pytest.mark.parametrize("source", ["file", "env"])
def test_health_gives_only_the_salt_fingerprint(srv, root, monkeypatch, capfd, source):
    if source == "file":
        (root / ".robocoder" / "heldout_salt").write_text(SALT + "\n", encoding="utf-8")
    else:
        monkeypatch.setenv(heldout.SALT_ENV_VAR, SALT)
    assert health(srv)["salt"] == {"fingerprint": heldout.salt_fingerprint(SALT), "error": None}

    seen = [req(srv, "GET", p)[1:] for p in ("/api/health", "/api/health?salt=1", "/api/session", "/api/agents", "/api/tasks")]
    seen += [req(srv, "HEAD", "/api/health")[1:], post(srv, path="/api/health")[1:]]

    def boom(**_kw):
        raise RuntimeError(f"failed with {SALT}")

    monkeypatch.setattr(webapi_mod, "resolve_heldout_config", boom)
    status, headers, body = req(srv, "GET", "/api/health")
    assert status == 500 and json.loads(body) == {"error": "server error"}
    seen.append((headers, body))

    out, err = capfd.readouterr()
    assert "GET /api/health 200" in err and "GET /api/health 500" in err  # the log was captured
    for text in (repr(seen), out, err):
        assert SALT not in text and "Traceback" not in text


@pytest.mark.parametrize("content", [b"", b"\xff\xfe" + SALT.encode()])
def test_health_says_when_the_salt_file_is_unusable(srv, root, content):
    (root / ".robocoder" / "heldout_salt").write_bytes(content)
    status, _, body = req(srv, "GET", "/api/health")
    salt = json.loads(body)["salt"]
    assert status == 200 and salt == {
        "fingerprint": None, "error": "the held-out salt file is empty or cannot be read; fix or remove it"}
    assert SALT.encode() not in body and str(root).encode() not in body


@pytest.mark.parametrize("exc", [FileNotFoundError, PermissionError])
def test_health_reports_unreadable_lock_and_salt_paths_and_keeps_the_rest(srv, monkeypatch, exc):
    def fail(**_kw):
        raise exc(f"/home/someone/.robocoder {SALT}")

    monkeypatch.setattr(webapi_mod, "check_lock", fail)
    monkeypatch.setattr(webapi_mod, "resolve_heldout_config", fail)
    data = health(srv)
    assert data["agents"] and data["isolation_mode"]
    assert data["env_check"] == {
        "ok": False, "packages": [], "error": "requirements.lock is missing or invalid; run `robocoder env-check` to see why"}
    assert data["salt"] == {
        "fingerprint": None, "error": "the held-out salt file is empty or cannot be read; fix or remove it"}


def test_health_has_the_same_guards_as_other_gets(srv):
    assert req(srv, "GET", "/api/health", host="evil.example")[0] == 403
    assert req(srv, "GET", "/api/health", {"Origin": "http://evil.example"})[0] == 403
    status, headers, body = req(srv, "HEAD", "/api/health")
    assert status == 200 and body == b""
    assert headers["cache-control"] == "no-store" and headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in headers["content-security-policy"]
    assert "access-control-allow-origin" not in headers


def test_health_bad_method(srv):
    assert post(srv, path="/api/health", csrf=None)[0] == 403
    assert post(srv, path="/api/health")[0] == 404  # as POST /api/agents: past the POST guards, no such route
    assert req(srv, "PUT", "/api/health")[0] == req(srv, "PUT", "/api/agents")[0] == 405


def test_health_non_loopback_hides_the_host_cli_inventory(root):
    server = _serve(root, allow_non_loopback=True)
    try:
        by_name = {a["name"]: a for a in health(server)["agents"]}
        assert by_name["claude"]["on_path"] is None and by_name["claude"]["available"] is False
    finally:
        server.shutdown()
        server.server_close()

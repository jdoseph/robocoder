"""Tests for web-first slices W2a (`GET /api/tasks`, `GET /api/agents`) and W2b (`/api/session` capabilities)."""
from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

import pytest

from robocoder.agents.http_llm import ENDPOINTS
from robocoder.customtasks import custom_name, register_spec
from robocoder.serve import make_server
from robocoder.spec import CustomTaskSpec, render_english
from robocoder.tasks import TASKS, ladder
from tests.test_serve import post, req


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<html>viewer</html>", encoding="utf-8")
    (tmp_path / "results").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / ".robocoder").mkdir()
    (tmp_path / ".robocoder" / "heldout_salt").write_text("SALT_CANARY_FILE_987654", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOPSECRET_CANARY_FILE", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def srv(root: Path):
    server = make_server(root=root, port=0)
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    yield server
    server.shutdown()
    server.server_close()


# ---- W2a: GET /api/tasks ---------------------------------------------------------------------------------------

def test_tasks_lists_builtins_with_facts(srv, monkeypatch):
    monkeypatch.delenv("ROBOCODER_CUSTOM_SPECS_DIR", raising=False)
    status, headers, body = req(srv, "GET", "/api/tasks")
    assert status == 200
    assert headers["content-type"] == "application/json"
    data = json.loads(body)
    assert isinstance(data, dict) and "tasks" in data
    tasks = data["tasks"]
    expected = ladder()
    assert [t["id"] for t in tasks] == [t.name for t in expected]
    for item, spec in zip(tasks, expected):
        assert item["id"] == spec.name
        assert item["goal"] == spec.goal
        assert item["difficulty"] == spec.difficulty
        assert item["rig"] == spec.name
        assert item["builtin"] is True
        assert item["source"] == "builtin"
        assert item["time_limit"] == spec.time_limit
        assert item["control_hz"] == spec.control_hz
        assert item["action_dim"] == spec.action_dim
    text = body.decode("utf-8")
    assert "xml_path" not in text and "scene.xml" not in text and str(srv.root) not in text


def test_tasks_includes_registered_custom_specs_and_skips_bad_files(srv, root, monkeypatch):
    monkeypatch.delenv("ROBOCODER_CUSTOM_SPECS_DIR", raising=False)
    reg_dir = root / "results" / "custom_specs"
    arm_spec = CustomTaskSpec(rig="arm_reach", goal="reach", target=(0.5, 0.0, 0.3), tolerance=0.04, time_limit=6.0)
    push_spec = CustomTaskSpec(rig="block_push", goal="push", target=(0.2, 0.1, 0.0), tolerance=0.05, time_limit=10.0)
    register_spec(arm_spec, reg_dir)
    register_spec(push_spec, reg_dir)
    arm_id = custom_name(arm_spec)
    push_id = custom_name(push_spec)

    # Plant untrusted / corrupt / tampered / symlink / oversized entries in the registry dir.
    (reg_dir / "custom_000000000000.json").write_text(arm_spec.to_json(), encoding="utf-8")  # hash mismatch
    (reg_dir / "custom_111111111111.json").write_text("{not json", encoding="utf-8")
    (reg_dir / "custom_222222222222.json").symlink_to(root / "secret.txt")
    (reg_dir / "custom_333333333333.json").write_text("x" * (65 * 1024), encoding="utf-8")
    (reg_dir / "notes.txt").write_text("TOPSECRET_NOTE", encoding="utf-8")

    status, _, body = req(srv, "GET", "/api/tasks")
    assert status == 200
    tasks = json.loads(body)["tasks"]
    by_id = {t["id"]: t for t in tasks}
    assert arm_id in by_id and push_id in by_id
    for bad_id in ("custom_000000000000", "custom_111111111111", "custom_222222222222", "custom_333333333333"):
        assert bad_id not in by_id

    arm_item = by_id[arm_id]
    assert arm_item["goal"] == render_english(arm_spec)
    assert arm_item["rig"] == "arm_reach"
    assert arm_item["difficulty"] == "custom"
    assert arm_item["builtin"] is False
    assert arm_item["source"] == "custom"
    assert arm_item["time_limit"] == 6.0
    assert arm_item["control_hz"] == TASKS["arm_reach"].control_hz
    assert arm_item["action_dim"] == TASKS["arm_reach"].action_dim

    push_item = by_id[push_id]
    assert push_item["goal"] == render_english(push_spec)
    assert push_item["rig"] == "block_push"
    assert push_item["builtin"] is False
    assert push_item["source"] == "custom"

    raw = body.decode("utf-8")
    assert "TOPSECRET" not in raw and str(root) not in raw


def test_tasks_ignores_symlinked_registry_dir(srv, root, monkeypatch):
    monkeypatch.delenv("ROBOCODER_CUSTOM_SPECS_DIR", raising=False)
    target = root / "external_specs"
    target.mkdir()
    spec = CustomTaskSpec(rig="arm_reach", goal="reach", target=(0.5, 0.0, 0.3), tolerance=0.04, time_limit=6.0)
    register_spec(spec, target)
    (root / "results" / "custom_specs").symlink_to(target)

    status, _, body = req(srv, "GET", "/api/tasks")
    assert status == 200
    ids = [t["id"] for t in json.loads(body)["tasks"]]
    assert ids == [t.name for t in ladder()]
    assert custom_name(spec) not in ids


# ---- W2a: GET /api/agents --------------------------------------------------------------------------------------

def test_agents_lists_builtins_toml_and_http_providers(srv, tmp_path, monkeypatch):
    agents_dir = tmp_path / "custom_agents"
    agents_dir.mkdir()
    (agents_dir / "fakecli.toml").write_text(
        'name = "fakecli"\n'
        'description = "Fake CLI agent"\n'
        'docs_url = "https://example.com/fakecli"\n'
        'binary = "fakecli-bin"\n'
        'command = ["fakecli-bin", "{prompt}"]\n'
        'env = ["FAKECLI_SECRET_KEY"]\n',
        encoding="utf-8",
    )
    (agents_dir / "broken.toml").write_text("not = [valid toml", encoding="utf-8")
    monkeypatch.setenv("ROBOCODER_AGENTS_DIR", str(agents_dir))
    monkeypatch.setenv("FAKECLI_SECRET_KEY", "sk-CANARY-FAKECLI-999")

    fake_paths = {
        "claude": "/home/secretuser/.local/bin/claude",
        "agy": None,
        "fakecli-bin": "/opt/secretpath/bin/fakecli-bin",
    }
    monkeypatch.setattr(shutil, "which", lambda cmd: fake_paths.get(cmd))

    status, headers, body = req(srv, "GET", "/api/agents")
    assert status == 200
    assert headers["content-type"] == "application/json"
    data = json.loads(body)
    assert isinstance(data, dict) and "agents" in data
    agents = data["agents"]
    by_name = {a["name"]: a for a in agents}

    # Built-in CLI and baseline agents
    assert by_name["claude"]["kind"] == "builtin"
    assert by_name["claude"]["binary"] == "claude"
    assert by_name["claude"]["on_path"] is True
    assert by_name["claude"]["available"] is True
    assert by_name["claude"]["needs_key"] is False

    assert by_name["agy"]["kind"] == "builtin"
    assert by_name["agy"]["binary"] == "agy"
    assert by_name["agy"]["on_path"] is False
    assert by_name["agy"]["available"] is False
    assert by_name["agy"]["needs_key"] is False

    assert by_name["scripted"]["kind"] == "builtin"
    assert by_name["scripted"]["binary"] is None
    assert by_name["scripted"]["on_path"] is None
    assert by_name["scripted"]["available"] is True
    assert by_name["scripted"]["needs_key"] is False

    # Valid TOML agent included; broken TOML omitted
    assert by_name["fakecli"]["kind"] == "toml"
    assert by_name["fakecli"]["binary"] == "fakecli-bin"
    assert by_name["fakecli"]["on_path"] is True
    assert by_name["fakecli"]["available"] is True
    assert by_name["fakecli"]["needs_key"] is False
    assert "broken.toml" not in by_name

    # HTTP LLM providers
    for provider in sorted(ENDPOINTS):
        assert by_name[provider]["kind"] == "http"
        assert by_name[provider]["binary"] is None
        assert by_name[provider]["on_path"] is None
        assert by_name[provider]["available"] is True
        assert by_name[provider]["needs_key"] is True

    # Never leak host paths, config paths, or secrets
    raw = body.decode("utf-8")
    for forbidden in ("/home/secretuser", "/opt/secretpath", str(agents_dir), "broken.toml", "sk-CANARY-FAKECLI-999"):
        assert forbidden not in raw


# ---- W2a: guards, headers, methods, and no-secret canary -------------------------------------------------------

@pytest.mark.parametrize("path", ["/api/tasks", "/api/agents"])
def test_facts_guards_and_security_headers(srv, path):
    port = srv.server_address[1]
    # Host allowlist
    assert req(srv, "GET", path, host="evil.example")[0] == 403
    assert req(srv, "GET", path, host=None)[0] == 403
    # Foreign Origin rejected, same-origin allowed
    assert req(srv, "GET", path, {"Origin": "http://evil.example"})[0] == 403
    assert req(srv, "GET", path, {"Origin": f"http://127.0.0.1:{port}"})[0] == 200
    # HEAD allowed with empty body
    st, hdrs, body = req(srv, "HEAD", path)
    assert st == 200 and body == b"" and int(hdrs["content-length"]) > 0
    # Security headers and no CORS
    _, h, _ = req(srv, "GET", path)
    assert "default-src 'self'" in h["content-security-policy"]
    assert "unsafe-inline" not in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff"
    assert h["cache-control"] == "no-store"
    assert h["referrer-policy"] == "no-referrer"
    assert h["x-frame-options"] == "DENY"
    assert h["cross-origin-resource-policy"] == "same-origin"
    assert "access-control-allow-origin" not in h


@pytest.mark.parametrize("path", ["/api/tasks", "/api/agents"])
def test_facts_bad_methods_and_subpaths(srv, path):
    # POST passes guards then gets 404 (not a POST route); missing CSRF/Origin still 403
    assert post(srv, path=path)[0] == 404
    assert post(srv, path=path, csrf=None)[0] == 403
    assert post(srv, path=path, origin="http://evil.example")[0] == 403
    # Other methods get 405
    for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
        assert req(srv, method, path)[0] == 405
    # Trailing slash and subpaths get 404
    assert req(srv, "GET", f"{path}/")[0] == 404
    assert req(srv, "GET", f"{path}/extra")[0] == 404


def test_facts_never_leak_env_secrets_or_query_canaries(srv, monkeypatch, capsys):
    canaries = {
        "ANTHROPIC_API_KEY": "sk-ant-CANARY-ANT-111111",
        "OPENAI_API_KEY": "sk-CANARY-OAI-222222",
        "GEMINI_API_KEY": "AIzaCANARY-GEM-333333",
        "ROBOCODER_HELDOUT_SALT": "CANARY-SALT-444444",
        "GH_TOKEN": "ghp_CANARYTOKEN555555",
    }
    for k, v in canaries.items():
        monkeypatch.setenv(k, v)

    for path in ("/api/tasks?key=CANARY-QUERY-666", "/api/agents?token=CANARY-QUERY-777"):
        status, _, body = req(srv, "GET", path)
        assert status == 200
        text = body.decode("utf-8")
        for c in (*canaries.values(), "SALT_CANARY_FILE_987654", "TOPSECRET_CANARY_FILE", "CANARY-QUERY-666", "CANARY-QUERY-777"):
            assert c not in text

    err = capsys.readouterr().err
    for c in (*canaries.values(), "CANARY-QUERY-666", "CANARY-QUERY-777"):
        assert c not in err

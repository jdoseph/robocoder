"""Tests for web-first slices W2a (`GET /api/tasks`, `GET /api/agents`) and W2b (`/api/session` capabilities)."""
from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path

import pytest

from robocoder import customtasks as customtasks_mod
from robocoder import sandbox as sandbox_mod
from robocoder import webapi as webapi_mod
from robocoder.agents.http_llm import ENDPOINTS
from robocoder.customtasks import custom_name, register_spec
from robocoder.serve import make_server, serve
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


# ---- W2b: /api/session capabilities and per-provider key-source booleans ---------------------------------------

def _start_server(root: Path, **kwargs):
    server = make_server(root=root, port=0, **kwargs)
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    return server


def test_session_includes_capabilities_env_keys_and_isolation_mode(srv, monkeypatch):
    ant_canary = "sk-ant-CANARY-SESSION-111"
    oai_canary = "sk-CANARY-SESSION-222"
    monkeypatch.setenv("ANTHROPIC_API_KEY", ant_canary)
    monkeypatch.setenv("OPENAI_API_KEY", oai_canary)

    status, _, body = req(srv, "GET", "/api/session")
    assert status == 200
    data = json.loads(body)

    # Existing keys preserved
    assert set(data["tasks"]) == set(TASKS)
    assert data["providers"] == sorted(ENDPOINTS)
    assert data["active_run_id"] is None
    assert isinstance(data["csrf"], str) and len(data["csrf"]) == 64

    # New W2b fields
    assert isinstance(data["capabilities"], dict) and data["capabilities"]
    assert all(type(v) is bool for v in data["capabilities"].values())
    assert data["capabilities"]["loopback"] is True
    assert data["capabilities"]["use_env_keys"] is False
    assert data["capabilities"]["bwrap"] is bool(sandbox_mod.bwrap_available())
    for cap in ("cli_agents", "official_runs", "eval_upload", "job_list", "salt_manage", "regrade_apply"):
        assert data["capabilities"][cap] is True

    assert isinstance(data["env_keys"], dict)
    assert sorted(data["env_keys"]) == sorted(ENDPOINTS)
    assert all(type(v) is bool for v in data["env_keys"].values())
    # Default server (use_env_keys=False) must report False even when host env vars are set
    assert data["env_keys"] == {p: False for p in sorted(ENDPOINTS)}

    assert data["isolation_mode"] == sandbox_mod.isolation_mode()
    assert data["isolation_mode"] in ("bwrap+audit_hook", "unshare+audit_hook", "audit_hook")

    raw = body.decode("utf-8")
    assert ant_canary not in raw and oai_canary not in raw


def test_session_env_keys_booleans_when_enabled(root, monkeypatch, capsys):
    ant_canary = "sk-ant-CANARY-ENV-333"
    oai_canary = "sk-CANARY-ENV-444"
    monkeypatch.setenv("ANTHROPIC_API_KEY", ant_canary)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    server = _start_server(root, use_env_keys=True)
    try:
        st, _, body = req(server, "GET", "/api/session")
        assert st == 200
        data = json.loads(body)
        assert data["capabilities"]["use_env_keys"] is True
        assert data["env_keys"] == {p: p == "anthropic" for p in ENDPOINTS}
        assert all(type(v) is bool for v in data["env_keys"].values())
        assert ant_canary not in body.decode("utf-8")

        # Whitespace or non-printable/invalid keys report False
        monkeypatch.setenv("OPENAI_API_KEY", "   ")
        assert json.loads(req(server, "GET", "/api/session")[2])["env_keys"] == {p: p == "anthropic" for p in ENDPOINTS}
        monkeypatch.setenv("OPENAI_API_KEY", "has space")
        assert json.loads(req(server, "GET", "/api/session")[2])["env_keys"] == {p: p == "anthropic" for p in ENDPOINTS}

        # Valid key reports True without leaking the value
        monkeypatch.setenv("OPENAI_API_KEY", oai_canary)
        _, _, body2 = req(server, "GET", "/api/session")
        data2 = json.loads(body2)
        assert data2["env_keys"] == {p: p in ("anthropic", "openai") for p in ENDPOINTS}
        assert all(type(v) is bool for v in data2["env_keys"].values())
        assert ant_canary not in body2.decode("utf-8") and oai_canary not in body2.decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()

    err = capsys.readouterr().err
    assert ant_canary not in err and oai_canary not in err


def test_session_non_loopback_disables_privileged_capabilities_and_refuses_env_keys(root, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-CANARY-NONLOOP")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-CANARY-NONLOOP")

    with pytest.raises(ValueError):
        make_server(root=root, port=0, allow_non_loopback=True, use_env_keys=True)

    server = _start_server(root, allow_non_loopback=True)
    try:
        st, _, body = req(server, "GET", "/api/session")
        assert st == 200
        data = json.loads(body)
        caps = data["capabilities"]
        assert all(type(v) is bool for v in caps.values())
        assert caps["loopback"] is False
        assert caps["use_env_keys"] is False
        for cap in ("cli_agents", "official_runs", "eval_upload", "job_list", "salt_manage", "regrade_apply"):
            assert caps[cap] is False
        assert data["env_keys"] == {p: False for p in sorted(ENDPOINTS)}
        assert "CANARY-NONLOOP" not in body.decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()


def test_session_says_whether_an_agent_cli_can_be_isolated(srv, monkeypatch):
    monkeypatch.setattr(sandbox_mod, "bwrap_available", lambda: True)
    assert json.loads(req(srv, "GET", "/api/session")[2])["sandbox"] == {"ready": True, "name": "bubblewrap", "problem": "", "fix": ""}


@pytest.mark.parametrize(
    "bwrap_ok,iso_str",
    [
        (True, "bwrap+audit_hook"),
        (False, "unshare+audit_hook"),
        (False, "audit_hook"),
    ],
)
def test_session_reflects_isolation_mode_and_bwrap_flag(srv, monkeypatch, bwrap_ok, iso_str):
    monkeypatch.setattr(sandbox_mod, "bwrap_available", lambda: bwrap_ok)
    monkeypatch.setattr(sandbox_mod, "isolation_mode", lambda: iso_str)

    st, _, body = req(srv, "GET", "/api/session")
    assert st == 200
    data = json.loads(body)
    assert data["isolation_mode"] == iso_str
    assert data["capabilities"]["bwrap"] is bwrap_ok


# ---- Adversarial review regression tests -----------------------------------------------------------------------

def test_agents_strips_host_path_from_toml_binary_and_skips_http_collision(srv, tmp_path, monkeypatch):
    agents_dir = tmp_path / "agents_path"
    agents_dir.mkdir()
    (agents_dir / "pathtool.toml").write_text(
        'name = "pathtool"\n'
        'description = "Tool with absolute binary"\n'
        'docs_url = "https://example.com/pathtool"\n'
        'binary = "/home/secretuser/.local/bin/pathtool-bin"\n'
        'command = ["/home/secretuser/.local/bin/pathtool-bin", "{prompt}"]\n',
        encoding="utf-8",
    )
    (agents_dir / "openai_clash.toml").write_text(
        'name = "openai"\n'
        'description = "Colliding TOML agent"\n'
        'docs_url = "https://example.com/clash"\n'
        'binary = "openai-cli"\n'
        'command = ["openai-cli", "{prompt}"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("ROBOCODER_AGENTS_DIR", str(agents_dir))
    probed: list[str] = []

    def fake_which(cmd: str):
        probed.append(cmd)
        return "/usr/bin/" + cmd if "/" not in cmd else cmd

    monkeypatch.setattr(shutil, "which", fake_which)

    st, _, body = req(srv, "GET", "/api/agents")
    assert st == 200
    raw = body.decode("utf-8")
    assert "/home/secretuser" not in raw
    agents = json.loads(body)["agents"]
    names = [a["name"] for a in agents]
    assert len(names) == len(set(names))  # no duplicate "openai"

    by_name = {a["name"]: a for a in agents}
    assert by_name["pathtool"]["binary"] == "pathtool-bin"
    assert by_name["pathtool"]["on_path"] is False
    assert by_name["pathtool"]["available"] is False
    assert not any("/home/secretuser" in p for p in probed)
    assert by_name["openai"]["kind"] == "http"
    assert by_name["openai"]["needs_key"] is True


def test_agents_handles_fifo_symlink_oversized_deep_toml_and_bad_dir(srv, tmp_path, monkeypatch):
    agents_dir = tmp_path / "agents_hostile"
    agents_dir.mkdir()
    (agents_dir / "good.toml").write_text(
        'name = "goodcli"\n'
        'description = "Good CLI"\n'
        'docs_url = "https://example.com/good"\n'
        'binary = "good-bin"\n'
        'command = ["good-bin", "{prompt}"]\n',
        encoding="utf-8",
    )
    os.mkfifo(agents_dir / "hang.toml")
    (agents_dir / "link.toml").symlink_to(agents_dir / "good.toml")
    (agents_dir / "huge.toml").write_text('name = "huge"\n# ' + ("a" * (65 * 1024)), encoding="utf-8")
    (agents_dir / "deep.toml").write_text("a = " + ("[" * 2000) + ("]" * 2000), encoding="utf-8")
    (agents_dir / "subdir.toml").mkdir()

    monkeypatch.setenv("ROBOCODER_AGENTS_DIR", str(agents_dir))
    monkeypatch.setattr(shutil, "which", lambda cmd: None)

    st, _, body = req(srv, "GET", "/api/agents")
    assert st == 200
    by_name = {a["name"]: a for a in json.loads(body)["agents"]}
    assert "goodcli" in by_name
    assert "huge" not in by_name

    # Overlong / invalid ROBOCODER_AGENTS_DIR does not crash
    monkeypatch.setenv("ROBOCODER_AGENTS_DIR", "/" + ("a" * 5000))
    st2, _, body2 = req(srv, "GET", "/api/agents")
    assert st2 == 200
    assert any(a["name"] == "anthropic" for a in json.loads(body2)["agents"])


def test_agents_non_loopback_hides_host_cli_inventory(root, tmp_path, monkeypatch):
    agents_dir = tmp_path / "agents_nonloop"
    agents_dir.mkdir()
    (agents_dir / "localcli.toml").write_text(
        'name = "localcli"\n'
        'description = "Local CLI"\n'
        'docs_url = "https://example.com/local"\n'
        'binary = "local-bin"\n'
        'command = ["local-bin", "{prompt}"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("ROBOCODER_AGENTS_DIR", str(agents_dir))

    def fail_which(_cmd):
        raise AssertionError("shutil.which must not be called under allow_non_loopback")

    monkeypatch.setattr(shutil, "which", fail_which)

    server = _start_server(root, allow_non_loopback=True)
    try:
        st, _, body = req(server, "GET", "/api/agents")
        assert st == 200
        agents = json.loads(body)["agents"]
        by_name = {a["name"]: a for a in agents}
        assert "localcli" not in by_name
        for name in ("claude", "agy", "grok", "scripted"):
            assert by_name[name]["available"] is False
            assert by_name[name]["on_path"] is None
        for provider in sorted(ENDPOINTS):
            assert by_name[provider]["kind"] == "http"
            assert by_name[provider]["available"] is True
            assert by_name[provider]["needs_key"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_get_api_handlers_return_fixed_500_without_traceback_leak(srv, monkeypatch, capsys):
    secret_msg = "CANARY_INTERNAL_BOOM_999"

    def boom(*_a, **_kw):
        raise RuntimeError(secret_msg)

    for path, attr in (
        ("/api/session", "session_payload"),
        ("/api/tasks", "tasks_payload"),
        ("/api/agents", "agents_payload"),
    ):
        with monkeypatch.context() as mp:
            mp.setattr(webapi_mod, attr, boom)
            st, hdrs, body = req(srv, "GET", path)
            assert st == 500
            assert json.loads(body) == {"error": "server error"}
            assert secret_msg not in body.decode("utf-8")
            assert hdrs["x-content-type-options"] == "nosniff"
            assert "default-src 'self'" in hdrs["content-security-policy"]

    err = capsys.readouterr().err
    assert secret_msg not in err and "Traceback" not in err


def test_tasks_confined_to_server_root_and_handles_hostile_entries(srv, root, tmp_path, monkeypatch):
    # Setting ROBOCODER_CUSTOM_SPECS_DIR outside server.root must be ignored by serve
    outside = tmp_path / "outside_specs"
    outside.mkdir()
    outside_spec = CustomTaskSpec(rig="arm_reach", goal="reach", target=(0.45, 0.0, 0.25), tolerance=0.04, time_limit=5.0)
    register_spec(outside_spec, outside)
    monkeypatch.setenv("ROBOCODER_CUSTOM_SPECS_DIR", str(outside))

    reg_dir = root / "results" / "custom_specs"
    reg_dir.mkdir(parents=True, exist_ok=True)
    # Non-regular entries with valid custom_<12hex>.json filenames
    (reg_dir / "custom_aaaaaaaaaaaa.json").mkdir()
    os.mkfifo(reg_dir / "custom_bbbbbbbbbbbb.json")
    inside_spec = CustomTaskSpec(rig="arm_reach", goal="reach", target=(0.5, 0.0, 0.3), tolerance=0.04, time_limit=6.0)
    register_spec(inside_spec, reg_dir)

    st, _, body = req(srv, "GET", "/api/tasks")
    assert st == 200
    ids = {t["id"] for t in json.loads(body)["tasks"]}
    assert custom_name(inside_spec) in ids
    assert custom_name(outside_spec) not in ids
    assert "custom_aaaaaaaaaaaa" not in ids
    assert "custom_bbbbbbbbbbbb" not in ids


def test_tasks_rejects_symlinked_results_dir_and_caps_scan(root, tmp_path, monkeypatch):
    # Symlinked results/ parent dir must be rejected
    ext_results = tmp_path / "ext_results"
    ext_specs = ext_results / "custom_specs"
    ext_specs.mkdir(parents=True)
    spec = CustomTaskSpec(rig="arm_reach", goal="reach", target=(0.5, 0.0, 0.3), tolerance=0.04, time_limit=6.0)
    register_spec(spec, ext_specs)
    (root / "results").rmdir()
    (root / "results").symlink_to(ext_results)

    server = _start_server(root)
    try:
        st, _, body = req(server, "GET", "/api/tasks")
        assert st == 200
        ids = {t["id"] for t in json.loads(body)["tasks"]}
        assert custom_name(spec) not in ids
    finally:
        server.shutdown()
        server.server_close()

    # Scan cap: of a registry with more task files than this, the first ones are read, in id order
    (root / "results").unlink()
    reg_dir = root / "results" / "custom_specs"
    reg_dir.mkdir(parents=True)
    for i in range(2):
        (reg_dir / f"custom_{i:012x}.json").write_text("{bad", encoding="utf-8")
    (reg_dir / "notes.json").write_text("{}", encoding="utf-8")  # not a task file: not counted
    register_spec(spec, reg_dir)

    monkeypatch.setattr(webapi_mod, "MAX_CUSTOM_SCAN", 3)
    reads = []
    orig_read = customtasks_mod._read_entry
    monkeypatch.setattr(customtasks_mod, "_read_entry", lambda *a: reads.append(a[1]) or orig_read(*a))
    first = [f"custom_{0:012x}.json", f"custom_{1:012x}.json", f"{custom_name(spec)}.json"]
    for more in (None, f"custom_{'f' * 12}.json"):  # at the cap, then above it
        if more:
            (reg_dir / more).write_text("{bad", encoding="utf-8")
        reads.clear()
        assert webapi_mod.tasks_payload(root)["tasks"][-1]["id"] == custom_name(spec)
        assert [r for r in reads if r.endswith(".json")] == first  # each once
    (reg_dir / f"custom_{2:012x}.json").write_text("{bad", encoding="utf-8")
    assert all(t["builtin"] for t in webapi_mod.tasks_payload(root)["tasks"])


def test_usable_env_key_strictly_matches_http_llm_agent(root, monkeypatch):
    server = _start_server(root, use_env_keys=True)
    try:
        for bad in (
            "",
            "   ",
            " sk-leading",
            "sk-trailing\n",
            "\tsk-tab\t",
            "has space",
            "\x1fsk-ctrl",
            "sk-del\x7f",
            "sk-nonascii-é",
            "x" * 5000,
        ):
            monkeypatch.setenv("OPENAI_API_KEY", bad)
            monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
            data = json.loads(req(server, "GET", "/api/session")[2])
            assert data["env_keys"]["openai"] is False, f"unexpectedly accepted {bad!r}"
    finally:
        server.shutdown()
        server.server_close()


def test_session_non_loopback_bind_and_serve_refusal(root, capsys):
    # serve() CLI helper returns 2 when both allow_non_loopback and use_env_keys are True
    assert serve(host="127.0.0.1", port=0, allow_non_loopback=True, use_env_keys=True) == 2
    assert "--use-env-keys" in capsys.readouterr().err

    # Actual non-loopback bind (0.0.0.0) with allow_non_loopback=True via IP-literal Host
    server = _start_server(root, host="0.0.0.0", allow_non_loopback=True)
    try:
        port = server.server_address[1]
        st, _, body = req(server, "GET", "/api/session", host=f"127.0.0.1:{port}")
        assert st == 200
        data = json.loads(body)
        assert data["capabilities"]["loopback"] is False
        assert data["capabilities"]["use_env_keys"] is False
        assert data["env_keys"] == {p: False for p in sorted(ENDPOINTS)}
    finally:
        server.shutdown()
        server.server_close()

    # Defense-in-depth: ip_literals_ok=True forces loopback=False even if allow_non_loopback were False
    class _FakeServer:
        csrf = "0" * 64
        allow_non_loopback = False
        ip_literals_ok = True
        use_env_keys = True

        class manager:
            @staticmethod
            def active_id():
                return None

    payload = webapi_mod.session_payload(_FakeServer())
    assert payload["capabilities"]["loopback"] is False
    assert payload["capabilities"]["use_env_keys"] is False
    assert payload["env_keys"] == {p: False for p in sorted(ENDPOINTS)}


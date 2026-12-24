"""Tests for web-first slice W7a (`POST /api/spec/check`)."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from robocoder import cli
from robocoder import webapi as webapi_mod
from robocoder.serve import make_server
from robocoder.spec import CustomTaskSpec, render_english, spec_hash
from tests.test_serve import BIG, post, req

ARM_GOOD = {
    "rig": "arm_reach",
    "goal": "reach",
    "target": [0.5, 0.0, 0.3],
    "tolerance": 0.03,
    "time_limit": 5.0,
}

PUSH_GOOD = {
    "rig": "block_push",
    "goal": "push",
    "target": [0.2, 0.1, 0.0],
    "tolerance": 0.05,
    "time_limit": 10.0,
}

CUSTOM_CHECK_GOOD = {
    **ARM_GOOD,
    "check": {
        "op": "all",
        "terms": [
            {"op": "held_for", "seconds": 0.5, "term": {"op": "reached", "subject": "ee", "at": "target", "tol": 0.04}},
            {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": 0.1},
        ],
    },
}

RANDOMIZE_GOOD = {
    **ARM_GOOD,
    "randomize": {"ranges": {"body_mass_scale": [0.95, 1.05]}},
}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<html>viewer</html>", encoding="utf-8")
    (tmp_path / "results").mkdir()
    (tmp_path / "docs").mkdir()
    return tmp_path


@pytest.fixture()
def srv(root: Path):
    server = make_server(root=root, port=0)
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    yield server
    server.shutdown()
    server.server_close()


def _cli_spec_check(tmp_path: Path, raw_text: str, capsys) -> tuple[int, str, str]:
    p = tmp_path / "cli_spec.json"
    p.write_text(raw_text, encoding="utf-8")
    rc = cli.main(["spec", "check", str(p)])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


# ---- Happy paths (object and JSON-string forms; parity with CLI `robocoder spec check`) ------------------------

@pytest.mark.parametrize("spec_dict", [ARM_GOOD, PUSH_GOOD, CUSTOM_CHECK_GOOD, RANDOMIZE_GOOD])
def test_spec_check_valid_object_matches_cli(srv, root, tmp_path, capsys, spec_dict):
    raw_spec = json.dumps(spec_dict)
    rc, cli_out, cli_err = _cli_spec_check(tmp_path, raw_spec, capsys)
    assert rc == 0 and cli_err == ""
    cli_lines = cli_out.strip().splitlines()
    assert len(cli_lines) == 2 and cli_lines[1].startswith("spec hash: ")
    cli_english = cli_lines[0]
    cli_hash = cli_lines[1].removeprefix("spec hash: ")

    body_bytes = json.dumps({"spec": spec_dict}).encode("utf-8")
    status, headers, body = post(srv, path="/api/spec/check", body=body_bytes)
    assert status == 200
    assert headers["content-type"] == "application/json"
    data = json.loads(body)
    assert data["valid"] is True
    assert data["english"] == cli_english
    assert data["spec_hash"] == cli_hash
    assert data["task_id"] == f"custom_{cli_hash[:12]}"
    assert data["spec"] == CustomTaskSpec.from_json(raw_spec).to_dict()

    # Must not register or write anything under results/
    assert not (root / "results" / "custom_specs").exists()
    assert list((root / "results").iterdir()) == []


def test_spec_check_valid_json_string_matches_object_and_cli(srv):
    raw_spec = json.dumps(ARM_GOOD)
    st1, _, b1 = post(srv, path="/api/spec/check", body=json.dumps({"spec": ARM_GOOD}).encode("utf-8"))
    st2, _, b2 = post(srv, path="/api/spec/check", body=json.dumps({"spec": raw_spec}).encode("utf-8"))
    assert st1 == 200 and st2 == 200
    assert json.loads(b1) == json.loads(b2)
    spec = CustomTaskSpec.from_json(raw_spec)
    assert json.loads(b2)["english"] == render_english(spec)
    assert json.loads(b2)["spec_hash"] == spec_hash(spec)


def test_spec_check_normalizes_negative_zero_same_as_cli(srv):
    raw_body = b'{"spec":{"rig":"arm_reach","goal":"reach","target":[0.5,-0.0,0.3],"tolerance":0.03,"time_limit":5}}'
    st, _, body = post(srv, path="/api/spec/check", body=raw_body)
    assert st == 200
    data = json.loads(body)
    ref = CustomTaskSpec.from_json(json.dumps(ARM_GOOD))
    assert data["spec_hash"] == spec_hash(ref)
    assert "-0.0" not in body.decode("utf-8")


# ---- Invalid specs must return the exact same reason as CLI `robocoder spec check` -----------------------------

INVALID_SPEC_TEXTS = [
    pytest.param(json.dumps({**ARM_GOOD, "extra": 1}), id="unknown_key"),
    pytest.param(json.dumps({k: v for k, v in ARM_GOOD.items() if k != "goal"}), id="missing_key"),
    pytest.param(json.dumps({**ARM_GOOD, "rig": "humanoid"}), id="unsupported_rig"),
    pytest.param(json.dumps({**ARM_GOOD, "goal": "push"}), id="unsupported_goal"),
    pytest.param(json.dumps({**ARM_GOOD, "tolerance": 5.0}), id="tolerance_out_of_range"),
    pytest.param(json.dumps({**ARM_GOOD, "time_limit": 0.1}), id="time_limit_out_of_range"),
    pytest.param(json.dumps({**ARM_GOOD, "target": [0.5, 0.2, 0.3]}), id="off_plane_arm"),
    pytest.param(json.dumps({**PUSH_GOOD, "target": [0.1, 0.1, 0.2]}), id="off_plane_push"),
    pytest.param(json.dumps({**ARM_GOOD, "target": [2.0, 0.0, 0.0]}), id="outside_workspace"),
    pytest.param(json.dumps({**ARM_GOOD, "target": [-0.5, 0.0, 0.3]}), id="outside_safety_box"),
    pytest.param(json.dumps({**ARM_GOOD, "check": {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": 0.1}}), id="missing_reached"),
    pytest.param(json.dumps({**ARM_GOOD, "check": {"op": "bogus"}}), id="unknown_term_op"),
    pytest.param(
        json.dumps({"rig": "arm_reach", "goal": "reach", "target": [0.0, 0.0, -0.76], "tolerance": 0.2, "time_limit": 30.0}),
        id="trivial_zero_action_steps",
    ),
    pytest.param(
        json.dumps({
            **ARM_GOOD,
            "check": {
                "op": "any",
                "terms": [
                    {"op": "within_limit", "subject": "ee", "quantity": "radius", "max": 2.0},
                    {"op": "reached", "subject": "ee", "at": "target", "tol": 0.04},
                ],
            },
        }),
        id="trivial_at_reset",
    ),
    pytest.param(
        '{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":0.03,"tolerance":0.1,"time_limit":5}',
        id="duplicate_keys",
    ),
    pytest.param(
        '{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":NaN,"time_limit":5}',
        id="nan_number",
    ),
    pytest.param(
        '{"rig":"arm_reach","goal":"reach","target":[Infinity,0,0.3],"tolerance":0.03,"time_limit":5}',
        id="infinity_number",
    ),
    pytest.param(
        '{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":0.03,"time_limit":1' + "0" * 400 + "}",
        id="huge_int_overflow",
    ),
    pytest.param(
        '{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":0.03,"time_limit":1' + "0" * 5000 + "}",
        id="int_over_digit_limit",
    ),
    pytest.param("[1, 2, 3]", id="non_object_list"),
    pytest.param("null", id="non_object_null"),
]


@pytest.mark.parametrize("raw_spec", INVALID_SPEC_TEXTS)
def test_spec_check_invalid_object_matches_cli_reason(srv, tmp_path, capsys, raw_spec):
    rc, _, cli_err = _cli_spec_check(tmp_path, raw_spec, capsys)
    assert rc == 2 and cli_err.startswith("spec invalid: ")
    expected_reason = cli_err.strip().removeprefix("spec invalid: ")

    # Send raw spec value directly as JSON inside {"spec": <raw_spec>}
    raw_body = ('{"spec":' + raw_spec + "}").encode("utf-8")
    status, headers, body = post(srv, path="/api/spec/check", body=raw_body)
    assert status == 400
    assert headers["content-type"] == "application/json"
    data = json.loads(body)
    assert data["valid"] is False
    assert data["error"] == expected_reason


@pytest.mark.parametrize("raw_spec", [*INVALID_SPEC_TEXTS, pytest.param("not json at all", id="malformed_json_str")])
def test_spec_check_invalid_string_matches_cli_reason(srv, tmp_path, capsys, raw_spec):
    rc, _, cli_err = _cli_spec_check(tmp_path, raw_spec, capsys)
    assert rc == 2 and cli_err.startswith("spec invalid: ")
    expected_reason = cli_err.strip().removeprefix("spec invalid: ")

    raw_body = json.dumps({"spec": raw_spec}).encode("utf-8")
    status, _, body = post(srv, path="/api/spec/check", body=raw_body)
    assert status == 400
    data = json.loads(body)
    assert data["valid"] is False
    assert data["error"] == expected_reason


# ---- No file paths accepted ------------------------------------------------------------------------------------

def test_spec_check_rejects_file_paths_and_never_reads_disk(srv, tmp_path):
    valid_file = tmp_path / "valid_spec.json"
    valid_file.write_text(json.dumps(ARM_GOOD), encoding="utf-8")
    fifo = tmp_path / "hang_spec.json"
    os.mkfifo(fifo)

    # Path-like field names are rejected as unknown fields without echoing the path
    for key in ("path", "file", "spec_path", "filename", "url"):
        st, _, body = post(srv, path="/api/spec/check", body=json.dumps({key: str(valid_file)}).encode("utf-8"))
        assert st == 400
        assert json.loads(body) == {"error": "unknown field"}
        assert str(valid_file) not in body.decode("utf-8")

        st2, _, body2 = post(
            srv,
            path="/api/spec/check",
            body=json.dumps({"spec": ARM_GOOD, key: str(valid_file)}).encode("utf-8"),
        )
        assert st2 == 400
        assert json.loads(body2) == {"error": "unknown field"}
        assert str(valid_file) not in body2.decode("utf-8")

    # Passing an existing valid file path or FIFO path as the "spec" string must NOT read from disk
    for p in (valid_file, fifo, Path("/etc/passwd")):
        st, _, body = post(srv, path="/api/spec/check", body=json.dumps({"spec": str(p)}).encode("utf-8"))
        assert st == 400
        data = json.loads(body)
        assert data["valid"] is False
        assert data["error"].startswith("invalid JSON:")
        assert str(p) not in body.decode("utf-8")


# ---- Envelope validation & guards (WEB_FIRST section 4) --------------------------------------------------------

@pytest.mark.parametrize(
    "raw_body, expected_error",
    [
        (b"", "bad request"),
        (b"not json", "bad request"),
        (b"[]", "bad request"),
        (b'"str"', "bad request"),
        (b"123", "bad request"),
        (b"null", "bad request"),
        (b"\xff\xfe", "bad request"),
        (b'{"spec": {},}', "bad request"),
        (b'{"spec": {}} trailing', "bad request"),
        (b'{"spec": {}, "spec": {}}', "bad request"),
        (b'{"a":' * 20, "bad request"),
        (b"{}", "missing spec"),
        (b'{"extra": 1}', "unknown field"),
    ],
)
def test_spec_check_envelope_rejections(srv, raw_body, expected_error):
    st, _, body = post(srv, path="/api/spec/check", body=raw_body)
    assert st == 400
    assert json.loads(body) == {"error": expected_error}


def test_spec_check_post_guards_headers_and_methods(srv):
    port = srv.server_address[1]
    valid_body = json.dumps({"spec": ARM_GOOD}).encode("utf-8")

    # Host allowlist
    assert post(srv, path="/api/spec/check", body=valid_body, host="evil.example")[0] == 403
    assert post(srv, path="/api/spec/check", body=valid_body, host=None)[0] == 403

    # Exact Origin
    assert post(srv, path="/api/spec/check", body=valid_body, origin=None)[0] == 403
    assert post(srv, path="/api/spec/check", body=valid_body, origin="http://evil.example")[0] == 403

    # Content-Type
    assert post(srv, path="/api/spec/check", body=valid_body, ctype=None)[0] == 415
    assert post(srv, path="/api/spec/check", body=valid_body, ctype="text/plain")[0] == 415

    # CSRF token
    for bad_csrf in (None, "", "wrong", "0" * 64):
        assert post(srv, path="/api/spec/check", body=valid_body, csrf=bad_csrf)[0] == 403

    # Query string rejected
    assert post(srv, path="/api/spec/check?foo=bar", body=valid_body)[0] == 400

    # Body cap (64 KiB)
    big_body = b'{"spec":"' + (b"x" * BIG) + b'"}'
    assert post(srv, path="/api/spec/check", body=big_body)[0] == 413

    # Bad HTTP methods & subpaths
    assert req(srv, "GET", "/api/spec/check")[0] == 404
    assert req(srv, "HEAD", "/api/spec/check")[0] == 404
    for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
        assert req(srv, method, "/api/spec/check")[0] == 405
    assert post(srv, path="/api/spec/check/", body=valid_body)[0] == 404
    assert post(srv, path="/api/spec/check/extra", body=valid_body)[0] == 404

    # Security headers and no CORS on valid and invalid responses
    for payload in (valid_body, b"{}"):
        _, h, _ = post(srv, path="/api/spec/check", body=payload, origin=f"http://127.0.0.1:{port}")
        assert "default-src 'self'" in h["content-security-policy"]
        assert "unsafe-inline" not in h["content-security-policy"]
        assert h["x-content-type-options"] == "nosniff"
        assert h["cache-control"] == "no-store"
        assert h["referrer-policy"] == "no-referrer"
        assert h["x-frame-options"] == "DENY"
        assert h["cross-origin-resource-policy"] == "same-origin"
        assert "access-control-allow-origin" not in h


@pytest.mark.parametrize(
    "path",
    [
        "/api/runs",
        f"/api/runs/{'a' * 48}/cancel",
        "/api/spec/check",
        "/api/export/lerobot",
    ],
)
def test_every_api_post_route_rejects_missing_csrf(srv, path):
    assert post(srv, path=path, csrf=None)[0] == 403
    assert post(srv, path=path, csrf="wrong")[0] == 403


def test_spec_check_never_echoes_secret_canaries_or_tracebacks(srv, monkeypatch, capsys):
    canary_hdr = "sk-ant-CANARY-SPEC-HDR-12345"
    canary_body = "sk-ant-CANARY-SPEC-BODY-67890"
    st, _, body = post(
        srv,
        path="/api/spec/check",
        body=json.dumps({"spec": {**ARM_GOOD, "rig": canary_body}}).encode("utf-8"),
        extra={"X-Api-Key": canary_hdr},
    )
    assert st == 400
    text = body.decode("utf-8")
    assert canary_hdr not in text
    assert canary_body not in text

    # Malformed body with canary does not echo
    st2, _, body2 = post(srv, path="/api/spec/check", body=f"CANARY<script>{canary_body}".encode("utf-8"))
    assert st2 == 400
    assert canary_body not in body2.decode("utf-8") and b"<script>" not in body2

    # Unexpected internal error returns fixed 500 with no traceback leak
    boom_secret = "CANARY_SPEC_BOOM_99999"
    monkeypatch.setattr(webapi_mod, "spec_check_response", lambda _raw: (_ for _ in ()).throw(RuntimeError(boom_secret)))
    st3, hdrs3, body3 = post(srv, path="/api/spec/check", body=json.dumps({"spec": ARM_GOOD}).encode("utf-8"))
    assert st3 == 500
    assert json.loads(body3) == {"error": "server error"}
    assert boom_secret not in body3.decode("utf-8")
    assert hdrs3["x-content-type-options"] == "nosniff"

    err = capsys.readouterr().err
    for secret in (canary_hdr, canary_body, boom_secret, "Traceback"):
        assert secret not in err

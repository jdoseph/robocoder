"""POST /api/spec/preview and GET /api/spec/preview/<token>/<file> (docs/TASKGEN.md section 5, TG8)."""
from __future__ import annotations

import io
import json
import threading

import pytest
from PIL import Image

from robocoder import menagerie, specpreview, webapi
from robocoder.serve import make_server
from robocoder.spec import GATE_SEEDS, CustomTaskSpec, SpecError, render_english, spec_hash
from tests.test_serve import BIG, post, req
from tests.test_serve_spec import ARM_GOOD, PUSH_GOOD, root, srv  # noqa: F401  fixtures
from tests.test_spec_draft import GO2, robots  # noqa: F401  robots is a fixture

PATH = "/api/spec/preview"
KEY = "sk-ant-api03-PREVIEWCANARY0123456789abcdef"


@pytest.fixture(autouse=True)
def clean():
    yield
    specpreview.PREVIEWS.clear()


@pytest.fixture()
def drawn(monkeypatch):
    """Specs that would be drawn; nothing is simulated or rendered."""
    specs = []

    def fake(spec, **_):
        specs.append(spec)
        return specpreview.Preview("ab" * 24, None, {"seeds": 5, "passed_zero": 0})

    monkeypatch.setattr(webapi, "render_preview", fake, raising=False)
    return specs


def preview(srv, body, **kw):  # noqa: F811
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    status, _, out = post(srv, path=PATH, body=raw, **kw)
    return status, json.loads(out)


def test_preview_is_drawn_and_its_three_files_are_served(srv, root):  # noqa: F811
    status, reply = preview(srv, {"spec": {**PUSH_GOOD, "tolerance": 0.04}})
    assert status == 200
    spec = CustomTaskSpec.from_json(json.dumps({**PUSH_GOOD, "tolerance": 0.04}))
    token = reply.pop("token")
    assert reply == {"valid": True, "english": render_english(spec), "spec_hash": spec_hash(spec), "spec": spec.to_dict(),
                     "task_id": f"custom_{spec_hash(spec)[:12]}", "gate": {"seeds": len(GATE_SEEDS), "passed_zero": 0}}
    for name, ctype, kind in (("still.png", "image/png", "PNG"), ("do_nothing.gif", "image/gif", "GIF"), ("contact_sheet.png", "image/png", "PNG")):
        status, headers, data = req(srv, "GET", f"{PATH}/{token}/{name}")
        assert (status, headers["content-type"], headers["cache-control"]) == (200, ctype, "no-store")
        assert Image.open(io.BytesIO(data)).format == kind
        status, headers, body = req(srv, "HEAD", f"{PATH}/{token}/{name}")
        assert (status, headers["content-length"], body) == (200, str(len(data)), b"")
    for bad in (f"{token}/secret.txt", f"{token}/../still.png", f"{token}/still.png/", f"{token}/%73till.png", f"{token}/still.png%0a", token,
                f"{token.upper()}x/still.png", f"{'0' * 48}/still.png"):
        assert req(srv, "GET", f"{PATH}/{bad}")[0] == 404, bad
    assert req(srv, "GET", f"{PATH}/{token}/still.png", host="evil.example")[0] == 403
    assert req(srv, "GET", f"{PATH}/{token}/still.png", {"Origin": "http://evil.example"})[0] == 403
    assert post(srv, path=f"{PATH}/{token}/still.png")[0] == 404
    assert list((root / "results").iterdir()) == []  # nothing is saved


@pytest.mark.parametrize("body, error", [
    ({"spec": {**ARM_GOOD, "tolerance": 5.0}}, "tolerance 5.0 out of range"),
    ({"spec": {**ARM_GOOD, "rig": KEY}}, "[REDACTED]"),
    ({"spec": {**ARM_GOOD, "check": {"op": "any", "terms": [
        {"op": "reached", "subject": "ee", "at": "target", "tol": 0.03},
        {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": 2.0}]}}}, "trivially satisfied"),
    ({"spec": "{"}, "invalid JSON"), ({"spec": None}, "spec must be a JSON object"),
    ({}, "missing spec"), ({"spec": ARM_GOOD, "drafter": "anthropic"}, "unknown field"),
])
def test_a_bad_spec_gets_the_reason(srv, body, error):  # noqa: F811
    status, reply = preview(srv, body)
    assert status == 400 and error in reply["error"] and KEY not in reply["error"]
    assert len(specpreview.PREVIEWS) == 0


def test_a_scene_that_diverges_while_drawing_is_a_bad_spec(srv, monkeypatch):  # noqa: F811
    def diverges(spec, **_):
        raise SpecError("unstable scene")
    monkeypatch.setattr(webapi, "render_preview", diverges, raising=False)
    assert preview(srv, {"spec": ARM_GOOD}) == (400, {"valid": False, "error": "unstable scene"})


def test_without_gl_the_checked_spec_still_comes_back(srv, monkeypatch):  # noqa: F811
    def no_gl(*_a, **_k):
        raise RuntimeError("no EGL display in /home/someone")
    monkeypatch.setattr(specpreview.render.mujoco, "Renderer", no_gl)
    status, reply = preview(srv, {"spec": ARM_GOOD})
    assert (status, reply["token"], reply["gate"]["passed_zero"]) == (200, None, 0)
    assert reply["spec_hash"] == spec_hash(CustomTaskSpec.from_json(json.dumps(ARM_GOOD)))
    assert reply["preview_error"] == "the task is valid, but its pictures could not be drawn on this server"


def test_one_preview_at_a_time_and_spec_checks_go_on(srv, monkeypatch, drawn):  # noqa: F811
    entered, release = threading.Event(), threading.Event()
    fake = webapi.render_preview

    def slow(spec, **_):
        entered.set()
        assert release.wait(30)
        return fake(spec)

    monkeypatch.setattr(webapi, "render_preview", slow)
    first = []
    t = threading.Thread(target=lambda: first.append(preview(srv, {"spec": ARM_GOOD})))
    t.start()
    try:
        assert entered.wait(30)
        assert preview(srv, {"spec": ARM_GOOD}) == (429, {"error": "another preview is being drawn; try again in a moment"})
        assert post(srv, path="/api/spec/check", body=json.dumps({"spec": ARM_GOOD}).encode())[0] == 200
    finally:
        release.set()
        t.join()
    assert first[0][0] == 200
    assert preview(srv, {"spec": ARM_GOOD})[0] == 200  # the lock is free again


@pytest.mark.parametrize("kw, status", [
    ({"host": "evil.example"}, 403), ({"origin": None}, 403), ({"origin": "http://evil.example"}, 403),
    ({"csrf": None}, 403), ({"csrf": "0" * 64}, 403), ({"ctype": "text/plain"}, 415), ({"ctype": None}, 415),
])
def test_guards(srv, drawn, kw, status):  # noqa: F811
    assert preview(srv, {"spec": ARM_GOOD}, **kw)[0] == status
    assert drawn == []


def test_guards_on_the_body_and_method(srv, drawn):  # noqa: F811
    assert preview(srv, b" " * (BIG + 1)) == (413, {"error": "payload too large"})
    for raw in (b"", b"[]", b"{", b"\xff", b'{"spec":' + b"[" * 30000 + b"]" * 30000 + b"}"):
        assert preview(srv, raw)[0] == 400
    assert post(srv, path=PATH + "?x=1", body=json.dumps({"spec": ARM_GOOD}).encode())[0] == 400
    assert req(srv, "GET", PATH)[0] == 404
    assert drawn == []


@pytest.mark.parametrize("non_loopback", [False, True])
def test_a_robot_is_used_only_when_downloaded_and_never_downloaded(root, robots, tmp_path, monkeypatch, non_loopback):  # noqa: F811
    server = make_server(root=root, port=0, allow_non_loopback=non_loopback)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        status, reply = preview(server, {"spec": GO2})
        assert status == 200 and len(reply["token"]) == 48
        monkeypatch.delenv(menagerie.ROOT_ENV)
        monkeypatch.setenv(menagerie.CACHE_ENV, str(tmp_path / "cache"))
        monkeypatch.setattr(menagerie.MenagerieStore, "ensure", lambda *_: pytest.fail("download"))
        status, reply = preview(server, {"spec": {**GO2, "tolerance": 0.25}})  # GO2 itself is still compiled in memory
        assert status == 400 and "Menagerie robot unitree_go2 is not downloaded" in reply["error"]
        assert not (tmp_path / "cache").exists()
    finally:
        server.shutdown()
        server.server_close()

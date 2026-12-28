"""Browser runs draw a clip of each attempt and serve it, or say why there is none (#138)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from robocoder import runs
from tests.fake_llm import FakeTransport
from tests.test_serve import req
from tests.test_serve_runs import BODY, mk, sse, start_run  # noqa: F401  (mk is a fixture)

REPO = Path(__file__).resolve().parents[1]
DEMO = {"agent": "scripted", "task_id": "cartpole_balance"}


def finished(srv, body=DEMO):
    status, d = start_run(srv, body=body, key=None)
    assert status == 202
    return d["run_id"], [e for _, kind, e in sse(srv, d["run_id"]) if kind == "attempt_finished"]


@pytest.fixture()
def encoder(monkeypatch):
    """An MP4 without ffmpeg, which CI does not have."""
    def encode(report, dest, chosen=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\0\0\0\x20ftypisom moov " + dest.name.encode())
        return True
    monkeypatch.setattr("robocoder.loop.make_clip", encode)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_real_clip_is_an_mp4(mk):
    srv = mk(FakeTransport())
    run_id, [ev] = finished(srv)
    data = req(srv, "GET", f"/api/runs/{run_id}/clips/1")[2]
    assert ev["clip"] == 1 and "no_clip" not in ev and data[4:8] == b"ftyp" and b"moov" in data


def test_a_demo_run_has_a_clip_that_the_server_sends(mk, encoder):
    srv = mk(FakeTransport())
    run_id, [ev] = finished(srv)
    assert (ev["clip"], ev["clip_seed"], ev["clip_seed_passed"]) == (1, 0, False) and "no_clip" not in ev
    status, headers, data = req(srv, "GET", f"/api/runs/{run_id}/clips/1")
    assert status == 200 and {k.lower(): v for k, v in dict(headers).items()}["content-type"] == "video/mp4"
    assert data[4:8] == b"ftyp" and b"moov" in data
    for sent, status, got in (("bytes=4-7", 206, b"ftyp"), ("bytes=4-", 206, data[4:]), ("bytes=0-999999", 206, data),
                              ("bytes=7-4", 200, data), (f"bytes={len(data)}-", 200, data), ("bytes=-5", 200, data)):  # a video needs the first two to seek
        reply = req(srv, "GET", f"/api/runs/{run_id}/clips/1", {"Range": sent})
        assert (reply[0], reply[2]) == (status, got), sent
    for path in (f"/api/runs/{run_id}/clips/2", f"/api/runs/{'0' * 48}/clips/1", f"/api/runs/{run_id}/clips/..%2f1"):
        assert req(srv, "GET", path)[0] == 404, path


def test_every_trial_has_its_own_clip(mk, encoder):
    srv = mk(FakeTransport())
    run_id, evs = finished(srv, {"agent": "scripted", "tasks": ["cartpole_balance", "arm_reach"]})
    assert [(e["task"], e["clip"]) for e in evs] == [("cartpole_balance", 1), ("arm_reach", 2)]
    first, second = (req(srv, "GET", f"/api/runs/{run_id}/clips/{n}")[2] for n in (1, 2))
    assert first != second


def test_a_failed_drawing_names_the_reason_and_the_next_step(mk, monkeypatch):
    def no_gl(*args, **kwargs):
        raise ImportError("Cannot initialize a EGL device display.")
    monkeypatch.setattr("robocoder.render.mujoco.Renderer", no_gl)
    srv = mk(FakeTransport())
    run_id, [ev] = finished(srv)
    assert "clip" not in ev and ev["passed"] is False and ev["message"]  # it is graded as usual
    assert "graphics driver" in ev["no_clip"]["headline"] and ev["no_clip"]["fix"]
    assert "Cannot initialize a EGL device display" in ev["no_clip"]["detail"]
    assert req(srv, "GET", f"/api/runs/{run_id}/clips/1")[0] == 404


def test_without_an_mp4_the_animated_gif_is_sent_with_the_reason(mk, monkeypatch):
    def cut_short(report, dest, chosen=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\0\0\0\x20ftypisom")
        return False
    monkeypatch.setattr("robocoder.loop.make_clip", cut_short)
    srv = mk(FakeTransport())
    run_id, [ev] = finished(srv)
    assert (ev["clip"], ev["clip_gif"], ev["clip_seed"]) == (1, True, 0) and ev["no_clip"]["fix"]
    status, headers, data = req(srv, "GET", f"/api/runs/{run_id}/clips/1")
    assert (status, headers["content-type"], data[:4]) == (200, "image/gif", b"GIF8")


@pytest.mark.parametrize("gl, error, headline, fix", [
    ("disable", "AttributeError: module 'gl_context' has no attribute 'GLContext'", "turned off", "without MUJOCO_GL"),
    ("egl", "ImportError: Cannot initialize a EGL device display.", "graphics driver", "libegl1"),
    ("egl", "RuntimeError: The MUJOCO_EGL_DEVICE_ID environment variable must be an integer", "MUJOCO_EGL_DEVICE_ID", "without MUJOCO_EGL_DEVICE_ID"),
    ("glfw", "FatalError: gladLoadGL error", "graphics driver", "MUJOCO_GL"),
    ("egl", "OSError: [Errno 28] No space left on device", "could not be drawn", "details"),
])
def test_each_reason_has_its_own_words(monkeypatch, gl, error, headline, fix):
    monkeypatch.setenv("MUJOCO_GL", gl)
    monkeypatch.setattr(sys, "platform", "linux")
    said = runs.explain_no_clip(error)
    assert headline in said["headline"] and fix in said["fix"] and said["detail"] == error


def test_a_controller_that_never_ran_has_nothing_to_show(mk):
    srv = mk(FakeTransport(codes=("def broken(:\n",)))
    status, d = start_run(srv, body={**BODY, "max_attempts": 1})
    assert status == 202
    [ev] = [e for _, kind, e in sse(srv, d["run_id"]) if kind == "attempt_finished"]
    assert "SyntaxError" in ev["message"]
    assert "stopped before its first step" in ev["no_clip"]["headline"] and ev["no_clip"]["detail"] == ""


def test_the_detail_has_no_directories_of_the_server():
    said = runs.explain_no_clip("OSError: [Errno 28] No space left on device: '/home/someone/.robocoder/x y/episode.gif'")
    assert said["detail"] == "OSError: [Errno 28] No space left on device: 'episode.gif'"


def test_a_missing_ffmpeg_is_named(monkeypatch):
    monkeypatch.setattr(runs.shutil, "which", lambda name: None)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)  # not installed
    said = runs.explain_no_clip(None)
    assert "no ffmpeg" in said["headline"] and "sudo apt install ffmpeg" in said["fix"]


def test_an_imageio_ffmpeg_without_its_binary_is_no_ffmpeg(monkeypatch):
    def get_ffmpeg_exe():
        raise RuntimeError("No ffmpeg exe could be found.")

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", SimpleNamespace(get_ffmpeg_exe=get_ffmpeg_exe))
    monkeypatch.setattr(runs.shutil, "which", lambda name: None)
    assert "no ffmpeg" in runs.explain_no_clip(None)["headline"]
    monkeypatch.setattr(runs.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    assert "could not be made" in runs.explain_no_clip(None)["headline"]


CHILD = """
import sys, threading
from pathlib import Path
import mujoco.egl
from robocoder import render
from robocoder.serve import make_server
entered, inside, real, close = threading.Event(), [], render.draw_frames, mujoco.egl._terminate_display
def draw(model, snaps, indices):
    inside.append(1)
    try:
        real(model, snaps, indices[:1])  # the display is open now
        entered.set()
        return real(model, snaps, indices * 5)
    finally:
        inside.pop()
def terminate():
    print("display closed, still drawing:", len(inside), flush=True)
    close()
render.draw_frames, mujoco.egl._terminate_display = draw, terminate
server = make_server(root=Path(sys.argv[1]), render=True)
server.manager.start({"agent": "scripted", "task_id": "cartpole_balance"}, None)
assert entered.wait(60)
server.server_close()
"""


@pytest.mark.skipif(os.environ.get("MUJOCO_GL") != "egl", reason="about the EGL display")
def test_exit_waits_for_the_drawing_before_the_display_is_closed(tmp_path):
    """MuJoCo's exit hook closes the display. It is registered with the first renderer, so it would run before ours."""
    p = subprocess.run([sys.executable, "-c", CHILD, str(tmp_path)], capture_output=True, text=True, timeout=90,
                       env={**os.environ, "PYTHONPATH": str(REPO)}, cwd=tmp_path)
    assert (p.returncode, p.stdout, p.stderr) == (0, "display closed, still drawing: 0\n", "")

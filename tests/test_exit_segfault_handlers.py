"""#125: an HTTP handler thread still inside MuJoCo when the interpreter finalizes segfaults the process (exit 139).

Same mechanism as tests/test_exit_segfault.py (the run worker), but for the handlers that run native code themselves."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from robocoder import webapi
from tests.test_serve_export import save_run
from tests.test_serve_spec import ARM_GOOD

REPO = Path(__file__).resolve().parent.parent
# argv: root, request path, JSON body ("" = GET), name of the function that does the native work, how many requests, scripted
# transport (a model call that never ends). Its exit hook is registered before robocoder is imported, so it runs last.
CHILD = """
import atexit, json, sys, threading, time, urllib.request
from pathlib import Path
root, path, body, target, count, transport = sys.argv[1:7]
calls, inside = 0, 0
atexit.register(lambda: print("calls", calls, "inside", inside, flush=True))
from robocoder import export_lerobot, webapi
from robocoder.serve import make_server
owner = export_lerobot if target == "export_controller" else webapi
real, entered, lock = getattr(owner, target), threading.Event(), threading.Lock()

def spy(*args, **kwargs):
    global calls, inside
    with lock:
        calls, inside = calls + 1, inside + 1
    entered.set()
    try:
        return real(*args, **kwargs)
    except webapi.PreviewError as exc:
        print("not drawn:", exc, flush=True)
        raise
    finally:
        with lock:
            inside -= 1

def hang(*args):
    entered.set()
    time.sleep(600)

setattr(owner, target, spy)
server = make_server(root=Path(root), port=0, transport=hang if transport else None)
threading.Thread(target=server.serve_forever, daemon=True).start()

def send():
    base = "http://127.0.0.1:%d" % server.server_address[1]
    headers = {"Content-Type": "application/json", "Origin": base, "X-CSRF-Token": server.csrf}
    if transport:
        headers["X-Api-Key"] = "sk-ant-api03-EXITCANARY0123456789abcdef"
    try:
        urllib.request.urlopen(urllib.request.Request(base + path, data=body.encode() or None, headers=headers))
    except Exception:
        pass  # a traceback printed by this client thread during finalization could abort the process (134) by itself

for _ in range(int(count)):
    threading.Thread(target=send, daemon=True).start()
assert entered.wait(60)
time.sleep(float(sys.argv[7]))
server.server_close()
"""


def _statuses(p: subprocess.CompletedProcess) -> list[str]:
    """Reply codes from the access log. Exit waits for the log line too: a thread ended while it holds stderr aborts (134)."""
    return sorted(re.findall(r"^serve [A-Z]+ /api/\S+ (\d+)$", p.stderr, re.M))


def _exit_during(root: Path, path: str, body: dict | None, target: str, *, count: int = 1, transport: bool = False,
                 delay: float = 0.0) -> subprocess.CompletedProcess:
    argv = [str(root), path, json.dumps(body) if body else "", target, str(count), "1" if transport else "", str(delay)]
    return subprocess.run([sys.executable, "-c", CHILD, *argv], env={**os.environ, "PYTHONPATH": str(REPO)}, cwd=root,
                          capture_output=True, text=True, timeout=90)


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    for d in ("web", "results"):
        (tmp_path / d).mkdir()
    return tmp_path


def test_exit_during_spec_checks_never_segfaults(root: Path):
    """The crash is intermittent (about 1 exit in 3 before the fix), hence the repeats."""
    with ThreadPoolExecutor(3) as pool:
        done = list(pool.map(lambda i: _exit_during(root, "/api/spec/check", {"spec": ARM_GOOD}, "validate_gate", delay=i * 0.02),
                             range(12)))
    assert [(p.returncode, p.stdout.strip(), _statuses(p)) for p in done] == [(0, "calls 1 inside 0", ["200"])] * 12, done[0].stderr


@pytest.mark.parametrize("path, body, target", [
    ("/api/spec/draft", {"goal": "reach high"}, "draft"),
    ("/api/spec/preview", {"spec": ARM_GOOD}, "render_preview"),
    ("/api/export/lerobot", {"run_id": "abcd1234"}, "export_controller"),
    ("/api/tasks", None, "_registered_custom_tasks"),
])
def test_exit_waits_for_the_other_handlers_that_simulate(root: Path, path: str, body: dict | None, target: str):
    save_run(root, "abcd1234")
    registry = root / "results" / "custom_specs"
    registry.mkdir()
    for i in range(100):
        spec = webapi.CustomTaskSpec.from_json(json.dumps({**ARM_GOOD, "target": [0.5, 0.0, 0.3 + i / 1000]}))
        (registry / f"{webapi.custom_name(spec)}.json").write_text(spec.to_json(), encoding="utf-8")
    p = _exit_during(root, path, body, target)
    # 200: the exit hook of weakref.finalize must not delete the temporary directories of work that is still running
    assert (p.returncode, p.stdout.strip(), _statuses(p)) == (0, "calls 1 inside 0", ["200"]), p.stderr


def test_exit_waits_for_a_preview_before_the_display_is_closed(root: Path):
    """MuJoCo registers its exit hook, which closes the EGL display, when the first renderer is made: after ours, so it would run first."""
    with ThreadPoolExecutor(2) as pool:
        done = list(pool.map(lambda delay: _exit_during(root, "/api/spec/preview", {"spec": ARM_GOOD}, "render_preview", delay=delay),
                             [0.3, 0.6, 0.9, 1.2]))
    assert [(p.returncode, p.stdout.strip(), _statuses(p)) for p in done] == [(0, "calls 1 inside 0", ["200"])] * 4, done[0].stderr


def test_exit_does_not_run_the_spec_checks_that_wait_their_turn(root: Path):
    p = _exit_during(root, "/api/spec/check", {"spec": ARM_GOOD}, "validate_gate", count=5, delay=0.1)
    assert (p.returncode, p.stdout.strip(), _statuses(p)) == (0, "calls 1 inside 0", ["200"] + ["500"] * 4), p.stderr


def test_exit_does_not_wait_for_a_drafting_model_call(root: Path):
    t0 = time.monotonic()
    p = _exit_during(root, "/api/spec/draft", {"goal": "reach high", "drafter": "anthropic"}, "validate_gate", transport=True)
    assert (p.returncode, p.stdout.strip()) == (0, "calls 0 inside 0"), p.stderr
    assert time.monotonic() - t0 < webapi.EXIT_WAIT_S - 5


def test_native_code_is_loaded_before_the_first_request(root: Path):
    """Otherwise the first request imports MuJoCo in its handler thread, and an exit during that import crashes too."""
    code = ("import sys; from pathlib import Path; from robocoder.serve import make_server; "
            "make_server(root=Path(sys.argv[1])).server_close(); print('robocoder.webapi' in sys.modules, 'mujoco' in sys.modules)")
    p = subprocess.run([sys.executable, "-c", code, str(root)], env={**os.environ, "PYTHONPATH": str(REPO)},
                       capture_output=True, text=True, timeout=60)
    assert p.stdout.split() == ["True", "True"], p.stderr


def test_ctrl_c_on_robocoder_serve_during_a_spec_check():
    code = ("from robocoder import cli, webapi; real = webapi.validate_gate; "
            "webapi.validate_gate = lambda spec: (print('simulating', flush=True), real(spec))[1]; cli.main(['serve', '--port', '0'])")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, text=True,
                         env={**os.environ, "PYTHONPATH": str(REPO)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        base = re.search(r"http://[^/]+", p.stdout.readline())[0]
        csrf = json.load(urllib.request.urlopen(base + "/api/session"))["csrf"]
        request = urllib.request.Request(base + "/api/spec/check", data=json.dumps({"spec": ARM_GOOD}).encode(), headers={
            "Content-Type": "application/json", "Origin": base, "X-CSRF-Token": csrf})
        ThreadPoolExecutor(1).submit(urllib.request.urlopen, request)  # its reply may be cut off by the exit
        while (line := p.stdout.readline()) and line != "simulating\n":
            pass
        p.send_signal(signal.SIGINT)
        _, err = p.communicate(timeout=60)
    finally:
        p.kill()
    assert p.returncode == 0, err
    assert "Traceback" not in err
    assert "serve POST /api/spec/check 200" in err  # the exit waited for the check


def test_ctrl_c_while_a_request_is_handed_to_its_thread_does_not_close_its_connection():
    """#136: KeyboardInterrupt inside process_request() makes socketserver shut down the socket that the new thread replies on."""
    code = """
import signal, threading, time
from robocoder import cli, serve, webapi
real_gate, real_process, simulating = webapi.validate_gate, serve._Server.process_request, threading.Event()

def gate(spec):
    simulating.set()
    while not webapi.NATIVE_WORK._closed:  # the reply is written after the main thread has left the server loop
        time.sleep(0.01)
    return real_gate(spec)

def process_request(self, request, address):
    real_process(self, request, address)
    if checking.is_set():
        assert simulating.wait(60)
        signal.raise_signal(signal.SIGINT)

checking, real_json = threading.Event(), serve._Handler._json

def reply(self, status, payload):
    if self.path == "/api/session":
        checking.set()  # the next connection is the spec check
    return real_json(self, status, payload)

webapi.validate_gate, serve._Server.process_request, serve._Handler._json = gate, process_request, reply
raise SystemExit(cli.main(["serve", "--port", "0"]))
"""
    p = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, text=True,
                         env={**os.environ, "PYTHONPATH": str(REPO)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        base = re.search(r"http://[^/]+", p.stdout.readline())[0]
        csrf = json.load(urllib.request.urlopen(base + "/api/session"))["csrf"]
        request = urllib.request.Request(base + "/api/spec/check", data=json.dumps({"spec": ARM_GOOD}).encode(), headers={
            "Content-Type": "application/json", "Origin": base, "X-CSRF-Token": csrf})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                reply = json.load(response)
        except OSError as exc:
            reply = exc
        _, err = p.communicate(timeout=60)
    finally:
        p.kill()
    assert "Traceback" not in err, err
    assert p.returncode == 0 and "serve POST /api/spec/check 200" in err
    assert isinstance(reply, dict) and reply["valid"] is True, reply


def test_the_wait_is_bounded_and_new_work_is_refused():
    work = webapi.NativeWork()
    work.check()
    with work:
        t0 = time.monotonic()
        work.close(timeout=0.2)
        assert 0.15 < time.monotonic() - t0 < 5
        with pytest.raises(webapi.ShuttingDown):
            work.check()
        work.pause()
        t0 = time.monotonic()
        work.close(timeout=60)  # paused work is not waited for
        with pytest.raises(webapi.ShuttingDown):
            work.resume()
    work.close(timeout=60)  # the count is back to zero
    assert time.monotonic() - t0 < 30

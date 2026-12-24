"""Tests for `POST /api/export/lerobot` (web button for `robocoder export-lerobot`)."""
from __future__ import annotations

import io
import json
import tempfile
import threading
import zipfile
from pathlib import Path

import pytest

from robocoder import cli, webapi
from robocoder.export_lerobot import ExportError, validate_dataset
from robocoder.serve import make_server
from robocoder.tasks import get_task
from robocoder.types import AttemptRecord, RunResult
from tests.test_serve import BIG, post, req

URL = "/api/export/lerobot"
REF = get_task("so101_reach").reference_path.read_text(encoding="utf-8")
BAD = "def control(obs, t):\n    raise RuntimeError('boom')\n"


def save_run(root: Path, run_id: str, task: str = "so101_reach", codes: tuple[str, ...] = (BAD, REF)) -> None:
    attempts = [
        AttemptRecord(attempt=i + 1, passed=code == REF, failure_reasons=[], agent_seconds=1.0, eval_seconds=1.0,
                      message="", controller_code=code, diff_from_previous="")
        for i, code in enumerate(codes)
    ]
    run = RunResult(agent="fake", model="m", task=task, solved=True, attempts_used=len(codes), attempts=attempts,
                    total_wall_seconds=1.0, started_at="2026-12-24T00:00:00+00:00", harness_version="0.1.0",
                    git_commit=None, run_id=run_id)
    (root / "results" / f"2026-12-24_fake_{task}_{len(list((root / 'results').iterdir()))}.json").write_text(run.to_json())


@pytest.fixture()
def root(tmp_path: Path, monkeypatch) -> Path:
    for d in ("web", "results", "docs", "tmp"):
        (tmp_path / d).mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))  # so leftovers are visible
    return tmp_path


def _start(root: Path, **kw):
    server = make_server(root=root, port=0, **kw)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


@pytest.fixture()
def srv(root: Path):
    server = _start(root)
    yield server
    server.shutdown()
    server.server_close()


def export(srv, body, **kw):
    status, headers, data = post(srv, path=URL, body=json.dumps(body).encode(), **kw)
    return status, headers, data


def test_export_returns_the_same_dataset_as_the_cli(srv, root, tmp_path):
    save_run(root, "abcd1234")
    status, headers, data = export(srv, {"run_id": "abcd1234"})
    assert status == 200, data
    assert headers["content-type"] == "application/zip"
    assert headers["content-disposition"] == 'attachment; filename="so101_reach_abcd1234_lerobot.zip"'
    assert int(headers["content-length"]) == len(data)
    assert headers["cache-control"] == "no-store" and headers["x-content-type-options"] == "nosniff"

    top = "so101_reach_abcd1234_lerobot"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        assert all(n.startswith(top + "/") and ".." not in n for n in zf.namelist())
        zf.extractall(tmp_path / "web_ds")
    web_ds = tmp_path / "web_ds" / top
    assert validate_dataset(web_ds) == []

    # The last attempt's controller through the CLI gives byte-identical files.
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(REF, encoding="utf-8")
    cli_ds = tmp_path / "cli_ds"
    assert cli.main(["export-lerobot", str(ctrl), "--out", str(cli_ds)]) == 0
    files = lambda d: {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}  # noqa: E731
    assert files(web_ds) == files(cli_ds)

    assert list((root / "tmp").iterdir()) == []  # nothing left behind
    assert len(list((root / "results").iterdir())) == 1  # nothing written to results/


@pytest.mark.parametrize("body, status, error", [
    ({}, 400, "missing run_id"),
    ({"run_id": 7}, 400, "run_id must be a string"),
    ({"run_id": ""}, 400, "missing run_id"),
    ({"run_id": "abcd1234", "out": "/tmp/x"}, 400, "unknown field"),
    ({"run_id": "nope"}, 404, "no saved run with that id in results/"),
    ({"run_id": "cartpole"}, 400, "only so101_reach runs can be exported to LeRobot; this run is cartpole_balance"),
    ({"run_id": "empty"}, 400, "this run has no controller to export"),
])
def test_export_clear_errors(srv, root, body, status, error):
    save_run(root, "abcd1234")
    save_run(root, "cartpole", task="cartpole_balance")
    save_run(root, "empty", codes=())
    st, _, data = export(srv, body)
    assert (st, json.loads(data)) == (status, {"error": error})


def test_run_id_is_never_a_path(srv, root):
    save_run(root, "abcd1234")
    result = next((root / "results").glob("*.json"))
    for value in (str(result), result.stem, "../results/" + result.name, "/etc/passwd"):
        st, _, data = export(srv, {"run_id": value})
        assert st == 404 and value not in data.decode()


def test_odd_run_id_gets_a_safe_filename(srv, root):
    odd = 'a"/../\r\nX: y\u00e9'
    save_run(root, odd)
    st, headers, data = export(srv, {"run_id": odd})
    assert st == 200 and "x" not in headers
    assert headers["content-disposition"] == 'attachment; filename="so101_reach_a_X_y__lerobot.zip"'
    assert all(n.startswith("so101_reach_a_X_y__lerobot/") for n in zipfile.ZipFile(io.BytesIO(data)).namelist())


def test_exporter_reason_is_returned_without_host_paths_or_keys(srv, root, monkeypatch):
    save_run(root, "abcd1234")

    def fail(ctrl, out, **kw):
        raise ExportError(f"cannot write {out} from {ctrl} sk-ant-CANARY-EXPORT-12345")

    monkeypatch.setattr("robocoder.export_lerobot.export_controller", fail)
    st, _, data = export(srv, {"run_id": "abcd1234"})
    assert st == 400
    assert json.loads(data)["error"].startswith("cannot write ")
    assert str(root) not in data.decode() and "CANARY" not in data.decode()


def test_unexpected_failure_is_a_fixed_500_and_releases_the_lock(srv, root, monkeypatch, capsys):
    save_run(root, "abcd1234")
    with monkeypatch.context() as m:
        m.setattr("robocoder.export_lerobot.export_controller", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("BOOM")))
        st, _, data = export(srv, {"run_id": "abcd1234"})
    assert (st, json.loads(data)) == (500, {"error": "server error"})
    assert "BOOM" not in capsys.readouterr().err
    assert list((root / "tmp").iterdir()) == []
    assert export(srv, {"run_id": "abcd1234"})[0] == 200


def test_one_export_at_a_time(srv, root):
    save_run(root, "abcd1234")
    with webapi._EXPORT_LOCK:
        st, _, data = export(srv, {"run_id": "abcd1234"})
    assert (st, json.loads(data)) == (429, {"error": "another export is running; try again in a moment"})


def test_refused_on_a_non_loopback_server(root):
    save_run(root, "abcd1234")
    server = _start(root, allow_non_loopback=True)
    try:
        st, _, data = export(server, {"run_id": "abcd1234"})
    finally:
        server.shutdown()
        server.server_close()
    assert (st, json.loads(data)) == (403, {"error": "forbidden"})


def test_post_guards(srv, root):
    save_run(root, "abcd1234")
    body = {"run_id": "abcd1234"}
    assert export(srv, body, host="evil.example")[0] == 403
    assert export(srv, body, origin=None)[0] == 403
    assert export(srv, body, origin="http://evil.example")[0] == 403
    assert export(srv, body, ctype="text/plain")[0] == 415
    assert export(srv, body, csrf=None)[0] == 403
    assert export(srv, body, csrf="wrong")[0] == 403
    assert post(srv, path=URL, body=b"[]")[0] == 400
    assert post(srv, path=URL + "?run_id=abcd1234", body=json.dumps(body).encode())[0] == 400
    assert post(srv, path=URL, body=b'{"run_id":"' + b"x" * BIG + b'"}')[0] == 413
    assert req(srv, "GET", URL)[0] == 404
    assert req(srv, "PUT", URL)[0] == 405

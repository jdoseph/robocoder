"""`robocoder serve` static files: 404 only for a missing file, 403 for no permission, 500 for the rest (#128)."""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from tests.test_serve import req, root, srv  # noqa: F401  (fixtures)

not_as_root = pytest.mark.skipif(os.geteuid() == 0, reason="root can read a chmod 000 file")
URL = "/results/index.json"


def check(srv, path: str, status: int, error: str) -> None:
    for method in ("GET", "HEAD"):
        got, headers, body = req(srv, method, path)
        assert got == status, (method, path)
        assert headers["x-content-type-options"] == "nosniff" and headers["content-type"] == "application/json"
        assert body == b"" if method == "HEAD" else json.loads(body) == {"error": error}


def test_missing_file_is_404(srv, root: Path):
    (root / "results" / "index.json").unlink()
    (root / "results" / "gone.json").symlink_to("nowhere.json")
    for path in (URL, "/results/gone.json", "/results/no/such.json", "/web/index.html/x", "/results/" + "a" * 300):
        check(srv, path, 404, "not found")


@not_as_root
def test_unreadable_file_is_403(srv, root: Path):
    (root / "results" / "index.json").chmod(0)
    check(srv, URL, 403, "forbidden")


@not_as_root
def test_file_in_an_unreadable_directory_is_403(srv, root: Path):
    (root / "results").chmod(0)
    try:
        check(srv, URL, 403, "forbidden")
    finally:
        (root / "results").chmod(0o755)


@not_as_root
def test_unreadable_file_behind_the_path_checks_is_still_404(srv, root: Path):
    (root / "secret.txt").chmod(0)
    (root / "web" / ".hidden").chmod(0)
    (root / "web" / "dot.txt").symlink_to(".hidden")
    for path in ("/web/link.txt", "/web/.hidden", "/web/dot.txt", "/secret.txt"):
        check(srv, path, 404, "not found")


def test_symlink_loop_is_500(srv, root: Path):
    (root / "results" / "loop.json").symlink_to("loop.json")
    check(srv, "/results/loop.json", 500, "server error")


@pytest.mark.parametrize("code,status,error", [
    (errno.ENOENT, 404, "not found"), (errno.EACCES, 403, "forbidden"), (errno.EPERM, 403, "forbidden"),
    (errno.EIO, 500, "server error"), (errno.EMFILE, 500, "server error"),
])
def test_open_error_status(srv, root: Path, monkeypatch, code, status, error):
    real = Path.open

    def fail(self, *a, **kw):
        if self.name == "index.json":
            raise OSError(code, os.strerror(code))
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "open", fail)
    check(srv, URL, status, error)

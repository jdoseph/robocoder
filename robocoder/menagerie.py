"""On-demand MuJoCo Menagerie robots (docs/TASKGEN.md section 2): download, verify, cache. Stdlib only.

Nothing is published unless the archive matches the manifest's size and SHA-256 and every member is a plain file or
directory under ``<dir>/``. ``ROBOCODER_MENAGERIE_ROOT`` (a local checkout) turns the network off completely.
"""

from __future__ import annotations

import fcntl
import hashlib
import http.client
import lzma
import os
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from robocoder import menagerie_catalog as catalog

ROOT_ENV = "ROBOCODER_MENAGERIE_ROOT"
CACHE_ENV = "ROBOCODER_MENAGERIE_CACHE"
ALLOWED_HOSTS = frozenset({"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"})
TIMEOUT_S = 30.0
_CHUNK = 1 << 20
_BSD2 = ("redistribution and use in source and binary forms",)
_BSD3 = (*_BSD2, "neither the name")
LICENSE_PHRASES = {  # all must appear in LICENSE (lower case, whitespace collapsed)
    "Apache-2.0": ("apache license version 2.0",),
    "MIT": ("permission is hereby granted, free of charge",),
    "BSD-2-Clause": _BSD2,
    "BSD-3-Clause": _BSD3,
    "BSD-3-Clause-Clear": (*_BSD3, "no express or implied licenses to any party's patent rights"),
}


class MenagerieError(RuntimeError):
    """A robot could not be fetched or failed verification; nothing was published."""


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in ALLOWED_HOSTS:  # netloc: also refuses userinfo and ports
        raise MenagerieError(f"refusing to download from {parts.scheme}://{parts.hostname}")


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_https(url: str, *handlers: urllib.request.BaseHandler) -> Any:
    """Open an allowlisted HTTPS URL, ignoring proxy settings; every redirect hop is checked too."""
    _check_url(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirects, *handlers)
    return opener.open(url, timeout=TIMEOUT_S)


def cache_dir() -> Path:
    if override := os.environ.get(CACHE_ENV):
        return Path(override).expanduser().absolute()
    base = os.environ.get("XDG_CACHE_HOME") or "~/.cache"
    return Path(base).expanduser().absolute() / "robocoder" / "menagerie"


def _check_tree(tree: Path, robot: catalog.RobotEntry) -> None:
    for name in (robot.entry_xml, "LICENSE"):
        if not (tree / name).is_file():
            raise MenagerieError(f"{robot.robot_id}: {name} is missing")
    text = " ".join((tree / "LICENSE").read_text(encoding="utf-8", errors="replace").lower().split())
    if not all(phrase in text for phrase in LICENSE_PHRASES[robot.license]):
        raise MenagerieError(f"{robot.robot_id}: LICENSE does not look like {robot.license}")


class MenagerieStore:
    """Verified robot directories, laid out like a Menagerie checkout (``<robot_id>/<entry_xml>``)."""

    def __init__(self, fetch_fn: Callable[[str], Any] = open_https):
        self._fetch = fetch_fn  # url -> readable, closeable response

    def path(self, robot_id: str) -> Path | None:
        """The robot's directory if it is available without a download, else None."""
        robot = catalog.get_robot(robot_id)
        try:
            if root := os.environ.get(ROOT_ENV):
                tree = Path(root).expanduser().absolute() / robot.dir
                _check_tree(tree, robot)
                return tree
            tree = self._target(robot)
            return tree if (tree / ".complete").read_text(encoding="utf-8") == robot.sha256 else None
        except (OSError, ValueError, MenagerieError):
            return None

    def ensure(self, robot_id: str) -> Path:
        """The robot's directory, downloading and verifying it first if needed."""
        robot = catalog.get_robot(robot_id)
        if found := self.path(robot_id):
            return found
        if root := os.environ.get(ROOT_ENV):
            raise MenagerieError(f"no usable {robot_id} ({robot.entry_xml} and {robot.license} LICENSE) in "
                                 f"{ROOT_ENV}={root}; unset it to download")
        tmp = cache_dir() / "tmp"
        try:
            tmp.mkdir(parents=True, exist_ok=True)
            with open(tmp / f"{robot_id}.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if found := self.path(robot_id):  # another process fetched it while we waited
                    return found
                with tempfile.TemporaryDirectory(dir=tmp) as work:
                    return self._install(robot, Path(work))
        except (OSError, http.client.HTTPException, tarfile.TarError, lzma.LZMAError, EOFError) as e:
            raise MenagerieError(f"{robot_id}: fetch failed: {e}") from e

    @staticmethod
    def _target(robot: catalog.RobotEntry) -> Path:
        return cache_dir() / catalog.load_manifest().commit[:12] / robot.robot_id

    def _install(self, robot: catalog.RobotEntry, work: Path) -> Path:
        part = work / f"{robot.robot_id}.tar.xz.part"
        self._download(robot, part)
        tree = work / "stage" / robot.dir
        with tarfile.open(part, "r:xz") as tar:
            for m in tar.getmembers():
                top, *rest = m.name.split("/")
                if top != robot.dir or ".." in rest or not (m.isdir() or (m.isreg() and rest)):
                    raise MenagerieError(f"{robot.robot_id}: unsafe archive member {m.name!r}")
            tar.extractall(work / "stage", filter="data")
        _check_tree(tree, robot)
        (tree / ".complete").write_text(robot.sha256, encoding="utf-8")
        for base, dirs, files in os.walk(tree, topdown=False):
            for name in files:
                os.chmod(os.path.join(base, name), 0o444)
            for name in dirs:
                os.chmod(os.path.join(base, name), 0o555)

        target = self._target(robot)
        target.parent.mkdir(exist_ok=True)
        if target.exists():  # not .complete, or an older pin
            target.chmod(0o755)
            target.rename(work / "old")
        os.replace(tree, target)
        target.chmod(0o555)  # last: moving a directory needs write permission on it
        return target

    def _download(self, robot: catalog.RobotEntry, part: Path) -> None:
        limit = robot.download_bytes  # the manifest loader caps this at MAX_DOWNLOAD_BYTES (64 MiB)
        digest, size = hashlib.sha256(), 0
        with self._fetch(catalog.asset_url(robot.robot_id)) as resp, open(part, "wb") as out:
            while chunk := resp.read(_CHUNK):
                size += len(chunk)
                if size > limit:
                    raise MenagerieError(f"{robot.robot_id}: download is larger than {limit} bytes")
                digest.update(chunk)
                out.write(chunk)
        if size != robot.download_bytes:
            raise MenagerieError(f"{robot.robot_id}: got {size} bytes, expected {robot.download_bytes}")
        if digest.hexdigest() != robot.sha256:
            raise MenagerieError(f"{robot.robot_id}: SHA-256 mismatch: got {digest.hexdigest()}")

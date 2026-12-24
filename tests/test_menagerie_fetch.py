"""TG2: stdlib Menagerie fetcher + atomic cache (docs/TASKGEN.md section 2). Fake HTTPS transport, never the network."""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import stat
import tarfile
import threading
import time
import urllib.request
import urllib.response
from email.message import Message
from pathlib import Path

import pytest

from robocoder import menagerie
from robocoder import menagerie_catalog as mc

RID = "unitree_go2"
COMMIT12 = "c78175e250ba"
CDN = "https://release-assets.githubusercontent.com/x?sig=SECRET"
BSD3 = b"Redistribution and use in source and binary forms, with or\nwithout ...\nNeither the name of X nor ...\n"
GOOD = {f"{RID}/go2.xml": b"<mujoco/>", f"{RID}/LICENSE": BSD3, f"{RID}/assets/base.obj": b"mesh"}


def tar_xz(files: dict[str, bytes], *extra: tarfile.TarInfo) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o666
            tar.addfile(info, io.BytesIO(data))
        for info in extra:
            tar.addfile(info)
    return buf.getvalue()


def link(name: str, to: str, kind: bytes = tarfile.SYMTYPE) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, to
    return info


class FakeHTTPS(urllib.request.HTTPSHandler):
    """Canned responses under the real opener, so redirect and proxy handling are the shipped code."""

    def __init__(self, routes: dict[str, tuple[int, str | io.BufferedIOBase | bytes]]):
        super().__init__()
        self.routes, self.seen, self.hosts = routes, [], []

    def https_open(self, req):
        self.seen.append(req.full_url)
        self.hosts.append(req.host)
        status, body = self.routes[req.full_url]
        headers = Message()
        if 300 <= status < 400:
            headers["Location"], body = body, b""
        resp = urllib.response.addinfourl(io.BytesIO(body) if isinstance(body, bytes) else body, headers,
                                          req.full_url, status)
        resp.msg = "fake"
        return resp


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch) -> Path:
    def boom(*a, **k):
        raise AssertionError("tests must never touch the network")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.delenv("ROBOCODER_MENAGERIE_ROOT", raising=False)
    monkeypatch.setenv("ROBOCODER_MENAGERIE_CACHE", str(tmp_path / "cache"))
    return tmp_path / "cache"


@pytest.fixture
def serve(monkeypatch):
    """serve(body) pins `body` in a synthetic manifest and returns (store, transport)."""

    def make(body, *, size=None, sha256=None, redirect=CDN):
        raw = json.loads(mc.MANIFEST_PATH.read_text(encoding="utf-8"))
        raw["robots"][RID]["download_bytes"] = len(body) if size is None else size
        raw["robots"][RID]["sha256"] = sha256 or hashlib.sha256(body).hexdigest()
        manifest = mc.validate_manifest(raw)
        monkeypatch.setattr(mc, "load_manifest", lambda path=None: manifest)
        fake = FakeHTTPS({mc.asset_url(RID): (302, redirect), redirect: (200, body)})
        return menagerie.MenagerieStore(fetch_fn=lambda url: menagerie.open_https(url, fake)), fake

    return make


def assert_nothing_published(cache: Path, store) -> None:
    assert store.path(RID) is None
    assert not (cache / COMMIT12).exists() or not list((cache / COMMIT12).iterdir())
    assert [p.name for p in (cache / "tmp").iterdir()] == [f"{RID}.lock"]  # no partial download or stage left


def test_valid_archive_is_published_read_only_without_the_dir_prefix(cache, serve):
    store, fake = serve(tar_xz(GOOD))
    assert store.path(RID) is None
    got = store.ensure(RID)
    assert got == store.path(RID) == cache / COMMIT12 / RID
    assert (got / "go2.xml").read_bytes() == b"<mujoco/>"
    assert (got / "assets/base.obj").read_bytes() == b"mesh"
    assert (got / ".complete").is_file()
    assert not (got / RID).exists()
    for p in (got, *got.rglob("*")):
        assert stat.S_IMODE(p.stat().st_mode) == (0o555 if p.is_dir() else 0o444), p
    assert len(fake.seen) == 2
    assert [p.name for p in (cache / "tmp").iterdir()] == [f"{RID}.lock"]
    assert store.ensure(RID) == got and len(fake.seen) == 2  # cache hit: no second download


def test_extraction_uses_the_data_filter(serve, monkeypatch):
    seen, real = [], tarfile.TarFile.extractall
    monkeypatch.setattr(tarfile.TarFile, "extractall",
                        lambda self, *a, **k: (seen.append(k.get("filter")), real(self, *a, **k))[1])
    serve(tar_xz(GOOD))[0].ensure(RID)
    assert seen == ["data"]


def test_sha256_mismatch_is_rejected_before_the_archive_is_opened(cache, serve, monkeypatch):
    store, _ = serve(tar_xz(GOOD), sha256="0" * 64)
    monkeypatch.setattr(tarfile, "open", lambda *a, **k: pytest.fail("opened an unverified archive"))
    with pytest.raises(menagerie.MenagerieError, match="SHA-256"):
        store.ensure(RID)
    assert_nothing_published(cache, store)


@pytest.mark.parametrize("files, extra", [
    ({**GOOD, "other/evil.xml": b"x"}, []),
    ({**GOOD, f"{RID}_evil/x.xml": b"x"}, []),
    ({**GOOD, "top.txt": b"x"}, []),
    ({**GOOD, "/abs.txt": b"x"}, []),
    ({**GOOD, f"{RID}/../evil.txt": b"x"}, []),
    ({**GOOD, f"{RID}/../../../evil.txt": b"x"}, []),
    (GOOD, [link(f"{RID}/out", "../../../../etc")]),
    (GOOD, [link(f"{RID}/inside", "go2.xml")]),
    (GOOD, [link(f"{RID}/hard", f"{RID}/go2.xml", tarfile.LNKTYPE)]),
    (GOOD, [link(f"{RID}/fifo", "", tarfile.FIFOTYPE)]),
    (GOOD, [link(RID, "/tmp")]),
])
def test_unsafe_members_are_rejected(cache, serve, files, extra):
    store, _ = serve(tar_xz(files, *extra))
    with pytest.raises(menagerie.MenagerieError, match="archive member"):
        store.ensure(RID)
    assert_nothing_published(cache, store)
    assert not list(cache.parent.rglob("evil.txt"))


@pytest.mark.parametrize("target", [
    "https://evil.example/x.tar.xz",
    "http://github.com/x.tar.xz",
    "https://github.com.evil.example/x.tar.xz",
    "https://github.com@evil.example/x.tar.xz",
    "https://github.com:8443/x.tar.xz",
    "file:///etc/passwd",
])
def test_bad_redirect_is_rejected_without_a_request(cache, serve, target):
    store, fake = serve(tar_xz(GOOD), redirect=target)
    with pytest.raises(menagerie.MenagerieError, match="refusing|not allowed"):
        store.ensure(RID)
    assert fake.seen == [mc.asset_url(RID)]
    assert_nothing_published(cache, store)


def test_env_proxy_is_ignored(serve, monkeypatch):
    monkeypatch.setenv("https_proxy", "http://proxy.example:3128")
    store, fake = serve(tar_xz(GOOD))
    store.ensure(RID)
    assert fake.hosts == ["github.com", "release-assets.githubusercontent.com"]


class Endless(io.RawIOBase):
    sent = 0

    def readable(self):
        return True

    def read(self, n=-1):
        assert 0 < n <= 2**20 and self.sent <= mc.MAX_DOWNLOAD_BYTES + 2**20, "unbounded read"
        self.sent += n
        return b"\0" * n


@pytest.mark.parametrize("size", [1000, mc.MAX_DOWNLOAD_BYTES])
def test_oversized_body_is_cut_off(cache, serve, size):
    body = Endless()
    store, _ = serve(body, size=size, sha256="0" * 64)
    with pytest.raises(menagerie.MenagerieError, match="larger than"):
        store.ensure(RID)
    assert body.sent <= size + 2**20
    assert_nothing_published(cache, store)


def test_truncated_body_and_http_error_are_rejected(cache, serve):
    body = tar_xz(GOOD)
    store, _ = serve(body, size=len(body) + 1)
    with pytest.raises(menagerie.MenagerieError, match="expected"):
        store.ensure(RID)
    store, fake = serve(body)
    fake.routes[CDN] = (404, b"")
    with pytest.raises(menagerie.MenagerieError, match="404") as e:
        store.ensure(RID)
    assert "SECRET" not in str(e.value)  # signed CDN URLs stay out of messages
    assert_nothing_published(cache, store)


@pytest.mark.parametrize("files, match", [
    ({k: v for k, v in GOOD.items() if not k.endswith(".xml")}, "go2.xml"),
    ({k: v for k, v in GOOD.items() if not k.endswith("LICENSE")}, "LICENSE"),
    ({**GOOD, f"{RID}/LICENSE": b"All rights reserved."}, "BSD-3-Clause"),
])
def test_missing_entry_xml_or_wrong_license_is_rejected(cache, serve, files, match):
    store, _ = serve(tar_xz(files))
    with pytest.raises(menagerie.MenagerieError, match=match):
        store.ensure(RID)
    assert_nothing_published(cache, store)


def test_corrupt_archive_with_a_matching_hash_is_rejected(cache, serve):
    good = tar_xz({**GOOD, f"{RID}/big": os.urandom(50_000)})
    for body in (b"not an archive", good[:-20_000]):
        store, _ = serve(body)
        with pytest.raises(menagerie.MenagerieError):
            store.ensure(RID)
        assert_nothing_published(cache, store)


def test_tree_without_a_matching_complete_marker_is_replaced(cache, serve):
    store, fake = serve(tar_xz(GOOD))
    got = store.ensure(RID)
    for stale in ("", "0" * 64):
        (got / ".complete").chmod(0o644)
        (got / ".complete").write_text(stale)
        assert store.path(RID) is None
        assert store.ensure(RID) == got
        assert store.path(RID) == got
    assert len(fake.seen) == 6


def test_publish_is_one_atomic_rename(cache, serve, monkeypatch):
    store, _ = serve(tar_xz(GOOD))

    def crash(src, dst):
        assert (Path(src) / ".complete").is_file() and not Path(dst).exists()
        raise OSError("crash before the rename")

    monkeypatch.setattr(os, "replace", crash)
    with pytest.raises(menagerie.MenagerieError, match="crash before the rename"):
        store.ensure(RID)
    assert_nothing_published(cache, store)


def test_concurrent_callers_download_once(serve):
    store, fake = serve(tar_xz(GOOD))
    fetch = store._fetch
    store._fetch = lambda url: (time.sleep(0.3), fetch(url))[1]  # long enough for every thread to reach the lock
    got = []
    threads = [threading.Thread(target=lambda: got.append(store.ensure(RID))) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(got) == 6 and len(set(got)) == 1
    assert len(fake.seen) == 2


def test_default_cache_location_follows_xdg_then_home(monkeypatch, tmp_path):
    monkeypatch.setenv("ROBOCODER_MENAGERIE_CACHE", "")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert menagerie.cache_dir() == tmp_path / "xdg/robocoder/menagerie"
    monkeypatch.delenv("XDG_CACHE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert menagerie.cache_dir() == tmp_path / ".cache/robocoder/menagerie"


def test_local_root_is_used_without_network_or_cache(cache, serve, monkeypatch, tmp_path):
    root = tmp_path / "checkout"
    monkeypatch.setenv("ROBOCODER_MENAGERIE_ROOT", str(root))
    store, fake = serve(tar_xz(GOOD))
    assert store.path(RID) is None
    with pytest.raises(menagerie.MenagerieError, match="ROBOCODER_MENAGERIE_ROOT"):
        store.ensure(RID)
    (root / RID).mkdir(parents=True)
    (root / RID / "go2.xml").write_bytes(b"<mujoco/>")
    (root / RID / "LICENSE").write_bytes(BSD3)
    assert store.ensure(RID) == store.path(RID) == root / RID
    assert fake.seen == [] and not cache.exists()


def test_unknown_robot_is_refused(cache):
    with pytest.raises(mc.ManifestError, match="unknown"):
        menagerie.MenagerieStore().ensure("../evil")
    assert not cache.exists()

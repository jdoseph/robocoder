"""GET /api/menagerie and POST /api/menagerie/<robot_id>/fetch (docs/TASKGEN.md section 5, TG8). Never the network."""
from __future__ import annotations

import json
import threading

import pytest

from robocoder import menagerie, webapi
from robocoder import menagerie_catalog as mc
from robocoder.serve import make_server
from tests.test_menagerie_fetch import GOOD, RID, serve as pinned, tar_xz  # noqa: F401  pinned is a fixture
from tests.test_serve import post, req
from tests.test_serve_spec import root, srv  # noqa: F401  fixtures

LIST = "/api/menagerie"
FETCH = f"{LIST}/{RID}/fetch"


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.delenv(menagerie.ROOT_ENV, raising=False)
    monkeypatch.setenv(menagerie.CACHE_ENV, str(tmp_path / "cache"))
    monkeypatch.setattr(menagerie.MenagerieStore.__init__, "__defaults__", (lambda url: pytest.fail("network"),))
    return tmp_path / "cache"


@pytest.fixture()
def open_srv(root):  # noqa: F811
    server = make_server(root=root, port=0, allow_non_loopback=True)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture()
def use(pinned, monkeypatch):  # noqa: F811
    """use(body) makes the server download `body` over the fake transport, which is returned."""
    def make(body, **kw):
        store, fake = pinned(body, **kw)
        monkeypatch.setattr(webapi, "MenagerieStore", lambda: store)
        return fake
    return make


def robots(server):
    status, _, body = req(server, "GET", LIST)
    assert status == 200
    return {r["robot_id"]: r for r in json.loads(body)["robots"]}


def fetch(server, path=FETCH, **kw):
    status, _, body = post(server, path=path, **kw)
    return status, json.loads(body)


@pytest.mark.parametrize("name", ["srv", "open_srv"])
def test_the_list_is_the_manifest_and_downloads_nothing(request, name, cache):
    server = request.getfixturevalue(name)
    status, headers, body = req(server, "GET", LIST)
    assert (status, headers["cache-control"]) == (200, "no-store")
    reply = json.loads(body)
    assert set(reply) == {"repo", "commit", "robots"} and reply["commit"] == mc.load_manifest().commit
    assert [r["robot_id"] for r in reply["robots"]] == list(mc.robot_ids())
    go2 = mc.get_robot(RID)
    assert robots(server)[RID] == {
        "robot_id": RID, "rig": f"menagerie:{RID}", "display_name": "Unitree Go2", "category": "quadruped", "dof": 12,
        "license": "BSD-3-Clause", "attribution": go2.attribution, "license_url": go2.license_url,
        "download_bytes": go2.download_bytes, "cached": False}
    assert not cache.exists() and str(cache).encode() not in body
    assert req(server, "HEAD", LIST)[2] == b""
    assert req(server, "GET", LIST, host="evil.example")[0] == 403
    assert req(server, "GET", LIST, {"Origin": "http://evil.example"})[0] == 403


def test_fetch_downloads_once_and_the_list_says_cached(srv, use, cache):  # noqa: F811
    fake = use(body := tar_xz(GOOD))
    want = {"robot_id": RID, "cached": True, "sha256": mc.get_robot(RID).sha256, "bytes": len(body)}
    assert fetch(srv) == (200, want)
    assert (cache / mc.load_manifest().commit[:12] / RID / "go2.xml").is_file()
    assert [r for r, v in robots(srv).items() if v["cached"]] == [RID]
    assert len(fake.seen) == 2  # the release URL and its redirect
    assert fetch(srv) == (200, want) and len(fake.seen) == 2


def test_an_archive_that_is_not_the_pinned_one_is_refused(srv, use, cache):  # noqa: F811
    use(tar_xz(GOOD), sha256="0" * 64)
    status, reply = fetch(srv)
    assert status == 502 and "SHA-256 mismatch" in reply["error"]
    assert robots(srv)[RID]["cached"] is False


def test_a_failed_download_has_fixed_text(srv, monkeypatch, cache):  # noqa: F811
    def offline(url):
        raise OSError("no route from /home/someone")
    monkeypatch.setattr(webapi, "MenagerieStore", lambda: menagerie.MenagerieStore(fetch_fn=offline))
    status, reply = fetch(srv)
    assert (status, reply) == (502, {"error": "Unitree Go2 could not be downloaded. Check the server's internet connection and disk space, then try again."})


def test_a_local_checkout_without_the_robot_is_not_a_download(srv, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv(menagerie.ROOT_ENV, str(tmp_path / "nothing"))
    status, reply = fetch(srv)
    assert status == 409 and menagerie.ROOT_ENV in reply["error"] and str(tmp_path) not in reply["error"]


def test_non_loopback_never_fetches_but_shows_what_is_cached(srv, open_srv, use):  # noqa: F811
    fake = use(tar_xz(GOOD))
    assert fetch(open_srv) == (403, {"error": "forbidden"})
    assert fake.seen == [] and robots(open_srv)[RID]["cached"] is False
    assert fetch(srv)[0] == 200
    assert robots(open_srv)[RID]["cached"] is True
    assert fetch(open_srv)[0] == 403


@pytest.mark.parametrize("kw, status", [
    ({"host": "evil.example"}, 403), ({"origin": None}, 403), ({"origin": "http://evil.example"}, 403),
    ({"csrf": None}, 403), ({"csrf": "0" * 64}, 403), ({"ctype": "text/plain"}, 415), ({"ctype": None}, 415),
    ({"body": b"[]"}, 400), ({"body": b""}, 400), ({"body": b'{"url": "https://evil.example"}'}, 400), ({"path": FETCH + "?x=1"}, 400),
    ({"path": f"{LIST}/no_such_robot/fetch"}, 404), ({"path": f"{LIST}/../fetch"}, 404), ({"path": f"{LIST}/{RID}%0a/fetch"}, 404),
    ({"path": f"{LIST}/{RID}"}, 404), ({"path": LIST}, 404),
])
def test_guards(srv, use, kw, status):  # noqa: F811
    fake = use(tar_xz(GOOD))
    assert fetch(srv, **kw)[0] == status
    assert req(srv, "GET", FETCH)[0] == 404
    assert fake.seen == []

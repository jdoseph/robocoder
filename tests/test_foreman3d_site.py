"""The 3D foreman's static side: vendored three.js, how `robocoder serve` sends it, and the generated docs hero."""
import hashlib
import re
import threading
import urllib.request
from pathlib import Path

from robocoder.leaderboard import generate, render_html
from robocoder.serve import make_server

REPO = Path(__file__).resolve().parents[1]
VENDOR = REPO / "web" / "vendor" / "three"
SHA256 = {
    "BufferGeometryUtils.min.js": "42ef7220ee0a5dabcd5d54b1b323c82fca75a9a3cd5101c0bf1c95090a62cb87",
    "GLTFLoader.min.js": "7fd872d2a30c1300e3a658f8330dcd5c1f61ba1bed085b463a81ca7363a5f906",
    "OrbitControls.min.js": "7dc1ed995bffe5d21233d7bbce0f37e109348da77471700b7152d9aa776aa773",
    "SkeletonUtils.min.js": "6d724f7f55474178d24157fcb82c6abadcfa2e1d9bb8f87174236b23ae621e5c",
    "three.core.min.js": "05b2609338c76cd65daf74f3ac515bc9a5045e1b3b33edc07d8c9bd55250fa90",
    "three.module.min.js": "86bcee248b64f44bcfc23c331ae74619061957d59cab040171dcb6fb5900beb6",
}
TABLE = (["agent"], [["claude"]])


def test_vendored_three_is_pinned_and_complete() -> None:
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in VENDOR.glob("*.js")} == SHA256
    assert "MIT" in (VENDOR / "LICENSE").read_text(encoding="utf-8")
    for p in VENDOR.glob("*.js"):
        imports = re.findall(r'\bfrom ?"([^"]+\.js|three)"', p.read_text(encoding="utf-8"))
        assert all(i.startswith("./") and i[2:] in SHA256 for i in imports), (p.name, imports)


def test_serve_sends_the_modules_as_script_and_the_model(tmp_path: Path) -> None:
    (tmp_path / "web").symlink_to(REPO / "web")  # a temp root: a new server deletes its root's leftover playground runs
    server = make_server(root=tmp_path, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}/web/"
        for rel in ["foreman3d.js", *(f"vendor/three/{n}" for n in SHA256)]:
            with urllib.request.urlopen(base + rel, timeout=60) as r:
                assert r.headers["Content-Type"].startswith("text/javascript"), rel
        with urllib.request.urlopen(base + "mascot/foreman.glb", timeout=60) as r:
            assert r.read(4) == b"glTF"
    finally:
        server.shutdown()
        server.server_close()


def test_hero_is_rendered_below_the_preview_banner_with_a_png_that_needs_no_script() -> None:
    page = render_html(TABLE, TABLE, gate_text="PREVIEW: x", web_rel="../web")
    assert page.index("PREVIEW: x") < page.index('id="hero-foreman"') < page.index("<h1>Leaderboard</h1>")
    assert '<img src="../web/mascot/pose-three-quarter.png" alt="foreman, the robocoder robot"' in page
    assert 'import("../web/foreman3d.js")' in page
    hero_css = re.search(r"#hero-foreman\{([^}]*)\}", page).group(1)
    assert not re.search("background|shadow|border|overflow", hero_css)  # no box: he stands on the page


def test_no_hero_without_a_web_directory_to_load_it_from(tmp_path: Path) -> None:
    (tmp_path / "results").mkdir()
    generate(tmp_path / "results", tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html")
    page = (tmp_path / "docs" / "index.html").read_text(encoding="utf-8")
    assert "<h1>Leaderboard</h1>" in page and "foreman" not in page


def test_committed_docs_page_has_the_generated_hero(tmp_path: Path) -> None:
    hero = re.search(r'<header class="hero">.*?</header>', render_html(TABLE, TABLE, web_rel="../web"), re.S).group(0)
    assert hero in (REPO / "docs" / "index.html").read_text(encoding="utf-8")

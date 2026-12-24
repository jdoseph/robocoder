"""TG1: committed MuJoCo Menagerie manifest + license gate (docs/TASKGEN.md section 1-2). No network, no assets."""

from __future__ import annotations

import copy
import json
import socket
import tomllib
from pathlib import Path

import pytest

from robocoder import menagerie_catalog as mc

ROOT = Path(__file__).resolve().parents[1]
PINNED_COMMIT = "c78175e250ba36b0c131b8886bdce64eb77bb22a"
# Pins from docs/TASKGEN.md section 1 (verified against GitHub on 2026-12-20).
PINS = {
    "robotstudio_so101": ("8b739c94709abfe1", "cac3ad7d154ed40a174fad1bd75665abc30557218aa2c968ba97005a51a9c1eb", 4043624, "Apache-2.0"),
    "unitree_go2": ("739362ff4f2c5c32", "915d6c2e30ad38eeae2e72a5901ff9668689aeb0c82cbcd12f2be0561c4d7f82", 2742884, "BSD-3-Clause"),
    "booster_t1": ("7a6f2c731acf043e", "340eaf97fc3ce7dae0e7c04b4da651e37859b0c2368bb980e5dced2966837bb1", 1852996, "Apache-2.0"),
    "skydio_x2": ("cdb3cab593d09be6", "242cdf8727642a982c3f7ebddb637882e1651bb751128d26c4d391aaf8743fa9", 350368, "Apache-2.0"),
    "shadow_hand": ("8f85903630df9e07", "45ab14dae345a6732000c32a2a74722ee317481b63dfc04870299ed3d9e63e38", 531972, "Apache-2.0"),
}


@pytest.fixture
def raw() -> dict:
    return json.loads(mc.MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("TG1 manifest code must never touch the network")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)


def test_all_five_robots_load_with_pinned_commit_sha_and_license():
    m = mc.load_manifest()
    assert m.schema_version == 1
    assert m.repo == "google-deepmind/mujoco_menagerie"
    assert m.commit == PINNED_COMMIT
    assert set(m.robots) == set(PINS) == set(mc.robot_ids())
    for rid, (oid16, sha, size, lic) in PINS.items():
        r = mc.get_robot(rid)
        assert r.robot_id == r.dir == rid
        assert r.tree_oid.startswith(oid16) and len(r.tree_oid) == 40
        assert r.asset == f"{rid}-{oid16}.tar.xz"
        assert r.sha256 == sha
        assert r.download_bytes == size
        assert r.license == lic and lic in mc.ALLOWED_LICENSES
        assert r.license_url == f"https://github.com/google-deepmind/mujoco_menagerie/blob/{PINNED_COMMIT}/{rid}/LICENSE"
        assert r.attribution
        assert mc.asset_url(rid) == f"https://github.com/google-deepmind/mujoco_menagerie/releases/download/assets/{rid}-{oid16}.tar.xz"
    assert sum(r.download_bytes for r in m.robots.values()) == 9_521_844


def test_entry_facts_match_taskgen_table():
    so101, go2, t1, x2, hand = (mc.get_robot(r) for r in PINS)
    assert (so101.category, so101.entry_xml, so101.keyframe) == ("arm", "so101.xml", None)
    assert (go2.category, go2.entry_xml, go2.keyframe) == ("quadruped", "go2.xml", "home")
    assert (t1.category, t1.entry_xml, t1.keyframe) == ("humanoid", "t1.xml", "home")
    assert (x2.category, x2.entry_xml, x2.keyframe) == ("drone", "x2.xml", "hover")
    assert (hand.category, hand.entry_xml, hand.keyframe) == ("hand", "right_hand.xml", None)
    assert [r.actuators["count"] for r in (so101, go2, t1, x2, hand)] == [6, 12, 23, 4, 20]
    assert [r.actuators["type"] for r in (so101, go2, t1, x2, hand)] == ["position", "motor", "position", "motor", "position"]
    assert so101.subjects["ee"] == {"kind": "site", "name": "gripperframe"}
    assert t1.subjects["base"] == {"kind": "body", "name": "Trunk"}
    assert "stand" in t1.allowed_goals and "hover" in x2.allowed_goals
    for r in (so101, go2, t1, x2, hand):
        assert r.control_hz == 50
        expected = "position" if r.actuators["type"] == "position" else "effort"
        assert r.safety_defaults["control"] == expected


def test_manifest_is_small_and_ships_as_package_data():
    assert mc.MANIFEST_PATH == ROOT / "robocoder" / "menagerie_manifest.json"
    assert mc.MANIFEST_PATH.stat().st_size < 8 * 1024
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "*.json" in data["tool"]["setuptools"]["package-data"]["*"]


@pytest.mark.parametrize("lic", ["GPL-3.0-only", "GPL-2.0", "AGPL-3.0", "LGPL-2.1", "CC-BY-NC-4.0", "Proprietary", "apache-2.0", "", None, 7])
def test_rejects_non_permissive_or_unknown_license(raw, lic):
    raw["robots"]["unitree_go2"]["license"] = lic
    with pytest.raises(mc.ManifestError, match="unitree_go2.*license"):
        mc.validate_manifest(raw)


def test_rejects_missing_license(raw):
    del raw["robots"]["skydio_x2"]["license"]
    with pytest.raises(mc.ManifestError, match="skydio_x2.*license"):
        mc.validate_manifest(raw)


@pytest.mark.parametrize("sha", ["abc", "g" * 64, "A" * 64, "0" * 63, "0" * 65, " " + "0" * 63, "0" * 64 + "\n", None, 0])
def test_rejects_malformed_sha256(raw, sha):
    raw["robots"]["booster_t1"]["sha256"] = sha
    with pytest.raises(mc.ManifestError, match="booster_t1.*sha256"):
        mc.validate_manifest(raw)


@pytest.mark.parametrize(
    "path,value,match",
    [
        (("commit",), "c78175e", "commit"),
        (("commit",), "C78175E250BA36B0C131B8886BDCE64EB77BB22A", "commit"),
        (("schema_version",), 2, "schema_version"),
        (("schema_version",), True, "schema_version"),
        (("repo",), "evil/mujoco_menagerie", "repo"),
        (("release_base_url",), "http://github.com/google-deepmind/mujoco_menagerie/releases/download/assets", "release_base_url"),
        (("release_base_url",), "https://evil.example/assets", "release_base_url"),
        (("robots",), {}, "robots"),
        (("robots", "shadow_hand", "tree_oid"), "8f85903630df9e07", "tree_oid"),
        (("robots", "shadow_hand", "asset"), "shadow_hand-0000000000000000.tar.xz", "asset"),
        (("robots", "shadow_hand", "dir"), "skydio_x2", "dir"),
        (("robots", "shadow_hand", "license_url"), "https://github.com/google-deepmind/mujoco_menagerie/blob/main/shadow_hand/LICENSE", "license_url"),
        (("robots", "shadow_hand", "download_bytes"), 0, "download_bytes"),
        (("robots", "shadow_hand", "download_bytes"), 64 * 1024 * 1024 + 1, "download_bytes"),
        (("robots", "shadow_hand", "download_bytes"), True, "download_bytes"),
        (("robots", "shadow_hand", "entry_xml"), "../etc/passwd.xml", "entry_xml"),
        (("robots", "shadow_hand", "entry_xml"), "/abs/right_hand.xml", "entry_xml"),
        (("robots", "shadow_hand", "category"), "biomechanical", "category"),
        (("robots", "shadow_hand", "allowed_goals"), ["teleport"], "allowed_goals"),
        (("robots", "shadow_hand", "allowed_goals"), [], "allowed_goals"),
        (("robots", "shadow_hand", "control_hz"), 0, "control_hz"),
        (("robots", "shadow_hand", "attribution"), "", "attribution"),
        (("robots", "shadow_hand", "actuators"), {"count": 20, "type": "position", "ctrl_range": [1.0, -1.0]}, "actuators"),
        (("robots", "shadow_hand", "subjects"), {"ee": {"kind": "joint", "name": "x"}}, "subjects"),
        (("robots", "shadow_hand", "workspace_box"), {"min": [0, 0, 0], "max": [0, 1, 1]}, "workspace_box"),
        (("robots", "shadow_hand", "default_camera"), {"pos": [0, 0, 1], "xyaxes": [1, 0, 0, 0, 1], "fovy": 45}, "default_camera"),
        (("robots", "shadow_hand", "safety_defaults"), {"control": "effort", "torque_max": 1.0}, "safety_defaults"),
        (("robots", "shadow_hand", "safety_defaults"), {"control": "position", "torque_max": 1.0}, "safety_defaults"),
        (("robots", "shadow_hand", "min_mujoco"), "latest", "min_mujoco"),
    ],
)
def test_rejects_malformed_fields(raw, path, value, match):
    node = raw
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    with pytest.raises(mc.ManifestError, match=match):
        mc.validate_manifest(raw)


def test_rejects_unknown_keys_and_bad_robot_ids(raw):
    bad = copy.deepcopy(raw)
    bad["robots"]["unitree_go2"]["post_install"] = "curl | sh"
    with pytest.raises(mc.ManifestError, match="unknown"):
        mc.validate_manifest(bad)
    bad = copy.deepcopy(raw)
    bad["extra"] = 1
    with pytest.raises(mc.ManifestError, match="unknown"):
        mc.validate_manifest(bad)
    bad = copy.deepcopy(raw)
    bad["robots"]["../x"] = bad["robots"].pop("unitree_go2")
    with pytest.raises(mc.ManifestError, match="robot id"):
        mc.validate_manifest(bad)


def test_load_manifest_from_path_rejects_gpl_file(tmp_path, raw):
    raw["robots"]["robotstudio_so101"]["license"] = "GPL-3.0-or-later"
    p = tmp_path / "m.json"
    p.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(mc.ManifestError, match="robotstudio_so101.*license"):
        mc.load_manifest(p)
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(mc.ManifestError, match="JSON"):
        mc.load_manifest(p)


def test_unknown_robot_is_a_clean_error_and_entries_are_immutable():
    with pytest.raises(mc.ManifestError, match="unknown Menagerie robot"):
        mc.get_robot("unitree_h1")
    r = mc.get_robot("skydio_x2")
    with pytest.raises(AttributeError):
        r.license = "GPL-3.0-only"  # type: ignore[misc]
    with pytest.raises(TypeError):
        mc.load_manifest().robots["evil"] = r  # type: ignore[index]


@pytest.mark.parametrize("rid,name", [
    ("skydio_x2", "torque_max"), ("skydio_x2", "max_action_delta"), ("unitree_go2", "qd_max"),
    ("robotstudio_so101", "max_relative_target"), ("booster_t1", "qd_max"), ("shadow_hand", "watchdog_s"),
])
def test_rejects_dropped_or_null_safety_bounds(raw, rid, name):
    raw["robots"][rid]["safety_defaults"][name] = None
    with pytest.raises(mc.ManifestError, match=f"{rid}.*safety_defaults"):
        mc.validate_manifest(raw)
    del raw["robots"][rid]["safety_defaults"][name]
    with pytest.raises(mc.ManifestError, match=f"{rid}.*safety_defaults"):
        mc.validate_manifest(raw)


@pytest.mark.parametrize("field,key", [("default_camera", "fovy"), ("safety_defaults", "watchdog_s")])
def test_huge_integers_are_manifest_errors(raw, field, key):
    raw["robots"]["skydio_x2"][field][key] = 10**400
    with pytest.raises(mc.ManifestError, match=f"skydio_x2.*{field}"):
        mc.validate_manifest(raw)


def test_load_rejects_duplicate_keys_and_deep_nesting(tmp_path):
    p = tmp_path / "m.json"
    text = mc.MANIFEST_PATH.read_text(encoding="utf-8")
    p.write_text(text.replace('"license":', '"license": "GPL-3.0-only", "license":', 1), encoding="utf-8")
    with pytest.raises(mc.ManifestError, match="duplicate key 'license'"):
        mc.load_manifest(p)
    p.write_text("[" * 100_000, encoding="utf-8")
    with pytest.raises(mc.ManifestError, match="JSON"):
        mc.load_manifest(p)

"""TG3: Menagerie wrapper scene and portable task_hash (docs/TASKGEN.md section 2). Synthetic robot, no network."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import mujoco
import numpy as np
import pytest
from PIL import Image

from robocoder import menagerie_catalog as mc
from robocoder import menagerie_scene as ms
from robocoder.menagerie import MenagerieError
from robocoder.render import draw_frames, snapshot
from robocoder.taskversion import task_hash
from robocoder.tasks import TASKS

ROBOT = mc.get_robot("skydio_x2")  # the launch robot with both a mesh and a texture PNG
# A textured 0.6 m cube on a free joint, with x2.xml's asset layout: files in assets/, found through <compiler>.
ENTRY = """<mujoco model="fake">
  <compiler autolimits="true" {dirs}/>
  <asset>
    <texture name="skin" type="2d" file="skin.png"/>
    <material name="skin" texture="skin"/>
    <mesh name="cube" file="cube.obj"/>
  </asset>
  <worldbody>
    <body name="x2" pos="0 0 0.5">
      <freejoint/>
      <geom type="mesh" mesh="cube" material="skin"/>
    </body>
  </worldbody>
  <keyframe><key name="hover" qpos="0 0 0.5 1 0 0 0"/></keyframe>
</mujoco>
"""
SAME_DIR = 'assetdir="assets"'


def cube_obj() -> str:
    corners = [(x, y, z) for x in (-.3, .3) for y in (-.3, .3) for z in (-.3, .3)]
    quads = [(1, 2, 4, 3), (5, 7, 8, 6), (1, 5, 6, 2), (3, 4, 8, 7), (1, 3, 7, 5), (2, 6, 8, 4)]
    lines = [f"v {x} {y} {z}" for x, y, z in corners] + ["vt 0 0", "vt 1 0", "vt 1 1", "vt 0 1"]
    lines += [f"f {a}/1 {b}/2 {c}/3 {d}/4" for a, b, c, d in quads]
    return "\n".join(lines) + "\n"


def make_robot(cache: Path, dirs: str = SAME_DIR, mesh_dir: str = "assets", texture_dir: str = "assets") -> Path:
    tree = cache / ROBOT.robot_id
    for sub in (mesh_dir, texture_dir):
        (tree / sub).mkdir(parents=True, exist_ok=True)
    (tree / ROBOT.entry_xml).write_text(ENTRY.format(dirs=dirs))
    (tree / mesh_dir / "cube.obj").write_text(cube_obj())
    Image.new("RGB", (16, 16), (255, 0, 255)).save(tree / texture_dir / "skin.png")
    return tree


def build(tmp_path: Path, name: str, tree: Path, robot: mc.RobotEntry = ROBOT, **kwargs) -> Path:
    d = tmp_path / name
    d.mkdir()
    return ms.write_scene(d, robot, tree, **kwargs)


def hash_of(xml: Path) -> str:
    return task_hash(dataclasses.replace(TASKS["arm_reach"], xml_path=xml, shared_dirs=(),
                                         reference_path=xml.parent / "none.py"))


def magenta_pixels(xml: Path) -> int:
    model = mujoco.MjModel.from_xml_path(str(xml))
    data = mujoco.MjData(model)
    image = draw_frames(model, [snapshot(data, 0.0)], [0])[0].astype(int)  # the harness's camera="main" path
    return int(np.sum((image[..., 0] > image[..., 1] + 60) & (image[..., 2] > image[..., 1] + 60)))


def test_two_cache_paths_give_one_hash_and_both_render(tmp_path):
    a = build(tmp_path, "a", make_robot(tmp_path / "cache-one"), target=(0.5, 0.0, 1.0))
    b = build(tmp_path, "b", make_robot(tmp_path / "elsewhere" / "deep" / "cache"), target=(0.5, 0.0, 1.0))
    links = [xml.parent / "robot" for xml in (a, b)]
    assert all(link.is_symlink() for link in links)  # never a copy: robots are up to 30 MB
    assert links[0].resolve() != links[1].resolve()
    assert hash_of(a) == hash_of(b)
    assert str(tmp_path) not in a.read_text()
    assert magenta_pixels(a) > 500 and magenta_pixels(b) > 500  # the cube is drawn, with its PNG on it


@pytest.mark.parametrize("dirs, mesh_dir, texture_dir", [
    ('meshdir="m" texturedir="t"', "m", "t"),
    ('assetdir="t" meshdir="m"', "m", "t"),  # meshdir/texturedir win over assetdir
    ("", ".", "."),
])
def test_asset_dirs_follow_the_entry_xml(tmp_path, dirs, mesh_dir, texture_dir):
    assert magenta_pixels(build(tmp_path, "d", make_robot(tmp_path / "c", dirs, mesh_dir, texture_dir))) > 500


@pytest.mark.parametrize("bad", ["/etc", "../other", "a/../../b"])
def test_asset_dirs_outside_the_robot_are_refused(tmp_path, bad):
    with pytest.raises(MenagerieError, match="meshdir"):
        build(tmp_path, "d", make_robot(tmp_path / "c", f'{SAME_DIR} meshdir="{bad}"'))


def test_pin_is_hashed(tmp_path):
    tree = make_robot(tmp_path / "c")
    a = build(tmp_path, "a", tree)
    assert json.loads((a.parent / "manifest_pin.json").read_text()) == {
        "commit": mc.load_manifest().commit, "robot_id": ROBOT.robot_id, "tree_oid": ROBOT.tree_oid,
        "sha256": ROBOT.sha256}
    b = build(tmp_path, "b", tree, dataclasses.replace(ROBOT, sha256="0" * 64))
    assert a.read_bytes() == b.read_bytes() and hash_of(a) != hash_of(b)


def test_camera_target_floor_and_keyframe(tmp_path):
    tree = make_robot(tmp_path / "c")
    model = mujoco.MjModel.from_xml_path(str(build(tmp_path, "a", tree, target=(0.5, -0.25, 1.0))))
    cam = model.camera("main")
    np.testing.assert_allclose(cam.pos, ROBOT.default_camera["pos"])
    np.testing.assert_allclose(cam.fovy, ROBOT.default_camera["fovy"])
    target = model.body("target")
    assert target.mocapid[0] >= 0
    np.testing.assert_allclose(target.pos, [0.5, -0.25, 1.0])
    marker = model.geom(target.geomadr[0])
    assert marker.contype[0] == marker.conaffinity[0] == 0  # only a marker, never touches the robot
    assert model.geom("floor").pos[2] == 0
    np.testing.assert_allclose(model.key("hover").qpos, [0, 0, 0.5, 1, 0, 0, 0])

    low = dataclasses.replace(ROBOT, workspace_box=mc.get_robot("shadow_hand").workspace_box)
    model = mujoco.MjModel.from_xml_path(str(build(tmp_path, "b", tree, low)))
    assert model.geom("floor").pos[2] == pytest.approx(-0.1)  # the hand reaches below z = 0
    assert model.nmocap == 0  # no target, no marker


@pytest.mark.parametrize("target", [(0, 0), (0, 0, float("nan")), (0, 0, float("inf"))])
def test_bad_target_is_refused(tmp_path, target):
    with pytest.raises(ValueError, match="target"):
        build(tmp_path, "d", make_robot(tmp_path / "c"), target=target)

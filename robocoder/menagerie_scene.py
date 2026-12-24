"""Wrapper scene around a cached Menagerie robot (docs/TASKGEN.md section 2, "Wrapper scene").

The scene names only paths relative to itself (``robot/...``, a symlink to the cached robot), so task_hash does not
depend on where the cache is.
task_hash does not follow that link; ``manifest_pin.json`` ties it to the robot's pinned archive SHA-256 instead.
"""

from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence
from xml.sax.saxutils import quoteattr

from robocoder import menagerie_catalog as catalog
from robocoder.menagerie import MenagerieError

# The robot's own <compiler> comes in with <include>, and MuJoCo keeps the last value: ours must come after it.
_SCENE = """<mujoco model={model}>
  <include file={entry}/>
  <compiler meshdir={meshdir} texturedir={texturedir}/>
  <visual>
    <headlight diffuse=".6 .6 .6" ambient=".3 .3 .3" specular="0 0 0"/>
  </visual>
  <asset>
    <texture type="skybox" builtin="gradient" rgb1=".85 .9 .95" rgb2=".6 .65 .7" width="32" height="32"/>
    <texture name="floor" type="2d" builtin="checker" rgb1=".75 .78 .8" rgb2=".65 .68 .7" width="64" height="64"/>
    <material name="floor" texture="floor" texuniform="true" texrepeat="2 2"/>
  </asset>
  <worldbody>
    <light pos="0 0 3.5" dir="0 0 -1" directional="true"/>
    <camera name="main" pos={pos} xyaxes={xyaxes} fovy={fovy}/>
    <geom name="floor" type="plane" size="0 0 .05" pos={floor} material="floor"/>
{target}{props}  </worldbody>
</mujoco>
"""
_TARGET = """    <body name="target" mocap="true" pos={pos}>
      <geom type="sphere" size=".02" rgba=".1 .8 .1 .7" contype="0" conaffinity="0"/>
    </body>
"""
# priority: the prop's own friction applies, not the larger of it and the floor's (equal priorities still take the larger).
_PROP = """    <body name={name} pos={pos}>
{joint}      <geom type={shape} size={size} mass={mass} friction={friction} condim="4" priority="1" rgba={rgba}/>
    </body>
"""


def _prop(o: Mapping[str, Any]) -> str:
    return _PROP.format(
        name=quoteattr(f"prop_{o['name']}"), pos=_nums(o["pos"]), shape=quoteattr(o["shape"]), size=_nums(o["size"]),
        mass=_nums([o["mass"]]), friction=_nums([o["friction"], 0.005, 0.0001]),
        joint="      <freejoint/>\n" if o["movable"] else "",
        rgba=_nums((0.85, 0.35, 0.2, 1) if o["movable"] else (0.45, 0.45, 0.5, 1)))


def _nums(values: Sequence[float]) -> str:
    return quoteattr(" ".join(repr(float(v)) for v in values))


def _asset_dirs(entry: Path) -> dict[str, str]:
    """The entry XML's mesh and texture directories, relative to the robot directory."""
    dirs = {"meshdir": "", "texturedir": ""}
    try:
        compilers = list(ET.parse(entry).getroot().iter("compiler"))
    except (OSError, ET.ParseError) as e:
        raise MenagerieError(f"cannot read {entry.name}: {e}") from e
    for compiler in compilers:
        for name in dirs:
            dirs[name] = compiler.get(name, compiler.get("assetdir", dirs[name]))
    for name, value in dirs.items():
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts:
            raise MenagerieError(f"{entry.name}: {name} {value!r} leaves the robot directory")
        dirs[name] = (PurePosixPath("robot") / path).as_posix()
    return dirs


def write_scene(task_dir: Path, robot: catalog.RobotEntry, robot_dir: Path,
                target: Sequence[float] | None = None, props: Sequence[Mapping[str, Any]] = ()) -> Path:
    """Write ``scene.xml``, ``manifest_pin.json`` and the ``robot`` symlink into ``task_dir``; returns the scene path.

    ``robot_dir`` is what ``MenagerieStore().ensure(robot.robot_id)`` returned.
    ``props`` are validated ``CustomTaskSpec.objects``; each becomes a body ``prop_<name>`` after the robot's bodies.
    """
    if target is not None and not (len(target) == 3 and all(map(math.isfinite, target))):
        raise ValueError(f"target must be 3 finite numbers, got {target!r}")
    dirs = _asset_dirs(robot_dir / robot.entry_xml)
    cam = robot.default_camera
    scene = _SCENE.format(
        model=quoteattr(robot.robot_id), entry=quoteattr(f"robot/{robot.entry_xml}"),
        meshdir=quoteattr(dirs["meshdir"]), texturedir=quoteattr(dirs["texturedir"]),
        pos=_nums(cam["pos"]), xyaxes=_nums(cam["xyaxes"]), fovy=_nums([cam["fovy"]]),
        floor=_nums([0, 0, min(0.0, robot.workspace_box["min"][2])]),  # shadow_hand reaches below z = 0
        target="" if target is None else _TARGET.format(pos=_nums(target)),
        props="".join(map(_prop, props)))
    pin = {"commit": catalog.load_manifest().commit, "robot_id": robot.robot_id, "tree_oid": robot.tree_oid,
           "sha256": robot.sha256}
    (task_dir / "robot").symlink_to(robot_dir.resolve(), target_is_directory=True)
    (task_dir / "manifest_pin.json").write_text(json.dumps(pin, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    xml = task_dir / "scene.xml"
    xml.write_text(scene, encoding="utf-8")
    return xml

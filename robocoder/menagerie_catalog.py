"""Pinned MuJoCo Menagerie robots (docs/TASKGEN.md sections 1-2): load and validate menagerie_manifest.json.

Metadata only: no network and no assets here. Anything malformed, unpinned or without a permissive license is refused.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, fields
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from robocoder.safety import SafetyConfig

MANIFEST_PATH = Path(__file__).with_name("menagerie_manifest.json")
REPO = "google-deepmind/mujoco_menagerie"
RELEASE_BASE_URL = f"https://github.com/{REPO}/releases/download/assets"
ALLOWED_LICENSES = frozenset({"Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause", "BSD-3-Clause-Clear"})
CATEGORIES = frozenset({"arm", "quadruped", "humanoid", "drone", "hand"})
GOALS = frozenset({"reach", "push", "hover", "stand", "move_to", "grasp_lift"})
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024

_ROBOT_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
_HEX40, _HEX64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
_XML = re.compile(r"[A-Za-z0-9_]+\.xml")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


class ManifestError(ValueError):
    """The manifest (or a robot lookup in it) is invalid."""


@dataclass(frozen=True)
class RobotEntry:
    robot_id: str
    display_name: str
    category: str
    dir: str
    tree_oid: str
    asset: str
    download_bytes: int
    sha256: str
    entry_xml: str
    keyframe: str | None
    license: str
    attribution: str
    license_url: str
    min_mujoco: str
    allowed_goals: tuple[str, ...]
    control_hz: int
    actuators: Mapping[str, Any]  # ctrl_range: one [lo, hi] for all actuators, or one per actuator
    subjects: Mapping[str, Any]
    workspace_box: Mapping[str, Any]
    default_camera: Mapping[str, Any]
    safety_defaults: Mapping[str, Any]  # SafetyConfig kwargs; q_min/q_max come from actuators.ctrl_range


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    repo: str
    commit: str
    release_base_url: str
    robots: Mapping[str, RobotEntry]


def _need(ok: bool, where: str, message: str) -> None:
    if not ok:
        raise ManifestError(f"menagerie manifest: {where}: {message}")


def _keys(value: Any, expected: set[str], where: str) -> None:
    _need(isinstance(value, dict), where, "must be an object")
    _need(not (extra := set(value) - expected), where, f"unknown keys {sorted(extra)}")
    _need(not (missing := expected - set(value)), where, f"missing {sorted(missing)}")


def _match(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _int(value: Any, lo: int, hi: int) -> bool:
    return type(value) is int and lo <= value <= hi


def _vec(value: Any, n: int) -> bool:
    return isinstance(value, list) and len(value) == n and all(
        type(x) in (int, float) and -1e6 < x < 1e6 for x in value)  # also refuses NaN and inf


def _range(value: Any) -> bool:
    return _vec(value, 2) and value[0] < value[1]


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    return tuple(_freeze(v) for v in value) if isinstance(value, list) else value


def _validate_robot(rid: str, r: Any, commit: str) -> RobotEntry:
    _need(_match(_ROBOT_ID, rid), repr(rid), "bad robot id")
    _keys(r, {f.name for f in fields(RobotEntry)} - {"robot_id"}, rid)

    def need(ok: bool, name: str, message: str) -> None:
        _need(ok, rid, f"{name} {message}, got {r[name]!r}")

    need(isinstance(r["license"], str) and r["license"] in ALLOWED_LICENSES, "license",
         f"must be one of {sorted(ALLOWED_LICENSES)}")
    need(_match(_HEX64, r["sha256"]), "sha256", "must be 64 lowercase hex digits")
    need(_match(_HEX40, r["tree_oid"]), "tree_oid", "must be 40 lowercase hex digits")
    need(r["dir"] == rid, "dir", "must equal the robot id")
    need(r["asset"] == f"{rid}-{r['tree_oid'][:16]}.tar.xz", "asset", "must be <dir>-<tree_oid[:16]>.tar.xz")
    need(r["license_url"] == f"https://github.com/{REPO}/blob/{commit}/{rid}/LICENSE", "license_url",
         "must point at LICENSE in the pinned commit")
    need(_int(r["download_bytes"], 1, MAX_DOWNLOAD_BYTES), "download_bytes", f"must be 1..{MAX_DOWNLOAD_BYTES}")
    need(_match(_XML, r["entry_xml"]), "entry_xml", "must be a plain .xml file name")
    need(_match(_VERSION, r["min_mujoco"]), "min_mujoco", "must be X.Y.Z")
    for name in ("display_name", "attribution"):
        need(_text(r[name]), name, "must be non-empty text")
    need(r["keyframe"] is None or _text(r["keyframe"]), "keyframe", "must be null or a name")
    need(isinstance(r["category"], str) and r["category"] in CATEGORIES, "category",
         f"must be one of {sorted(CATEGORIES)}")
    goals = r["allowed_goals"]
    need(isinstance(goals, list) and bool(goals) and all(isinstance(g, str) and g in GOALS for g in goals),
         "allowed_goals", f"must be a non-empty list from {sorted(GOALS)}")
    need(_int(r["control_hz"], 1, 1000), "control_hz", "must be 1..1000")

    act = r["actuators"]
    _keys(act, {"count", "type", "ctrl_range"}, f"{rid}: actuators")
    need(_int(act["count"], 1, 256) and act["type"] in ("position", "motor"), "actuators",
         "need a positive count and type position|motor")
    span = act["ctrl_range"]
    need(_range(span) or (isinstance(span, list) and len(span) == act["count"] and all(map(_range, span))),
         "actuators", "ctrl_range must be [lo, hi] or one [lo, hi] per actuator")

    subjects = r["subjects"]
    need(isinstance(subjects, dict) and bool(subjects), "subjects", "must be a non-empty object")
    for name, s in subjects.items():
        _keys(s, {"kind", "name"}, f"{rid}: subjects.{name}")
        need(_match(_ROBOT_ID, name) and s["kind"] in ("site", "body") and _text(s["name"]), "subjects",
             "must map names to {kind: site|body, name}")

    box, cam = r["workspace_box"], r["default_camera"]
    _keys(box, {"min", "max"}, f"{rid}: workspace_box")
    need(_vec(box["min"], 3) and _vec(box["max"], 3) and all(a < b for a, b in zip(box["min"], box["max"])),
         "workspace_box", "needs 3-vectors with min < max on every axis")
    _keys(cam, {"pos", "xyaxes", "fovy"}, f"{rid}: default_camera")
    need(_vec(cam["pos"], 3) and _vec(cam["xyaxes"], 6) and _vec([cam["fovy"]], 1) and 0 < cam["fovy"] < 180,
         "default_camera", "needs pos (3), xyaxes (6) and fovy in (0, 180)")

    safety = r["safety_defaults"]
    need(isinstance(safety, dict) and safety.get("control") == {"position": "position", "motor": "effort"}[act["type"]],
         "safety_defaults", "control must match the actuator type")
    bounds = {"max_relative_target"} if act["type"] == "position" else {"torque_max", "max_action_delta"}
    bounds |= {"watchdog_s"} if r["category"] == "drone" else {"watchdog_s", "qd_max"}  # thrusters have no joint speed
    need(all(safety.get(name) is not None for name in bounds), "safety_defaults", f"must set {sorted(bounds)}")
    try:
        config = SafetyConfig(**safety)
    except (TypeError, ValueError, OverflowError) as e:
        raise ManifestError(f"menagerie manifest: {rid}: safety_defaults: {e}") from e
    for name in safety:
        value = getattr(config, name)
        need(not isinstance(value, tuple) or len(value) == act["count"], "safety_defaults",
             f"{name} needs one value or one per actuator")
    return RobotEntry(robot_id=rid, **{k: _freeze(v) for k, v in r.items()})


def validate_manifest(raw: Any) -> Manifest:
    """Strictly check parsed JSON; raises ManifestError naming the robot and field."""
    _keys(raw, {f.name for f in fields(Manifest)}, "top level")
    _need(_int(raw["schema_version"], 1, 1), "schema_version", "must be 1")
    _need(raw["repo"] == REPO, "repo", f"must be {REPO}")
    _need(raw["release_base_url"] == RELEASE_BASE_URL, "release_base_url", f"must be {RELEASE_BASE_URL}")
    _need(_match(_HEX40, raw["commit"]), "commit", "must be 40 lowercase hex digits")
    _need(isinstance(raw["robots"], dict) and bool(raw["robots"]), "robots", "must be a non-empty object")
    robots = {rid: _validate_robot(rid, r, raw["commit"]) for rid, r in raw["robots"].items()}
    return Manifest(**{**raw, "robots": MappingProxyType(robots)})


@lru_cache(maxsize=1)
def _shipped() -> Manifest:
    return _load(MANIFEST_PATH)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _load(path: Path) -> Manifest:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as e:
        raise ManifestError(f"menagerie manifest: {path} is not valid JSON: {e}") from e
    return validate_manifest(raw)


def load_manifest(path: Path | None = None) -> Manifest:
    return _shipped() if path is None else _load(Path(path))


def robot_ids() -> tuple[str, ...]:
    return tuple(load_manifest().robots)


def get_robot(robot_id: str) -> RobotEntry:
    robots = load_manifest().robots
    if robot_id not in robots:
        raise ManifestError(f"unknown Menagerie robot {robot_id!r}; choose from {', '.join(robots)}")
    return robots[robot_id]


def asset_url(robot_id: str) -> str:
    return f"{load_manifest().release_base_url}/{get_robot(robot_id).asset}"

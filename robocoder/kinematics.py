"""Forward kinematics from measured joint angles, on a private copy of the model.

Only mj_kinematics runs (no contacts, no dynamics), so the same computation works from encoder readings on real
hardware. The result feeds SafetyEnvelope's workspace/floor checks, which stay MuJoCo-free by taking `fk` as a callable.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import mujoco


class ShadowKinematics:
    def __init__(self, xml_path: str | Path, sites: Sequence[str], joint_names: Sequence[str] | None = None) -> None:
        if not sites:
            raise ValueError("kinematics: at least one site is required")
        self.model = mujoco.MjModel.from_xml_path(str(xml_path))
        self.data = mujoco.MjData(self.model)  # starts at qpos0; joints we do not drive (e.g. freejoints) stay there
        self.sites = tuple(sites)
        for s in self.sites:
            if mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_SITE, s) < 0:
                raise ValueError(f"kinematics: no site named {s!r}")
        self._adr: list[int] | None = None
        if joint_names is not None:
            self._adr = []
            for name in joint_names:
                if mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_JOINT, name) < 0:
                    raise ValueError(f"kinematics: no joint named {name!r}")
                j = self.model.joint(name)
                if int(j.type[0]) not in (mujoco.mjtJoint.mjJNT_HINGE, mujoco.mjtJoint.mjJNT_SLIDE):
                    raise ValueError(f"kinematics: joint {name!r} is not a hinge or slide joint")
                self._adr.append(int(j.qposadr[0]))

    @property
    def n_joints(self) -> int:
        return len(self._adr) if self._adr is not None else self.model.nq

    def __call__(self, q: Sequence[float]) -> dict[str, tuple[float, float, float]]:
        if len(q) != self.n_joints:
            raise ValueError(f"kinematics: expected {self.n_joints} joint values, got {len(q)}")
        if self._adr is None:
            self.data.qpos[:] = q
        else:
            for a, v in zip(self._adr, q):
                self.data.qpos[a] = v
        mujoco.mj_kinematics(self.model, self.data)
        return {s: tuple(float(x) for x in self.data.site(s).xpos) for s in self.sites}

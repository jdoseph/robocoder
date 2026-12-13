"""Domain randomization for held-out seeds.

Per-task ranges live in ``robocoder/tasks/<task>/randomize.toml``. For a given (task, seed, held-out salt) the
parameters are a pure function: ``sample_params`` hashes those three values with HMAC-SHA256 into a private
``numpy`` generator (no global RNG) and returns a plain, JSON-able dict that is recorded in ``SeedResult``.

The dict is all the episode needs: ``apply_to_model`` writes the physics scales into a MuJoCo model (always from the
pristine baseline, so it is idempotent), ``SensorNoise`` perturbs the observation the *controller* sees, and the
episode loop delays actions by ``latency_steps`` whole control steps. The nominal dict (all 1.0 / 0 / 0) is
bit-for-bit a no-op. Visible seeds never get a dict (see ``episode.evaluate``), so they stay nominal.

Ranges are hand-chosen so the reference controllers keep passing, not fitted to real hardware.
"""

from __future__ import annotations

import hashlib
import hmac
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import mujoco
import numpy as np

from robocoder.types import Observation, TaskSpec

CONFIG_NAME = "randomize.toml"
PUBLIC_DEV_SALT = ""  # held-out salt when none is configured (public-dev mode)

SCALE_KEYS = ("body_mass_scale", "geom_friction_scale", "joint_damping_scale", "actuator_gain_scale")
NOISE_KEYS = ("sensor_noise_q_std", "sensor_noise_qd_std")
LATENCY_KEY = "latency_steps"
PARAM_KEYS = SCALE_KEYS + NOISE_KEYS + (LATENCY_KEY,)
_ROUND = 6


@dataclass(frozen=True)
class RandomizeConfig:
    ranges: dict[str, tuple[float, float]]
    q_keys: tuple[str, ...] = ()  # observation keys holding positions (float, list or dict of floats)
    qd_keys: tuple[str, ...] = ()  # observation keys holding velocities
    noise_scale: Mapping[str, float] = field(default_factory=dict)  # per-key multiplier on the noise std (unit conversion)


def nominal_params() -> dict[str, Any]:
    return {**{k: 1.0 for k in SCALE_KEYS}, **{k: 0.0 for k in NOISE_KEYS}, LATENCY_KEY: 0}


def is_nominal(params: Mapping[str, Any] | None) -> bool:
    return params is None or all(params[k] == v for k, v in nominal_params().items())


def config_path(task: TaskSpec) -> Path:
    return Path(task.xml_path).parent / CONFIG_NAME


def load_config(task: TaskSpec) -> RandomizeConfig | None:
    """The task's randomize.toml, or None if the task has none or has it switched off (``enabled = false``)."""
    path = config_path(task)
    if not path.is_file():
        return None
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    if not raw.get("enabled", True):
        return None
    ranges: dict[str, tuple[float, float]] = {}
    for key in PARAM_KEYS:
        lo, hi = raw.get("ranges", {}).get(key, [nominal_params()[key]] * 2)
        if lo > hi:
            raise ValueError(f"{path}: range {key} has lo > hi")
        if key == LATENCY_KEY and (int(lo) != lo or int(hi) != hi or lo < 0):
            raise ValueError(f"{path}: {key} must be whole non-negative control steps")
        if key in SCALE_KEYS and lo <= 0:
            raise ValueError(f"{path}: {key} must be positive")
        if key in NOISE_KEYS and lo < 0:
            raise ValueError(f"{path}: {key} must be non-negative")
        ranges[key] = (lo, hi)
    noise = raw.get("noise", {})
    return RandomizeConfig(
        ranges=ranges,
        q_keys=tuple(noise.get("q_keys", ())),
        qd_keys=tuple(noise.get("qd_keys", ())),
        noise_scale=dict(noise.get("scale", {})),
    )


def _rng(purpose: str, task: str, seed: int, salt: str) -> np.random.Generator:
    msg = f"domrand\x00{purpose}\x00{task}\x00{int(seed)}".encode("utf-8")
    digest = hmac.new(salt.encode("utf-8"), msg, hashlib.sha256).digest()
    return np.random.default_rng(int.from_bytes(digest[:16], "big"))


def sample_params(task: TaskSpec | str, seed: int, salt: str = PUBLIC_DEV_SALT, config: RandomizeConfig | None = None) -> dict[str, Any]:
    """Pure function of (task, seed, salt): the recorded randomization for one held-out seed.

    Returns the nominal dict when the task has no (enabled) randomize.toml.
    """
    if isinstance(task, TaskSpec):
        name, config = task.name, config or load_config(task)
    else:
        name = task
    if config is None:
        return nominal_params()
    rng = _rng("params", name, seed, salt)
    out: dict[str, Any] = {}
    for key in PARAM_KEYS:  # always draw in this fixed order so editing one range never shifts the others' streams
        lo, hi = config.ranges[key]
        if key == LATENCY_KEY:
            out[key] = int(rng.integers(int(lo), int(hi) + 1))
        else:
            out[key] = round(float(rng.uniform(lo, hi)), _ROUND)
    return out


class ModelRandomizer:
    """Applies a params dict to a model, always scaling from the baseline captured at construction."""

    def __init__(self, model: mujoco.MjModel) -> None:
        self._base = {
            "body_mass": model.body_mass.copy(),
            "body_inertia": model.body_inertia.copy(),
            "geom_friction": model.geom_friction.copy(),
            "dof_damping": model.dof_damping.copy(),
            "actuator_gainprm": model.actuator_gainprm.copy(),
            "actuator_biasprm": model.actuator_biasprm.copy(),
        }
        self._dirty = False

    def apply(self, model: mujoco.MjModel, params: Mapping[str, Any] | None) -> None:
        p = nominal_params() if params is None else params
        b = self._base
        for name, arr in b.items():
            getattr(model, name)[:] = arr
        if is_nominal(p):
            if self._dirty:  # back to nominal after a randomized episode: refresh the derived constants too
                mujoco.mj_setConst(model, mujoco.MjData(model))
                self._dirty = False
            return
        self._dirty = True
        model.body_mass[:] = b["body_mass"] * p["body_mass_scale"]
        model.body_inertia[:] = b["body_inertia"] * p["body_mass_scale"]  # same density: inertia scales with mass
        model.geom_friction[:] = b["geom_friction"] * p["geom_friction_scale"]
        model.dof_damping[:] = b["dof_damping"] * p["joint_damping_scale"]
        g = p["actuator_gain_scale"]
        model.actuator_gainprm[:, 0] = b["actuator_gainprm"][:, 0] * g
        affine = model.actuator_biastype == mujoco.mjtBias.mjBIAS_AFFINE
        # position/velocity actuators: force = kp*(ctrl - q) - kv*qd (or kv*(ctrl - qd)), so scale -kp (biasprm[1]) and -kv (biasprm[2])
        model.actuator_biasprm[affine, 1:3] = b["actuator_biasprm"][affine, 1:3] * g
        mujoco.mj_setConst(model, mujoco.MjData(model))


def apply_to_model(model: mujoco.MjModel, params: Mapping[str, Any] | None) -> None:
    """One-shot variant for a model you own; use ModelRandomizer to re-apply repeatedly."""
    ModelRandomizer(model).apply(model, params)


class SensorNoise:
    """Adds seeded Gaussian noise to the observation the controller sees. One draw per call, in call order."""

    def __init__(self, config: RandomizeConfig, params: Mapping[str, Any], task: str, seed: int, salt: str = PUBLIC_DEV_SALT) -> None:
        self.config, self.params = config, params
        self._rng = _rng("noise", task, seed, salt)

    def __call__(self, obs: Observation) -> Observation:
        q_std, qd_std = float(self.params["sensor_noise_q_std"]), float(self.params["sensor_noise_qd_std"])
        out = dict(obs)
        for keys, std in ((self.config.q_keys, q_std), (self.config.qd_keys, qd_std)):
            for key in keys:
                if key in out:
                    out[key] = self._perturb(out[key], std * float(self.config.noise_scale.get(key, 1.0)))
        return out

    def _perturb(self, value: Any, std: float) -> Any:
        if isinstance(value, dict):
            return {k: self._perturb(v, std) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [float(v) + std * float(z) for v, z in zip(value, self._rng.standard_normal(len(value)))]
        return float(value) + std * float(self._rng.standard_normal())


def sensor_noise_for(task: TaskSpec, params: Mapping[str, Any] | None, seed: int, salt: str = PUBLIC_DEV_SALT) -> SensorNoise | None:
    config = load_config(task)
    if config is None or params is None:
        return None
    if params["sensor_noise_q_std"] == 0 and params["sensor_noise_qd_std"] == 0:
        return None
    return SensorNoise(config, params, task.name, seed, salt)

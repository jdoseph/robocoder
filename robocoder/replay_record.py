"""Recording side of deterministic replay: the post-safety-filter action log and a per-step sha256 chain.

Chain link k = sha256(link k-1 || float64 bytes of obs k || float64 bytes of action k (absent on the last step)).
The final link is SeedResult.trajectory_sha256. Written next to the episode as replay.json.gz.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib
import json
import platform
from pathlib import Path
from typing import Any, Sequence

import numpy as np

REPLAY_VERSION = 1
MAX_DECOMPRESSED = 200 * 1024 * 1024
REPLAY_NAME = "replay.json.gz"
CHAIN_SEED = hashlib.sha256(b"robocoder-replay-v1").digest()


def _lazy_version(module_name: str) -> str:
    try:
        mod = importlib.import_module(module_name)
    except ImportError:
        return "missing"
    return str(getattr(mod, "__version__", "unknown"))


def environment() -> dict[str, str]:
    import mujoco

    return {
        "mujoco": mujoco.__version__,
        "numpy": np.__version__,
        "imageio": _lazy_version("imageio"),
        "pillow": _lazy_version("PIL"),
        "python": platform.python_version(),
        "machine": platform.machine(),
        "system": platform.system(),
    }


def flatten_obs(obs: Any, out: list[float] | None = None) -> list[float]:
    """Depth-first, sorted-key flatten of an observation (scalars, sequences, nested dicts) to floats."""
    out = [] if out is None else out
    if isinstance(obs, dict):
        for key in sorted(obs):
            flatten_obs(obs[key], out)
    else:
        try:
            out.extend(float(x) for x in np.ravel(np.asarray(obs, dtype=np.float64)))
        except (TypeError, ValueError):
            pass  # non-numeric leaves are not part of the digest
    return out


def f64_bytes(values: Sequence[float]) -> bytes:
    return np.asarray(values, dtype="<f8").tobytes()


def chain_link(prev: bytes, obs_flat: Sequence[float], action: Sequence[float] | None) -> bytes:
    h = hashlib.sha256(prev + f64_bytes(obs_flat))
    if action is not None:
        h.update(b"|" + f64_bytes(action))
    return h.digest()


def action_log_hash(actions: list[list[float]]) -> str:
    return hashlib.sha256(json.dumps(actions, separators=(",", ":")).encode()).hexdigest()


def dump_json(path: Path, data: dict) -> None:
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=6) as f:
        json.dump(data, f, separators=(",", ":"))


def load_json(path: Path) -> dict:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as f:
        raw = f.read(MAX_DECOMPRESSED + 1)  # bounded: a gzip bomb or /dev/zero cannot exhaust memory
    if len(raw) > MAX_DECOMPRESSED:
        raise ValueError(f"replay file exceeds {MAX_DECOMPRESSED >> 20} MB decompressed")
    return json.loads(raw.decode("utf-8"))


class ReplayRecorder:
    def __init__(self) -> None:
        self.obs: list[list[float]] = []
        self.actions: list[list[float]] = []

    def observe(self, obs: dict[str, Any]) -> None:
        self.obs.append(flatten_obs(obs))

    def action(self, action: Sequence[float]) -> None:
        self.actions.append([float(a) for a in action])

    def chain(self) -> list[str]:
        prev, out = CHAIN_SEED, []
        for k, o in enumerate(self.obs):
            prev = chain_link(prev, o, self.actions[k] if k < len(self.actions) else None)
            out.append(prev.hex())
        return out

    def write(self, out_dir: Path, seed: int, verdict: Any, termination: str) -> dict[str, Any]:
        """Write out_dir/replay.json.gz; return the SeedResult fields. Never raises into the episode."""
        try:
            chain = self.chain()
            env = environment()
            out_dir.mkdir(parents=True, exist_ok=True)
            dump_json(
                out_dir / REPLAY_NAME,
                {
                    "version": REPLAY_VERSION,
                    "seed": seed,
                    "env": env,
                    "termination": termination,
                    "verdict": {"status": verdict.status, "reason": verdict.reason, "metrics": verdict.metrics},
                    "actions": self.actions,
                    "obs": self.obs,
                    "chain": [c[:16] for c in chain],
                    "trajectory_sha256": chain[-1] if chain else None,
                },
            )
            return {
                "replay_file": f"seed_{seed}/{REPLAY_NAME}" if out_dir.name == f"seed_{seed}" else REPLAY_NAME,
                "trajectory_sha256": chain[-1] if chain else None,
                "action_log_sha256": action_log_hash(self.actions),
                "env": env,
            }
        except Exception:  # recording must never break an episode
            return {}

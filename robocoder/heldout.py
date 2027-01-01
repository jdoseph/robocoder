"""Held-out seeds: scored by the verifier, never shown to the agent.

Nothing here may be written into an attempt workdir, TASK.md or FEEDBACK.md.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import os
import secrets
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Literal

import numpy as np

from robocoder.episode import evaluate
from robocoder.types import EpisodeReport, TaskSpec

VISIBLE_SEEDS = [0, 1, 2]
DEFAULT_HELDOUT = list(range(1000, 1010))
HELDOUT_SEEDS: dict[str, list[int]] = {}  # per-task override in public-dev mode
HELDOUT_COUNT = len(DEFAULT_HELDOUT)

SALT_ENV_VAR = "ROBOCODER_HELDOUT_SALT"
ROUND_ENV_VAR = "ROBOCODER_HELDOUT_ROUND"
DEFAULT_SALT_PATH = Path(".robocoder/heldout_salt")
DEFAULT_ROUND_ID = "default"
DEFAULT_HELDOUT_REPORTS_DIR = Path(".robocoder/heldout_reports")  # private + gitignored; never under results/
REPORTS_ENV_VAR = "ROBOCODER_HELDOUT_REPORTS_DIR"

SALTED_SEED_MIN = 10_000
SALTED_SEED_MAX = 2**31 - 1

MODE_SALTED: Literal["salted"] = "salted"
MODE_PUBLIC_DEV: Literal["public-dev"] = "public-dev"
HeldoutMode = Literal["salted", "public-dev"]
SaltSource = Literal["env", "file", "arg", "none"]


@dataclass(frozen=True)
class HeldoutConfig:
    mode: HeldoutMode
    round_id: str | None
    salt_fingerprint: str | None
    source: SaltSource
    _salt: str | None = field(default=None, repr=False)


def salt_fingerprint(salt: str) -> str:
    """Returns the first 8 hex characters of SHA-256(salt); never the salt itself."""
    return hashlib.sha256(salt.encode("utf-8")).hexdigest()[:8]


REPO_ROOT = Path(__file__).resolve().parent.parent  # the default salt is also looked up here, so the cwd cannot hide it


def load_salt(salt_path: Path | None = None) -> tuple[str | None, SaltSource]:
    """Salt from ROBOCODER_HELDOUT_SALT, else the salt file (explicit path; or ./.robocoder/heldout_salt, then the repo
    root's). A salt file that exists but is empty or unreadable raises ValueError: never a silent public-dev fallback."""
    env_salt = os.environ.get(SALT_ENV_VAR, "").strip()
    if env_salt:
        return env_salt, "env"
    candidates = [Path(salt_path)] if salt_path is not None else [DEFAULT_SALT_PATH, REPO_ROOT / DEFAULT_SALT_PATH]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            file_salt = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"held-out salt file {path} exists but cannot be read ({exc}); fix or remove it") from exc
        if not file_salt:
            raise ValueError(f"held-out salt file {path} exists but is empty; fix or remove it (it would silently mean public-dev)")
        return file_salt, "file"
    return None, "none"


def resolve_heldout_config(
    *,
    salt: str | None = None,
    round_id: str | None = None,
    salt_path: Path | None = None,
) -> HeldoutConfig:
    if salt is not None:
        clean = salt.strip()
        resolved_salt, source = (clean, "arg") if clean else (None, "none")
    else:
        resolved_salt, source = load_salt(salt_path)

    if resolved_salt is None:
        return HeldoutConfig(
            mode=MODE_PUBLIC_DEV,
            round_id=None,
            salt_fingerprint=None,
            source="none",
            _salt=None,
        )

    raw_round = round_id if round_id is not None else os.environ.get(ROUND_ENV_VAR, "")
    resolved_round = raw_round.strip() or DEFAULT_ROUND_ID
    return HeldoutConfig(
        mode=MODE_SALTED,
        round_id=resolved_round,
        salt_fingerprint=salt_fingerprint(resolved_salt),
        source=source,
        _salt=resolved_salt,
    )


def derive_heldout_seeds(
    task_name: str,
    salt: str,
    round_id: str = DEFAULT_ROUND_ID,
    count: int = HELDOUT_COUNT,
) -> list[int]:
    """Deterministically derives `count` unique held-out seeds via HMAC-SHA256."""
    clean_salt = salt.strip()
    clean_round = round_id.strip()
    if not clean_salt:
        raise ValueError("held-out salt must be non-empty")
    if not clean_round:
        raise ValueError("held-out round_id must be non-empty")
    if count < 1:
        raise ValueError("count must be at least 1")

    key = clean_salt.encode("utf-8")
    visible = set(VISIBLE_SEEDS)
    span = SALTED_SEED_MAX - SALTED_SEED_MIN + 1
    seeds: list[int] = []
    seen: set[int] = set()
    counter = 0
    while len(seeds) < count:
        msg = f"{task_name}\x00{clean_round}\x00{counter}".encode("utf-8")
        digest = hmac.new(key, msg, hashlib.sha256).digest()
        candidate = SALTED_SEED_MIN + (int.from_bytes(digest[:8], "big") % span)
        counter += 1
        if candidate not in seen and candidate not in visible:
            seen.add(candidate)
            seeds.append(candidate)
    return seeds


def heldout_seeds(
    task_name: str,
    *,
    salt: str | None = None,
    round_id: str | None = None,
    salt_path: Path | None = None,
    config: HeldoutConfig | None = None,
) -> list[int]:
    cfg = config if config is not None else resolve_heldout_config(salt=salt, round_id=round_id, salt_path=salt_path)
    if cfg.mode == MODE_SALTED and cfg._salt is not None and cfg.round_id is not None:
        return derive_heldout_seeds(task_name, cfg._salt, cfg.round_id)
    return list(HELDOUT_SEEDS.get(task_name, DEFAULT_HELDOUT))


def create_salt_file(salt_path: Path = DEFAULT_SALT_PATH, *, force: bool = False) -> tuple[Path, str, bool]:
    """Creates a 0600 secret salt file if missing (or rotates it when force=True).

    Returns (path, salt_fingerprint, created). Never returns the raw salt.
    """
    path = Path(salt_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if path.exists() and not force:
        existing = path.read_text(encoding="utf-8").strip()
        if not existing:
            raise ValueError(f"salt file {path} exists but is empty; pass --force to replace it")
        return path, salt_fingerprint(existing), False

    new_salt = secrets.token_hex(32)
    payload = (new_salt + "\n").encode("utf-8")

    if force:
        fd, tmp_name = tempfile.mkstemp(prefix=".heldout_salt_", dir=str(path.parent))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        os.chmod(path, 0o600)
        return path, salt_fingerprint(new_salt), True

    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = path.read_text(encoding="utf-8").strip()
        if not existing:
            raise ValueError(f"salt file {path} exists but is empty; pass --force to replace it")
        return path, salt_fingerprint(existing), False

    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path, salt_fingerprint(new_salt), True


@contextmanager
def hide_salt_env() -> Iterator[None]:
    """Temporarily removes ROBOCODER_HELDOUT_SALT from os.environ while running untrusted agents."""
    saved = {k: os.environ.pop(k) for k in (SALT_ENV_VAR, REPORTS_ENV_VAR) if k in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def heldout_rand_salt(config: HeldoutConfig | None) -> str:
    """Salt that keys the domain randomization: the held-out salt, or "" in public-dev mode."""
    return config._salt if config is not None and config._salt is not None else ""


def heldout_report(
    task: TaskSpec,
    controller: Path,
    *,
    config: HeldoutConfig | None = None,
    salt: str | None = None,
    round_id: str | None = None,
    salt_path: Path | None = None,
    out_dir: Path | None = None,
    estop=None,
) -> EpisodeReport:
    """Runs the held-out seeds under their domain-randomized physics. Renders nothing; keeps report.json + replay
    files only when out_dir is given (must be outside any agent workdir)."""
    cfg = config if config is not None else resolve_heldout_config(salt=salt, round_id=round_id, salt_path=salt_path)
    seeds = heldout_seeds(task.name, config=cfg)
    if out_dir is not None:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(out_dir, 0o700)
        reports_root = heldout_reports_dir().resolve()
        if out_dir.parent.resolve().is_relative_to(reports_root):
            os.chmod(out_dir.parent, 0o700)
        return evaluate(task, controller, seeds, Path(out_dir), render=False, rand_salt=heldout_rand_salt(cfg), estop=estop)
    with tempfile.TemporaryDirectory(prefix="robocoder_heldout_") as tmp:
        return evaluate(task, controller, seeds, Path(tmp), render=False, rand_salt=heldout_rand_salt(cfg), estop=estop)


def heldout_randomization(report: EpisodeReport) -> list[dict] | None:
    """Per-seed sampled physics, without seed ids (held-out seeds stay secret); None if the task isn't randomized."""
    params = [dict(s.randomization) for s in report.seeds if s.randomization]
    return params or None


@dataclass(frozen=True)
class HeldoutEval:
    failed: int
    total: int
    mean_score: float | None  # uncapped mean partial credit over held-out seeds; None when unscored
    report: EpisodeReport | None = None


def evaluate_heldout_scored(
    task: TaskSpec,
    controller: Path,
    *,
    config: HeldoutConfig | None = None,
    salt: str | None = None,
    round_id: str | None = None,
    salt_path: Path | None = None,
    out_dir: Path | None = None,
    estop=None,
) -> HeldoutEval:
    """Returns HeldoutEval(failed, total, mean_score, report) on the held-out seeds. Renders nothing; keeps output only in out_dir."""
    report = heldout_report(task, controller, config=config, salt=salt, round_id=round_id, salt_path=salt_path, out_dir=out_dir, estop=estop)
    failed = sum(not s.passed for s in report.seeds)
    scores = [float(s.score) for s in report.seeds if s.score is not None and math.isfinite(s.score)]
    mean_score = (sum(scores) / len(scores)) if scores else None
    return HeldoutEval(failed=failed, total=len(report.seeds), mean_score=mean_score, report=report)


def evaluate_heldout(
    task: TaskSpec,
    controller: Path,
    *,
    config: HeldoutConfig | None = None,
    salt: str | None = None,
    round_id: str | None = None,
    salt_path: Path | None = None,
) -> tuple[int, int]:
    """Returns (failed, total) on the held-out seeds. Renders nothing and keeps no output."""
    ev = evaluate_heldout_scored(
        task, controller, config=config, salt=salt, round_id=round_id, salt_path=salt_path
    )
    return ev.failed, ev.total


def feedback_note(failed: int, total: int) -> str:
    return f"This controller passed the visible seeds but failed {failed} of {total} held-out seeds."


def overfit_arm_reach_source(task: TaskSpec) -> str:
    """Demo controller for the tests: memorizes the visible targets.

    On a visible seed it behaves like the reference; on any other target it outputs zero torque.
    """
    import mujoco

    targets = []
    for seed in VISIBLE_SEEDS:
        model = mujoco.MjModel.from_xml_path(str(task.xml_path))
        data = mujoco.MjData(model)
        task.reset(model, data, np.random.default_rng(seed))
        mujoco.mj_forward(model, data)
        targets.append([round(float(data.mocap_pos[0][0]), 4), round(float(data.mocap_pos[0][2]), 4)])
    ref = task.reference_path.read_text()
    return (
        ref
        + f"\n\nMEMORIZED = {targets!r}\n_reference_control = control\n\n\n"
        "def control(obs, t):\n"
        "    x, z = obs['target']\n"
        "    if any(abs(x - a) < 1e-3 and abs(z - b) < 1e-3 for a, b in MEMORIZED):\n"
        "        return _reference_control(obs, t)\n"
        "    return [0.0, 0.0]\n"
    )


def heldout_reports_dir() -> Path:
    env = os.environ.get(REPORTS_ENV_VAR, "").strip()
    return Path(env) if env else DEFAULT_HELDOUT_REPORTS_DIR


def _safe_component(name: str) -> str:
    import re
    c = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return "_" + c if not c or c.startswith(".") else c


def heldout_report_relpath(config: HeldoutConfig, run_id: str, attempt: int) -> Path:
    """<round_id or public-dev>/<run_id>_a<n>, relative to the private reports dir (always inside it)."""
    bucket = _safe_component(config.round_id) if config.mode == MODE_SALTED and config.round_id else MODE_PUBLIC_DEV
    rel = Path(bucket) / f"{_safe_component(str(run_id))}_a{attempt}"
    base = heldout_reports_dir().resolve()
    if not (base / rel).resolve().is_relative_to(base):
        raise ValueError(f"held-out report path escapes reports dir: {rel}")
    return rel

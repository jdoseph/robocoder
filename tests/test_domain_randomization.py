"""Roadmap trust item 3: deterministic domain randomization on held-out seeds."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import mujoco
import numpy as np
import pytest

from robocoder.agents.base import AgentCallResult
from robocoder.backend import FakeBackend, MujocoBackend
from robocoder.episode import evaluate, report_markdown, run_episode
from robocoder.heldout import (
    DEFAULT_HELDOUT,
    SALT_ENV_VAR,
    VISIBLE_SEEDS,
    derive_heldout_seeds,
    heldout_randomization,
    heldout_report,
    resolve_heldout_config,
)
from robocoder.leaderboard import stale_runs_count
from robocoder.loop import solve
from robocoder.randomize import (
    PARAM_KEYS,
    ModelRandomizer,
    SensorNoise,
    apply_to_model,
    is_nominal,
    load_config,
    nominal_params,
    sample_params,
)
from robocoder.tasks import TASKS, get_task
from robocoder.types import AttemptRecord, EpisodeReport, RunResult

ENABLED = list(TASKS)  # every built-in task, including the ladder tasks
SALT = "unit-test-salt"


class _RefAgent:
    name, model = "fake", "default"

    def __init__(self, task) -> None:
        self.task = task

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        shutil.copy(self.task.reference_path, workdir / "controller.py")
        (workdir / "agent.log").write_text("x")
        return AgentCallResult(True, 0.1, workdir / "agent.log", 1, 1, 0.0)


def _write(tmp_path: Path, body: str, name: str = "controller.py") -> Path:
    path = tmp_path / name
    path.write_text(body)
    return path


# --- parameters: deterministic, seeded, in range ---------------------------------------------------------------


def test_every_task_is_enabled_and_versions_bumped() -> None:
    assert set(ENABLED) == set(TASKS)
    for name in ENABLED:
        assert load_config(get_task(name)) is not None, name
    # domain randomization bumped every task once; partial credit (progress()) bumped each again
    bumped = {"arm_reach": 3, "block_push": 3, "cartpole_balance": 4, "pick_place": 4, "biped_balance": 4, "so101_reach": 4, "so101_pick_place": 4,
              "so101_stack": 1, "so101_stack_three": 1, "so101_insert": 1, "so101_drawer": 1, "cartpole_swingup": 2, "block_push_wall": 2, "acrobot_swingup": 1}
    for name, version in bumped.items():
        assert get_task(name).version == version


@pytest.mark.parametrize("name", ENABLED)
def test_params_are_deterministic_per_seed(name: str) -> None:
    task = get_task(name)
    assert sample_params(task, 1234, SALT) == sample_params(task, 1234, SALT)
    assert sample_params(task, 1234, SALT) == sample_params(name, 1234, SALT, load_config(task))


@pytest.mark.parametrize("name", ENABLED)
def test_different_seeds_salts_and_tasks_differ(name: str) -> None:
    task = get_task(name)
    cfg = load_config(task)
    base = sample_params(task, 1234, SALT)
    assert sample_params(task, 1235, SALT) != base
    assert sample_params(task, 1234, SALT + "x") != base
    assert sample_params(name + "_other", 1234, SALT, cfg) != base
    seen = {json.dumps(sample_params(task, s, SALT), sort_keys=True) for s in range(40)}
    assert len(seen) == 40


def test_param_hash_is_stable_across_processes_and_versions() -> None:
    # Golden values: a change here means every recorded held-out parameter set changed. Bump task_version if intended.
    p = sample_params(get_task("cartpole_balance"), 1000, "golden-salt")
    assert p == sample_params(get_task("cartpole_balance"), 1000, "golden-salt")
    assert set(p) == set(PARAM_KEYS)
    assert p == {
        "body_mass_scale": 1.008774,
        "geom_friction_scale": 0.961619,
        "joint_damping_scale": 1.096902,
        "actuator_gain_scale": 1.072753,
        "sensor_noise_q_std": 0.000934,
        "sensor_noise_qd_std": 0.003809,
        "latency_steps": 0,
    }


def test_sampling_does_not_touch_global_rng() -> None:
    np.random.seed(7)
    expected = np.random.random()
    np.random.seed(7)
    sample_params(get_task("arm_reach"), 99, SALT)
    assert np.random.random() == expected


@pytest.mark.parametrize("name", ENABLED)
def test_params_stay_inside_configured_ranges(name: str) -> None:
    task = get_task(name)
    cfg = load_config(task)
    for seed in range(60):
        p = sample_params(task, seed, SALT)
        assert set(p) == set(PARAM_KEYS)
        for key, (lo, hi) in cfg.ranges.items():
            assert lo <= p[key] <= hi, (name, key, p[key])
        assert isinstance(p["latency_steps"], int)
        json.dumps(p)  # plain JSON-able dict


def test_config_validation(tmp_path: Path) -> None:
    from dataclasses import replace

    def task_with(toml: str):
        d = tmp_path / "t"
        d.mkdir(exist_ok=True)
        (d / "randomize.toml").write_text(toml)
        return replace(get_task("cartpole_balance"), xml_path=d / "scene.xml")

    assert load_config(task_with("enabled = false\n")) is None
    with pytest.raises(ValueError, match="lo > hi"):
        load_config(task_with("[ranges]\nbody_mass_scale = [1.2, 0.8]\n"))
    with pytest.raises(ValueError, match="whole"):
        load_config(task_with("[ranges]\nlatency_steps = [0, 1.5]\n"))
    with pytest.raises(ValueError, match="positive"):
        load_config(task_with("[ranges]\nbody_mass_scale = [0.0, 1.0]\n"))
    cfg = load_config(task_with("[ranges]\nlatency_steps = [0, 2]\n"))  # omitted keys default to nominal
    assert cfg.ranges["body_mass_scale"] == (1.0, 1.0) and cfg.ranges["latency_steps"] == (0, 2)
    assert sample_params(task_with(""), 1, SALT)["body_mass_scale"] == 1.0


# --- nominal is a bit-for-bit no-op ----------------------------------------------------------------------------


def _rollout(backend: MujocoBackend, seed: int, steps: int = 60) -> list:
    backend.reset(seed)
    action = np.full(backend.task.action_dim, 0.4 * backend.task.action_range[1])
    out = []
    for _ in range(steps):
        out.append(backend.observe())
        backend.apply(action)
        backend.step()
    return out


@pytest.mark.parametrize("name", ENABLED)
def test_nominal_params_reproduce_baseline_bit_for_bit(name: str) -> None:
    task = get_task(name)
    base = _rollout(MujocoBackend(task), 5)
    backend = MujocoBackend(task)
    backend.randomize(nominal_params())
    assert _rollout(backend, 5) == base
    # randomize then back to nominal restores the baseline exactly (the backend re-scales from a pristine copy)
    backend.randomize(sample_params(task, 31, SALT))
    assert _rollout(backend, 5) != base
    backend.randomize(nominal_params())
    assert _rollout(backend, 5) == base
    backend.randomize(None)
    assert _rollout(backend, 5) == base


def test_nominal_episode_with_explicit_nominal_params_matches_plain_run(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    a = run_episode(task, task.reference_path, 3, False, tmp_path / "a")
    b = run_episode(task, task.reference_path, 3, False, tmp_path / "b", randomization=nominal_params())
    assert (a.metrics, a.steps, a.sim_time, a.passed) == (b.metrics, b.steps, b.sim_time, b.passed)
    assert a.randomization is None and b.randomization == nominal_params()
    assert is_nominal(nominal_params()) and is_nominal(None)


def test_model_fields_are_scaled() -> None:
    model = mujoco.MjModel.from_xml_path(str(get_task("so101_pick_place").xml_path))
    base = {k: getattr(model, k).copy() for k in ("body_mass", "geom_friction", "dof_damping", "actuator_gainprm", "actuator_biasprm")}
    p = {**nominal_params(), "body_mass_scale": 1.1, "geom_friction_scale": 0.8, "joint_damping_scale": 1.25, "actuator_gain_scale": 0.9}
    apply_to_model(model, p)
    assert np.allclose(model.body_mass, base["body_mass"] * 1.1)
    assert np.allclose(model.geom_friction, base["geom_friction"] * 0.8)
    assert np.allclose(model.dof_damping, base["dof_damping"] * 1.25)
    assert np.allclose(model.actuator_gainprm[:, 0], base["actuator_gainprm"][:, 0] * 0.9)
    assert np.allclose(model.actuator_biasprm[:, 1], base["actuator_biasprm"][:, 1] * 0.9)  # position actuators: kp = -bias[1]
    assert np.allclose(model.actuator_biasprm[:, 2], base["actuator_biasprm"][:, 2] * 0.9)  # velocity damping: kv = -bias[2]
    r = ModelRandomizer(model)  # captures the *scaled* model as its baseline; applying twice must not compound
    r.apply(model, p)
    r.apply(model, p)
    assert np.allclose(model.body_mass, base["body_mass"] * 1.1 * 1.1)


def test_actuator_gain_scale_preserves_velocity_setpoint() -> None:
    model = mujoco.MjModel.from_xml_path(str(get_task("block_push").xml_path))
    base_gain = model.actuator_gainprm[:, 0].copy()
    base_bias2 = model.actuator_biasprm[:, 2].copy()
    apply_to_model(model, {**nominal_params(), "actuator_gain_scale": 1.1})
    assert np.allclose(model.actuator_gainprm[:, 0], base_gain * 1.1)
    assert np.allclose(model.actuator_biasprm[:, 2], base_bias2 * 1.1)
    data = mujoco.MjData(model)
    data.qpos[2:4] = [0.5, 0.5]
    data.ctrl[:] = [0.5, 0.0]  # max ctrlrange is 0.5 m/s; scaling kv must not shift the target velocity
    for _ in range(500):
        mujoco.mj_step(model, data)
    assert data.qvel[0] == pytest.approx(0.5, abs=1e-4)


def test_run_episode_restores_nominal_on_reused_backend(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    clean = run_episode(task, task.reference_path, 0, False, tmp_path / "clean", backend=MujocoBackend(task))
    shared = MujocoBackend(task)
    rand = run_episode(task, task.reference_path, 1000, False, tmp_path / "rand", backend=shared, rand_salt=SALT)
    assert rand.randomization is not None and not is_nominal(rand.randomization)
    after = run_episode(task, task.reference_path, 0, False, tmp_path / "nom", backend=shared)
    assert after.randomization is None
    assert (after.metrics, after.steps, after.sim_time, after.passed) == (clean.metrics, clean.steps, clean.sim_time, clean.passed)


# --- latency ---------------------------------------------------------------------------------------------------


def _cartpole_fake(**kw) -> FakeBackend:
    zero = {"cart_x": 0.0, "cart_v": 0.0, "pole_angle": 0.0, "pole_vel": 0.0}
    return FakeBackend(1, obs_fn=lambda b: dict(zero), **kw)


COUNTER = "def control(obs, t):\n    return [round(t * 50) / 100]\n"  # action at control step k is k / 100


@pytest.mark.parametrize("n", [0, 1, 2, 3])
def test_latency_delays_actions_by_exactly_n_steps(tmp_path: Path, n: int) -> None:
    task = get_task("cartpole_balance")
    ctrl = _write(tmp_path, COUNTER)
    fake = _cartpole_fake()
    run_episode(task, ctrl, 1, False, tmp_path / "o", backend=fake, randomization={**nominal_params(), "latency_steps": n})
    steps = round(task.time_limit * task.control_hz)
    assert fake.steps == steps  # the same number of sim steps; the first n steps simply get no delayed command yet
    assert len(fake.actions) == steps - n
    assert [a[0] for a in fake.actions[:5]] == pytest.approx([k / 100 for k in range(5)])  # step-k command lands n steps later


def test_latency_in_mujoco_moves_the_response_by_n_steps(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    pulse = _write(tmp_path, "def control(obs, t):\n    return [10.0] if t < 0.01 else [0.0]\n")

    class Rec(MujocoBackend):
        def __init__(self, t):
            super().__init__(t)
            self.v: list[float] = []

        def observe(self):
            o = super().observe()
            self.v.append(o["cart_v"])
            return o

    def first_diff(v: list[float], ref: list[float]) -> int:
        return next(i for i, (a, b) in enumerate(zip(v, ref)) if abs(a - b) > 1e-9)

    idle = _write(tmp_path, "def control(obs, t):\n    return [0.0]\n", "idle.py")
    rec0 = Rec(task)
    run_episode(task, idle, 1, False, tmp_path / "idle", backend=rec0)  # the pole's own swing moves the cart a little
    first = {}
    for n in (0, 1, 3):
        rec = Rec(task)
        run_episode(task, pulse, 1, False, tmp_path / f"o{n}", backend=rec, randomization={**nominal_params(), "latency_steps": n})
        first[n] = first_diff(rec.v, rec0.v)
    assert first == {0: 1, 1: 2, 3: 4}


# --- sensor noise ----------------------------------------------------------------------------------------------


def _noise(task_name: str, seed: int, salt: str = SALT, q: float = 0.01, qd: float = 0.1) -> SensorNoise:
    task = get_task(task_name)
    return SensorNoise(load_config(task), {**nominal_params(), "sensor_noise_q_std": q, "sensor_noise_qd_std": qd}, task_name, seed, salt)


OBS = {"cart_x": 0.0, "cart_v": 0.0, "pole_angle": 0.1, "pole_vel": 0.0}


def test_noise_is_seeded_and_reproducible() -> None:
    a, b = _noise("cartpole_balance", 5), _noise("cartpole_balance", 5)
    seq_a, seq_b = [a(OBS) for _ in range(20)], [b(OBS) for _ in range(20)]
    assert seq_a == seq_b
    assert seq_a[0] != seq_a[1]  # fresh draw every call
    assert [_noise("cartpole_balance", 6)(OBS)] != seq_a[:1]
    assert [_noise("cartpole_balance", 5, "other")(OBS)] != seq_a[:1]


def test_noise_touches_only_q_and_qd_keys_and_never_mutates_input() -> None:
    obs = {**OBS, "extra": [1.0, 2.0]}
    before = json.dumps(obs)
    out = _noise("cartpole_balance", 5)(obs)
    assert json.dumps(obs) == before
    assert out["extra"] == [1.0, 2.0]
    assert all(out[k] != obs[k] for k in ("cart_x", "cart_v", "pole_angle", "pole_vel"))


def test_zero_std_noise_is_identity_and_so101_dict_keys_are_perturbed() -> None:
    assert _noise("cartpole_balance", 5, q=0.0, qd=0.0)(OBS) == OBS
    task = get_task("so101_reach")
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    task.reset(model, data, np.random.default_rng(1))
    obs = task.observe(model, data)
    out = _noise("so101_reach", 1, q=0.001, qd=0.01)(obs)
    assert out["state"].keys() == obs["state"].keys() and out["state"] != obs["state"]
    assert out["ee"] == obs["ee"]  # derived end-effector quantities are not perturbed


def test_controller_sees_noisy_obs_but_verifier_keeps_true_obs(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    echo = _write(tmp_path, "def control(obs, t):\n    return [obs['pole_angle']]\n")
    fake = _cartpole_fake()
    params = {**nominal_params(), "sensor_noise_q_std": 0.05}
    r = run_episode(task, echo, 4, False, tmp_path / "o", backend=fake, rand_salt=SALT, randomization=params)
    assert r.passed and r.metrics["max_angle"] == 0.0  # verifier history holds the true (zero) angle
    got = [a[0] for a in fake.actions]
    assert any(abs(x) > 1e-3 for x in got)
    expect = _noise("cartpole_balance", 4, SALT, q=0.05, qd=0.0)
    ref = [expect({"cart_x": 0.0, "cart_v": 0.0, "pole_angle": 0.0, "pole_vel": 0.0})["pole_angle"] for _ in range(len(got))]
    # draw order per call: cart_x, pole_angle (q_keys order), then cart_v, pole_vel -> the same stream, same values
    assert got == pytest.approx(ref)


# --- wiring: visible seeds nominal, held-out randomized and recorded ------------------------------------------------


@pytest.mark.parametrize("name", ENABLED)
def test_visible_seeds_are_untouched(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    report = evaluate(task, task.reference_path, VISIBLE_SEEDS, tmp_path, render=False)
    assert report.passed
    assert all(s.randomization is None for s in report.seeds)
    assert '"randomization": null' in report.to_json()
    assert "Randomized physics" not in report_markdown(report)


def test_visible_run_is_identical_to_pre_randomization_behaviour(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    plain = evaluate(task, task.reference_path, [0, 1, 2], tmp_path / "a", render=False)
    baseline = [
        run_episode(task, task.reference_path, s, False, tmp_path / f"nom_{s}", randomization=nominal_params())
        for s in [0, 1, 2]
    ]
    assert all(s.randomization is None for s in plain.seeds)
    assert [s.metrics for s in plain.seeds] == [s.metrics for s in baseline]
    assert [s.steps for s in plain.seeds] == [s.steps for s in baseline]
    # both explicit and public-dev ("") salts perturb physics relative to the nominal baseline
    for tag, salt in (("salted", SALT), ("pubdev", "")):
        rand = evaluate(task, task.reference_path, [0, 1, 2], tmp_path / tag, render=False, rand_salt=salt)
        assert [s.metrics for s in rand.seeds] != [s.metrics for s in baseline]


def test_params_recorded_in_report_json(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    seeds = [1001, 1002]
    report = evaluate(task, task.reference_path, seeds, tmp_path, render=False, rand_salt=SALT)
    data = json.loads((tmp_path / "report.json").read_text())
    for seed, entry in zip(seeds, data["seeds"]):
        assert entry["randomization"] == sample_params(task, seed, SALT)
    again = EpisodeReport.from_json((tmp_path / "report.json").read_text())
    assert again == report
    assert "Randomized physics: body_mass_scale=" in report_markdown(report)
    # reports written before this feature have no field and still load
    del data["seeds"][0]["randomization"]
    assert EpisodeReport.from_json(json.dumps(data)).seeds[0].randomization is None


def test_heldout_report_uses_the_salt_and_public_dev_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    task = get_task("cartpole_balance")
    dev = heldout_report(task, task.reference_path)
    assert [s.seed for s in dev.seeds] == DEFAULT_HELDOUT
    assert [s.randomization for s in dev.seeds] == [sample_params(task, s, "") for s in DEFAULT_HELDOUT]
    salted = heldout_report(task, task.reference_path, config=resolve_heldout_config(salt="s3cret"))
    seeds = derive_heldout_seeds(task.name, "s3cret")
    assert [s.randomization for s in salted.seeds] == [sample_params(task, s, "s3cret") for s in seeds]
    recorded = heldout_randomization(salted)
    assert len(recorded) == len(seeds) and all("seed" not in p for p in recorded)  # held-out seed ids stay secret
    assert "s3cret" not in json.dumps(recorded)


def test_solve_records_heldout_randomization_in_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(SALT_ENV_VAR, "run-salt-xyz")
    task = get_task("cartpole_balance")
    run = solve(task, _RefAgent(task), 1, tmp_path / "runs", tmp_path / "results", render=False)
    assert run.solved
    rec = run.attempts[0].heldout_randomization
    assert len(rec) == len(DEFAULT_HELDOUT) and all(set(p) == set(PARAM_KEYS) for p in rec)
    saved = next((tmp_path / "results").glob("*.json"))
    assert RunResult.from_json(saved.read_text()) == run
    assert "run-salt-xyz" not in saved.read_text()
    # a visible-seed eval report the agent can read carries no randomization
    for rep in (tmp_path / "runs").rglob("report.json"):
        assert all(s["randomization"] is None for s in json.loads(rep.read_text())["seeds"])


# --- physics really change -------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ENABLED)
def test_open_loop_trajectory_differs_on_a_randomized_seed(name: str) -> None:
    task = get_task(name)
    nominal = _rollout(MujocoBackend(task), 7, steps=80)
    backend = MujocoBackend(task)
    backend.randomize(sample_params(task, 1007, SALT))
    rand = _rollout(backend, 7, steps=80)
    assert json.dumps(rand[-1]) != json.dumps(nominal[-1])


def test_each_physics_knob_alone_changes_the_trajectory() -> None:
    task = get_task("arm_reach")
    base = _rollout(MujocoBackend(task), 2)[-1]["q"]
    for key, value in [("body_mass_scale", 1.2), ("joint_damping_scale", 1.5), ("actuator_gain_scale", 0.8)]:
        backend = MujocoBackend(task)
        backend.randomize({**nominal_params(), key: value})
        assert _rollout(backend, 2)[-1]["q"] != base, key


# --- the reference controllers pass randomized held-out ---------------------------------------------------------


@pytest.mark.parametrize("name", ENABLED)
def test_reference_controller_passes_30_randomized_heldout_seeds(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    seeds = derive_heldout_seeds(name, "ref-check-salt", "r1", count=30)
    report = evaluate(task, task.reference_path, seeds, tmp_path, render=False, rand_salt="ref-check-salt")
    failed = [(s.seed, s.failure_reason, s.randomization) for s in report.seeds if not s.passed]
    assert not failed, failed
    assert all(s.randomization and not is_nominal(s.randomization) for s in report.seeds)


# --- versioning: old results are stale and regrade re-scores under randomization --------------------------------------


def test_results_from_before_the_bump_are_stale_and_regrade_picks_up_randomization(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from robocoder.cli import main as cli_main
    from robocoder.loop import save_result
    from robocoder.taskversion import task_hash

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    cart = get_task("cartpole_balance")
    cart_code = cart.reference_path.read_text()
    cart_run = RunResult(
        agent="claude", model="default", task=cart.name, solved=True, attempts_used=1,
        attempts=[AttemptRecord(1, True, [], 1.0, 1.0, "ok", cart_code, heldout_passed=True, heldout_pass_rate=1.0)],
        total_wall_seconds=1.0, started_at="2026-12-13T00:00:00+00:00", harness_version="0.1.0", git_commit="old",
        run_id="old00001", heldout_passed=True, heldout_pass_rate=1.0, heldout_mode="public-dev",
        task_version=2, task_hash="0" * 64,
    )
    # Brittle controller that passes visible + nominal held-out seeds, so regrade only flips it if held-out is randomized
    arm = get_task("arm_reach")
    arm_brittle = (
        arm.reference_path.read_text()
        .replace("KP = (60.0, 20.0)", "KP = (10.0, 5.0)")
        .replace("KD = (8.0, 1.0)", "KD = (3.0, 0.5)")
    )
    assert arm_brittle != arm.reference_path.read_text()
    brittle_path = _write(tmp_path, arm_brittle, "brittle_arm.py")
    assert evaluate(arm, brittle_path, DEFAULT_HELDOUT, tmp_path / "nom_ho", render=False).passed
    arm_run = RunResult(
        agent="claude", model="default", task=arm.name, solved=True, attempts_used=1,
        attempts=[AttemptRecord(1, True, [], 1.0, 1.0, "ok", arm_brittle, heldout_passed=True, heldout_pass_rate=1.0)],
        total_wall_seconds=1.0, started_at="2026-12-13T00:00:00+00:00", harness_version="0.1.0", git_commit="old",
        run_id="old00002", heldout_passed=True, heldout_pass_rate=1.0, heldout_mode="public-dev",
        task_version=1, task_hash="0" * 64,
    )
    assert stale_runs_count([cart_run, arm_run]) == 2
    cart_path = save_result(cart_run, cart_code, tmp_path / "results")
    arm_path = save_result(arm_run, arm_brittle, tmp_path / "results")
    assert cli_main(["regrade"]) == 0
    after_cart = RunResult.from_json(cart_path.read_text())
    assert after_cart.task_version == cart.version == 4 and after_cart.task_hash == task_hash(cart)
    assert after_cart.solved and after_cart.regrades[-1]["previous"]["task_version"] == 2
    after_arm = RunResult.from_json(arm_path.read_text())
    assert after_arm.task_version == arm.version == 3 and after_arm.task_hash == task_hash(arm)
    assert not after_arm.solved and after_arm.heldout_passed is False
    assert after_arm.regrades[-1]["failure_reasons"] == ["heldout_failed"]
    assert stale_runs_count([after_cart, after_arm]) == 0

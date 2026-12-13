"""Replay first-divergence step for an edited action under action latency L (docs/ARCHITECTURE.md wording).

Established by these tests (cartpole_balance, latency_steps=L, edit action k):
- un-rechained edit (hashes untouched): bit-exact reports step k (chain hashes the pre-queue action); tolerance mode k+L+1.
- re-chained edit (chain, trajectory and action-log hashes recomputed): first shows at k+L+1 in both modes.
- re-chained edits to the last L actions never reach an observation: replay verifies (hashes are the only guard).
"""
import dataclasses

import pytest

from robocoder import replay as rp
from robocoder.episode import run_episode
from robocoder.randomize import nominal_params
from robocoder.replay_record import CHAIN_SEED, action_log_hash, chain_link, dump_json, load_json
from robocoder.taskversion import task_hash
from robocoder.tasks import get_task
from robocoder.types import EpisodeReport

K = 20


@pytest.fixture(params=[1, 2], ids=["L1", "L2"])
def L(request, monkeypatch):
    # The shipped configs cap latency at 1 step; widen the range for L=2 so the general k+L(+1) rule is exercised.
    real = rp.load_config

    def wide(task):
        cfg = real(task)
        return dataclasses.replace(cfg, ranges={**cfg.ranges, "latency_steps": (0, 2)})

    monkeypatch.setattr(rp, "load_config", wide)
    return request.param


def _record(tmp_path, L):
    t = get_task("cartpole_balance")
    params = {**nominal_params(), "body_mass_scale": 1.05, "latency_steps": L}
    res = run_episode(t, t.reference_path, 5, False, tmp_path / "seed_5", randomization=params)
    report = EpisodeReport(task=t.name, controller_sha256="", passed=res.passed, seeds=[res], wall_seconds=0,
                           isolation="none", task_version=t.version, task_hash=task_hash(t))
    (tmp_path / "report.json").write_text(report.to_json())
    return report


def _edit(tmp_path, k, rechain):
    f = tmp_path / "seed_5" / "replay.json.gz"
    data = load_json(f)
    data["actions"][k][0] += 0.5
    if rechain:
        prev, chain = CHAIN_SEED, []
        for i, o in enumerate(data["obs"]):
            prev = chain_link(prev, o, data["actions"][i] if i < len(data["actions"]) else None)
            chain.append(prev.hex())
        data["chain"] = [c[:16] for c in chain]
        data["trajectory_sha256"] = chain[-1]
        report = EpisodeReport.from_json((tmp_path / "report.json").read_text())
        report.seeds[0] = dataclasses.replace(report.seeds[0], trajectory_sha256=chain[-1],
                                              action_log_sha256=action_log_hash(data["actions"]))
        (tmp_path / "report.json").write_text(report.to_json())
    dump_json(f, data)


def _replay(tmp_path, mode, monkeypatch):
    if mode == "tolerance":
        monkeypatch.setattr(rp, "_same_platform", lambda a, b: False)
    (r,) = rp.replay(tmp_path, write=False)
    assert r.mode == mode
    return r


def test_baseline_verifies(tmp_path, L, monkeypatch):
    _record(tmp_path, L)
    assert _replay(tmp_path, "bit-exact", monkeypatch).status == "verified"


@pytest.mark.parametrize("mode", ["bit-exact", "tolerance"])
def test_unrechained_edit(tmp_path, L, monkeypatch, mode):
    expected = K if mode == "bit-exact" else K + L + 1
    _record(tmp_path, L)
    _edit(tmp_path, K, rechain=False)
    r = _replay(tmp_path, mode, monkeypatch)
    assert r.status == "diverged" and r.tampered
    assert r.first_divergent_step == expected


@pytest.mark.parametrize("mode", ["bit-exact", "tolerance"])
def test_rechained_edit_first_shows_at_k_plus_L_plus_1(tmp_path, L, monkeypatch, mode):
    _record(tmp_path, L)
    _edit(tmp_path, K, rechain=True)
    r = _replay(tmp_path, mode, monkeypatch)
    assert r.status == "diverged" and not r.tampered
    assert r.first_divergent_step == K + L + 1


def test_rechained_edit_of_trailing_actions_is_invisible_to_replay(tmp_path, L, monkeypatch):
    rep = _record(tmp_path, L)
    n_actions = rep.seeds[0].steps
    _edit(tmp_path, n_actions - L, rechain=True)  # first of the last L actions: lands after the final observation
    r = _replay(tmp_path, "bit-exact", monkeypatch)
    assert r.status == "verified"
    _edit(tmp_path, n_actions - L - 1, rechain=True)  # one earlier: lands on the last observation
    assert _replay(tmp_path, "bit-exact", monkeypatch).first_divergent_step == n_actions

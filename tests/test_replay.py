import json
import shutil
from pathlib import Path

import pytest

from robocoder import replay as rp
from robocoder.cli import main
from robocoder.episode import evaluate
from robocoder.replay_record import dump_json, load_json
from robocoder.tasks import get_task
from robocoder.types import EpisodeReport

TASK = get_task("cartpole_balance")


def _ref(tmp_path: Path) -> Path:
    dst = tmp_path / "controller.py"
    shutil.copy(TASK.reference_path, dst)
    return dst


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("rep")
    evaluate(TASK, _ref(d), [0], d / "out", render=False)
    return d / "out"


def _copy(run_dir: Path, tmp_path: Path) -> Path:
    dst = tmp_path / "out"
    shutil.copytree(run_dir, dst)
    return dst


def test_records_and_verifies_bit_exact(run_dir):
    report = EpisodeReport.from_json((run_dir / "report.json").read_text())
    s = report.seeds[0]
    assert s.replay_file and (run_dir / s.replay_file).is_file()
    assert s.trajectory_sha256 and s.action_log_sha256 and {"mujoco", "numpy", "python", "machine"} <= set(s.env)
    res = rp.replay(run_dir, write=False)
    assert [(r.status, r.mode) for r in res] == [("verified", "bit-exact")]
    assert res[0].steps > 100


def test_writes_check_file(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    rp.replay(d / "report.json")
    assert json.loads((d / "seed_0" / "replay_check.json").read_text())["status"] == "verified"


def test_tampered_actions_diverge(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    f = d / "seed_0" / "replay.json.gz"
    data = load_json(f)
    data["actions"][40][0] += 1.0
    dump_json(f, data)
    (r,) = rp.replay(d, write=False)
    assert r.status == "diverged" and r.tampered
    assert r.first_divergent_step == 40
    assert any("tampered" in x for x in r.differences)


def test_physical_divergence_without_tamper_flag(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    rep = json.loads((d / "report.json").read_text())
    rep["seeds"][0]["action_log_sha256"] = None
    rep["seeds"][0]["trajectory_sha256"] = None
    (d / "report.json").write_text(json.dumps(rep))
    f = d / "seed_0" / "replay.json.gz"
    data = load_json(f)
    data["actions"][10][0] += 1.0
    dump_json(f, data)
    (r,) = rp.replay(d, write=False)
    assert r.status == "diverged" and not r.tampered and r.first_divergent_step == 10


def test_tolerance_mode_on_other_platform(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    _edit_report(d, lambda sr: sr["env"].update(machine="other"))
    (r,) = rp.replay(d, write=False)
    assert (r.status, r.mode) == ("verified", "tolerance")


def test_forged_file_env_does_not_downgrade_mode(run_dir, tmp_path):  # finding 1
    d = _copy(run_dir, tmp_path)
    _edit_file(d, lambda x: x["env"].update(machine="forged"))
    (r,) = rp.replay(d, write=False)
    assert r.mode == "bit-exact"


def test_task_changed(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    rep = json.loads((d / "report.json").read_text())
    rep["task_version"] = 99
    (d / "report.json").write_text(json.dumps(rep))
    (r,) = rp.replay(d, write=False)
    assert r.status == "task_changed" and "99" in r.differences[0]


def test_no_replay_data_old_report(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    rep = json.loads((d / "report.json").read_text())
    for k in ("replay_file", "trajectory_sha256", "action_log_sha256", "env"):
        rep["seeds"][0].pop(k)
    (d / "report.json").write_text(json.dumps(rep))
    assert EpisodeReport.from_json((d / "report.json").read_text()).seeds[0].replay_file is None
    (r,) = rp.replay(d, write=False)
    assert r.status == "no_replay_data"
    assert main(["replay", str(d)]) == 1


def test_missing_file_is_no_replay_data(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    (d / "seed_0" / "replay.json.gz").unlink()
    assert rp.replay(d, write=False)[0].status == "no_replay_data"


def test_failed_episode_replays(tmp_path):
    c = tmp_path / "zero.py"
    c.write_text("def control(obs, t):\n    return [0.0]\n")
    rep = evaluate(TASK, c, [0], tmp_path / "o", render=False)
    assert not rep.passed
    (r,) = rp.replay(tmp_path / "o", write=False)
    assert r.status == "verified"


def test_crashing_controller_replays(tmp_path):
    c = tmp_path / "bad.py"
    c.write_text("def control(obs, t):\n    if t > 0.5:\n        raise RuntimeError('x')\n    return [0.0]\n")
    rep = evaluate(TASK, c, [0], tmp_path / "o", render=False)
    assert rep.seeds[0].failure_reason
    (r,) = rp.replay(tmp_path / "o", write=False)
    assert r.status == "verified" and r.steps > 0


def test_safety_trip_replays(tmp_path):
    task = get_task("arm_reach")
    c = tmp_path / "wild.py"
    c.write_text("def control(obs, t):\n    return [15.0, 15.0]\n")
    rep = evaluate(task, c, [0], tmp_path / "o", render=False)
    assert rep.seeds[0].safety is not None
    (r,) = rp.replay(tmp_path / "o", write=False)
    assert r.status == "verified"


def test_determinism_two_runs_same_hash(tmp_path):
    c = _ref(tmp_path)
    a = evaluate(TASK, c, [0, 1], tmp_path / "a", render=False)
    b = evaluate(TASK, c, [0, 1], tmp_path / "b", render=False)
    assert [s.trajectory_sha256 for s in a.seeds] == [s.trajectory_sha256 for s in b.seeds]
    assert a.seeds[0].trajectory_sha256 != a.seeds[1].trajectory_sha256


def test_cli_exit_codes_and_json(run_dir, tmp_path, capsys):
    d = _copy(run_dir, tmp_path)
    assert main(["replay", str(d), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["status"] == "verified"
    assert main(["replay", str(d / "report.json"), "--seed", "0"]) == 0
    f = d / "seed_0" / "replay.json.gz"
    data = load_json(f)
    data["actions"][5][0] += 1.0
    dump_json(f, data)
    assert main(["replay", str(d)]) == 1
    assert main(["replay", str(tmp_path / "nothing")]) == 2


def _edit_report(d, fn):
    rep = json.loads((d / "report.json").read_text())
    fn(rep["seeds"][0])
    (d / "report.json").write_text(json.dumps(rep))


def _edit_file(d, fn):
    f = d / "seed_0" / "replay.json.gz"
    data = load_json(f)
    fn(data)
    dump_json(f, data)


def test_forged_obs_diverge(run_dir, tmp_path):  # finding 1
    d = _copy(run_dir, tmp_path)
    _edit_file(d, lambda x: x.update(obs=[[999.0] * len(o) for o in x["obs"]]))
    (r,) = rp.replay(d, write=False)
    assert r.status == "diverged"


def test_steps_mismatch_diverges(run_dir, tmp_path):  # finding 1
    d = _copy(run_dir, tmp_path)
    _edit_report(d, lambda sr: sr.update(steps=sr["steps"] + 3))
    assert rp.replay(d, write=False)[0].status == "diverged"


def test_swapped_trajectory_hash_diverges(run_dir, tmp_path):  # finding 1
    d = _copy(run_dir, tmp_path)
    _edit_report(d, lambda sr: sr.update(trajectory_sha256="0" * 64))
    assert rp.replay(d, write=False)[0].status == "diverged"


def test_overtime_recording_diverges(run_dir, tmp_path):  # finding 3
    d = _copy(run_dir, tmp_path)
    def fn(x):
        x["obs"] = x["obs"] + [x["obs"][-1]] * 2000
        x["actions"] = x["actions"] + [x["actions"][-1]] * 2000
    _edit_file(d, fn)
    assert rp.replay(d, write=False)[0].status == "diverged"


def test_zero_step_episode_no_crash(tmp_path):  # finding 5
    c = tmp_path / "bad.py"
    c.write_text("def control(obs, t):\n    return [\n")
    evaluate(TASK, c, [0], tmp_path / "o", render=False)
    (r,) = rp.replay(tmp_path / "o", write=False)
    assert r.status == "no_replay_data"


def test_safety_flip_diverges(tmp_path):  # finding 2
    task = get_task("arm_reach")
    c = tmp_path / "wild.py"
    c.write_text("def control(obs, t):\n    return [15.0, 15.0]\n")
    evaluate(task, c, [0], tmp_path / "o", render=False)
    d = tmp_path / "o"
    _edit_report(d, lambda sr: sr.update(passed=True, failure_reason=None))
    _edit_file(d, lambda x: x.update(termination="verdict"))
    assert rp.replay(d, write=False)[0].status == "diverged"


def test_malformed_files_never_crash(run_dir, tmp_path):  # finding 6
    import gzip
    d = _copy(run_dir, tmp_path)
    f = d / "seed_0" / "replay.json.gz"
    for payload in (b"[]", b"null", b'{"actions":[],"obs":[],"chain":[],"verdict":{}}'):
        with gzip.open(f, "wb") as g:
            g.write(payload)
        assert rp.replay(d, write=False)[0].status in ("no_replay_data", "diverged")
    raw = bytearray(f.read_bytes()); raw[20] ^= 0xFF; f.write_bytes(bytes(raw))
    assert rp.replay(d, write=False)[0].status in ("no_replay_data", "diverged")
    _edit_report(d, lambda sr: None)
    (d / "report.json").write_text("not json")
    assert rp.replay(d, write=False)[0].status == "no_replay_data"


def test_path_escape_and_bad_seed(run_dir, tmp_path):  # finding 4
    d = _copy(run_dir, tmp_path)
    _edit_report(d, lambda sr: sr.update(replay_file=str(run_dir / "seed_0" / "replay.json.gz")))
    assert rp.replay(d, write=False)[0].status == "no_replay_data"
    _edit_report(d, lambda sr: sr.update(replay_file="../x.gz"))
    assert rp.replay(d, write=False)[0].status == "no_replay_data"
    _edit_report(d, lambda sr: sr.update(replay_file=None, seed="0/../../escaped"))
    assert rp.replay(d, write=True)[0].status == "no_replay_data"
    assert not (tmp_path / "escaped").exists()


def test_tolerance_mode_detects_edited_clipped_action(tmp_path):  # finding 7
    c = tmp_path / "sat.py"
    c.write_text("def control(obs, t):\n    return [10.0]\n")
    evaluate(TASK, c, [0], tmp_path / "o", render=False)
    d = tmp_path / "o"
    _edit_report(d, lambda sr: sr.update(env={**sr["env"], "machine": "other"}, action_log_sha256=None))
    _edit_file(d, lambda x: x["actions"][0].__setitem__(0, 9999.0))
    assert rp.replay(d, write=False)[0].status == "diverged"


def test_environment_records_imageio_and_pillow(run_dir):
    import PIL
    import imageio
    from robocoder.replay_record import environment

    env = environment()
    assert env["imageio"] == imageio.__version__
    assert env["pillow"] == PIL.__version__
    report = EpisodeReport.from_json((run_dir / "report.json").read_text())
    s_env = report.seeds[0].env
    assert s_env is not None
    assert s_env["imageio"] == imageio.__version__
    assert s_env["pillow"] == PIL.__version__


def test_environment_records_missing_when_render_packages_absent(monkeypatch):
    import sys
    from robocoder.replay_record import environment

    monkeypatch.setitem(sys.modules, "imageio", None)
    monkeypatch.setitem(sys.modules, "PIL", None)
    env = environment()
    assert env["imageio"] == "missing"
    assert env["pillow"] == "missing"
    assert env["mujoco"] and env["numpy"]


def test_old_report_without_imageio_pillow_replays_bit_exact_with_empty_env_diff(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    def strip_render(d_env):
        d_env.pop("imageio", None)
        d_env.pop("pillow", None)
    _edit_report(d, lambda sr: strip_render(sr["env"]))
    _edit_file(d, lambda x: strip_render(x["env"]))
    (r,) = rp.replay(d, write=False)
    assert (r.status, r.mode) == ("verified", "bit-exact")
    assert r.env_diff == {}


def test_imageio_pillow_mismatch_keeps_bit_exact_mode(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    _edit_report(d, lambda sr: sr["env"].update(imageio="0.0.1", pillow="0.0.1"))
    (r,) = rp.replay(d, write=False)
    assert (r.status, r.mode) == ("verified", "bit-exact")


def test_replay_env_diff_empty_when_matching(run_dir, tmp_path):
    d = _copy(run_dir, tmp_path)
    res = rp.replay(d, write=True)
    assert res[0].env_diff == {}
    check = json.loads((d / "seed_0" / "replay_check.json").read_text())
    assert check["env_diff"] == {}
    assert rp.summarize(res)["env_diff"] == {}


def test_replay_env_diff_includes_imageio_pillow_when_both_recorded(run_dir, tmp_path):
    import PIL
    import imageio

    d = _copy(run_dir, tmp_path)
    _edit_report(d, lambda sr: sr["env"].update(imageio="0.0.1", pillow="0.0.2"))
    res = rp.replay(d, write=True)
    (r,) = res
    assert (r.status, r.mode) == ("verified", "bit-exact")
    expected = {
        "imageio": {"recorded": "0.0.1", "current": imageio.__version__},
        "pillow": {"recorded": "0.0.2", "current": PIL.__version__},
    }
    assert r.env_diff == expected
    assert json.loads((d / "seed_0" / "replay_check.json").read_text())["env_diff"] == expected
    assert rp.summarize(res)["env_diff"] == expected


def test_replay_env_diff_reports_missing_when_render_packages_absent_now(run_dir, tmp_path, monkeypatch):
    import sys
    import PIL
    import imageio

    rec_imageio = imageio.__version__
    rec_pillow = PIL.__version__
    d = _copy(run_dir, tmp_path)
    monkeypatch.setitem(sys.modules, "imageio", None)
    monkeypatch.setitem(sys.modules, "PIL", None)
    (r,) = rp.replay(d, write=False)
    assert (r.status, r.mode) == ("verified", "bit-exact")
    assert r.env_diff == {
        "imageio": {"recorded": rec_imageio, "current": "missing"},
        "pillow": {"recorded": rec_pillow, "current": "missing"},
    }


def test_replay_env_diff_preserved_on_task_changed_and_no_replay_data(run_dir, tmp_path):
    import mujoco

    expected = {"mujoco": {"recorded": "3.0.0", "current": mujoco.__version__}}

    # task_changed with recorded env diff
    d_tc = _copy(run_dir, tmp_path / "tc")
    rep = json.loads((d_tc / "report.json").read_text())
    rep["task_version"] = 99
    rep["seeds"][0]["env"]["mujoco"] = "3.0.0"
    (d_tc / "report.json").write_text(json.dumps(rep))
    res_tc = rp.replay(d_tc, write=True)
    assert res_tc[0].status == "task_changed"
    assert res_tc[0].env_diff == expected
    assert json.loads((d_tc / "seed_0" / "replay_check.json").read_text())["env_diff"] == expected
    assert rp.summarize(res_tc)["env_diff"] == expected

    # no_replay_data (missing replay file) with recorded env diff
    d_missing = _copy(run_dir, tmp_path / "missing")
    _edit_report(d_missing, lambda sr: sr["env"].update(mujoco="3.0.0"))
    (d_missing / "seed_0" / "replay.json.gz").unlink()
    res_missing = rp.replay(d_missing, write=True)
    assert res_missing[0].status == "no_replay_data"
    assert res_missing[0].env_diff == expected
    assert json.loads((d_missing / "seed_0" / "replay_check.json").read_text())["env_diff"] == expected
    assert rp.summarize(res_missing)["env_diff"] == expected

    # no_replay_data (replay_file=None) with recorded env diff
    d_none = _copy(run_dir, tmp_path / "none")
    _edit_report(d_none, lambda sr: sr.update(replay_file=None, env={**sr["env"], "mujoco": "3.0.0"}))
    res_none = rp.replay(d_none, write=False)
    assert res_none[0].status == "no_replay_data"
    assert res_none[0].env_diff == expected


def test_replay_env_diff_on_diverged_version_change_and_cli(run_dir, tmp_path, capsys):
    import mujoco

    d = _copy(run_dir, tmp_path)
    _edit_report(d, lambda sr: sr["env"].update(mujoco="3.0.0"))
    _edit_file(d, lambda x: x["actions"][10].__setitem__(0, x["actions"][10][0] + 1.0))

    assert main(["replay", str(d), "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out[0]["status"] == "diverged"
    assert out[0]["mode"] == "tolerance"
    assert out[0]["env_diff"] == {"mujoco": {"recorded": "3.0.0", "current": mujoco.__version__}}

    check = json.loads((d / "seed_0" / "replay_check.json").read_text())
    assert check["env_diff"] == {"mujoco": {"recorded": "3.0.0", "current": mujoco.__version__}}

    assert main(["replay", str(d)]) == 1
    table = capsys.readouterr().out
    assert "mujoco" in table and "3.0.0" in table


def test_exception_fallback_still_reports_env_diff(monkeypatch, tmp_path):
    from types import SimpleNamespace

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(rp, "_replay_seed", boom)
    monkeypatch.setattr(rp, "environment", lambda: {"mujoco": "2.0", "numpy": "1.0"})
    sr = SimpleNamespace(seed=0, env={"mujoco": "1.0", "numpy": "1.0"})
    r = rp.replay_seed(None, tmp_path, sr)
    assert r.status == "diverged"
    assert r.env_diff == {"mujoco": {"recorded": "1.0", "current": "2.0"}}


def test_exception_fallback_env_diff_failure_is_swallowed(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(rp, "_replay_seed", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(rp, "diff_environments", lambda *a, **k: 1 / 0)
    r = rp.replay_seed(None, tmp_path, SimpleNamespace(seed=0, env=None))
    assert r.status == "diverged" and r.env_diff == {}


def test_summarize_env_diff_keeps_all_distinct_recorded_values():
    def res(seed, rec, cur="3.1.0"):
        return rp.SeedReplayResult(seed, "verified", "tolerance", 1, env_diff={"mujoco": {"recorded": rec, "current": cur}})

    s = rp.summarize([res(0, "3.0.0"), res(1, "3.0.5"), res(2, "3.0.0")])
    d = s["env_diff"]["mujoco"]
    assert d["recorded_values"] == ["3.0.0", "3.0.5"]  # distinct, first-seen order
    assert d["recorded"] == "3.0.0" and d["current"] == "3.1.0"  # legacy fields keep the first value
    assert "current_values" not in d  # only one distinct current value
    # a key seen in only some seeds is still reported
    s2 = rp.summarize([res(0, "3.0.0"), rp.SeedReplayResult(1, "verified")])
    assert s2["env_diff"]["mujoco"] == {"recorded": "3.0.0", "current": "3.1.0"}


def test_replay_of_run_result_json_explains_it_is_not_a_report(tmp_path, capsys):
    p = tmp_path / "run1.json"
    p.write_text(json.dumps({"run_id": "r1", "agent": "a", "task": "cartpole_balance", "attempts": []}))
    rc = main(["replay", str(p)])
    out = capsys.readouterr()
    text = out.out + out.err
    assert rc != 0
    assert "KeyError" not in text
    assert "run result" in text and "runs/<run_dir>" in text and "report.json" in text

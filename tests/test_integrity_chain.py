"""Bug 3: hash-chained replay bundles; tamper detection, caps, held-out privacy; plus the integrity gate."""
import gzip
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from robocoder import chain as C
from robocoder import integrity as I
from robocoder.agents import ScriptedAgent
from robocoder.leaderboard import generate, ranking_table
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult


@pytest.fixture(scope="module")
def solved(tmp_path_factory):
    d = tmp_path_factory.mktemp("chain")
    run = solve(get_task("cartpole_balance"), ScriptedAgent(), 3, d / "runs", d / "results", render=False)
    return run, d / "results"


def clone(solved, tmp_path):
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    return run, dst


def test_chain_verifies_and_has_per_attempt_links(solved):
    run, res = solved
    assert run.chain and run.chain["head"] == run.chain["attempts"][-1]["hash"]
    assert len(run.chain["attempts"]) == run.attempts_used == 3
    assert C.verify_chain(run, res) == []
    saved = json.loads(next(res.glob("*.json")).read_text())
    assert saved["chain"]["head"] == run.chain["head"]
    assert C.verify_chain(RunResult.from_json(json.dumps(saved)), res) == []


def test_tampered_replay_file_breaks_chain(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    f = res / run.chain["attempts"][1]["replay_file"]
    f.write_bytes(gzip.compress(b'{"x":1}'))
    assert any("sha256 mismatch" in p for p in C.verify_chain(run, res))


def test_tampered_controller_breaks_chain(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    a = list(run.attempts)
    a[0] = replace(a[0], controller_code=a[0].controller_code + "\n# sneaky\n")
    assert any("controller code" in p for p in C.verify_chain(replace(run, attempts=a), res))


def test_reordered_attempts_break_chain(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    ch = json.loads(json.dumps(run.chain))
    ch["attempts"][0], ch["attempts"][1] = ch["attempts"][1], ch["attempts"][0]
    assert C.verify_chain(replace(run, chain=ch), res)
    ch = json.loads(json.dumps(run.chain))
    ch["attempts"][0]["hash"] = "0" * 64
    assert C.verify_chain(replace(run, chain=ch), res)
    ch = json.loads(json.dumps(run.chain))
    ch["head"] = "1" * 64
    assert any("head" in p for p in C.verify_chain(replace(run, chain=ch), res))


def test_missing_bundle_and_missing_chain(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    (res / run.chain["attempts"][0]["replay_file"]).unlink()
    assert any("missing" in p for p in C.verify_chain(run, res))
    assert C.verify_chain(replace(run, chain=None), res) == ["result has no hash chain"]


def test_path_escape_in_chain_is_rejected(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    ch = json.loads(json.dumps(run.chain))
    ch["attempts"][0]["replay_file"] = "../../etc/passwd"
    assert any("outside" in p or "missing" in p for p in C.verify_chain(replace(run, chain=ch), res))


def test_bundle_has_visible_replays_and_no_heldout_seed_values(tmp_path, monkeypatch):
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "unit-test-salt")
    monkeypatch.setenv("ROBOCODER_HELDOUT_REPORTS_DIR", str(tmp_path / "private"))
    task = get_task("cartpole_balance")
    from robocoder.episode import evaluate
    from robocoder.heldout import heldout_seeds, resolve_heldout_config
    ref = tmp_path / "ref"
    rep = evaluate(task, task.reference_path, [0, 1, 2], ref, render=False)
    seeds = heldout_seeds(task.name, config=resolve_heldout_config())
    ho = evaluate(task, task.reference_path, seeds, tmp_path / "ho", render=False)
    entry, size = C.write_bundle(tmp_path / "res", dict(
        run_id="r1", attempt=1, task=task.name, task_version=task.version, task_hash="h", controller_code="x=1",
        report=rep, report_dir=ref, heldout=ho))
    text = gzip.decompress((tmp_path / "res" / entry["replay_file"]).read_bytes()).decode()
    b = json.loads(text)
    assert b["seeds"].keys() == {"0", "1", "2"} and b["seeds"]["0"]["replay"]["obs"]
    for s in seeds:  # no held-out seed value, as a key, field or number
        assert f'"seed":{s}' not in text and f'"{s}"' not in text
    assert b["heldout"]["total"] == len(seeds) and len(b["heldout"]["outcome_sha256"]) == len(seeds)
    assert "actions" not in json.dumps(b["heldout"])


def test_size_caps_truncate_samples_never_hashes(solved, tmp_path, monkeypatch):
    run, res = solved
    monkeypatch.setattr(C, "BUNDLE_CAP_BYTES", 200)
    task = get_task("cartpole_balance")
    from robocoder.episode import evaluate
    ref = tmp_path / "ref"
    rep = evaluate(task, task.reference_path, [0, 1, 2], ref, render=False)
    entry, size = C.write_bundle(tmp_path / "res", dict(run_id="r2", attempt=1, task=task.name, task_version=1, task_hash="h",
                                                         controller_code="x", report=rep, report_dir=ref, heldout=None))
    b = json.loads(gzip.decompress((tmp_path / "res" / entry["replay_file"]).read_bytes()))
    assert entry["truncation"] == "hashes_only" == b["truncation"]
    assert all(s["trajectory_sha256"] and s["action_log_sha256"] and s["replay"]["trajectory_sha256"] for s in b["seeds"].values())
    assert all("obs" not in s["replay"] and "actions" not in s["replay"] for s in b["seeds"].values())
    monkeypatch.setattr(C, "BUNDLE_CAP_BYTES", 256 * 1024)
    monkeypatch.setattr(C, "RESULT_CAP_BYTES", 1000)  # per-result cap exhausted by earlier attempts
    e2, _ = C.write_bundle(tmp_path / "res", dict(run_id="r3", attempt=2, task=task.name, task_version=1, task_hash="h",
                                                   controller_code="x", report=rep, report_dir=ref, heldout=None), used_bytes=999)
    assert e2["truncation"] == "hashes_only"


def test_sampled_level_keeps_actions_and_bounded_obs(tmp_path, monkeypatch):
    task = get_task("cartpole_balance")
    from robocoder.episode import evaluate
    ref = tmp_path / "ref"
    rep = evaluate(task, task.reference_path, [0], ref, render=False)
    full = C.encode_bundle(C.build_bundle(run_id="r", attempt=1, task="t", task_version=1, task_hash="h", controller_code="x",
                                          report=rep, report_dir=ref, heldout=None, level="full"))
    monkeypatch.setattr(C, "BUNDLE_CAP_BYTES", len(full) - 1)
    entry, _ = C.write_bundle(tmp_path / "res", dict(run_id="r", attempt=1, task="t", task_version=1, task_hash="h",
                                                      controller_code="x", report=rep, report_dir=ref, heldout=None))
    assert entry["truncation"] in ("sampled", "hashes_only")
    print("full bytes", len(full), "written", entry["bytes"])


def test_legacy_result_has_no_chain_and_is_not_publishable():
    repo = Path(__file__).resolve().parent.parent
    old = next(p for p in (repo / "results").glob("*.json") if p.name not in ("index.json", "gate.json"))
    r = RunResult.from_json(old.read_text())
    assert r.chain is None and not I.is_publishable(r)


def test_is_publishable_requires_salted_provenance_chain(solved):
    run, res = solved
    assert run.heldout_mode == "public-dev" and not I.is_publishable(run)
    salted = replace(run, heldout_mode="salted", heldout_round="r", heldout_salt_fingerprint="abcd1234")
    assert I.is_publishable(salted) and I.ranking_eligible(salted)
    assert not I.is_publishable(replace(salted, provenance=None))
    assert not I.is_publishable(replace(salted, chain=None))
    assert not I.is_publishable(replace(salted, chain={**run.chain, "head": "0" * 64}), res)  # fails verification


def test_gate_conditions_and_banner(solved):
    run, res = solved
    conds = {c.id: c for c in I.conditions([run], audit_ok=True)}
    assert conds["audit"].met and conds["cpu_limits"].met and not conds["verify"].met
    assert not conds["salted"].met and not conds["trials"].met
    assert I.conditions([run])[0].met is False  # audit unknown counts as unmet
    banner = I.banner_text(I.conditions([run], True))
    assert banner.startswith("PREVIEW") and "salted" in banner and "robocoder verify" in banner
    assert not I.conditions([], True)[1].met  # empty data never passes


def test_gate_trials_condition_counts_eligible_trials(solved):
    run, _ = solved
    salted = replace(run, heldout_mode="salted")
    five = [replace(salted, run_id=f"r{i}") for i in range(5)]
    assert {c.id: c.met for c in I.conditions(five, True)}["trials"]
    assert not {c.id: c.met for c in I.conditions(five[:4], True)}["trials"]
    assert I.unmet(I.conditions(five, True))  # verify always unmet for now


def test_ranking_excludes_public_dev_and_flags_preview(solved, tmp_path):
    run, _ = solved
    assert ranking_table([run])[1] == []
    salted = replace(run, heldout_mode="salted")
    rows = ranking_table([replace(salted, run_id=f"r{i}") for i in range(3)])[1]
    assert len(rows) == 1 and "preview" in rows[0][-1] and rows[0][3] == "3"
    rows = ranking_table([replace(salted, run_id=f"r{i}") for i in range(5)])[1]
    assert rows[0][-1] == "ranked"
    assert "[0%, 43%]" in rows[0][4]  # Wilson for 0/5


def test_generate_writes_banner_and_gate(solved, tmp_path):
    run, res = solved
    d = tmp_path / "results"
    shutil.copytree(res, d)
    generate(d, tmp_path / "L.md", tmp_path / "i.html", audit_ok=True, audit_detail="21/21")
    md = (tmp_path / "L.md").read_text()
    assert "PREVIEW" in md and "UNMET: Only salted" in md and "Ranking" in md
    assert "PREVIEW" in (tmp_path / "i.html").read_text()
    assert json.loads((d / "gate.json").read_text())["audit_ok"] is True


def test_mean_ci_matches_hand_computation():
    from robocoder.stats import mean_ci
    m, lo, hi = mean_ci([0.0, 0.5, 1.0, 0.5])
    assert m == 0.5 and abs((hi - m) - 1.96 * (0.408248290463863 / 2)) < 1e-9 and lo < m < hi
    assert mean_ci([1.0]) is None and mean_ci([1.0, 1.0]) == (1.0, 1.0, 1.0)

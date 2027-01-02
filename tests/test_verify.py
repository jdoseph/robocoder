"""robocoder verify: chain + provenance + replay of the stored controller; gate wiring."""
import gzip
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from robocoder import integrity as I
from robocoder.agents import ScriptedAgent
from robocoder.cli import main
from robocoder.leaderboard import generate
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult
from robocoder.verify import verify_published, verify_result


@pytest.fixture(scope="module")
def solved(tmp_path_factory):
    d = tmp_path_factory.mktemp("verify")
    run = solve(get_task("cartpole_balance"), ScriptedAgent(), 2, d / "runs", d / "results", render=False)
    return run, d / "results"


def clone(solved, tmp_path):
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    return run, dst


def result_json(res):
    return next(p for p in res.glob("*.json") if p.name != "index.json")


def test_verify_passes_on_untouched_result(solved):
    run, res = solved
    rep = verify_result(run, res)
    assert rep.ok, rep.problems
    assert rep.seeds_replayed >= 3 and rep.status == "VERIFIED"


def test_cli_exit_codes_by_path_and_run_id(solved, tmp_path, capsys):
    run, res = clone(solved, tmp_path)
    path = result_json(res)
    assert main(["verify", str(path)]) == 0
    assert "VERIFIED" in capsys.readouterr().out
    assert main(["verify", path.stem, "--results-dir", str(res)]) == 0
    assert main(["verify", run.run_id, "--results-dir", str(res)]) == 0
    assert main(["verify", "nope", "--results-dir", str(res)]) == 2


def test_cli_finds_bundles_beside_the_file_when_the_default_results_dir_has_others(solved, tmp_path, capsys, monkeypatch):
    """A checkout with published rows has results/replays; a result file elsewhere still has its bundles beside it."""
    _, res = clone(solved, tmp_path)
    (tmp_path / "checkout" / "results" / "replays" / "another_run").mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "checkout")
    assert main(["verify", str(result_json(res))]) == 0
    assert "VERIFIED" in capsys.readouterr().out


@pytest.mark.parametrize("run_id", ["x" * 5000, "/root/x"])
def test_cli_reports_mismatch_for_a_run_id_that_is_no_usable_folder_name(solved, tmp_path, capsys, monkeypatch, run_id):
    """Looking for the bundles must not crash on a run id from someone else's file (name too long, no permission)."""
    _, res = clone(solved, tmp_path)
    path = result_json(res)
    d = json.loads(path.read_text())
    d["run_id"], d["chain"] = run_id, None
    path.write_text(json.dumps(d))
    real = Path.is_dir

    def is_dir(self, **kw):  # the same on a box where the tests run as root
        if str(self).startswith("/root/x"):
            raise PermissionError(13, "Permission denied")
        return real(self, **kw)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    assert main(["verify", str(path), "--results-dir", str(tmp_path / "none")]) == 2
    assert "MISMATCH" in capsys.readouterr().out


def test_cli_mismatch_when_result_edited(solved, tmp_path, capsys):
    run, res = clone(solved, tmp_path)
    path = result_json(res)
    d = json.loads(path.read_text())
    d["score"] = 0.123
    path.write_text(json.dumps(d))
    assert main(["verify", str(path), "--results-dir", str(res)]) == 2
    assert "MISMATCH" in capsys.readouterr().out


def test_tampered_replay_file_is_mismatch(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    (res / run.chain["attempts"][0]["replay_file"]).write_bytes(gzip.compress(b"{}"))
    rep = verify_result(run, res)
    assert not rep.ok and any("sha256" in p for p in rep.problems)


def test_replay_catches_rechained_fake_report(solved, tmp_path):
    """A forger who edits a stored seed verdict AND re-chains every hash passes the chain check; the re-run catches it."""
    from robocoder import chain as C

    run, res = clone(solved, tmp_path)
    ents = []
    for e in run.chain["attempts"]:
        f = res / e["replay_file"]
        b = json.loads(gzip.decompress(f.read_bytes()))
        b["report"]["seeds"][0]["passed"] = not b["report"]["seeds"][0]["passed"]
        b["report_sha256"] = C.sha256_hex(C.canonical(b["report"]))
        blob = C.encode_bundle(b)
        f.write_bytes(blob)
        ents.append({**{k: e[k] for k in ("attempt", "controller_sha256", "heldout_report_sha256", "replay_file", "truncation", "bytes")},
                     "report_sha256": b["report_sha256"], "replay_sha256": C.sha256_hex(blob)})
    forged = replace(run, chain=C.build_chain(run.run_id, run.task_hash, ents, run.chain["result_sha256"]))
    assert C.verify_chain(forged, res) == []  # the hash chain alone is fooled
    rep = verify_result(forged, res)
    assert not rep.ok and any("re-run passed" in p for p in rep.problems)


def test_regraded_row_is_mismatch(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    flipped = replace(run, solved=not run.solved)
    assert not verify_result(flipped, res).ok


def test_gate_verify_condition_needs_verify_ok(solved):
    run, _ = solved
    by = lambda **kw: {c.id: c for c in I.conditions([run], True, **kw)}["verify"]
    assert not by().met and "not run" in by().detail
    assert not by(verify_ok=False, verify_detail="x").met
    assert by(verify_ok=True).met


def test_verify_published_requires_rows_and_all_pass(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    ok, detail = verify_published([run], res)  # public-dev row: not published
    assert not ok and "no published" in detail
    salted = replace(run, heldout_mode="salted", heldout_round="r", heldout_salt_fingerprint="abcd1234")
    assert not verify_published([salted], res)[0]  # chain digest covers heldout_mode: editing it breaks verify


def test_leaderboard_runs_verify_and_marks_gate(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    generate(res, tmp_path / "L.md", tmp_path / "i.html", True, "", None, verify=True)
    md = (tmp_path / "L.md").read_text()
    assert "no published" in md or "verify" in md


def _rechain(run):
    from robocoder import chain as C

    return replace(run, chain={**run.chain, "result_sha256": C.result_digest(run)})


def test_rechained_row_level_verdict_edit_is_mismatch(solved, tmp_path):
    """result_sha256 is unkeyed, so a forger can flip passed/solved/score and recompute it; verify must cross-check the bundle."""
    run, res = clone(solved, tmp_path)
    a = run.attempts[0]
    assert not a.passed  # scripted agent fails attempt 1
    forged = _rechain(replace(run, attempts=[replace(a, passed=True, score=1.0), *run.attempts[1:]], score=0.5))
    rep = verify_result(forged, res)
    assert not rep.ok and any("attempt 1" in p and "passed" in p for p in rep.problems)
    solved_flip = _rechain(replace(run, solved=not run.solved))
    assert not verify_result(solved_flip, res).ok
    score_edit = _rechain(replace(run, score=0.123))
    assert not verify_result(score_edit, res).ok


def test_rechained_heldout_verdict_checked_against_bundle_even_without_salt(solved, tmp_path):
    """A forged held-out verdict must not read VERIFIED just because the salt is unavailable here."""
    run, res = clone(solved, tmp_path)
    last = run.attempts[-1]

    b = json.loads(gzip.decompress((res / run.chain["attempts"][-1]["replay_file"]).read_bytes()))
    if not b.get("heldout"):
        pytest.skip("fixture bundle has no held-out digest")
    flipped = not last.heldout_passed
    forged = _rechain(replace(run, attempts=[*run.attempts[:-1], replace(last, heldout_passed=flipped)]))
    rep = verify_result(forged, res)
    assert not rep.ok and any("held-out" in p for p in rep.problems)


# --- hardening: digest binds task_version/started_at/git_commit/reported_model; solved => score 1.0 --------------------
@pytest.mark.parametrize("field,value", [("task_version", 99), ("started_at", "2020-01-01T00:00:00Z"),
                                         ("git_commit", "0" * 40), ("reported_model", "forged-model")])
def test_digest_binds_formerly_unbound_fields(solved, tmp_path, field, value):
    run, res = clone(solved, tmp_path)
    assert getattr(run, field) != value
    rep = verify_result(replace(run, **{field: value}), res, replay=False)
    assert not rep.ok and any("result_sha256" in p for p in rep.problems)


def test_legacy_digest_result_fails_with_rerun_message(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    legacy_chain = {k: v for k, v in run.chain.items() if k != "digest_version"}
    rep = verify_result(replace(run, chain=legacy_chain), res)
    assert not rep.ok and any("re-run" in p and "older digest" in p for p in rep.problems)


def test_rechained_solved_with_low_score_is_mismatch(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    forged = _rechain(replace(run, solved=True, score=0.5, attempts=[*run.attempts[:-1], replace(run.attempts[-1], score=0.5)]))
    rep = verify_result(forged, res)
    assert not rep.ok and any("must score 1.0" in p for p in rep.problems)


def test_rechained_score_differing_from_last_attempt_is_mismatch(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    forged = _rechain(replace(run, score=0.987))
    rep = verify_result(forged, res)
    assert not rep.ok and any("last attempt score" in p for p in rep.problems)


def test_no_replay_still_rejects_solved_with_low_score(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    forged = _rechain(replace(run, solved=True, score=0.5, attempts=[*run.attempts[:-1], replace(run.attempts[-1], score=0.5)]))
    rep = verify_result(forged, res, replay=False)
    assert not rep.ok and any("must score 1.0" in p for p in rep.problems)


# --- host-speed (wall_timeout) seeds: stored verdict is load-dependent, the stored prefix must still replay bit-exactly --------
def _with_wall_timeout_seed(solved, tmp_path, steps=10, corrupt=False, stored_passed=False, sampled=False, reason="wall_timeout"):
    """Clone the fixture and rewrite attempt 1 seed 0 as a truncated wall_timeout (as in row 621a323406224259), re-chained."""
    from robocoder import chain as C
    from robocoder.replay_record import ReplayRecorder, action_log_hash

    run, res = clone(solved, tmp_path)
    ents = []
    for e in run.chain["attempts"]:
        f = res / e["replay_file"]
        b = json.loads(gzip.decompress(f.read_bytes()))
        if e["attempt"] == 1:
            rec = b["seeds"]["0"]
            r = rec["replay"]
            r_obs, r_act = r["obs"][:steps], r["actions"][: steps - 1]
            if corrupt:
                r_act[5] = [x + 1e-3 for x in r_act[5]]
            rr = ReplayRecorder()
            rr.obs, rr.actions = r_obs, r_act
            chain = rr.chain()
            r.update(obs=r_obs, actions=r_act, chain=[c[:16] for c in chain], trajectory_sha256=chain[-1], termination="controller_failure")
            if sampled:  # large bundles keep no full observations (as in rows 00afc351f7564eec and a022d58afd514378)
                del r["obs"], r["chain"]
            rec["trajectory_sha256"], rec["action_log_sha256"] = chain[-1], action_log_hash(r_act)
            s = next(x for x in b["report"]["seeds"] if x["seed"] == 0)
            s.update(passed=stored_passed, failure_reason=reason, steps=steps - 1, score=0.0, trajectory_sha256=chain[-1], action_log_sha256=rec["action_log_sha256"],
                     message="episode exceeded the 30 s wall-clock limit (at t=0.39 s)")
            scores = [x["score"] for x in b["report"]["seeds"]]
            b["report_sha256"] = C.sha256_hex(C.canonical(b["report"]))
        blob = C.encode_bundle(b)
        f.write_bytes(blob)
        ents.append({**{k: e[k] for k in ("attempt", "controller_sha256", "heldout_report_sha256", "replay_file", "truncation", "bytes")},
                     "report_sha256": b["report_sha256"], "replay_sha256": C.sha256_hex(blob)})
    first = replace(run.attempts[0], score=sum(scores) / len(scores), failure_reasons=sorted({*run.attempts[0].failure_reasons, reason}))
    run = replace(run, attempts=[first, *run.attempts[1:]])
    forged = replace(run, chain=C.build_chain(run.run_id, run.task_hash, ents, C.result_digest(run)))
    assert C.verify_chain(forged, res) == []
    return forged, res


def test_wall_timeout_seed_replays_by_prefix_not_by_final_hash(solved, tmp_path):
    """A seed stored as wall_timeout was cut off by host load, so the re-run legitimately runs longer: the stored prefix
    must match bit-exactly, but the full-length hashes and the cut-off verdict must not read as a mismatch."""
    run, res = _with_wall_timeout_seed(solved, tmp_path)
    rep = verify_result(run, res)
    assert rep.ok, rep.problems
    assert any("wall_timeout" in n for n in rep.notes)


def test_wall_timeout_seed_with_diverging_prefix_is_mismatch(solved, tmp_path):
    run, res = _with_wall_timeout_seed(solved, tmp_path, corrupt=True)
    rep = verify_result(run, res)
    assert not rep.ok and any("prefix" in p for p in rep.problems)


def test_wall_timeout_label_cannot_hide_a_stored_pass(solved, tmp_path):
    run, res = _with_wall_timeout_seed(solved, tmp_path, stored_passed=True)
    rep = verify_result(run, res)
    assert not rep.ok and any("wall_timeout" in p for p in rep.problems)


def test_wall_timeout_seed_of_a_truncated_bundle_replays_to_its_recorded_stop(solved, tmp_path):
    """#137: 'stored wall_timeout is not a plausible real-time cutoff (0 of N steps)' only because the bundle was truncated."""
    run, res = _with_wall_timeout_seed(solved, tmp_path, sampled=True)
    rep = verify_result(run, res)
    assert rep.ok, rep.problems
    (tmp_path / "bad").mkdir()
    run, res = _with_wall_timeout_seed(solved, tmp_path / "bad", sampled=True, corrupt=True)
    rep = verify_result(run, res)
    assert not rep.ok and any("prefix" in p for p in rep.problems)


def test_step_timeout_label_on_a_seed_that_runs_on_time_is_mismatch(solved, tmp_path):
    run, res = _with_wall_timeout_seed(solved, tmp_path, reason="step_timeout")
    assert not verify_result(run, res).ok


def test_wall_timeout_label_on_a_complete_episode_is_mismatch():
    """An episode that ran its full length was not cut off by a real-time limit."""
    from robocoder.verify import _recorded_stop

    t = get_task("cartpole_balance")
    full = round(t.time_limit * t.control_hz)
    assert _recorded_stop({"passed": False, "steps": full}, t) is None
    assert _recorded_stop({"passed": False, "steps": full - 1}, t) == full - 1


def test_wall_timeout_label_with_trivial_prefix_is_mismatch(solved, tmp_path):
    run, res = _with_wall_timeout_seed(solved, tmp_path, steps=1)
    assert not verify_result(run, res).ok


# ---- incomplete rows (round r20261227: the agent call timed out 3 times, no attempt was graded) ----

INCOMPLETE = Path(__file__).parent / "fixtures" / "round_r20261227" / "2026-12-27_claude_so101_stack_three_620172fad6104e81.json"


def test_incomplete_row_is_incomplete_not_verified_and_not_mismatch(tmp_path, capsys):
    run = RunResult.from_json(INCOMPLETE.read_text())
    rep = verify_result(run, tmp_path)
    assert (rep.status, rep.ok, rep.problems) == ("INCOMPLETE", False, [])
    assert any("not ranked" in n for n in rep.notes)
    assert not I.is_publishable(run)
    assert main(["verify", str(INCOMPLETE), "--results-dir", str(tmp_path)]) == 3
    out = capsys.readouterr().out
    assert "INCOMPLETE" in out and "not ranked" in out and "MISMATCH" not in out
    assert verify_result(replace(run, stopped_reason="agent_limit"), tmp_path).status == "INCOMPLETE"


@pytest.mark.parametrize("change", [
    {"solved": True}, {"score": 1.0}, {"score": 0.0}, {"heldout_passed": True}, {"heldout_pass_rate": 1.0}, {"attempts_used": 1},
    {"stopped_reason": None}, {"stopped_reason": "cancelled"}, {"agent_errors": []}, {"chain": {"attempts": []}}, {"regrades": [{}]},
], ids=lambda c: "-".join(f"{k}={v}" for k, v in c.items()))
def test_row_that_claims_any_grading_is_not_excused_as_incomplete(tmp_path, change):
    run = replace(RunResult.from_json(INCOMPLETE.read_text()), **change)
    assert verify_result(run, tmp_path).status == "MISMATCH"


def test_graded_row_without_chain_still_fails(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    errors = RunResult.from_json(INCOMPLETE.read_text()).agent_errors
    assert verify_result(replace(run, chain=None), res).status == "MISMATCH"
    # stopped by an agent error after a graded attempt: there is a verdict, so there must be a chain
    assert verify_result(replace(run, chain=None, solved=False, stopped_reason="agent_error", agent_errors=errors), res).status == "MISMATCH"


def test_graded_row_stripped_to_look_incomplete_still_fails(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    errors = RunResult.from_json(INCOMPLETE.read_text()).agent_errors
    bare = replace(run, chain=None, solved=False, score=None, attempts=[], attempts_used=0, heldout_passed=None, heldout_pass_rate=None,
                   stopped_reason="agent_error", agent_errors=errors)
    rep = verify_result(bare, res)  # its replay bundles are still there
    assert rep.status == "MISMATCH" and any("no hash chain" in p for p in rep.problems)


def test_cli_looks_for_bundles_beside_the_row_before_calling_it_incomplete(solved, tmp_path, capsys):
    run, res = clone(solved, tmp_path)
    path = result_json(res)
    d = json.loads(path.read_text())
    d.update(chain=None, solved=False, score=None, attempts=[], attempts_used=0, heldout_passed=None, heldout_pass_rate=None,
             stopped_reason="agent_error", agent_errors=json.loads(INCOMPLETE.read_text())["agent_errors"])
    path.write_text(json.dumps(d))
    other = tmp_path / "other"
    (other / "replays").mkdir(parents=True)  # --results-dir (default: ./results) has bundles, but not those of this row
    assert main(["verify", str(path), "--results-dir", str(other)]) == 2
    assert "MISMATCH" in capsys.readouterr().out

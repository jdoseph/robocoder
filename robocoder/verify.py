"""``robocoder verify``: re-check a result's score certificate.

Three layers, all must hold for VERIFIED:
1. chain: ``chain.verify_chain`` (result_sha256, genesis/prev/hash links, controller + report + replay-file hashes);
2. provenance: model, CLI version and attempt budget recorded (``integrity.provenance_complete``);
3. replay: every attempt's stored controller is re-run on its stored visible seeds under the *task as stored* and
   its pass/fail, action-log hash and trajectory hash must equal the bundle's. Held-out seeds are private: they are
   re-run only when the held-out salt of the row is available here, and compared by pass/fail.
Regraded rows: the original certificate stays valid (genesis bound to the original task hash) and each regrade entry is
sealed into the chain (``chain._check_regrades``). The original bundles were produced under the old task, so layer 3
instead re-runs the last attempt's controller under the current task and checks it against the latest regrade verdict.
A row whose agent failed before any attempt was graded has nothing to certify: it is INCOMPLETE, never VERIFIED or ranked.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from robocoder.chain import _gunzip_capped, verify_chain
from robocoder.integrity import provenance_complete
from robocoder.types import RunResult


@dataclass
class VerifyReport:
    run_id: str
    ok: bool = False
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    seeds_replayed: int = 0
    incomplete: bool = False  # nothing was graded: neither verified (ok stays False) nor a mismatch

    @property
    def status(self) -> str:
        if self.incomplete:
            return "INCOMPLETE"
        return "VERIFIED" if self.ok else "MISMATCH"


def resolve_result(target: str, results_dir: Path) -> Path | None:
    """A path to a result json, or a run id (file ``<stem>.json`` in results_dir whose run_id matches, or a stem / run_id suffix)."""
    p = Path(target)
    if p.is_file():
        return p
    for cand in sorted(results_dir.glob("*.json")):
        if cand.stem == target:
            return cand
    for cand in sorted(results_dir.glob("*.json")):
        try:
            if json.loads(cand.read_text(encoding="utf-8")).get("run_id") == target:
                return cand
        except (OSError, ValueError, AttributeError):
            continue
    return None


def _task_for(run: RunResult, results_dir: Path):
    from robocoder.customtasks import find_task, registry_for_results
    from robocoder.tasks import TASKS

    return TASKS.get(run.task) or find_task(run.task, registry_for_results(results_dir))


def _nothing_graded(run: RunResult, results_dir: Path) -> bool:
    """The agent failed or hit its limit before any attempt was graded, and the row claims no verdict of any kind.
    A replay bundle for the run means an attempt was graded after all, so the missing chain is a real problem."""
    return (run.stopped_reason in ("agent_error", "agent_limit") and bool(run.agent_errors) and not run.solved
            and not run.attempts and run.attempts_used == 0 and run.score is None and run.heldout_passed is None
            and run.heldout_pass_rate is None and run.chain is None and not run.regrades
            and not (Path(results_dir) / "replays" / run.run_id).exists())


def verify_result(run: RunResult, results_dir: Path, *, replay: bool = True) -> VerifyReport:
    rep = VerifyReport(run.run_id)
    if _nothing_graded(run, results_dir):
        rep.incomplete = True
        rep.notes.append(f"incomplete, not ranked: stopped by {run.stopped_reason} before any attempt was graded, so there is nothing to verify")
        return rep
    rep.problems += verify_chain(run, results_dir)
    if not provenance_complete(run):
        rep.problems.append("provenance incomplete (model, CLI version, attempt budget or chain missing)")
    broken = bool(rep.problems)
    if not broken:
        _check_score_consistency(run, rep)  # chain-independent, so it also runs under --no-replay
    if broken or not replay:
        rep.ok = not rep.problems
        return rep  # no point replaying files whose hashes already fail
    try:  # a score-consistency problem does not stop the replay: its own findings are reported too
        _replay(run, results_dir, rep)
    except Exception as exc:  # never crash the leaderboard: unverifiable reads as MISMATCH
        rep.problems.append(f"replay failed: {type(exc).__name__}: {exc}")
    rep.ok = not rep.problems
    return rep


def _check_score_consistency(run: RunResult, rep: VerifyReport) -> None:
    """All paths (replay, regraded replay, --no-replay): a solved row scores exactly 1.0 and the row score is the last attempt's score."""
    import math

    if run.solved and (run.score is None or not math.isclose(run.score, 1.0, abs_tol=1e-6)):
        rep.problems.append(f"a solved row must score 1.0 but records score={run.score}")
    if run.attempts:
        got, want = run.score, run.attempts[-1].score
        if (got is None) != (want is None) or (got is not None and not math.isclose(got, want, abs_tol=1e-9)):
            rep.problems.append(f"row score {got} differs from the last attempt score {want}")


def _replay(run: RunResult, results_dir: Path, rep: VerifyReport) -> None:
    from robocoder.episode import evaluate

    task = _task_for(run, results_dir)
    if task is None:
        rep.problems.append(f"unknown or unregistered task {run.task!r}: cannot re-run")
        return
    if run.task_hash:
        from robocoder.taskversion import task_hash

        if task_hash(task) != run.task_hash:
            rep.problems.append("task rules changed since this row was graded (task_hash differs); re-run under the stored task is impossible")
            return
    if run.regrades:
        _replay_regraded(run, task, results_dir, rep)
        return
    root = Path(results_dir).resolve()
    by_n = {a.attempt: a for a in run.attempts}
    for e in run.chain["attempts"]:
        tag = f"attempt {e['attempt']}"
        b = json.loads(_gunzip_capped((root / e["replay_file"]).read_bytes()))
        rec_a = by_n.get(e["attempt"])
        # result_sha256 is unkeyed, so row-level verdicts are only trustworthy if they agree with the verified bundle.
        ho = b.get("heldout")
        if rec_a is not None and ho and rec_a.heldout_passed is not None and (ho["failed"] == 0) != bool(rec_a.heldout_passed):
            rep.problems.append(f"{tag}: row says held-out passed={rec_a.heldout_passed} but the bundle records {ho['failed']}/{ho['total']} held-out failures")
        from robocoder import loop

        seeds = sorted(int(s) for s in b["seeds"])
        if seeds != sorted(loop.SEEDS):
            # the official visible set, not whatever the bundle lists: a re-chained subset must not verify
            rep.problems.append(f"{tag}: bundle visible seeds {seeds} are not the official seeds {sorted(loop.SEEDS)}")
            continue
        if sorted(int(s["seed"]) for s in b["report"]["seeds"]) != seeds:
            rep.problems.append(f"{tag}: bundle report seeds differ from its recorded seeds")
            continue
        expect = {s["seed"]: s for s in b["report"]["seeds"]}
        with tempfile.TemporaryDirectory(prefix="robocoder_verify_") as tmp:
            ctrl = Path(tmp) / "controller.py"
            ctrl.write_text(b["controller"], encoding="utf-8")
            report = evaluate(task, ctrl, seeds, Path(tmp) / "eval", render=False)
            prefix_problems = {
                s.seed: _prefix_problems(tag, s, b["seeds"][str(s.seed)], expect[s.seed], task, Path(tmp) / "eval")
                for s in report.seeds if expect.get(s.seed, {}).get("failure_reason") == "wall_timeout"
            }
        if rec_a is not None and rec_a.passed and not all(s.passed for s in report.seeds):
            rep.problems.append(f"{tag}: row says passed=True but the re-run fails visible seeds")
        for s in report.seeds:
            rep.seeds_replayed += 1
            stored, rec = expect.get(s.seed, {}), b["seeds"][str(s.seed)]
            if s.seed in prefix_problems:
                # Host-speed cutoff: where the real-time limit bites depends on machine load, so neither the stored verdict
                # nor the full-length hashes are reproducible. The stored prefix still has to replay bit-exactly.
                rep.problems += prefix_problems[s.seed]
                if not prefix_problems[s.seed]:
                    rep.notes.append(f"{tag} seed {s.seed}: stored as wall_timeout (host-speed cutoff); stored prefix replays bit-exactly, "
                                     f"full-length hashes and verdict not compared")
                continue
            if bool(stored.get("passed")) != s.passed:
                rep.problems.append(f"{tag} seed {s.seed}: stored passed={stored.get('passed')} but re-run passed={s.passed}")
            for key in ("trajectory_sha256", "action_log_sha256"):
                if rec.get(key) != getattr(s, key):
                    rep.problems.append(f"{tag} seed {s.seed}: {key} differs on re-run")
    if run.attempts_used != len(run.attempts):
        rep.problems.append(f"row says attempts_used={run.attempts_used} but records {len(run.attempts)} attempts")
    if run.attempts:
        last = run.attempts[-1]
        if run.solved != last.passed:
            rep.problems.append(f"row says solved={run.solved} but the last attempt says passed={last.passed}")
    _heldout(run, task, results_dir, rep)


def _prefix_problems(tag: str, s, rec: dict, stored: dict, task, eval_dir: Path) -> list[str]:
    """Compare a stored wall_timeout seed's recorded obs/actions with the same prefix of the re-run's own recording."""
    from robocoder.replay_record import load_json

    where = f"{tag} seed {s.seed}"
    old = rec.get("replay") or {}
    n_obs = len(old.get("obs") or [])
    # The label is unkeyed data, so it only earns the exemption if it is plausible: a cut-off seed cannot have passed,
    # must have run more than the first step, and must be shorter than a full episode.
    full = round(task.time_limit * task.control_hz) + 1
    if stored.get("passed") or n_obs < 2 or n_obs >= full:
        return [f"{where}: stored wall_timeout is not a plausible real-time cutoff (passed={stored.get('passed')}, {n_obs} of {full} steps)"]
    try:
        mine = load_json(eval_dir / s.replay_file)
    except Exception as exc:
        return [f"{where}: re-run recorded no replay to compare the stored wall_timeout prefix ({type(exc).__name__})"]
    # compare the overlap: a re-run on a loaded host may itself be cut off earlier than the stored one
    m_obs, o_obs = mine.get("obs") or [], old.get("obs") or []
    m_act, o_act = mine.get("actions") or [], old.get("actions") or []
    k, a = min(len(m_obs), len(o_obs)), min(len(m_act), len(o_act))
    if k < 2 or m_obs[:k] != o_obs[:k] or m_act[:a] != o_act[:a]:
        return [f"{where}: stored wall_timeout prefix ({n_obs} steps) does not replay bit-exactly (prefix diverges on re-run)"]
    return []


def _replay_regraded(run: RunResult, task, results_dir: Path, rep: VerifyReport) -> None:
    """Regraded rows: the original bundles were made under an older task, so (a) every attempt's stored pass/fail must
    still match its bundle report (regrades never touch earlier attempts) and (b) the last controller is re-run under the
    current task and ``solved``, ``score`` and the held-out verdict must all equal what the re-run produces."""
    import math

    from robocoder import loop
    from robocoder.episode import evaluate
    from robocoder.heldout import evaluate_heldout_scored, resolve_heldout_config

    root = Path(results_dir).resolve()
    for a, e in zip(run.attempts, run.chain["attempts"]):
        b = json.loads(_gunzip_capped((root / e["replay_file"]).read_bytes()))
        if sorted(int(s["seed"]) for s in b["report"]["seeds"]) != sorted(loop.SEEDS):
            rep.problems.append(f"attempt {e['attempt']}: bundle report seeds are not the official seeds {sorted(loop.SEEDS)}")
        if a.passed != all(s.get("passed") for s in b["report"]["seeds"]):
            rep.problems.append(f"attempt {e['attempt']}: stored passed={a.passed} contradicts its bundle report")
    if run.attempts_used != len(run.attempts):
        rep.problems.append(f"row says attempts_used={run.attempts_used} but records {len(run.attempts)} attempts")
    last = run.attempts[-1]
    with tempfile.TemporaryDirectory(prefix="robocoder_verify_rg_") as tmp:
        ctrl = Path(tmp) / "controller.py"
        ctrl.write_text(last.controller_code, encoding="utf-8")
        report = evaluate(task, ctrl, loop.SEEDS, Path(tmp) / "eval", render=False)
        rep.seeds_replayed += len(report.seeds)
        ho, note = None, ""
        if report.passed:
            cfg = resolve_heldout_config(salt="") if run.heldout_mode != "salted" else resolve_heldout_config(round_id=run.heldout_round)
            if run.heldout_mode == "salted" and cfg.salt_fingerprint != run.heldout_salt_fingerprint:
                note = "held-out seeds not re-run: the row's salt is not available here"
            elif run.heldout_mode in ("salted", "public-dev"):
                ho = evaluate_heldout_scored(task, ctrl, config=cfg)
            else:
                note = "held-out seeds not re-run (legacy row without a held-out mode)"
    if ho is not None:
        solved = ho.failed == 0
        if run.heldout_passed is not solved:
            rep.problems.append(f"regrade: held-out re-run passed={solved} but the row records heldout_passed={run.heldout_passed}")
        else:
            note = f"held-out re-run agrees ({ho.total - ho.failed}/{ho.total} seeds pass)"
    elif report.passed:
        solved = bool(run.solved)  # cannot be re-derived without the salt: only the visible half is checked
        if run.heldout_passed is None:
            rep.problems.append("regrade: visible seeds pass on re-run but the row records no held-out verdict")
    else:
        solved = False
        if run.heldout_passed is not None:
            rep.problems.append(f"regrade: visible seeds fail on re-run but the row records heldout_passed={run.heldout_passed}")
    if bool(run.solved) != solved:
        rep.problems.append(f"regrade: re-run solved={solved} but the row records solved={run.solved}")
    if ho is not None or not report.passed:
        expect = loop.attempt_score(report, ho, solved)
        got = run.score
        if (expect is None) != (got is None) or (expect is not None and not math.isclose(expect, got, abs_tol=1e-6)):
            rep.problems.append(f"regrade: re-run score={expect} but the row records score={got}")
    rep.notes.append(f"regraded {len(run.regrades)}x: original bundles not replayed (graded under an older task); "
                     "re-ran the last controller under the current task instead" + (f"; {note}" if note else ""))


def _heldout(run: RunResult, task, results_dir: Path, rep: VerifyReport) -> None:
    from robocoder.heldout import evaluate_heldout_scored, resolve_heldout_config

    last = run.attempts[-1]
    if run.heldout_mode != "salted" or last.heldout_passed is None:
        rep.notes.append("held-out seeds not re-run (public-dev or no held-out verdict)")
        return
    cfg = resolve_heldout_config(round_id=run.heldout_round)
    if cfg.mode != "salted" or cfg.salt_fingerprint != run.heldout_salt_fingerprint:
        rep.notes.append("held-out seeds not re-run: the row's salt is not available here (digests checked only)")
        return
    with tempfile.TemporaryDirectory(prefix="robocoder_verify_ho_") as tmp:
        ctrl = Path(tmp) / "controller.py"
        ctrl.write_text(last.controller_code, encoding="utf-8")
        ho = evaluate_heldout_scored(task, ctrl, config=cfg)
    if (ho.failed == 0) != bool(last.heldout_passed):
        rep.problems.append(f"held-out: stored passed={last.heldout_passed} but re-run failed {ho.failed}/{ho.total}")
    else:
        rep.notes.append(f"held-out re-run agrees ({ho.total - ho.failed}/{ho.total} seeds pass)")


def verify_published(runs, results_dir: Path) -> tuple[bool, str]:
    """For the integrity gate: verify every ranking-eligible row. Returns (all pass and at least one row, detail)."""
    from robocoder.integrity import is_publishable

    rows = [r for r in runs if is_publishable(r)]
    if not rows:
        return False, "no published (ranking-eligible) rows to verify"
    bad = [r.run_id for r in rows if not verify_result(r, results_dir).ok]
    if bad:
        return False, f"{len(bad)} of {len(rows)} published rows fail verify ({', '.join(bad[:3])}{'...' if len(bad) > 3 else ''})"
    return True, f"all {len(rows)} published rows verified"

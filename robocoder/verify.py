"""``robocoder verify``: re-check a result's score certificate.

Four layers, all must hold for VERIFIED:
1. chain: ``chain.verify_chain`` (result_sha256, genesis/prev/hash links, controller + report + replay-file hashes);
2. provenance: model, CLI version and attempt budget recorded (``integrity.provenance_complete``);
3. replay: every attempt's stored controller is re-run on its stored visible seeds under the *task as stored* and
   its outcome (``OUTCOME``), action-log hash and trajectory hash must equal the bundle's (a stored wall_timeout is re-run up to its
   recorded stop; a stored pass that hits a real-time limit here is re-run with relaxed limits, see ``_rerun_relaxed``;
   a stored reply timeout that does not repeat here is checked at its recorded step, see ``_recheck_reply_timeout``).
   Held-out seeds are private: they are
   re-run only when the held-out salt of the row is available here, and compared by pass/fail;
4. derived fields: ``result_sha256`` is unkeyed, so a forger can recompute it. What the row says is therefore also
   re-derived from its attempt records and bundles (``_check_derived``), without a re-run. Cost, tokens, jail and
   isolation have no second source: the digest shows a hand edit of them, not a recomputed one.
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
from robocoder.types import AttemptRecord, RunResult, SeedResult

RELAX = 10.0  # factor on the real-time limits when a stored pass hits one on the re-run (#140)
TIGHTEN = 4.0  # divides the reply deadline at the recorded step of a stored reply timeout (#142)
REPLY_TIMEOUTS = ("step_timeout", "safety_watchdog")
HASHES = ("trajectory_sha256", "action_log_sha256")
OUTCOME = ("passed", "failure_reason", "steps", "score")  # compared with the re-run for every seed (#144)
SCORE_TOL = 1e-6  # as for the score of an attempt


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


def _outcome_diffs(stored: dict, s: SeedResult) -> list[str]:
    """The fields of ``OUTCOME`` in which the re-run differs from the record. A missing value is a difference too."""
    def same(key: str) -> bool:
        a, b = stored.get(key), getattr(s, key)
        if key == "score" and a is not None and b is not None:
            return abs(a - b) <= SCORE_TOL
        return a == b

    return [key for key in OUTCOME if not same(key)]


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
        try:
            _check_derived(run, results_dir, rep)
        except Exception as exc:  # malformed records must read as MISMATCH, never crash the leaderboard
            rep.problems.append(f"derived fields could not be checked: {type(exc).__name__}: {exc}")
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


def _check_derived(run: RunResult, results_dir: Path, rep: VerifyReport) -> None:
    """Re-derive row and attempt fields from the attempt records and the chained bundles, by the rules of ``loop.solve``."""
    from robocoder.leakaudit import summarize_attempts

    attempts, errors, last = run.attempts, run.agent_errors, run.attempts[-1]
    bad = rep.problems.append
    if run.attempts_used != len(attempts):
        bad(f"row says attempts_used={run.attempts_used} but records {len(attempts)} attempts")
    for key in ("max_attempts", "harness_version"):
        if getattr(run, key) != getattr(run.provenance, key):
            bad(f"row says {key}={getattr(run, key)} but its provenance says {getattr(run.provenance, key)}")
    if not run.regrades:  # a regrade changes the row's verdict and leaves the attempts as first graded
        if run.solved != last.passed:
            bad(f"row says solved={run.solved} but the last attempt says passed={last.passed}")
        for key in ("heldout_passed", "heldout_pass_rate"):
            if getattr(run, key) != getattr(last, key):
                bad(f"row says {key}={getattr(run, key)} but the last attempt says {getattr(last, key)}")

    spent = [a.agent_seconds + a.eval_seconds for a in attempts] + [e.agent_seconds for e in errors]
    slack = 0.01 * (2 * len(spent) + 1)  # every stored time is rounded to 0.01 s
    if run.total_wall_seconds is None or not run.total_wall_seconds >= sum(spent) - slack:
        bad(f"row says total_wall_seconds={run.total_wall_seconds} but its attempts and agent errors took {sum(spent):.2f} s")

    audited = [a for a in attempts if a.leak_audit]
    error_audits = [(k, e.leak_audit) for k, e in enumerate(errors, 1) if e.leak_audit]
    if audited or error_audits or run.leak_audit is not None:
        expect = summarize_attempts([a.leak_audit for a in audited], [a.attempt for a in audited],
                                    [x for _, x in error_audits], [k for k, _ in error_audits])
        if run.leak_audit != expect:
            bad("row leak_audit does not equal the roll-up of its attempts' leak audits")

    limited = bool(errors) and errors[-1].reason == "agent_limit"
    if last.passed or len(attempts) == run.max_attempts:
        possible: set[str | None] = {None}
    elif limited:
        possible = {"agent_limit"}
    else:  # the run ended early: cancelled, or its last agent calls failed
        possible = {"cancelled", "agent_error"} if errors else {"cancelled"}
    if run.stopped_reason not in possible:
        bad(f"stopped_reason={run.stopped_reason!r} does not fit {len(attempts)} of {run.max_attempts} attempts, "
            f"last passed={last.passed}, {len(errors)} agent errors")

    root = Path(results_dir).resolve()
    for a, e in zip(attempts, run.chain["attempts"]):
        b = json.loads(_gunzip_capped((root / e["replay_file"]).read_bytes()))
        _check_against_bundle(a, b, rep, regraded=bool(run.regrades) and a is last)


def _check_against_bundle(a: AttemptRecord, b: dict, rep: VerifyReport, *, regraded: bool) -> None:
    """The stored verdict of one attempt must follow from its bundle, which must cover the official seeds."""
    from robocoder import heldout, loop

    tag, bad = f"attempt {a.attempt}", rep.problems.append
    seeds, official = b["report"]["seeds"], sorted(loop.SEEDS)
    for what, got in (("report", [int(s["seed"]) for s in seeds]), ("replay", [int(s) for s in b["seeds"]])):
        if sorted(got) != official:
            bad(f"{tag}: bundle {what} seeds {sorted(got)} are not the official seeds {official}")
    visible = all(s["passed"] for s in seeds)
    reasons = sorted({s["failure_reason"] for s in seeds if s["failure_reason"]})
    ho = b.get("heldout")
    passed = rate = total = None
    if (ho is not None) != visible:
        bad(f"{tag}: visible seeds passed={visible} but the bundle {'has' if ho else 'lacks'} a held-out record")
    if ho is not None:
        failed, total = ho["failed"], ho["total"]
        if total != heldout.HELDOUT_COUNT or len(ho["outcome_sha256"]) != total:
            bad(f"{tag}: bundle records {total} held-out seeds, not the official {heldout.HELDOUT_COUNT}")
        passed, rate = failed == 0, round((total - failed) / total, 4)
        if failed:
            reasons = ["heldout_failed"]
    expect = {"passed": visible and passed is True, "heldout_passed": passed, "heldout_pass_rate": rate, "failure_reasons": reasons}
    if a.heldout_total is not None:  # not recorded by older harnesses
        expect["heldout_total"] = total
    for key, want in expect.items():
        if getattr(a, key) != want:
            bad(f"{tag}: row says {key}={getattr(a, key)} but the bundle records {want}")
    scores = [float(s["score"]) for s in seeds if s.get("score") is not None]
    if scores and not regraded:
        # The mean over all seeds. Held-out scores are private: each counts as 0 to 1, so they only bound it.
        n = len(scores) + (total or 0)
        low, high = (min(loop.MAX_UNSOLVED_SCORE, x / n) for x in (sum(scores), sum(scores) + (total or 0)))
        if expect["passed"]:
            low = high = 1.0
        if a.score is None or not low - 1e-6 <= a.score <= high + 1e-6:
            bad(f"{tag}: row says score={a.score} but the bundle allows {low:.6f} to {high:.6f}")


def _replay(run: RunResult, results_dir: Path, rep: VerifyReport) -> None:
    from robocoder.episode import TIME_LIMIT_REASONS, evaluate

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
        from robocoder import loop

        seeds = sorted(loop.SEEDS)  # the official set, never the bundle's own list
        if any(sorted(int(s) for s in got) != seeds for got in (b["seeds"], [x["seed"] for x in b["report"]["seeds"]])):
            continue  # reported by _check_derived
        expect = {s["seed"]: s for s in b["report"]["seeds"]}
        with tempfile.TemporaryDirectory(prefix="robocoder_verify_") as tmp:
            ctrl = Path(tmp) / "controller.py"
            ctrl.write_text(b["controller"], encoding="utf-8")
            cut = {n: s for n, s in expect.items() if s.get("failure_reason") == "wall_timeout"}
            stops = {n: k for n, s in cut.items() if (k := _recorded_stop(s, task)) is not None}
            report = evaluate(task, ctrl, seeds, Path(tmp) / "eval", render=False, recorded_stops=stops)
            results = []
            for s in report.seeds:
                stored, rec = expect[s.seed], b["seeds"][str(s.seed)]
                if stored.get("failure_reason") in REPLY_TIMEOUTS:
                    s = _recheck_reply_timeout(task, ctrl, s, stored, rec, Path(tmp) / "recheck", tag, rep)
                elif stored.get("passed") is True and s.failure_reason in TIME_LIMIT_REASONS:
                    s = _rerun_relaxed(task, ctrl, s, rec, Path(tmp) / "relaxed", tag, rep)
                results.append(s)
        if rec_a is not None and rec_a.passed and not all(s.passed for s in results):
            rep.problems.append(f"{tag}: row says passed=True but the re-run fails visible seeds")
        for s in results:
            rep.seeds_replayed += 1
            stored, rec = expect.get(s.seed, {}), b["seeds"][str(s.seed)]
            if s.seed in cut:
                # Host-speed cutoff: where the real-time limit bites depends on machine load, so the stop itself cannot be
                # reproduced. Everything up to the recorded step must be: the re-run stops there and both hashes must be equal.
                full = round(task.time_limit * task.control_hz)
                if s.seed not in stops:
                    rep.problems.append(f"{tag} seed {s.seed}: stored wall_timeout is not a plausible real-time cutoff "
                                        f"(passed={stored.get('passed')}, stopped at step {stored.get('steps')} of {full})")
                elif wrong := _outcome_diffs(stored, s):
                    rep.problems += [f"{tag} seed {s.seed}: stored {key}={stored.get(key)} but re-run {key}={getattr(s, key)}" for key in wrong]
                elif any(rec.get(key) != getattr(s, key) for key in HASHES):
                    rep.problems.append(f"{tag} seed {s.seed}: stored wall_timeout prefix ({stops[s.seed]} steps) does not replay bit-exactly")
                else:
                    rep.notes.append(f"{tag} seed {s.seed}: stored as wall_timeout (host-speed cutoff) at step {stops[s.seed]}; "
                                     "the re-run up to that step is bit-exact, the cutoff itself is taken from the record")
                continue
            for key in _outcome_diffs(stored, s):
                rep.problems.append(f"{tag} seed {s.seed}: stored {key}={stored.get(key)} but re-run {key}={getattr(s, key)}")
            for key in HASHES:
                if rec.get(key) != getattr(s, key):
                    rep.problems.append(f"{tag} seed {s.seed}: {key} differs on re-run")
    _heldout(run, task, results_dir, rep)


def _rerun_relaxed(task, ctrl: Path, s: SeedResult, rec: dict, out: Path, tag: str, rep: VerifyReport) -> SeedResult:
    """#140: a stored pass hit a real-time limit on this host, which may only be slower than the grading host. Run the seed
    once more with RELAX times the reply deadline and wall clock and the same CPU limit for the episode. It counts only if it
    passes with both stored hashes; otherwise the first re-run `s` stands. Accepting it means that verify does not prove
    again that the controller met the deadline: only the graded run did."""
    from robocoder.episode import run_episode

    r = run_episode(task, ctrl, s.seed, False, out / f"seed_{s.seed}", wall_scale=RELAX, deadline_scale=RELAX)
    differs = [key for key in HASHES if rec.get(key) != getattr(r, key)]
    if r.passed and not differs:
        rep.notes.append(f"{tag} seed {s.seed}: stored as passed, but the re-run hit {s.failure_reason} on this host; with {RELAX:g}x real-time "
                         "limits it is bit-exact. That the controller met the deadline is taken from the record")
        return r
    rep.problems.append(f"{tag} seed {s.seed}: the re-run hit {s.failure_reason}, and the re-run with relaxed ({RELAX:g}x) real-time limits does not "
                        f"reproduce the stored pass (passed={r.passed}, {r.failure_reason or 'no failure'}; differs: {', '.join(differs) or 'nothing'})")
    return s


def _recheck_reply_timeout(task, ctrl: Path, s: SeedResult, stored: dict, rec: dict, out: Path, tag: str, rep: VerifyReport) -> SeedResult:
    """#142: the seed is stored as failed by the reply deadline, and that outcome must be reproduced. If the re-run `s` ended in
    another way (this host may be faster), run up to the recorded step with relaxed limits, and there with the deadline
    divided by TIGHTEN. The controller must miss that one, so the stop shows that this controller is slow at this very step,
    also at step 0, where the hashes cover only the first observation. Everything the record says about the outcome must
    then be equal. Accepting it means that the miss of the full deadline is taken from the record; it can only be a failure."""
    from robocoder.episode import run_episode

    def differs(r: SeedResult) -> list[str]:
        return _outcome_diffs(stored, r) + [key for key in HASHES if rec.get(key) != getattr(r, key)]

    if not differs(s):
        return s
    k, reason = stored.get("steps"), stored["failure_reason"]
    where = f"{tag} seed {s.seed}: stored as {reason} at step {k}"
    if type(k) is not int or not 0 <= k < round(task.time_limit * task.control_hz):
        rep.problems.append(f"{where}, which is not a step of the episode")
        return s
    # recorded_stop: a controller that answers in time is cut off one step later, not run to the end
    r = run_episode(task, ctrl, s.seed, False, out / f"seed_{s.seed}", wall_scale=RELAX, deadline_scale=RELAX,
                    tight_reply=(k, 1 / TIGHTEN), recorded_stop=k + 1)
    wrong = differs(r)
    if not wrong:
        rep.notes.append(f"{where}, but the re-run did not end that way on this host; up to that step it is bit-exact, and there the controller "
                         f"misses 1/{TIGHTEN:g} of the deadline. That it missed the full deadline is taken from the record")
        return r
    if r.steps == k + 1:
        said = f"the controller does not miss 1/{TIGHTEN:g} of the deadline at that step"
    else:
        said = f"the re-run up to that step ends with {r.failure_reason or 'no failure'} at step {r.steps} (differs: {', '.join(wrong)})"
    rep.problems.append(f"{where}, but the re-run did not end that way, and {said}")
    return s


def _recorded_stop(stored: dict, task) -> int | None:
    """Step of a stored wall_timeout, or None if the label is not plausible. The label is unkeyed data: a cut-off seed
    cannot have passed, must have run more than the first step, and must be shorter than a full episode."""
    k, full = stored.get("steps"), round(task.time_limit * task.control_hz)
    return k if not stored.get("passed") and type(k) is int and 1 <= k < full else None


def _replay_regraded(run: RunResult, task, results_dir: Path, rep: VerifyReport) -> None:
    """Regraded rows: the original bundles were made under an older task, so every attempt is checked against its
    bundle by ``_check_derived`` only. Here the last controller is re-run under the current task, and ``solved``, ``score`` and the held-out verdict must all equal what the re-run produces."""
    import math

    from robocoder import loop
    from robocoder.episode import evaluate
    from robocoder.heldout import evaluate_heldout_scored, resolve_heldout_config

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
        rep.notes.append("held-out seeds not re-run: the row's salt is not available here, so the held-out verdict is the bundle's own claim, not proven")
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

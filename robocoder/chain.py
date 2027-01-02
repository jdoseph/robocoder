"""Hash-chained replay bundles: tamper-evident link from a result row to the controller, episode reports and replays.

Per attempt: ``controller_sha256`` (sha256 of the controller source) -> ``report_sha256`` (canonical JSON of the
visible-seed episode report, as stored in the bundle) and ``heldout_report_sha256`` (hash of the private held-out
report, which is never stored) -> ``replay_sha256`` (sha256 of the bundle file bytes). ``hash`` of attempt n covers
those plus the previous attempt's hash; ``head`` is the last attempt's hash. The genesis binds the chain to the run id
and task hash. ``verify_chain`` recomputes everything from the result and the files under ``results/replays/``.

Bundles hold visible-seed replays only. Held-out seeds are private: a bundle stores their outcomes as counts and
sha256 digests, never seed values, actions or observations. Size caps truncate trajectory samples, never hashes.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Sequence

from robocoder.replay_record import CHAIN_SEED, MAX_DECOMPRESSED, chain_link, load_json
from robocoder.types import EpisodeReport, RunResult

CHAIN_VERSION = 1
DIGEST_VERSION = 2  # 2: result_digest also binds task_version, started_at, git_commit, reported_model
BUNDLE_VERSION = 1
REPLAYS_DIRNAME = "replays"
BUNDLE_CAP_BYTES = 256 * 1024  # compressed size of one attempt bundle before trajectory samples are cut down
RESULT_CAP_BYTES = 768 * 1024  # compressed size of all bundles of one result
SAMPLE_OBS_MAX = 64  # observations kept per seed at the "sampled" level
LEVELS = ("full", "sampled", "hashes_only")  # truncation levels, least to most truncated


def sha256_hex(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def genesis(run_id: str, task_hash: str | None) -> str:
    return sha256_hex(f"robocoder-chain-v{CHAIN_VERSION}|{run_id}|{task_hash or ''}")


def attempt_hash(prev: str, attempt: int, controller_sha256: str, report_sha256: str,
                 heldout_report_sha256: str | None, replay_sha256: str) -> str:
    return sha256_hex(canonical([prev, attempt, controller_sha256, report_sha256, heldout_report_sha256, replay_sha256]))


def provenance_payload(prov: Any) -> dict | None:
    """Provenance as hashed. A field added later is left out when None so digests of results saved before it existed still verify."""
    if prov is None:
        return None
    d = json.loads(json.dumps(prov.__dict__, default=str))
    for key in ("egress", "attempt_memory", "timeout_s", "web"):
        if d.get(key) is None:
            d.pop(key, None)
    return d


def agent_error_payload(err: Any) -> dict:
    """An agent error as hashed. `cause` and `progress` are left out when None so digests of results saved before it existed still verify."""
    d = asdict(err)
    for key in ("cause", "progress"):
        if d.get(key) is None:
            d.pop(key, None)
    return d


def result_digest(run: RunResult) -> str:
    """sha256 of the verdict-bearing fields of a result (who ran what, in which held-out mode, and what it scored), so
    editing a pass/fail, score, agent, mode or provenance value after the fact breaks verification."""
    prov = provenance_payload(run.provenance)
    from robocoder.types import _sanitize_json  # NaN/inf cost reads as null, exactly as the saved JSON does

    return sha256_hex(canonical(_sanitize_json({
        "run_id": run.run_id, "agent": run.agent, "model": run.model, "task": run.task, "task_hash": run.task_hash,
        "trial": run.trial, "task_version": run.task_version, "started_at": run.started_at,
        "git_commit": run.git_commit, "reported_model": run.reported_model, "solved": run.solved, "score": run.score, "heldout_mode": run.heldout_mode,
        "heldout_round": run.heldout_round, "heldout_salt_fingerprint": run.heldout_salt_fingerprint,
        "heldout_passed": run.heldout_passed, "heldout_pass_rate": run.heldout_pass_rate, "provenance": prov,
        "attempts": [[a.attempt, a.passed, a.score, a.heldout_passed, a.heldout_pass_rate, a.cost_usd, a.input_tokens,
                      a.output_tokens, a.leak_audit, a.failure_reasons] for a in run.attempts],
        # fields the leaderboard ranks on or audits: cost/tokens/time, attempt count, why it stopped, isolation, leaks
        "attempts_used": run.attempts_used, "max_attempts": run.max_attempts, "total_wall_seconds": run.total_wall_seconds,
        "stopped_reason": run.stopped_reason, "jail": run.jail, "isolation": run.isolation, "leak_audit": run.leak_audit,
        "agent_errors": [agent_error_payload(e) for e in run.agent_errors],
        **({} if run.quota_waits is None else {"quota_waits": run.quota_waits}),
        **({} if run.web_audit is None else {"web_audit": run.web_audit}),
    })))


# --- regrade history -------------------------------------------------------------------------------------------------
# A regrade changes verdict fields (and task_hash) after the fact. The original certificate (genesis, attempt links,
# bundles) is kept untouched: genesis stays bound to the *original* task hash, ``chain.origin_result_sha256`` is the
# digest of the row as first graded, and every regrade entry is sealed (``prev_result_sha256`` -> ``result_sha256``,
# linked entry to entry by ``prev_entry_sha256``/``entry_sha256``). ``chain.result_sha256`` is the digest of the current
# state and ``chain.regrade_head`` the last entry seal. ``regrades`` itself is not part of ``result_digest``.
REGRADE_FIELDS = ("solved", "score", "task_version", "task_hash", "heldout_passed", "heldout_pass_rate", "heldout_mode",
                  "heldout_round", "heldout_salt_fingerprint")


def regrade_state(run: RunResult) -> dict:
    """The verdict-bearing fields a regrade entry records in ``previous``/``new`` (plus the last attempt's score)."""
    st = {k: getattr(run, k) for k in REGRADE_FIELDS}
    st["attempt_score"] = run.attempts[-1].score if run.attempts else None
    return st


def _with_state(run: RunResult, st: dict) -> RunResult:
    from dataclasses import replace

    out = replace(run, **{k: st[k] for k in REGRADE_FIELDS})
    if out.attempts and "attempt_score" in st:
        out = replace(out, attempts=[*out.attempts[:-1], replace(out.attempts[-1], score=st["attempt_score"])])
    return out


def origin_task_hash(run: RunResult) -> str | None:
    """The task hash the chain's genesis is bound to: the one the row was first graded under."""
    if run.regrades and isinstance(run.regrades[0].get("previous"), dict):
        return run.regrades[0]["previous"].get("task_hash")
    return run.task_hash


def entry_seal(entry: dict) -> str:
    return sha256_hex(canonical({k: v for k, v in entry.items() if k != "entry_sha256"}))


def rechain_regrade(old: RunResult, new: RunResult, entry: dict) -> tuple[dict, dict]:
    """Seal ``entry`` (a regrade of ``old`` into ``new``; ``new.regrades`` need not hold it yet) and return
    (sealed entry, updated chain). ``old`` must already pass ``verify_chain``."""
    chain = dict(old.chain or {})
    prev_entry = old.regrades[-1].get("entry_sha256") if old.regrades else None
    sealed = {**entry, "prev_result_sha256": chain.get("result_sha256"), "result_sha256": result_digest(new),
              "prev_entry_sha256": prev_entry,
              "previous_attempt_score": old.attempts[-1].score if old.attempts else None,
              "new_attempt_score": new.attempts[-1].score if new.attempts else None}
    sealed["entry_sha256"] = entry_seal(sealed)
    chain["origin_result_sha256"] = chain.get("origin_result_sha256") or chain.get("result_sha256")
    chain["result_sha256"] = sealed["result_sha256"]
    chain["regrade_head"] = sealed["entry_sha256"]
    return sealed, chain


def _check_regrades(run: RunResult) -> list[str]:
    chain, regs = run.chain or {}, run.regrades
    if not regs:
        if chain.get("origin_result_sha256") or chain.get("regrade_head"):
            return ["chain records a regrade but the result has no regrade entries"]
        return []
    out: list[str] = []
    if not chain.get("regrade_head") or not chain.get("origin_result_sha256"):
        return ["regrade entries are not recorded in the chain (regraded without re-chaining)"]
    prev_seal, state = None, run
    for i, e in enumerate(regs):
        tag = f"regrade {i + 1}"
        if not isinstance(e.get("previous"), dict) or not isinstance(e.get("new"), dict) or "entry_sha256" not in e:
            return out + [f"{tag}: malformed or unsealed entry"]
        if e.get("prev_entry_sha256") != prev_seal:
            out.append(f"{tag}: does not link to the previous regrade entry")
        if e["entry_sha256"] != entry_seal(e):
            out.append(f"{tag}: entry was modified after it was sealed")
        prev_seal = e["entry_sha256"]
    if chain.get("regrade_head") != prev_seal:
        out.append("chain regrade_head does not equal the last regrade entry")
    # walk back from the current state: each entry's `new` must be what the row says, `previous` what it said before
    for i in range(len(regs) - 1, -1, -1):
        e, tag = regs[i], f"regrade {i + 1}"
        try:
            now = regrade_state(state)
            if any(now.get(k) != v for k, v in {**e["new"], "attempt_score": e.get("new_attempt_score")}.items() if k in now):
                out.append(f"{tag}: recorded new verdict does not match the row")
            if result_digest(state) != e.get("result_sha256"):
                out.append(f"{tag}: row does not hash to the sealed result_sha256")
            state = _with_state(state, {**regrade_state(state), **e["previous"], "attempt_score": e.get("previous_attempt_score")})
            if result_digest(state) != e.get("prev_result_sha256"):
                out.append(f"{tag}: previous verdict does not hash to prev_result_sha256")
        except Exception as exc:
            return out + [f"{tag}: could not be checked: {type(exc).__name__}: {exc}"]
    if result_digest(state) != chain.get("origin_result_sha256"):
        out.append("original verdict (before all regrades) does not hash to origin_result_sha256")
    return out


def bundle_relpath(run_id: str, attempt: int) -> str:
    return f"{REPLAYS_DIRNAME}/{run_id}/attempt_{attempt}.json.gz"


def public_report(report: EpisodeReport) -> dict:
    """The visible-seed report as stored in a bundle: no local file paths (frames, gif, contact sheet, replay file)."""
    d = json.loads(report.to_json())
    for s in d["seeds"]:
        s["frames"], s["gif"], s["contact_sheet"], s["replay_file"], s["plots"] = [], None, None, None, []
    return d


def heldout_digest(report: EpisodeReport | None) -> dict | None:
    """Held-out outcome as hashes and counts only: no seed values, trajectories or randomization parameters."""
    if report is None:
        return None
    per_seed = [sha256_hex(canonical({"passed": s.passed, "score": s.score, "failure_reason": s.failure_reason,
                                      "trajectory_sha256": s.trajectory_sha256, "steps": s.steps})) for s in report.seeds]
    return {"total": len(report.seeds), "failed": sum(not s.passed for s in report.seeds),
            "outcome_sha256": per_seed, "report_sha256": sha256_hex(report.to_json())}


def _seed_replay(report_dir: Path, seed_result: Any, level: str) -> dict | None:
    if not seed_result.replay_file:
        return None
    try:
        rec = load_json(report_dir / seed_result.replay_file)
    except Exception:
        return None
    if level == "full":
        return rec
    keep = {k: rec.get(k) for k in ("version", "seed", "env", "termination", "verdict", "trajectory_sha256")}
    n = len(rec.get("obs", []))
    if level == "sampled":
        stride = max(1, -(-n // SAMPLE_OBS_MAX))
        idx = list(range(0, n, stride))
        keep.update(actions=rec.get("actions", []), obs_sample={"stride": stride, "steps": idx, "obs": [rec["obs"][i] for i in idx]})
    keep["steps_recorded"] = n
    return keep


def build_bundle(*, run_id: str, attempt: int, task: str, task_version: int | None, task_hash: str | None,
                 controller_code: str, report: EpisodeReport, report_dir: Path, heldout: EpisodeReport | None,
                 level: str = "full") -> dict:
    pub = public_report(report)
    seeds = {}
    for s in report.seeds:
        rec = _seed_replay(report_dir, s, level)
        seeds[str(s.seed)] = {"action_log_sha256": s.action_log_sha256, "trajectory_sha256": s.trajectory_sha256,
                              "env": s.env, "randomization": s.randomization, "replay": rec}
    return {
        "version": BUNDLE_VERSION, "run_id": run_id, "attempt": attempt, "task": task, "task_version": task_version,
        "task_hash": task_hash, "truncation": level, "controller_sha256": sha256_hex(controller_code),
        "controller": controller_code, "report": pub, "report_sha256": sha256_hex(canonical(pub)), "seeds": seeds,
        "heldout": heldout_digest(heldout),
    }


def encode_bundle(bundle: dict) -> bytes:
    # mtime=0: the same bundle always gzips to the same bytes
    return gzip.compress(json.dumps(bundle, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"), 6, mtime=0)


def write_bundle(results_dir: Path, bundle_kwargs: dict, used_bytes: int = 0) -> tuple[dict, int]:
    """Write one attempt bundle under results_dir, truncating trajectory samples to respect BUNDLE_CAP_BYTES and the
    remaining RESULT_CAP_BYTES. Returns (chain entry without prev/hash, bytes written)."""
    budget = min(BUNDLE_CAP_BYTES, max(0, RESULT_CAP_BYTES - used_bytes))
    for level in LEVELS:
        bundle = build_bundle(**bundle_kwargs, level=level)
        blob = encode_bundle(bundle)
        if len(blob) <= budget or level == LEVELS[-1]:
            break
    rel = bundle_relpath(bundle_kwargs["run_id"], bundle_kwargs["attempt"])
    path = Path(results_dir) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    ho = bundle["heldout"]
    return {
        "attempt": bundle_kwargs["attempt"], "controller_sha256": bundle["controller_sha256"],
        "report_sha256": bundle["report_sha256"], "heldout_report_sha256": ho["report_sha256"] if ho else None,
        "replay_file": rel, "replay_sha256": sha256_hex(blob), "truncation": bundle["truncation"], "bytes": len(blob),
    }, len(blob)


def build_chain(run_id: str, task_hash: str | None, entries: Sequence[dict], result_sha256: str | None = None) -> dict:
    prev, out = genesis(run_id, task_hash), []
    for e in sorted(entries, key=lambda x: x["attempt"]):
        h = attempt_hash(prev, e["attempt"], e["controller_sha256"], e["report_sha256"], e["heldout_report_sha256"], e["replay_sha256"])
        out.append({**e, "prev": prev, "hash": h})
        prev = h
    return {"version": CHAIN_VERSION, "algorithm": "sha256", "digest_version": DIGEST_VERSION, "genesis": genesis(run_id, task_hash), "attempts": out, "head": prev,
            "result_sha256": result_sha256}


def _fail(problems: list[str], msg: str) -> None:
    problems.append(msg)


def verify_chain(result: RunResult | dict, results_dir: Path) -> list[str]:
    """Problems found (empty list = chain verified). Recomputes every hash from the result and the replay files."""
    try:
        run = result if isinstance(result, RunResult) else RunResult.from_json(json.dumps(result))
        return _verify_chain(run, results_dir)
    except Exception as exc:  # malformed input must read as "not verified", never crash the leaderboard
        return [f"chain could not be verified: {type(exc).__name__}: {exc}"]


def _verify_chain(run: RunResult, results_dir: Path) -> list[str]:
    chain, problems = run.chain, []
    if not chain:
        return ["result has no hash chain"]
    attempts = chain.get("attempts")
    if not isinstance(attempts, list) or chain.get("version") != CHAIN_VERSION or not all(isinstance(e, dict) for e in attempts):
        return ["unsupported or malformed chain"]
    if not attempts:
        return ["chain covers no attempts"]
    if chain.get("digest_version") != DIGEST_VERSION:
        return ["result was sealed with an older digest format that did not bind task_version, started_at, git_commit "
                "and reported_model: it cannot be verified, re-run it with the current robocoder"]
    if chain.get("result_sha256") != result_digest(run):
        _fail(problems, "result fields (verdicts, scores, agent, mode or provenance) do not match result_sha256")
    problems += _check_regrades(run)
    if chain.get("genesis") != genesis(run.run_id, origin_task_hash(run)):
        _fail(problems, "genesis does not match run id / task hash")
    if [e.get("attempt") for e in attempts] != list(range(1, len(attempts) + 1)):
        _fail(problems, "chain attempts are not numbered 1..n in order")
    if len(attempts) != len(run.attempts):
        _fail(problems, f"chain has {len(attempts)} attempts but the result has {len(run.attempts)}")
    prev = genesis(run.run_id, origin_task_hash(run))
    root = Path(results_dir).resolve()
    for i, e in enumerate(attempts):
        n = e.get("attempt")
        tag = f"attempt {n}"
        try:
            expect = attempt_hash(prev, n, e["controller_sha256"], e["report_sha256"], e["heldout_report_sha256"], e["replay_sha256"])
        except KeyError as exc:
            _fail(problems, f"{tag}: missing field {exc}")
            break
        if e.get("prev") != prev:
            _fail(problems, f"{tag}: prev does not link to the previous attempt")
        if e.get("hash") != expect:
            _fail(problems, f"{tag}: hash does not match its fields")
        prev = e.get("hash", expect)
        if i < len(run.attempts) and sha256_hex(run.attempts[i].controller_code) != e["controller_sha256"]:
            _fail(problems, f"{tag}: controller code does not match controller_sha256")
        path = (root / str(e.get("replay_file", ""))).resolve()
        try:
            path.relative_to(root)
            blob = path.read_bytes()
        except (ValueError, OSError):
            _fail(problems, f"{tag}: replay file missing or outside results dir")
            continue
        if sha256_hex(blob) != e["replay_sha256"]:
            _fail(problems, f"{tag}: replay file sha256 mismatch (file was modified)")
            continue
        problems += [f"{tag}: {p}" for p in _check_bundle(blob, e, run)]
    if chain.get("head") != (attempts[-1].get("hash") if attempts else chain.get("genesis")):
        _fail(problems, "chain head does not equal the last attempt hash")
    return problems


def _gunzip_capped(blob: bytes) -> str:
    """Decompress at most MAX_DECOMPRESSED bytes (a bomb is rejected without inflating it in memory)."""
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as f:
        data = f.read(MAX_DECOMPRESSED + 1)
    if len(data) > MAX_DECOMPRESSED:
        raise ValueError("bundle exceeds the decompressed size cap")
    return data.decode("utf-8")


def _check_bundle(blob: bytes, entry: dict, run: RunResult) -> list[str]:
    try:
        b = json.loads(_gunzip_capped(blob))
    except Exception as exc:
        return [f"bundle unreadable: {exc}"]
    out = []
    if b.get("run_id") != run.run_id or b.get("attempt") != entry["attempt"]:
        out.append("bundle belongs to a different run or attempt")
    if not isinstance(b.get("controller"), str):
        return out + ["bundle controller is missing"]
    if sha256_hex(b.get("controller", "")) != entry["controller_sha256"] or b.get("controller_sha256") != entry["controller_sha256"]:
        out.append("bundle controller does not match controller_sha256")
    if sha256_hex(canonical(b.get("report"))) != entry["report_sha256"]:
        out.append("bundle report does not match report_sha256")
    ho = b.get("heldout")
    if not isinstance(ho, (dict, type(None))) or (ho is not None and "report_sha256" not in ho):
        return out + ["bundle held-out digest is malformed"]
    if (ho["report_sha256"] if ho else None) != entry["heldout_report_sha256"]:
        out.append("bundle held-out digest does not match heldout_report_sha256")
    for seed, s in (b.get("seeds") or {}).items():
        rec = s.get("replay") or {}
        if rec.get("obs") and rec.get("actions") is not None:
            prev = CHAIN_SEED
            obs, acts = rec["obs"], rec["actions"]
            for k, o in enumerate(obs):
                prev = chain_link(prev, o, acts[k] if k < len(acts) else None)
            if prev.hex() != s.get("trajectory_sha256"):
                out.append(f"seed {seed}: observations/actions do not hash to trajectory_sha256")
    return out

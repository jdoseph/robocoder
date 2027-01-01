"""Outside submission validator: verify ``submissions/<name>/`` replay bundles and emit machine-readable verdicts.

A submission directory under ``submissions/<name>/`` must contain:
- ``result.json``: a ``RunResult`` produced by ``robocoder run`` (with provenance, leak audit, and hash chain);
- ``replays/<run_id>/attempt_<n>.json.gz``: every attempt replay bundle referenced by ``result.json``'s chain.

Validation is fail-closed and never trusts any pre-existing ``verdict.json`` inside the bundle. Only submissions whose
verdict has ``status == "VERIFIED"`` (and empty ``reasons``) may ever be considered for leaderboard ranking; ranking
additionally requires ``ranking_eligible`` (salted held-out seeds verified against a matching local salt, complete
provenance, no leak flags, and a complete run).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from robocoder.chain import _gunzip_capped, verify_chain
from robocoder.customtasks import escape_unprintable
from robocoder.episode import MAX_UNSOLVED_SCORE
from robocoder.heldout import MODE_SALTED, resolve_heldout_config
from robocoder.integrity import is_publishable, provenance_complete
from robocoder.loop import atomic_write_text
from robocoder.tasks import TASKS
from robocoder.taskversion import task_hash
from robocoder.types import RunResult, to_strict_json
from robocoder.verify import verify_result

SUBMISSIONS_DIR = "submissions"
RESULT_FILENAME = "result.json"
VERDICT_SCHEMA_VERSION = 1

STATUS_VERIFIED = "VERIFIED"
STATUS_REJECTED = "REJECTED"

MAX_RESULT_BYTES = 16 * 1024 * 1024  # cap result.json size before reading into memory
MAX_REPLAY_COMPRESSED_BYTES = 8 * 1024 * 1024  # cap compressed attempt bundle before reading into memory
_SUBMISSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_IGNORED_ROOT_ENTRIES = {"README.md", ".gitkeep", "verdicts.json", "index.json"}
PR_ALLOWED_ROOT_FILES = frozenset({"README.md", ".gitkeep"})


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant not allowed: {token!r}")


def _opt_str(data: dict[str, Any], key: str) -> str | None:
    val = data.get(key)
    if val is not None and not isinstance(val, str):
        raise ValueError(f"verdict {key!r} must be a string or null")
    return val


def _opt_bool(data: dict[str, Any], key: str) -> bool | None:
    val = data.get(key)
    if val is not None and type(val) is not bool:
        raise ValueError(f"verdict {key!r} must be a boolean or null")
    return val


def _opt_int(data: dict[str, Any], key: str) -> int | None:
    val = data.get(key)
    if val is not None and type(val) is not int:
        raise ValueError(f"verdict {key!r} must be an integer or null")
    return val


def _as_finite_float(val: Any) -> float | None:
    if type(val) not in (int, float):
        return None
    try:
        f = float(val)
    except OverflowError:  # an integer too large for a float
        return None
    return f if math.isfinite(f) else None


def _opt_finite_float(data: dict[str, Any], key: str) -> float | None:
    val = data.get(key)
    if val is None:
        return None
    f = _as_finite_float(val)
    if f is not None:
        return f
    raise ValueError(f"verdict {key!r} must be a finite number or null")


@dataclass(frozen=True)
class RejectionReason:
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}

    @staticmethod
    def from_dict(data: dict[str, Any]) -> RejectionReason:
        if not isinstance(data, dict) or not isinstance(data.get("code"), str) or not isinstance(data.get("message"), str):
            raise ValueError("each rejection reason must be an object with string 'code' and 'message'")
        return RejectionReason(code=data["code"], message=data["message"])


@dataclass(frozen=True)
class SubmissionVerdict:
    submission: str
    status: str
    reasons: list[RejectionReason] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    run_id: str | None = None
    agent: str | None = None
    model: str | None = None
    task: str | None = None
    task_version: int | None = None
    task_hash: str | None = None
    solved: bool | None = None
    score: float | None = None
    heldout_mode: str | None = None
    heldout_verified: bool = False
    ranking_eligible: bool = False
    seeds_replayed: int = 0
    verified_at: str = ""
    schema_version: int = VERDICT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "submission": self.submission,
            "status": self.status,
            "reasons": [r.to_dict() for r in self.reasons],
            "notes": list(self.notes),
            "run_id": self.run_id,
            "agent": self.agent,
            "model": self.model,
            "task": self.task,
            "task_version": self.task_version,
            "task_hash": self.task_hash,
            "solved": self.solved,
            "score": self.score,
            "heldout_mode": self.heldout_mode,
            "heldout_verified": self.heldout_verified,
            "ranking_eligible": self.ranking_eligible,
            "seeds_replayed": self.seeds_replayed,
            "verified_at": self.verified_at,
        }

    def to_json(self) -> str:
        return to_strict_json(self.to_dict())

    @staticmethod
    def from_dict(data: dict[str, Any]) -> SubmissionVerdict:
        if not isinstance(data, dict):
            raise ValueError("verdict must be a JSON object")
        status = data.get("status")
        if status not in (STATUS_VERIFIED, STATUS_REJECTED):
            raise ValueError(f"invalid verdict status: {status!r}")
        submission = data.get("submission")
        if not isinstance(submission, str) or not submission:
            raise ValueError("verdict must include non-empty string 'submission'")
        raw_reasons = data.get("reasons", [])
        if not isinstance(raw_reasons, list):
            raise ValueError("verdict 'reasons' must be a list")
        reasons = [RejectionReason.from_dict(r) for r in raw_reasons]
        if status == STATUS_VERIFIED and reasons:
            raise ValueError("a VERIFIED verdict must not contain rejection reasons")
        if status == STATUS_REJECTED and not reasons:
            raise ValueError("a REJECTED verdict must contain at least one rejection reason")
        raw_notes = data.get("notes", [])
        if not isinstance(raw_notes, list) or any(not isinstance(n, str) for n in raw_notes):
            raise ValueError("verdict 'notes' must be a list of strings")
        schema_version = data.get("schema_version", VERDICT_SCHEMA_VERSION)
        if type(schema_version) is not int or schema_version < 1:
            raise ValueError(f"invalid schema_version: {schema_version!r}")
        seeds_replayed = data.get("seeds_replayed", 0)
        if type(seeds_replayed) is not int or seeds_replayed < 0:
            raise ValueError(f"invalid seeds_replayed: {seeds_replayed!r}")
        raw_ho_verified = data.get("heldout_verified", False)
        if type(raw_ho_verified) is not bool:
            raise ValueError(f"verdict 'heldout_verified' must be a boolean, got {raw_ho_verified!r}")
        raw_eligible = data.get("ranking_eligible", False)
        if type(raw_eligible) is not bool:
            raise ValueError(f"verdict 'ranking_eligible' must be a boolean, got {raw_eligible!r}")
        verified_at = data.get("verified_at", "")
        if not isinstance(verified_at, str):
            raise ValueError("verdict 'verified_at' must be a string")
        ranking_eligible = raw_eligible and status == STATUS_VERIFIED and not reasons
        return SubmissionVerdict(
            schema_version=schema_version,
            submission=submission,
            status=status,
            reasons=reasons,
            notes=list(raw_notes),
            run_id=_opt_str(data, "run_id"),
            agent=_opt_str(data, "agent"),
            model=_opt_str(data, "model"),
            task=_opt_str(data, "task"),
            task_version=_opt_int(data, "task_version"),
            task_hash=_opt_str(data, "task_hash"),
            solved=_opt_bool(data, "solved"),
            score=_opt_finite_float(data, "score"),
            heldout_mode=_opt_str(data, "heldout_mode"),
            heldout_verified=raw_ho_verified and status == STATUS_VERIFIED and not reasons,
            ranking_eligible=ranking_eligible,
            seeds_replayed=seeds_replayed,
            verified_at=verified_at,
        )

    @staticmethod
    def from_json(text: str) -> SubmissionVerdict:
        return SubmissionVerdict.from_dict(json.loads(text, parse_constant=_reject_json_constant))


def is_verified_submission(verdict: SubmissionVerdict) -> bool:
    """True iff the submission passed full verification with zero rejection reasons."""
    return verdict.status == STATUS_VERIFIED and not verdict.reasons


def can_rank(verdict: SubmissionVerdict) -> bool:
    """Only VERIFIED schema v1 submissions with a valid name and verified salted held-out ranking eligibility may ever be ranked."""
    return (
        type(verdict.schema_version) is int
        and verdict.schema_version == VERDICT_SCHEMA_VERSION
        and validate_submission_name(verdict.submission) is None
        and is_verified_submission(verdict)
        and verdict.ranking_eligible is True
        and verdict.heldout_verified is True
        and verdict.heldout_mode == MODE_SALTED
    )


def validate_submission_name(name: str) -> str | None:
    """Return an error string if ``name`` is not a safe submission folder slug, else None."""
    if not name or name in (".", ".."):
        return f"invalid submission name {name!r}"
    if "/" in name or "\\" in name or "\x00" in name:
        return f"submission name must not contain path separators: {name!r}"
    if name in _IGNORED_ROOT_ENTRIES:
        return f"invalid submission name {name!r}: reserved submissions/ root entry"
    if not _SUBMISSION_NAME_RE.fullmatch(name):
        return (
            f"invalid submission name {name!r}: must start with an ASCII letter or digit and contain only "
            "letters, digits, '.', '_' or '-' (max 128 chars)"
        )
    return None


def verdict_filename_for(name: str) -> str:
    """Return a filesystem- and artifact-safe ``<stem>.json`` filename for any submission name."""
    if validate_submission_name(name) is None:
        return f"{name}.json"
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".")[:80] or "invalid"
    digest = hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    return f"{safe}_{digest}.json"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _find_symlinks(root: Path) -> list[str]:
    links: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        for name in sorted(dirnames):
            p = dp / name
            if p.is_symlink():
                links.append(p.relative_to(root).as_posix())
        dirnames[:] = [d for d in dirnames if not (dp / d).is_symlink()]
        for name in sorted(filenames):
            p = dp / name
            if p.is_symlink():
                links.append(p.relative_to(root).as_posix())
    return links


def _find_private_metadata(root: Path) -> list[str]:
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        for name in sorted(dirnames):
            if name == ".robocoder":
                found.append((dp / name).relative_to(root).as_posix())
        dirnames[:] = [d for d in dirnames if d != ".robocoder"]
        for name in sorted(filenames):
            if name == ".robocoder":
                found.append((dp / name).relative_to(root).as_posix())
    return found


def _check_replay_files(run: RunResult, root: Path) -> tuple[list[RejectionReason], set[str]]:
    """Verify every replay_file referenced by ``run.chain`` exists inside ``root`` without path traversal."""
    reasons: list[RejectionReason] = []
    missing_tags: set[str] = set()
    chain = run.chain
    if not isinstance(chain, dict):
        return [RejectionReason("bad_hash_chain", "result.json has no hash chain")], missing_tags
    attempts = chain.get("attempts")
    if not isinstance(attempts, list) or not attempts or not all(isinstance(e, dict) for e in attempts):
        return [RejectionReason("bad_hash_chain", "result.json has an empty or malformed hash chain")], missing_tags
    resolved_root = root.resolve()
    for e in attempts:
        n = e.get("attempt")
        tag = f"attempt {n}"
        rel = e.get("replay_file")
        if not isinstance(rel, str) or not rel:
            reasons.append(RejectionReason("missing_files", f"{tag}: missing replay_file path in hash chain"))
            missing_tags.add(tag)
            continue
        if "\x00" in rel or rel.startswith("/") or "\\" in rel or ".." in PurePosixPath(rel).parts:
            reasons.append(RejectionReason("missing_files", f"{tag}: replay_file {rel!r} escapes submission directory"))
            missing_tags.add(tag)
            continue
        try:
            candidate = (resolved_root / rel).resolve()
            candidate.relative_to(resolved_root)
            is_file = candidate.is_file()
            size = candidate.stat().st_size if is_file else 0
        except (ValueError, OSError):
            reasons.append(RejectionReason("missing_files", f"{tag}: replay_file {rel!r} is invalid or escapes submission directory"))
            missing_tags.add(tag)
            continue
        if not is_file:
            reasons.append(RejectionReason("missing_files", f"{tag}: missing replay file {rel!r}"))
            missing_tags.add(tag)
            continue
        if size > MAX_REPLAY_COMPRESSED_BYTES:
            reasons.append(
                RejectionReason(
                    "invalid_result",
                    f"{tag}: replay file {rel!r} exceeds {MAX_REPLAY_COMPRESSED_BYTES} byte compressed limit",
                )
            )
            missing_tags.add(tag)
    return reasons, missing_tags


def _check_task_and_version(run: RunResult) -> list[RejectionReason]:
    reasons: list[RejectionReason] = []
    if run.regrades:
        reasons.append(
            RejectionReason(
                "task_version_mismatch",
                "regraded runs are not accepted as outside submissions; submit a fresh run graded under the current task version",
            )
        )
    task = TASKS.get(run.task)
    if task is None:
        known = ", ".join(sorted(TASKS))
        reasons.append(
            RejectionReason("unknown_task", f"unknown or non-official task {run.task!r}; known built-in tasks: {known}")
        )
        return reasons
    if run.task_version is None:
        reasons.append(
            RejectionReason("task_version_mismatch", f"missing task_version for {run.task!r} (current is v{task.version})")
        )
    elif type(run.task_version) is not int or run.task_version != task.version:
        reasons.append(
            RejectionReason(
                "task_version_mismatch",
                f"task version mismatch for {run.task!r}: submission records v{run.task_version}, current is v{task.version}",
            )
        )
    expected_hash = task_hash(task)
    if not isinstance(run.task_hash, str) or not run.task_hash:
        reasons.append(
            RejectionReason(
                "task_version_mismatch",
                f"missing task_hash for {run.task!r} (current is {expected_hash[:12]})",
            )
        )
    elif run.task_hash != expected_hash:
        reasons.append(
            RejectionReason(
                "task_version_mismatch",
                f"task hash mismatch for {run.task!r}: submission has {run.task_hash[:12]}, current is {expected_hash[:12]}",
            )
        )
    return reasons


def _check_leak_flags(run: RunResult) -> list[RejectionReason]:
    reasons: list[RejectionReason] = []
    la = run.leak_audit
    if la is None:
        reasons.append(RejectionReason("leak_flag", "result has no leak_audit record (required for outside submissions)"))
    elif not isinstance(la, dict):
        reasons.append(RejectionReason("leak_flag", "result has a malformed leak_audit record"))
    elif la.get("status") == "flagged":
        cats = la.get("categories")
        cat_txt = ", ".join(str(c) for c in cats) if isinstance(cats, list) and cats else "unspecified"
        findings = la.get("findings")
        count_txt = f"{findings} finding(s)" if isinstance(findings, int) else "flagged findings"
        reasons.append(RejectionReason("leak_flag", f"leak audit flagged this run ({cat_txt}; {count_txt})"))
    elif la.get("status") != "clean":
        reasons.append(RejectionReason("leak_flag", f"unexpected leak_audit status {la.get('status')!r} (must be 'clean')"))

    for a in run.attempts:
        ala = a.leak_audit
        if ala is None:
            reasons.append(RejectionReason("leak_flag", f"attempt {a.attempt}: missing leak_audit record"))
        elif not isinstance(ala, dict) or ala.get("status") != "clean":
            st = ala.get("status") if isinstance(ala, dict) else "malformed"
            reasons.append(RejectionReason("leak_flag", f"attempt {a.attempt}: leak_audit status is {st!r} (must be 'clean')"))

    for e in run.agent_errors:
        ela = e.leak_audit
        if ela is None:
            reasons.append(RejectionReason("leak_flag", f"agent_error {e.attempt}: missing leak_audit record"))
        elif not isinstance(ela, dict) or ela.get("status") != "clean":
            st = ela.get("status") if isinstance(ela, dict) else "malformed"
            reasons.append(RejectionReason("leak_flag", f"agent_error {e.attempt}: leak_audit status is {st!r} (must be 'clean')"))
    return reasons


def _check_attempt_types(run: RunResult) -> list[RejectionReason]:
    reasons: list[RejectionReason] = []
    if run.heldout_passed is not None and type(run.heldout_passed) is not bool:
        reasons.append(RejectionReason("invalid_result", "result.json heldout_passed must be a boolean or null"))
    if run.heldout_pass_rate is not None:
        rate = _as_finite_float(run.heldout_pass_rate)
        if rate is None or not (0.0 <= rate <= 1.0):
            reasons.append(RejectionReason("invalid_result", "result.json heldout_pass_rate must be a finite number in [0, 1] or null"))
    for idx, a in enumerate(run.attempts, 1):
        if type(a.attempt) is not int or a.attempt != idx:
            reasons.append(RejectionReason("invalid_result", f"attempt entry {idx} has invalid attempt number {a.attempt!r}"))
        if type(a.passed) is not bool:
            reasons.append(RejectionReason("invalid_result", f"attempt {idx}: passed must be a boolean"))
        if a.heldout_passed is not None and type(a.heldout_passed) is not bool:
            reasons.append(RejectionReason("invalid_result", f"attempt {idx}: heldout_passed must be a boolean or null"))
        if a.heldout_pass_rate is not None:
            arate = _as_finite_float(a.heldout_pass_rate)
            if arate is None or not (0.0 <= arate <= 1.0):
                reasons.append(RejectionReason("invalid_result", f"attempt {idx}: heldout_pass_rate must be a finite number in [0, 1] or null"))
    return reasons


def _check_heldout_consistency(run: RunResult, root: Path) -> list[RejectionReason]:
    """Reject attempts/rows whose held-out verdict, pass rate, or visible-only score contradicts the replay bundle."""
    reasons: list[RejectionReason] = []
    if run.solved and run.heldout_passed is not True:
        reasons.append(
            RejectionReason(
                "replay_mismatch",
                f"row records solved=True but heldout_passed={run.heldout_passed!r} (must be True)",
            )
        )
    if run.attempts:
        last = run.attempts[-1]
        if run.heldout_passed is not last.heldout_passed:
            reasons.append(
                RejectionReason(
                    "replay_mismatch",
                    f"row records heldout_passed={run.heldout_passed!r} but last attempt records {last.heldout_passed!r}",
                )
            )
        run_rate = _as_finite_float(run.heldout_pass_rate)
        last_rate = _as_finite_float(last.heldout_pass_rate)
        if (run.heldout_pass_rate is None) != (last.heldout_pass_rate is None) or (
            run.heldout_pass_rate is not None
            and (run_rate is None or last_rate is None or not math.isclose(run_rate, last_rate, abs_tol=1e-9))
        ):
            reasons.append(
                RejectionReason(
                    "replay_mismatch",
                    f"row records heldout_pass_rate={run.heldout_pass_rate!r} but last attempt records {last.heldout_pass_rate!r}",
                )
            )
    by_n = {e.get("attempt"): e for e in (run.chain or {}).get("attempts", []) if isinstance(e, dict) and type(e.get("attempt")) is int}
    resolved_root = root.resolve()
    for a in run.attempts:
        if a.passed and a.heldout_passed is not True:
            reasons.append(
                RejectionReason(
                    "replay_mismatch",
                    f"attempt {a.attempt}: records passed=True but heldout_passed={a.heldout_passed!r} (must be True)",
                )
            )
        entry = by_n.get(a.attempt) if type(a.attempt) is int else None
        if entry is None or not isinstance(entry.get("replay_file"), str):
            continue
        try:
            bundle = json.loads(_gunzip_capped((resolved_root / entry["replay_file"]).read_bytes()))
        except Exception:
            continue
        ho = bundle.get("heldout")
        report = bundle.get("report") if isinstance(bundle.get("report"), dict) else {}
        vis_seeds = report.get("seeds") if isinstance(report.get("seeds"), list) else []
        vis_passed = bool(vis_seeds) and all(isinstance(s, dict) and bool(s.get("passed")) for s in vis_seeds)
        if ho is None:
            if a.passed or a.heldout_passed is not None or a.heldout_pass_rate is not None:
                reasons.append(
                    RejectionReason(
                        "replay_mismatch",
                        f"attempt {a.attempt}: records a held-out verdict/rate but replay bundle has no held-out digest",
                    )
                )
            elif vis_passed:
                reasons.append(
                    RejectionReason(
                        "replay_mismatch",
                        f"attempt {a.attempt}: visible seeds passed in bundle but held-out digest is missing",
                    )
                )
            vis_scores = [
                sc
                for s in vis_seeds
                if isinstance(s, dict) and (sc := _as_finite_float(s.get("score"))) is not None
            ]
            if vis_scores:
                expected_score = min(MAX_UNSOLVED_SCORE, max(0.0, sum(vis_scores) / len(vis_scores)))
                ascore = _as_finite_float(a.score)
                if ascore is None or not math.isclose(ascore, expected_score, abs_tol=1e-6):
                    reasons.append(
                        RejectionReason(
                            "replay_mismatch",
                            f"attempt {a.attempt}: recorded score {a.score!r} disagrees with visible seed report score {expected_score:.6f}",
                        )
                    )
        else:
            if (
                not isinstance(ho, dict)
                or type(ho.get("failed")) is not int
                or type(ho.get("total")) is not int
                or ho["total"] < 1
                or not (0 <= ho["failed"] <= ho["total"])
            ):
                reasons.append(
                    RejectionReason(
                        "replay_mismatch",
                        f"attempt {a.attempt}: replay bundle has a malformed held-out digest",
                    )
                )
                continue
            expected_ho_passed = ho["failed"] == 0
            expected_ho_rate = round((ho["total"] - ho["failed"]) / ho["total"], 4)
            if a.heldout_passed is not expected_ho_passed:
                reasons.append(
                    RejectionReason(
                        "replay_mismatch",
                        f"attempt {a.attempt}: row says heldout_passed={a.heldout_passed!r} but bundle records {ho['failed']}/{ho['total']} held-out failures",
                    )
                )
            arate = _as_finite_float(a.heldout_pass_rate)
            if arate is None or not math.isclose(arate, expected_ho_rate, abs_tol=1e-4):
                reasons.append(
                    RejectionReason(
                        "replay_mismatch",
                        f"attempt {a.attempt}: row says heldout_pass_rate={a.heldout_pass_rate!r} but bundle records {expected_ho_rate}",
                    )
                )
            ascore = _as_finite_float(a.score)
            if not a.passed and a.score is not None and (ascore is None or ascore > MAX_UNSOLVED_SCORE + 1e-9):
                reasons.append(
                    RejectionReason(
                        "replay_mismatch",
                        f"attempt {a.attempt}: unsolved attempt score {a.score!r} exceeds maximum unsolved score {MAX_UNSOLVED_SCORE}",
                    )
                )
    return reasons


def _provenance_problems(run: RunResult) -> list[str]:
    p = run.provenance
    if p is None:
        return ["missing provenance record"]
    issues: list[str] = []
    if p.model_source == "unresolved":
        issues.append("model is unresolved")
    if not p.cli_version:
        issues.append("missing CLI version")
    if p.max_attempts is None:
        issues.append("missing max_attempts budget")
    if p.harness_dirty is not False:
        issues.append(f"harness checkout was dirty or unknown (harness_dirty={p.harness_dirty!r})")
    if not isinstance(p.harness_git_sha, str) or not _HEX40_RE.fullmatch(p.harness_git_sha):
        issues.append("harness_git_sha is missing or not a 40-hex commit SHA")
    return issues


def _heldout_salt_matches(run: RunResult) -> bool:
    """True iff this verifier holds the matching salted held-out config for ``run``."""
    if run.heldout_mode != MODE_SALTED or not run.heldout_salt_fingerprint:
        return False
    try:
        cfg = resolve_heldout_config(round_id=run.heldout_round)
    except (ValueError, OSError):
        return False
    return cfg.mode == MODE_SALTED and cfg.salt_fingerprint == run.heldout_salt_fingerprint


def validate_submission(
    submission_dir: Path | str,
    *,
    replay: bool = True,
    verdict_out: Path | str | None = None,
) -> SubmissionVerdict:
    """Validate a single submission directory ``submissions/<name>/`` and optionally write its JSON verdict."""
    raw_empty = isinstance(submission_dir, str) and not submission_dir.strip()
    sub_path = Path(submission_dir)
    name = "" if raw_empty else (Path.cwd().name if sub_path == Path(".") else sub_path.name)
    reasons: list[RejectionReason] = []
    notes: list[str] = []

    def _finish(
        run: RunResult | None = None,
        *,
        seeds_replayed: int = 0,
        heldout_verified: bool = False,
    ) -> SubmissionVerdict:
        status = STATUS_VERIFIED if not reasons else STATUS_REJECTED
        incomplete = bool(run and run.stopped_reason and not run.solved)
        eligible = bool(
            run is not None
            and status == STATUS_VERIFIED
            and heldout_verified
            and is_publishable(run)
            and not incomplete
        )
        if status == STATUS_VERIFIED and run is not None:
            if run.heldout_mode != MODE_SALTED:
                notes.append(
                    f"verified on visible seeds (heldout_mode={run.heldout_mode!r}); "
                    "not ranking-eligible until graded with salted held-out seeds"
                )
            elif not heldout_verified:
                notes.append(
                    "held-out seeds were not verified (matching held-out salt unavailable or --no-replay); "
                    "not ranking-eligible until verified with the official held-out salt"
                )
            elif incomplete:
                notes.append(f"verified incomplete run (stopped_reason={run.stopped_reason!r}); not ranking-eligible")
        verdict = SubmissionVerdict(
            submission=name,
            status=status,
            reasons=reasons,
            notes=notes,
            run_id=run.run_id if run else None,
            agent=run.agent if run else None,
            model=run.model if run else None,
            task=run.task if run else None,
            task_version=run.task_version if run else None,
            task_hash=run.task_hash if run else None,
            solved=run.solved if run else None,
            score=run.score if run else None,
            heldout_mode=run.heldout_mode if run else None,
            heldout_verified=heldout_verified and status == STATUS_VERIFIED,
            ranking_eligible=eligible,
            seeds_replayed=seeds_replayed,
            verified_at=_utc_now(),
        )
        if verdict_out is not None:
            write_verdict(verdict, Path(verdict_out))
        return verdict

    name_err = validate_submission_name(name)
    if name_err is not None:
        reasons.append(RejectionReason("invalid_submission_name", name_err))
        if raw_empty:
            return _finish()

    try:
        if sub_path.is_symlink():
            reasons.append(RejectionReason("missing_files", f"submission path must not be a symlink: {sub_path}"))
            return _finish()
        if not sub_path.is_dir():
            reasons.append(RejectionReason("missing_files", f"submission directory not found: {sub_path}"))
            return _finish()
        symlinks = _find_symlinks(sub_path)
        private_meta = _find_private_metadata(sub_path)
    except OSError as exc:
        reasons.append(RejectionReason("missing_files", f"cannot inspect submission directory {sub_path}: {exc}"))
        return _finish()

    if symlinks:
        shown = ", ".join(symlinks[:5]) + ("..." if len(symlinks) > 5 else "")
        reasons.append(RejectionReason("missing_files", f"symlinks are not allowed in submission bundles: {shown}"))
        return _finish()

    if private_meta:
        shown = ", ".join(private_meta[:5]) + ("..." if len(private_meta) > 5 else "")
        reasons.append(
            RejectionReason(
                "leak_flag",
                f"forbidden private harness metadata (.robocoder/) found inside submission bundle: {shown}",
            )
        )
        return _finish()

    result_path = sub_path / RESULT_FILENAME
    if not result_path.is_file():
        reasons.append(RejectionReason("missing_files", f"missing required file: {RESULT_FILENAME}"))
        return _finish()

    try:
        size = result_path.stat().st_size
        if size > MAX_RESULT_BYTES:
            reasons.append(RejectionReason("invalid_result", f"{RESULT_FILENAME} exceeds {MAX_RESULT_BYTES} byte limit"))
            return _finish()
        raw_text = result_path.read_text(encoding="utf-8")
        json.loads(raw_text, parse_constant=_reject_json_constant)
        run = RunResult.from_json(raw_text)
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError) as exc:
        reasons.append(RejectionReason("invalid_result", f"unreadable or invalid {RESULT_FILENAME}: {type(exc).__name__}: {exc}"))
        return _finish()

    if not isinstance(run.run_id, str) or not run.run_id.strip():
        reasons.append(RejectionReason("invalid_result", f"{RESULT_FILENAME} has an empty or invalid run_id"))
    reasons.extend(_check_attempt_types(run))

    file_reasons, missing_tags = _check_replay_files(run, sub_path)
    reasons.extend(file_reasons)
    reasons.extend(_check_task_and_version(run))
    reasons.extend(_check_leak_flags(run))

    # Hash chain check (skip if chain itself was missing/malformed and already reported above)
    if isinstance(run.chain, dict) and isinstance(run.chain.get("attempts"), list) and run.chain["attempts"]:
        for prob in verify_chain(run, sub_path):
            if "replay file missing or outside results dir" in prob and any(
                prob.startswith(f"{tag}:") for tag in missing_tags
            ):
                continue
            reasons.append(RejectionReason("bad_hash_chain", prob))

    if not provenance_complete(run):
        prov_issues = _provenance_problems(run)
        if prov_issues:
            reasons.append(RejectionReason("incomplete_provenance", "provenance incomplete: " + "; ".join(prov_issues)))
        elif not any(r.code == "bad_hash_chain" for r in reasons):
            reasons.append(RejectionReason("incomplete_provenance", "provenance incomplete"))

    # Only run held-out consistency + replay when structural, task, leak, chain, and provenance checks all pass.
    if reasons:
        return _finish(run)

    ho_reasons = _check_heldout_consistency(run, sub_path)
    reasons.extend(ho_reasons)
    if ho_reasons and replay:
        return _finish(run)

    rep = verify_result(run, sub_path, replay=replay)
    notes.extend(rep.notes)
    for prob in rep.problems:
        reasons.append(RejectionReason("replay_mismatch", prob))

    heldout_verified = bool(replay and not reasons and rep.ok and _heldout_salt_matches(run))
    return _finish(run, seeds_replayed=rep.seeds_replayed, heldout_verified=heldout_verified)


def discover_submissions(submissions_root: Path | str) -> list[Path]:
    """Return sorted candidate submission directories under ``submissions_root``."""
    root = Path(submissions_root)
    if not root.is_dir():
        return []
    out: list[Path] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if entry.name in _IGNORED_ROOT_ENTRIES or entry.name.startswith("."):
            continue
        if entry.is_dir() or entry.is_symlink():
            out.append(entry)
    return out


def plan_pr_verification(
    changed_paths: Sequence[str],
    submissions_root: Path | str = SUBMISSIONS_DIR,
) -> tuple[list[str], list[str]]:
    """Determine which ``submissions/<name>/`` folders to verify from a PR's changed file list.

    Returns ``(targets, errors)``. Rejects PRs that modify files outside ``submissions/``, use path traversal,
    replace ``submissions`` with a symlink/file, symlink allowed root files, or add stray files directly under
    ``submissions/``. Includes a submission folder whenever any file inside it was added, modified, or deleted
    and the folder still exists on disk (so deleting a replay file inside an existing submission still triggers verify).
    """
    root = Path(submissions_root)
    outside: list[str] = []
    stray: list[str] = []
    symlink_errs: list[str] = []
    touched: set[str] = set()

    if root.is_symlink():
        symlink_errs.append(f"{SUBMISSIONS_DIR}/ must not be a symlink")

    for raw in changed_paths:
        if not raw:
            continue
        rel = raw
        if "\x00" in rel or "\\" in rel or rel.startswith("/"):
            outside.append(rel)
            continue
        parts = PurePosixPath(rel).parts
        if not parts or ".." in parts or parts[0] != SUBMISSIONS_DIR:
            outside.append(rel)
            continue
        if len(parts) == 1:
            stray.append(rel)
            continue
        if len(parts) == 2:
            if parts[1] not in PR_ALLOWED_ROOT_FILES:
                stray.append(rel)
            elif (root / parts[1]).is_symlink():
                symlink_errs.append(f"symlinks are not allowed under {SUBMISSIONS_DIR}/: {rel}")
            continue
        touched.add(parts[1])

    errors: list[str] = list(symlink_errs)
    if outside:
        shown = ", ".join(outside[:10]) + ("..." if len(outside) > 10 else "")
        errors.append(
            "submission PRs may only add or modify files under submissions/<name>/; "
            f"unexpected changes outside submissions/: {shown}"
        )
    if stray:
        shown = ", ".join(stray[:10]) + ("..." if len(stray) > 10 else "")
        errors.append(f"files under submissions/ must be placed inside submissions/<name>/: {shown}")

    targets = sorted(name for name in touched if (root / name).exists() or (root / name).is_symlink())
    return targets, errors


def write_verdict(verdict: SubmissionVerdict, path: Path | str) -> Path:
    """Atomically write a single machine-readable JSON verdict."""
    out = Path(path)
    atomic_write_text(out, verdict.to_json() + "\n")
    return out


def write_verdicts_index(
    verdicts: Sequence[SubmissionVerdict],
    path: Path | str,
    *,
    scope_errors: Sequence[str] = (),
) -> Path:
    """Atomically write a combined machine-readable JSON index of verdicts for static web consumers."""
    out = Path(path)
    payload: dict[str, Any] = {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "submissions": [v.to_dict() for v in verdicts],
    }
    if scope_errors:
        payload["scope_errors"] = list(scope_errors)
    atomic_write_text(out, to_strict_json(payload) + "\n")
    return out


def load_verdicts_index(path: Path | str) -> list[SubmissionVerdict]:
    """Load and strictly validate a ``verdicts/index.json`` file (schema_version 1, fail-closed)."""
    p = Path(path)
    if p.is_symlink():
        raise ValueError(f"verdicts index must not be a symlink: {p}")
    if not p.is_file():
        raise FileNotFoundError(f"verdicts index not found: {p}")
    if p.stat().st_size > MAX_RESULT_BYTES:
        raise ValueError(f"verdicts index exceeds {MAX_RESULT_BYTES} byte limit: {p}")
    return parse_verdicts_index(p.read_bytes())


def parse_verdicts_index(raw: bytes) -> list[SubmissionVerdict]:
    """The checks of ``load_verdicts_index`` on the content of the file. Raises ValueError."""
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"verdicts index is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("verdicts index must be a JSON object")
    schema_version = data.get("schema_version")
    if type(schema_version) is not int or schema_version != VERDICT_SCHEMA_VERSION:
        raise ValueError(
            f"unsupported verdicts index schema_version: {schema_version!r} (expected {VERDICT_SCHEMA_VERSION})"
        )
    scope_errors = data.get("scope_errors")
    if scope_errors is not None:
        if not isinstance(scope_errors, list) or any(not isinstance(e, str) for e in scope_errors):
            raise ValueError("verdicts index 'scope_errors' must be a list of strings")
        if scope_errors:
            raise ValueError(f"verdicts index contains scope_errors ({len(scope_errors)})")
    raw_submissions = data.get("submissions")
    if not isinstance(raw_submissions, list):
        raise ValueError("verdicts index 'submissions' must be a list")
    out: list[SubmissionVerdict] = []
    for idx, entry in enumerate(raw_submissions):
        if not isinstance(entry, dict):
            raise ValueError(f"verdicts index entry {idx} must be a JSON object")
        entry_ver = entry.get("schema_version")
        if type(entry_ver) is not int or entry_ver != VERDICT_SCHEMA_VERSION:
            raise ValueError(
                f"verdicts index entry {idx} has unsupported schema_version: {entry_ver!r} (expected {VERDICT_SCHEMA_VERSION})"
            )
        out.append(SubmissionVerdict.from_dict(entry))
    return out


def _is_older(a: SubmissionVerdict, b: SubmissionVerdict) -> bool:
    """True iff both ``verified_at`` are ISO times (UTC if they name no zone) and the one of ``a`` is earlier."""
    try:
        times = [datetime.fromisoformat(v.verified_at) for v in (a, b)]
    except ValueError:
        return False
    first, second = (t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in times)
    return first < second


def merge_verdicts(
    published: Sequence[SubmissionVerdict], sent: Sequence[SubmissionVerdict]
) -> tuple[list[SubmissionVerdict], dict[str, list[str]]]:
    """Merge ``sent`` into ``published`` by submission name; also returns what happened, as lists of names.

    A sent verdict replaces the published one of the same submission unless its ``verified_at`` is older. The sent
    names are in ``added``, ``updated``, ``unchanged`` or ``older``; ``duplicates`` names the submissions that ``published``
    has more than once (a hand-made index), of which the merge keeps one verdict each.
    """
    before: dict[str, SubmissionVerdict] = {}
    for v in published:
        if v.submission not in before or not _is_older(v, before[v.submission]):
            before[v.submission] = v
    counts = Counter(v.submission for v in published)
    after = dict(before)
    for v in sent:
        if v.submission not in after or not _is_older(v, after[v.submission]):
            after[v.submission] = v
    same = {v.submission for v in sent if v == before.get(v.submission)}
    changes: dict[str, list[str]] = {"added": [], "updated": [], "unchanged": [], "older": []}
    for name in dict.fromkeys(v.submission for v in sent):
        if name not in before:
            kind = "added"
        elif after[name] != before[name]:
            kind = "updated"
        else:
            kind = "unchanged" if name in same else "older"
        changes[kind].append(name)
    changes["duplicates"] = [name for name, n in counts.items() if n > 1]
    return list(after.values()), changes


def verdicts_index_text(verdicts: Sequence[SubmissionVerdict]) -> str:
    """The text of an index of ``verdicts``. Raises ValueError if ``load_verdicts_index`` would refuse it."""
    text = to_strict_json({"schema_version": VERDICT_SCHEMA_VERSION, "submissions": [v.to_dict() for v in verdicts]}) + "\n"
    raw = text.encode("utf-8")
    if len(raw) > MAX_RESULT_BYTES:
        raise ValueError(f"too large: more than {MAX_RESULT_BYTES} bytes")
    parse_verdicts_index(raw)
    return text


def _md_cell(text: str, *, max_len: int = 240) -> str:
    clean = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    clean = clean.replace("|", "\\|").replace("`", "'").replace("[", "\\[").replace("]", "\\]")
    if len(clean) > max_len:
        clean = clean[: max_len - 3] + "..."
    return clean


def render_summary_markdown(
    verdicts: Sequence[SubmissionVerdict],
    scope_errors: Sequence[str] = (),
) -> str:
    """Render a Markdown summary table safe for ``$GITHUB_STEP_SUMMARY`` (escapes untrusted fields)."""
    lines = ["## Submission Verification", ""]
    if scope_errors:
        lines.append("**Rejected before verification:**")
        lines.append("")
        for err in scope_errors:
            lines.append(f"- {_md_cell(err, max_len=400)}")
        lines.append("")
    if verdicts:
        lines += [
            "| Submission | Status | Task | Run ID | Ranking Eligible | Reasons |",
            "|---|---|---|---|---|---|",
        ]
        for v in verdicts:
            reasons_txt = "; ".join(f"{_md_cell(r.code, max_len=64)}: {_md_cell(r.message)}" for r in v.reasons) or "-"
            lines.append(
                f"| `{_md_cell(v.submission, max_len=128)}` | **{_md_cell(v.status, max_len=32)}** | "
                f"`{_md_cell(v.task or '-', max_len=64)}` | `{_md_cell(v.run_id or '-', max_len=64)}` | "
                f"{'yes' if v.ranking_eligible else 'no'} | {reasons_txt} |"
            )
    elif not scope_errors:
        lines.append("No submission bundles to verify.")
    return "\n".join(lines) + "\n"


def format_verdict(verdict: SubmissionVerdict) -> str:
    """Human-readable summary for CLI and CI logs, one line per item: its fields come from the submission, so they are escaped."""
    meta = [f"submission={verdict.submission}"]
    if verdict.run_id:
        meta.append(f"run_id={verdict.run_id}")
    if verdict.task:
        meta.append(f"task={verdict.task}")
    if verdict.agent:
        label = verdict.agent if not verdict.model or verdict.model == "default" else f"{verdict.agent} ({verdict.model})"
        meta.append(f"agent={label}")
    if verdict.status == STATUS_VERIFIED:
        meta.append(f"seeds_replayed={verdict.seeds_replayed}")
        meta.append(f"ranking_eligible={'yes' if verdict.ranking_eligible else 'no'}")
    lines = [f"{verdict.status} {' '.join(meta)}"]
    for r in verdict.reasons:
        lines.append(f"  reason [{r.code}]: {r.message}")
    for n in verdict.notes:
        lines.append(f"  note: {n}")
    return "\n".join(escape_unprintable(line) for line in lines)

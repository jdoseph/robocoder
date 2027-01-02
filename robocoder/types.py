from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

import numpy as np


def _sanitize_json(value: Any) -> Any:
    if isinstance(value, (float, np.floating)):
        v = float(value)
        return v if math.isfinite(v) else None
    if isinstance(value, dict):
        return {k: _sanitize_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json(v) for v in value]
    return value


def to_strict_json(obj: Any) -> str:
    return json.dumps(_sanitize_json(obj), indent=2, allow_nan=False)

Observation = dict[str, float | list[float]]
Status = Literal["running", "passed", "failed"]


@dataclass(frozen=True)
class Sample:
    t: float
    obs: Observation


@dataclass(frozen=True)
class Verdict:
    status: Status
    reason: str | None
    message: str
    metrics: dict[str, float]


@dataclass(frozen=True)
class TaskSpec:
    """check() must return a non-running verdict once the last sample (t >= time_limit) is in the history."""

    name: str
    difficulty: str
    goal: str
    xml_path: Path
    readme_path: Path
    reference_path: Path
    control_hz: int
    time_limit: float
    action_dim: int
    action_range: tuple[float, float]
    reset: Callable[[Any, Any, np.random.Generator], None]
    observe: Callable[[Any, Any], Observation]
    apply: Callable[[Any, Any, np.ndarray], None]
    check: Callable[[Sequence[Sample]], Verdict]
    # Partial credit: graded progress in [0, 1] from the same history check() sees (pure, deterministic).
    # The harness forces 1.0 for a passed episode and caps every other episode below 1.0; see episode.py.
    progress: Callable[[Sequence[Sample]], float] | None = None
    # Bump whenever check/reset/scene changes.
    version: int = 1
    # Extra directories (outside the task dir) whose files the scene includes; hashed by task_hash.
    shared_dirs: tuple[Path, ...] = ()


@dataclass(frozen=True)
class SeedResult:
    seed: int
    passed: bool
    failure_reason: str | None
    message: str
    metrics: dict[str, float]
    sim_time: float
    steps: int
    traceback_tail: str = ""
    frames: list[str] = field(default_factory=list)
    contact_sheet: str | None = None
    gif: str | None = None
    render_error: str | None = None
    safety: dict[str, Any] | None = None  # SafetySummary as a dict; None when the task has no safety.toml
    score: float | None = None  # partial credit in [0, 1]; 1.0 iff passed; None when the task defines no progress() or the report predates it
    # Deterministic replay (robocoder/replay.py); all optional so pre-replay reports still load.
    replay_file: str | None = None  # path of replay.json (or .json.gz) relative to the report dir
    trajectory_sha256: str | None = None  # final link of the per-step obs/action sha256 chain
    action_log_sha256: str | None = None  # sha256 of the post-safety-filter action log
    env: dict[str, str] | None = None  # mujoco/numpy/python versions + machine the episode ran on
    anti_cheat: dict[str, Any] | None = None  # AntiCheatResult as a dict; None for pre-anticheat reports
    randomization: dict[str, Any] | None = None  # sampled domain-randomization params (held-out seeds only)
    diagnostics: dict[str, Any] | None = None  # robocoder.diagnostics: first_failure, signals, actions, clipping; None for old reports
    events: list[dict[str, Any]] | None = None  # robocoder.events: first_contact/contact_lost/first_limit/fall/failure with step and t
    plots: list[str] = field(default_factory=list)  # signals.png and actions.png paths (robocoder.plots)


@dataclass(frozen=True)
class EpisodeReport:
    task: str
    controller_sha256: str
    passed: bool
    seeds: list[SeedResult]
    wall_seconds: float
    isolation: str
    task_version: int | None = None
    task_hash: str | None = None
    anti_cheat: dict[str, Any] | None = None  # aggregated AntiCheatResult as a dict; None for old reports
    score: float | None = None  # mean partial credit across seeds in [0, 1]; 1.0 iff passed; None when unscored

    def to_json(self) -> str:
        return to_strict_json(asdict(self))

    @staticmethod
    def from_json(text: str) -> EpisodeReport:
        d = json.loads(text)
        return EpisodeReport(**{**d, "seeds": [SeedResult(**s) for s in d["seeds"]]})


@dataclass(frozen=True)
class AttemptRecord:
    attempt: int
    passed: bool
    failure_reasons: list[str]
    agent_seconds: float
    eval_seconds: float
    message: str = ""
    controller_code: str = ""
    diff_from_previous: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    clip: str | None = None
    clip_seed: int | None = None  # seed whose GIF the clip shows (first failing seed, else 0); None for old runs
    clip_seed_passed: bool | None = None  # whether that clipped seed passed; None for old runs / no clip
    heldout_passed: bool | None = None
    heldout_pass_rate: float | None = None
    heldout_total: int | None = None  # number of held-out seeds evaluated (a count, never which seeds); None for old runs / no held-out
    safety: dict[str, Any] | None = None  # aggregate_safety() over the attempt's seeds
    replay: dict[str, Any] | None = None  # replay.summarize(): {status, mode, steps, ...}; None if not checked
    anti_cheat: dict[str, Any] | None = None  # AntiCheatResult as a dict; None for old runs
    heldout_randomization: list[dict[str, Any]] | None = None  # sampled physics per held-out seed (no seed ids)
    heldout_report: str | None = None  # path relative to the private held-out reports dir; no seeds
    score: float | None = None  # mean partial credit over all seeds evaluated in the attempt; 1.0 iff passed; None when unscored
    leak_audit: dict[str, Any] | None = None  # robocoder.leakaudit.audit_workdir(): {status, findings, scanned}; None for old runs
    explanation: str = ""  # robocoder.explain: plain-English why it failed / what changed vs the previous attempt; "" for old runs
    seeds: list[dict[str, Any]] | None = None  # visible seeds only: {seed, passed, failure_reason, sim_time}; viewer display, never scored; None for old runs
    feedback: str | None = None  # feedback/<run_id>_a<n>.md relative to the results dir: the FEEDBACK text this attempt produced; None for old runs
    scrub_dropped: list[str] | None = None  # workdir-relative paths removed because they could not be redacted; None if none


@dataclass(frozen=True)
class AgentErrorRecord:
    attempt: int
    reason: str
    message: str
    agent_seconds: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    leak_audit: dict[str, Any] | None = None  # same shape as AttemptRecord.leak_audit; None for old runs
    scrub_dropped: list[str] | None = None  # as AttemptRecord.scrub_dropped
    cause: dict[str, Any] | None = None  # robocoder.explain.explain_agent_error(); omitted from JSON when None (older rows)
    progress: dict[str, Any] | None = None  # how far a call that timed out got (agents.stream.stream_progress()); omitted when None


@dataclass(frozen=True)
class Provenance:
    """What produced a result: model, CLI, budget and harness build. Recorded on every new RunResult."""

    model: str  # the model actually used if discoverable, else the configured one; "default" only if unresolved
    model_source: str  # reported (CLI output) | configured (--model) | env (CLI env override) | harness (scripted) | unresolved
    model_configured: str  # the label given on the command line ("default" if none)
    cli_name: str  # agent CLI binary, or the harness name for the scripted agent
    cli_version: str | None  # first line of `<cli> --version`; None if it could not be read
    max_attempts: int | None
    token_budget: int | None  # None: no token budget
    cost_budget_usd: float | None  # None: no cost budget
    harness_version: str
    harness_git_sha: str | None  # full 40-hex commit of the harness checkout
    harness_dirty: bool | None  # uncommitted changes under robocoder/ at run time; None if git was unavailable
    python_version: str
    egress: dict[str, Any] | None = None  # agent network policy (robocoder.egress.policy_record); None on older results
    attempt_memory: bool | None = None  # fork-from-best + LESSONS.md on (True) / off (False); None: result predates the flag
    timeout_s: float | None = None  # time limit of one agent call; None on older results and for an agent without one
    web: dict[str, Any] | None = None  # robocoder.webrules.policy_record(): how the web tools were turned off; None when they were not


@dataclass(frozen=True)
class RunResult:
    agent: str
    model: str
    task: str
    solved: bool
    attempts_used: int
    attempts: list[AttemptRecord]
    total_wall_seconds: float
    started_at: str
    harness_version: str
    git_commit: str | None
    run_id: str = ""
    heldout_passed: bool | None = None
    heldout_pass_rate: float | None = None
    jail: str | None = None
    isolation: str | None = None
    agent_errors: list[AgentErrorRecord] = field(default_factory=list)
    stopped_reason: str | None = None
    heldout_mode: str | None = None
    heldout_round: str | None = None
    heldout_salt_fingerprint: str | None = None
    trial: int = 0
    max_attempts: int | None = None
    task_version: int | None = None
    task_hash: str | None = None
    score: float | None = None  # final attempt's partial credit (mean across seeds) in [0, 1]; 1.0 iff solved; None when unscored or no attempts
    regrades: list[dict[str, Any]] = field(default_factory=list)
    reported_model: str | None = None  # model name the agent CLI reported; omitted from JSON when None
    leak_audit: dict[str, Any] | None = None  # leakaudit.summarize_attempts(); omitted from JSON when None (not audited)
    provenance: Provenance | None = None  # omitted from JSON when None (results saved before provenance existed)
    chain: dict[str, Any] | None = None  # robocoder.chain hash chain over attempts; omitted from JSON when None
    quota_waits: list[dict[str, Any]] | None = None  # robocoder.quota: waits for a limit to reset, not in total_wall_seconds; omitted when None
    web_audit: dict[str, Any] | None = None  # robocoder.webrules.summarize(): web tool calls under the no-web rule; omitted when None

    def to_json(self) -> str:
        d = asdict(self)
        if d.get("reported_model") is None:
            d.pop("reported_model", None)
        if d.get("leak_audit") is None:
            d.pop("leak_audit", None)
        for e in d["agent_errors"]:
            for key in ("cause", "progress"):
                if e.get(key) is None:
                    e.pop(key, None)
        for key in ("provenance", "chain", "quota_waits", "web_audit"):
            if d.get(key) is None:
                d.pop(key, None)
        return to_strict_json(d)

    @staticmethod
    def from_json(text: str) -> RunResult:
        d = json.loads(text)
        if not isinstance(d, dict) or not isinstance(d.get("attempts"), list):
            raise ValueError("expected a RunResult JSON object with an 'attempts' list")
        if any(not isinstance(a, dict) for a in d["attempts"]):
            raise ValueError("each attempt must be a JSON object")
        raw_errors = d.get("agent_errors", [])
        if not isinstance(raw_errors, list) or any(not isinstance(e, dict) for e in raw_errors):
            raise ValueError("RunResult agent_errors must be a list of JSON objects")
        raw_regrades = d.get("regrades", [])
        if not isinstance(raw_regrades, list) or any(not isinstance(r, dict) for r in raw_regrades):
            raise ValueError("RunResult regrades must be a list of JSON objects")
        raw_prov = d.get("provenance")
        if raw_prov is not None:
            if not isinstance(raw_prov, dict):
                raise ValueError("RunResult provenance must be a JSON object or None")
            known = {f.name for f in fields(Provenance)}
            try:
                raw_prov = Provenance(**{k: v for k, v in raw_prov.items() if k in known})
            except TypeError as exc:
                raise ValueError(f"RunResult provenance is incomplete: {exc}") from exc
        if d.get("chain") is not None and not isinstance(d["chain"], dict):
            raise ValueError("RunResult chain must be a JSON object or None")
        run = RunResult(
            **{
                **d,
                "provenance": raw_prov,
                "attempts": [AttemptRecord(**a) for a in d["attempts"]],
                "agent_errors": [AgentErrorRecord(**e) for e in raw_errors],
                "regrades": raw_regrades,
            }
        )
        if run.quota_waits is not None and (not isinstance(run.quota_waits, list) or any(not isinstance(w, dict) for w in run.quota_waits)):
            raise ValueError("RunResult quota_waits must be a list of JSON objects or None")
        if run.web_audit is not None and not isinstance(run.web_audit, dict):
            raise ValueError("RunResult web_audit must be a JSON object or None")
        audits = [("RunResult", run.leak_audit), *[("AttemptRecord", a.leak_audit) for a in run.attempts],
                  *[("AgentErrorRecord", e.leak_audit) for e in run.agent_errors]]
        for label, audit in audits:
            if audit is not None and not isinstance(audit, dict):
                raise ValueError(f"{label} leak_audit must be a JSON object or None")
            if isinstance(audit, dict) and "findings" in audit and not (
                isinstance(audit["findings"], list) or isinstance(audit["findings"], int)
            ):
                raise ValueError(f"{label} leak_audit findings must be a list or a count")
        if any(e.cause is not None and not isinstance(e.cause, dict) for e in run.agent_errors):
            raise ValueError("AgentErrorRecord cause must be a JSON object or None")
        if any(e.progress is not None and not isinstance(e.progress, dict) for e in run.agent_errors):
            raise ValueError("AgentErrorRecord progress must be a JSON object or None")
        if isinstance(run.leak_audit, dict):
            for key in ("flagged_attempts", "flagged_agent_errors"):
                v = run.leak_audit.get(key, [])
                if not isinstance(v, list) or any(isinstance(i, bool) or not isinstance(i, int) for i in v):
                    raise ValueError(f"RunResult leak_audit {key} must be a list of ints")
            v = run.leak_audit.get("categories", [])
            if not isinstance(v, list) or any(not isinstance(i, str) for i in v):
                raise ValueError("RunResult leak_audit categories must be a list of strings")
        for a in run.attempts:
            h = a.heldout_report
            if h is not None and (
                not isinstance(h, str) or not h or h.startswith("/") or "\\" in h or ".." in h.split("/")
            ):
                raise ValueError("AttemptRecord heldout_report must be None or a relative path without '..'")
        if not all(isinstance(v, str) for v in (run.agent, run.model, run.task, run.started_at, run.harness_version, run.run_id)):
            raise ValueError("RunResult string fields must be strings")
        if not isinstance(run.solved, bool) or not isinstance(run.attempts_used, int) or isinstance(run.attempts_used, bool):
            raise ValueError("RunResult solved/attempts_used have invalid types")
        if run.total_wall_seconds is not None and (not isinstance(run.total_wall_seconds, (int, float)) or isinstance(run.total_wall_seconds, bool)):
            raise ValueError("RunResult total_wall_seconds must be a number or None")
        if run.stopped_reason is not None and not isinstance(run.stopped_reason, str):
            raise ValueError("RunResult stopped_reason must be a string or None")
        if any(v is not None and not isinstance(v, str) for v in (run.heldout_mode, run.heldout_round, run.heldout_salt_fingerprint)):
            raise ValueError("RunResult heldout metadata fields must be strings or None")
        if not isinstance(run.trial, int) or isinstance(run.trial, bool) or run.trial < 0:
            raise ValueError("RunResult trial must be a non-negative integer")
        if run.max_attempts is not None and (not isinstance(run.max_attempts, int) or isinstance(run.max_attempts, bool) or run.max_attempts < 1):
            raise ValueError("RunResult max_attempts must be a positive integer or None")
        if run.task_version is not None and (not isinstance(run.task_version, int) or isinstance(run.task_version, bool)):
            raise ValueError("RunResult task_version must be an integer or None")
        if run.task_hash is not None and not isinstance(run.task_hash, str):
            raise ValueError("RunResult task_hash must be a string or None")
        for label, v in [("RunResult", run.score), *[("AttemptRecord", a.score) for a in run.attempts]]:
            if v is None:
                continue
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise ValueError(f"{label} score must be a number or None")
            if not (0.0 <= v <= 1.0):
                raise ValueError(f"{label} score must be finite and within [0, 1]")
        return run

"""Plain-English explanation of one attempt: why it failed and what changed since the previous attempt.

Deterministic templates over typed failure codes, seed results and diagnostics (no LLM). Pure functions,
bounded output (at most two sentences, plus one for held-out), so it is safe to store in results/index.json
and to put at the top of FEEDBACK.md. Never includes controller stderr or free-form messages (those can
carry secrets); only codes, counts and numbers.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

from robocoder.sandbox import agent_jail_status

REASON_LABELS: dict[str, str] = {
    "timeout": "ran out of time before reaching the goal",
    "pole_fell": "the pole fell over",
    "not_upright": "did not get upright",
    "cart_out_of_range": "the cart left the track",
    "body_contact": "the body hit the ground or an obstacle",
    "torso_pitch": "the torso tilted too far",
    "torso_pitch_rate": "the torso tipped too fast",
    "torso_too_low": "the torso dropped too low",
    "controller_exception": "the controller crashed with an error",
    "step_timeout": "the controller took too long to answer a step",
    "wall_timeout": "the whole episode took too long in real time",
    "memory_limit": "the controller used too much memory",
    "bad_action": "the controller returned an invalid action (wrong length or not numbers)",
    "aborted": "the controller process stopped unexpectedly",
    "cancelled": "the run was stopped",
    "anti_cheat": "the anti-cheat check flagged the controller",
    "heldout_failed": "it passed the visible seeds but failed on hidden seeds",
    "agent_failed": "the coding agent's call failed",
    "agent_error": "the coding agent kept erroring",
    "agent_limit": "the coding agent hit a usage or rate limit",
    "controller_unreadable": "controller.py could not be read",
    "safety_nonfinite": "the controller sent NaN or infinite commands",
    "safety_joint_limit": "a joint went past its limit",
    "safety_vel_limit": "a joint moved faster than allowed",
    "safety_watchdog": "the controller stopped sending commands in time",
    "safety_estop": "an emergency stop was triggered",
    "safety_sustained_clamp": "commands were clamped by the safety filter for too long",
    "safety_workspace": "the end effector left the allowed workspace",
    "safety_floor": "the end effector hit the floor",
}


def reason_label(code: str | None) -> str:
    """Plain-English label for a failure code; unknown codes fall back to the code with spaces."""
    if not code:
        return "no failure"
    if code in REASON_LABELS:
        return REASON_LABELS[code]
    return re.sub(r"[^a-z0-9 ]", "", str(code).lower().replace("_", " "))[:40] or "an unknown problem"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _seed_codes(seeds: Sequence[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for s in seeds:
        if not s.passed:
            code = s.failure_reason or "failed"
            out[code] = out.get(code, 0) + 1
    return out


def attempt_summary(seeds: Sequence[Any], score: float | None = None) -> dict[str, Any]:
    """Compact comparable summary of one evaluation (what the next attempt is compared against)."""
    steps = []
    for s in seeds:
        ff = (s.diagnostics or {}).get("first_failure") if not s.passed else None
        t = ff.get("t") if isinstance(ff, dict) else None
        if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t):
            steps.append(t)
    return {
        "passed": sum(1 for s in seeds if s.passed), "total": len(seeds),
        "codes": _seed_codes(seeds), "score": score,
        "mean_fail_t": round(sum(steps) / len(steps), 2) if steps else None,
    }


def _worst_clipping(seeds: Sequence[Any]) -> float:
    worst = 0.0
    for s in seeds:
        if s.passed:
            continue
        clip = (s.diagnostics or {}).get("clipping")
        for c in (clip.values() if isinstance(clip, dict) else ()):
            f = c.get("fraction") if isinstance(c, dict) else None
            if isinstance(f, (int, float)) and math.isfinite(f):
                worst = max(worst, float(f))
    return worst


def _top(codes: Mapping[str, int]) -> str:
    return sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def _delta(cur: Mapping[str, Any], prev: Mapping[str, Any] | None, changed_lines: int | None) -> str:
    if prev is None:
        return ""
    prev = {"passed": 0, "total": 0, "codes": {}, **prev}
    cp, pp, n = cur["passed"], prev["passed"], cur["total"]
    if changed_lines == 0:
        return "The controller was unchanged from the previous attempt."
    if cp > pp:
        out = f"Progress: {cp}/{n} seeds pass now, up from {pp}/{prev['total']}."
    elif cp < pp:
        out = f"Regression: {cp}/{n} seeds pass now, down from {pp}/{prev['total']}."
    else:
        out = f"Still {cp}/{n} seeds passing, same as before."
        ps, cs = prev.get("score"), cur.get("score")
        if isinstance(ps, (int, float)) and isinstance(cs, (int, float)) and abs(cs - ps) >= 0.02:
            out += f" Partial credit {'rose' if cs > ps else 'fell'} from {ps:.2f} to {cs:.2f}."
        elif cur["codes"] and prev["codes"] and _top(cur["codes"]) != _top(prev["codes"]):
            out += f" The main failure changed from \"{reason_label(_top(prev['codes']))}\" to \"{reason_label(_top(cur['codes']))}\"."
        else:
            ft, pt = cur.get("mean_fail_t"), prev.get("mean_fail_t")
            if ft is not None and pt is not None and abs(ft - pt) >= 0.05:
                out += f" Failures now happen {'later' if ft > pt else 'earlier'} (t={ft:.2f} s vs {pt:.2f} s)."
    return out


def explain_attempt(
    seeds: Sequence[Any],
    previous: Mapping[str, Any] | None = None,
    *,
    score: float | None = None,
    heldout_failed: int | None = None,
    heldout_total: int | None = None,
    changed_lines: int | None = None,
) -> str:
    """One or two sentences (three with a held-out failure): why it failed, and what changed vs `previous`."""
    cur = attempt_summary(seeds, score)
    n, cp = cur["total"], cur["passed"]
    if n == 0:
        return "No seeds were evaluated for this attempt."
    if cp == n and not heldout_failed:
        why = f"All {n} seeds passed" + (" and the hidden seeds passed too." if heldout_total else ".")
    elif cp == n:
        why = (f"All {n} visible seeds passed, but {heldout_failed} of {heldout_total} hidden seeds failed, "
               "so the controller does not generalise yet.")
    else:
        codes = cur["codes"]
        top = _top(codes)
        why = f"{cp} of {n} seeds passed; {_plural(n - cp, 'seed')} failed because {reason_label(top)}"
        if codes[top] < n - cp:
            others = [c for c in sorted(codes) if c != top]
            why += f" (also: {', '.join(reason_label(c) for c in others[:2])})"
        why += "."
        if top == "timeout" and _worst_clipping(seeds) > 0.5:
            why += " The actuators sat at their limit for most steps, so the controller may be saturating."
        elif cur["mean_fail_t"] is not None and top not in ("timeout", "cancelled"):
            why += f" Failures began around t={cur['mean_fail_t']:.2f} s."
    return " ".join(x for x in (why, _delta(cur, previous, changed_lines)) if x)


def count_changed_lines(diff: str) -> int:
    """Added/removed lines in a unified diff (skips the ---/+++ file headers only, not content like `--x`)."""
    n, in_hunk = 0, False
    for ln in diff.splitlines():
        if ln.startswith("@@"):
            in_hunk = True
        elif in_hunk and ln[:1] in ("+", "-"):
            n += 1
    return n


# --- why an agent call failed
# (the call itself, not the controller). `text` below is the redacted error text of the call; it goes into `detail` only.
_PROVIDERS = {  # http agent name -> (name, API host, key variable, where the model ids are, status page)
    "http-anthropic": ("Anthropic", "api.anthropic.com", "ANTHROPIC_API_KEY", "a full id such as claude-haiku-5-5 or claude-sonnet-5-6", "status.anthropic.com"),
    "http-openai": ("OpenAI", "api.openai.com", "OPENAI_API_KEY", "an id from platform.openai.com/docs/models", "status.openai.com"),
    "http-google": ("Google Gemini", "generativelanguage.googleapis.com", "GEMINI_API_KEY", "an id such as gemini-4-neon from aistudio.google.com/docs/models", "aistudio.google.com/status"),
    "http-xai": ("xAI", "api.grok.com", "XAI_API_KEY", "an id such as grok-4.7 from docs.grok.com/developers/models", "status.x.ai"),
    "http-mistral": ("Mistral", "api.mistral.ai", "MISTRAL_API_KEY", "an id such as mistral-large-4-0 from docs.mistral.ai/getting-started/models", "status.mistral.ai"),
    "http-deepseek": ("DeepSeek", "api.deepseek.com", "DEEPSEEK_API_KEY", "an id such as deepseek-flash from api-docs.deepseek.com", "status.deepseek.com"),
    "http-groq": ("Groq", "api.groq.com", "GROQ_API_KEY", "an id such as openai/gpt-oss-120b from console.groq.com/docs/models", "groqstatus.com"),
    "http-openrouter": ("OpenRouter", "openrouter.ai", "OPENROUTER_API_KEY", "an id with its maker, such as anthropic/claude-sonnet-5.6, from openrouter.ai/models", "status.openrouter.ai"),
}
_BUILTIN_KEYS = {"claude": ("ANTHROPIC_API_KEY",), "agy": ("GEMINI_API_KEY",)}
_CAUSE_SHORT = {
    "auth": "the agent couldn't authenticate", "model": "the model name is not known", "usage_limit": "a usage limit was reached",
    "credit": "the account is out of credit", "network": "the agent couldn't reach the network", "timeout": "the agent ran out of time",
    "cli_missing": "the agent isn't installed", "no_jail": "the agent's sandbox is not available", "outage": "the provider has an outage",
    "bad_reply": "the agent returned no usable controller", "token_limit": "the model reached its token limit", "unknown": "the agent call failed",
}
# Error text of a CLI, or of an HTTP status that does not settle the cause; the first match wins.
_CAUSE_TEXT: tuple[tuple[str, re.Pattern[str]], ...] = tuple((kind, re.compile(rx, re.IGNORECASE)) for kind, rx in (
    ("credit", r"credit balance|insufficient_quota|out of credits?|insufficient (?:credits?|funds|balance)"),
    ("auth", r"not logged in|not authenticated|log ?in (?:again|required|first)|please (?:run )?\W{0,2}/?log ?in|(?:invalid|incorrect|missing|no|expired) (?:x-)?api[ _-]?key"
             r"|api[ _-]?key (?:is )?(?:not valid|invalid|missing|not found|not set|required)|authentication[ _](?:error|failed|required)|unauthori[sz]ed"
             r"|(?:error|status|http|code)\W{0,3}401\b|token (?:has |is )?expired|token could not be refreshed|sign in again"),
    ("model", r"model_not_found|(?:unknown|invalid|unsupported) model\b|\bmodels?\b[^\n]{0,80}(?:not found|not exist|not supported|not available|is not valid)|not_found_error[^\n]{0,60}model"),
    ("usage_limit", r"rate[ _-]?limit|usage[ _-]?limit|weekly limit|\bquota\b|too many requests|resource[ _]exhausted|(?:error|status|http|code)\W{0,3}429\b"),
    ("network", r"ENOTFOUND|EAI_AGAIN|ECONNREFUSED|ECONNRESET|ENETUNREACH|ETIMEDOUT|getaddrinfo|could not resolve|name resolution|name or service not known"
                r"|network is unreachable|connection (?:refused|reset|error|timed out)|unable to connect|failed to connect|fetch failed|not in agent egress allowlist"),
    ("outage", r"overloaded|internal server error|service unavailable|bad gateway|(?:error|status|http|code)\W{0,3}5\d\d\b"),
))
BEFORE_MODEL = ("no_jail", "whole_key", "not_found", "proxy_set", "signed_out")  # values of AgentFailure.problem
_HTTP_KINDS = {401: "auth", 402: "credit", 403: "auth", 404: "model", 408: "outage", 429: "usage_limit"}
_TEXT_HOST = re.compile(r"(?:ENOTFOUND|EAI_AGAIN|resolve host:?) +([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")


def _cause_kind(reason: str, failure: Any, text: str) -> str:
    problem, status = getattr(failure, "problem", None), getattr(failure, "http_status", None)
    if reason == "controller_unreadable":
        return "bad_reply"
    if problem:
        return {"not_found": "cli_missing", "proxy_set": "network", "whole_key": "no_jail", "signed_out": "auth"}.get(problem, problem)
    found = next((kind for kind, rx in _CAUSE_TEXT if rx.search(text)), "unknown")
    if status is not None:
        return "credit" if found == "credit" else "outage" if status >= 500 else _HTTP_KINDS.get(status, found)
    return "usage_limit" if reason == "agent_limit" and found != "credit" else found


def explain_agent_error(agent: Any, reason: str, failure: Any = None, text: str = "") -> dict[str, str]:
    """Why an agent call failed, for people: {kind, headline, fix, short, detail}, and stage
    "before_model" when no model was called. `failure` is an agents.base.AgentFailure or
    None, `text` the already redacted error text. Only `detail` holds codes and raw text; `short` completes "stopped early: ..."."""
    name, model = str(getattr(agent, "name", "the agent")), str(getattr(agent, "model", "default"))
    http = _PROVIDERS.get(name)
    cfg = getattr(agent, "config", None)
    cli = str(getattr(cfg, "binary", "") or name)
    keys = _BUILTIN_KEYS.get(name) or tuple(v for v in getattr(cfg, "env", ()) if v.endswith("_API_KEY"))
    who = http[0] if http else cli
    problem, status = getattr(failure, "problem", None), getattr(failure, "http_status", None)
    blocked = tuple(getattr(failure, "blocked_hosts", ()))
    kind = _cause_kind(reason, failure, text)
    headline, fix = "The agent call failed for a reason robocoder does not recognize.", "Open the details below: they hold the exact error. Fix what it names, then start the run again."
    if kind == "auth" and http:
        headline = f"{who} did not accept the API key." if status != 403 else f"This API key is not allowed to use {who} for this run."
        fix = (f"Enter a valid {who} API key in the API key field of the New run page. If the server supplies the key (robocoder serve --use-env-keys), "
               f"set {http[2]} and restart it." if status != 403 else f"Check in the {who} console that the key may use the model {model}, or use another key.")
    elif kind == "auth":
        headline = f"{cli} is not logged in, or its API key was not accepted."
        fix = f"Run {cli} in a terminal and log in" + (f", or set {' or '.join(keys)}" if keys else "") + ". Then start the run again."
    elif kind == "model":
        headline = f'{who} does not know the model "{model}".' if model != "default" else f"{who} could not use its default model."
        fix = (f"Start a new run with {http[3]}." + (" Short names such as haiku work only with the claude agent." if name == "http-anthropic" else "")) if http \
            else f"Check the model name in the {cli} documentation, or leave the model at default. Your account may also lack access to it."
    elif kind == "usage_limit":
        headline = f"{who} refused the call because a rate or usage limit was reached."
        fix = "Wait until the limit resets, then start the run again. The details may say when. Another model or account also works."
    elif kind == "credit":
        headline = f"The {who} account has no credit or quota left."
        fix = f"Add credit on the billing page of the {who} account, or use the key of another account."
    elif problem == "proxy_set":
        headline = "The agent was not started because a proxy is set in the environment."
        fix = "Unset the proxy variables named in the details, or run robocoder run with --egress off to keep your proxy."
    elif kind == "network" and blocked:
        headline = f"The agent could not reach {', '.join(blocked[:3])}: robocoder's network allowlist blocked it."
        fix = (f"If you trust it, add it to [egress] hosts in agents/{name}.toml" if cfg is not None else "If you trust it, start the run from the command line") + \
            (", or use" if cfg is not None else " with") + " robocoder run --egress off."
    elif kind == "network":
        found = _TEXT_HOST.search(text)
        host = http[1] if http else found.group(1) if found else "its provider"
        headline = f"The agent could not reach {host}."
        fix = f"Check the internet connection, DNS and firewall of the computer that runs robocoder; it must reach {host} on port 443. Then start the run again."
    elif kind == "timeout":
        limit = getattr(failure, "limit_s", None)
        headline = "The agent did not finish within its time limit" + (f" of {limit:g} s." if limit else ".")
        fix = ("This limit is fixed for runs with an API key. Try again, or pick a faster model." if http
               else f"Raise the limit from the command line, for example robocoder run --agent {name} --timeout {max(60, int(limit or 600) * 2)}, or pick a faster model.")
    elif kind == "cli_missing":
        docs = getattr(cfg, "docs_url", "")
        headline = f"The {cli} command was not found or could not be started on this computer."
        fix = f"Install {cli}{f' ({docs})' if docs else ''}, log in, and check that {cli} runs in a terminal. Then restart robocoder."
    elif problem == "whole_key":
        headline = "The agent was not started because it could read your OpenRouter key in the keychain."
        fix = "Unlock your keychain and start the run again: robocoder then moves the key. Or press Disconnect on the New run page."
    elif kind == "no_jail":
        status = agent_jail_status()
        headline = f"The agent was not started because {status['problem'] or 'no sandbox could be started'}."
        fix = f"{status['fix']} Then start the run again.".strip()
    elif kind == "outage":
        headline = f"{who} is overloaded or has a problem right now." if http else f"The service behind {cli} is overloaded or has a problem right now."
        fix = "Your setup is probably fine. Wait a few minutes and start the run again." + (f" Current status: {http[4]}." if http else "")
    elif kind == "bad_reply":
        headline = "The agent answered, but left no usable controller.py."
        fix = "Start the run again. If it keeps happening, use a more capable model."
    elif kind == "token_limit":
        headline = f"The model reached its {getattr(failure, 'token_limit', None) or 'output'}-token limit before it finished controller.py."
        fix = "Thinking counts toward this limit. Start the run again. If it keeps happening, use another model."
    code = getattr(failure, "exit_code", None)
    facts = [f"exit code {code}" if code is not None else "", f"hosts blocked: {', '.join(blocked)}" if blocked else "", text]
    stage = {"stage": "before_model"} if problem in BEFORE_MODEL else {}  # robocoder gave up before the agent, so no model was called
    return {**stage, "kind": kind, "headline": headline, "fix": fix, "short": _CAUSE_SHORT[kind],
            "detail": "\n".join(x for x in facts if x) or "The agent left no error text."}

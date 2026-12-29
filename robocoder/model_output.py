"""What a model answered in one agent call, for people: the reply text, why it stopped, its tokens, and the controller.py taken
from it or the reason there is none. solve() writes it to <out_dir>/model_output/<attempt_N|agent_error_N>.json, next to the
attempt directories: it is no part of the result row, its digests or the leak audit of an attempt directory."""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from robocoder.agents.base import LIMIT_STOPS, REFUSED_STOPS, AgentCallResult, result_documents, split_agent_log
from robocoder.redact import redact, redact_obj

VERSION = 1
MAX_CHARS = 100_000  # of the reply and of the code, each

_FINISHED = ("end_turn", "stop", "stop_sequence", "success", "completed")


def stop_text(reason: str | None, token_limit: int | None = None, failed: bool = False) -> str:
    """The stop reason of a provider or CLI in one plain sentence."""
    if failed:
        return "The agent reported an error."
    if not reason:
        return "The agent did not say why it stopped."
    key = reason.lower()
    if key in LIMIT_STOPS:
        return f"The model reached its {token_limit}-token limit before it finished." if token_limit else "The model reached its token limit before it finished."
    if key in REFUSED_STOPS:
        return "The model declined to answer."
    if key in _FINISHED:
        return "The model finished its reply."
    if key == "error_max_turns":
        return "The agent used all the turns it is allowed."
    return f"The agent stopped for this reason: {reason}."


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _from_log(log: str) -> tuple[str | None, str | None, bool]:
    """(final message, stop reason, is an error) from the output of a CLI agent: claude, agy and gemini print a JSON document,
    codex prints JSON lines, any other CLI prints plain text."""
    stdout, _, _, _ = split_agent_log(log)
    docs = result_documents(stdout)
    if docs is None:
        return stdout.strip() or None, None, False
    for doc in reversed(docs):
        text = next((t for t in (_text(doc.get("result")), _text(doc.get("response"))) if t is not None), None)
        subtype = _text(doc.get("subtype"))
        if text is None and not (subtype or "").startswith("error"):
            continue
        stop = subtype if (subtype or "").startswith("error") else _text(doc.get("stop_reason")) or _text(doc.get("status"))
        return text or "", stop, doc.get("is_error") is True
    items = [d["item"] for d in docs if isinstance(d.get("item"), dict) and d["item"].get("type") == "agent_message"]
    return next((t for t in (_text(i.get("text")) for i in reversed(items)) if t is not None), None), None, False


def _cap(text: str | None) -> tuple[str | None, bool]:
    return (None, False) if text is None else (text[:MAX_CHARS], len(text) > MAX_CHARS)


def build_model_output(agent: Any, call: AgentCallResult, log_text: str, attempt: int, code: str | None, failure: str | None,
                       secrets: Iterable[str] = (), cause: Mapping[str, str] | None = None) -> dict:
    """The JSON-ready record of one agent call. `code` is the controller that was graded, `failure` the error when there is none,
    `cause` its explanation (robocoder.explain)."""
    secrets = tuple(secrets)
    never = cause is not None and cause.get("stage") == "before_model"
    if call.reply is not None:
        text, stop, failed, limit = call.reply.text, call.reply.stop_reason, False, call.reply.token_limit
        failure = failure and (call.reply.problem or failure)
    else:
        text, stop, failed = _from_log(log_text)
        limit = None
        if never or getattr(agent, "name", "") == "scripted" or str(getattr(agent, "name", "")).startswith("http-"):
            text = None  # their log is written by the harness: no model answered
    text = None if text is None else redact(text, secrets)  # before the cut: a cut key matches nothing
    code = None if code is None else redact(code, secrets)
    reply, reply_cut = _cap(text)
    kept, code_cut = _cap(code)
    return redact_obj({
        "version": VERSION, "attempt": attempt, "agent": agent.name, "model": agent.model, "reported_model": call.reported_model,
        "stop_reason": stop, "stop_text": stop_text(stop, limit, failed) if text is not None else None, "token_limit": limit,
        "input_tokens": call.input_tokens, "output_tokens": call.output_tokens,
        "reply": reply, "reply_chars": None if text is None else len(text), "reply_truncated": reply_cut,
        "code": kept, "code_truncated": code_cut, "code_source": None if code is None else "reply" if call.reply is not None else "file",
        "failure": failure,
        "before_model": {"headline": cause["headline"], "fix": cause["fix"]} if never else None}, secrets)

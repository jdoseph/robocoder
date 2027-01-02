"""The event stream of `agy -p --output-format stream-json` (and of grok, see grok.py), written to agent.log while the call runs, so that a call that times
out keeps what it did until then. Format: https://antigravity.google/docs/cli/headless (init, step_update and result events)."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from robocoder.agents.base import is_message_event, is_stream_event, split_agent_log
from robocoder.redact import redact, redact_obj
from robocoder.webrules import AGY_WEB_TOOLS, web_use

_LABEL_CHARS = 80
SKIPPED = re.compile(r"^\[robocoder: \d+ bytes of output skipped\]$", re.MULTILINE)


def write_log(path: Path, text: str) -> None:
    """Writes agent.log in a directory the agent could write to: whatever it put at that name is replaced, never followed."""
    path.parent.chmod(path.parent.stat().st_mode | 0o700)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".agent-log-")
    with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
        f.write(text)
    os.replace(tmp, path)


class StreamLog:
    """Takes the stdout of a running CLI and appends it to `path`, one redacted line per event. Each event gets `received_at` and
    `elapsed_s`, because the CLIs do not send times. The text pieces of one step become one event (`first_received_at` is the time of
    its first piece): a key that is cut in two would not be recognized. The file is only a live view, which the agent
    could change; text() is the record."""

    def __init__(self, path: Path, secrets: Sequence[str] = ()) -> None:
        self._secrets, self._start = tuple(secrets), time.monotonic()
        self._rest, self._lines = bytearray(), []
        self._pending: dict | None = None  # the event that collects the text pieces of an unfinished step
        self._pieces: list[str] = []
        self._fd: int | None = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)

    def feed(self, data: bytes) -> None:
        self._rest += data
        if b"\n" not in data:
            return
        *full, self._rest = self._rest.split(b"\n")
        for raw in full:
            self._line(raw.decode("utf-8", errors="replace"))

    def skip(self, count: int) -> None:
        """The next `count` bytes of stdout were left out."""
        if self._rest:
            self._line(self._rest.decode("utf-8", errors="replace"))
            self._rest = bytearray()
        self._flush()
        self._put(f"[robocoder: {count} bytes of output skipped]")

    def close(self) -> None:
        if self._rest:
            self._line(self._rest.decode("utf-8", errors="replace"))
            self._rest = bytearray()
        self._flush()
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def text(self) -> str:
        return "\n".join(self._lines)

    def _line(self, raw: str) -> None:
        try:
            doc = json.loads(raw)
        except (ValueError, RecursionError):
            doc = None
        if not is_stream_event(doc) and not is_message_event(doc):
            self._flush()
            self._put(redact(raw, self._secrets))
            return
        doc["received_at"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        doc["elapsed_s"] = round(time.monotonic() - self._start, 1)
        step = doc.get("step_update")
        if not isinstance(step, dict) or not isinstance(step.get("text_delta"), str):
            self._flush()
            self._event(doc)
            return
        before = self._pending
        if before is not None and before["step_update"].get("step_index") == step.get("step_index"):
            doc["first_received_at"] = before.get("first_received_at", before["received_at"])
        else:
            self._flush()
        self._pieces.append(step["text_delta"])
        self._pending = doc
        if step.get("state") != "ACTIVE":
            self._flush()

    def _flush(self) -> None:
        doc, self._pending = self._pending, None
        if doc is not None:
            doc["step_update"]["text_delta"] = "".join(self._pieces)
            self._pieces = []
            self._event(doc)

    def _event(self, doc: dict) -> None:
        self._put(json.dumps(redact_obj(doc, self._secrets, keys=True), ensure_ascii=False))

    def _put(self, line: str) -> None:
        self._lines.append(line)
        if self._fd is not None:
            try:
                os.write(self._fd, (line + "\n").encode("utf-8", errors="replace"))
            except OSError:  # a full disk must not end the call
                pass


def _label(step: dict) -> str:
    words = [str(step[k]) for k in ("step_type", "tool_name") if step.get(k)]
    text = " ".join(words) + (f" ({str(step['state']).lower()})" if step.get("state") else "")
    return re.sub(r"[^\x20-\x7e]", "?", text)[:_LABEL_CHARS]


def stream_progress(log: str) -> dict[str, Any]:
    """How far a call got, from the events in its log: the last one and when it came, and counts. The tokens are those of the
    finished steps, so they are a lower bound."""
    events = []
    for line in split_agent_log(log)[0].splitlines():
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if is_stream_event(doc):
            events.append(doc)
    if not events:
        return {"events": 0}
    steps = [e["step_update"] for e in events if isinstance(e.get("step_update"), dict)]
    last = events[-1]
    usage = {str(s.get("step_index")): s["usage"] for s in steps if isinstance(s.get("usage"), dict)}

    def count(kind: str) -> int:
        return len({str(s.get("step_index")) for s in steps if s.get("step_type") == kind})

    def tokens(key: str) -> int:
        return sum(v for u in usage.values() if isinstance(v := u.get(key), int))

    return {"events": len(events), "last_event": _label(last["step_update"]) if isinstance(last.get("step_update"), dict) else last["event"],
            "last_event_at": last.get("received_at"), "last_event_s": last.get("elapsed_s"),
            "turns": count("agent_response"), "tool_calls": count("tool"),
            **{k: tokens(k) for k in ("input_tokens", "output_tokens", "thinking_tokens")}}


def agy_web_use(log: str) -> dict[str, Any]:
    """Web tool calls in the events of a call. Only a step that ended in an error counts as refused: it gave the agent nothing.
    The steps of a subagent are not in the stream, so a call that started one is not checked, nor is one with output left out."""
    stdout = split_agent_log(log)[0]
    names: dict[tuple[str, str], str] = {}
    failed: dict[tuple[str, str], bool] = {}
    events, subagents = 0, False
    for line in stdout.splitlines():
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not is_stream_event(doc):
            continue
        events += 1
        step = doc.get("step_update")
        if not isinstance(step, dict):
            continue
        subagents = subagents or bool(step.get("subagent_info")) or step.get("tool_name") == "invoke_subagent"
        info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
        name = step.get("tool_name") or info.get("name")
        if isinstance(name, str) and re.fullmatch(AGY_WEB_TOOLS, name):
            key = (str(step.get("conversation_id")), str(step.get("step_index")))
            names[key] = name[:_LABEL_CHARS]
            failed[key] = bool(info.get("error"))
    calls: dict[str, int] = {}
    refused: dict[str, int] = {}
    for key, name in names.items():
        into = refused if failed[key] else calls
        into[name] = into.get(name, 0) + 1
    return web_use(calls, refused, events > 0 and not subagents and not SKIPPED.search(stdout))


def progress_text(p: dict[str, Any]) -> str:
    if not p.get("events"):
        return "The agent sent no output before the time limit."
    return (f"Last output after {p['last_event_s']} s: {p['last_event']}. Until then: {p['turns']} model turns, {p['tool_calls']} tool calls, "
            f"{p['output_tokens']} output tokens" + (f" ({p['thinking_tokens']} thinking)." if "thinking_tokens" in p else "."))

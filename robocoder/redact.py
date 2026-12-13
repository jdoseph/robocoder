"""O10: strip API keys from anything the harness writes out of agent output."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

REDACTED = "[REDACTED]"
MAX_SCRUB_BYTES = 8 * 1024 * 1024

import re

# Common provider key shapes: sk-..., sk-ant-..., sk-proj-... (not preceded by a word char, so "task-x" is safe).
_KEY_SHAPES = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9][A-Za-z0-9_\-]{7,}")


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Replace each explicit secret (longest first) and generic key shapes with [REDACTED]."""
    for s in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(s, REDACTED)
    return _KEY_SHAPES.sub(REDACTED, text)


def redact_obj(obj, secrets: Iterable[str] = ()):
    """Redact every string value (and dict key) inside a JSON-like structure; structure is never altered."""
    secrets = tuple(secrets)
    if isinstance(obj, str):
        return redact(obj, secrets)
    if isinstance(obj, list):
        return [redact_obj(x, secrets) for x in obj]
    if isinstance(obj, dict):
        return {(redact(k, secrets) if isinstance(k, str) else k): redact_obj(v, secrets) for k, v in obj.items()}
    return obj


def scrub_tree(root: Path, secrets: Iterable[str] = ()) -> int:
    """Redact in place every UTF-8 text file under root (binary and oversized files are left alone). Returns files changed."""
    secrets = tuple(secrets)
    changed = 0
    for p in root.rglob("*"):
        try:
            if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_SCRUB_BYTES:
                continue
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        new = redact(text, secrets)
        if new != text:
            try:
                p.write_text(new, encoding="utf-8")
                changed += 1
            except OSError:
                pass
    return changed

"""O10: strip API keys from anything the harness writes out of agent output."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

REDACTED = "[REDACTED]"
MAX_SCRUB_BYTES = 8 * 1024 * 1024

import json
import re

# Common provider key shapes: sk-..., sk-ant-..., sk-proj-... (not preceded by a word char, so "task-x" is safe).
_KEY_SHAPES = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9][A-Za-z0-9_\-]{7,}")


def _variants(secrets: Iterable[str]) -> list[str]:
    """Each secret plus its JSON-escaped forms (plain, "/" escaped, ensure_ascii), longest first."""
    out: set[str] = set()
    for s in secrets:
        if not s:
            continue
        for form in (s, json.dumps(s, ensure_ascii=False)[1:-1], json.dumps(s)[1:-1]):
            out.add(form)
            out.add(form.replace("/", "\\/"))
    out.discard("")
    return sorted(out, key=len, reverse=True)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Replace each explicit secret (and its JSON-escaped forms, longest first) and generic key shapes with [REDACTED]."""
    for s in _variants(secrets):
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


def redact_bytes(data: bytes, secrets: Iterable[str] = ()) -> bytes:
    """Byte-level redact: explicit secrets (UTF-8) first, then key shapes over a lossless latin-1 view."""
    for sec in _variants(secrets):
        data = data.replace(sec.encode("utf-8"), REDACTED.encode())
    return _KEY_SHAPES.sub(REDACTED, data.decode("latin-1")).encode("latin-1")


def scrub_tree(root: Path, secrets: Iterable[str] = ()) -> int:
    """Redact in place every regular file under root, whatever its encoding or mode (oversized files are left alone).
    Symlinks are never followed or rewritten (callers copying the tree must not dereference them). Returns files changed."""
    secrets = tuple(secrets)
    changed = 0
    for p in root.rglob("*"):
        try:
            if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_SCRUB_BYTES:
                continue
            data = p.read_bytes()
        except OSError:
            continue
        new = redact_bytes(data, secrets)
        if new != data:
            mode = p.stat().st_mode
            try:
                p.chmod(mode | 0o200)
                p.write_bytes(new)
                changed += 1
            except OSError:
                try:  # cannot rewrite in place: drop the file rather than leave the secret behind
                    p.unlink()
                except OSError:
                    pass
            finally:
                try:
                    p.chmod(mode)
                except OSError:
                    pass
    return changed

"""O10: strip API keys from anything the harness writes out of agent output."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

REDACTED = "[REDACTED]"
MAX_SCRUB_BYTES = 8 * 1024 * 1024

import gzip
import io
import json
import os
import re
import tempfile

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
    """Redact every string value inside a JSON-like structure; structure is never altered."""
    secrets = tuple(secrets)
    if isinstance(obj, str):
        return redact(obj, secrets)
    if isinstance(obj, list):
        return [redact_obj(x, secrets) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v, secrets) for k, v in obj.items()}
    return obj


def redact_bytes(data: bytes, secrets: Iterable[str] = ()) -> bytes:
    """Byte-level redact: explicit secrets (UTF-8) first, then key shapes over a lossless latin-1 view."""
    for sec in _variants(secrets):
        data = data.replace(sec.encode("utf-8"), REDACTED.encode())
    return _KEY_SHAPES.sub(REDACTED, data.decode("latin-1")).encode("latin-1")


def _replace_file(p: Path, data: bytes, mode: int) -> None:
    """Write data to a temp file beside p (same mode) and atomically replace p."""
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".scrub-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode & 0o7777)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _scrub_gzip(data: bytes, secrets: tuple) -> bytes | None:
    """Scrub a gzip file's decompressed content (structurally if it is JSON); the original bytes when nothing
    changes, else recompressed. None when it is not readable gzip (caller falls back to the byte-level scrub)."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            raw = f.read(MAX_SCRUB_BYTES + 1)
        if len(raw) > MAX_SCRUB_BYTES:
            return None
        try:
            obj = json.loads(raw.decode("utf-8"))
            same = redact_obj(obj, secrets) == obj
            out = b"" if same else json.dumps(redact_obj(obj, secrets)).encode("utf-8")
        except (ValueError, RecursionError):
            out = redact_bytes(raw, secrets)
            same = out == raw
        return data if same else gzip.compress(out)
    except (OSError, EOFError):
        return None


def scrub_tree(root: Path, secrets: Iterable[str] = (), dropped: list | None = None) -> int:
    """Redact in place every regular file under root, whatever its encoding or mode (oversized files are left alone).
    Symlinks are never followed or rewritten (callers copying the tree must not dereference them). A file that cannot be
    rewritten in place is replaced via a temp file in the same directory (mode kept); only if that also fails is it
    unlinked, and its path appended to `dropped` when given. Returns files changed."""
    secrets = tuple(secrets)
    changed = 0
    for p in list(root.rglob("*")):
        try:
            if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_SCRUB_BYTES:
                continue
            data = p.read_bytes()
        except OSError:
            continue
        new = None
        if p.suffix == ".gz":  # never byte-replace inside a compressed stream (a 1-char secret would corrupt it)
            new = _scrub_gzip(data, secrets)
        elif p.suffix == ".json":
            try:
                new = json.dumps(redact_obj(json.loads(data.decode("utf-8")), secrets), indent=2 if b"\n" in data.strip() else None).encode("utf-8")
                if json.loads(new) == json.loads(data):
                    new = data
            except (ValueError, RecursionError):
                new = None
        if new is None:
            new = redact_bytes(data, secrets)
        if new != data:
            mode = p.stat().st_mode
            try:
                p.chmod(mode | 0o200)
                p.write_bytes(new)
                changed += 1
            except OSError:
                try:
                    _replace_file(p, new, mode)
                    changed += 1
                except OSError:
                    try:  # last resort: drop the file rather than leave the secret behind
                        p.unlink()
                        if dropped is not None:
                            dropped.append(p)
                    except OSError:
                        pass
            finally:
                try:
                    if p.exists():
                        p.chmod(mode)
                except OSError:
                    pass
    return changed

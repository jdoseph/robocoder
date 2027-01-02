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
import stat
import tempfile
import zipfile

# Common provider key shapes (not preceded by a word char, so "task-x" is safe): sk-... (Anthropic, OpenAI, DeepSeek, OpenRouter),
# xai-..., gsk_... (Groq), AIza... and AQ.... (Google), and JSON web tokens (the login of grok). Mistral keys have no prefix: only the exact match finds them.
_KEY_SHAPES = re.compile(r"(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9][A-Za-z0-9_\-]{7,}|xai-[A-Za-z0-9]{20,}|gsk_[A-Za-z0-9]{20,}"
                         r"|eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}|AIza[A-Za-z0-9_\-]{30,}|AQ\.[A-Za-z0-9_\-]{30,})")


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


def redact_obj(obj, secrets: Iterable[str] = (), keys: bool = False):
    """Redact every string value inside a JSON-like structure; structure is never altered unless keys=True, which also
    redacts dict keys (colliding keys get a #N suffix so no value is lost). scrub_tree uses keys=True."""
    secrets = tuple(secrets)
    if isinstance(obj, str):
        return redact(obj, secrets)
    if isinstance(obj, list):
        return [redact_obj(x, secrets, keys) for x in obj]
    if isinstance(obj, dict):
        out: dict = {}
        for k, v in obj.items():
            nk = redact(k, secrets) if keys and isinstance(k, str) else k
            if nk in out:  # redaction made two keys collide: keep both values, never drop data silently
                i = 2
                while f"{nk}#{i}" in out or f"{nk}#{i}" in obj:
                    i += 1
                nk = f"{nk}#{i}"
            out[nk] = redact_obj(v, secrets, keys)
        return out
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


def _no_dupes(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):  # json.loads would silently drop the earlier value's bytes from view
        raise ValueError("duplicate JSON keys")
    return d


def _gzip_too_big(data: bytes) -> bool:
    """True when a gzip stream inflates past MAX_SCRUB_BYTES (a bomb); unreadable gzip is False (byte-level path)."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            return len(f.read(MAX_SCRUB_BYTES + 1)) > MAX_SCRUB_BYTES
    except (OSError, EOFError):
        return False


def _drop(p: Path, dropped: list | None) -> bool:
    try:
        p.unlink()
    except OSError:
        return False
    if dropped is not None:
        dropped.append(p)
    return True


def _open_dirs(root: Path) -> None:
    """Give the owner rwx on every directory under root (never through a symlink). In a read-only directory a file cannot
    be removed, and one that cannot be listed hides its files: an agent could leave a secret behind either way."""
    def unlock(d: str) -> None:
        try:
            mode = os.lstat(d).st_mode
            if stat.S_ISDIR(mode) and mode & 0o700 != 0o700:
                os.chmod(d, stat.S_IMODE(mode) | 0o700)
        except OSError:
            pass  # not ours: the scan below does what it can

    unlock(str(root))
    for d, names, _ in os.walk(root):  # top-down: each directory is opened before the walk enters it
        for name in names:
            unlock(os.path.join(d, name))


def _is_uninspectable_archive(data: bytes) -> bool:
    """True for compressed/archive formats scrub_tree does not unwrap (zip, bz2, xz, zstd, 7z)."""
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\x28\xb5\x2f\xfd"):
        return True
    if data[:6] in (b"\xfd7zXZ\x00", b"7z\xbc\xaf\x27\x1c"):
        return True
    if data[:3] == b"BZh" and data[3:4] in b"123456789" and data[4:10] in (b"1AY&SY", b"\x17rE8P\x90"):
        return True
    return zipfile.is_zipfile(io.BytesIO(data))


def _unique_path(parent: Path, name: str) -> Path:
    dst = parent / name
    if not dst.exists() and not dst.is_symlink():
        return dst
    stem, suf = (dst.stem, dst.suffix) if not name.startswith(".") and dst.suffix else (name, "")
    i = 2
    while True:
        cand = parent / f"{stem}#{i}{suf}"
        if not cand.exists() and not cand.is_symlink():
            return cand
        i += 1


def _rename_secret_path(p: Path, secrets: tuple, dropped: list | None) -> int:
    new_name = redact(p.name, secrets)
    if new_name == p.name:
        return 0
    dst = _unique_path(p.parent, new_name)
    try:
        os.rename(p, dst)
        return 1
    except OSError:
        if p.is_symlink() or p.is_file():
            return int(_drop(p, dropped))
        return 0


def scrub_oversized_log(path: Path, secrets: Iterable[str] = (), max_bytes: int = MAX_SCRUB_BYTES) -> str | None:
    """If regular text file `path` exceeds `max_bytes`, redact it in memory, atomically replace it with a capped
    head+tail copy (<= max_bytes), and return the full redacted text for auditing/limit checks. Returns None if
    `path` fits within `max_bytes`, is a compressed archive, or cannot be read/replaced (caller lets scrub_tree handle it)."""
    try:
        st = path.stat()
        if st.st_size <= max_bytes:
            return None
        with open(path, "rb") as fh:
            head = fh.read(16)
        if head[:2] == b"\x1f\x8b" or _is_uninspectable_archive(head):
            return None
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    full = redact(raw, secrets)
    full_b = full.encode("utf-8")
    if len(full_b) <= max_bytes:
        capped_b = full_b
    else:
        marker_reserve = 128
        budget = max(0, max_bytes - marker_reserve)
        head_len = budget // 2
        tail_len = budget - head_len
        head_b = full_b[:head_len].decode("utf-8", errors="ignore").encode("utf-8")
        tail_b = full_b[-tail_len:].decode("utf-8", errors="ignore").encode("utf-8") if tail_len else b""
        omitted = len(full_b) - len(head_b) - len(tail_b)
        marker = f"\n--- robocoder: agent.log truncated ({omitted} bytes omitted) ---\n".encode("utf-8")
        capped_b = head_b + marker + tail_b
    try:
        parent_mode = os.lstat(path.parent).st_mode
        if stat.S_ISDIR(parent_mode) and parent_mode & 0o700 != 0o700:
            os.chmod(path.parent, stat.S_IMODE(parent_mode) | 0o700)
        _replace_file(path, capped_b, st.st_mode)
    except OSError:
        return None
    return full


def _scrub_gzip(data: bytes, secrets: tuple) -> bytes | None:
    """Scrub a gzip file's decompressed content (structurally if it is JSON); the original bytes when nothing
    changes, else recompressed. None when it is not readable gzip (caller falls back to the byte-level scrub)."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            raw = f.read(MAX_SCRUB_BYTES + 1)
        if len(raw) > MAX_SCRUB_BYTES or raw[:2] == b"\x1f\x8b" or _is_uninspectable_archive(raw):  # too big, nested gzip, or uninspectable archive
            return None
        try:
            obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dupes)
            new_obj = redact_obj(obj, secrets, keys=True)
            same = new_obj == obj
            out = b"" if same else json.dumps(new_obj).encode("utf-8")
        except (ValueError, RecursionError):
            out = redact_bytes(raw, secrets)
            same = out == raw
        return data if same else gzip.compress(out)
    except (OSError, EOFError):
        return None


def scrub_tree(root: Path, secrets: Iterable[str] = (), dropped: list | None = None) -> int:
    """Redact in place every regular file under root, whatever its encoding or mode (files that cannot be inspected within MAX_SCRUB_BYTES, incl. gzip bombs and uninspectable zip/bz2/xz/zstd/7z archives, are dropped: fail closed).
    Symlinks are never followed (a symlink whose target string contains a secret is dropped). File, directory, and symlink names containing secrets are renamed in place (with #N suffixes on collision). A file that cannot be
    rewritten in place is replaced via a temp file in the same directory (mode kept); only if that also fails is it
    unlinked, and its path appended to `dropped` when given. Directories the owner cannot read, write and enter are made
    so first (and stay so). Returns files/entries changed."""
    secrets = tuple(secrets)
    changed = 0
    _open_dirs(root)
    for p in list(root.rglob("*")):
        try:
            if p.is_symlink():
                target = os.readlink(p)
                if redact(target, secrets) != target:
                    changed += _drop(p, dropped)
                continue
            if not p.is_file():
                continue
            if p.stat().st_size > MAX_SCRUB_BYTES:
                data = None
            else:
                data = p.read_bytes()
        except OSError:
            data = None  # unreadable: cannot be scrubbed, so it must not survive
        is_gz = data is not None and (p.suffix == ".gz" or data[:2] == b"\x1f\x8b")
        if data is None or (is_gz and _gzip_too_big(data)) or (not is_gz and _is_uninspectable_archive(data)):
            changed += _drop(p, dropped)  # cannot prove it clean: remove it and report
            continue
        new = None
        if is_gz:  # never byte-replace inside a compressed stream (a 1-char secret would corrupt it)
            new = _scrub_gzip(data, secrets)
            if new is None:  # corrupt / trailing garbage / nested: not inspectable, so not provably clean
                changed += _drop(p, dropped)
                continue
        elif p.suffix == ".json":
            try:
                new = json.dumps(redact_obj(json.loads(data.decode("utf-8"), object_pairs_hook=_no_dupes), secrets, keys=True), indent=2 if b"\n" in data.strip() else None).encode("utf-8")
                if json.loads(new) == json.loads(data):
                    new = data
            except (ValueError, RecursionError):
                new = None
        if new is None:
            new = redact_bytes(data, secrets)
        if new != data:
            st = p.stat()
            mode = st.st_mode
            try:
                if st.st_nlink > 1:  # hardlink: writing in place (or chmod) would alter the other link(s) outside the tree
                    raise OSError("hardlink")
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
                    if p.exists() and p.stat().st_nlink == 1:
                        p.chmod(mode)
                except OSError:
                    pass
    for p in sorted(root.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        changed += _rename_secret_path(p, secrets, dropped)
    return changed

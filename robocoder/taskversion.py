"""Task version and content hashing for grading provenance."""

from __future__ import annotations

import hashlib
from pathlib import Path

from robocoder.types import TaskSpec


def _grading_files(task: TaskSpec) -> list[tuple[str, Path]]:
    """Return sorted (relative_posix_path, path) pairs for all grading-relevant files under the task dir."""
    task_dir = Path(task.xml_path).resolve().parent
    ref_path = Path(task.reference_path).resolve()

    by_name: dict[str, Path] = {}
    for path in task_dir.rglob("*"):
        if not path.is_file():
            continue
        rel_path = path.relative_to(task_dir)
        if "__pycache__" in rel_path.parts or path.suffix == ".pyc":
            continue
        resolved = path.resolve()
        if resolved == ref_path or rel_path.as_posix() == "reference_controller.py":
            continue
        by_name[rel_path.as_posix()] = resolved
    seen_shared: set[str] = set()
    for shared in task.shared_dirs:
        shared = Path(shared).resolve()
        if not shared.is_dir():
            raise ValueError(f"task {task.name}: shared_dirs entry {shared} is not a directory")
        if shared.name in seen_shared:
            raise ValueError(f"task {task.name}: duplicate shared_dirs basename {shared.name!r}")
        seen_shared.add(shared.name)
        for path in shared.rglob("*"):
            rel_path = path.relative_to(shared)
            if not path.is_file() or "__pycache__" in rel_path.parts or path.suffix == ".pyc":
                continue
            if rel_path.as_posix() == "reference_controller.py":
                continue
            by_name[f"shared/{shared.name}/{rel_path.as_posix()}"] = path.resolve()
    return sorted(by_name.items(), key=lambda item: item[0])


def task_hash(task: TaskSpec) -> str:
    """SHA-256 hex digest over all files recursively under the task directory.

    Excludes reference_controller.py, __pycache__ directories, and *.pyc files;
    keeps README.md (the agent brief) plus helper modules and mesh/include assets, and
    the files of any ``shared_dirs`` (hashed under ``shared/<dir name>/``).
    Each entry is sorted by relative POSIX path and length-prefixed as
    ``name_bytes + NUL + 8-byte big-endian length + content``.
    """
    digest = hashlib.sha256()
    for name, path in _grading_files(task):
        data = path.read_bytes()
        digest.update(name.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def task_fingerprint(task: TaskSpec) -> dict[str, int | str]:
    """Return the task's version and content hash as a dict."""
    return {
        "task_version": task.version,
        "task_hash": task_hash(task),
    }

"""Atomic file I/O and append-only JSONL utilities for ULTRON Core."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping, Optional


def _fsync_dir(dir_path: Path) -> None:
    """Best-effort POSIX directory fsync after atomic rename."""
    flags = getattr(os, "O_RDONLY", 0) | getattr(os, "O_DIRECTORY", 0)
    fd: Optional[int] = None
    try:
        fd = os.open(str(dir_path), flags)
        os.fsync(fd)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def atomic_write_json(
    target_path: Path,
    data: Any,
    *,
    _fsync_dir_fn: Optional[Callable[[Path], None]] = None,
) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(
        f".{target_path.name}.tmp.{os.getpid()}.{os.urandom(3).hex()}"
    )
    fsync_dir_fn = _fsync_dir_fn if _fsync_dir_fn is not None else _fsync_dir
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
        fsync_dir_fn(target_path.parent)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def atomic_write_text(
    target_path: Path,
    text: str,
    *,
    _fsync_dir_fn: Optional[Callable[[Path], None]] = None,
) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(
        f".{target_path.name}.tmp.{os.getpid()}.{os.urandom(3).hex()}"
    )
    fsync_dir_fn = _fsync_dir_fn if _fsync_dir_fn is not None else _fsync_dir
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
        fsync_dir_fn(target_path.parent)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def append_jsonl_event(target_path: Path, event: Mapping[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    with open(target_path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())

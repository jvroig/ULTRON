"""Queued-turn background worker, flock serializer, and queue watcher."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Iterator, List, Mapping, Optional, Sequence

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from .constants import CORE_DIR, DOORBELL_OUTBOX_DIRNAME, ROLE_ID_ENV, TURN_WORKERS_DIRNAME
from .fs_io import atomic_write_json
from .utils import now_iso

_ACTIVE_RUNTIME_DIR: Optional[Path] = None


def get_active_runtime_dir() -> Optional[Path]:
    """Return the currently bound runtime directory for QueuedTurnAdapter."""
    return _ACTIVE_RUNTIME_DIR


@contextmanager
def _with_runtime_dir(runtime_dir: Path) -> Iterator[None]:
    """Bind the active UltronCore runtime_dir for QueuedTurnAdapter operations."""
    global _ACTIVE_RUNTIME_DIR
    prev = _ACTIVE_RUNTIME_DIR
    _ACTIVE_RUNTIME_DIR = runtime_dir
    try:
        yield
    finally:
        _ACTIVE_RUNTIME_DIR = prev


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    atomic_write_json(path, payload)


def _extract_json_session_id(line: str, keys: Sequence[str]) -> str:
    """Extract an external session/thread ID from a JSONL stdout event line."""
    text = line.strip()
    if not text.startswith("{"):
        return ""
    try:
        obj = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(obj, dict):
        return ""
    for k in keys:
        val = obj.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for nested_key in ("session", "thread", "data", "payload", "event"):
        nested = obj.get(nested_key)
        if isinstance(nested, dict):
            for k in (*keys, "id"):
                val = nested.get(k)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    return ""


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def drain_turn_worker(worker_dir: Path) -> int:
    """Serialize and execute queued headless turns for a turn-based harness role.

    Holds an exclusive non-blocking flock on <worker_dir>/worker.lock so concurrent
    doorbells never race on the same persistent session. Exits cleanly when idle.
    """
    worker_dir = worker_dir.resolve()
    lock_path = worker_dir / "worker.lock"
    pid_path = worker_dir / "worker.pid"
    meta_path = worker_dir / "meta.json"
    queue_dir = worker_dir / "queue"
    log_path = worker_dir / "turns.log"

    if not meta_path.is_file():
        return 0
    worker_dir.mkdir(parents=True, exist_ok=True)
    queue_dir.mkdir(parents=True, exist_ok=True)

    lock_fd = open(lock_path, "a+", encoding="utf-8")
    lock_acquired = False
    try:
        if fcntl is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
        lock_acquired = True
        pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")

        while True:
            if not meta_path.is_file():
                break
            items = sorted(p for p in queue_dir.glob("*.json") if p.is_file())
            if not items:
                break
            item_path = items[0]
            try:
                item = json.loads(item_path.read_text(encoding="utf-8"))
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                item_path.unlink(missing_ok=True)
                continue

            prompt = str(item.get("prompt", ""))
            is_boot = not bool(meta.get("boot_done"))
            needs_ext = bool(meta.get("needs_external_session_id"))
            ext_id = str(meta.get("external_session_id") or "")
            keys = tuple(meta.get("session_id_keys") or ())

            if is_boot:
                cmd = [*meta["boot_cmd"], prompt]
            else:
                if needs_ext and not ext_id:
                    with open(log_path, "a", encoding="utf-8") as logf:
                        logf.write(
                            f"[{now_iso()}] ERROR: cannot resume turn; no external session ID captured during boot.\n"
                        )
                    if not meta.get("last_exit_code"):
                        meta["last_exit_code"] = 1
                    meta["active_turn_item"] = None
                    meta["last_completed_item"] = item_path.name
                    meta["last_finished_at"] = now_iso()
                    if meta_path.is_file():
                        _atomic_write_json(meta_path, meta)
                    item_path.unlink(missing_ok=True)
                    continue
                cmd = [
                    str(arg).replace("{{SESSION_ID}}", ext_id)
                    for arg in meta["resume_cmd"]
                ] + [prompt]

            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith("ANTIGRAVITY_")
                and k not in ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", ROLE_ID_ENV)
            }
            env.update(meta.get("env_overrides") or {})

            meta["active_turn_item"] = item_path.name
            meta["active_turn_started_at"] = now_iso()
            if meta_path.is_file():
                _atomic_write_json(meta_path, meta)

            with open(log_path, "a", encoding="utf-8") as logf:
                logf.write(f"[{now_iso()}] RUN ({'boot' if is_boot else 'resume'}): {cmd[:-1]} <prompt:{len(prompt)}c>\n")
                logf.flush()
                proc = subprocess.Popen(
                    cmd,
                    cwd=meta["cwd"],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    logf.write(line)
                    logf.flush()
                    if needs_ext and not ext_id and keys:
                        found = _extract_json_session_id(line, keys)
                        if found:
                            ext_id = found
                            meta["external_session_id"] = ext_id
                            if meta_path.is_file():
                                _atomic_write_json(meta_path, meta)
                rc = proc.wait()
                logf.write(f"[{now_iso()}] EXIT: {rc}\n")
                logf.flush()

            if is_boot and rc == 0:
                meta["boot_done"] = True
            if ext_id:
                meta["external_session_id"] = ext_id
            meta["active_turn_item"] = None
            meta["last_completed_item"] = item_path.name
            meta["last_exit_code"] = rc
            meta["last_finished_at"] = now_iso()
            if meta_path.is_file():
                _atomic_write_json(meta_path, meta)
            item_path.unlink(missing_ok=True)
    finally:
        if lock_acquired:
            pid_path.unlink(missing_ok=True)
            if fcntl is not None:
                try:
                    fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        lock_fd.close()
    return 0


def _read_turns_log_tail(worker_dir: Path, max_lines: int = 8, max_chars: int = 800) -> List[str]:
    """Read up to max_lines trailing non-empty lines from worker_dir/turns.log (bounded)."""
    log_path = worker_dir / "turns.log"
    if not log_path.is_file() or max_lines <= 0 or max_chars <= 0:
        return []
    try:
        size = log_path.stat().st_size
        read_window = max(max_chars * 4, 8192)
        with open(log_path, "rb") as fh:
            if size > read_window:
                fh.seek(size - read_window)
                raw = fh.read()
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
            else:
                raw = fh.read()
        text = raw.decode("utf-8", errors="replace")
    except OSError:
        return []
    non_empty = [line.rstrip() for line in text.splitlines() if line.strip()]
    tail = non_empty[-max_lines:]
    if not tail:
        return []
    selected: List[str] = []
    used = 0
    for line in reversed(tail):
        remaining = max_chars - used
        if remaining <= 0:
            break
        if len(line) > remaining:
            if not selected:
                selected.append(line[-remaining:])
            break
        selected.append(line)
        used += len(line)
    selected.reverse()
    return selected


def spawn_turn_worker_process(worker_dir: Path) -> None:
    """Spawn a detached `core.py _drain-turn` worker process for worker_dir."""
    proc = subprocess.Popen(
        [sys.executable, str(CORE_DIR / "core.py"), "_drain-turn", str(worker_dir)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    # Intentionally detached background worker; suppress Popen.__del__ ResourceWarning.
    proc.returncode = 0


def enqueue_doorbell_outbox(
    runtime_dir: Path,
    target_id: str,
    message: str,
    sender: str = "",
    repo_root: Optional[Path] = None,
) -> Path:
    """Queue a cross-harness doorbell for host delivery from sandboxed roles."""
    outbox_dir = runtime_dir.resolve() / TURN_WORKERS_DIRNAME / DOORBELL_OUTBOX_DIRNAME
    outbox_dir.mkdir(parents=True, exist_ok=True)
    item_path = outbox_dir / f"{time.time_ns():020d}-{os.urandom(3).hex()}.json"
    _atomic_write_json(
        item_path,
        {
            "created_at": now_iso(),
            "message": message,
            "repo_root": str(repo_root.resolve()) if repo_root else "",
            "sender": sender,
            "target_id": target_id,
        },
    )
    return item_path


def drain_doorbell_outbox(runtime_dir: Path) -> int:
    """Deliver queued cross-harness doorbells from the unsandboxed host watcher."""
    resolved_rt = runtime_dir.resolve()
    outbox_dir = resolved_rt / TURN_WORKERS_DIRNAME / DOORBELL_OUTBOX_DIRNAME
    if not outbox_dir.is_dir():
        return 0
    items = sorted(p for p in outbox_dir.glob("*.json") if p.is_file())
    if not items:
        return 0
    default_root = resolved_rt.parents[2] if len(resolved_rt.parents) >= 3 else CORE_DIR.parents[1]
    log_path = outbox_dir / "outbox.log"
    processed = 0
    for item_path in items:
        try:
            payload = json.loads(item_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            item_path.unlink(missing_ok=True)
            continue
        item_path.unlink(missing_ok=True)
        if not isinstance(payload, dict):
            continue
        target_id = str(payload.get("target_id") or "").strip()
        message = str(payload.get("message") or "")
        sender = str(payload.get("sender") or "").strip()
        repo_root_str = str(payload.get("repo_root") or "").strip()
        if not target_id or not message.strip():
            continue
        repo_root = Path(repo_root_str) if repo_root_str else default_root
        cmd = [
            sys.executable,
            str(CORE_DIR / "core.py"),
            "--root",
            str(repo_root),
            "doorbell",
            target_id,
            message,
        ]
        if sender:
            cmd.extend(["--from", sender])
        env = {k: v for k, v in os.environ.items() if k != "CODEX_SANDBOX"}
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=60,
                env=env,
            )
            err_detail = (res.stderr or res.stdout or "").strip().splitlines()
            summary = err_detail[-1] if err_detail else ""
            status_line = f"[{now_iso()}] OUTBOX {item_path.name} -> {target_id} rc={res.returncode} {summary}\n"
        except (OSError, subprocess.TimeoutExpired) as exc:
            status_line = f"[{now_iso()}] OUTBOX {item_path.name} -> {target_id} error={exc}\n"
        try:
            with open(log_path, "a", encoding="utf-8") as logf:
                logf.write(status_line)
        except OSError:
            pass
        processed += 1
    return processed


def watch_turn_queues(runtime_dir: Path, poll_interval: float = 0.5) -> int:
    """Unsandboxed host-side dispatcher for turn_workers/*/queue/*.json.

    When a role inside an OS-sandboxed harness (e.g. Codex Landlock/Seatbelt) calls
    `core.py doorbell`, it can write queue files under <runtime_dir>/turn_workers/,
    but its child processes may be reaped or network-isolated by the sandbox.
    This single per-HQ watcher (launched by Prime during spawn-team) dispatches
    `_drain-turn` from the unsandboxed host environment and exits automatically
    once no active turn_workers/*/meta.json remain.
    """
    runtime_dir = runtime_dir.resolve()
    workers_root = runtime_dir / TURN_WORKERS_DIRNAME
    workers_root.mkdir(parents=True, exist_ok=True)
    lock_path = workers_root / ".watcher.lock"
    pid_path = workers_root / ".watcher.pid"

    lock_fd = open(lock_path, "a+", encoding="utf-8")
    lock_acquired = False
    try:
        if fcntl is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
        lock_acquired = True
        pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")
        empty_ticks = 0
        while True:
            drain_doorbell_outbox(runtime_dir)
            if not workers_root.is_dir():
                break
            worker_dirs = [p for p in workers_root.iterdir() if p.is_dir() and (p / "meta.json").is_file()]
            if not worker_dirs:
                empty_ticks += 1
                if empty_ticks >= 4:
                    break
                time.sleep(poll_interval)
                continue
            empty_ticks = 0
            for wdir in worker_dirs:
                qdir = wdir / "queue"
                if qdir.is_dir() and any(qdir.glob("*.json")):
                    pid_file = wdir / "worker.pid"
                    running = False
                    if pid_file.is_file():
                        try:
                            running = _pid_is_alive(int(pid_file.read_text(encoding="utf-8").strip()))
                        except (OSError, ValueError):
                            running = False
                    if not running:
                        spawn_turn_worker_process(wdir)
            time.sleep(poll_interval)
    finally:
        if lock_acquired:
            pid_path.unlink(missing_ok=True)
            if fcntl is not None:
                try:
                    fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        lock_fd.close()
    return 0

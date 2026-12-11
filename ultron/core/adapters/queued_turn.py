"""Queued-turn harness adapters (Pi, DeepSeekHarness, Codex)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

from .. import turn_worker as _turn_worker
from ..constants import (
    CODEX_BIN_ENV,
    CODEX_NETWORK_ACCESS_ENV,
    CORE_DIR,
    DEFAULT_DOORBELL_POLL_INTERVAL,
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    DSH_BIN_ENV,
    DSH_HOME_ENV,
    HARNESS_ENV,
    HARNESS_TOOLS,
    PI_BIN_ENV,
    PRIME_ID,
    ROLE_CONTEXT_FILENAME,
    ROLE_ID_ENV,
    TURN_WORKERS_DIRNAME,
)
from ..turn_worker import (
    _atomic_write_json,
    _pid_is_alive,
    _read_turns_log_tail,
    _with_runtime_dir,
    spawn_turn_worker_process,
)
from ..utils import (
    detect_target_repo_guidelines,
    now_iso,
    resolve_codex_model,
    resolve_dsh_model,
    resolve_pi_model,
    session_name_for,
    without_role_context_import,
)
from .base import HarnessAdapter, _role_worktrees_from_specs

if TYPE_CHECKING:
    from ..engine import UltronCore

class QueuedTurnAdapter(HarnessAdapter):
    """Base adapter for CLI harnesses that use persistent on-disk sessions + one-shot headless turns.

    Powers Pi (`pi`), DeepSeekHarness (`dsh`), and OpenAI Codex CLI (`codex`).
    Each role gets an isolated worker directory under <runtime_dir>/turn_workers/<session_id>/
    drained sequentially by a detached `core.py _drain-turn` worker under an exclusive flock.
    """

    launches_from_cli = True
    bin_env: str = ""
    default_bin: str = ""
    needs_external_session_id: bool = False
    session_id_keys: Tuple[str, ...] = ()
    _pin_read_only_cwd_to_ultron: bool = False

    def core_cmd(self, core: "UltronCore") -> str:
        return f'python3 "{core.repo_root / "ultron" / "core" / "core.py"}"'

    def binary_path(self) -> str:
        override = os.environ.get(self.bin_env, "").strip()
        if override:
            return override
        found = shutil.which(self.default_bin)
        if not found:
            raise RuntimeError(
                f"'{self.default_bin}' binary not found on PATH. Install {self.name} or set {self.bin_env}."
            )
        return found

    def _runtime_dir(self, core: Optional["UltronCore"] = None) -> Path:
        if core is not None:
            return core.runtime_dir
        active_runtime = _turn_worker.get_active_runtime_dir()
        if active_runtime is not None:
            return active_runtime
        return Path(os.environ.get("ULTRON_RUNTIME_DIR") or (CORE_DIR / ".runtime")).resolve()

    def _worker_dir(self, sid: str, core: Optional["UltronCore"] = None) -> Path:
        return self._runtime_dir(core) / TURN_WORKERS_DIRNAME / sid

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        return "session ID bound by activate-team (turn-based queue)"

    def doorbell_call(self) -> str:
        return (
            f"run `python3 <ultron_root>/ultron/core/core.py doorbell <target_agent_id> "
            f'"Doorbell: Posted on Thread <thread_id> (\'Title\')..." --from <your_agent_id>`'
        )

    def doorbell_call_for(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        return (
            f"run `{self.core_cmd(core)} doorbell <target_agent_id> "
            f'"Doorbell: Posted on Thread <thread_id> (\'Title\')..." --from {ctx["agent_id"]}`'
        )

    def effective_cwd(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        """Compute shell cwd for this role, pinning sandboxed read-only roles to ULTRON HQ when auditing an external repo."""
        repo_abs = ctx["target_repo_abs"]
        ultron_root = str(core.repo_root)
        if self._pin_read_only_cwd_to_ultron and ctx["read_only"] and repo_abs and repo_abs != ultron_root:
            return ultron_root
        return repo_abs or ultron_root

    def _resolve_cwd_and_add_dirs(
        self, core: "UltronCore", ctx: Mapping[str, Any]
    ) -> Tuple[str, List[str]]:
        """Resolve effective cwd and writable --add-dir paths for sandboxed CLI adapters."""
        repo_abs = ctx["target_repo_abs"]
        ultron_root = str(core.repo_root)
        effective_cwd = self.effective_cwd(core, ctx)
        if ctx["read_only"] and repo_abs and repo_abs != ultron_root:
            return effective_cwd, []
        add_dirs = [ultron_root] if (repo_abs and repo_abs != ultron_root) else []
        wt_repo = ctx.get("worktree_repo")
        wt_gcd = ctx.get("worktree_git_common_dir")
        if (
            wt_repo
            and wt_gcd
            and str(Path(wt_repo).resolve()) != str(core.repo_root.resolve())
            and wt_gcd not in add_dirs
        ):
            add_dirs.append(str(wt_gcd))
        return effective_cwd, add_dirs

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        role_dir = ctx["role_dir"].resolve()
        return str(role_dir), str(role_dir / "workspace"), self.effective_cwd(core, ctx)

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        repo, repo_abs = ctx["target_repo"], ctx["target_repo_abs"]
        if not repo_abs:
            return f"Local ULTRON Repository (`{core.repo_root}` — product code and board share the same repository)."
        _, guidelines_note = detect_target_repo_guidelines(repo_abs)
        guidelines_block = f"\n{guidelines_note}" if guidelines_note else ""
        eff_cwd = self.effective_cwd(core, ctx)
        display_label = f"`{repo_abs}` (configured as `{repo}`)" if repo else f"`{repo_abs}`"
        if ctx["read_only"] and eff_cwd != repo_abs:
            return (
                f"{display_label}\n"
                f"  - **Dual-Directory Read-Only Rule:** Your shell starts in ULTRON HQ (`{core.repo_root}`) "
                f"so `{self.core_cmd(core)}` board writes stay writable while OS-level sandboxing keeps "
                f"`{repo_abs}` read-only.\n"
                f"  - Inspect files or run non-mutating checks against `{repo_abs}` using paths under "
                f'`{repo_abs}` or `cd "{repo_abs}" && <read-only check>`; never modify repository files.'
                f"{guidelines_block}"
                f"{self.worktree_notice(ctx)}"
            )
        return (
            f"{display_label} — your working directory (`cwd`) for code edits, builds, and tests. "
            f"ULTRON HQ (`{core.repo_root}`) holds the Hive registry and message board; "
            f"always invoke `{self.core_cmd(core)}` for board operations."
            f"{guidelines_block}"
            f"{self.worktree_notice(ctx)}"
        )

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        return (
            f"\n---\n\n## Inherited Team & Ancestor Charters\n{ctx['inherited_charters']}\n\n---\n\n"
            f"## Role Charter (`{ctx['role']['role_path']}/AGENTS.md`)\n{without_role_context_import(ctx['role_charter'])}"
        )

    def _validate_spec_model(self, sp: Mapping[str, Any]) -> None:
        raise NotImplementedError

    def _prepare_worker_config(
        self, core: "UltronCore", sp: Mapping[str, Any], worker_dir: Path, sid: str
    ) -> Dict[str, Any]:
        raise NotImplementedError

    def _model_display(self, sp: Mapping[str, Any]) -> str:
        return str(sp.get("resolved_model_display") or sp.get("model") or "inherit")

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        self.binary_path()
        for sp in specs:
            self._validate_spec_model(sp)

    @staticmethod
    def _enqueue_prompt(worker_dir: Path, prompt: str) -> Path:
        queue_dir = worker_dir / "queue"
        queue_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{time.time_ns():020d}-{os.urandom(3).hex()}.json"
        dest = queue_dir / fname
        _atomic_write_json(dest, {"prompt": prompt, "queued_at": now_iso()})
        return dest

    @staticmethod
    def _spawn_worker(worker_dir: Path) -> None:
        spawn_turn_worker_process(worker_dir)

    @staticmethod
    def _ensure_queue_watcher(runtime_dir: Path) -> None:
        proc = subprocess.Popen(
            [sys.executable, str(CORE_DIR / "core.py"), "_watch-queues", str(runtime_dir)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        proc.returncode = 0

    def _stop_worker(self, sid: str, core: Optional["UltronCore"] = None) -> Optional[str]:
        worker_dir = self._worker_dir(sid, core)
        if not worker_dir.exists():
            return None
        queue_dir = worker_dir / "queue"
        if queue_dir.is_dir():
            for qf in queue_dir.glob("*.json"):
                qf.unlink(missing_ok=True)
        pid_path = worker_dir / "worker.pid"
        if pid_path.is_file():
            try:
                pid = int(pid_path.read_text(encoding="utf-8").strip())
                if _pid_is_alive(pid):
                    try:
                        os.killpg(pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        os.kill(pid, signal.SIGTERM)
            except (OSError, ValueError):
                pass
        shutil.rmtree(worker_dir, ignore_errors=True)
        return None

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        self.preflight_spawn(team, specs)
        addresses: Dict[str, str] = {}
        session_ids: Dict[str, str] = {}
        summaries: List[Dict[str, Any]] = []
        try:
            for sp in specs:
                role_context_path = Path(sp["role_context_path"])
                role_context_path.parent.mkdir(parents=True, exist_ok=True)
                role_context_path.write_text(sp["role_context"], encoding="utf-8")

                sid = f"{self.name}-{sp['team_slug']}-{sp['role']}-{os.urandom(4).hex()}"
                worker_dir = self._worker_dir(sid, core)
                worker_dir.mkdir(parents=True, exist_ok=True)
                meta = self._prepare_worker_config(core, sp, worker_dir, sid)
                _atomic_write_json(worker_dir / "meta.json", meta)
                self._enqueue_prompt(worker_dir, sp["initial_prompt"])
                self._spawn_worker(worker_dir)

                addresses[sp["role"]] = sid
                session_ids[sp["role"]] = sid
                summaries.append({
                    "agent_id": sp["agent_id"],
                    "role": sp["role"],
                    "harness": self.name,
                    "session_name": f"ultron--{sp['team_slug']}--{sp['role']}",
                    "session_id": sid,
                    "model": self._model_display(sp),
                })
            self._ensure_queue_watcher(core.runtime_dir)
        except Exception:
            self.rollback_roles(session_ids)
            raise
        return addresses, session_ids, summaries

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        addresses, session_ids, summaries = self.launch_roles(core, team, specs)
        core.activate_team(
            team["slug"],
            addresses,
            harness=self.name,
            session_ids=session_ids,
            role_worktrees=_role_worktrees_from_specs(specs),
        )
        return {
            "harness": self.name,
            "team_slug": team["slug"],
            "status": "active",
            "sessions": summaries,
            "next_steps": [],
        }

    def rollback_roles(self, session_ids: Mapping[str, str]) -> Dict[str, str]:
        return {role: err for role, sid in session_ids.items() if (err := self._stop_worker(sid))}

    def stop_roles(
        self, agents_to_kill: List[Mapping[str, Any]], sessions: Mapping[str, Any]
    ) -> Tuple[Dict[str, str], List[str]]:
        stop_failures: Dict[str, str] = {}
        missing_session_ids: List[str] = []
        for agent in agents_to_kill:
            aid = agent["agent_id"]
            entry = sessions["agents"].get(aid, {})
            sid = str(entry.get("session_id") or entry.get("conversation_id") or "")
            if not sid:
                missing_session_ids.append(aid)
                continue
            err = self._stop_worker(sid)
            if err:
                stop_failures[aid] = err
        return stop_failures, missing_session_ids

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        with _with_runtime_dir(core.runtime_dir):
            stop_failures, missing_session_ids = self.stop_roles(plan["agents_to_kill"], sessions)
        if not stop_failures:
            core.disable_team(plan["team_slug"], cascade=cascade)
        return {
            **plan,
            "harness": self.name,
            "status": "disabled" if not stop_failures else "partial_stop",
            "stop_failures": stop_failures,
            "missing_session_ids": missing_session_ids,
            "next_steps": [],
        }

    def _inspect_worker(self, sid: str) -> Dict[str, Any]:
        worker_dir = self._worker_dir(sid)
        meta_path = worker_dir / "meta.json"
        queue_dir = worker_dir / "queue"
        try:
            queue_items = [p.name for p in queue_dir.glob("*.json") if p.is_file()] if queue_dir.is_dir() else []
        except OSError:
            queue_items = []
        queue_depth = len(queue_items)
        pid_path = worker_dir / "worker.pid"
        working = False
        if pid_path.is_file():
            try:
                pid = int(pid_path.read_text(encoding="utf-8").strip())
                working = _pid_is_alive(pid)
            except (OSError, ValueError):
                working = False
        if not meta_path.is_file():
            return {
                "worker_dir": worker_dir,
                "meta_missing": True,
                "meta_error": None,
                "last_exit_code": None,
                "last_finished_at": None,
                "active_turn_item": None,
                "last_completed_item": None,
                "queue_depth": queue_depth,
                "pending_depth": queue_depth,
                "working": working,
            }
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError("meta.json root is not a JSON object")
        except (OSError, ValueError) as exc:
            return {
                "worker_dir": worker_dir,
                "meta_missing": False,
                "meta_error": str(exc),
                "last_exit_code": None,
                "last_finished_at": None,
                "active_turn_item": None,
                "last_completed_item": None,
                "queue_depth": queue_depth,
                "pending_depth": queue_depth,
                "working": working,
            }
        active_item = meta.get("active_turn_item")
        pending_depth = (
            queue_depth - 1
            if (working and isinstance(active_item, str) and active_item and active_item in queue_items)
            else queue_depth
        )
        return {
            "worker_dir": worker_dir,
            "meta_missing": False,
            "meta_error": None,
            "last_exit_code": meta.get("last_exit_code"),
            "last_finished_at": meta.get("last_finished_at"),
            "active_turn_item": active_item,
            "last_completed_item": meta.get("last_completed_item"),
            "queue_depth": queue_depth,
            "pending_depth": pending_depth,
            "working": working,
        }

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        results: Dict[str, Dict[str, str]] = {}
        for aid, entry in sorted(agents.items()):
            sid = str(entry.get("session_id") or entry.get("conversation_id") or "")
            if not sid:
                results[aid] = {"state": "unknown", "detail": "no session id recorded"}
                continue
            info = self._inspect_worker(sid)
            if info["meta_missing"]:
                results[aid] = {"state": "gone", "detail": f"turn worker state not found for {sid}"}
                continue
            if info["meta_error"] is not None:
                results[aid] = {"state": "errored", "detail": f"corrupt meta.json: {info['meta_error']}"}
                continue
            working = info["working"]
            queue_depth = info["queue_depth"]
            pending_depth = info["pending_depth"]
            last_exit_code = info["last_exit_code"]
            last_finished_at = info["last_finished_at"]
            if working:
                detail = f"working (queued={pending_depth})" if pending_depth > 0 else "working"
                results[aid] = {"state": "alive", "detail": detail}
            elif last_exit_code is not None and last_exit_code != 0:
                parts = [f"last_exit_code={last_exit_code}", f"queued={queue_depth}"]
                if last_finished_at:
                    parts.append(f"last_finished_at={last_finished_at}")
                results[aid] = {"state": "errored", "detail": ", ".join(parts)}
            else:
                detail = f"idle (turn-based), queued={queue_depth}" if queue_depth > 0 else "idle (turn-based)"
                results[aid] = {"state": "alive", "detail": detail}
        return {"harness": self.name, "agents": results, "next_steps": []}

    def shell_doorbell(self, address: str, text: str) -> Dict[str, str]:
        worker_dir = self._worker_dir(address)
        if not (worker_dir / "meta.json").is_file():
            raise RuntimeError(
                f"{self.name} session '{address}' not found in '{worker_dir.parent}'. "
                f"The role may have been stopped."
            )
        dest = self._enqueue_prompt(worker_dir, text)
        if not os.environ.get("CODEX_SANDBOX"):
            self._spawn_worker(worker_dir)
        return {"queue_item": dest.name}

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        info = self._inspect_worker(address)
        return {
            "last_finished_at": info["last_finished_at"],
            "last_completed_item": info["last_completed_item"],
        }

    def verify_doorbell(
        self,
        address: str,
        baseline: Mapping[str, Any],
        delivery: Optional[Mapping[str, Any]] = None,
        session_id: str = "",
        timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        deadline = started + timeout
        queue_item = str((delivery or {}).get("queue_item") or "")
        worker_dir = self._worker_dir(address)
        item_path = (worker_dir / "queue" / queue_item) if queue_item else None
        last_info: Dict[str, Any] = {}

        while True:
            info = self._inspect_worker(address)
            last_info = info
            if info["meta_missing"]:
                return self._verify_result("errored", f"turn worker state not found for {address}", started, timeout)
            if info["meta_error"] is not None:
                return self._verify_result("errored", f"corrupt meta.json: {info['meta_error']}", started, timeout)

            if queue_item and item_path is not None:
                if info["last_completed_item"] == queue_item or not item_path.exists():
                    rc = info["last_exit_code"]
                    if rc is not None and rc != 0:
                        return self._verify_result("errored", f"turn exited with code {rc}", started, timeout)
                    return self._verify_result("verified", "turn completed cleanly (exit 0)", started, timeout)
            else:
                if info["last_finished_at"] != baseline.get("last_finished_at"):
                    rc = info["last_exit_code"]
                    if rc is not None and rc != 0:
                        return self._verify_result("errored", f"turn exited with code {rc}", started, timeout)
                    return self._verify_result("verified", "turn completed cleanly", started, timeout)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))

        if last_info.get("working"):
            if (not queue_item) or last_info.get("active_turn_item") == queue_item:
                return self._verify_result(
                    "verified",
                    f"worker actively executing queued turn ({queue_item or 'active'})",
                    started,
                    timeout,
                )
            prior = last_info.get("active_turn_item") or "active"
            return self._verify_result(
                "queued_busy",
                f"worker pid alive on prior turn ({prior}); doorbell queued ({queue_item})",
                started,
                timeout,
            )
        return self._verify_result(
            "stalled",
            f"queued turn '{queue_item or address}' unclaimed after {timeout:.1f}s (worker inactive)",
            started,
            timeout,
        )


class PiAdapter(QueuedTurnAdapter):
    """Adapter for Pi coding agent (`pi.dev`, `@earendil-works/pi-coding-agent`)."""

    name = "pi"
    tools = HARNESS_TOOLS["pi"]
    bin_env = PI_BIN_ENV
    default_bin = "pi"
    needs_external_session_id = False

    def _validate_spec_model(self, sp: Mapping[str, Any]) -> None:
        resolve_pi_model(sp["model"])

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team = ctx["role"], ctx["team"]
        role_dir = ctx["role_dir"].resolve()
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)
        tools_allowlist = "read,bash,grep,find,ls" if ctx["read_only"] else ""
        resolved_display = r["model"]
        try:
            resolved = resolve_pi_model(r["model"])
            resolved_display = resolved or "inherit"
        except ValueError:
            pass
        boot_prompt = (
            f"You are online as `{ctx['agent_id']}` ({r['title']}) on team `{ctx['team_slug']}`.\n"
            f"Your full role charter and ULTRON operating rules are appended to your system prompt "
            f"(and saved at `{role_context_path}`).\n"
            f"Run your Wakeup Check (`{self.core_cmd(core)} directory {ctx['agent_id']}`), then end your turn without polling and await doorbelled tasks on the board."
            + (f"\n\nMISSION BRIEF:\n{ctx.get('mission_brief')}" if ctx.get("mission_brief") else "")
        )
        return {
            "agent_id": ctx["agent_id"],
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": ctx["target_repo_abs"],
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "model": r["model"],
            "resolved_model_display": resolved_display,
            "workspace_mode": team["workspace_mode"],
            "tools_allowlist": tools_allowlist,
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }

    def _prepare_worker_config(
        self, core: "UltronCore", sp: Mapping[str, Any], worker_dir: Path, sid: str
    ) -> Dict[str, Any]:
        pi_bin = self.binary_path()
        resolved_model = resolve_pi_model(sp["model"])
        pi_sessions_dir = worker_dir / "pi_sessions"
        pi_sessions_dir.mkdir(parents=True, exist_ok=True)

        common_flags = [
            "--session-dir", str(pi_sessions_dir),
            "--mode", "json",
            "--append-system-prompt", sp["role_context_path"],
        ]
        if resolved_model:
            common_flags += ["--model", resolved_model]
        if sp.get("tools_allowlist"):
            common_flags += ["--tools", sp["tools_allowlist"]]

        cwd = sp["target_repo_abs"] or str(core.repo_root)
        return {
            "harness": self.name,
            "agent_id": sp["agent_id"],
            "session_id": sid,
            "cwd": cwd,
            "boot_cmd": [pi_bin, *common_flags],
            "resume_cmd": [pi_bin, "--continue", *common_flags],
            "needs_external_session_id": False,
            "external_session_id": "",
            "session_id_keys": [],
            "boot_done": False,
            "env_overrides": {
                HARNESS_ENV: self.name,
                ROLE_ID_ENV: sp["agent_id"],
            },
        }


class DshAdapter(QueuedTurnAdapter):
    """Adapter for DeepSeek Harness (`dsh`, `@deepseek-ai/dsh` / `deepseek-harness-sdk`)."""

    name = "dsh"
    tools = HARNESS_TOOLS["dsh"]
    bin_env = DSH_BIN_ENV
    default_bin = "dsh"
    needs_external_session_id = True
    session_id_keys = ("sessionId", "session_id")
    _pin_read_only_cwd_to_ultron = True

    def _validate_spec_model(self, sp: Mapping[str, Any]) -> None:
        resolve_dsh_model(sp["model"])

    @staticmethod
    def _dsh_home() -> str:
        return (
            os.environ.get(DSH_HOME_ENV, "").strip()
            or os.environ.get("DSH_HOME", "").strip()
            or str((Path.home() / ".dsh").resolve())
        )

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team = ctx["role"], ctx["team"]
        role_dir = ctx["role_dir"].resolve()
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)
        resolved_display = r["model"]
        try:
            resolved = resolve_dsh_model(r["model"])
            if resolved is None:
                resolved_display = "inherit"
            else:
                prov, mid = resolved
                resolved_display = f"{prov}/{mid}" if prov else mid
        except ValueError:
            pass
        repo_abs = ctx["target_repo_abs"]
        effective_cwd, add_dirs = self._resolve_cwd_and_add_dirs(core, ctx)

        boot_prompt = (
            f"You are online as `{ctx['agent_id']}` ({r['title']}) on team `{ctx['team_slug']}`.\n"
            f"FIRST ACTION: Read `{role_context_path}` completely to load your charter, routing rules, and governance.\n"
            f"Then run your Wakeup Check (`{self.core_cmd(core)} directory {ctx['agent_id']}`), then end your turn without polling and await doorbelled tasks on the board."
            + (f"\n\nMISSION BRIEF:\n{ctx.get('mission_brief')}" if ctx.get("mission_brief") else "")
        )
        return {
            "agent_id": ctx["agent_id"],
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": repo_abs,
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "model": r["model"],
            "resolved_model_display": resolved_display,
            "workspace_mode": team["workspace_mode"],
            "cwd": effective_cwd,
            "add_dirs": add_dirs,
            "permission_mode": "workspace-write",
            "approval_policy": "never",
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }

    def _prepare_worker_config(
        self, core: "UltronCore", sp: Mapping[str, Any], worker_dir: Path, sid: str
    ) -> Dict[str, Any]:
        dsh_bin = self.binary_path()
        resolved = resolve_dsh_model(sp["model"])
        patch_args: List[str] = []
        if resolved is not None:
            provider_id, model_id = resolved
            effective_provider = provider_id or os.environ.get("ULTRON_DSH_PROVIDER", "").strip() or "deepseek-official"
            patch_path = worker_dir / "model.patch.yml"
            lines = [
                "- id: agent-default-model",
                "  config:",
                f"    provider: {effective_provider}",
                f"    model: {model_id}",
            ]
            patch_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            patch_args = ["--patch", str(patch_path)]

        add_dir_args: List[str] = []
        for d in sp.get("add_dirs") or []:
            add_dir_args += ["--add-dir", str(d)]

        base_tail = [
            "--permission-mode", sp.get("permission_mode", "workspace-write"),
            "--approval-policy", sp.get("approval_policy", "never"),
            *add_dir_args,
        ]
        boot_cmd = [dsh_bin, "--profile", "headless", *patch_args, "--json", *base_tail]
        resume_cmd = [
            dsh_bin, "--profile", "headless", *patch_args, "--json",
            "--session-id", "{{SESSION_ID}}", *base_tail,
        ]
        return {
            "harness": self.name,
            "agent_id": sp["agent_id"],
            "session_id": sid,
            "cwd": sp["cwd"],
            "boot_cmd": boot_cmd,
            "resume_cmd": resume_cmd,
            "needs_external_session_id": True,
            "external_session_id": "",
            "session_id_keys": list(self.session_id_keys),
            "boot_done": False,
            "env_overrides": {
                HARNESS_ENV: self.name,
                ROLE_ID_ENV: sp["agent_id"],
                "DSH_HOME": self._dsh_home(),
            },
        }


class CodexAdapter(QueuedTurnAdapter):
    """Adapter for OpenAI Codex CLI (`@openai/codex`, subscription or API key auth)."""

    name = "codex"
    tools = HARNESS_TOOLS["codex"]
    bin_env = CODEX_BIN_ENV
    default_bin = "codex"
    needs_external_session_id = True
    session_id_keys = ("thread_id", "session_id")
    _pin_read_only_cwd_to_ultron = True

    @staticmethod
    def _network_access_enabled() -> bool:
        """Return whether Codex workspace-write network access is enabled (default True)."""
        raw = os.environ.get(CODEX_NETWORK_ACCESS_ENV, "1").strip().lower()
        return raw not in ("0", "false", "no", "off")

    def _validate_spec_model(self, sp: Mapping[str, Any]) -> None:
        resolve_codex_model(sp["model"])

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team = ctx["role"], ctx["team"]
        role_dir = ctx["role_dir"].resolve()
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)
        resolved_display = r["model"]
        try:
            resolved = resolve_codex_model(r["model"])
            if resolved is None:
                resolved_display = "inherit"
            else:
                mid, eff = resolved
                resolved_display = f"{mid}:{eff}" if eff else mid
        except ValueError:
            pass
        repo_abs = ctx["target_repo_abs"]
        effective_cwd, add_dirs = self._resolve_cwd_and_add_dirs(core, ctx)
        net_enabled = self._network_access_enabled()

        boot_prompt = (
            f"You are online as `{ctx['agent_id']}` ({r['title']}) on team `{ctx['team_slug']}`.\n"
            f"FIRST ACTION: Read `{role_context_path}` completely to load your charter, routing rules, and governance.\n"
            f"Then run your Wakeup Check (`{self.core_cmd(core)} directory {ctx['agent_id']}`), then end your turn without polling and await doorbelled tasks on the board."
            + (f"\n\nMISSION BRIEF:\n{ctx.get('mission_brief')}" if ctx.get("mission_brief") else "")
        )
        return {
            "agent_id": ctx["agent_id"],
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": repo_abs,
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "model": r["model"],
            "resolved_model_display": resolved_display,
            "workspace_mode": team["workspace_mode"],
            "cwd": effective_cwd,
            "add_dirs": add_dirs,
            "sandbox_mode": "workspace-write",
            "network_access": net_enabled,
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }

    def _prepare_worker_config(
        self, core: "UltronCore", sp: Mapping[str, Any], worker_dir: Path, sid: str
    ) -> Dict[str, Any]:
        codex_bin = self.binary_path()
        resolved = resolve_codex_model(sp["model"])
        model_args: List[str] = []
        if resolved is not None:
            model_id, effort = resolved
            model_args += ["-m", model_id]
            if effort:
                model_args += ["-c", f'model_reasoning_effort="{effort}"']

        add_dir_args: List[str] = []
        for d in sp.get("add_dirs") or []:
            add_dir_args += ["--add-dir", str(d)]

        net_enabled = bool(sp.get("network_access", self._network_access_enabled()))
        sandbox_args: List[str] = ["-c", "sandbox_workspace_write.network_access=true"] if net_enabled else []

        common_flags = [
            codex_bin, "exec", "--json",
            "-C", sp["cwd"],
            "-s", sp.get("sandbox_mode", "workspace-write"),
            *add_dir_args,
            *model_args,
            *sandbox_args,
            "-c", 'approval_policy="never"',
            "--skip-git-repo-check",
        ]
        boot_cmd = list(common_flags)
        resume_cmd = [*common_flags, "resume", "{{SESSION_ID}}"]
        return {
            "harness": self.name,
            "agent_id": sp["agent_id"],
            "session_id": sid,
            "cwd": sp["cwd"],
            "boot_cmd": boot_cmd,
            "resume_cmd": resume_cmd,
            "network_access": net_enabled,
            "needs_external_session_id": True,
            "external_session_id": "",
            "session_id_keys": list(self.session_id_keys),
            "boot_done": False,
            "env_overrides": {
                HARNESS_ENV: self.name,
                ROLE_ID_ENV: sp["agent_id"],
            },
        }


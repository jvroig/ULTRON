"""Claude Code tmux harness adapter."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

from ..constants import (
    BG_SESSION_ID_RE,
    CLAUDE_BIN_ENV,
    CLAUDE_DOORBELL_MODEL,
    DEFAULT_DOORBELL_POLL_INTERVAL,
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    HARNESS_ENV,
    HARNESS_TOOLS,
    ROLE_CLAUDE_SETTINGS,
    ROLE_CONTEXT_FILENAME,
    ROLE_CONTEXT_IMPORT,
    ROLE_ID_ENV,
    SUPPRESSING_MEMORY_FILES,
)
from ..fs_io import atomic_write_json
from ..utils import detect_target_repo_guidelines, resolve_claude_model, session_name_for, without_role_context_import
from .base import HarnessAdapter, _role_worktrees_from_specs

if TYPE_CHECKING:
    from ..engine import UltronCore

class ClaudeCodeAdapter(HarnessAdapter):
    name = "claude-code"
    tools = HARNESS_TOOLS["claude-code"]
    cron_tool = "CronCreate"

    @staticmethod
    def check_auth_expiry(claude_bin: str) -> None:
        try:
            res = subprocess.run([claude_bin, "auth", "status"], capture_output=True, text=True, timeout=10)
            out = res.stdout.strip()
            if not out:
                return
            try:
                data = json.loads(out)
            except Exception:
                print(f"[ULTRON Warning] Could not parse 'claude auth status' output: {out[:100]}", file=sys.stderr)
                return
            if not data.get("loggedIn"):
                raise RuntimeError("Claude Code is not logged in. Renew with 'claude auth login' or use 'claude setup-token'.")
            expires_at_str = data.get("loginExpiresAt")
            if expires_at_str:
                from datetime import datetime, timezone
                try:
                    exp_dt = datetime.fromisoformat(expires_at_str.replace("Z", "+00:00"))
                    now_dt = datetime.now(timezone.utc)
                    remaining = (exp_dt - now_dt).total_seconds()
                    if remaining < 48 * 3600:
                        hours = max(0, int(remaining / 3600))
                        print(
                            f"[ULTRON Warning] Claude Code login expires soon ({hours}h remaining at {expires_at_str}). "
                            f"Renew with 'claude auth login' or use 'claude setup-token' for unattended hives.",
                            file=sys.stderr,
                        )
                except Exception:
                    pass
        except RuntimeError:
            raise
        except Exception:
            pass

    @staticmethod
    def claude_bin() -> str:
        return os.environ.get(CLAUDE_BIN_ENV, "claude")

    @staticmethod
    def refuse_suppressing_memory_files(role_dir: Path) -> None:
        for folder in [role_dir, *role_dir.parents]:
            for name in SUPPRESSING_MEMORY_FILES:
                if (folder / name).is_file():
                    raise ValueError(
                        f"'{folder / name}' exists above role folder '{role_dir}'. Claude Code then ignores "
                        f"every AGENTS.md in the chain, so the role would boot without its charters. Remove it."
                    )

    def stop_session(self, session_id: str) -> Optional[str]:
        res = subprocess.run([self.claude_bin(), "stop", session_id], capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            return (res.stderr or res.stdout).strip() or f"exit code {res.returncode}"
        return None

    launches_from_cli = True

    @staticmethod
    def launch_env() -> Dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_") and k != ROLE_ID_ENV}
        env[HARNESS_ENV] = "claude-code"
        return env

    def shell_doorbell(self, address: str, text: str) -> None:
        prompt = (
            f'Call the SendMessage tool once, with to="{address}" and message set to the text between '
            "the markers, copied byte for byte.\n<<<ULTRON_MSG\n"
            f"{text}\nULTRON_MSG>>>\n"
            'Then reply with exactly "sent", or the exact error text.'
        )
        env = {k: v for k, v in os.environ.items()
               if k not in ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
        res = subprocess.run(
            [self.claude_bin(), "-p", prompt, "--model", CLAUDE_DOORBELL_MODEL,
             "--dangerously-skip-permissions", "--tools", "SendMessage"],
            capture_output=True, text=True, timeout=180, env=env, cwd=tempfile.gettempdir(),
            stdin=subprocess.DEVNULL,
        )
        lines = res.stdout.strip().splitlines()
        if res.returncode != 0 or not lines or lines[-1].strip() != "sent":
            raise RuntimeError(
                f"Claude Code doorbell to '{address}' failed (exit {res.returncode}): "
                f"{(res.stdout + res.stderr).strip()}"
            )

    def live_sessions(self) -> List[Dict[str, Any]]:
        res = subprocess.run([self.claude_bin(), "agents", "--json"], capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError(f"'claude agents --json' failed: {(res.stderr or res.stdout).strip()}")
        return [s for s in json.loads(res.stdout) if s.get("pid")]

    def _find_session(self, address: str, session_id: str) -> Optional[Dict[str, Any]]:
        live = self.live_sessions()
        sid = str(session_id or "").strip()
        for s in live:
            if sid and (s.get("id") == sid or str(s.get("sessionId", "")).startswith(sid)):
                return s
            if address and s.get("name") == address:
                return s
        return None

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        try:
            match = self._find_session(address, session_id)
        except RuntimeError:
            return {"status": "", "snapshot_sig": None}
        if not match:
            return {"status": "", "snapshot_sig": None}
        return {
            "status": str(match.get("status", "")).strip().lower(),
            "snapshot_sig": json.dumps(match, sort_keys=True),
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
        last_status = str(baseline.get("status") or "")
        base_sig = baseline.get("snapshot_sig")
        while True:
            try:
                match = self._find_session(address, session_id)
            except RuntimeError as exc:
                return self._verify_result("errored", str(exc), started, timeout)
            if match is None:
                return self._verify_result(
                    "errored", f"claude session '{session_id or address}' is not running", started, timeout
                )
            st = str(match.get("status", "")).strip().lower()
            last_status = st
            if st in {"working", "busy", "running", "thinking", "active"} or (
                baseline.get("status") and st != baseline["status"] and st not in {"", "idle"}
            ):
                return self._verify_result("verified", f"claude session status={st}", started, timeout)
            if base_sig is not None and json.dumps(match, sort_keys=True) != base_sig:
                return self._verify_result("verified", "claude session state updated", started, timeout)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))
        return self._verify_result(
            "stalled",
            f"claude session '{session_id or address}' stayed '{last_status or 'idle'}' with no activity within {timeout:.1f}s",
            started,
            timeout,
        )

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        live = self.live_sessions()
        results: Dict[str, Dict[str, str]] = {}
        for aid, entry in agents.items():
            sid = str(entry.get("session_id", "")).strip()
            if not sid:
                results[aid] = {"state": "unknown", "detail": "no session id recorded"}
                continue
            match = next(
                (s for s in live if s.get("id") == sid or str(s.get("sessionId", "")).startswith(sid)), None
            )
            if match:
                results[aid] = {"state": "alive", "detail": str(match.get("status", ""))}
            else:
                results[aid] = {"state": "gone", "detail": f"session {sid} is not running"}
        return {"harness": self.name, "agents": results, "next_steps": []}

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        for sp in specs:
            role_dir = Path(sp["role_dir"])
            self.refuse_suppressing_memory_files(role_dir)
            charter = role_dir / "AGENTS.md"
            if not charter.is_file() or ROLE_CONTEXT_IMPORT not in charter.read_text(encoding="utf-8").splitlines():
                raise ValueError(
                    f"'{charter}' must contain the line '{ROLE_CONTEXT_IMPORT}' so the role loads its context."
                )
        self.check_auth_expiry(self.claude_bin())

    def _build_launch_cmd(self, sp: Mapping[str, Any]) -> List[str]:
        cmd = [
            self.claude_bin(), "--bg", sp["initial_prompt"], "-n", sp["session_name"],
            "--dangerously-skip-permissions",
        ]
        if sp["claude_model"]:
            cmd += ["--model", sp["claude_model"]]
        if sp.get("claude_effort"):
            cmd += ["--effort", sp["claude_effort"]]
        if sp["target_repo_abs"]:
            cmd.append(f"--add-dir={sp['target_repo_abs']}")
        return cmd

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        for sp in specs:
            role_dir = Path(sp["role_dir"])
            (role_dir / ROLE_CONTEXT_FILENAME).write_text(sp["role_context"], encoding="utf-8")
            atomic_write_json(
                role_dir / ".claude" / "settings.json",
                {**ROLE_CLAUDE_SETTINGS, "env": {ROLE_ID_ENV: sp["agent_id"], HARNESS_ENV: self.name}},
            )
        addresses = {sp["role"]: sp["session_name"] for sp in specs}
        launched: Dict[str, str] = {}
        for sp in specs:
            cmd = self._build_launch_cmd(sp)
            res = subprocess.run(
                cmd, cwd=sp["role_dir"], capture_output=True, text=True, timeout=120, env=self.launch_env()
            )
            match = BG_SESSION_ID_RE.search(res.stdout)
            if res.returncode != 0 or not match:
                cleanup_errors = self.rollback_roles(launched)
                raise RuntimeError(
                    f"Launching '{sp['agent_id']}' failed (exit {res.returncode}): "
                    f"{(res.stderr or res.stdout).strip()}. Stopped already-launched roles {sorted(launched)}"
                    + (f"; cleanup errors: {cleanup_errors}" if cleanup_errors else "")
                )
            launched[sp["role"]] = match.group(1)
        summaries = [
            {
                "agent_id": sp["agent_id"],
                "harness": self.name,
                "session_name": sp["session_name"],
                "session_id": launched[sp["role"]],
                "model": sp.get("model_tier") or sp["claude_model"] or "inherit",
            }
            for sp in specs
        ]
        return addresses, launched, summaries

    def rollback_roles(self, session_ids: Mapping[str, str]) -> Dict[str, str]:
        return {role: err for role, sid in session_ids.items() if (err := self.stop_session(sid))}

    def stop_roles(
        self, agents_to_kill: List[Mapping[str, Any]], sessions: Mapping[str, Any]
    ) -> Tuple[Dict[str, str], List[str]]:
        stop_failures: Dict[str, str] = {}
        missing_session_ids: List[str] = []
        for agent in agents_to_kill:
            aid = agent["agent_id"]
            sid = str(sessions.get("agents", {}).get(aid, {}).get("session_id", "")).strip()
            if not sid:
                missing_session_ids.append(aid)
                continue
            err = self.stop_session(sid)
            if err:
                stop_failures[aid] = err
        return stop_failures, missing_session_ids

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        self.preflight_spawn(team, specs)
        for sp in specs:
            role_dir = Path(sp["role_dir"])
            (role_dir / ROLE_CONTEXT_FILENAME).write_text(sp["role_context"], encoding="utf-8")
            atomic_write_json(
                role_dir / ".claude" / "settings.json",
                {**ROLE_CLAUDE_SETTINGS, "env": {ROLE_ID_ENV: sp["agent_id"], HARNESS_ENV: self.name}},
            )

        was_archived = bool(team.get("archived", False))
        addresses = {sp["role"]: sp["session_name"] for sp in specs}
        role_worktrees = _role_worktrees_from_specs(specs)
        core.activate_team(team["slug"], addresses, harness=self.name, role_worktrees=role_worktrees)
        launched: Dict[str, str] = {}
        for sp in specs:
            cmd = self._build_launch_cmd(sp)
            res = subprocess.run(
                cmd, cwd=sp["role_dir"], capture_output=True, text=True, timeout=120, env=self.launch_env()
            )
            match = BG_SESSION_ID_RE.search(res.stdout)
            if res.returncode != 0 or not match:
                cleanup_errors = self.rollback_roles(launched)
                core.disable_team(team["slug"], archive_ephemeral=was_archived)
                raise RuntimeError(
                    f"Launching '{sp['agent_id']}' failed (exit {res.returncode}): "
                    f"{(res.stderr or res.stdout).strip()}. Stopped already-launched roles {sorted(launched)}"
                    + (f"; stop failures: {cleanup_errors}" if cleanup_errors else ".")
                )
            launched[sp["role"]] = match.group(1)

        team_after = core.activate_team(
            team["slug"],
            addresses,
            session_ids=launched,
            harness=self.name,
            role_worktrees=role_worktrees,
        )
        return {
            "harness": self.name,
            "team_slug": team["slug"],
            "sessions": [
                {"agent_id": sp["agent_id"], "session_name": sp["session_name"],
                 "session_id": launched[sp["role"]],
                 "model": sp.get("model_tier") or sp["claude_model"] or "inherit"}
                for sp in specs
            ],
            "status": team_after["status"],
            "next_steps": [],
        }

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        stop_failures: Dict[str, str] = {}
        missing_session_ids: List[str] = []
        for agent in plan["agents_to_kill"]:
            sid = str(sessions["agents"].get(agent["agent_id"], {}).get("session_id", "")).strip()
            if not sid:
                missing_session_ids.append(agent["agent_id"])
                continue
            err = self.stop_session(sid)
            if err:
                stop_failures[agent["agent_id"]] = err
        result = core.disable_team(plan["team_slug"], cascade=cascade)
        result.update(
            harness=self.name,
            status="disabled",
            stop_failures=stop_failures,
            missing_session_ids=missing_session_ids,
            next_steps=[],
        )
        return result

    def core_cmd(self, core: "UltronCore") -> str:
        return f'python3 "{core.repo_root / "ultron" / "core" / "core.py"}"'

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        role_dir = ctx["role_dir"].resolve()
        return str(role_dir), str(role_dir / "workspace"), str(role_dir)

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        return f"`{session_name_for(ctx['agent_id'])}` (your session name)"

    def doorbell_call(self) -> str:
        return "call `SendMessage` with that address as `to`"

    def doorbell_call_for(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        if ctx.get("team_is_mixed"):
            return f'run `{self.core_cmd(core)} doorbell <target_agent_id> "Doorbell: Posted on Thread <thread_id> (\'Title\')..." --from <your_agent_id>` via `Bash`'
        return self.doorbell_call()

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        return "\nYour team, ancestor and role charters are already loaded from the `AGENTS.md` files in your folder chain."

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        repo, repo_abs = ctx["target_repo"], ctx["target_repo_abs"]
        if not (repo and repo_abs):
            return f"Local ULTRON Repository (`{core.repo_root}`)"
        t = self.tools
        _, guidelines_note = detect_target_repo_guidelines(repo_abs)
        return (
            f"`{repo_abs}` (configured as `{repo}`)\n"
            f"  - **Dual-Directory Execution Rule:** Your shell sessions start in your role folder (`{ctx['role_dir'].resolve()}`).\n"
            f"  - Run all project build, test, and Git commands inside the target repository: `cd \"{repo_abs}\" && <command>`.\n"
            f"  - Pass absolute paths under `{repo_abs}/...` to `{t['read']}`, `{t['edit']}`, `{t['write']}`, `{t['grep']}` and `{t['find']}`.\n"
            f"{guidelines_note}"
            f"{self.worktree_notice(ctx)}"
        )

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team, aid = ctx["role"], ctx["team"], ctx["agent_id"]
        role_dir = ctx["role_dir"]
        session_name = session_name_for(aid)
        role_context = self.render_role_context(core, ctx)
        boot_prompt = (
            f"Boot sequence for `{aid}` ({r['title']}): run the Wakeup Check "
            f"from your role context.\n"
        )
        if ctx["mission_brief"]:
            boot_prompt += f"Initial directive: {ctx['mission_brief']}\n"
        else:
            boot_prompt += "Then await doorbelled tasks on the board; end your turn without polling."
        resolved = resolve_claude_model(r["model"])
        claude_model, claude_effort = resolved if resolved else ("", "")
        return {
            "agent_id": aid,
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": ctx["target_repo_abs"],
            "role_dir": str(role_dir.resolve()),
            "session_name": session_name,
            "model_tier": r["model"],
            "claude_model": claude_model,
            "claude_effort": claude_effort or "",
            "workspace_mode": team["workspace_mode"],
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }


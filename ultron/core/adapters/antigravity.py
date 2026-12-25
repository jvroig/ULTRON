"""Antigravity IDE / agentapi harness adapter."""

from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

from ..constants import (
    AGENTAPI_BIN_ENV,
    ANTIGRAVITY_BRAIN_DIR_ENV,
    ANTIGRAVITY_DAEMON_DIR_ENV,
    DEFAULT_DOORBELL_POLL_INTERVAL,
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    DOORBELL_VERIFY_FAIL_STATES,
    HARNESS_TOOLS,
    ROLE_CONTEXT_FILENAME,
)
from ..utils import detect_target_repo_guidelines, resolve_antigravity_model, session_name_for, without_role_context_import
from .base import HarnessAdapter, _role_worktrees_from_specs

if TYPE_CHECKING:
    from ..engine import UltronCore

class AntigravityAdapter(HarnessAdapter):
    name = "antigravity"
    tools = HARNESS_TOOLS["antigravity"]
    cron_tool = "schedule"
    launches_from_cli = True

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        self.live_daemon_env()

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        env = {**os.environ, **self.live_daemon_env()}
        bin_path = self.agentapi_bin()
        for sp in specs:
            Path(sp["role_context_path"]).write_text(sp["role_context"], encoding="utf-8")

        addresses: Dict[str, str] = {}
        for sp in specs:
            cmd = [bin_path, "new-conversation", f"--title={sp['session_name']}"]
            if sp["antigravity_model"]:
                cmd.append(f"--model={sp['antigravity_model']}")
            cmd.append(sp["initial_prompt"])
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL,
            )
            if res.returncode != 0:
                raise RuntimeError(
                    f"agentapi new-conversation failed for '{sp['agent_id']}' (exit {res.returncode}): "
                    f"{(res.stderr or res.stdout).strip()}"
                )
            try:
                payload = json.loads(res.stdout)
                cid = str(payload["response"]["newConversation"]["conversationId"]).strip()
            except Exception as exc:
                raise RuntimeError(
                    f"agentapi new-conversation returned unexpected output for '{sp['agent_id']}': {res.stdout.strip()}"
                ) from exc
            if not cid:
                raise RuntimeError(f"agentapi new-conversation returned empty conversationId for '{sp['agent_id']}'.")
            addresses[sp["role"]] = cid

        summaries = [
            {
                "agent_id": sp["agent_id"],
                "harness": self.name,
                "session_name": sp["session_name"],
                "session_id": addresses[sp["role"]],
                "model": sp["antigravity_model"] or "inherit",
            }
            for sp in specs
        ]
        return addresses, dict(addresses), summaries

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        self.preflight_spawn(team, specs)
        addresses, session_ids, summaries = self.launch_roles(core, team, specs)
        core.activate_team(
            team["slug"],
            addresses,
            session_ids=session_ids,
            harness=self.name,
            role_worktrees=_role_worktrees_from_specs(specs),
        )
        return {
            "harness": self.name,
            "team_slug": team["slug"],
            "status": "active",
            "sessions": summaries,
            "next_steps": [],
        }

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        # agentapi has no kill/delete RPC; top-level conversations park idle at zero token cost.
        core.disable_team(plan["team_slug"], cascade=cascade)
        return {
            **plan,
            "harness": self.name,
            "status": "disabled",
            "stop_failures": {},
            "missing_session_ids": [],
            "next_steps": [],
        }

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        env = {**os.environ, **self.live_daemon_env()}
        bin_path = self.agentapi_bin()
        results: Dict[str, Dict[str, str]] = {}
        to_probe: List[Tuple[str, str]] = []
        for aid, entry in agents.items():
            cid = str(entry.get("conversation_id") or entry.get("session_id") or "").strip()
            if not cid:
                results[aid] = {"state": "unknown", "detail": "no conversation id recorded"}
            else:
                to_probe.append((aid, cid))

        def _probe_one(cid: str) -> Dict[str, str]:
            try:
                res = subprocess.run(
                    [bin_path, "get-conversation-metadata", cid],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    env=env,
                    stdin=subprocess.DEVNULL,
                )
            except subprocess.TimeoutExpired:
                return {"state": "errored", "detail": f"probe timed out for {cid} after 5s"}
            except Exception as exc:
                return {"state": "errored", "detail": f"probe error for {cid}: {exc}"}
            if res.returncode == 0:
                try:
                    data = json.loads(res.stdout)
                    if data.get("response", {}).get("conversationMetadata"):
                        return {"state": "alive", "detail": "conversation active"}
                except Exception:
                    pass
            detail = (res.stderr or res.stdout).strip() or f"exit {res.returncode}"
            return {"state": "gone", "detail": f"conversation {cid} not reachable ({detail[:120]})"}

        if to_probe:
            max_workers = min(16, max(1, len(to_probe)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {pool.submit(_probe_one, cid): aid for aid, cid in to_probe}
                for fut in concurrent.futures.as_completed(futures):
                    aid = futures[fut]
                    try:
                        results[aid] = fut.result()
                    except Exception as exc:
                        results[aid] = {"state": "errored", "detail": f"probe error: {exc}"}

        return {"harness": self.name, "agents": results, "next_steps": []}

    @staticmethod
    def agentapi_bin() -> str:
        explicit = os.environ.get(AGENTAPI_BIN_ENV, "").strip()
        if explicit:
            return explicit
        return shutil.which("agentapi") or str(Path.home() / ".gemini" / "antigravity" / "bin" / "agentapi")

    @staticmethod
    def live_daemon_env() -> Dict[str, str]:
        if os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"):
            return {}
        daemon_dir = Path(
            os.environ.get(ANTIGRAVITY_DAEMON_DIR_ENV, "").strip()
            or Path.home() / ".gemini" / "antigravity" / "daemon"
        )
        hubs = sorted(daemon_dir.glob("hub_*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for hub in hubs:
            try:
                meta = json.loads(hub.read_text(encoding="utf-8"))
                os.kill(int(meta["pid"]), 0)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            return {
                "ANTIGRAVITY_LS_ADDRESS": f"localhost:{meta['httpPort']}",
                "ANTIGRAVITY_CSRF_TOKEN": str(meta["csrfToken"]),
            }
        raise RuntimeError(f"No running Antigravity daemon found in '{daemon_dir}' (hub_*.json with a live pid).")

    @staticmethod
    def _transcript_stat(cid: str) -> Tuple[Optional[int], Optional[int]]:
        brain_root = Path(
            os.environ.get(ANTIGRAVITY_BRAIN_DIR_ENV, "").strip()
            or Path.home() / ".gemini" / "antigravity" / "brain"
        )
        tx = brain_root / cid / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            st = tx.stat()
            return st.st_size, st.st_mtime_ns
        except OSError:
            return None, None

    def _conversation_metadata(self, cid: str) -> Optional[Dict[str, Any]]:
        env = {**os.environ, **self.live_daemon_env()}
        res = subprocess.run(
            [self.agentapi_bin(), "get-conversation-metadata", cid],
            capture_output=True, text=True, timeout=30, env=env, stdin=subprocess.DEVNULL,
        )
        if res.returncode != 0:
            return None
        try:
            data = json.loads(res.stdout)
            meta = data.get("response", {}).get("conversationMetadata")
            return meta if isinstance(meta, dict) else None
        except Exception:
            return None

    def shell_doorbell(self, address: str, text: str) -> None:
        env = {**os.environ, **self.live_daemon_env()}
        res = subprocess.run(
            [self.agentapi_bin(), "send-message", address, text],
            capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL,
        )
        if res.returncode != 0:
            raise RuntimeError(f"agentapi send-message failed (exit {res.returncode}): {(res.stderr or res.stdout).strip()}")

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        cid = address or session_id
        meta = self._conversation_metadata(cid) if cid else None
        tx_size, tx_mtime_ns = self._transcript_stat(cid) if cid else (None, None)
        return {
            "meta_sig": json.dumps(meta, sort_keys=True) if meta is not None else None,
            "tx_size": tx_size,
            "tx_mtime_ns": tx_mtime_ns,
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
        cid = address or session_id
        started = time.monotonic()
        deadline = started + timeout
        base_tx_size = baseline.get("tx_size")
        base_tx_mtime = baseline.get("tx_mtime_ns")
        base_sig = baseline.get("meta_sig")
        while True:
            tx_size, tx_mtime_ns = self._transcript_stat(cid)
            if tx_size is not None and (
                base_tx_size is None or tx_size > base_tx_size or tx_mtime_ns != base_tx_mtime
            ):
                return self._verify_result("verified", "antigravity transcript updated", started, timeout)

            meta = self._conversation_metadata(cid)
            if meta is None:
                return self._verify_result(
                    "errored", f"conversation {cid} not reachable during verification", started, timeout
                )
            for key in ("status", "runState", "state"):
                raw_val = meta.get(key)
                if raw_val is not None:
                    lowered = str(raw_val).strip().lower()
                    if any(tok in lowered for tok in ("running", "active", "working", "in_progress")):
                        return self._verify_result(
                            "verified", f"antigravity conversation state={raw_val}", started, timeout
                        )
            if base_sig is not None and json.dumps(meta, sort_keys=True) != base_sig:
                return self._verify_result(
                    "verified", "antigravity conversation metadata updated", started, timeout
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))
        return self._verify_result(
            "stalled",
            f"no antigravity metadata or transcript activity observed within {timeout:.1f}s",
            started,
            timeout,
        )

    def core_cmd(self, core: "UltronCore") -> str:
        return "python3 ultron/core/core.py"

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        return ctx["role"]["role_path"], ctx["role_workspace_rel"], str(core.repo_root)

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        return "your Antigravity conversation UUID, bound by `spawn-team`"

    def doorbell_call(self) -> str:
        return (
            'call `send_message(Recipient="<conversation_uuid>", Message="Doorbell: Posted on Thread <thread_id> (\'Title\')...")` '
            'for Antigravity teammates (or run `python3 ultron/core/core.py doorbell <target_agent_id> "..." --from <your_agent_id>` '
            'for cross-harness targets)'
        )

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        return (
            f"\n---\n\n## Inherited Team & Ancestor Charters\n{ctx['inherited_charters']}\n\n---\n\n"
            f"## Role Charter (`{ctx['role']['role_path']}/AGENTS.md`)\n{without_role_context_import(ctx['role_charter'])}"
        )

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        ultron_root_str = str(core.repo_root)
        repo, repo_abs = ctx["target_repo"], ctx["target_repo_abs"]
        if not (repo and repo_abs):
            return f"Local ULTRON Repository (`{ultron_root_str}`)"
        _, guidelines_note = detect_target_repo_guidelines(repo_abs)
        return (
            f"`{repo_abs}` (configured as `{repo}`)\n"
            f"  - **Dual-Directory Execution Rule:** Your shell sessions (`run_command`) start in the ULTRON HQ root (`{ultron_root_str}`).\n"
            f"  - Run all `python3 ultron/core/core.py ...` board and doorbell commands directly from the default working directory.\n"
            f"  - Run all project build, test, and Git commands inside the target repository: `cd \"{repo_abs}\" && <command>`.\n"
            f"  - Pass absolute paths under `{repo_abs}/...` when calling `read_file`, `edit_file`, `write_file`, `grep_search`, or `find_by_name` on project files.\n"
            f"{guidelines_note}"
            f"{self.worktree_notice(ctx)}"
        )

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team, aid = ctx["role"], ctx["team"], ctx["agent_id"]
        clean_team, r_slug = ctx["team_slug"], r["role"]
        role_dir = ctx["role_dir"].resolve()
        repo_abs = ctx["target_repo_abs"]
        session_name = session_name_for(aid)
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)

        prompt_lines = [
            f"ULTRON role assignment: `{aid}` ({r['title']}, team `{clean_team}`).",
            f"1. IMMEDIATELY call `read_file` on `{role_context_path}` to load your full role charter, inherited charters, project context, and routing rules before doing anything else.",
            f"2. Run your Wakeup Check (`python3 ultron/core/core.py directory {aid}`, and inspect target repo guidelines if applicable).",
            "3. Hard governance rule: Only ULTRON PRIME spawns or stops agents — NEVER spawn subagents or swarm workers.",
        ]
        if repo_abs:
            prompt_lines.append(
                f"4. Target project repository: `{repo_abs}` (shell commands start in ULTRON HQ `{core.repo_root}`)."
            )
            step_num = 5
        else:
            step_num = 4
        if ctx["mission_brief"]:
            prompt_lines.append(f"{step_num}. Initial directive: {ctx['mission_brief']}")
        else:
            prompt_lines.append(
                f"{step_num}. Confirm readiness and end your turn without polling; await doorbelled tasks on the board."
            )
        initial_prompt = "\n".join(prompt_lines)

        resolved_model = resolve_antigravity_model(r["model"]) or ""
        return {
            "agent_id": aid,
            "team_slug": clean_team,
            "role": r_slug,
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": repo_abs,
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "session_name": session_name,
            "model": r["model"],
            "antigravity_model": resolved_model,
            "workspace_mode": team["workspace_mode"],
            "role_context": role_context,
            "initial_prompt": initial_prompt,
        }


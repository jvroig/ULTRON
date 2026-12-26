"""Abstract base class for ULTRON harness adapters."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

from ..constants import DEFAULT_DOORBELL_POLL_INTERVAL, DEFAULT_DOORBELL_VERIFY_TIMEOUT
from ..utils import render_template

if TYPE_CHECKING:
    from ..engine import UltronCore

class HarnessAdapter:
    name = ""
    tools: Mapping[str, str] = {}

    def core_cmd(self, core: "UltronCore") -> str:
        raise NotImplementedError

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        raise NotImplementedError

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        raise NotImplementedError

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        raise NotImplementedError

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        raise NotImplementedError

    launches_from_cli = False

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        raise NotImplementedError

    def shell_doorbell(self, address: str, text: str) -> Any:
        raise NotImplementedError

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        """Capture baseline activity markers immediately before delivering a doorbell."""
        return {}

    def verify_doorbell(
        self,
        address: str,
        baseline: Mapping[str, Any],
        delivery: Optional[Mapping[str, Any]] = None,
        session_id: str = "",
        timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        """Poll briefly after doorbell delivery to confirm pickup or surface stalls/errors."""
        return {
            "status": "unverifiable",
            "detail": f"adapter '{self.name}' does not implement post-doorbell verification",
            "elapsed_s": 0.0,
            "timeout_s": float(timeout),
        }

    @staticmethod
    def _verify_result(
        status: str, detail: str, started: float, timeout: float
    ) -> Dict[str, Any]:
        """Build a standardized post-doorbell verification verdict payload."""
        return {
            "status": status,
            "detail": detail,
            "elapsed_s": round(max(0.0, time.monotonic() - started), 3),
            "timeout_s": float(timeout),
        }

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        raise NotImplementedError

    cron_tool: str = ""

    def campaign_cron_instruction(self, ctx: Optional[Mapping[str, Any]] = None) -> str:
        """Render the Wakeup Check campaign heartbeat instruction for this harness."""
        if not self.cron_tool:
            return (
                'If `"campaign": "active"`, this harness has no in-session cron tool — '
                "your liveness is monitored externally by ULTRON PRIME's Safety Cron; "
                "end your turn cleanly without polling when done."
            )
        r_slug = str((ctx or {}).get("role", {}).get("role", "")).strip().lower()
        if r_slug == "lead":
            return (
                f'If `"campaign": "active"`, arm a `*/30 * * * *` team safety cron (tool: `{self.cron_tool}`) '
                f"to catch stalled teammates or dropped doorbells (re-arm if a new task arrives while "
                f"`Campaign: active`). Cancel your cron immediately when reporting final completion to your "
                f"superior; on every tick, check `directory` first and cancel immediately if `Status: disabled`, "
                f"`Campaign: off`, or all assigned team threads are resolved."
            )
        return (
            "Do **not** arm a recurring cron (you are reactive to doorbells; your Lead and PRIME monitor liveness; "
            "if any prior cron fires, cancel it immediately)."
        )

    def doorbell_call(self) -> str:
        raise NotImplementedError

    def doorbell_call_for(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        return self.doorbell_call()

    def doorbell_resolve_cmd(self, core: "UltronCore") -> str:
        return f"{self.core_cmd(core)} whois <target_agent_id> --id-only"

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        pass

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        raise NotImplementedError

    def rollback_roles(self, session_ids: Mapping[str, str]) -> Dict[str, str]:
        return {}

    def stop_roles(
        self, agents_to_kill: List[Mapping[str, Any]], sessions: Mapping[str, Any]
    ) -> Tuple[Dict[str, str], List[str]]:
        return {}, []

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        raise NotImplementedError

    def render_role_context(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        r, team = ctx["role"], ctx["team"]
        role_dir, workspace, shell_start = self.role_paths(core, ctx)
        return render_template(
            core._load_template("role_context.md.tmpl"),
            {
                "AGENT_ID": ctx["agent_id"],
                "DOORBELL_ADDRESS": self.doorbell_address(ctx),
                "TEAM_NAME": team["name"],
                "TEAM_SLUG": ctx["team_slug"],
                "LAYER": str(ctx["layer"]),
                "ROLE_SLUG": r["role"],
                "ROLE_TITLE": r["title"],
                "LINEAGE_DISPLAY": ctx["lineage_display"],
                "ROLE_DIR": role_dir,
                "ROLE_WORKSPACE": workspace,
                "SHELL_START_DIR": shell_start,
                "TARGET_REPO_SUMMARY": self.target_repo_summary(core, ctx),
                "CORE_CMD": self.core_cmd(core),
                "ROUTING_SUMMARY": self.routing_summary(core, ctx),
                "DOORBELL_RESOLVE_CMD": self.doorbell_resolve_cmd(core),
                "DOORBELL_CALL": self.doorbell_call_for(core, ctx),
                "TOOL_DOORBELL": self.tools["doorbell"],
                "CAMPAIGN_CRON_INSTRUCTION": self.campaign_cron_instruction(ctx),
                "PROJECT_CONTEXT_BLOCK": ctx.get("project_context_block", ""),
                "CHARTERS_BLOCK": self.charters_block(ctx),
            },
        )

    def read_only_note(self, core: "UltronCore") -> str:
        t = self.tools
        mut_tools = f"`{t['write']}`" if t["write"] == t["edit"] else f"`{t['write']}` or `{t['edit']}`"
        return (
            f"\n- **[READ-ONLY ROLE MODE]:** Do NOT call {mut_tools} on repository source code. "
            f"Use `{t['shell']}` strictly for `{self.core_cmd(core)}` board operations and non-mutating inspection/test commands."
        )

    def routing_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        return ctx["routing_summary"] + (self.read_only_note(core) if ctx["read_only"] else "")

    @staticmethod
    def worktree_notice(ctx: Mapping[str, Any]) -> str:
        wt_path = ctx.get("worktree_path")
        wt_branch = ctx.get("worktree_branch")
        if not wt_path:
            return ""
        if ctx.get("read_only"):
            return (
                f"\n  - **Isolated Team Git Worktree (`workspace_mode: branch`, read-only):** "
                f"Auditing the team's isolated Git worktree at `{wt_path}` on branch `{wt_branch}`. "
                f"Inspect files and run checks against this worktree; never modify it."
            )
        return (
            f"\n  - **Isolated Team Git Worktree (`workspace_mode: branch`):** "
            f"Working in the team's isolated Git worktree at `{wt_path}` on branch `{wt_branch}`. "
            f"All file edits, builds, tests, and commits belong in this worktree."
        )


def _role_worktrees_from_specs(specs: List[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for sp in specs:
        wt_path = str(sp.get("worktree_path") or "").strip()
        if wt_path:
            out[sp["role"]] = {
                "worktree_path": wt_path,
                "worktree_branch": str(sp.get("worktree_branch") or "").strip(),
                "worktree_repo": str(sp.get("worktree_repo") or "").strip(),
            }
    return out


"""OpenCode headless HTTP server harness adapter."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import time
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from ..constants import (
    DEFAULT_DOORBELL_POLL_INTERVAL,
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    DEFAULT_OPENCODE_URL,
    HARNESS_TOOLS,
    OPENCODE_SERVER_PASS_ENV,
    OPENCODE_SERVER_USER_ENV,
    OPENCODE_URL_ENV,
    ROLE_CONTEXT_FILENAME,
)
from ..utils import detect_target_repo_guidelines, resolve_opencode_model, session_name_for, without_role_context_import
from .base import HarnessAdapter, _role_worktrees_from_specs

if TYPE_CHECKING:
    from ..engine import UltronCore

class OpenCodeAdapter(HarnessAdapter):
    """Connect-only HTTP adapter for OpenCode headless server (`opencode serve`, OpenAPI 3.1)."""

    name = "opencode"
    tools = HARNESS_TOOLS["opencode"]
    launches_from_cli = True

    @staticmethod
    def server_url() -> str:
        return (os.environ.get(OPENCODE_URL_ENV, "") or DEFAULT_OPENCODE_URL).strip().rstrip("/")

    @staticmethod
    def _auth_header() -> Optional[str]:
        password = os.environ.get(OPENCODE_SERVER_PASS_ENV, "")
        if not password:
            return None
        username = os.environ.get(OPENCODE_SERVER_USER_ENV, "") or "opencode"
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"

    @classmethod
    def _request(
        cls,
        method: str,
        path: str,
        query: Optional[Mapping[str, str]] = None,
        body: Optional[Mapping[str, Any]] = None,
        timeout: int = 30,
    ) -> Tuple[int, Any]:
        base = cls.server_url()
        qs = f"?{urllib.parse.urlencode(query)}" if query else ""
        url = f"{base}{path}{qs}"
        headers: Dict[str, str] = {}
        auth = cls._auth_header()
        if auth:
            headers["Authorization"] = auth
        data: Optional[bytes] = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                parsed = json.loads(raw) if raw else None
                return resp.status, parsed
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"OpenCode server {method} {path} failed (HTTP {exc.code}): {err_body or exc.reason}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(
                f"OpenCode server not reachable at '{base}' ({exc}). "
                f"Start it with 'opencode serve --port 4096' (or Docker: "
                f"'docker run -d -p 127.0.0.1:4096:4096 -v <repo>:<repo> ghcr.io/anomalyco/opencode "
                f"serve --hostname 0.0.0.0 --port 4096'), or set {OPENCODE_URL_ENV}."
            ) from exc

    @classmethod
    def check_health(cls) -> Dict[str, Any]:
        _, data = cls._request("GET", "/global/health", timeout=5)
        if not isinstance(data, dict) or not data.get("healthy"):
            raise RuntimeError(f"OpenCode server at '{cls.server_url()}' reported unhealthy status: {data!r}")
        return data

    @staticmethod
    def _permission_ruleset(read_only: bool) -> List[Dict[str, str]]:
        rules: List[Dict[str, str]] = [
            {"permission": "*", "pattern": "*", "action": "allow"},
            {"permission": "external_directory", "pattern": "*", "action": "allow"},
            {"permission": "task", "pattern": "*", "action": "deny"},
            {"permission": "question", "pattern": "*", "action": "deny"},
        ]
        if read_only:
            rules.extend([
                {"permission": "edit", "pattern": "*", "action": "deny"},
                {"permission": "write", "pattern": "*", "action": "deny"},
                {"permission": "apply_patch", "pattern": "*", "action": "deny"},
            ])
        for cmd in (
            "spawn-team", "stop-team", "create-team", "remove-team",
            "add-role", "activate-team", "disable-team", "set-model",
        ):
            rules.append({"permission": "bash", "pattern": f"*core.py*{cmd}*", "action": "deny"})
        return rules

    def _delete_session(self, session_id: str, directory: str = "") -> Optional[str]:
        query = {"directory": directory} if directory else None
        try:
            self._request("POST", f"/session/{session_id}/abort", query=query, timeout=15)
        except RuntimeError:
            pass
        try:
            self._request("DELETE", f"/session/{session_id}", query=query, timeout=15)
            return None
        except RuntimeError as exc:
            if "HTTP 404" in str(exc):
                return None
            return str(exc)

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        for sp in specs:
            resolve_opencode_model(sp["model"])
        self.check_health()

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        resolved_models = {sp["role"]: resolve_opencode_model(sp["model"]) for sp in specs}
        for sp in specs:
            Path(sp["role_context_path"]).write_text(sp["role_context"], encoding="utf-8")

        created: List[Tuple[str, str, str]] = []  # (role, session_id, session_dir)
        try:
            for sp in specs:
                session_dir = sp.get("target_repo_abs") or sp["role_dir"]
                m = resolved_models[sp["role"]]
                create_body: Dict[str, Any] = {
                    "title": sp["session_name"],
                    "permission": sp["permission"],
                }
                if m is not None:
                    create_body["model"] = {"providerID": m["providerID"], "id": m["modelID"]}
                _, sess = self._request("POST", "/session", query={"directory": session_dir}, body=create_body)
                if not isinstance(sess, dict) or not sess.get("id"):
                    raise RuntimeError(f"OpenCode POST /session returned unexpected payload for '{sp['agent_id']}': {sess!r}")
                sid = str(sess["id"])
                created.append((sp["role"], sid, session_dir))

                prompt_body: Dict[str, Any] = {
                    "system": sp["role_context"],
                    "tools": sp["tools"],
                    "parts": [{"type": "text", "text": sp["initial_prompt"]}],
                }
                if m is not None:
                    prompt_body["model"] = m
                self._request(
                    "POST",
                    f"/session/{sid}/prompt_async",
                    query={"directory": session_dir},
                    body=prompt_body,
                )
        except Exception as exc:
            cleanup_errors = {
                role: err for role, sid, rdir in created if (err := self._delete_session(sid, rdir))
            }
            raise RuntimeError(
                f"Launching OpenCode team '{team['slug']}' failed: {exc}. "
                f"Cleaned up sessions {[r for r, _, _ in created]}"
                + (f"; cleanup errors: {cleanup_errors}" if cleanup_errors else "")
            ) from exc

        addresses = {role: sid for role, sid, _ in created}
        session_ids = {role: sid for role, sid, _ in created}
        summaries = [
            {
                "agent_id": sp["agent_id"],
                "harness": self.name,
                "session_name": sp["session_name"],
                "session_id": session_ids[sp["role"]],
                "model": (
                    f"{resolved_models[sp['role']]['providerID']}/{resolved_models[sp['role']]['modelID']}"
                    if resolved_models[sp["role"]]
                    else "inherit"
                ),
            }
            for sp in specs
        ]
        return addresses, session_ids, summaries

    def rollback_roles(self, session_ids: Mapping[str, str]) -> Dict[str, str]:
        return {role: err for role, sid in session_ids.items() if (err := self._delete_session(sid))}

    def stop_roles(
        self, agents_to_kill: List[Mapping[str, Any]], sessions: Mapping[str, Any]
    ) -> Tuple[Dict[str, str], List[str]]:
        self.check_health()
        stop_failures: Dict[str, str] = {}
        missing_session_ids: List[str] = []
        for agent in agents_to_kill:
            aid = agent["agent_id"]
            sid = str(sessions.get("agents", {}).get(aid, {}).get("session_id") or agent.get("conversation_id") or "").strip()
            if not sid:
                missing_session_ids.append(aid)
                continue
            directory = ""
            try:
                _, meta = self._request("GET", f"/session/{sid}", timeout=10)
                if isinstance(meta, dict):
                    directory = str(meta.get("directory") or "")
            except RuntimeError:
                pass
            err = self._delete_session(sid, directory=directory)
            if err:
                stop_failures[aid] = err
        return stop_failures, missing_session_ids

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

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        self.check_health()
        _, raw_sessions = self._request("GET", "/experimental/session", timeout=15)
        live_by_id: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_sessions, list):
            for s in raw_sessions:
                if isinstance(s, dict) and s.get("id"):
                    live_by_id[str(s["id"])] = s

        queried_sids = {
            str(entry.get("session_id") or entry.get("conversation_id") or "").strip()
            for entry in agents.values()
        }
        queried_sids.discard("")

        # Best-effort per-directory status lookup (idle / busy / retry)
        status_by_id: Dict[str, str] = {}
        dirs = sorted(
            {
                str(live_by_id[sid].get("directory") or "")
                for sid in queried_sids
                if sid in live_by_id and live_by_id[sid].get("directory")
            }
        )
        for d in dirs:
            try:
                _, st = self._request("GET", "/session/status", query={"directory": d}, timeout=10)
                if isinstance(st, dict):
                    for sid, val in st.items():
                        status_by_id[str(sid)] = str(val.get("type", val) if isinstance(val, dict) else val)
            except RuntimeError:
                pass

        results: Dict[str, Dict[str, str]] = {}
        for aid, entry in agents.items():
            sid = str(entry.get("session_id") or entry.get("conversation_id") or "").strip()
            if not sid:
                results[aid] = {"state": "unknown", "detail": "no session id recorded"}
            elif sid in live_by_id:
                results[aid] = {"state": "alive", "detail": status_by_id.get(sid, "idle")}
            else:
                results[aid] = {"state": "gone", "detail": f"session {sid} not found on {self.server_url()}"}
        return {"harness": self.name, "agents": results, "next_steps": []}

    def shell_doorbell(self, address: str, text: str) -> None:
        self.check_health()
        directory = ""
        try:
            _, meta = self._request("GET", f"/session/{address}", timeout=10)
            if isinstance(meta, dict):
                directory = str(meta.get("directory") or "")
        except RuntimeError:
            pass
        query = {"directory": directory} if directory else None
        self._request(
            "POST",
            f"/session/{address}/prompt_async",
            query=query,
            body={"parts": [{"type": "text", "text": text}]},
            timeout=30,
        )

    @staticmethod
    def _extract_session_updated(meta: Any) -> Any:
        if not isinstance(meta, dict):
            return None
        t = meta.get("time")
        if isinstance(t, dict) and t.get("updated") is not None:
            return t.get("updated")
        return meta.get("updated")

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        self.check_health()
        directory = ""
        updated = None
        message_count: Optional[int] = None
        try:
            _, meta = self._request("GET", f"/session/{address}", timeout=10)
            if isinstance(meta, dict):
                directory = str(meta.get("directory") or "")
                updated = self._extract_session_updated(meta)
        except RuntimeError:
            pass
        query = {"directory": directory} if directory else None
        try:
            _, msgs = self._request("GET", f"/session/{address}/message", query=query, timeout=10)
            if isinstance(msgs, list):
                message_count = len(msgs)
        except RuntimeError:
            pass
        return {"directory": directory, "updated": updated, "message_count": message_count}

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
        directory = str(baseline.get("directory") or "")
        base_updated = baseline.get("updated")
        base_count = baseline.get("message_count")
        query = {"directory": directory} if directory else None

        while True:
            try:
                _, st_map = self._request("GET", "/session/status", query=query, timeout=10)
            except RuntimeError as exc:
                return self._verify_result("errored", str(exc), started, timeout)
            if isinstance(st_map, dict) and address in st_map:
                raw_st = st_map[address]
                st = str(raw_st.get("type", raw_st) if isinstance(raw_st, dict) else raw_st).strip().lower()
                if st in {"busy", "running", "working"}:
                    return self._verify_result("verified", f"opencode session status={st}", started, timeout)
                if st in {"retry", "error", "failed"}:
                    return self._verify_result("errored", f"opencode session status={st}", started, timeout)

            try:
                _, meta = self._request("GET", f"/session/{address}", timeout=10)
                if base_updated is not None and self._extract_session_updated(meta) != base_updated:
                    return self._verify_result("verified", "opencode session updated timestamp advanced", started, timeout)
            except RuntimeError as exc:
                return self._verify_result("errored", str(exc), started, timeout)

            if base_count is not None:
                try:
                    _, msgs = self._request("GET", f"/session/{address}/message", query=query, timeout=10)
                    if isinstance(msgs, list) and len(msgs) > int(base_count):
                        return self._verify_result(
                            "verified", f"opencode session messages increased ({base_count} -> {len(msgs)})", started, timeout
                        )
                except RuntimeError as exc:
                    return self._verify_result("errored", str(exc), started, timeout)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))
        return self._verify_result(
            "stalled", f"opencode session stayed idle with no activity within {timeout:.1f}s", started, timeout
        )

    def core_cmd(self, core: "UltronCore") -> str:
        return f'python3 "{core.repo_root / "ultron" / "core" / "core.py"}"'

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        role_dir = ctx["role_dir"].resolve()
        return str(role_dir), str(role_dir / "workspace"), str(role_dir)

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        return "your OpenCode session ID (`ses_...`), bound by `spawn-team`"

    def doorbell_call(self) -> str:
        return 'run `core.py doorbell <target_agent_id> "Doorbell: Posted on Thread <thread_id> (\'Title\')..." --from <your_agent_id>` via `bash`'

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        return (
            f"\n---\n\n## Inherited Team & Ancestor Charters\n{ctx['inherited_charters']}\n\n---\n\n"
            f"## Role Charter (`{ctx['role']['role_path']}/AGENTS.md`)\n{without_role_context_import(ctx['role_charter'])}"
        )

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
        role_dir = ctx["role_dir"].resolve()
        session_name = session_name_for(aid)
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)
        boot_prompt = (
            f"Boot sequence for `{aid}` ({r['title']}): run the Wakeup Check "
            f"from your role context (`{role_context_path}`).\n"
        )
        if ctx["mission_brief"]:
            boot_prompt += f"Initial directive: {ctx['mission_brief']}\n"
        else:
            boot_prompt += "Then await doorbelled tasks on the board; end your turn without polling."
        tools_flags: Dict[str, bool] = {"task": False, "question": False}
        if ctx["read_only"]:
            tools_flags.update({"edit": False, "write": False, "apply_patch": False})
        return {
            "agent_id": aid,
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": ctx["target_repo_abs"],
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "session_name": session_name,
            "model": r["model"],
            "workspace_mode": team["workspace_mode"],
            "permission": self._permission_ruleset(ctx["read_only"]),
            "tools": tools_flags,
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }


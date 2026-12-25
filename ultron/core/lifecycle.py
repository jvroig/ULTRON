"""Spawn rendering, activation, team spawn/stop, liveness, doorbell, and teardown."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from .adapters import QueuedTurnAdapter, _role_worktrees_from_specs, harness_adapter, resolve_harness, resolve_harness_or_blank
from .constants import (
    DEFAULT_DOORBELL_POLL_INTERVAL,
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    PRIME_ID,
    ROLE_CONTEXT_FILENAME,
    VALID_WORKSPACES,
)
from .fs_io import atomic_write_json, atomic_write_text
from .turn_worker import _read_turns_log_tail, _with_runtime_dir, enqueue_doorbell_outbox
from .utils import (
    detect_target_repo_guidelines,
    normalize_agent_id,
    now_iso,
    render_template,
    swarm_name_for,
    validate_role_slug,
    validate_slug,
    without_role_context_import,
)


class LifecycleMixin:
    """Agent and team lifecycle orchestration methods for UltronCore."""

    def render_spawn(
        self,
        team_slug: str,
        role: Optional[str] = None,
        mission_brief: str = "",
        harness: Optional[str] = None,
        worktree_overrides: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        clean_team = validate_slug(team_slug, "team slug")
        clean_role = validate_role_slug(role) if role else None
        if harness:
            harness_adapter(harness)

        with self._lock(exclusive=False):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team = teams_by_slug.get(clean_team)
            if not team:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            layer = team["layer"]
            lineage_slugs: List[str] = team["lineage"]
            lineage_display = " -> ".join([PRIME_ID, *lineage_slugs])
            default_harness = harness or team.get("harness") or "antigravity"
            all_team_harnesses = {
                (r.get("raw_harness") or default_harness) for r in team["roles"]
            }
            team_is_mixed = len(all_team_harnesses) > 1

            role_objs = [
                r
                for r in team["roles"]
                if clean_role is None or r["role"] == clean_role
            ]
            if not role_objs:
                target = f"{clean_team}/{clean_role}" if clean_role else clean_team
                raise ValueError(f"No roles found for '{target}'.")

            charter_blocks: List[str] = []
            for anc_slug in lineage_slugs:
                anc = teams_by_slug[anc_slug]
                anc_dir = self._abs_from_rel(anc["hive_path"])
                anc_agents_file = anc_dir / "AGENTS.md"
                if anc_agents_file.is_file():
                    content = anc_agents_file.read_text(encoding="utf-8").strip()
                    charter_blocks.append(
                        f"### [{anc['slug']}] (`{anc['hive_path']}/AGENTS.md`)\n{content}"
                    )
            inherited_charters = (
                "\n\n".join(charter_blocks) if charter_blocks else "(No team charters found)"
            )
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)
            bound_proj = projects_by_slug.get(team.get("project") or "")
            project_context_block = self._format_project_context_block(bound_proj)

        specs: List[Dict[str, Any]] = []

        for r in role_objs:
            aid = r["agent_id"]
            r_slug = r["role"]
            role_dir = self._abs_from_rel(r["role_path"])
            role_ws_rel = self._rel_posix(role_dir / "workspace")
            role_agents_path = role_dir / "AGENTS.md"
            role_charter = (
                role_agents_path.read_text(encoding="utf-8").strip()
                if role_agents_path.is_file()
                else r["responsibilities"]
            )

            if r_slug == "lead":
                routing_summary = (
                    f"- **Role Type:** Team Leader (`{aid}`)\n"
                    f"- **Report & Escalate UP:** query `directory {aid}` for your superior (falls back to `{PRIME_ID}` if disabled).\n"
                    f"- **Orchestrate Within Team:** discover teammates with `directory --team {clean_team}`.\n"
                    f"- **Cross-Team Routing:** Doorbell other leads directly (reach their specialists via their lead; `directory --owns <text>`). Re-query `directory` each time. Use `--visibility team --team {clean_team} --with-team <other-team>` for parent/child or lateral service/audit handoffs.\n"
                    f"- **Context Curation:** When scoping a task thread or delegating to a child Lead, orient (do not dump) by passing relevant decision/thread IDs (`decisions --project <slug> --list-tags`, `decisions --scope global --list-tags`, `list --as {aid} --visibility team --list-tags`, `search`).\n"
                    f"- **Autonomous Authority (Lane A — Announce & Go On):** Decide all intra-team work (design, order, tradeoffs, tests, killing/pivoting a missed `v1 -> v2` with a fresh pre-run bar), announce on the team thread, and keep moving — silence means proceed. Never waive independent QA/Audit/Critic certification.\n"
                    f"- **Escalate UP Only on the 6 Red Lines (Lane B):** Post `--tags \"escalate\"` and doorbell your superior **only** for: (1) User input/approval or external publishing/paid spend, (2) spawning/stopping/re-orging teams, (3) mission scope or Dispatch Resource/Quota Envelope breach, (4) unresolved cross-team conflict, (5) retroactively lowering acceptance bars after results are known, or (6) unrecoverable tool/auth/permission deadlock (for parser/heredoc false alarms, write scripts to `workspace/` first; never ask PRIME to proxy-execute team scripts).\n"
                    f"- **Milestone Pulse & Decision Pull (Doorbell Silence):** At milestones or blockers, run `decisions --since 6h` and post a `<=10`-line `--tags \"status\"` update (`Done / Now / Decisions / Risks / Needed: none|<item>`). Do **not** doorbell your superior for routine `status` posts — doorbell only for final delivery, blockers, or Lane B Red Lines."
                )
            else:
                routing_summary = (
                    f"- **Role Type:** Specialist (`{aid}`)\n"
                    f"- **Collaborate Directly Within Your Team:** discover teammates with `directory --team {clean_team}` (post on `--visibility team --team {clean_team}` and doorbell peers directly).\n"
                    f"- **Internal Blockers & External Comms:** Route blockers and all external comms through `{clean_team}/lead`. Never pause waiting for User input or silently stall on a refused command — post the exact command/question with `--tags \"blocker\"` (reserve `--tags \"escalate\"` for Leads), doorbell `{clean_team}/lead`, and continue unblocked work. *(Posting a global lesson on the ULTRON board is allowed.)*\n"
                    f"- **Strict External Boundary:** Never doorbell external teams or `{PRIME_ID}` directly."
                )

            wt = worktree_overrides.get(r_slug) if worktree_overrides else None
            if wt:
                effective_target_abs = str(wt["effective_target_abs"])
                effective_target_repo = r.get("target_repo") or effective_target_abs
            else:
                effective_target_abs = r.get("target_repo_abs") or ""
                effective_target_repo = r.get("target_repo") or ""

            role_adapter = harness_adapter(r.get("raw_harness") or default_harness)
            ctx: Dict[str, Any] = {
                "agent_id": aid,
                "role": r,
                "team": team,
                "team_slug": clean_team,
                "layer": layer,
                "lineage_display": lineage_display,
                "role_dir": role_dir,
                "role_workspace_rel": role_ws_rel,
                "role_charter": role_charter,
                "inherited_charters": inherited_charters,
                "project_context_block": project_context_block,
                "routing_summary": routing_summary,
                "read_only": not bool(r["write_tools"]),
                "target_repo": effective_target_repo,
                "target_repo_abs": effective_target_abs,
                "mission_brief": mission_brief.strip(),
                "team_is_mixed": team_is_mixed,
            }
            if wt:
                ctx["worktree_path"] = str(wt["worktree_path"])
                ctx["worktree_branch"] = str(wt["worktree_branch"])
                ctx["worktree_repo"] = str(wt["worktree_repo"])
                if wt.get("git_common_dir"):
                    ctx["worktree_git_common_dir"] = str(wt["git_common_dir"])
            spec = role_adapter.build_spec(self, ctx)
            if wt:
                spec["worktree_path"] = str(wt["worktree_path"])
                spec["worktree_branch"] = str(wt["worktree_branch"])
                spec["worktree_repo"] = str(wt["worktree_repo"])
            if team_is_mixed:
                spec["harness"] = role_adapter.name
            specs.append(spec)
        return specs

    def activate_agent(
        self,
        agent_id: str,
        conversation_id: str,
        allow_detached: bool = False,
    ) -> Dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        if aid == PRIME_ID:
            return self.register_prime(conversation_id)
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id cannot be empty.")

        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            a_obj = agents_by_id.get(aid)
            if not a_obj:
                raise ValueError(f"Agent '{aid}' does not exist.")
            t_slug = a_obj["team_slug"]
            t_obj = teams_by_slug[t_slug]

            if t_obj["parent_team"] and not allow_detached:
                parent_obj = teams_by_slug.get(t_obj["parent_team"])
                if not parent_obj or parent_obj["status"] != "active":
                    raise ValueError(
                        f"Cannot activate '{aid}': parent team '{t_obj['parent_team']}' is disabled. "
                        f"Activate '{t_obj['parent_team']}' first or pass --allow-detached."
                    )

            if a_obj["role"] != "lead" and not allow_detached:
                lead_obj = agents_by_id.get(f"{t_slug}/lead")
                if not lead_obj or lead_obj["status"] != "active":
                    raise ValueError(
                        f"Cannot activate specialist '{aid}' while Team Lead '{t_slug}/lead' is disabled. "
                        f"Activate '{t_slug}/lead' first (or use activate-team)."
                    )

            if t_obj.get("archived", False):
                t_manifest_path = self._abs_from_rel(t_obj["hive_path"]) / "team.json"
                t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                if t_manifest.pop("archived", None) is not None:
                    t_manifest["updated_at"] = iso
                    atomic_write_json(t_manifest_path, t_manifest)

            sessions["agents"][aid] = {
                "conversation_id": cid,
                "last_seen": iso,
                "status": "active",
            }
            self._write_sessions_unlocked(sessions)
            _, agents_after, _ = self._scan_state_unlocked()
            return agents_after[aid]

    def activate_team(
        self,
        team_slug: str,
        role_uuids: Mapping[str, str],
        allow_detached: bool = False,
        partial: bool = False,
        session_ids: Optional[Mapping[str, str]] = None,
        harness: str = "",
        role_harnesses: Optional[Mapping[str, str]] = None,
        role_worktrees: Optional[Mapping[str, Mapping[str, str]]] = None,
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        if not role_uuids:
            raise ValueError("role_uuids mapping cannot be empty.")

        normalized_map: Dict[str, str] = {}
        for key, uuid_val in role_uuids.items():
            cid = str(uuid_val).strip()
            if not cid:
                raise ValueError(f"Empty doorbell address provided for '{key}'.")
            if "/" in key:
                norm_id = normalize_agent_id(key)
                if norm_id.split("/", 1)[0] != clean_team:
                    raise ValueError(
                        f"Agent '{norm_id}' does not belong to team '{clean_team}'."
                    )
                r_slug = norm_id.split("/", 1)[1]
            else:
                r_slug = validate_role_slug(key)
            normalized_map[r_slug] = cid

        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, sessions = self._scan_state_unlocked()
            t_obj = teams_by_slug.get(clean_team)
            if not t_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            if t_obj["parent_team"] and not allow_detached:
                parent_obj = teams_by_slug.get(t_obj["parent_team"])
                if not parent_obj or parent_obj["status"] != "active":
                    raise ValueError(
                        f"Cannot activate team '{clean_team}': parent team '{t_obj['parent_team']}' is disabled. "
                        f"Activate '{t_obj['parent_team']}' first or pass --allow-detached."
                    )

            existing_roles = {r["role"]: r for r in t_obj["roles"]}
            unknown = sorted(set(normalized_map.keys()) - set(existing_roles.keys()))
            if unknown:
                raise ValueError(f"Unknown role(s) for team '{clean_team}': {unknown}")

            lead_will_be_active = (
                "lead" in normalized_map or existing_roles["lead"]["status"] == "active"
            )
            if not lead_will_be_active and not allow_detached:
                raise ValueError(
                    f"Team activation for '{clean_team}' must include a 'lead' doorbell address (or 'lead' must already be active), "
                    f"or pass --allow-detached."
                )

            missing_roles = sorted(
                r_slug
                for r_slug, r_obj in existing_roles.items()
                if r_slug not in normalized_map and r_obj["status"] != "active"
            )
            if missing_roles and not partial:
                raise ValueError(
                    f"Missing doorbell address(es) for role(s) {missing_roles} in team '{clean_team}'. "
                    f"Provide every role's address or pass --partial."
                )

            if t_obj.get("archived", False):
                t_manifest_path = self._abs_from_rel(t_obj["hive_path"]) / "team.json"
                t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                if t_manifest.pop("archived", None) is not None:
                    t_manifest["updated_at"] = iso
                    atomic_write_json(t_manifest_path, t_manifest)

            for r_slug, cid in normalized_map.items():
                entry = {
                    "conversation_id": cid,
                    "last_seen": iso,
                    "status": "active",
                }
                if session_ids and session_ids.get(r_slug):
                    entry["session_id"] = session_ids[r_slug]
                r_harness = (role_harnesses.get(r_slug) if role_harnesses else None) or harness
                if r_harness:
                    entry["harness"] = r_harness
                if r_harness == "antigravity":
                    entry["swarm_name"] = swarm_name_for(f"{clean_team}/{r_slug}")
                if role_worktrees and r_slug in role_worktrees:
                    wt_meta = role_worktrees[r_slug]
                    if wt_meta.get("worktree_path"):
                        entry["worktree_path"] = str(wt_meta["worktree_path"])
                    if wt_meta.get("worktree_branch"):
                        entry["worktree_branch"] = str(wt_meta["worktree_branch"])
                    if wt_meta.get("worktree_repo"):
                        entry["worktree_repo"] = str(wt_meta["worktree_repo"])
                sessions["agents"][f"{clean_team}/{r_slug}"] = entry
            self._write_sessions_unlocked(sessions)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def spawn_team(
        self, team_slug: str, mission_brief: str = "", harness: Optional[str] = None
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        team = self.get_team(clean_team)
        if not team:
            raise ValueError(f"Team '{clean_team}' does not exist.")
        default_harness = resolve_harness(harness or team["harness"] or None, self)
        if team["status"] == "active":
            raise ValueError(f"Team '{clean_team}' is already active. Run stop-team first.")
        if team["parent_team"]:
            parent = self.get_team(team["parent_team"])
            if not parent or parent["status"] != "active":
                raise ValueError(
                    f"Cannot spawn team '{clean_team}': parent team '{team['parent_team']}' is not active."
                )

        role_harness_map = {
            r["role"]: (r.get("raw_harness") or default_harness) for r in team["roles"]
        }
        prime_harness = self.get_prime_harness()
        for h_name in sorted(set(role_harness_map.values())):
            h_adapter = harness_adapter(h_name)
            if prime_harness and prime_harness != h_adapter.name and not h_adapter.launches_from_cli:
                raise ValueError(
                    f"ULTRON PRIME runs on '{prime_harness}', which cannot launch '{h_adapter.name}' sessions. "
                    f"Only a Prime on '{h_adapter.name}' can spawn team '{clean_team}'."
                )

        specs = self.render_spawn(clean_team, mission_brief=mission_brief, harness=default_harness)
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for sp in specs:
            h_name = role_harness_map[sp["role"]]
            groups.setdefault(h_name, []).append(sp)

        # 1. Preflight ALL involved harnesses before any worktree or session side effects.
        ordered_harnesses = sorted(
            groups.keys(),
            key=lambda h: (0 if any(sp["role"] == "lead" for sp in groups[h]) else 1, h),
        )
        for h_name in ordered_harnesses:
            harness_adapter(h_name).preflight_spawn(team, groups[h_name])

        # 2. If workspace_mode == "branch", preflight & provision a team worktree, then re-render specs.
        provisioned: Optional[Dict[str, Any]] = None
        if team["workspace_mode"] == "branch":
            wt_plan = self._preflight_worktrees(team)
            provisioned = self._provision_team_worktree(wt_plan)
            wt_overrides = {
                r_slug: {
                    "worktree_path": provisioned["worktree_path"],
                    "worktree_branch": provisioned["worktree_branch"],
                    "worktree_repo": provisioned["worktree_repo"],
                    "git_common_dir": provisioned["git_common_dir"],
                    "effective_target_abs": eff_target,
                }
                for r_slug, eff_target in provisioned["role_targets"].items()
            }
            specs = self.render_spawn(
                clean_team,
                mission_brief=mission_brief,
                harness=default_harness,
                worktree_overrides=wt_overrides,
            )
            groups = {}
            for sp in specs:
                h_name = role_harness_map[sp["role"]]
                groups.setdefault(h_name, []).append(sp)

        def _attach_worktree_summaries(res_dict: Dict[str, Any]) -> Dict[str, Any]:
            if provisioned:
                res_dict["worktree_path"] = provisioned["worktree_path"]
                res_dict["worktree_branch"] = provisioned["worktree_branch"]
                for sess in res_dict.get("sessions") or []:
                    sess["worktree_path"] = provisioned["worktree_path"]
                    sess["worktree_branch"] = provisioned["worktree_branch"]
            return res_dict

        if len(groups) == 1:
            sole_harness, sole_specs = next(iter(groups.items()))
            try:
                res = harness_adapter(sole_harness).spawn(self, team, sole_specs)
            except Exception as exc:
                if provisioned:
                    wt_rb_errors = self._rollback_worktree(provisioned)
                    if wt_rb_errors:
                        raise RuntimeError(f"{exc}; worktree rollback errors: {wt_rb_errors}") from exc
                raise
            return _attach_worktree_summaries(res)

        # Mixed-harness single-phase launch:
        # Launch each harness group, rolling back all already-launched groups and worktrees on error.
        all_addresses: Dict[str, str] = {}
        all_session_ids: Dict[str, str] = {}
        all_role_harnesses: Dict[str, str] = {}
        all_sessions: List[Dict[str, Any]] = []
        launched_by_harness: Dict[str, Dict[str, str]] = {}
        try:
            with _with_runtime_dir(self.runtime_dir):
                for h_name in ordered_harnesses:
                    h_adapter = harness_adapter(h_name)
                    addrs, sids, summaries = h_adapter.launch_roles(self, team, groups[h_name])
                    launched_by_harness[h_name] = sids
                    all_addresses.update(addrs)
                    all_session_ids.update(sids)
                    for r_slug in addrs:
                        all_role_harnesses[r_slug] = h_name
                    all_sessions.extend(summaries)
        except Exception as exc:
            cleanup_errors: Dict[str, Dict[str, str]] = {}
            with _with_runtime_dir(self.runtime_dir):
                for h_name, sids in launched_by_harness.items():
                    errs = harness_adapter(h_name).rollback_roles(sids)
                    if errs:
                        cleanup_errors[h_name] = errs
            wt_rb_errors = self._rollback_worktree(provisioned) if provisioned else {}
            raise RuntimeError(
                f"Launching mixed-harness team '{clean_team}' failed: {exc}. "
                f"Rolled back harnesses {sorted(launched_by_harness)}"
                + (f"; cleanup errors: {cleanup_errors}" if cleanup_errors else "")
                + (f"; worktree rollback errors: {wt_rb_errors}" if wt_rb_errors else "")
            ) from exc

        self.activate_team(
            clean_team,
            all_addresses,
            session_ids=all_session_ids,
            role_harnesses=all_role_harnesses,
            role_worktrees=_role_worktrees_from_specs(specs),
        )
        return _attach_worktree_summaries({
            "harness": "mixed",
            "harnesses": sorted(groups.keys()),
            "team_slug": clean_team,
            "status": "active",
            "sessions": all_sessions,
            "next_steps": [],
        })

    def stop_team(
        self,
        team_slug: str,
        cascade: bool = False,
        harness: Optional[str] = None,
        force_worktree: bool = False,
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        plan = self.prepare_disable(clean_team, cascade=cascade)
        with self._lock(exclusive=False):
            sessions = self._read_sessions_unlocked()

        groups: Dict[str, List[Dict[str, Any]]] = {}
        for agent in plan["agents_to_kill"]:
            aid = agent["agent_id"]
            rec_h = str(sessions["agents"].get(aid, {}).get("harness", "")).strip()
            h_name = harness_adapter(resolve_harness(rec_h or harness or None, self)).name
            groups.setdefault(h_name, []).append(agent)

        if not groups:
            adapter = harness_adapter(resolve_harness(harness or None, self))
            result = adapter.stop(self, plan, sessions, cascade)
        elif len(groups) == 1:
            sole_h = next(iter(groups))
            result = harness_adapter(sole_h).stop(self, plan, sessions, cascade)
        else:
            stop_failures: Dict[str, str] = {}
            missing_session_ids: List[str] = []
            with _with_runtime_dir(self.runtime_dir):
                for h_name, grp_agents in sorted(groups.items()):
                    errs, missing = harness_adapter(h_name).stop_roles(grp_agents, sessions)
                    stop_failures.update(errs)
                    missing_session_ids.extend(missing)
            if not stop_failures:
                self.disable_team(clean_team, cascade=cascade)
            result = {
                **plan,
                "harness": "mixed",
                "harnesses": sorted(groups.keys()),
                "status": "disabled" if not stop_failures else "partial_stop",
                "stop_failures": stop_failures,
                "missing_session_ids": missing_session_ids,
                "next_steps": [],
            }

        if not result.get("next_steps"):
            skip_ids = set((result.get("stop_failures") or {}).keys())
            removed_wts, preserved_dirty_wts, wt_errors = self._teardown_team_worktrees(
                plan["teams_affected"],
                sessions,
                skip_ids,
                force_worktree=force_worktree,
            )
        else:
            removed_wts, preserved_dirty_wts, wt_errors = [], [], {}

        result["removed_worktrees"] = removed_wts
        result["preserved_dirty_worktrees"] = preserved_dirty_wts
        result["worktree_errors"] = wt_errors
        return result

    def probe_liveness(
        self,
        team_slug: Optional[str] = None,
        harness: Optional[str] = None,
        explain: bool = False,
        problems_only: bool = False,
    ) -> Dict[str, Any]:
        fallback = resolve_harness_or_blank(harness, self)
        clean_team = validate_slug(team_slug, "team slug") if team_slug else None
        if clean_team and not self.get_team(clean_team):
            raise ValueError(f"Team '{clean_team}' does not exist.")
        if not self.sessions_file.is_file():
            return {
                "harnesses": [],
                "agents": {},
                "next_steps": [],
                "summary": {
                    "total": 0,
                    "alive": 0,
                    "gone": 0,
                    "errored": 0,
                    "other": 0,
                    "teams_total": 0,
                    "teams_with_problems": 0,
                },
            }
        with self._lock(exclusive=False):
            sessions = self._read_sessions_unlocked()
            teams_by_slug, _, _ = self._scan_state_unlocked()
        agents = {
            aid: entry
            for aid, entry in sessions["agents"].items()
            if aid != PRIME_ID
            and entry.get("status") == "active"
            and (clean_team is None or aid.split("/")[0] == clean_team)
        }
        groups: Dict[str, Dict[str, Mapping[str, Any]]] = {}
        for aid, entry in agents.items():
            groups.setdefault(str(entry.get("harness", "")) or fallback, {})[aid] = entry
        merged: Dict[str, Any] = {"harnesses": sorted(groups), "agents": {}, "next_steps": []}
        with _with_runtime_dir(self.runtime_dir):
            for name, group in sorted(groups.items()):
                adapter = harness_adapter(name)
                res = adapter.probe(group)
                if explain:
                    for aid, a_res in res["agents"].items():
                        entry = group.get(aid, {})
                        sid = str(entry.get("session_id") or entry.get("conversation_id") or "")
                        explain_info: Dict[str, Any] = {
                            "harness": name,
                            "session_id": sid,
                            "state": a_res["state"],
                            "detail": a_res["detail"],
                        }
                        if isinstance(adapter, QueuedTurnAdapter):
                            info = adapter._inspect_worker(sid) if sid else None
                            explain_info.update(
                                {
                                    "last_exit_code": info["last_exit_code"] if info else None,
                                    "last_finished_at": info["last_finished_at"] if info else None,
                                    "queue_depth": info["queue_depth"] if info else 0,
                                    "working": info["working"] if info else False,
                                    "log_tail": _read_turns_log_tail(info["worker_dir"]) if info else [],
                                }
                            )
                        a_res["explain"] = explain_info
                merged["agents"].update(res["agents"])
                merged["next_steps"] += res["next_steps"]
        total = len(merged["agents"])
        alive = 0
        gone = 0
        errored = 0
        other = 0
        teams_all: Set[str] = set()
        teams_prob: Set[str] = set()
        for aid, a_res in merged["agents"].items():
            t_slug = aid.split("/")[0] if "/" in aid else None
            t_obj = teams_by_slug.get(t_slug) if t_slug else None
            a_res["campaign"] = t_obj.get("campaign", "off") if t_obj else "off"
            if t_slug:
                teams_all.add(t_slug)
            st = a_res.get("state")
            if st == "alive":
                alive += 1
            else:
                if t_slug:
                    teams_prob.add(t_slug)
                if st == "gone":
                    gone += 1
                elif st == "errored":
                    errored += 1
                else:
                    other += 1
        merged["summary"] = {
            "total": total,
            "alive": alive,
            "gone": gone,
            "errored": errored,
            "other": other,
            "teams_total": len(teams_all),
            "teams_with_problems": len(teams_prob),
        }
        if problems_only:
            merged["agents"] = {
                aid: a_res
                for aid, a_res in merged["agents"].items()
                if a_res.get("state") != "alive"
            }
        return merged

    def doorbell(
        self,
        target_id: str,
        message: str,
        sender: str = "",
        verify: bool = False,
        verify_timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        if verify and (verify_timeout <= 0 or poll_interval <= 0):
            raise ValueError("--verify-timeout and poll_interval must be positive numbers.")
        target = self.get_agent(target_id)
        if not target:
            raise ValueError(f"Agent '{target_id}' is not registered.")
        if target["status"] != "active" or not target["conversation_id"]:
            raise ValueError(f"Agent '{target['agent_id']}' is DISABLED (no live doorbell address).")
        if not message.strip():
            raise ValueError("Doorbell message cannot be empty.")
        name = target["harness"] or self.get_prime_harness()
        if not name:
            raise ValueError(f"No harness recorded for '{target['agent_id']}'.")
        with self._lock(exclusive=False):
            sessions = self._read_sessions_unlocked()
        session_id = str(
            sessions.get("agents", {}).get(target["agent_id"], {}).get("session_id")
            or target["conversation_id"]
        )
        text = f"Doorbell from {normalize_agent_id(sender)}: {message}" if sender else message
        with _with_runtime_dir(self.runtime_dir):
            adapter = harness_adapter(name)
            if os.environ.get("CODEX_SANDBOX") and not isinstance(adapter, QueuedTurnAdapter):
                item_path = enqueue_doorbell_outbox(
                    self.runtime_dir,
                    target["agent_id"],
                    message,
                    sender=sender,
                    repo_root=self.repo_root,
                )
                outbox_res: Dict[str, Any] = {
                    "agent_id": target["agent_id"],
                    "harness": name,
                    "address": target["conversation_id"],
                    "relayed": True,
                    "outbox_item": item_path.name,
                }
                if verify:
                    started = time.monotonic()
                    deadline = started + verify_timeout
                    while item_path.exists():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        time.sleep(min(poll_interval, remaining))
                    if not item_path.exists():
                        outbox_res["verification"] = adapter._verify_result(
                            "verified",
                            f"relayed via host outbox ({item_path.name})",
                            started,
                            verify_timeout,
                        )
                    else:
                        outbox_res["verification"] = adapter._verify_result(
                            "stalled",
                            f"outbox relay item '{item_path.name}' unclaimed after {verify_timeout:.1f}s (host watcher inactive)",
                            started,
                            verify_timeout,
                        )
                return outbox_res
            baseline = (
                adapter.snapshot_doorbell_state(target["conversation_id"], session_id=session_id)
                if verify
                else {}
            )
            delivery = adapter.shell_doorbell(target["conversation_id"], text)
            res: Dict[str, Any] = {
                "agent_id": target["agent_id"],
                "harness": name,
                "address": target["conversation_id"],
            }
            if verify:
                res["verification"] = adapter.verify_doorbell(
                    target["conversation_id"],
                    baseline,
                    delivery=delivery if isinstance(delivery, Mapping) else None,
                    session_id=session_id,
                    timeout=verify_timeout,
                    poll_interval=poll_interval,
                )
        return res

    def get_prime_harness(self) -> str:
        with self._lock(exclusive=False):
            sessions = self._read_sessions_unlocked()
        prime = sessions["agents"].get(PRIME_ID, {})
        return str(prime.get("harness", "")) if prime.get("status") == "active" else ""

    def _prepare_disable_unlocked(
        self,
        teams_by_slug: Mapping[str, Dict[str, Any]],
        agents_by_id: Mapping[str, Dict[str, Any]],
        clean_team: str,
        cascade: bool,
    ) -> Dict[str, Any]:
        if clean_team not in teams_by_slug:
            raise ValueError(f"Team '{clean_team}' does not exist.")

        descendants = self._get_descendant_slugs(teams_by_slug, clean_team)
        active_descendants = [
            d for d in descendants if teams_by_slug[d]["status"] == "active"
        ]
        if active_descendants and not cascade:
            raise ValueError(
                f"Cannot disable team '{clean_team}': active child teams exist ({active_descendants}). "
                f"Re-run with --cascade to disable the entire subtree."
            )

        target_teams = [clean_team] + (descendants if cascade else [])
        target_set = set(target_teams)
        active_agents = [
            {
                "agent_id": a["agent_id"],
                "conversation_id": a["conversation_id"],
                "role": a["role"],
                "team_slug": a["team_slug"],
            }
            for a in sorted(agents_by_id.values(), key=lambda x: x["agent_id"])
            if a["team_slug"] in target_set and a["conversation_id"]
        ]

        uuids: List[str] = []
        seen_uuids: Set[str] = set()
        for item in active_agents:
            cid = item["conversation_id"].strip()
            if cid and cid not in seen_uuids:
                seen_uuids.add(cid)
                uuids.append(cid)

        return {
            "agents_to_kill": active_agents,
            "cascade": cascade,
            "conversation_ids_to_kill": uuids,
            "team_slug": clean_team,
            "teams_affected": target_teams,
        }

    def prepare_disable(self, team_slug: str, cascade: bool = False) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        with self._lock(exclusive=False):
            teams_by_slug, agents_by_id, _ = self._scan_state_unlocked()
            return self._prepare_disable_unlocked(
                teams_by_slug, agents_by_id, clean_team, cascade
            )

    def disable_team(
        self, team_slug: str, cascade: bool = False, archive_ephemeral: bool = True
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            plan = self._prepare_disable_unlocked(
                teams_by_slug, agents_by_id, clean_team, cascade
            )
            target_set = set(plan["teams_affected"])
            for aid, a_obj in agents_by_id.items():
                if a_obj["team_slug"] in target_set and aid in sessions["agents"]:
                    prev_entry = sessions["agents"][aid]
                    disabled_entry: Dict[str, Any] = {
                        "conversation_id": "",
                        "last_seen": iso,
                        "status": "disabled",
                    }
                    for wt_key in ("worktree_path", "worktree_branch", "worktree_repo"):
                        if isinstance(prev_entry, dict) and prev_entry.get(wt_key):
                            disabled_entry[wt_key] = prev_entry[wt_key]
                    sessions["agents"][aid] = disabled_entry
            self._write_sessions_unlocked(sessions)
            archived_teams: List[str] = []
            if archive_ephemeral:
                for t_slug in plan["teams_affected"]:
                    t_obj = teams_by_slug[t_slug]
                    if t_obj.get("lifespan") == "ephemeral" and not t_obj.get("archived", False):
                        t_manifest_path = self._abs_from_rel(t_obj["hive_path"]) / "team.json"
                        t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                        t_manifest["archived"] = True
                        t_manifest["updated_at"] = iso
                        atomic_write_json(t_manifest_path, t_manifest)
                        archived_teams.append(t_slug)
            plan["archived_teams"] = archived_teams
            return plan

    def disable_agent(self, agent_id: str) -> Dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        if aid == PRIME_ID:
            raise ValueError(f"Cannot disable '{PRIME_ID}'.")
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            a_obj = agents_by_id.get(aid)
            if not a_obj:
                raise ValueError(f"Agent '{aid}' does not exist.")
            t_slug = a_obj["team_slug"]
            t_obj = teams_by_slug[t_slug]
            if a_obj["role"] == "lead":
                active_peers = [
                    r["agent_id"]
                    for r in t_obj["roles"]
                    if r["role"] != "lead" and r["status"] == "active"
                ]
                if active_peers:
                    raise ValueError(
                        f"Cannot disable Team Lead '{aid}' while specialists are still active "
                        f"({active_peers}). Use 'disable-team {t_slug}' instead."
                    )
            old_uuid = a_obj["conversation_id"]
            sessions["agents"][aid] = {
                "conversation_id": "",
                "last_seen": iso,
                "status": "disabled",
            }
            self._write_sessions_unlocked(sessions)
            return {
                "agent_id": aid,
                "previous_conversation_id": old_uuid,
                "status": "disabled",
            }

    def remove_team(
        self,
        team_slug: str,
        cascade: bool = False,
        delete_files: bool = False,
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        with self._lock(exclusive=True):
            teams_by_slug, _, sessions = self._scan_state_unlocked()
            t_obj = teams_by_slug.get(clean_team)
            if not t_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            descendants = self._get_descendant_slugs(teams_by_slug, clean_team)
            if descendants and not cascade:
                raise ValueError(
                    f"Cannot remove team '{clean_team}': child teams exist ({descendants}). "
                    f"Pass --cascade to remove the entire subtree."
                )

            target_slugs = [clean_team, *descendants]
            active_any = [
                s for s in target_slugs if teams_by_slug[s]["status"] == "active"
            ]
            if active_any:
                raise ValueError(
                    f"Cannot remove active team(s) {active_any}. Disable and kill live sessions first."
                )

            # Clean runtime session entries for removed teams
            target_set = set(target_slugs)
            for aid in list(sessions["agents"].keys()):
                if "/" in aid and aid.split("/", 1)[0] in target_set:
                    sessions["agents"].pop(aid, None)
            self._write_sessions_unlocked(sessions)

            root_hive_dir = self._abs_from_rel(t_obj["hive_path"])
            if delete_files:
                if root_hive_dir.is_dir():
                    shutil.rmtree(root_hive_dir)
            else:
                # Deregister team.json & role.json manifests while leaving AGENTS.md & workspace/ intact
                for s in reversed(target_slugs):
                    s_dir = self._abs_from_rel(teams_by_slug[s]["hive_path"])
                    for r_json in (s_dir / "roles").glob("*/role.json"):
                        r_json.unlink(missing_ok=True)
                    (s_dir / "team.json").unlink(missing_ok=True)

            return {
                "deleted_files": delete_files,
                "removed_teams": target_slugs,
            }

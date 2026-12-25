"""Team and role creation, configuration, listing, campaign status, and directory."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .adapters import HARNESS_ADAPTERS, harness_adapter, resolve_harness, resolve_harness_or_blank
from .constants import (
    DEFAULT_MODEL,
    DEFAULT_TEAM_LIFESPAN,
    PRIME_ID,
    ROLE_CONTEXT_FILENAME,
    VALID_AGENT_STATUSES,
    VALID_TEAM_LIFESPANS,
    VALID_TEAM_STATUSES,
    VALID_WORKSPACES,
)
from .fs_io import atomic_write_json, atomic_write_text
from .utils import (
    normalize_agent_id,
    normalize_model,
    now_iso,
    render_template,
    swarm_name_for,
    validate_role_slug,
    validate_slug,
    with_role_context_import,
)


class TeamsMixin:
    """Team, role, and directory management methods for UltronCore."""

    def register_prime(self, conversation_id: str, harness: str = "") -> Dict[str, Any]:
        if harness:
            harness_adapter(harness)
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id cannot be empty for register-prime.")
        iso = now_iso()
        with self._lock(exclusive=True):
            sessions = self._read_sessions_unlocked()
            prev = sessions["agents"].get(PRIME_ID, {})
            sessions["agents"][PRIME_ID] = {
                "conversation_id": cid,
                "last_seen": iso,
                "registered_at": prev.get("registered_at") or iso,
                "status": "active",
            }
            if harness:
                sessions["agents"][PRIME_ID]["harness"] = harness
            self._write_sessions_unlocked(sessions)
            _, agents_by_id, _ = self._scan_state_unlocked()
            return agents_by_id[PRIME_ID]

    def create_team(
        self,
        slug: str,
        name: str = "",
        mission: str = "",
        parent_team: Optional[str] = None,
        default_model: Optional[str] = None,
        workspace_mode: str = "inherit",
        lead_responsibilities: str = "",
        target_repo: str = "",
        blueprint: Optional[str] = None,
        harness: str = "",
        lifespan: str = DEFAULT_TEAM_LIFESPAN,
        project: str = "",
        provider: str = "",
    ) -> Dict[str, Any]:
        clean_slug = validate_slug(slug, "team slug")
        clean_harness = harness_adapter(harness.strip()).name if harness.strip() else ""
        bp_obj = self.get_blueprint(blueprint) if blueprint else None
        clean_bp = bp_obj["slug"] if bp_obj else ""

        clean_name = name.strip() or (f"{bp_obj['name']} ({clean_slug})" if bp_obj else "")
        clean_mission = mission.strip()
        if not clean_name:
            raise ValueError("Team name cannot be empty.")
        if not clean_mission:
            raise ValueError("Team mission cannot be empty.")

        explicit_model = normalize_model(default_model) if default_model is not None else None
        clean_provider = validate_slug(provider, "provider slug") if provider.strip() else ""
        ws = workspace_mode.strip().lower()
        if ws not in VALID_WORKSPACES:
            raise ValueError(
                f"Invalid workspace_mode '{workspace_mode}'. Must be one of {sorted(VALID_WORKSPACES)}."
            )
        clean_lifespan = (lifespan or DEFAULT_TEAM_LIFESPAN).strip().lower()
        if clean_lifespan not in VALID_TEAM_LIFESPANS:
            raise ValueError(
                f"Invalid team lifespan '{lifespan}'. Must be one of {sorted(VALID_TEAM_LIFESPANS)}."
            )
        clean_project = validate_slug(project, "project slug") if (project or "").strip() else ""

        clean_parent = validate_slug(parent_team, "parent_team") if parent_team else None
        clean_target_repo = (target_repo or "").strip()
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, _, sessions = self._scan_state_unlocked()
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)
            if clean_slug in teams_by_slug:
                raise ValueError(f"Team '{clean_slug}' already exists.")
            if clean_project and clean_project not in projects_by_slug:
                raise ValueError(f"Project '{clean_project}' does not exist.")

            stale_keys = [
                k for k in sessions["agents"] if k.startswith(f"{clean_slug}/")
            ]
            if stale_keys:
                for k in stale_keys:
                    sessions["agents"].pop(k, None)
                self._write_sessions_unlocked(sessions)

            parent_target_repo = ""
            parent_project = ""
            if clean_parent:
                parent_obj = teams_by_slug.get(clean_parent)
                if not parent_obj:
                    raise ValueError(f"Parent team '{clean_parent}' does not exist.")
                parent_abs = self._abs_from_rel(parent_obj["hive_path"])
                team_dir = parent_abs / "teams" / clean_slug
                layer = parent_obj["layer"] + 1
                parent_target_repo = parent_obj.get("target_repo", "")
                parent_project = parent_obj.get("project", "")
            else:
                team_dir = self.hive_dir / clean_slug
                layer = 1

            hive_rel = self._rel_posix(team_dir)
            (team_dir / "teams").mkdir(parents=True, exist_ok=True)
            (team_dir / "teams" / ".gitkeep").touch(exist_ok=True)

            effective_project = clean_project or parent_project
            proj_target_repo = (
                projects_by_slug[effective_project]["effective_target_path"]
                if effective_project and effective_project in projects_by_slug
                else ""
            )
            display_target_repo = clean_target_repo or proj_target_repo or parent_target_repo
            target_repo_display = (
                display_target_repo
                if display_target_repo
                else "Local ULTRON Repository (default)"
            )
            parent_display = clean_parent or f"{PRIME_ID} (Layer 1 root)"

            if bp_obj:
                bp_dir = Path(bp_obj["blueprint_path"])
                team_tmpl_text = (bp_dir / "team_agents.md.tmpl").read_text(encoding="utf-8")
            else:
                team_tmpl_text = self._load_template("team_agents.md.tmpl")

            team_agents_md = render_template(
                team_tmpl_text,
                {
                    "TEAM_NAME": clean_name,
                    "TEAM_MISSION": clean_mission,
                    "TEAM_SLUG": clean_slug,
                    "PARENT_TEAM_DISPLAY": parent_display,
                    "HIVE_PATH": hive_rel,
                    "TARGET_REPO_DISPLAY": target_repo_display,
                },
            )
            team_agents_path = team_dir / "AGENTS.md"
            if not team_agents_path.exists():
                team_agents_path.write_text(team_agents_md, encoding="utf-8")

            if explicit_model is not None:
                model = explicit_model
                tier_map: Optional[Dict[str, str]] = None
            elif clean_provider:
                if not self.model_preferences_file.is_file():
                    raise ValueError(
                        f"Provider '{clean_provider}' requested, but '{self.model_preferences_file}' "
                        f"does not exist. Register it first with 'add-provider'."
                    )
                prefs = self._read_model_preferences_unlocked()
                prov_obj = prefs["providers"].get(clean_provider)
                if not prov_obj:
                    raise ValueError(
                        f"Provider '{clean_provider}' not found in '{self.model_preferences_file}'."
                    )
                effective_harness = clean_harness or resolve_harness_or_blank(None, self)
                if (
                    prov_obj["harnesses"]
                    and effective_harness
                    and effective_harness not in prov_obj["harnesses"]
                ):
                    raise ValueError(
                        f"Provider '{clean_provider}' does not support harness '{effective_harness}' "
                        f"(supported: {prov_obj['harnesses']})."
                    )
                tier_map = prov_obj["tiers"]
                model = tier_map["medium"]
            else:
                effective_harness = clean_harness or resolve_harness_or_blank(None, self)
                prefs = self._read_model_preferences_unlocked()
                if effective_harness and effective_harness in prefs["harnesses"]:
                    tier_map = prefs["harnesses"][effective_harness]
                    model = tier_map["medium"]
                else:
                    tier_map = None
                    model = DEFAULT_MODEL
                    harness_label = effective_harness or "<current harness>"
                    print(
                        f"[ULTRON] Notice: No model preferences saved for harness '{harness_label}'; "
                        f"roles defaulted to 'inherit'. Configure per-harness tier defaults with "
                        f"`python3 ultron/core/core.py set-model-pref {harness_label} --small <m> --medium <m> --large <m>`.",
                        file=sys.stderr,
                    )

            team_manifest: Dict[str, Any] = {
                "blueprint": clean_bp,
                "campaign": "off",
                "created_at": iso,
                "default_model": model,
                "hive_path": hive_rel,
                "layer": layer,
                "mission": clean_mission,
                "name": clean_name,
                "parent_team": clean_parent,
                "slug": clean_slug,
                "target_repo": clean_target_repo,
                "updated_at": iso,
                "workspace_mode": ws,
            }
            if clean_lifespan != DEFAULT_TEAM_LIFESPAN:
                team_manifest["lifespan"] = clean_lifespan
            if clean_project:
                team_manifest["project"] = clean_project
            if clean_harness:
                team_manifest["harness"] = clean_harness
            atomic_write_json(team_dir / "team.json", team_manifest)

            if bp_obj:
                bp_dir = Path(bp_obj["blueprint_path"])
                for r_spec in bp_obj["roles"]:
                    r_slug = r_spec["role"]
                    r_dir = team_dir / "roles" / r_slug
                    r_rel = self._rel_posix(r_dir)
                    r_ws_rel = self._rel_posix(r_dir / "workspace")
                    (r_dir / "workspace").mkdir(parents=True, exist_ok=True)
                    (r_dir / "workspace" / ".gitkeep").touch(exist_ok=True)

                    r_id = f"{clean_slug}/{r_slug}"
                    r_title = r_spec["title"]
                    if r_slug == "lead" and lead_responsibilities.strip():
                        r_resp = lead_responsibilities.strip()
                    else:
                        r_resp = r_spec["responsibilities"]

                    r_tmpl_text = (bp_dir / r_spec["template"]).read_text(encoding="utf-8")
                    r_md = render_template(
                        r_tmpl_text,
                        {
                            "ROLE_TITLE": r_title,
                            "AGENT_ID": r_id,
                            "TEAM_NAME": clean_name,
                            "TEAM_SLUG": clean_slug,
                            "ROLE_SLUG": r_slug,
                            "ROLE_WORKSPACE_PATH": r_ws_rel,
                            "RESPONSIBILITIES": r_resp,
                        },
                    )
                    r_agents_path = r_dir / "AGENTS.md"
                    if not r_agents_path.exists():
                        r_agents_path.write_text(with_role_context_import(r_md), encoding="utf-8")

                    r_model = tier_map[r_spec["recommended_tier"]] if tier_map else model
                    r_manifest: Dict[str, Any] = {
                        "agent_id": r_id,
                        "mcp_tools": bool(r_spec["mcp_tools"]),
                        "model": r_model,
                        "registered_at": iso,
                        "responsibilities": r_resp,
                        "role": r_slug,
                        "role_path": r_rel,
                        "team_slug": clean_slug,
                        "title": r_title,
                        "write_tools": bool(r_spec["write_tools"]),
                    }
                    atomic_write_json(r_dir / "role.json", r_manifest)
            else:
                lead_dir = team_dir / "roles" / "lead"
                lead_rel = self._rel_posix(lead_dir)
                lead_ws_rel = self._rel_posix(lead_dir / "workspace")
                (lead_dir / "workspace").mkdir(parents=True, exist_ok=True)
                (lead_dir / "workspace" / ".gitkeep").touch(exist_ok=True)

                lead_id = f"{clean_slug}/lead"
                lead_title = f"{clean_name} Team Leader"
                lead_resp = (
                    lead_responsibilities.strip()
                    or f"Coordinate internal execution for '{clean_name}' ({clean_slug}) and serve as sole external communication bridge along the ULTRON hierarchy."
                )
                lead_role_md = render_template(
                    self._load_template("lead_role.md.tmpl"),
                    {
                        "ROLE_TITLE": lead_title,
                        "AGENT_ID": lead_id,
                        "TEAM_NAME": clean_name,
                        "TEAM_SLUG": clean_slug,
                        "ROLE_WORKSPACE_PATH": lead_ws_rel,
                        "RESPONSIBILITIES": lead_resp,
                    },
                )
                lead_agents_path = lead_dir / "AGENTS.md"
                if not lead_agents_path.exists():
                    lead_agents_path.write_text(with_role_context_import(lead_role_md), encoding="utf-8")

                role_manifest = {
                    "agent_id": lead_id,
                    "mcp_tools": True,
                    "model": model,
                    "registered_at": iso,
                    "responsibilities": lead_resp,
                    "role": "lead",
                    "role_path": lead_rel,
                    "team_slug": clean_slug,
                    "title": lead_title,
                    "write_tools": True,
                }
                atomic_write_json(lead_dir / "role.json", role_manifest)

            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_slug]

    def add_role(
        self,
        team_slug: str,
        role: str,
        title: str,
        responsibilities: str,
        model: Optional[str] = None,
        write_tools: bool = True,
        mcp_tools: bool = True,
        target_repo: str = "",
        harness: str = "",
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        clean_role = validate_role_slug(role)
        if clean_role == "lead":
            raise ValueError("Role 'lead' is automatically created with every team.")
        clean_title = title.strip()
        clean_resp = responsibilities.strip()
        if not clean_title:
            raise ValueError("Role title cannot be empty.")
        if not clean_resp:
            raise ValueError("Role responsibilities cannot be empty.")
        clean_harness = harness_adapter(harness.strip()).name if (harness or "").strip() else ""

        clean_target_repo = (target_repo or "").strip()
        aid = f"{clean_team}/{clean_role}"
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            if aid in agents_by_id:
                raise ValueError(f"Role '{aid}' already exists.")

            if aid in sessions["agents"]:
                sessions["agents"].pop(aid, None)
                self._write_sessions_unlocked(sessions)

            chosen_model = normalize_model(model or team_obj.get("default_model") or DEFAULT_MODEL)

            team_dir = self._abs_from_rel(team_obj["hive_path"])
            role_dir = team_dir / "roles" / clean_role
            role_rel = self._rel_posix(role_dir)
            ws_rel = self._rel_posix(role_dir / "workspace")

            (role_dir / "workspace").mkdir(parents=True, exist_ok=True)
            (role_dir / "workspace" / ".gitkeep").touch(exist_ok=True)

            member_md = render_template(
                self._load_template("member_role.md.tmpl"),
                {
                    "ROLE_TITLE": clean_title,
                    "AGENT_ID": aid,
                    "TEAM_NAME": team_obj["name"],
                    "TEAM_SLUG": clean_team,
                    "ROLE_SLUG": clean_role,
                    "ROLE_WORKSPACE_PATH": ws_rel,
                    "RESPONSIBILITIES": clean_resp,
                },
            )
            role_agents_path = role_dir / "AGENTS.md"
            if not role_agents_path.exists():
                role_agents_path.write_text(with_role_context_import(member_md), encoding="utf-8")

            role_manifest: Dict[str, Any] = {
                "agent_id": aid,
                "mcp_tools": bool(mcp_tools),
                "model": chosen_model,
                "registered_at": iso,
                "responsibilities": clean_resp,
                "role": clean_role,
                "role_path": role_rel,
                "team_slug": clean_team,
                "title": clean_title,
                "write_tools": bool(write_tools),
            }
            if clean_target_repo:
                role_manifest["target_repo"] = clean_target_repo
            if clean_harness:
                role_manifest["harness"] = clean_harness
            atomic_write_json(role_dir / "role.json", role_manifest)

            # Update team.json updated_at
            t_manifest_path = team_dir / "team.json"
            t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
            t_manifest["updated_at"] = iso
            atomic_write_json(t_manifest_path, t_manifest)

            _, agents_after, _ = self._scan_state_unlocked()
            return agents_after[aid]

    def set_target_repo(
        self,
        team_slug: str,
        target_repo: str = "",
        role: Optional[str] = None,
        cascade: bool = False,
    ) -> Dict[str, Any]:
        """Set or clear the external target repository for a team (optionally cascading) or a specific role."""
        clean_team = validate_slug(team_slug, "team slug")
        clean_role = validate_role_slug(role) if role else None
        clean_target = (target_repo or "").strip()
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            if clean_role:
                if cascade:
                    raise ValueError("--cascade cannot be combined with --role.")
                aid = f"{clean_team}/{clean_role}"
                role_obj = agents_by_id.get(aid)
                if not role_obj:
                    raise ValueError(f"Role '{aid}' does not exist.")
                role_dir = self._abs_from_rel(role_obj["role_path"])
                r_manifest_path = role_dir / "role.json"
                r_manifest = json.loads(r_manifest_path.read_text(encoding="utf-8"))
                if clean_target:
                    r_manifest["target_repo"] = clean_target
                else:
                    r_manifest.pop("target_repo", None)
                atomic_write_json(r_manifest_path, r_manifest)
                _, agents_after, _ = self._scan_state_unlocked()
                return agents_after[aid]

            target_slugs = (
                [clean_team, *self._get_descendant_slugs(teams_by_slug, clean_team)]
                if cascade
                else [clean_team]
            )
            for t_slug in target_slugs:
                t_dir = self._abs_from_rel(teams_by_slug[t_slug]["hive_path"])
                t_manifest_path = t_dir / "team.json"
                t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                t_manifest["target_repo"] = clean_target
                t_manifest["updated_at"] = iso
                atomic_write_json(t_manifest_path, t_manifest)

            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def set_team_harness(
        self, team_slug: str, harness: str = "", role: Optional[str] = None
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        clean_harness = harness_adapter(harness.strip()).name if (harness or "").strip() else ""
        clean_role = validate_role_slug(role) if role else None
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            if team_obj["status"] == "active":
                raise ValueError(f"Team '{clean_team}' is active. Run stop-team before changing its harness.")
            if clean_role:
                role_match = next(
                    (r for r in team_obj["roles"] if r["role"] == clean_role), None
                )
                if not role_match:
                    raise ValueError(
                        f"Role '{clean_role}' does not exist in team '{clean_team}'."
                    )
                role_manifest_path = self._abs_from_rel(role_match["role_path"]) / "role.json"
                role_manifest = json.loads(role_manifest_path.read_text(encoding="utf-8"))
                if clean_harness:
                    role_manifest["harness"] = clean_harness
                else:
                    role_manifest.pop("harness", None)
                role_manifest["updated_at"] = iso
                atomic_write_json(role_manifest_path, role_manifest)
                _, agents_after, _ = self._scan_state_unlocked()
                return agents_after[f"{clean_team}/{clean_role}"]

            manifest_path = self._abs_from_rel(team_obj["hive_path"]) / "team.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if clean_harness:
                manifest["harness"] = clean_harness
            else:
                manifest.pop("harness", None)
            manifest["updated_at"] = iso
            atomic_write_json(manifest_path, manifest)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def set_model(
        self,
        team_slug: str,
        model: str = "",
        role: Optional[str] = None,
        clear: bool = False,
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        clean_role = validate_role_slug(role) if role else None
        if clear and not clean_role:
            raise ValueError("--clear is only supported with --role to reset a role back to the team's default_model.")
        clean_model = "" if clear else normalize_model(model)
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked(allow_legacy_models=True)
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            team_dir = self._abs_from_rel(team_obj["hive_path"])
            if clean_role:
                role_match = next(
                    (r for r in team_obj["roles"] if r["role"] == clean_role), None
                )
                if not role_match:
                    raise ValueError(
                        f"Role '{clean_role}' does not exist in team '{clean_team}'."
                    )
                role_manifest_path = self._abs_from_rel(role_match["role_path"]) / "role.json"
                role_manifest = json.loads(role_manifest_path.read_text(encoding="utf-8"))
                if clear:
                    role_manifest.pop("model", None)
                else:
                    role_manifest["model"] = clean_model
                role_manifest["updated_at"] = iso
                atomic_write_json(role_manifest_path, role_manifest)
                _, agents_after, _ = self._scan_state_unlocked(allow_legacy_models=True)
                return agents_after[f"{clean_team}/{clean_role}"]

            manifest_path = team_dir / "team.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["default_model"] = clean_model
            manifest["updated_at"] = iso
            atomic_write_json(manifest_path, manifest)
            for r_obj in team_obj["roles"]:
                r_manifest_path = self._abs_from_rel(r_obj["role_path"]) / "role.json"
                r_manifest = json.loads(r_manifest_path.read_text(encoding="utf-8"))
                r_manifest["model"] = clean_model
                r_manifest["updated_at"] = iso
                atomic_write_json(r_manifest_path, r_manifest)
            teams_after, _, _ = self._scan_state_unlocked(allow_legacy_models=True)
            return teams_after[clean_team]

    def get_team(self, slug: str) -> Optional[Dict[str, Any]]:
        clean = validate_slug(slug, "team slug")
        with self._lock(exclusive=False):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            return teams_by_slug.get(clean)

    def set_team_lifespan(
        self,
        team_slug: str,
        lifespan: Optional[str] = None,
        archived: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Configure a team's lifespan ('permanent' | 'ephemeral') and optional archived state."""
        clean_team = validate_slug(team_slug, "team slug")
        clean_lifespan: Optional[str] = None
        if lifespan is not None:
            clean_lifespan = lifespan.strip().lower()
            if clean_lifespan not in VALID_TEAM_LIFESPANS:
                raise ValueError(
                    f"Invalid team lifespan '{lifespan}'. Must be one of {sorted(VALID_TEAM_LIFESPANS)}."
                )
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            if archived is True and team_obj["status"] == "active":
                raise ValueError(
                    f"Cannot archive active team '{clean_team}'. Run stop-team first."
                )
            manifest_path = self._abs_from_rel(team_obj["hive_path"]) / "team.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if clean_lifespan is not None:
                if clean_lifespan == DEFAULT_TEAM_LIFESPAN:
                    manifest.pop("lifespan", None)
                else:
                    manifest["lifespan"] = clean_lifespan
            if archived is True:
                manifest["archived"] = True
            elif archived is False:
                manifest.pop("archived", None)
            manifest["updated_at"] = iso
            atomic_write_json(manifest_path, manifest)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def set_team_project(
        self,
        team_slug: str,
        project_slug: str = "",
        cascade: bool = False,
    ) -> Dict[str, Any]:
        """Bind or clear a team's project (optionally cascading to descendant child teams)."""
        clean_team = validate_slug(team_slug, "team slug")
        clean_project = (
            validate_slug(project_slug, "project slug")
            if (project_slug or "").strip()
            else ""
        )
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            if clean_project and clean_project not in projects_by_slug:
                raise ValueError(f"Project '{clean_project}' does not exist.")

            target_slugs = (
                [clean_team, *self._get_descendant_slugs(teams_by_slug, clean_team)]
                if cascade
                else [clean_team]
            )
            for t_slug in target_slugs:
                t_dir = self._abs_from_rel(teams_by_slug[t_slug]["hive_path"])
                t_manifest_path = t_dir / "team.json"
                t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                if clean_project:
                    t_manifest["project"] = clean_project
                else:
                    t_manifest.pop("project", None)
                t_manifest["updated_at"] = iso
                atomic_write_json(t_manifest_path, t_manifest)

            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def list_teams(
        self,
        status: Optional[str] = None,
        project: Optional[str] = None,
        lifespan: Optional[str] = None,
        include_archived: bool = False,
        archived_only: bool = False,
    ) -> List[Dict[str, Any]]:
        if status:
            st = status.strip().lower()
            if st not in VALID_TEAM_STATUSES:
                raise ValueError(f"Invalid status '{status}'.")
        else:
            st = None

        clean_project = (
            validate_slug(project, "project slug") if (project or "").strip() else None
        )
        clean_lifespan: Optional[str] = None
        if lifespan:
            clean_lifespan = lifespan.strip().lower()
            if clean_lifespan not in VALID_TEAM_LIFESPANS:
                raise ValueError(f"Invalid team lifespan '{lifespan}'.")

        with self._lock(exclusive=False):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            teams: List[Dict[str, Any]] = []
            for t in teams_by_slug.values():
                if archived_only:
                    if not t.get("archived", False):
                        continue
                elif not include_archived and t.get("archived", False):
                    continue
                if st is not None and t["status"] != st:
                    continue
                if clean_project is not None and t.get("project") != clean_project:
                    continue
                if clean_lifespan is not None and t.get("lifespan") != clean_lifespan:
                    continue
                teams.append(t)
            teams.sort(key=lambda item: (item["layer"], item["slug"]))
            return teams

    def get_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        aid = normalize_agent_id(agent_id)
        with self._lock(exclusive=False):
            _, agents_by_id, _ = self._scan_state_unlocked()
            return agents_by_id.get(aid)

    def list_agents(
        self, team_slug: Optional[str] = None, status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        clean_team = validate_slug(team_slug, "team slug") if team_slug else None
        if status:
            st = status.strip().lower()
            if st not in VALID_AGENT_STATUSES:
                raise ValueError(f"Invalid status '{status}'.")
        else:
            st = None

        with self._lock(exclusive=False):
            _, agents_by_id, _ = self._scan_state_unlocked()
            items = [
                a
                for a in agents_by_id.values()
                if (clean_team is None or a["team_slug"] == clean_team)
                and (st is None or a["status"] == st)
            ]
            items.sort(
                key=lambda r: (
                    0 if r["agent_id"] == PRIME_ID else 1,
                    r["team_slug"] or "",
                    0 if r["role"] == "lead" else 1,
                    r["role"],
                )
            )
            return items

    # ------------------------------------------------------------------
    # Lifecycle Operations: Directory, Render-Spawn, Activate, Disable, Remove
    # ------------------------------------------------------------------

    def set_campaign(self, team_slug: str, state: str) -> Dict[str, Any]:
        """Set team campaign mode ('active' or 'off') for safety cron activation."""
        clean_team = validate_slug(team_slug, "team slug")
        st = state.strip().lower()
        if st in ("on", "active", "true", "1"):
            target_state = "active"
        elif st in ("off", "inactive", "false", "0"):
            target_state = "off"
        else:
            raise ValueError(f"Invalid campaign state '{state}'. Expected 'on' or 'off'.")

        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            manifest_path = self._abs_from_rel(team_obj["hive_path"]) / "team.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["campaign"] = target_state
            manifest["updated_at"] = now_iso()
            atomic_write_json(manifest_path, manifest)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def directory(
        self,
        agent_id: Optional[str] = None,
        team_slug: Optional[str] = None,
        owns: Optional[str] = None,
        include_all: bool = False,
        no_probe: bool = False,
    ) -> Any:
        with self._lock(exclusive=False):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()

        clean_aid = normalize_agent_id(agent_id) if agent_id else None
        if clean_aid and clean_aid not in agents_by_id:
            raise ValueError(f"Agent '{clean_aid}' is not registered.")

        clean_team = validate_slug(team_slug, "team slug") if team_slug else None
        clean_owns = owns.strip().lower() if owns else None

        probe_team = clean_team or (
            clean_aid.split("/", 1)[0] if clean_aid and "/" in clean_aid else None
        )
        skip_probe = no_probe or (clean_aid == PRIME_ID and not clean_team)
        liveness_map: Dict[str, str] = {}
        probe_error: Optional[str] = None
        if not skip_probe:
            try:
                probe_res = self.probe_liveness(team_slug=probe_team)
                for a_id, p_info in probe_res.get("agents", {}).items():
                    liveness_map[a_id] = p_info.get("state", "unknown")
            except Exception as exc:
                probe_error = str(exc)

        prime_info = agents_by_id.get(PRIME_ID)

        results: List[Dict[str, Any]] = []

        for aid, agent in agents_by_id.items():
            t_slug = agent.get("team_slug")
            team = teams_by_slug.get(t_slug) if t_slug else None

            if clean_aid and aid != clean_aid:
                continue
            if clean_team and t_slug != clean_team:
                continue
            if team and team.get("archived", False) and not clean_aid and not clean_team:
                continue
            if not include_all and not clean_aid and agent.get("status") != "active":
                continue

            if clean_owns:
                charter_texts = [
                    agent.get("responsibilities", ""),
                    agent.get("title", ""),
                ]
                if team:
                    charter_texts.append(team.get("mission", ""))
                matched = any(clean_owns in txt.lower() for txt in charter_texts)
                if not matched:
                    continue

            superior: Optional[str] = None
            superior_status: Optional[str] = None
            superior_disabled: bool = False
            fallback_to_prime: bool = False
            prime_fallback: Optional[Dict[str, Any]] = None

            if aid == PRIME_ID:
                superior = "user"
                superior_status = "active"
                campaign = "off"
            elif agent["role"] == "lead":
                campaign = team.get("campaign", "off") if team else "off"
                if team and team.get("parent_team"):
                    parent_lead = f"{team['parent_team']}/lead"
                    parent_agent = agents_by_id.get(parent_lead)
                    superior = parent_lead
                    superior_status = parent_agent.get("status") if parent_agent else "disabled"
                    superior_disabled = bool(superior_status != "active")
                    fallback_to_prime = superior_disabled
                    prime_fallback = prime_info if fallback_to_prime else None
                else:
                    superior = PRIME_ID
                    prime_status = prime_info.get("status") if prime_info else "disabled"
                    superior_status = prime_status
                    superior_disabled = bool(prime_status != "active")
                    fallback_to_prime = False
                    prime_fallback = prime_info if superior_disabled else None
            else:
                campaign = team.get("campaign", "off") if team else "off"
                lead_id = f"{t_slug}/lead"
                lead_agent = agents_by_id.get(lead_id)
                superior = lead_id
                superior_status = lead_agent.get("status") if lead_agent else "disabled"
                superior_disabled = bool(superior_status != "active")
                fallback_to_prime = superior_disabled
                prime_fallback = prime_info if fallback_to_prime else None

            if agent.get("status") == "active":
                if aid == PRIME_ID:
                    running = "alive"
                else:
                    running = liveness_map.get(aid, "unknown")
            else:
                running = "gone"

            active_child_teams = (
                sum(1 for c in team.get("child_teams", []) if c.get("status") == "active")
                if team and agent.get("role") == "lead"
                else 0
            )
            entry = {
                "active_child_teams": active_child_teams,
                "agent_id": aid,
                "team": t_slug or ("HQ" if aid == PRIME_ID else None),
                "role": agent.get("role", "prime" if aid == PRIME_ID else "unknown"),
                "title": agent.get("title", ""),
                "harness": agent.get("harness", "") or (self.get_prime_harness() if aid == PRIME_ID else ""),
                "swarm_name": swarm_name_for(aid),
                "status": agent.get("status", "disabled"),
                "campaign": campaign,
                "running": running,
                "superior": superior,
                "superior_status": superior_status,
                "superior_disabled": superior_disabled,
                "fallback_to_prime": fallback_to_prime,
                "prime_fallback": prime_fallback,
                "parent_disabled_warning": superior_disabled,
                "mission": team.get("mission", "") if team else "",
                "responsibilities": agent.get("responsibilities", ""),
                "probe_error": probe_error,
            }
            results.append(entry)

        results.sort(
            key=lambda r: (
                0 if r["agent_id"] == PRIME_ID else 1,
                r["team"] or "",
                0 if r["role"] == "lead" else 1,
                r["role"],
            )
        )

        if clean_aid:
            return results[0]
        return results

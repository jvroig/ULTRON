"""Team blueprint discovery, loading, and saving."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

from .constants import BLUEPRINT_TIERS, DEFAULT_MODEL, PRIME_ID
from .fs_io import atomic_write_json, atomic_write_text
from .utils import normalize_model, validate_role_slug, validate_slug


class BlueprintsMixin:
    """Blueprint management methods for UltronCore."""

    def _load_blueprint_dir(self, bp_dir: Path) -> Dict[str, Any]:
        manifest_path = bp_dir / "blueprint.json"
        if not manifest_path.is_file():
            raise ValueError(f"Blueprint directory '{bp_dir}' is missing 'blueprint.json'.")
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Corrupt JSON in '{manifest_path}': {exc}") from exc

        slug = validate_slug(str(raw.get("slug", bp_dir.name)), "blueprint slug")
        if slug != bp_dir.name:
            raise ValueError(
                f"Blueprint folder '{bp_dir.name}' mismatches blueprint.json slug '{slug}'."
            )
        roles_raw = raw.get("roles", [])
        if not isinstance(roles_raw, list) or not roles_raw:
            raise ValueError(f"Blueprint '{slug}' must define a non-empty 'roles' list.")

        roles: List[Dict[str, Any]] = []
        seen_roles: Set[str] = set()
        for r in roles_raw:
            r_slug = validate_role_slug(str(r.get("role", "")))
            if r_slug in seen_roles:
                raise ValueError(f"Duplicate role '{r_slug}' in blueprint '{slug}'.")
            seen_roles.add(r_slug)
            r_tier = str(r.get("recommended_tier", "medium")).strip().lower()
            if r_tier not in BLUEPRINT_TIERS:
                raise ValueError(
                    f"Invalid recommended_tier '{r.get('recommended_tier')}' in role '{r_slug}' "
                    f"of blueprint '{slug}'. Must be one of {list(BLUEPRINT_TIERS)}."
                )
            tmpl_rel = str(r.get("template", f"roles/{r_slug}.md.tmpl")).strip()
            tmpl_path = (bp_dir / tmpl_rel).resolve()
            if not tmpl_path.is_file():
                raise ValueError(
                    f"Blueprint '{slug}' role '{r_slug}' is missing template file '{tmpl_rel}'."
                )
            roles.append(
                {
                    "mcp_tools": bool(r.get("mcp_tools", True)),
                    "recommended_tier": r_tier,
                    "responsibilities": str(r.get("responsibilities", "")).strip(),
                    "role": r_slug,
                    "template": tmpl_rel,
                    "title": str(r.get("title", r_slug)).strip(),
                    "write_tools": bool(r.get("write_tools", True)),
                }
            )
        if "lead" not in seen_roles:
            raise ValueError(f"Blueprint '{slug}' must include a 'lead' role.")

        team_tmpl = bp_dir / "team_agents.md.tmpl"
        if not team_tmpl.is_file():
            raise ValueError(
                f"Blueprint '{slug}' is missing 'team_agents.md.tmpl'."
            )

        return {
            "blueprint_path": str(bp_dir),
            "description": str(raw.get("description", "")).strip(),
            "name": str(raw.get("name", slug)).strip(),
            "role_names": [r["role"] for r in roles],
            "roles": roles,
            "slug": slug,
            "when_to_use": str(raw.get("when_to_use", "")).strip(),
            "workflow_summary": str(raw.get("workflow_summary", "")).strip(),
        }

    def list_blueprints(self) -> List[Dict[str, Any]]:
        by_slug: Dict[str, Dict[str, Any]] = {}
        search_dirs = [self._builtin_blueprints_dir]
        if self.blueprints_dir != self._builtin_blueprints_dir:
            search_dirs.append(self.blueprints_dir)
        for root_dir in search_dirs:
            if not root_dir.is_dir():
                continue
            for child in sorted(root_dir.iterdir()):
                if (
                    child.is_dir()
                    and not child.name.startswith(".")
                    and (child / "blueprint.json").is_file()
                ):
                    bp = self._load_blueprint_dir(child)
                    by_slug[bp["slug"]] = bp
        return [by_slug[k] for k in sorted(by_slug)]

    def get_blueprint(self, blueprint_slug: str) -> Dict[str, Any]:
        clean = validate_slug(blueprint_slug, "blueprint slug")
        for root_dir in (self.blueprints_dir, self._builtin_blueprints_dir):
            bp_dir = root_dir / clean
            if bp_dir.is_dir() and (bp_dir / "blueprint.json").is_file():
                return self._load_blueprint_dir(bp_dir)
        available = [b["slug"] for b in self.list_blueprints()]
        raise ValueError(
            f"Blueprint '{clean}' not found in '{self.blueprints_dir}'. Available: {available}"
        )

    def save_blueprint(
        self,
        team_slug: str,
        blueprint_slug: str,
        name: str,
        description: str,
        when_to_use: str = "",
        workflow_summary: str = "",
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        """Export an existing Hive team's roster and charters into a reusable blueprint."""
        clean_team = validate_slug(team_slug, "team slug")
        clean_bp = validate_slug(blueprint_slug, "blueprint slug")
        clean_name = name.strip()
        clean_desc = description.strip()
        if not clean_name:
            raise ValueError("Blueprint name cannot be empty.")
        if not clean_desc:
            raise ValueError("Blueprint description cannot be empty.")

        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team = teams_by_slug.get(clean_team)
            if not team:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            bp_dir = self.blueprints_dir / clean_bp
            if bp_dir.exists() and not overwrite:
                raise ValueError(
                    f"Blueprint '{clean_bp}' already exists at '{bp_dir}'. Pass --overwrite to replace."
                )

            (bp_dir / "roles").mkdir(parents=True, exist_ok=True)
            team_dir = self._abs_from_rel(team["hive_path"])
            team_agents_src = (team_dir / "AGENTS.md").read_text(encoding="utf-8")

            # Parameterize team-specific literals back to template tokens
            target_display = team["target_repo"] or "Local ULTRON Repository (default)"
            parent_display = team["parent_team"] or f"{PRIME_ID} (Layer 1 root)"
            team_tmpl = (
                team_agents_src.replace(team["name"], "{{TEAM_NAME}}")
                .replace(team["mission"], "{{TEAM_MISSION}}")
                .replace(team["hive_path"], "{{HIVE_PATH}}")
                .replace(
                    f"- **Parent Team:** `{parent_display}`",
                    "- **Parent Team:** `{{PARENT_TEAM_DISPLAY}}`",
                )
                .replace(
                    f"- **Target Project Repository:** `{target_display}`",
                    "- **Target Project Repository:** `{{TARGET_REPO_DISPLAY}}`",
                )
                .replace(clean_team, "{{TEAM_SLUG}}")
            )
            (bp_dir / "team_agents.md.tmpl").write_text(team_tmpl, encoding="utf-8")

            bp_roles: List[Dict[str, Any]] = []
            for r in team["roles"]:
                r_slug = r["role"]
                r_dir = self._abs_from_rel(r["role_path"])
                r_ws_rel = self._rel_posix(r_dir / "workspace")
                r_src = (r_dir / "AGENTS.md").read_text(encoding="utf-8")
                r_tmpl = (
                    r_src.replace(r["title"], "{{ROLE_TITLE}}")
                    .replace(r["agent_id"], "{{AGENT_ID}}")
                    .replace(team["name"], "{{TEAM_NAME}}")
                    .replace(r_ws_rel, "{{ROLE_WORKSPACE_PATH}}")
                    .replace(r["responsibilities"], "{{RESPONSIBILITIES}}")
                    .replace(clean_team, "{{TEAM_SLUG}}")
                )
                rel_tmpl_path = f"roles/{r_slug}.md.tmpl"
                (bp_dir / rel_tmpl_path).write_text(r_tmpl, encoding="utf-8")
                bp_roles.append(
                    {
                        "mcp_tools": bool(r["mcp_tools"]),
                        "recommended_tier": "medium",
                        "responsibilities": r["responsibilities"],
                        "role": r_slug,
                        "template": rel_tmpl_path,
                        "title": r["title"],
                        "write_tools": bool(r["write_tools"]),
                    }
                )

            manifest = {
                "description": clean_desc,
                "name": clean_name,
                "roles": bp_roles,
                "slug": clean_bp,
                "when_to_use": when_to_use.strip() or f"Reusable team blueprint exported from '{clean_team}'.",
                "workflow_summary": workflow_summary.strip(),
            }
            atomic_write_json(bp_dir / "blueprint.json", manifest)
            return self._load_blueprint_dir(bp_dir)

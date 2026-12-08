"""UltronCore engine composition, integrity verification, and stats."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

from .board import BoardMixin
from .blueprints import BlueprintsMixin
from .constants import DEFAULT_TEAM_LIFESPAN, PRIME_ID, VALID_AGENT_STATUSES
from .decisions import DecisionsMixin
from .lifecycle import LifecycleMixin
from .model_prefs import ModelPrefsMixin
from .projects import ProjectsMixin
from .state import StateBase
from .teams import TeamsMixin
from .utils import normalize_agent_id
from .worktrees import WorktreesMixin


class UltronCore(
    StateBase,
    ProjectsMixin,
    BlueprintsMixin,
    ModelPrefsMixin,
    WorktreesMixin,
    TeamsMixin,
    LifecycleMixin,
    BoardMixin,
    DecisionsMixin,
):
    """Pure Git-native org registry, Hive scaffolder, lifecycle coordinator, and JSONL board."""

    def verify(self, prune_orphans: bool = False) -> Dict[str, Any]:
        """Validate integrity of Hive manifests, runtime sessions, JSONL threads, and .gitattributes."""
        with self._lock(exclusive=prune_orphans):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)
            for p_slug, p_obj in projects_by_slug.items():
                for rel in p_obj.get("relationships", []):
                    if rel["target"] not in projects_by_slug:
                        raise ValueError(
                            f"Project '{p_slug}' references unknown relationship target '{rel['target']}'."
                        )
            for slug, t_obj in teams_by_slug.items():
                if t_obj.get("project_missing"):
                    raise ValueError(
                        f"Team '{slug}' references missing project '{t_obj['project']}'."
                    )
                if f"{slug}/lead" not in agents_by_id:
                    raise ValueError(f"Team '{slug}' is missing required role '{slug}/lead'.")
                t_dir = self._abs_from_rel(t_obj["hive_path"])
                if not (t_dir / "AGENTS.md").is_file():
                    raise ValueError(f"Team '{slug}' is missing '{t_obj['hive_path']}/AGENTS.md'.")

            orphan_ids: List[str] = []
            for s_aid, s_entry in list(sessions["agents"].items()):
                norm_s_aid = normalize_agent_id(s_aid)
                if not isinstance(s_entry, dict):
                    raise ValueError(
                        f"Invalid runtime session entry for '{s_aid}': expected JSON object."
                    )
                s_status = str(s_entry.get("status", "disabled")).strip().lower()
                if s_status not in VALID_AGENT_STATUSES:
                    raise ValueError(
                        f"Invalid runtime status '{s_status}' for '{s_aid}' in sessions.json."
                    )
                s_cid = str(s_entry.get("conversation_id", "")).strip()
                if s_status == "active" and not s_cid:
                    raise ValueError(
                        f"Runtime session '{s_aid}' has status='active' with empty conversation_id."
                    )
                if norm_s_aid != PRIME_ID and norm_s_aid not in agents_by_id:
                    orphan_ids.append(s_aid)

            pruned_orphans: List[str] = []
            if orphan_ids:
                if prune_orphans:
                    for oid in orphan_ids:
                        sessions["agents"].pop(oid, None)
                    self._write_sessions_unlocked(sessions)
                    pruned_orphans = sorted(orphan_ids)
                else:
                    raise ValueError(
                        f"Found orphan runtime session(s) not present in Hive: {sorted(orphan_ids)}. "
                        f"Run 'verify --prune-orphans' to clean."
                    )

            threads = self._load_all_threads_unlocked()
            gitattr = self.threads_dir / ".gitattributes"
            has_union = (
                gitattr.is_file()
                and "merge=union" in gitattr.read_text(encoding="utf-8")
            )
            if not has_union:
                raise ValueError(
                    f"Missing '*.jsonl merge=union' in '{gitattr}'."
                )

            decisions = self._load_all_decisions_unlocked()
            if self.decisions_dir.is_dir():
                d_gitattr = self.decisions_dir / ".gitattributes"
                if not d_gitattr.is_file() or "merge=union" not in d_gitattr.read_text(encoding="utf-8"):
                    raise ValueError(
                        f"Missing '*.jsonl merge=union' in '{d_gitattr}'."
                    )

            if self.model_preferences_file.is_file():
                self._read_model_preferences_unlocked()

            return {
                "agents": len(agents_by_id),
                "decisions": len(decisions),
                "gitattributes_union_merge": has_union,
                "ok": True,
                "orphan_sessions": 0,
                "posts": sum(t["post_count"] for t in threads),
                "projects": len(projects_by_slug),
                "pruned_orphan_sessions": pruned_orphans,
                "teams": len(teams_by_slug),
                "threads": len(threads),
            }

    def get_stats(self) -> Dict[str, Any]:
        with self._lock(exclusive=False):
            teams_by_slug, agents_by_id, _ = self._scan_state_unlocked()
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)
            threads = self._load_all_threads_unlocked()
            decisions = self._load_all_decisions_unlocked()

        vis_counts: Dict[str, int] = {}
        cat_counts: Dict[str, int] = {}
        status_counts: Dict[str, int] = {}
        total_posts = 0
        for t in threads:
            total_posts += t["post_count"]
            vis_counts[t["visibility"]] = vis_counts.get(t["visibility"], 0) + 1
            cat_counts[t["category"]] = cat_counts.get(t["category"], 0) + 1
            status_counts[t["status"]] = status_counts.get(t["status"], 0) + 1

        non_archived_teams = [
            t for t in teams_by_slug.values() if not t.get("archived", False)
        ]
        return {
            "active_agents": sum(1 for a in agents_by_id.values() if a["status"] == "active"),
            "active_teams": sum(1 for t in non_archived_teams if t["status"] == "active"),
            "archived_teams": sum(1 for t in teams_by_slug.values() if t.get("archived", False)),
            "categories": cat_counts,
            "decisions_dir": str(self.decisions_dir),
            "ephemeral_teams": sum(1 for t in non_archived_teams if t.get("lifespan") == "ephemeral"),
            "hive_dir": str(self.hive_dir),
            "pending_decisions": sum(1 for d in decisions if d["review_status"] == "pending_review"),
            "permanent_teams": sum(1 for t in non_archived_teams if t.get("lifespan", DEFAULT_TEAM_LIFESPAN) == "permanent"),
            "projects_dir": str(self.projects_dir),
            "repo_root": str(self.repo_root),
            "sessions_file": str(self.sessions_file),
            "statuses": status_counts,
            "threads_dir": str(self.threads_dir),
            "total_agents": len(agents_by_id),
            "total_decisions": len(decisions),
            "total_posts": total_posts,
            "total_projects": len(projects_by_slug),
            "total_teams": len(non_archived_teams),
            "total_threads": len(threads),
            "visibilities": vis_counts,
        }

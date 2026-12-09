"""Core state paths, file locking, sessions.json R/W, and Hive directory scanner."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
from typing import Any, Dict, Iterator, List, Mapping, Optional, Set, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from .adapters import HARNESS_ADAPTERS, resolve_harness_or_blank
from .constants import (
    BLUEPRINT_TIERS,
    CORE_DIR,
    DEFAULT_MODEL,
    DEFAULT_REPO_ROOT,
    DEFAULT_TEAM_LIFESPAN,
    LEGACY_MODEL_ALIAS_NAMES,
    MODEL_PREFS_ENV,
    PRIME_ID,
    SESSIONS_BACKUP_COUNT,
    TEMPLATES_DIR,
    VALID_AGENT_STATUSES,
    VALID_TEAM_LIFESPANS,
    VALID_TEAM_STATUSES,
    VALID_WORKSPACES,
)
from .fs_io import _fsync_dir, atomic_write_json
from .utils import normalize_model, now_iso, swarm_name_for, validate_role_slug, validate_slug


class StateBase:
    """Base state management, locking, sessions persistence, and Hive scanning."""

    def __init__(
        self,
        repo_root: Optional[Path | str] = None,
        hive_dir: Optional[Path | str] = None,
        threads_dir: Optional[Path | str] = None,
        runtime_dir: Optional[Path | str] = None,
        templates_dir: Optional[Path | str] = None,
        projects_dir: Optional[Path | str] = None,
        decisions_dir: Optional[Path | str] = None,
        model_preferences_file: Optional[Path | str] = None,
    ) -> None:
        env_root = os.environ.get("ULTRON_REPO_ROOT")
        self.repo_root = Path(repo_root or env_root or DEFAULT_REPO_ROOT).resolve()
        default_core = self.repo_root / "ultron" / "core"
        default_hive = self.repo_root / "ultron" / "hive"

        self.hive_dir = Path(
            hive_dir or os.environ.get("ULTRON_HIVE_DIR") or default_hive
        ).resolve()
        self.threads_dir = Path(
            threads_dir or os.environ.get("ULTRON_THREADS_DIR") or (default_core / "threads")
        ).resolve()
        self.runtime_dir = Path(
            runtime_dir or os.environ.get("ULTRON_RUNTIME_DIR") or (default_core / ".runtime")
        ).resolve()
        self.sessions_file = self.runtime_dir / "sessions.json"
        self.lock_file = self.runtime_dir / ".lock"
        self.templates_dir = Path(templates_dir or TEMPLATES_DIR).resolve()
        self.projects_dir = Path(
            projects_dir or os.environ.get("ULTRON_PROJECTS_DIR") or (default_core / "projects")
        ).resolve()
        self.decisions_dir = Path(
            decisions_dir or os.environ.get("ULTRON_DECISIONS_DIR") or (default_core / "decisions")
        ).resolve()
        self.blueprints_dir = Path(
            os.environ.get("ULTRON_BLUEPRINTS_DIR") or (default_core / "blueprints")
        ).resolve()
        self._builtin_blueprints_dir = (CORE_DIR / "blueprints").resolve()
        self.model_preferences_file = Path(
            model_preferences_file
            or os.environ.get(MODEL_PREFS_ENV)
            or (default_core / "model_preferences.json")
        ).resolve()

        self.hive_dir.mkdir(parents=True, exist_ok=True)
        self.threads_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)

        # Ensure threads/.gitattributes exists so *.jsonl merges union-style automatically
        gitattr = self.threads_dir / ".gitattributes"
        if not gitattr.exists():
            gitattr.write_text(
                "# Union-merge append-only JSONL thread logs across Git branches without conflict\n"
                "*.jsonl merge=union\n",
                encoding="utf-8",
            )

    def _rel_posix(self, path: Path) -> str:
        resolved = path.resolve()
        try:
            return resolved.relative_to(self.repo_root).as_posix()
        except ValueError as exc:
            raise ValueError(
                f"Path '{resolved}' lies outside ULTRON repo root '{self.repo_root}'."
            ) from exc

    def _abs_from_rel(self, rel_posix: str) -> Path:
        candidate = (self.repo_root / Path(rel_posix)).resolve()
        try:
            candidate.relative_to(self.repo_root)
        except ValueError as exc:
            raise ValueError(
                f"Stored relative path '{rel_posix}' escapes repo root '{self.repo_root}'."
            ) from exc
        return candidate

    def _resolve_target_repo(self, raw_target: str) -> str:
        """Resolve an optional external target repository path (~, relative, or absolute) to an absolute path string."""
        cleaned = (raw_target or "").strip()
        if not cleaned:
            return ""
        expanded = Path(cleaned).expanduser()
        if expanded.is_absolute():
            return str(expanded.resolve())
        return str((self.repo_root / expanded).resolve())

    def _load_template(self, filename: str) -> str:
        tpath = self.templates_dir / filename
        if not tpath.is_file():
            raise FileNotFoundError(f"Missing ULTRON template file: {tpath}")
        return tpath.read_text(encoding="utf-8")

    @contextmanager
    def _lock(self, exclusive: bool = True) -> Iterator[None]:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        with open(self.lock_file, "a+", encoding="utf-8") as lf:
            if fcntl is not None:
                mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
                fcntl.flock(lf.fileno(), mode)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    # ------------------------------------------------------------------
    # Ephemeral Runtime Session State (.runtime/sessions.json)
    # ------------------------------------------------------------------

    def _read_sessions_unlocked(self) -> Dict[str, Dict[str, Any]]:
        if not self.sessions_file.is_file():
            return {"agents": {}}
        try:
            raw = json.loads(self.sessions_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Corrupt runtime session file '{self.sessions_file}': {exc}"
            ) from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("agents", {}), dict):
            raise ValueError(f"Invalid schema in '{self.sessions_file}'.")
        return {"agents": dict(raw.get("agents", {}))}

    def _write_sessions_unlocked(self, sessions: Mapping[str, Any]) -> None:
        if self.sessions_file.is_file():
            backups_dir = self.runtime_dir / "sessions-backups"
            backups_dir.mkdir(parents=True, exist_ok=True)
            for i in range(SESSIONS_BACKUP_COUNT - 1, 0, -1):
                src = backups_dir / f"sessions.json.bak.{i}"
                if src.is_file():
                    os.replace(src, backups_dir / f"sessions.json.bak.{i + 1}")
            raw_bytes = self.sessions_file.read_bytes()
            bak1 = backups_dir / "sessions.json.bak.1"
            tmp_bak = backups_dir / f".sessions.json.bak.1.tmp.{os.getpid()}.{os.urandom(3).hex()}"
            try:
                with open(tmp_bak, "wb") as bf:
                    bf.write(raw_bytes)
                    bf.flush()
                    os.fsync(bf.fileno())
                os.replace(tmp_bak, bak1)
                _fsync_dir(backups_dir)
            finally:
                if tmp_bak.exists():
                    try:
                        tmp_bak.unlink()
                    except OSError:
                        pass
        atomic_write_json(self.sessions_file, {"agents": dict(sessions.get("agents", {}))})

    # ------------------------------------------------------------------
    # Recursive N-Layer Hive Discovery (team.json & role.json)
    # ------------------------------------------------------------------

    @staticmethod
    def _read_manifest_model(
        raw_val: Any, context: str, allow_legacy_models: bool
    ) -> str:
        if allow_legacy_models:
            cleaned = str(raw_val or DEFAULT_MODEL).strip().lower()
            if cleaned in BLUEPRINT_TIERS or cleaned in LEGACY_MODEL_ALIAS_NAMES:
                return cleaned
        return normalize_model(raw_val, context)

    def _scan_state_unlocked(
        self,
        allow_legacy_models: bool = False,
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        """
        Walk ultron/hive/ recursively to load all persistent teams and roles,
        and overlay ephemeral session bindings/statuses from .runtime/sessions.json.
        Returns (teams_by_slug, agents_by_id, sessions_data).
        """
        sessions = self._read_sessions_unlocked()
        live_agents = sessions["agents"]
        projects_by_slug = self._scan_projects_unlocked()

        teams_by_slug: Dict[str, Dict[str, Any]] = {}
        agents_by_id: Dict[str, Dict[str, Any]] = {}

        # Include ULTRON PRIME if registered in runtime sessions
        if PRIME_ID in live_agents:
            p_sess = live_agents[PRIME_ID]
            cid = str(p_sess.get("conversation_id", "")).strip()
            p_status = "active" if cid and p_sess.get("status") == "active" else "disabled"
            reg_at = str(p_sess.get("registered_at") or now_iso())
            seen_at = str(p_sess.get("last_seen") or reg_at)
            agents_by_id[PRIME_ID] = {
                "agent_id": PRIME_ID,
                "conversation_id": cid if p_status == "active" else "",
                "last_seen": seen_at,
                "mcp_tools": True,
                "model": "inherit",
                "registered_at": reg_at,
                "responsibilities": "Ultimate Leader of Teams, Roles, and Operational Nodes",
                "role": "prime",
                "role_path": "ultron/core",
                "status": p_status,
                "swarm_name": swarm_name_for(PRIME_ID),
                "harness": str(p_sess.get("harness", "")) if p_status == "active" else "",
                "target_repo": "",
                "target_repo_abs": "",
                "team_slug": None,
                "title": "ULTRON PRIME",
                "write_tools": True,
            }

        def walk_team_dir(team_dir: Path, expected_parent: Optional[str], lineage: List[str]) -> None:
            t_manifest = team_dir / "team.json"
            if not t_manifest.is_file():
                return
            try:
                raw_t = json.loads(t_manifest.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupt JSON in '{t_manifest}': {exc}") from exc

            slug = validate_slug(str(raw_t.get("slug", "")), "team slug")
            if slug != team_dir.name:
                raise ValueError(
                    f"Team directory '{team_dir.name}' mismatches team.json slug '{slug}'."
                )
            if slug in teams_by_slug:
                raise ValueError(
                    f"Duplicate team slug '{slug}' detected across Hive ('{t_manifest}')."
                )

            stored_parent = (raw_t.get("parent_team") or "").strip().lower() or None
            if stored_parent != expected_parent:
                raise ValueError(
                    f"Team '{slug}' parent_team '{stored_parent}' mismatches directory parent '{expected_parent}'."
                )

            model = self._read_manifest_model(
                raw_t.get("default_model", DEFAULT_MODEL),
                f"'{t_manifest}'",
                allow_legacy_models,
            )
            ws = str(raw_t.get("workspace_mode") or "inherit").strip().lower()
            if ws not in VALID_WORKSPACES:
                raise ValueError(f"Invalid workspace_mode '{ws}' in '{t_manifest}'.")
            team_harness = str(raw_t.get("harness") or "").strip()
            if team_harness and team_harness not in HARNESS_ADAPTERS:
                raise ValueError(f"Invalid harness '{team_harness}' in '{t_manifest}'.")

            lifespan = (
                str(raw_t.get("lifespan") or DEFAULT_TEAM_LIFESPAN).strip().lower()
                or DEFAULT_TEAM_LIFESPAN
            )
            if lifespan not in VALID_TEAM_LIFESPANS:
                raise ValueError(f"Invalid lifespan '{lifespan}' in '{t_manifest}'.")
            archived = bool(raw_t.get("archived", False))

            raw_project = str(raw_t.get("project") or "").strip().lower()
            inherited_project = (
                teams_by_slug[expected_parent]["project"]
                if expected_parent and expected_parent in teams_by_slug
                else ""
            )
            team_project = raw_project or inherited_project
            resolved_proj_obj = projects_by_slug.get(team_project) if team_project else None
            effective_proj_repo = (
                resolved_proj_obj["effective_target_path"] if resolved_proj_obj else ""
            )
            project_missing = bool(team_project and team_project not in projects_by_slug)

            curr_lineage = [*lineage, slug]
            hive_rel = self._rel_posix(team_dir)
            created_at = str(raw_t.get("created_at") or now_iso())
            updated_at = str(raw_t.get("updated_at") or created_at)
            raw_target_repo = str(raw_t.get("target_repo") or "").strip()
            inherited_target_repo = (
                teams_by_slug[expected_parent]["target_repo"]
                if expected_parent and expected_parent in teams_by_slug
                else ""
            )
            team_target_repo = (
                raw_target_repo or effective_proj_repo or inherited_target_repo
            )
            team_target_repo_abs = self._resolve_target_repo(team_target_repo)

            # Load flat intra-team roles under roles/*/role.json
            roles_root = team_dir / "roles"
            team_roles: List[Dict[str, Any]] = []
            if roles_root.is_dir():
                for role_dir in sorted(roles_root.iterdir()):
                    if not role_dir.is_dir() or role_dir.name.startswith("."):
                        continue
                    r_manifest = role_dir / "role.json"
                    if not r_manifest.is_file():
                        continue
                    try:
                        raw_r = json.loads(r_manifest.read_text(encoding="utf-8"))
                    except json.JSONDecodeError as exc:
                        raise ValueError(f"Corrupt JSON in '{r_manifest}': {exc}") from exc

                    r_slug = validate_role_slug(str(raw_r.get("role", role_dir.name)))
                    if r_slug != role_dir.name:
                        raise ValueError(
                            f"Role directory '{role_dir.name}' mismatches role.json role '{r_slug}'."
                        )
                    aid = f"{slug}/{r_slug}"
                    r_model = self._read_manifest_model(
                        raw_r.get("model") or model,
                        f"'{r_manifest}'",
                        allow_legacy_models,
                    )
                    raw_r_harness = str(raw_r.get("harness") or "").strip()
                    if raw_r_harness and raw_r_harness not in HARNESS_ADAPTERS:
                        raise ValueError(f"Invalid harness '{raw_r_harness}' in '{r_manifest}'.")
                    effective_r_harness = raw_r_harness or team_harness

                    r_reg_at = str(raw_r.get("registered_at") or created_at)
                    sess = live_agents.get(aid, {})
                    cid = str(sess.get("conversation_id", "")).strip()
                    r_status = (
                        "active" if cid and sess.get("status") == "active" else "disabled"
                    )
                    r_seen = str(sess.get("last_seen") or r_reg_at)
                    r_target_repo = (
                        str(raw_r.get("target_repo", "")).strip() or team_target_repo
                    )
                    r_target_repo_abs = self._resolve_target_repo(r_target_repo)

                    role_obj = {
                        "agent_id": aid,
                        "configured_harness": effective_r_harness,
                        "conversation_id": cid if r_status == "active" else "",
                        "last_seen": r_seen,
                        "mcp_tools": bool(raw_r.get("mcp_tools", True)),
                        "model": r_model,
                        "raw_harness": raw_r_harness,
                        "registered_at": r_reg_at,
                        "responsibilities": str(raw_r.get("responsibilities", "")).strip(),
                        "role": r_slug,
                        "role_path": self._rel_posix(role_dir),
                        "status": r_status,
                        "swarm_name": swarm_name_for(aid),
                        "harness": str(sess.get("harness", "")) if r_status == "active" else "",
                        "target_repo": r_target_repo,
                        "target_repo_abs": r_target_repo_abs,
                        "team_slug": slug,
                        "title": str(raw_r.get("title") or "").strip(),
                        "write_tools": bool(raw_r.get("write_tools", True)),
                    }
                    agents_by_id[aid] = role_obj
                    team_roles.append(role_obj)

            team_roles.sort(key=lambda r: (0 if r["role"] == "lead" else 1, r["role"]))
            team_status = (
                "active"
                if any(r["status"] == "active" and r["conversation_id"] for r in team_roles)
                else "disabled"
            )

            teams_by_slug[slug] = {
                "archived": archived,
                "blueprint": str(raw_t.get("blueprint") or "").strip(),
                "campaign": str(raw_t.get("campaign") or "off").strip().lower() or "off",
                "created_at": created_at,
                "default_model": model,
                "harness": team_harness,
                "hive_path": hive_rel,
                "layer": len(curr_lineage),
                "lifespan": lifespan,
                "lineage": curr_lineage,
                "mission": str(raw_t.get("mission") or "").strip(),
                "name": str(raw_t.get("name") or slug).strip(),
                "parent_team": expected_parent,
                "project": team_project,
                "project_missing": project_missing,
                "raw_project": raw_project,
                "raw_target_repo": raw_target_repo,
                "roles": team_roles,
                "slug": slug,
                "status": team_status,
                "target_repo": team_target_repo,
                "target_repo_abs": team_target_repo_abs,
                "updated_at": updated_at,
                "workspace_mode": ws,
                "child_teams": [],
            }

            # Recurse into child teams (teams/<child-slug>/team.json)
            children_root = team_dir / "teams"
            if children_root.is_dir():
                for child_dir in sorted(children_root.iterdir()):
                    if child_dir.is_dir() and not child_dir.name.startswith("."):
                        walk_team_dir(child_dir, slug, curr_lineage)

        if self.hive_dir.is_dir():
            for top_dir in sorted(self.hive_dir.iterdir()):
                if top_dir.is_dir() and not top_dir.name.startswith("."):
                    walk_team_dir(top_dir, None, [])

        # Populate child_teams summaries
        for t in sorted(teams_by_slug.values(), key=lambda item: item["slug"]):
            p_slug = t["parent_team"]
            if p_slug and p_slug in teams_by_slug:
                teams_by_slug[p_slug]["child_teams"].append(
                    {"name": t["name"], "slug": t["slug"], "status": t["status"]}
                )

        return teams_by_slug, agents_by_id, sessions

    @staticmethod
    def _get_descendant_slugs(
        teams_by_slug: Mapping[str, Dict[str, Any]], root_slug: str
    ) -> List[str]:
        descendants: List[str] = []
        queue = [root_slug]
        seen: Set[str] = {root_slug}
        while queue:
            curr = queue.pop(0)
            children = sorted(
                t["slug"]
                for t in teams_by_slug.values()
                if t["parent_team"] == curr
            )
            for c_slug in children:
                if c_slug not in seen:
                    seen.add(c_slug)
                    descendants.append(c_slug)
                    queue.append(c_slug)
        return descendants

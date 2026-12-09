"""Project catalog scanning, CRUD, hierarchy, and cross-project relationships."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
from typing import Any, Dict, List, Mapping, Optional, Set

from .constants import VALID_PROJECT_RELATIONS, VALID_PROJECT_STATUSES
from .fs_io import atomic_write_json
from .utils import normalize_project_subpath, now_iso, validate_slug


class ProjectsMixin:
    """Project catalog management methods for UltronCore."""

    @staticmethod
    def _format_project_context_block(
        bound_project: Optional[Mapping[str, Any]],
    ) -> str:
        if not bound_project:
            return ""
        lines: List[str] = ["\n---\n\n## Project Context"]
        lines.append(
            f"- **Assigned Project:** `{bound_project['slug']}` ({bound_project['name']})"
            + (
                f" — `{bound_project['effective_target_path']}`"
                if bound_project.get("effective_target_path")
                else ""
            )
        )
        if bound_project.get("parent_project"):
            lines.append(
                f"- **Project Lineage:** `{' -> '.join(bound_project.get('lineage', []))}`"
            )
        if bound_project.get("relationships"):
            rels = ", ".join(
                f"{r['relation']}:{r['target']}" for r in bound_project["relationships"]
            )
            lines.append(f"- **Project Relationships:** {rels}")
        return "\n".join(lines)

    def _scan_projects_unlocked(
        self, teams_by_slug: Optional[Mapping[str, Dict[str, Any]]] = None
    ) -> Dict[str, Dict[str, Any]]:
        raw_projects: Dict[str, Dict[str, Any]] = {}
        if self.projects_dir.is_dir():
            for p_file in sorted(self.projects_dir.glob("*.json")):
                if p_file.name.startswith("."):
                    continue
                try:
                    raw = json.loads(p_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Corrupt JSON in '{p_file}': {exc}") from exc
                if not isinstance(raw, dict):
                    raise ValueError(f"Invalid schema in '{p_file}': expected JSON object.")
                slug = validate_slug(str(raw.get("slug", "")), "project slug")
                if slug != p_file.stem:
                    raise ValueError(
                        f"Project file '{p_file.name}' mismatches slug '{slug}'."
                    )
                status = str(raw.get("status") or "active").strip().lower() or "active"
                if status not in VALID_PROJECT_STATUSES:
                    raise ValueError(f"Invalid status '{status}' in '{p_file}'.")
                raw_parent = (raw.get("parent_project") or "").strip().lower() or None
                if raw_parent:
                    validate_slug(raw_parent, "parent_project")
                rels_raw = raw.get("relationships", [])
                if not isinstance(rels_raw, list):
                    raise ValueError(f"Invalid relationships list in '{p_file}'.")
                rels: List[Dict[str, str]] = []
                for rel in rels_raw:
                    if not isinstance(rel, dict):
                        raise ValueError(f"Invalid relationship entry in '{p_file}'.")
                    r_type = str(rel.get("relation") or "").strip().lower()
                    if r_type not in VALID_PROJECT_RELATIONS:
                        raise ValueError(
                            f"Invalid relationship type '{r_type}' in '{p_file}'."
                        )
                    r_target = validate_slug(str(rel.get("target") or ""), "relationship target")
                    if r_target == slug:
                        raise ValueError(f"Project '{slug}' cannot link to itself.")
                    rels.append(
                        {
                            "note": str(rel.get("note") or "").strip(),
                            "relation": r_type,
                            "target": r_target,
                        }
                    )
                rels.sort(key=lambda item: (item["relation"], item["target"]))

                raw_projects[slug] = {
                    "created_at": str(raw.get("created_at") or now_iso()),
                    "description": str(raw.get("description") or "").strip(),
                    "name": str(raw.get("name") or slug).strip() or slug,
                    "parent_project": raw_parent,
                    "project_path": self._rel_posix(p_file),
                    "relationships": rels,
                    "repo_path": str(raw.get("repo_path") or "").strip(),
                    "slug": slug,
                    "status": status,
                    "subpath": normalize_project_subpath(str(raw.get("subpath") or "")),
                    "updated_at": str(raw.get("updated_at") or raw.get("created_at") or now_iso()),
                }

        # Validate parent existence + compute cycle-free lineage and cumulative paths
        lineages: Dict[str, List[str]] = {}

        def compute_lineage(slug: str, visiting: Set[str]) -> List[str]:
            if slug in lineages:
                return lineages[slug]
            if slug in visiting:
                raise ValueError(f"Cycle detected in project hierarchy at '{slug}'.")
            visiting.add(slug)
            p_obj = raw_projects[slug]
            parent = p_obj["parent_project"]
            if parent:
                if parent not in raw_projects:
                    raise ValueError(
                        f"Project '{slug}' references missing parent_project '{parent}'."
                    )
                lin = [*compute_lineage(parent, visiting), slug]
            else:
                lin = [slug]
            visiting.remove(slug)
            lineages[slug] = lin
            return lin

        projects_by_slug: Dict[str, Dict[str, Any]] = {}
        for slug in sorted(raw_projects):
            lin = compute_lineage(slug, set())
            base_repo = ""
            segments: List[str] = []
            for anc_slug in lin:
                anc = raw_projects[anc_slug]
                if anc["repo_path"]:
                    base_repo = anc["repo_path"]
                    segments = []
                if anc["subpath"] and base_repo:
                    segments.append(anc["subpath"])
            effective_target = (
                f"{base_repo.rstrip('/\\\\')}/{'/'.join(segments)}"
                if base_repo and segments
                else base_repo
            )
            p_data = dict(raw_projects[slug])
            p_data.update(
                {
                    "effective_repo_path": base_repo,
                    "effective_target_path": effective_target,
                    "layer": len(lin),
                    "lineage": lin,
                    "subprojects": [],
                    "target_path_abs": self._resolve_target_repo(effective_target),
                    "teams": [],
                }
            )
            projects_by_slug[slug] = p_data

        for slug in sorted(projects_by_slug):
            p_obj = projects_by_slug[slug]
            parent = p_obj["parent_project"]
            if parent and parent in projects_by_slug:
                projects_by_slug[parent]["subprojects"].append(
                    {"name": p_obj["name"], "slug": slug, "status": p_obj["status"]}
                )

        if teams_by_slug:
            for t_slug in sorted(teams_by_slug):
                t_obj = teams_by_slug[t_slug]
                p_slug = t_obj.get("project") or ""
                if p_slug and p_slug in projects_by_slug and not t_obj.get("archived", False):
                    projects_by_slug[p_slug]["teams"].append(
                        {
                            "lifespan": t_obj.get("lifespan", "permanent"),
                            "name": t_obj["name"],
                            "slug": t_slug,
                            "status": t_obj["status"],
                        }
                    )

        return projects_by_slug

    @staticmethod
    def _project_descendants(
        projects_by_slug: Mapping[str, Dict[str, Any]], root_slug: str
    ) -> List[str]:
        descendants: List[str] = []
        queue = [root_slug]
        seen: Set[str] = {root_slug}
        while queue:
            curr = queue.pop(0)
            children = sorted(
                s for s, p in projects_by_slug.items() if p["parent_project"] == curr
            )
            for child in children:
                if child not in seen:
                    seen.add(child)
                    descendants.append(child)
                    queue.append(child)
        return descendants

    def create_project(
        self,
        slug: str,
        name: str,
        description: str = "",
        repo_path: str = "",
        subpath: str = "",
        parent_project: Optional[str] = None,
        status: str = "active",
    ) -> Dict[str, Any]:
        clean_slug = validate_slug(slug, "project slug")
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Project name cannot be empty.")
        clean_status = (status or "active").strip().lower()
        if clean_status not in VALID_PROJECT_STATUSES:
            raise ValueError(
                f"Invalid project status '{status}'. Must be one of {sorted(VALID_PROJECT_STATUSES)}."
            )
        clean_subpath = normalize_project_subpath(subpath)
        clean_parent = (
            validate_slug(parent_project, "parent_project")
            if parent_project and parent_project.strip()
            else None
        )
        if clean_parent == clean_slug:
            raise ValueError(f"Project '{clean_slug}' cannot be its own parent.")

        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            projects = self._scan_projects_unlocked(teams_by_slug)
            if clean_slug in projects:
                raise ValueError(f"Project '{clean_slug}' already exists.")
            if clean_parent:
                p_obj = projects.get(clean_parent)
                if not p_obj:
                    raise ValueError(f"Parent project '{clean_parent}' does not exist.")
                if p_obj["status"] == "archived":
                    raise ValueError(
                        f"Cannot attach subproject '{clean_slug}' under archived project '{clean_parent}'."
                    )

            self.projects_dir.mkdir(parents=True, exist_ok=True)
            manifest: Dict[str, Any] = {
                "created_at": iso,
                "description": (description or "").strip(),
                "name": clean_name,
                "parent_project": clean_parent,
                "relationships": [],
                "repo_path": (repo_path or "").strip(),
                "slug": clean_slug,
                "status": clean_status,
                "subpath": clean_subpath,
                "updated_at": iso,
            }
            atomic_write_json(self.projects_dir / f"{clean_slug}.json", manifest)
            return self._scan_projects_unlocked(teams_by_slug)[clean_slug]

    def update_project(
        self,
        slug: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        repo_path: Optional[str] = None,
        subpath: Optional[str] = None,
        parent_project: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_slug = validate_slug(slug, "project slug")
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            projects = self._scan_projects_unlocked(teams_by_slug)
            existing = projects.get(clean_slug)
            if not existing:
                raise ValueError(f"Project '{clean_slug}' does not exist.")

            p_file = self.projects_dir / f"{clean_slug}.json"
            raw = json.loads(p_file.read_text(encoding="utf-8"))

            if name is not None:
                clean_name = name.strip()
                if not clean_name:
                    raise ValueError("Project name cannot be empty.")
                raw["name"] = clean_name
            if description is not None:
                raw["description"] = description.strip()
            if repo_path is not None:
                raw["repo_path"] = repo_path.strip()
            if subpath is not None:
                raw["subpath"] = normalize_project_subpath(subpath)
            if parent_project is not None:
                clean_parent = (
                    validate_slug(parent_project, "parent_project")
                    if parent_project.strip()
                    else None
                )
                if clean_parent == clean_slug:
                    raise ValueError(f"Project '{clean_slug}' cannot be its own parent.")
                if clean_parent:
                    parent_obj = projects.get(clean_parent)
                    if not parent_obj:
                        raise ValueError(f"Parent project '{clean_parent}' does not exist.")
                    if parent_obj["status"] == "archived":
                        raise ValueError(
                            f"Cannot re-parent '{clean_slug}' under archived project '{clean_parent}'."
                        )
                    if clean_slug in parent_obj["lineage"]:
                        raise ValueError(
                            f"Cycle detected: cannot set '{clean_slug}' parent_project to descendant '{clean_parent}'."
                        )
                raw["parent_project"] = clean_parent
            if status is not None:
                clean_status = status.strip().lower()
                if clean_status not in VALID_PROJECT_STATUSES:
                    raise ValueError(
                        f"Invalid project status '{status}'. Must be one of {sorted(VALID_PROJECT_STATUSES)}."
                    )
                if clean_status == "archived":
                    active_kids = [
                        c["slug"] for c in existing["subprojects"] if c["status"] != "archived"
                    ]
                    if active_kids:
                        raise ValueError(
                            f"Cannot archive project '{clean_slug}': non-archived subprojects exist ({active_kids})."
                        )
                else:
                    eff_parent = raw.get("parent_project")
                    if eff_parent and projects[eff_parent]["status"] == "archived":
                        raise ValueError(
                            f"Cannot set project '{clean_slug}' to '{clean_status}' under archived parent project '{eff_parent}'."
                        )
                raw["status"] = clean_status

            raw["updated_at"] = iso
            atomic_write_json(p_file, raw)
            return self._scan_projects_unlocked(teams_by_slug)[clean_slug]

    def link_projects(
        self,
        source_slug: str,
        target_slug: str,
        relation: str = "depends_on",
        note: str = "",
        unlink: bool = False,
    ) -> Dict[str, Any]:
        src = validate_slug(source_slug, "source project")
        tgt = validate_slug(target_slug, "target project")
        if src == tgt:
            raise ValueError(f"Project '{src}' cannot link to itself.")
        clean_rel = (relation or "depends_on").strip().lower()
        if clean_rel not in VALID_PROJECT_RELATIONS:
            raise ValueError(
                f"Invalid relationship '{relation}'. Must be one of {sorted(VALID_PROJECT_RELATIONS)}."
            )

        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            projects = self._scan_projects_unlocked(teams_by_slug)
            if src not in projects:
                raise ValueError(f"Source project '{src}' does not exist.")
            if tgt not in projects:
                raise ValueError(f"Target project '{tgt}' does not exist.")

            p_file = self.projects_dir / f"{src}.json"
            raw = json.loads(p_file.read_text(encoding="utf-8"))
            rels = [
                r
                for r in raw.get("relationships", [])
                if not (r.get("target") == tgt and r.get("relation") == clean_rel)
            ]
            if not unlink:
                rels.append({"note": (note or "").strip(), "relation": clean_rel, "target": tgt})
            rels.sort(key=lambda item: (item["relation"], item["target"]))
            raw["relationships"] = rels
            raw["updated_at"] = now_iso()
            atomic_write_json(p_file, raw)
            return self._scan_projects_unlocked(teams_by_slug)[src]

    def get_project(self, slug: str) -> Optional[Dict[str, Any]]:
        clean = validate_slug(slug, "project slug")
        with self._lock(exclusive=False):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            return self._scan_projects_unlocked(teams_by_slug).get(clean)

    def list_projects(
        self,
        status: Optional[str] = None,
        parent_project: Optional[str] = None,
        include_archived: bool = False,
    ) -> List[Dict[str, Any]]:
        st: Optional[str] = None
        if status:
            st = status.strip().lower()
            if st not in VALID_PROJECT_STATUSES:
                raise ValueError(f"Invalid project status '{status}'.")
        clean_parent = (
            validate_slug(parent_project, "parent_project") if parent_project else None
        )

        with self._lock(exclusive=False):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            projects = self._scan_projects_unlocked(teams_by_slug)

        items = [
            p
            for p in projects.values()
            if (st is not None and p["status"] == st)
            or (st is None and (include_archived or p["status"] != "archived"))
        ]
        if clean_parent:
            items = [p for p in items if p["parent_project"] == clean_parent]
        items.sort(key=lambda item: (item["layer"], item["slug"]))
        return items

    def remove_project(self, slug: str, cascade: bool = False) -> Dict[str, Any]:
        clean = validate_slug(slug, "project slug")
        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            projects = self._scan_projects_unlocked(teams_by_slug)
            if clean not in projects:
                raise ValueError(f"Project '{clean}' does not exist.")
            descendants = self._project_descendants(projects, clean)
            if descendants and not cascade:
                raise ValueError(
                    f"Cannot remove project '{clean}': subprojects exist ({descendants}). "
                    f"Re-run with --cascade to remove the entire subtree."
                )
            target_slugs = [clean, *descendants]
            target_set = set(target_slugs)

            bound_teams = sorted(
                t_slug
                for t_slug, t_obj in teams_by_slug.items()
                if t_obj.get("project") in target_set
            )
            if bound_teams:
                raise ValueError(
                    f"Cannot remove project(s) {target_slugs}: team(s) {bound_teams} are still bound to them. "
                    f"Run set-project --clear or remove-team first."
                )

            for rem_slug in target_slugs:
                (self.projects_dir / f"{rem_slug}.json").unlink(missing_ok=True)

            pruned_from: List[str] = []
            for surv_slug in sorted(set(projects) - target_set):
                p_file = self.projects_dir / f"{surv_slug}.json"
                if not p_file.is_file():
                    continue
                raw = json.loads(p_file.read_text(encoding="utf-8"))
                orig_rels = raw.get("relationships", [])
                filtered_rels = [r for r in orig_rels if r.get("target") not in target_set]
                if len(filtered_rels) != len(orig_rels):
                    raw["relationships"] = filtered_rels
                    raw["updated_at"] = now_iso()
                    atomic_write_json(p_file, raw)
                    pruned_from.append(surv_slug)

            return {"pruned_relationships_in": pruned_from, "removed_projects": target_slugs}

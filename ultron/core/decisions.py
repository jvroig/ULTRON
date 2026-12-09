"""Append-only JSONL Prime Decisions log, review workflow, and spawn injection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from .constants import (
    PRIME_ID,
    VALID_DECISION_ORIGINS,
    VALID_DECISION_REVIEW_STATUSES,
    VALID_DECISION_SCOPES,
)
from .fs_io import append_jsonl_event
from .utils import (
    aggregate_tag_counts,
    generate_decision_id,
    generate_event_id,
    normalize_agent_id,
    normalize_tags_str,
    now_iso,
    parse_tags,
    slice_page,
    tags_match,
    validate_slug,
)


class DecisionsMixin:
    """Prime decision logging and review methods for UltronCore."""

    @staticmethod
    def _format_spawn_context_block(
        bound_project: Optional[Mapping[str, Any]],
        decisions: List[Dict[str, Any]],
    ) -> str:
        if not bound_project and not decisions:
            return ""
        lines: List[str] = ["\n---\n\n## Project & Prime Decisions Context"]
        if bound_project:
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
        if decisions:
            lines.append("- **Active Prime Decisions (User-Guided & Autonomous Rulings):**")
            for d in decisions:
                scope_label = d["scope"]
                if d["scope"] == "project" and d.get("project_slug"):
                    scope_label = f"project:{d['project_slug']}"
                elif d["scope"] == "team" and d.get("team_slug"):
                    scope_label = f"team:{d['team_slug']}"
                lines.append(
                    f"  - `[{d['id']}]` **{d['title']}** ({scope_label} | {d['origin']} | `{d['review_status']}`): {d['decision']}"
                )
                if d.get("latest_review_notes") and d["review_status"] == "needs_improvement":
                    lines.append(f"    - *Review Note:* {d['latest_review_notes']}")
        return "\n".join(lines)

    def _ensure_decisions_dir_unlocked(self) -> None:
        self.decisions_dir.mkdir(parents=True, exist_ok=True)
        gitattr = self.decisions_dir / ".gitattributes"
        if not gitattr.exists():
            gitattr.write_text(
                "# Union-merge append-only JSONL Prime decision logs across Git branches without conflict\n"
                "*.jsonl merge=union\n",
                encoding="utf-8",
            )

    def _resolve_decision_path_unlocked(self, decision_ref: str) -> Optional[Path]:
        raw = str(decision_ref).strip()
        if raw.startswith("#"):
            raw = raw[1:].strip()
        if not raw or not self.decisions_dir.is_dir():
            return None
        clean = raw.lower()

        exact = self.decisions_dir / f"{clean}.jsonl"
        if exact.is_file():
            return exact

        matches: List[Path] = []
        for fpath in sorted(self.decisions_dir.glob("*.jsonl")):
            stem = fpath.stem.lower()
            short_hex = stem.rsplit("-", 1)[-1]
            if (
                stem.startswith(clean)
                or stem.endswith(clean)
                or short_hex.startswith(clean)
            ):
                matches.append(fpath)

        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(
                f"Ambiguous decision reference '{decision_ref}': matches {[m.stem for m in matches]}."
            )
        return None

    @staticmethod
    def _fold_decision_jsonl(fpath: Path) -> Dict[str, Any]:
        """Fold append-only JSONL decision & review events deterministically."""
        raw_lines = fpath.read_text(encoding="utf-8").splitlines()
        events: List[Dict[str, Any]] = []
        seen_event_ids: Set[str] = set()

        for line_no, raw_line in enumerate(raw_lines, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                ev = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Corrupt JSONL in '{fpath.name}' at line {line_no}: {exc}"
                ) from exc
            if not isinstance(ev, dict):
                raise ValueError(
                    f"Expected JSON object in '{fpath.name}' at line {line_no}."
                )
            ev_id = str(ev.get("event_id") or f"line-{line_no}")
            if ev_id in seen_event_ids:
                continue
            seen_event_ids.add(ev_id)
            events.append(ev)

        root_events = [e for e in events if e.get("type") == "decision"]
        if len(root_events) != 1:
            raise ValueError(
                f"Invalid decision file '{fpath.name}': expected exactly 1 root 'decision' event, found {len(root_events)}."
            )
        root = root_events[0]
        did = str(root.get("decision_id") or fpath.stem)
        created_at = str(root["created_at"])

        origin = str(root.get("origin") or "prime_autonomous").strip().lower()
        if origin not in VALID_DECISION_ORIGINS:
            raise ValueError(f"Invalid decision origin '{origin}' in '{fpath.name}'.")
        init_status = str(root.get("review_status") or "pending_review").strip().lower()
        if init_status not in VALID_DECISION_REVIEW_STATUSES:
            raise ValueError(f"Invalid review_status '{init_status}' in '{fpath.name}'.")
        scope = str(root.get("scope") or "global").strip().lower()
        if scope not in VALID_DECISION_SCOPES:
            raise ValueError(f"Invalid scope '{scope}' in '{fpath.name}'.")

        follow_ups = [e for e in events if e.get("type") != "decision"]
        follow_ups.sort(
            key=lambda e: (str(e.get("created_at") or ""), str(e.get("event_id") or ""))
        )

        original_decision = str(root.get("decision") or "")
        current_decision = original_decision
        current_status = init_status
        updated_at = created_at
        reviews: List[Dict[str, Any]] = []

        for ev in follow_ups:
            ev_type = ev.get("type")
            if ev_type != "review":
                raise ValueError(f"Unknown event type '{ev_type}' in '{fpath.name}'.")
            rev_status = str(ev.get("review_status") or "").strip().lower()
            if rev_status not in VALID_DECISION_REVIEW_STATUSES:
                raise ValueError(
                    f"Invalid review_status '{rev_status}' in '{fpath.name}'."
                )
            current_status = rev_status
            rep = str(ev.get("replacement_decision") or "").strip()
            if rep:
                current_decision = rep
            ev_ts = str(ev.get("created_at") or "")
            if ev_ts and ev_ts > updated_at:
                updated_at = ev_ts
            reviews.append(
                {
                    "created_at": ev_ts,
                    "event_id": str(ev.get("event_id") or ""),
                    "notes": str(ev.get("notes") or ""),
                    "replacement_decision": rep,
                    "review_status": rev_status,
                    "reviewer": str(ev.get("reviewer") or "user"),
                }
            )

        return {
            "created_at": created_at,
            "decided_by": str(root.get("decided_by") or PRIME_ID).lower(),
            "decision": current_decision,
            "decision_id": did,
            "id": did,
            "latest_review_notes": reviews[-1]["notes"] if reviews else "",
            "origin": origin,
            "original_decision": original_decision,
            "project_slug": str(root.get("project_slug") or ""),
            "rationale": str(root.get("rationale") or ""),
            "review_count": len(reviews),
            "review_status": current_status,
            "reviews": reviews,
            "scope": scope,
            "tags": str(root.get("tags") or ""),
            "team_slug": str(root.get("team_slug") or ""),
            "title": str(root.get("title") or ""),
            "updated_at": updated_at,
        }

    def _load_all_decisions_unlocked(self) -> List[Dict[str, Any]]:
        if not self.decisions_dir.is_dir():
            return []
        decisions = [
            self._fold_decision_jsonl(fpath)
            for fpath in sorted(self.decisions_dir.glob("*.jsonl"))
        ]
        decisions.sort(
            key=lambda d: (d["updated_at"], d["created_at"], d["id"]), reverse=True
        )
        return decisions

    def log_decision(
        self,
        title: str,
        decision: str,
        rationale: str = "",
        origin: str = "prime_autonomous",
        scope: Optional[str] = None,
        project_slug: Optional[str] = None,
        team_slug: Optional[str] = None,
        review_status: Optional[str] = None,
        decided_by: str = PRIME_ID,
        tags: str = "",
    ) -> Dict[str, Any]:
        clean_title = title.strip()
        clean_decision = decision.strip()
        if not clean_title:
            raise ValueError("Decision title cannot be empty.")
        if not clean_decision:
            raise ValueError("Decision text cannot be empty.")

        clean_origin = (origin or "prime_autonomous").strip().lower()
        if clean_origin not in VALID_DECISION_ORIGINS:
            raise ValueError(
                f"Invalid origin '{origin}'. Must be one of {sorted(VALID_DECISION_ORIGINS)}."
            )
        clean_actor = normalize_agent_id(decided_by or PRIME_ID)
        clean_proj = (
            validate_slug(project_slug, "project slug")
            if (project_slug or "").strip()
            else ""
        )
        clean_team = (
            validate_slug(team_slug, "team slug")
            if (team_slug or "").strip()
            else ""
        )

        clean_scope = (scope or "").strip().lower()
        if not clean_scope:
            clean_scope = "team" if clean_team else ("project" if clean_proj else "global")
        if clean_scope not in VALID_DECISION_SCOPES:
            raise ValueError(
                f"Invalid scope '{scope}'. Must be one of {sorted(VALID_DECISION_SCOPES)}."
            )

        if review_status:
            clean_status = review_status.strip().lower()
        else:
            clean_status = "approved" if clean_origin == "user_guided" else "pending_review"
        if clean_status not in VALID_DECISION_REVIEW_STATUSES:
            raise ValueError(
                f"Invalid review_status '{review_status}'. Must be one of {sorted(VALID_DECISION_REVIEW_STATUSES)}."
            )

        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)

            if clean_scope == "global":
                if clean_proj or clean_team:
                    raise ValueError(
                        "Global decisions cannot specify --project or --team."
                    )
            elif clean_scope == "project":
                if not clean_proj:
                    raise ValueError("Project-scoped decisions require --project <slug>.")
                if clean_team:
                    raise ValueError("Project-scoped decisions cannot specify --team.")
                if clean_proj not in projects_by_slug:
                    raise ValueError(f"Project '{clean_proj}' does not exist.")
            elif clean_scope == "team":
                if not clean_team:
                    raise ValueError("Team-scoped decisions require --team <slug>.")
                if clean_team not in teams_by_slug:
                    raise ValueError(f"Team '{clean_team}' does not exist.")
                if (
                    not clean_proj
                    and teams_by_slug[clean_team].get("project")
                    and not teams_by_slug[clean_team].get("project_missing")
                ):
                    clean_proj = teams_by_slug[clean_team]["project"]
                elif clean_proj and clean_proj not in projects_by_slug:
                    raise ValueError(f"Project '{clean_proj}' does not exist.")

            self._ensure_decisions_dir_unlocked()
            did = generate_decision_id()
            while (self.decisions_dir / f"{did}.jsonl").exists():
                did = generate_decision_id()
            fpath = self.decisions_dir / f"{did}.jsonl"
            root_event = {
                "created_at": iso,
                "decided_by": clean_actor,
                "decision": clean_decision,
                "decision_id": did,
                "event_id": generate_event_id(),
                "origin": clean_origin,
                "project_slug": clean_proj,
                "rationale": (rationale or "").strip(),
                "review_status": clean_status,
                "scope": clean_scope,
                "tags": normalize_tags_str(tags),
                "team_slug": clean_team,
                "title": clean_title,
                "type": "decision",
            }
            append_jsonl_event(fpath, root_event)
            return self._fold_decision_jsonl(fpath)

    def review_decision(
        self,
        decision_ref: str,
        review_status: str,
        notes: str = "",
        replacement_decision: str = "",
        reviewer: str = "user",
    ) -> Dict[str, Any]:
        clean_status = (review_status or "").strip().lower()
        if clean_status not in VALID_DECISION_REVIEW_STATUSES:
            raise ValueError(
                f"Invalid review_status '{review_status}'. Must be one of {sorted(VALID_DECISION_REVIEW_STATUSES)}."
            )
        clean_reviewer = (reviewer or "user").strip() or "user"
        iso = now_iso()
        with self._lock(exclusive=True):
            fpath = self._resolve_decision_path_unlocked(decision_ref)
            if not fpath:
                raise ValueError(f"Decision '{decision_ref}' does not exist.")
            review_event = {
                "created_at": iso,
                "event_id": generate_event_id(),
                "notes": (notes or "").strip(),
                "replacement_decision": (replacement_decision or "").strip(),
                "review_status": clean_status,
                "reviewer": clean_reviewer,
                "type": "review",
            }
            append_jsonl_event(fpath, review_event)
            return self._fold_decision_jsonl(fpath)

    def get_decision(self, decision_ref: str) -> Optional[Dict[str, Any]]:
        with self._lock(exclusive=False):
            fpath = self._resolve_decision_path_unlocked(decision_ref)
            if not fpath:
                return None
            return self._fold_decision_jsonl(fpath)

    def _filter_decisions_unlocked(
        self,
        review_status: Optional[str] = None,
        origin: Optional[str] = None,
        scope: Optional[str] = None,
        project_slug: Optional[str] = None,
        team_slug: Optional[str] = None,
        pending_only: bool = False,
        tags: Optional[Any] = None,
        include_overruled: bool = False,
    ) -> List[Dict[str, Any]]:
        target_status = "pending_review" if pending_only else (
            review_status.strip().lower() if review_status else None
        )
        if pending_only and review_status and review_status.strip().lower() != "pending_review":
            raise ValueError("Cannot pass --pending together with a non-pending_review --status.")
        if target_status and target_status not in VALID_DECISION_REVIEW_STATUSES:
            raise ValueError(f"Invalid review_status '{review_status}'.")
        clean_origin = origin.strip().lower() if origin else None
        if clean_origin and clean_origin not in VALID_DECISION_ORIGINS:
            raise ValueError(f"Invalid origin '{origin}'.")
        clean_scope = scope.strip().lower() if scope else None
        if clean_scope and clean_scope not in VALID_DECISION_SCOPES:
            raise ValueError(f"Invalid scope '{scope}'.")
        clean_proj = validate_slug(project_slug, "project slug") if project_slug else None
        clean_team = validate_slug(team_slug, "team slug") if team_slug else None
        req_tags = parse_tags(tags)

        with self._lock(exclusive=False):
            decisions = self._load_all_decisions_unlocked()

        out: List[Dict[str, Any]] = []
        for d in decisions:
            if target_status is None and not include_overruled and d["review_status"] == "overruled":
                continue
            if target_status and d["review_status"] != target_status:
                continue
            if clean_origin and d["origin"] != clean_origin:
                continue
            if clean_scope and d["scope"] != clean_scope:
                continue
            if clean_proj and d["project_slug"] != clean_proj:
                continue
            if clean_team and d["team_slug"] != clean_team:
                continue
            if req_tags and not tags_match(d.get("tags", ""), req_tags):
                continue
            out.append(d)
        return out

    def list_decisions_page(
        self,
        review_status: Optional[str] = None,
        origin: Optional[str] = None,
        scope: Optional[str] = None,
        project_slug: Optional[str] = None,
        team_slug: Optional[str] = None,
        pending_only: bool = False,
        tags: Optional[Any] = None,
        include_overruled: bool = False,
        limit: int = 25,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        matched = self._filter_decisions_unlocked(
            review_status=review_status,
            origin=origin,
            scope=scope,
            project_slug=project_slug,
            team_slug=team_slug,
            pending_only=pending_only,
            tags=tags,
            include_overruled=include_overruled,
        )
        return slice_page(matched, limit, offset)

    def list_decisions(
        self,
        review_status: Optional[str] = None,
        origin: Optional[str] = None,
        scope: Optional[str] = None,
        project_slug: Optional[str] = None,
        team_slug: Optional[str] = None,
        pending_only: bool = False,
        tags: Optional[Any] = None,
        include_overruled: bool = False,
        limit: int = 25,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        page, _ = self.list_decisions_page(
            review_status=review_status,
            origin=origin,
            scope=scope,
            project_slug=project_slug,
            team_slug=team_slug,
            pending_only=pending_only,
            tags=tags,
            include_overruled=include_overruled,
            limit=limit,
            offset=offset,
        )
        return page

    def list_decision_tags(
        self,
        review_status: Optional[str] = None,
        origin: Optional[str] = None,
        scope: Optional[str] = None,
        project_slug: Optional[str] = None,
        team_slug: Optional[str] = None,
        pending_only: bool = False,
        tags: Optional[Any] = None,
        include_overruled: bool = False,
        limit: int = 25,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        matched = self._filter_decisions_unlocked(
            review_status=review_status,
            origin=origin,
            scope=scope,
            project_slug=project_slug,
            team_slug=team_slug,
            pending_only=pending_only,
            tags=tags,
            include_overruled=include_overruled,
        )
        return aggregate_tag_counts(matched, limit, offset)

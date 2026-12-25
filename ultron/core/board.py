"""Append-only JSONL message board, visibility rules, search, and export."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from .constants import (
    PRIME_ID,
    VALID_THREAD_STATUSES,
    VALID_VISIBILITIES,
)
from .formatters import format_thread_markdown
from .fs_io import append_jsonl_event, atomic_write_text
from .utils import (
    aggregate_tag_counts,
    generate_event_id,
    generate_post_id,
    generate_thread_id,
    normalize_agent_id,
    normalize_tags_str,
    now_iso,
    parse_iso_utc,
    parse_since_cutoff,
    parse_tags,
    slice_page,
    tags_match,
    validate_slug,
)


def _canonical_post_tags(
    raw_tags: Any, *, is_root: bool = False, thread_category: str = ""
) -> List[str]:
    """Normalize post tags, mapping legacy 'escalation' and root category='escalation' to 'escalate'."""
    seen: Set[str] = set()
    out: List[str] = []
    for tok in parse_tags(raw_tags):
        norm = "escalate" if tok == "escalation" else tok
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    if (
        is_root
        and (thread_category or "").strip().lower() == "escalation"
        and "escalate" not in seen
    ):
        seen.add("escalate")
        out.append("escalate")
    return out


class BoardMixin:
    """Message board and context digest methods for UltronCore."""

    @staticmethod
    def _resolve_viewer(as_agent: Optional[str], show_all: bool) -> Tuple[str, bool]:
        raw_viewer = (as_agent or os.environ.get("ULTRON_AGENT_ID") or "").strip()
        viewer = normalize_agent_id(raw_viewer) if raw_viewer else ""
        if show_all:
            if viewer and viewer != PRIME_ID:
                raise PermissionError(
                    f"Agent '{viewer}' is not authorized to use --all. Pass --as {viewer} without --all."
                )
            return (PRIME_ID, True)
        if not viewer:
            raise PermissionError(
                "Caller identity required for board reads: pass --as <agent_id> (or set ULTRON_AGENT_ID), or --all (ULTRON PRIME)."
            )
        if viewer == PRIME_ID:
            return (PRIME_ID, True)
        return (viewer, False)

    @staticmethod
    def _can_access_thread(
        viewer_id: str, unrestricted: bool, thread_obj: Mapping[str, Any]
    ) -> bool:
        if unrestricted or viewer_id == PRIME_ID:
            return True
        vis = (thread_obj.get("visibility") or "team").lower()
        if vis == "global":
            return True
        viewer_team = viewer_id.split("/", 1)[0] if "/" in viewer_id else ""
        if vis == "team":
            t_slug = (thread_obj.get("team_slug") or "").lower()
            w_slug = (thread_obj.get("with_team") or "").lower()
            return bool(viewer_team and viewer_team in {t_slug, w_slug})
        if vis == "personal":
            owner = (thread_obj.get("owner_agent") or "").lower()
            return viewer_id.lower() == owner
        return False

    def _resolve_thread_path_unlocked(self, thread_ref: str | int) -> Optional[Path]:
        raw = str(thread_ref).strip()
        if raw.startswith("#"):
            raw = raw[1:].strip()
        if not raw:
            return None
        clean = raw.lower()

        exact = self.threads_dir / f"{clean}.jsonl"
        if exact.is_file():
            return exact

        matches: List[Path] = []
        if self.threads_dir.is_dir():
            for fpath in sorted(self.threads_dir.glob("*.jsonl")):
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
                f"Ambiguous thread reference '{thread_ref}': matches {[m.stem for m in matches]}."
            )
        return None

    @staticmethod
    def _fold_thread_jsonl(fpath: Path) -> Dict[str, Any]:
        """
        Deterministically fold append-only JSONL events into a materialized thread dict.
        Sorting follow-up events by (created_at, event_id) makes Git `merge=union`
        merges across branches 100% commutative and deterministic.
        """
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

        root_events = [e for e in events if e.get("type") == "thread"]
        if len(root_events) != 1:
            raise ValueError(
                f"Invalid thread file '{fpath.name}': expected exactly 1 root 'thread' event, found {len(root_events)}."
            )
        root = root_events[0]
        tid = str(root.get("thread_id") or fpath.stem)
        created_at = str(root["created_at"])

        vis = str(root.get("visibility", "team")).strip().lower()
        if vis not in VALID_VISIBILITIES:
            raise ValueError(f"Invalid visibility '{vis}' in '{fpath.name}'.")
        status = str(root.get("status", "open")).strip().lower()
        if status not in VALID_THREAD_STATUSES:
            raise ValueError(f"Invalid thread status '{status}' in '{fpath.name}'.")

        team_slug = (root.get("team_slug") or "") or None
        with_team = (root.get("with_team") or "") or None
        owner_agent = (root.get("owner_agent") or "") or None

        posts: List[Dict[str, Any]] = [
            {
                "author": str(root["author"]).lower(),
                "author_id": str(root.get("author_id") or ""),
                "content": str(root.get("content") or ""),
                "created_at": created_at,
                "id": str(root["post_id"]),
                "parent_post_id": None,
                "tags": str(root.get("tags") or ""),
                "thread_id": tid,
            }
        ]

        follow_ups = [e for e in events if e.get("type") != "thread"]
        follow_ups.sort(
            key=lambda e: (str(e.get("created_at") or ""), str(e.get("event_id") or ""))
        )

        updated_at = created_at
        for ev in follow_ups:
            ev_type = ev.get("type")
            ev_ts = str(ev.get("created_at") or created_at)
            if ev_ts > updated_at:
                updated_at = ev_ts

            if ev_type == "post":
                posts.append(
                    {
                        "author": str(ev["author"]).lower(),
                        "author_id": str(ev.get("author_id") or ""),
                        "content": str(ev.get("content") or ""),
                        "created_at": ev_ts,
                        "id": str(ev["post_id"]),
                        "parent_post_id": (ev.get("parent_post_id") or "") or None,
                        "tags": str(ev.get("tags") or ""),
                        "thread_id": tid,
                    }
                )
            elif ev_type == "status":
                new_st = str(ev["status"]).strip().lower()
                if new_st not in VALID_THREAD_STATUSES:
                    raise ValueError(
                        f"Invalid status event '{new_st}' in '{fpath.name}'."
                    )
                status = new_st
            elif ev_type == "reclassify":
                new_vis = str(ev["visibility"]).strip().lower()
                if new_vis not in VALID_VISIBILITIES:
                    raise ValueError(
                        f"Invalid reclassify visibility '{new_vis}' in '{fpath.name}'."
                    )
                vis = new_vis
                team_slug = (ev.get("team_slug") or "") or None
                with_team = (ev.get("with_team") or "") or None
                owner_agent = (ev.get("owner_agent") or "") or None
            else:
                raise ValueError(
                    f"Unknown event type '{ev_type}' in '{fpath.name}'."
                )

        agg_tags = parse_tags([p["tags"] for p in posts])

        return {
            "author": str(root["author"]).lower(),
            "author_id": str(root.get("author_id") or ""),
            "category": str(root.get("category") or "general").lower(),
            "created_at": created_at,
            "id": tid,
            "owner_agent": owner_agent,
            "post_count": len(posts),
            "posts": posts,
            "status": status,
            "tags": ",".join(agg_tags),
            "team_slug": team_slug,
            "title": str(root["title"]),
            "updated_at": updated_at,
            "visibility": vis,
            "with_team": with_team,
        }

    def _load_all_threads_unlocked(self) -> List[Dict[str, Any]]:
        if not self.threads_dir.is_dir():
            return []
        threads = [
            self._fold_thread_jsonl(fpath)
            for fpath in sorted(self.threads_dir.glob("*.jsonl"))
            if fpath.is_file()
        ]
        threads.sort(key=lambda t: (t["updated_at"], t["id"]), reverse=True)
        return threads

    def _resolve_author_and_touch_unlocked(
        self,
        agents_by_id: Mapping[str, Dict[str, Any]],
        sessions: Dict[str, Dict[str, Any]],
        author: str,
        author_id: str,
        iso_time: str,
    ) -> Tuple[str, Optional[str], str]:
        norm_author = normalize_agent_id(author)
        a_obj = agents_by_id.get(norm_author)
        if not a_obj and norm_author != PRIME_ID:
            raise ValueError(
                f"Author '{norm_author}' is not a registered ULTRON agent. Create the team/role first."
            )
        resolved_uuid = author_id.strip()
        if a_obj and not resolved_uuid:
            resolved_uuid = a_obj["conversation_id"]
        if norm_author in sessions["agents"]:
            sessions["agents"][norm_author]["last_seen"] = iso_time
            self._write_sessions_unlocked(sessions)
        author_team = None if norm_author == PRIME_ID else norm_author.split("/", 1)[0]
        return (norm_author, author_team, resolved_uuid)

    def create_thread(
        self,
        title: str,
        author: str,
        content: str,
        category: str = "general",
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        with_team: Optional[str] = None,
        tags: str = "",
        author_id: str = "",
    ) -> Dict[str, Any]:
        clean_title = title.strip()
        clean_content = content.strip()
        if not clean_title:
            raise ValueError("Thread title cannot be empty.")
        if not clean_content:
            raise ValueError("Thread content cannot be empty.")

        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            norm_author, author_team, resolved_uuid = self._resolve_author_and_touch_unlocked(
                agents_by_id, sessions, author, author_id, iso
            )

            chosen_vis = (
                visibility.strip().lower()
                if visibility
                else ("global" if norm_author == PRIME_ID and not team_slug else "team")
            )
            if chosen_vis not in VALID_VISIBILITIES:
                raise ValueError(
                    f"Invalid visibility '{chosen_vis}'. Must be one of {sorted(VALID_VISIBILITIES)}."
                )

            resolved_team: Optional[str] = (
                validate_slug(team_slug, "team") if team_slug else None
            )
            resolved_with: Optional[str] = (
                validate_slug(with_team, "with_team") if with_team else None
            )
            resolved_owner: Optional[str] = None

            if chosen_vis == "personal":
                if with_team:
                    raise ValueError("--with-team is only valid for --visibility team.")
                if team_slug and author_team and resolved_team != author_team:
                    raise PermissionError(
                        f"Author '{norm_author}' cannot create a personal thread under team '{resolved_team}'."
                    )
                resolved_owner = norm_author
                resolved_team = author_team

            elif chosen_vis == "team":
                if norm_author == PRIME_ID:
                    if not resolved_team:
                        raise ValueError(
                            f"'{PRIME_ID}' must specify --team <slug> when creating a 'team' thread."
                        )
                else:
                    if resolved_team and resolved_team != author_team:
                        raise PermissionError(
                            f"Author '{norm_author}' belongs to '{author_team}' and cannot create team threads owned by '{resolved_team}' (use --team {author_team} --with-team {resolved_team} instead)."
                        )
                    resolved_team = author_team

                if resolved_team not in teams_by_slug:
                    raise ValueError(f"Team '{resolved_team}' does not exist.")

                if resolved_with:
                    if resolved_with == resolved_team:
                        raise ValueError(
                            "--with-team cannot be the same as the owning team."
                        )
                    if resolved_with not in teams_by_slug:
                        raise ValueError(
                            f"Target --with-team '{resolved_with}' does not exist."
                        )

            elif chosen_vis == "global":
                if with_team:
                    raise ValueError("--with-team is only valid for --visibility team.")
                if resolved_team and resolved_team not in teams_by_slug:
                    raise ValueError(f"Team '{resolved_team}' does not exist.")
                if not resolved_team and author_team:
                    resolved_team = author_team

            thread_id = generate_thread_id()
            while (self.threads_dir / f"{thread_id}.jsonl").exists():
                thread_id = generate_thread_id()
            post_id = generate_post_id()

            root_event = {
                "author": norm_author,
                "author_id": resolved_uuid,
                "category": category.strip().lower(),
                "content": clean_content,
                "created_at": iso,
                "event_id": generate_event_id(),
                "owner_agent": resolved_owner or "",
                "post_id": post_id,
                "status": "open",
                "tags": normalize_tags_str(tags),
                "team_slug": resolved_team or "",
                "thread_id": thread_id,
                "title": clean_title,
                "type": "thread",
                "visibility": chosen_vis,
                "with_team": resolved_with or "",
            }
            append_jsonl_event(self.threads_dir / f"{thread_id}.jsonl", root_event)

        return {
            "author": norm_author,
            "author_id": resolved_uuid,
            "category": category.strip().lower(),
            "created_at": iso,
            "owner_agent": resolved_owner,
            "post_id": post_id,
            "team_slug": resolved_team,
            "thread_id": thread_id,
            "title": clean_title,
            "visibility": chosen_vis,
            "with_team": resolved_with,
        }

    def add_post(
        self,
        thread_id: str | int,
        author: str,
        content: str,
        parent_post_id: Optional[str | int] = None,
        tags: str = "",
        author_id: str = "",
    ) -> Dict[str, Any]:
        clean_content = content.strip()
        if not clean_content:
            raise ValueError("Post content cannot be empty.")

        iso = now_iso()
        with self._lock(exclusive=True):
            fpath = self._resolve_thread_path_unlocked(thread_id)
            if not fpath:
                raise ValueError(f"Thread '{thread_id}' does not exist.")
            t_obj = self._fold_thread_jsonl(fpath)
            canonical_tid = t_obj["id"]

            _, agents_by_id, sessions = self._scan_state_unlocked()
            norm_author, _, resolved_uuid = self._resolve_author_and_touch_unlocked(
                agents_by_id, sessions, author, author_id, iso
            )
            if not self._can_access_thread(
                norm_author, norm_author == PRIME_ID, t_obj
            ):
                raise PermissionError(
                    f"Author '{norm_author}' is not authorized to access or reply to Thread '{canonical_tid}' "
                    f"(visibility='{t_obj['visibility']}')."
                )

            resolved_parent_post: Optional[str] = None
            if parent_post_id is not None and str(parent_post_id).strip():
                raw_pp = str(parent_post_id).strip().lstrip("#").lower()
                matching_posts = [
                    p["id"]
                    for p in t_obj["posts"]
                    if p["id"].lower() == raw_pp or p["id"].lower().endswith(raw_pp)
                ]
                if not matching_posts:
                    raise ValueError(
                        f"Parent post '{parent_post_id}' does not exist in Thread '{canonical_tid}'."
                    )
                if len(matching_posts) > 1:
                    raise ValueError(
                        f"Ambiguous parent post '{parent_post_id}': matches {matching_posts}."
                    )
                resolved_parent_post = matching_posts[0]

            existing_pids = {p["id"] for p in t_obj["posts"]}
            post_id = generate_post_id()
            while post_id in existing_pids:
                post_id = generate_post_id()

            post_event = {
                "author": norm_author,
                "author_id": resolved_uuid,
                "content": clean_content,
                "created_at": iso,
                "event_id": generate_event_id(),
                "parent_post_id": resolved_parent_post or "",
                "post_id": post_id,
                "tags": normalize_tags_str(tags),
                "thread_id": canonical_tid,
                "type": "post",
            }
            append_jsonl_event(fpath, post_event)

        return {
            "author": norm_author,
            "author_id": resolved_uuid,
            "created_at": iso,
            "post_id": post_id,
            "thread_id": canonical_tid,
        }

    def _filter_threads_unlocked(
        self,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        category: Optional[str] = None,
        status: Optional[str] = None,
        tags: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        viewer_id, unrestricted = self._resolve_viewer(as_agent, show_all)

        vis_filter: Optional[str] = None
        if visibility:
            vis_filter = visibility.strip().lower()
            if vis_filter not in VALID_VISIBILITIES:
                raise ValueError(f"Invalid visibility '{visibility}'.")

        team_filter = validate_slug(team_slug, "team") if team_slug else None
        cat_filter = category.strip().lower() if category else None
        req_tags = parse_tags(tags)

        status_filter: Optional[str] = None
        if status:
            status_filter = status.strip().lower()
            if status_filter not in VALID_THREAD_STATUSES:
                raise ValueError(f"Invalid thread status '{status}'.")

        with self._lock(exclusive=False):
            all_threads = self._load_all_threads_unlocked()

        matched: List[Dict[str, Any]] = []
        for t in all_threads:
            if not self._can_access_thread(viewer_id, unrestricted, t):
                continue
            if vis_filter and t["visibility"] != vis_filter:
                continue
            if team_filter and team_filter not in {
                (t["team_slug"] or "").lower(),
                (t["with_team"] or "").lower(),
            }:
                continue
            if cat_filter and t["category"] != cat_filter:
                continue
            if status_filter and t["status"] != status_filter:
                continue
            if req_tags and not tags_match(t.get("tags", ""), req_tags):
                continue
            matched.append(t)
        return matched

    def list_threads_page(
        self,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        category: Optional[str] = None,
        status: Optional[str] = None,
        tags: Optional[Any] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        matched = self._filter_threads_unlocked(
            as_agent=as_agent,
            show_all=show_all,
            visibility=visibility,
            team_slug=team_slug,
            category=category,
            status=status,
            tags=tags,
        )
        summaries = [{k: v for k, v in t.items() if k != "posts"} for t in matched]
        return slice_page(summaries, limit, offset)

    def list_threads(
        self,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        category: Optional[str] = None,
        status: Optional[str] = None,
        tags: Optional[Any] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        page, _ = self.list_threads_page(
            as_agent=as_agent,
            show_all=show_all,
            visibility=visibility,
            team_slug=team_slug,
            category=category,
            status=status,
            tags=tags,
            limit=limit,
            offset=offset,
        )
        return page

    def list_thread_tags(
        self,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        category: Optional[str] = None,
        status: Optional[str] = None,
        tags: Optional[Any] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        matched = self._filter_threads_unlocked(
            as_agent=as_agent,
            show_all=show_all,
            visibility=visibility,
            team_slug=team_slug,
            category=category,
            status=status,
            tags=tags,
        )
        return aggregate_tag_counts(matched, limit, offset)

    def get_thread(
        self,
        thread_id: str | int,
        as_agent: Optional[str] = None,
        show_all: bool = False,
    ) -> Optional[Dict[str, Any]]:
        viewer_id, unrestricted = self._resolve_viewer(as_agent, show_all)
        with self._lock(exclusive=False):
            fpath = self._resolve_thread_path_unlocked(thread_id)
            if not fpath:
                return None
            t_obj = self._fold_thread_jsonl(fpath)

        if not self._can_access_thread(viewer_id, unrestricted, t_obj):
            raise PermissionError(
                f"Agent '{viewer_id}' is not authorized to view Thread '{t_obj['id']}' "
                f"(visibility='{t_obj['visibility']}')."
            )
        return t_obj

    def export_thread(
        self,
        thread_id: str | int,
        format: str = "md",
        output_path: Optional[str | Path] = None,
        as_agent: Optional[str] = None,
        show_all: bool = False,
    ) -> str:
        """
        Export an accessible thread to Markdown or JSON format.

        Args:
            thread_id: Full thread ID, short prefix/suffix, or '#'-prefixed ID.
            format: Export format ('md' or 'json', case-insensitive, default: 'md').
            output_path: Optional destination file path. If specified, writes content to
                         path, creating parent directories if necessary.
            as_agent: Requesting agent ID for visibility validation.
            show_all: If True, bypass visibility restrictions.

        Returns:
            The exported string (Markdown or indented JSON).

        Raises:
            ValueError: If thread_id is not found, ambiguous, or format is unsupported.
            PermissionError: If as_agent is not authorized to access the thread.
        """
        fmt = str(format).strip().lower()
        if fmt not in ("md", "json"):
            raise ValueError(
                f"Invalid export format '{format}'. Supported formats: 'md', 'json'."
            )

        thread = self.get_thread(
            thread_id=thread_id,
            as_agent=as_agent,
            show_all=show_all,
        )
        if not thread:
            raise ValueError(f"Thread '{thread_id}' not found.")

        if fmt == "json":
            serialized = json.dumps(thread, indent=2, sort_keys=True)
        else:
            serialized = format_thread_markdown(thread)

        if output_path is not None and str(output_path).strip():
            out_path = Path(output_path).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(serialized, encoding="utf-8")

        return serialized

    def search_page(
        self,
        query_str: str,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        category: Optional[str] = None,
        tags: Optional[Any] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        if offset < 0:
            raise ValueError("--offset must be >= 0.")
        viewer_id, unrestricted = self._resolve_viewer(as_agent, show_all)
        clean_q = query_str.strip()
        if not clean_q:
            raise ValueError("Search query cannot be empty.")

        vis_filter: Optional[str] = None
        if visibility:
            vis_filter = visibility.strip().lower()
            if vis_filter not in VALID_VISIBILITIES:
                raise ValueError(f"Invalid visibility '{visibility}'.")
        team_filter = validate_slug(team_slug, "team") if team_slug else None
        cat_filter = category.strip().lower() if category else None
        req_tags = _canonical_post_tags(tags)

        q_lower = clean_q.lower()
        tokens = [tok for tok in re.split(r"\s+", q_lower) if tok]

        with self._lock(exclusive=False):
            all_threads = self._load_all_threads_unlocked()

        scored_hits: List[Tuple[int, str, str, Dict[str, Any]]] = []
        for t in all_threads:
            if not self._can_access_thread(viewer_id, unrestricted, t):
                continue
            if vis_filter and t["visibility"] != vis_filter:
                continue
            if team_filter and team_filter not in {
                (t["team_slug"] or "").lower(),
                (t["with_team"] or "").lower(),
            }:
                continue
            if cat_filter and t["category"] != cat_filter:
                continue

            title_lower = t["title"].lower()
            for idx, p in enumerate(t["posts"]):
                if req_tags:
                    p_canon_tags = _canonical_post_tags(
                        p["tags"], is_root=(idx == 0), thread_category=t["category"]
                    )
                    if not all(tag in p_canon_tags for tag in req_tags):
                        continue
                content_lower = p["content"].lower()
                tags_lower = p["tags"].lower()
                combined = f"{title_lower}\n{tags_lower}\n{content_lower}"

                score = 0
                if q_lower in content_lower:
                    score += 4
                if q_lower in title_lower or q_lower in tags_lower:
                    score += 3
                if score == 0 and len(tokens) > 1 and all(tok in combined for tok in tokens):
                    score = 1 + sum(1 for tok in tokens if tok in content_lower)

                if score > 0:
                    hit = {
                        "author": p["author"],
                        "category": t["category"],
                        "content": p["content"],
                        "created_at": p["created_at"],
                        "owner_agent": t["owner_agent"],
                        "post_id": p["id"],
                        "tags": p["tags"],
                        "team_slug": t["team_slug"],
                        "thread_id": t["id"],
                        "thread_tags": t.get("tags", ""),
                        "thread_title": t["title"],
                        "visibility": t["visibility"],
                        "with_team": t["with_team"],
                    }
                    scored_hits.append((score, p["created_at"], p["id"], hit))

        scored_hits.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        hits = [item[3] for item in scored_hits]
        return slice_page(hits, limit, offset)

    def digest_posts(
        self,
        *,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        status: Optional[str] = None,
        tags: Optional[Any] = None,
        since: Optional[str] = None,
        unanswered: bool = False,
        include_child_layers: bool = False,
        latest_per_thread: bool = False,
        max_chars: int = 600,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Return post-level digest items with optional fold-time unanswered routing."""
        viewer_id, unrestricted = self._resolve_viewer(as_agent, show_all)
        if offset < 0:
            raise ValueError("--offset must be >= 0.")
        if max_chars < 0:
            raise ValueError("--max-chars must be >= 0.")

        vis_filter: Optional[str] = None
        if visibility is not None:
            vis_filter = str(visibility).strip().lower()
            if vis_filter not in VALID_VISIBILITIES:
                raise ValueError(f"Invalid visibility '{visibility}'.")

        team_filter = validate_slug(team_slug, "team") if team_slug else None

        status_filters: Optional[Set[str]] = None
        if status is not None:
            tokens = [tok.strip().lower() for tok in str(status).split(",") if tok.strip()]
            if not tokens:
                raise ValueError(f"Invalid thread status '{status}'.")
            invalid = [tok for tok in tokens if tok not in VALID_THREAD_STATUSES]
            if invalid:
                raise ValueError(
                    f"Invalid thread status(es) {invalid}. Must be in {sorted(VALID_THREAD_STATUSES)}."
                )
            status_filters = set(tokens)

        cutoff_dt = parse_since_cutoff(since) if since is not None else None
        req_tags = _canonical_post_tags(tags)

        if not self.threads_dir.is_dir() or not any(self.threads_dir.glob("*.jsonl")):
            return {
                "items": [],
                "total": 0,
                "limit": limit,
                "offset": offset,
                "unanswered": unanswered,
            }

        with self._lock(exclusive=False):
            all_threads = self._load_all_threads_unlocked()
            if unanswered:
                teams_by_slug, agents_by_id, _ = self._scan_state_unlocked()
            else:
                teams_by_slug, agents_by_id = {}, {}

        def _resolve_escalate_target(author_team: str) -> str:
            if not author_team or author_team not in teams_by_slug:
                return PRIME_ID
            p_slug = teams_by_slug[author_team].get("parent_team")
            if not p_slug:
                return PRIME_ID
            p_obj = teams_by_slug.get(p_slug)
            p_lead = f"{p_slug}/lead"
            p_lead_obj = agents_by_id.get(p_lead)
            if (
                p_obj
                and p_obj.get("status") == "active"
                and p_lead_obj
                and p_lead_obj.get("status") == "active"
            ):
                return p_lead
            return PRIME_ID

        allowed_lead_teams: Optional[Set[str]] = None
        if unanswered and include_child_layers and not unrestricted and viewer_id != PRIME_ID:
            if viewer_id.endswith("/lead"):
                v_team = viewer_id.split("/", 1)[0]
                allowed_lead_teams = {v_team, *self._get_descendant_slugs(teams_by_slug, v_team)}

        def _target_matches(target: str) -> bool:
            if not include_child_layers:
                return target == viewer_id
            if unrestricted or viewer_id == PRIME_ID:
                return True
            if allowed_lead_teams is not None:
                return "/" in target and target.split("/", 1)[0] in allowed_lead_teams
            return target == viewer_id

        matched_records: List[Tuple[Any, str, Dict[str, Any]]] = []
        for t in all_threads:
            if not self._can_access_thread(viewer_id, unrestricted, t):
                continue
            if vis_filter and t["visibility"] != vis_filter:
                continue
            if team_filter and team_filter not in {
                (t["team_slug"] or "").lower(),
                (t["with_team"] or "").lower(),
            }:
                continue
            if status_filters is not None:
                if t["status"] not in status_filters:
                    continue
            elif unanswered and t["status"] in {"resolved", "closed"}:
                continue

            if unanswered:
                open_blockers: Dict[str, List[Tuple[int, Dict[str, Any], str, str]]] = {}
                open_escalates: Dict[str, List[Tuple[int, Dict[str, Any], str, str, str]]] = {}
                for idx, p in enumerate(t["posts"]):
                    p_author = str(p["author"]).lower()
                    p_tags = _canonical_post_tags(
                        p["tags"], is_root=(idx == 0), thread_category=t["category"]
                    )
                    open_blockers.pop(p_author, None)
                    if p_author == PRIME_ID:
                        open_escalates.clear()
                    else:
                        open_escalates.pop(p_author, None)
                        if p_author.endswith("/lead") and PRIME_ID in open_escalates:
                            replier_team = p_author.split("/", 1)[0]
                            remaining = [
                                entry
                                for entry in open_escalates[PRIME_ID]
                                if (teams_by_slug.get(entry[4]) or {}).get("parent_team") != replier_team
                            ]
                            if remaining:
                                open_escalates[PRIME_ID] = remaining
                            else:
                                open_escalates.pop(PRIME_ID, None)

                    if "/" in p_author:
                        author_team = p_author.split("/", 1)[0]
                    elif p_author == PRIME_ID:
                        author_team = ""
                    else:
                        author_team = (t.get("team_slug") or "").lower()

                    if "blocker" in p_tags and author_team:
                        b_target = f"{author_team}/lead"
                        if p_author != b_target:
                            open_blockers.setdefault(b_target, []).append(
                                (idx, p, b_target, "blocker")
                            )
                    if "escalate" in p_tags:
                        e_target = _resolve_escalate_target(author_team)
                        if p_author != e_target:
                            open_escalates.setdefault(e_target, []).append(
                                (idx, p, e_target, "escalate", author_team)
                            )

                candidates: List[Tuple[int, Dict[str, Any], Optional[str], Optional[str]]] = []
                for tgt, entries in open_blockers.items():
                    if _target_matches(tgt):
                        candidates.extend(entries)
                for tgt, entries in open_escalates.items():
                    if _target_matches(tgt):
                        candidates.extend((idx, p, e_tgt, chan) for idx, p, e_tgt, chan, _ in entries)
            else:
                candidates = [(idx, p, None, None) for idx, p in enumerate(t["posts"])]

            thread_matches: List[Tuple[Any, str, Dict[str, Any]]] = []
            for idx, p, tgt, chan in candidates:
                p_tags = _canonical_post_tags(
                    p["tags"], is_root=(idx == 0), thread_category=t["category"]
                )
                if req_tags and not all(tag in p_tags for tag in req_tags):
                    continue
                p_dt = parse_iso_utc(p["created_at"])
                if cutoff_dt is not None and p_dt < cutoff_dt:
                    continue
                item: Dict[str, Any] = {
                    "author": p["author"],
                    "content": p["content"],
                    "created_at": p["created_at"],
                    "owner_agent": t["owner_agent"],
                    "post_id": p["id"],
                    "tags": p["tags"],
                    "team_slug": t["team_slug"],
                    "thread_id": t["id"],
                    "thread_status": t["status"],
                    "thread_title": t["title"],
                    "truncated": False,
                    "visibility": t["visibility"],
                    "with_team": t["with_team"],
                }
                if unanswered:
                    item["unanswered_channel"] = chan
                    item["unanswered_target"] = tgt
                thread_matches.append((p_dt, p["id"], item))

            if latest_per_thread and thread_matches:
                latest = max(thread_matches, key=lambda m: (m[0], m[1]))
                matched_records.append(latest)
            else:
                matched_records.extend(thread_matches)

        matched_records.sort(key=lambda m: (m[0], m[1]), reverse=True)
        items = [m[2] for m in matched_records]
        page, total = slice_page(items, limit, offset)
        for item in page:
            full_content = str(item["content"])
            if max_chars > 0 and len(full_content) > max_chars:
                item["content"] = (
                    full_content[: max_chars - 3].rstrip() + "..."
                    if max_chars > 3
                    else full_content[:max_chars]
                )
                item["truncated"] = True

        return {
            "items": page,
            "total": total,
            "limit": limit,
            "offset": offset,
            "unanswered": unanswered,
        }

    def search(
        self,
        query_str: str,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        category: Optional[str] = None,
        tags: Optional[Any] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        page, _ = self.search_page(
            query_str=query_str,
            as_agent=as_agent,
            show_all=show_all,
            visibility=visibility,
            team_slug=team_slug,
            category=category,
            tags=tags,
            limit=limit,
            offset=offset,
        )
        return page

    def set_thread_status(
        self,
        thread_id: str | int,
        status: str,
        as_agent: Optional[str] = None,
        show_all: bool = False,
    ) -> bool:
        st = status.strip().lower()
        if st not in VALID_THREAD_STATUSES:
            raise ValueError(
                f"Invalid thread status '{status}'. Must be one of {sorted(VALID_THREAD_STATUSES)}."
            )
        viewer_id, unrestricted = self._resolve_viewer(as_agent, show_all)
        iso = now_iso()

        with self._lock(exclusive=True):
            fpath = self._resolve_thread_path_unlocked(thread_id)
            if not fpath:
                return False
            t_obj = self._fold_thread_jsonl(fpath)
            if not self._can_access_thread(viewer_id, unrestricted, t_obj):
                raise PermissionError(
                    f"Agent '{viewer_id}' is not authorized to modify Thread '{t_obj['id']}'."
                )
            status_event = {
                "actor": viewer_id,
                "created_at": iso,
                "event_id": generate_event_id(),
                "status": st,
                "thread_id": t_obj["id"],
                "type": "status",
            }
            append_jsonl_event(fpath, status_event)
        return True

    def reclassify_thread(
        self,
        thread_id: str | int,
        visibility: str,
        team_slug: Optional[str] = None,
        with_team: Optional[str] = None,
        owner_agent: Optional[str] = None,
        as_agent: Optional[str] = None,
        show_all: bool = False,
    ) -> Dict[str, Any]:
        viewer_id, unrestricted = self._resolve_viewer(as_agent, show_all)
        if not unrestricted and viewer_id != PRIME_ID:
            raise PermissionError(
                f"Agent '{viewer_id}' is not authorized to reclassify threads. Only '{PRIME_ID}' (or --all) can reclassify."
            )

        vis = visibility.strip().lower()
        if vis not in VALID_VISIBILITIES:
            raise ValueError(
                f"Invalid visibility '{visibility}'. Must be one of {sorted(VALID_VISIBILITIES)}."
            )

        iso = now_iso()
        with self._lock(exclusive=True):
            fpath = self._resolve_thread_path_unlocked(thread_id)
            if not fpath:
                raise ValueError(f"Thread '{thread_id}' does not exist.")
            t_obj = self._fold_thread_jsonl(fpath)
            teams_by_slug, agents_by_id, _ = self._scan_state_unlocked()

            new_team: Optional[str] = None
            new_with: Optional[str] = None
            new_owner: Optional[str] = None

            if vis == "personal":
                if with_team:
                    raise ValueError("--with-team cannot be set on a 'personal' thread.")
                candidate_owner = normalize_agent_id(
                    owner_agent or t_obj["owner_agent"] or t_obj["author"]
                )
                if candidate_owner != PRIME_ID:
                    owner_obj = agents_by_id.get(candidate_owner)
                    if not owner_obj:
                        raise ValueError(
                            f"Target owner agent '{candidate_owner}' does not exist."
                        )
                    new_team = owner_obj["team_slug"]
                else:
                    new_team = None
                new_owner = candidate_owner

            elif vis == "team":
                candidate_team = team_slug or t_obj["team_slug"]
                if not candidate_team and "/" in t_obj["author"]:
                    candidate_team = t_obj["author"].split("/", 1)[0]
                if not candidate_team:
                    raise ValueError("Reclassifying to 'team' requires --team <slug>.")
                new_team = validate_slug(candidate_team, "team")
                if new_team not in teams_by_slug:
                    raise ValueError(f"Target team '{new_team}' does not exist.")

                if with_team:
                    new_with = validate_slug(with_team, "with_team")
                    if new_with == new_team:
                        raise ValueError("--with-team cannot equal --team.")
                    if new_with not in teams_by_slug:
                        raise ValueError(
                            f"Target --with-team '{new_with}' does not exist."
                        )

            elif vis == "global":
                if with_team:
                    raise ValueError("--with-team cannot be set on a 'global' thread.")
                if team_slug:
                    new_team = validate_slug(team_slug, "team")
                    if new_team not in teams_by_slug:
                        raise ValueError(f"Target team '{new_team}' does not exist.")
                else:
                    new_team = t_obj["team_slug"]

            reclass_event = {
                "actor": viewer_id,
                "created_at": iso,
                "event_id": generate_event_id(),
                "owner_agent": new_owner or "",
                "team_slug": new_team or "",
                "thread_id": t_obj["id"],
                "type": "reclassify",
                "visibility": vis,
                "with_team": new_with or "",
            }
            append_jsonl_event(fpath, reclass_event)
            return self._fold_thread_jsonl(fpath)

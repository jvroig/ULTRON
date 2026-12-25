"""Human-readable CLI formatters and thread spill-rendering helpers."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .constants import DEFAULT_VIEW_MAX_CHARS, PRIME_ID, VIEW_SUMMARY_PREVIEW_MAX_CHARS
from .fs_io import atomic_write_text

if TYPE_CHECKING:
    from .engine import UltronCore


def format_org_tree(core: UltronCore, include_archived: bool = False) -> str:
    prime = core.get_agent(PRIME_ID)
    teams = core.list_teams(include_archived=include_archived)
    prime_state = (
        f"ACTIVE ({prime['conversation_id']})"
        if prime and prime["status"] == "active" and prime["conversation_id"]
        else "UNREGISTERED"
    )
    lines = [f"[ULTRON HIVE] {PRIME_ID.upper()} [{prime_state}]"]
    if not teams:
        lines.append("  └── (No teams created in ultron/hive/ yet)")
        return "\n".join(lines)

    visible_slugs = {t["slug"] for t in teams}
    by_parent: Dict[Optional[str], List[Dict[str, Any]]] = {}
    for t in teams:
        p_key = t["parent_team"] if t["parent_team"] in visible_slugs else None
        by_parent.setdefault(p_key, []).append(t)

    def render_branch(parent: Optional[str], prefix: str) -> None:
        children = by_parent.get(parent, [])
        for idx, t in enumerate(children):
            is_last = idx == len(children) - 1
            connector = "└── " if is_last else "├── "
            active_roles = sum(1 for r in t["roles"] if r["status"] == "active")
            role_names = ", ".join(
                f"{r['role']}*" if r["status"] == "active" else r["role"]
                for r in t["roles"]
            )
            bp_suffix = f" blueprint={t['blueprint']}" if t.get("blueprint") else ""
            proj_suffix = f" project={t['project']}" if t.get("project") else ""
            life_suffix = f" lifespan={t['lifespan']}" if t.get("lifespan") == "ephemeral" else ""
            arch_suffix = " [ARCHIVED]" if t.get("archived") else ""
            repo_suffix = f" repo={t['target_repo']}" if t.get("target_repo") else ""
            lines.append(
                f"{prefix}{connector}[L{t['layer']}] {t['slug']} ({t['name']}) "
                f"[{t['status'].upper()} | {active_roles}/{len(t['roles'])} active] "
                f"roles: [{role_names}]{bp_suffix}{proj_suffix}{life_suffix}{arch_suffix}{repo_suffix}"
            )
            next_prefix = prefix + ("    " if is_last else "│   ")
            render_branch(t["slug"], next_prefix)

    render_branch(None, "  ")
    return "\n".join(lines)


def format_agent_table(agents: List[Dict[str, Any]]) -> str:
    if not agents:
        return "[ULTRON] No registered agents/roles found."
    lines = [f"[ULTRON] Registered Roles & Sessions ({len(agents)}):\n"]
    header = (
        f"{'AGENT ID':<28} {'STATUS':<10} {'MODEL':<10} "
        f"{'DOORBELL ADDRESS':<38} {'TITLE'}"
    )
    lines.append(header)
    lines.append("-" * 110)
    for a in agents:
        cid = a["conversation_id"] or "-"
        lines.append(
            f"{a['agent_id']:<28} {a['status']:<10} {a['model']:<10} {cid:<38} {a['title']}"
        )
    return "\n".join(lines)


def format_project_list(projects: List[Dict[str, Any]]) -> str:
    if not projects:
        return "[ULTRON] No projects registered in ultron/core/projects/."
    lines = [f"[ULTRON] Projects Catalog ({len(projects)}):"]
    for p in projects:
        indent = "  " * p["layer"]
        target_note = f" path={p['effective_target_path']}" if p["effective_target_path"] else ""
        parent_note = f" parent={p['parent_project']}" if p["parent_project"] else ""
        rels_note = (
            " links=[" + ", ".join(f"{r['relation']}:{r['target']}" for r in p["relationships"]) + "]"
            if p["relationships"]
            else ""
        )
        lines.append(
            f"{indent}[L{p['layer']}] {p['slug']} ({p['name']}) [{p['status'].upper()}]"
            f"{parent_note}{target_note}{rels_note}"
        )
    return "\n".join(lines)


def format_project_info(p: Mapping[str, Any]) -> str:
    lines = [f"[ULTRON] Project: {p['slug']} ({p['name']}) [{p['status'].upper()}]"]
    if p.get("description"):
        lines.append(f"  Description:     {p['description']}")
    lines.append(f"  Parent Project:  {p.get('parent_project') or '(root)'}")
    lines.append(f"  Lineage:         {' -> '.join(p.get('lineage', []))}")
    lines.append(f"  Repo Path:       {p.get('repo_path') or '(inherited / none)'}")
    lines.append(f"  Subpath:         {p.get('subpath') or '(root)'}")
    lines.append(f"  Effective Path:  {p.get('effective_target_path') or '(none)'}")
    if p.get("relationships"):
        rels = ", ".join(
            f"{r['relation']} -> {r['target']}" + (f" ({r['note']})" if r.get("note") else "")
            for r in p["relationships"]
        )
        lines.append(f"  Relationships:   {rels}")
    if p.get("subprojects"):
        subs = ", ".join(f"{s['slug']} [{s['status']}]" for s in p["subprojects"])
        lines.append(f"  Subprojects:     {subs}")
    if p.get("teams"):
        tms = ", ".join(f"{t['slug']} [{t['status']}/{t['lifespan']}]" for t in p["teams"])
        lines.append(f"  Bound Teams:     {tms}")
    return "\n".join(lines)


def format_pagination_summary(returned: int, total: int, offset: int = 0) -> str:
    """Format compact count/paging summary for bounded CLI list responses."""
    if offset == 0 and returned == total:
        return str(returned)
    start = offset + 1
    end = offset + returned
    if end < total:
        return f"showing {start}-{end} of {total}; pass --offset {end} for next page"
    return f"showing {start}-{end} of {total}"


def format_tag_counts(tag_rows: List[Mapping[str, Any]], label: str) -> str:
    """Format ranked tag counts for --list-tags output."""
    if not tag_rows:
        return f"[ULTRON] No tags found for matching {label}."
    rendered = ", ".join(f"{r['tag']} ({r['count']})" for r in tag_rows)
    return f"[ULTRON] {label.capitalize()} Tags ({len(tag_rows)}): {rendered}"


def format_decision_list(
    decisions: List[Dict[str, Any]],
    total: Optional[int] = None,
    offset: int = 0,
) -> str:
    if not decisions:
        if offset > 0 and total:
            return f"[ULTRON] No Prime Decisions at offset {offset} (total matching: {total})."
        return "[ULTRON] No Prime Decisions recorded in ultron/core/decisions/."
    eff_total = len(decisions) if total is None else total
    summary = format_pagination_summary(len(decisions), eff_total, offset)
    lines = [f"[ULTRON] Prime Decisions ({summary}):"]
    for d in decisions:
        scope_badge = d["scope"]
        if d["scope"] == "project" and d.get("project_slug"):
            scope_badge = f"project:{d['project_slug']}"
        elif d["scope"] == "team" and d.get("team_slug"):
            scope_badge = f"team:{d['team_slug']}"
        tags_part = f" [tags: {d['tags']}]" if d.get("tags") else ""
        lines.append(
            f"  * {d['id']} [{d['review_status'].upper()} | {d['origin']} | {scope_badge}] "
            f"{d['title']} -> {d['decision']}{tags_part}"
        )
    return "\n".join(lines)


def format_decision_view(d: Mapping[str, Any]) -> str:
    lines = ["=" * 84]
    lines.append(f"DECISION {d['id']}: {d['title']}")
    scope_badge = d["scope"]
    if d["scope"] == "project" and d.get("project_slug"):
        scope_badge = f"project:{d['project_slug']}"
    elif d["scope"] == "team" and d.get("team_slug"):
        scope_badge = f"team:{d['team_slug']}"
    lines.append(
        f"Status: [{d['review_status'].upper()}] | Origin: [{d['origin']}] | Scope: [{scope_badge}] | By: {d['decided_by']} ({d['created_at'][:19]})"
    )
    lines.append("=" * 84)
    lines.append(f"Decision:          {d['decision']}")
    if d.get("original_decision") and d["original_decision"] != d["decision"]:
        lines.append(f"Original Decision: {d['original_decision']}")
    if d.get("rationale"):
        lines.append(f"Rationale:         {d['rationale']}")
    if d.get("tags"):
        lines.append(f"Tags:              [{d['tags']}]")
    for rev in d.get("reviews", []):
        lines.append(
            f"\n--- Review ({rev['review_status'].upper()}) by @{rev['reviewer']} at {rev['created_at'][:19]} ---"
        )
        if rev.get("replacement_decision"):
            lines.append(f"  Replacement: {rev['replacement_decision']}")
        if rev.get("notes"):
            lines.append(f"  Notes:       {rev['notes']}")
    lines.append("=" * 84)
    return "\n".join(lines)


def format_scope_badge(t: Mapping[str, Any]) -> str:
    vis = t.get("visibility", "team")
    if vis == "personal":
        return f"personal:{t.get('owner_agent')}"
    if vis == "team":
        if t.get("with_team"):
            return f"team:{t.get('team_slug')}<->{t.get('with_team')}"
        return f"team:{t.get('team_slug')}"
    return "global"


def format_digest_posts(result: Mapping[str, Any]) -> str:
    """Format post-level digest results (with scope badge, optional channel/target, and truncation hints)."""
    items = list(result.get("items") or [])
    total = int(result.get("total", len(items)))
    offset = int(result.get("offset", 0))
    unanswered = bool(result.get("unanswered", False))

    if not items:
        if unanswered:
            return "[ULTRON Digest] 0 unanswered post(s) matched."
        if offset > 0 and total > 0:
            return f"[ULTRON Digest] No matching posts at offset {offset} (total matching: {total})."
        return "[ULTRON Digest] 0 post(s) matched."

    summary = format_pagination_summary(len(items), total, offset)
    header_label = "Unanswered Digest" if unanswered else "Digest"
    lines = [f"[ULTRON {header_label}] ({summary}):\n"]
    for item in items:
        tags_part = f" [tags: {item['tags']}]" if item.get("tags") else ""
        chan_part = ""
        if item.get("unanswered_channel"):
            chan_part = f" [{item['unanswered_channel']} -> {item.get('unanswered_target', '')}]"
        created = str(item.get("created_at") or "")[:19]
        lines.append(
            f"[Post {item['post_id']} in Thread {item['thread_id']} "
            f"({format_scope_badge(item)} | {item['thread_status']}) "
            f"'{item['thread_title']}' by @{item['author']} ({created}){tags_part}{chan_part}]"
        )
        for content_line in str(item.get("content") or "").splitlines():
            lines.append(f"  {content_line}")
        if item.get("truncated"):
            lines.append(
                f"  [truncated post {item['post_id']} — inspect full: "
                f"`python3 ultron/core/core.py view {item['thread_id']} --full` "
                f"or `digest ... --max-chars 0`]"
            )
        lines.append("")
    return "\n".join(lines).rstrip()


def _slice_thread_posts(
    posts: Sequence[Mapping[str, Any]], tail: Optional[int]
) -> Tuple[List[Mapping[str, Any]], int]:
    """Slice posts to root + last `tail` replies. Returns (selected_posts, omitted_count)."""
    if tail is not None and tail < 0:
        raise ValueError("--tail must be >= 0.")
    post_list = list(posts)
    if tail is None or len(post_list) <= 1 + tail:
        return post_list, 0
    if tail == 0:
        return [post_list[0]], len(post_list) - 1
    omitted = len(post_list) - 1 - tail
    return [post_list[0], *post_list[-tail:]], omitted


def _format_post_preview(
    content: Any, max_chars: int = VIEW_SUMMARY_PREVIEW_MAX_CHARS
) -> str:
    non_empty = [line.strip() for line in str(content or "").splitlines() if line.strip()]
    if not non_empty:
        return "(empty)"
    has_more = len(non_empty) > 2
    preview = " | ".join(non_empty[:2])
    if len(preview) > max_chars:
        return preview[: max_chars - 3] + "..."
    if has_more and not preview.endswith("..."):
        if len(preview) + 3 > max_chars:
            return preview[: max_chars - 3] + "..."
        return preview + "..."
    return preview


def _format_thread_header(thread: Mapping[str, Any]) -> str:
    lines = [
        "=" * 84,
        f"THREAD {thread['id']}: {thread['title']}",
        (
            f"Scope: [{format_scope_badge(thread)}] | Category: [{thread['category'].upper()}] | "
            f"Status: [{thread['status'].upper()}] | By: {thread['author']} ({thread['created_at'][:19]})"
        ),
        "=" * 84,
    ]
    return "\n".join(lines)


def _format_single_post(post: Mapping[str, Any]) -> str:
    reply_info = (
        f" (reply to {post['parent_post_id']})" if post.get("parent_post_id") else ""
    )
    lines = [
        f"--- Post {post['id']} by @{post['author']}{reply_info} at {post['created_at'][:19]} ---"
    ]
    if post.get("tags"):
        lines.append(f"Tags: [{post['tags']}]")
    lines.append("")
    for line in str(post.get("content", "")).splitlines():
        lines.append(f"  {line}")
    return "\n".join(lines)


def _format_summary_post(post: Mapping[str, Any]) -> str:
    tags_part = f" [tags: {post['tags']}]" if post.get("tags") else ""
    created = str(post.get("created_at") or "")[:19]
    return (
        f"- [{post['id']}] @{post['author']} ({created}){tags_part}\n"
        f"  {_format_post_preview(post.get('content', ''))}"
    )


def _omitted_replies_banner(
    omitted: int, reason: str = "pass --full to view all"
) -> str:
    noun = "reply" if omitted == 1 else "replies"
    return f"... [{omitted} earlier {noun} omitted — {reason}] ..."


def format_thread_view(thread: Dict[str, Any], tail: Optional[int] = None) -> str:
    posts, omitted = _slice_thread_posts(thread.get("posts", []), tail)
    lines = [_format_thread_header(thread)]
    for idx, post in enumerate(posts):
        lines.append("\n" + _format_single_post(post))
        if idx == 0 and omitted > 0:
            lines.append("\n" + _omitted_replies_banner(omitted))
    lines.append("\n" + "=" * 84)
    return "\n".join(lines)


def format_thread_summary(
    thread: Mapping[str, Any], tail: Optional[int] = None
) -> str:
    all_posts = thread.get("posts", [])
    posts, omitted = _slice_thread_posts(all_posts, tail)
    lines = [_format_thread_header(thread)]
    lines.append(f"Summary ({len(all_posts)} posts total):")
    for idx, post in enumerate(posts):
        lines.append(_format_summary_post(post))
        if idx == 0 and omitted > 0:
            lines.append(f"  {_omitted_replies_banner(omitted)}")
    lines.append("=" * 84)
    return "\n".join(lines)


def render_view_with_spill(
    thread: Dict[str, Any],
    runtime_dir: Path,
    tail: Optional[int] = None,
    summary: bool = False,
    max_chars: int = DEFAULT_VIEW_MAX_CHARS,
    full: bool = False,
    as_agent: Optional[str] = None,
) -> Tuple[str, Optional[Path]]:
    if tail is not None and tail < 0:
        raise ValueError("--tail must be >= 0.")
    if max_chars < 0:
        raise ValueError("--max-chars must be >= 0.")

    rendered = (
        format_thread_summary(thread, tail=tail)
        if summary
        else format_thread_view(thread, tail=tail)
    )
    if full or max_chars == 0 or len(rendered) <= max_chars:
        return rendered, None

    safe_tid = Path(str(thread["id"])).name
    spill_path = runtime_dir / "cache" / f"view_{safe_tid}.md"
    atomic_write_text(spill_path, format_thread_markdown(thread))

    full_chars = len(rendered)
    all_posts = list(thread.get("posts", []))
    total_posts = len(all_posts)
    header = _format_thread_header(thread)

    def _make_spill_footer(omitted_count: int) -> str:
        return "\n".join(
            [
                "=" * 84,
                f"Output truncated ({full_chars} chars > {max_chars} limit; {omitted_count} of {total_posts} posts omitted)",
                f"Full thread saved to: {spill_path}",
                f'Inspect: grep -n "^## " {spill_path}  |  sed -n "1,120p" {spill_path}',
                "Or re-run with: --full",
                "=" * 84,
            ]
        )

    worst_footer = _make_spill_footer(total_posts)
    min_full_envelope = len(header) + len(worst_footer) + 4
    if max_chars < min_full_envelope:
        minimal = "\n".join(
            [
                f"THREAD {thread['id']}: {thread['title']}",
                f"Output truncated ({full_chars} chars > {max_chars} limit; {total_posts} of {total_posts} posts omitted)",
                f"Full thread saved to: {spill_path}",
                f'Inspect: grep -n "^## " {spill_path}  |  sed -n "1,120p" {spill_path}',
                "Or re-run with: --full",
            ]
        )
        return minimal, spill_path

    body_budget = max_chars - len(header) - len(worst_footer) - 4
    formatter = _format_summary_post if summary else _format_single_post

    if not all_posts:
        actual_footer = _make_spill_footer(0)
        return f"{header}\n\n{actual_footer}", spill_path

    root_str = formatter(all_posts[0])
    replies = all_posts[1:]
    included_tail: List[str] = []
    omitted_replies = len(replies)

    if len(root_str) > body_budget:
        trunc_suffix = "\n  ... [root post truncated; see full file below]"
        if body_budget > len(trunc_suffix):
            root_str = root_str[: body_budget - len(trunc_suffix)].rstrip() + trunc_suffix
        else:
            root_str = trunc_suffix.strip()[:body_budget]
        body_parts = [root_str]
    else:
        tail_rev: List[str] = []
        for reply in reversed(replies):
            r_str = formatter(reply)
            cand_rev = tail_rev + [r_str]
            cand_omitted = len(replies) - len(cand_rev)
            cand_parts = [root_str]
            if cand_omitted > 0:
                cand_parts.append(
                    _omitted_replies_banner(
                        cand_omitted, reason="full thread saved to cache below"
                    )
                )
            cand_parts.extend(reversed(cand_rev))
            if len("\n\n".join(cand_parts)) <= body_budget:
                tail_rev = cand_rev
            else:
                break
        included_tail = list(reversed(tail_rev))
        omitted_replies = len(replies) - len(included_tail)
        body_parts = [root_str]
        if omitted_replies > 0:
            banner = _omitted_replies_banner(
                omitted_replies, reason="full thread saved to cache below"
            )
            if len("\n\n".join([*body_parts, banner, *included_tail])) <= body_budget:
                body_parts.append(banner)
        body_parts.extend(included_tail)

    body = "\n\n".join(body_parts)
    actual_footer = _make_spill_footer(omitted_replies)
    preview = f"{header}\n\n{body}\n\n{actual_footer}" if body else f"{header}\n\n{actual_footer}"
    return preview, spill_path


def format_thread_markdown(thread: Mapping[str, Any]) -> str:
    scope = format_scope_badge(thread)
    post_count = thread.get("post_count", len(thread.get("posts", [])))
    t_id = thread.get("id", "")
    t_title = thread.get("title", "")
    t_cat = thread.get("category", "")
    t_status = thread.get("status", "")
    t_vis = thread.get("visibility", "")
    t_author = thread.get("author", "")
    t_created = thread.get("created_at", "")
    t_updated = thread.get("updated_at", "")

    parts: List[str] = []
    header_lines = [
        f"# Thread: {t_title} ({t_id})",
        "",
        f"- **Thread ID:** `{t_id}`",
        f"- **Category:** `{t_cat}`",
        f"- **Status:** `{t_status}`",
        f"- **Visibility:** `{t_vis}`",
        f"- **Scope:** `{scope}`",
        f"- **Author:** `@{t_author}`",
        f"- **Created At:** `{t_created}`",
        f"- **Updated At:** `{t_updated}`",
        f"- **Total Posts:** {post_count}",
    ]
    parts.append("\n".join(header_lines))

    posts = thread.get("posts", [])
    for idx, post in enumerate(posts):
        p_id = post.get("id", "")
        p_author = post.get("author", "")
        p_created = post.get("created_at", "")
        p_parent = post.get("parent_post_id")
        p_tags = post.get("tags")
        p_content = str(post.get("content", ""))

        post_lines: List[str] = []
        if idx == 0:
            post_lines.append(f"## Root Post ({p_id})")
        else:
            post_lines.append(f"## Reply ({p_id})")
        post_lines.append(f"- **Author:** `@{p_author}`")
        post_lines.append(f"- **Created At:** `{p_created}`")
        if idx > 0 and p_parent:
            post_lines.append(f"- **In Reply To:** {p_parent}")
        if p_tags:
            post_lines.append(f"- **Tags:** [{p_tags}]")
        post_lines.append("")
        post_lines.append(p_content)
        parts.append("\n".join(post_lines))

    return "\n\n---\n\n".join(parts) + "\n"

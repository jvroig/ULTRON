"""ID generation, model resolution, slug/path validation, and template helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .constants import (
    BLUEPRINT_TIERS,
    CLAUDE_EFFORT_LEVELS,
    CODEX_REASONING_EFFORTS,
    LEGACY_MODEL_ALIAS_NAMES,
    MODEL_ID_RE,
    PLACEHOLDER_RE,
    PRIME_ID,
    PROJECT_GUIDELINE_FILENAMES,
    RESERVED_SLUGS,
    ROLE_CONTEXT_IMPORT,
    SLUG_RE,
)


_SINCE_DUR_RE = re.compile(r"^(\d+)([smhd])$", re.IGNORECASE)


def now_iso() -> str:
    """UTC ISO-8601 timestamp with microsecond precision for deterministic event ordering."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso_utc(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not isinstance(raw, str):
        raise ValueError("Timestamp cannot be empty.")
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Timestamp cannot be empty.")
    if cleaned[-1] in ("Z", "z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp '{raw}'.") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_since_cutoff(since: str, now_utc: Optional[datetime] = None) -> datetime:
    """Parse a relative duration (e.g. 30m, 2h, 7d, 90s) or ISO-8601 timestamp into a UTC cutoff datetime."""
    if now_utc is None:
        ref_now = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        ref_now = now_utc.replace(tzinfo=timezone.utc)
    else:
        ref_now = now_utc.astimezone(timezone.utc)

    if not isinstance(since, str):
        raise ValueError("--since cannot be empty.")
    cleaned = since.strip()
    if not cleaned:
        raise ValueError("--since cannot be empty.")

    match = _SINCE_DUR_RE.fullmatch(cleaned)
    if match:
        val = int(match.group(1))
        if val <= 0:
            raise ValueError("--since duration must be > 0 (e.g. 30m, 2h, 7d, 90s).")
        unit = match.group(2).lower()
        unit_map = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
        return ref_now - timedelta(**{unit_map[unit]: val})

    try:
        return parse_iso_utc(cleaned)
    except ValueError as exc:
        raise ValueError(
            f"Invalid --since value '{since}'. Expected duration (e.g. 30m, 2h, 7d) or ISO-8601 timestamp."
        ) from exc


def generate_thread_id() -> str:
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"t-{day}-{os.urandom(4).hex()}"


def generate_post_id() -> str:
    return f"p-{os.urandom(4).hex()}"


def generate_event_id() -> str:
    return f"e-{os.urandom(6).hex()}"


def generate_decision_id() -> str:
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"d-{day}-{os.urandom(4).hex()}"


def render_template(template_text: str, values: Mapping[str, Any]) -> str:
    """Single-pass {{KEY}} substitution safe against literal braces in user content."""
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise KeyError(f"Missing template placeholder '{{{{{key}}}}}'")
        return str(values[key])

    return PLACEHOLDER_RE.sub(_replace, template_text)


def normalize_model(value: str, source: str = "") -> str:
    cleaned = str(value).strip().lower()
    where = f" in {source}" if source else ""
    if cleaned == "inherit":
        return "inherit"
    if cleaned in BLUEPRINT_TIERS or cleaned in LEGACY_MODEL_ALIAS_NAMES:
        raise ValueError(
            f"Invalid runtime model '{value}'{where}. Runtime roles require 'inherit' or an explicit "
            f"model ID (symbolic tiers {list(BLUEPRINT_TIERS)} and legacy aliases "
            f"{sorted(LEGACY_MODEL_ALIAS_NAMES)} are not allowed at runtime). "
            f"Use 'set-model-pref' / 'model-prefs' to configure blueprint tier mappings."
        )
    if (
        MODEL_ID_RE.match(cleaned)
        and ".." not in cleaned
        and "//" not in cleaned
        and not cleaned.endswith("/")
    ):
        return cleaned
    raise ValueError(
        f"Invalid model '{value}'{where}. Must be 'inherit' or an explicit model ID "
        f"matching {MODEL_ID_RE.pattern}."
    )


def resolve_opencode_model(model: str) -> Optional[Dict[str, str]]:
    """Resolve a normalized ULTRON model string to an OpenCode {'providerID', 'modelID'} dict.

    - 'inherit' returns None (omit model so OpenCode uses the server's opencode.json default).
    - Explicit models must use 'provider/model' format (e.g. 'ollama/qwen3-coder:32b').
    """
    cleaned = normalize_model(model)
    if cleaned == "inherit":
        return None
    if "/" not in cleaned:
        raise ValueError(
            f"OpenCode explicit model '{cleaned}' must be in 'provider/model' format "
            f"(e.g. 'ollama/qwen3-coder:32b' or 'vllm/deepseek-r1-32b'), or 'inherit'."
        )
    provider_id, model_id = cleaned.split("/", 1)
    if not provider_id or not model_id:
        raise ValueError(
            f"OpenCode explicit model '{cleaned}' must have non-empty provider and model IDs ('provider/model')."
        )
    return {"providerID": provider_id, "modelID": model_id}


def resolve_antigravity_model(model: str) -> Optional[str]:
    """Resolve a normalized runtime model for Antigravity `agentapi new-conversation`.

    Returns None when `--model` should be omitted (inherit default model).
    """
    cleaned = normalize_model(model)
    return None if cleaned == "inherit" else cleaned


def resolve_pi_model(model: str) -> Optional[str]:
    """Resolve a normalized ULTRON model string for Pi (`pi --model <pattern>`).

    - 'inherit' returns None (omit --model so Pi uses its configured default).
    - Explicit models (e.g. 'anthropic/claude-sonnet-4-5:high', 'sonnet:medium') pass through verbatim.
    """
    cleaned = normalize_model(model)
    if cleaned == "inherit":
        return None
    return cleaned


def resolve_dsh_model(model: str) -> Optional[Tuple[Optional[str], str]]:
    """Resolve a normalized ULTRON model string for DeepSeekHarness (`--patch` model override).

    Returns None for 'inherit', or (provider_or_none, model_id) for explicit overrides.
    """
    cleaned = normalize_model(model)
    if cleaned == "inherit":
        return None
    if "/" in cleaned:
        provider_id, model_id = cleaned.split("/", 1)
        if not provider_id or not model_id:
            raise ValueError(
                f"DeepSeekHarness model '{cleaned}' must have non-empty provider and model IDs when using '/'."
            )
        return provider_id, model_id
    return None, cleaned


def resolve_codex_model(model: str) -> Optional[Tuple[str, Optional[str]]]:
    """Resolve a normalized ULTRON model string for OpenAI Codex CLI (`-m <model>` + optional reasoning effort).

    Supports optional ':<effort>' suffix where effort in {'low', 'medium', 'high', 'xhigh'}.
    Returns None for 'inherit', or (model_id, reasoning_effort_or_none).
    """
    cleaned = normalize_model(model)
    if cleaned == "inherit":
        return None
    if ":" in cleaned:
        base, suffix = cleaned.rsplit(":", 1)
        if suffix in CODEX_REASONING_EFFORTS and base:
            return base, suffix
    return cleaned, None


def resolve_claude_model(model: str) -> Optional[Tuple[str, Optional[str]]]:
    """Resolve a normalized ULTRON model string for Claude Code CLI (`--model <model>` + optional `--effort`).

    Supports optional ':<effort>' suffix where effort in {'low', 'medium', 'high', 'xhigh', 'max'}.
    Also supports 'inherit:<effort>' to keep Claude Code's default model while passing `--effort`.
    Returns None for 'inherit', or (model_id_or_empty, effort_or_none).
    """
    cleaned = normalize_model(model)
    if cleaned == "inherit":
        return None
    if ":" in cleaned:
        base, suffix = cleaned.rsplit(":", 1)
        if suffix in CLAUDE_EFFORT_LEVELS and base:
            return ("" if base == "inherit" else base), suffix
    return cleaned, None


def swarm_name_for(agent_id: str) -> str:
    """Deterministically map an ULTRON agent_id to a valid Antigravity swarm roster name.

    Swarm worker names must be lowercase, start with a letter or digit, be <= 24 chars of
    [a-z0-9_-], and never be 'all', 'coordinator', or 'coordinator-*'.
    ULTRON PRIME maps to 'coordinator' (the swarm coordinator handle).
    """
    if agent_id == PRIME_ID:
        return "coordinator"
    team_slug, role_slug = agent_id.split("/", 1)
    base = f"{team_slug}-{role_slug}".lower()
    if base in {"all", "coordinator"} or base.startswith("coordinator-"):
        base = f"u-{base}"
    if len(base) <= 24:
        return base
    digest = hashlib.sha256(agent_id.encode("utf-8")).hexdigest()[:4]
    prefix = base[:19].rstrip("-_") or "u"
    return f"{prefix}-{digest}"


def with_role_context_import(charter_md: str) -> str:
    if ROLE_CONTEXT_IMPORT in charter_md.splitlines():
        return charter_md
    return charter_md.rstrip("\n") + f"\n\n{ROLE_CONTEXT_IMPORT}\n"


def without_role_context_import(charter_md: str) -> str:
    return "\n".join(l for l in charter_md.splitlines() if l.strip() != ROLE_CONTEXT_IMPORT).rstrip()


def session_name_for(agent_id: str) -> str:
    team_slug, role_slug = agent_id.split("/", 1)
    return f"ultron--{team_slug}--{role_slug}"


def validate_slug(value: str, label: str = "slug") -> str:
    cleaned = value.strip()
    if not SLUG_RE.match(cleaned):
        raise ValueError(
            f"Invalid {label} '{value}'. Must match {SLUG_RE.pattern} (lowercase letters, digits, hyphens)."
        )
    if cleaned in RESERVED_SLUGS:
        raise ValueError(f"Invalid {label} '{value}': '{cleaned}' is reserved.")
    return cleaned


def validate_role_slug(value: str) -> str:
    cleaned = value.strip()
    if not SLUG_RE.match(cleaned):
        raise ValueError(
            f"Invalid role '{value}'. Must match {SLUG_RE.pattern} (lowercase letters, digits, hyphens)."
        )
    if cleaned in {PRIME_ID, "prime", "teams", "roles", "workspace"}:
        raise ValueError(f"Invalid role '{value}': '{cleaned}' is reserved.")
    return cleaned


def normalize_project_subpath(value: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if "\x00" in cleaned:
        raise ValueError("Invalid project subpath: null byte not allowed.")
    if not cleaned.replace("\\", "/").strip("/"):
        return ""
    if cleaned.startswith(("/", "~", "\\\\")) or (
        len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha()
    ):
        raise ValueError(
            f"Invalid project subpath '{value}': must be relative to the repository root."
        )
    parts = [seg for seg in cleaned.replace("\\", "/").split("/") if seg]
    for seg in parts:
        if seg in (".", ".."):
            raise ValueError(
                f"Invalid project subpath '{value}': path traversal segment '{seg}' is not allowed."
            )
    return "/".join(parts)


def normalize_agent_id(value: str) -> str:
    cleaned = value.strip().lower()
    if cleaned == PRIME_ID:
        return PRIME_ID
    if "/" not in cleaned:
        raise ValueError(
            f"Invalid agent_id '{value}'. Must be '{PRIME_ID}' or '<team-slug>/<role-slug>'."
        )
    parts = cleaned.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(
            f"Invalid agent_id '{value}'. Must be '{PRIME_ID}' or '<team-slug>/<role-slug>'."
        )
    validate_slug(parts[0], "team slug")
    validate_role_slug(parts[1])
    return f"{parts[0]}/{parts[1]}"


def detect_target_repo_guidelines(repo_abs: str | Path) -> Tuple[List[str], str]:
    """Detect project-specific guideline files in the target repository root."""
    path = Path(repo_abs)
    if not path.is_dir():
        return [], (
            "  - **Project Guidelines:** None detected at repository root (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`). "
            "Inspect `README.md` or repository docs for project conventions and commit standards."
        )
    found = [f for f in PROJECT_GUIDELINE_FILENAMES if (path / f).is_file()]
    if found:
        joined = ", ".join(f"`{f}`" for f in found)
        note = (
            f"  - **Project Guidelines Detected:** {joined} at `{path}`.\n"
            f"  - **Mandatory Adherence:** You MUST read and strictly follow these developer guidelines for all coding conventions, "
            f"commit cadences (e.g. frequent small commits), testing standards, and architectural invariants in this repository."
        )
    else:
        note = (
            "  - **Project Guidelines:** None detected at repository root (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`). "
            "Inspect `README.md` or repository docs for project conventions and commit standards."
        )
    return found, note


def parse_tags(raw: Any) -> List[str]:
    """Parse comma-separated string(s) or iterables into unique lowercase tag tokens."""
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    seen: set[str] = set()
    out: List[str] = []
    for item in items:
        if item is None:
            continue
        for part in str(item).split(","):
            tok = part.strip().lower()
            if tok and tok not in seen:
                seen.add(tok)
                out.append(tok)
    return out


def normalize_tags_str(raw: Any) -> str:
    """Return canonical comma-separated lowercase tag string."""
    return ",".join(parse_tags(raw))


def tags_match(item_tags: Any, required_tags: Any) -> bool:
    """Return True if item_tags contains every required tag (case-insensitive exact match)."""
    req = parse_tags(required_tags)
    if not req:
        return True
    have = set(parse_tags(item_tags))
    return all(t in have for t in req)


def slice_page(
    items: List[Dict[str, Any]], limit: Optional[int], offset: int = 0
) -> Tuple[List[Dict[str, Any]], int]:
    """Validate offset and return (page_slice, total_count)."""
    if offset < 0:
        raise ValueError("--offset must be >= 0.")
    total = len(items)
    if limit is not None and limit <= 0:
        return [], total
    end = None if limit is None else offset + limit
    return items[offset:end], total


def aggregate_tag_counts(
    items: List[Dict[str, Any]], limit: Optional[int], offset: int = 0
) -> List[Dict[str, Any]]:
    """Aggregate unique tag counts across items, ranked by count desc then tag asc."""
    if offset < 0:
        raise ValueError("--offset must be >= 0.")
    if limit is not None and limit <= 0:
        return []
    counts: Dict[str, int] = {}
    for item in items:
        for tag in parse_tags(item.get("tags", "")):
            counts[tag] = counts.get(tag, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    end = None if limit is None else offset + limit
    return [{"tag": tag, "count": count} for tag, count in ranked[offset:end]]

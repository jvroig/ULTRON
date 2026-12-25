#!/usr/bin/env python3
"""
ULTRON Core (ultron/core/core.py)
Thin executable CLI entrypoint and 100% backward-compatible import facade over the
modular `ultron.core` pure-stdlib package.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from ultron.core import fs_io as _fs_io
from ultron.core.adapters import (
    HARNESS_ADAPTERS,
    AntigravityAdapter,
    ClaudeCodeAdapter,
    CodexAdapter,
    DshAdapter,
    HarnessAdapter,
    OpenCodeAdapter,
    PiAdapter,
    QueuedTurnAdapter,
    _role_worktrees_from_specs,
    harness_adapter,
    resolve_harness,
    resolve_harness_or_blank,
)
from ultron.core.cli import main
from ultron.core.cli_parser import AGENT_HELP_FOOTER, SKILL_QUICK_REFERENCE, build_parser
from ultron.core.constants import (
    AGENTAPI_BIN_ENV,
    ANTIGRAVITY_BRAIN_DIR_ENV,
    ANTIGRAVITY_DAEMON_DIR_ENV,
    ANTIGRAVITY_ENV_MARKERS,
    BG_SESSION_ID_RE,
    BLUEPRINT_TIERS,
    CLAUDE_BIN_ENV,
    CLAUDE_DOORBELL_MODEL,
    CLAUDE_EFFORT_LEVELS,
    CODEX_BIN_ENV,
    CODEX_ENV_MARKERS,
    CODEX_REASONING_EFFORTS,
    CORE_DIR,
    DEFAULT_DOORBELL_POLL_INTERVAL,
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    DEFAULT_MODEL,
    DEFAULT_OPENCODE_URL,
    DEFAULT_REPO_ROOT,
    DEFAULT_TEAM_LIFESPAN,
    DEFAULT_VIEW_MAX_CHARS,
    DOORBELL_OUTBOX_DIRNAME,
    DOORBELL_VERIFY_FAIL_STATES,
    DSH_BIN_ENV,
    DSH_ENV_MARKERS,
    DSH_HOME_ENV,
    HARNESS_ENV,
    HARNESS_TOOLS,
    LEGACY_MODEL_ALIAS_NAMES,
    MODEL_ID_RE,
    MODEL_PREFS_ENV,
    MODEL_PREFS_SCHEMA_VERSION,
    OPENCODE_ENV_MARKERS,
    OPENCODE_SERVER_PASS_ENV,
    OPENCODE_SERVER_USER_ENV,
    OPENCODE_URL_ENV,
    PI_BIN_ENV,
    PI_ENV_MARKERS,
    PLACEHOLDER_RE,
    PRIME_ID,
    PRIME_ONLY_COMMANDS,
    PROJECT_GUIDELINE_FILENAMES,
    RESERVED_SLUGS,
    ROLE_CLAUDE_SETTINGS,
    ROLE_CONTEXT_FILENAME,
    ROLE_CONTEXT_IMPORT,
    ROLE_ID_ENV,
    SECRET_FIELD_NAMES,
    SESSIONS_BACKUP_COUNT,
    SLUG_RE,
    SUPPRESSING_MEMORY_FILES,
    TEMPLATES_DIR,
    TURN_WORKERS_DIRNAME,
    ULTRON_DIR,
    VALID_AGENT_STATUSES,
    VALID_DECISION_ORIGINS,
    VALID_DECISION_REVIEW_STATUSES,
    VALID_DECISION_SCOPES,
    VALID_PROJECT_RELATIONS,
    VALID_PROJECT_STATUSES,
    VALID_PROVIDER_KINDS,
    VALID_TEAM_LIFESPANS,
    VALID_TEAM_STATUSES,
    VALID_THREAD_STATUSES,
    VALID_VISIBILITIES,
    VALID_WORKSPACES,
    VIEW_SUMMARY_PREVIEW_MAX_CHARS,
)
from ultron.core.engine import UltronCore
from ultron.core.formatters import (
    _format_post_preview,
    _format_single_post,
    _format_summary_post,
    _format_thread_header,
    _omitted_replies_banner,
    _slice_thread_posts,
    format_agent_table,
    format_decision_list,
    format_decision_view,
    format_digest_posts,
    format_org_tree,
    format_project_info,
    format_project_list,
    format_scope_badge,
    format_thread_markdown,
    format_thread_summary,
    format_thread_view,
    render_view_with_spill,
)
from ultron.core.fs_io import _fsync_dir, append_jsonl_event
from ultron.core.turn_worker import (
    _ACTIVE_RUNTIME_DIR,
    _atomic_write_json,
    _extract_json_session_id,
    _pid_is_alive,
    _read_turns_log_tail,
    _with_runtime_dir,
    drain_doorbell_outbox,
    drain_turn_worker,
    enqueue_doorbell_outbox,
    get_active_runtime_dir,
    spawn_turn_worker_process,
    watch_turn_queues,
)
from ultron.core.utils import (
    detect_target_repo_guidelines,
    generate_decision_id,
    generate_event_id,
    generate_post_id,
    generate_thread_id,
    normalize_agent_id,
    normalize_model,
    normalize_project_subpath,
    now_iso,
    parse_iso_utc,
    parse_since_cutoff,
    render_template,
    resolve_antigravity_model,
    resolve_claude_model,
    resolve_codex_model,
    resolve_dsh_model,
    resolve_opencode_model,
    resolve_pi_model,
    session_name_for,
    swarm_name_for,
    validate_role_slug,
    validate_slug,
    with_role_context_import,
    without_role_context_import,
)


def atomic_write_json(target_path: Path, data: Any) -> None:
    """Atomic JSON write honoring `ultron.core.core._fsync_dir` monkeypatches."""
    return _fs_io.atomic_write_json(target_path, data, _fsync_dir_fn=_fsync_dir)


def atomic_write_text(target_path: Path, text: str) -> None:
    """Atomic text write honoring `ultron.core.core._fsync_dir` monkeypatches."""
    return _fs_io.atomic_write_text(target_path, text, _fsync_dir_fn=_fsync_dir)


if __name__ == "__main__":
    sys.exit(main())

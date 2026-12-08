#!/usr/bin/env python3
"""
ULTRON Core (ultron/core/core.py)
Pure Git-native org registry, N-layer Hive team/role scaffolder, lifecycle coordinator,
and append-only JSONL message board for ULTRON (Universal Layered Team & Role Orchestration Network).

Storage Architecture (Zero SQLite / Zero External Dependencies):
- Org & Role Definitions (Git-tracked):
    ultron/hive/.../<team-slug>/team.json
    ultron/hive/.../<team-slug>/roles/<role-slug>/role.json
- Live Session Bindings: doorbell address, session ID, harness (Gitignored ephemeral runtime state):
    ultron/core/.runtime/sessions.json
- Message Board Threads (Git-tracked, conflict-free via *.jsonl merge=union):
    ultron/core/threads/<thread_id>.jsonl  (1 append-only JSON event per line)
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple
import urllib.error
import urllib.parse
import urllib.request

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from ultron.core import fs_io as _fs_io
from ultron.core.constants import (
    AGENTAPI_BIN_ENV,
    ANTIGRAVITY_BRAIN_DIR_ENV,
    ANTIGRAVITY_DAEMON_DIR_ENV,
    ANTIGRAVITY_ENV_MARKERS,
    BG_SESSION_ID_RE,
    BLUEPRINT_TIERS,
    CLAUDE_BIN_ENV,
    CLAUDE_DOORBELL_MODEL,
    CODEX_BIN_ENV,
    CODEX_ENV_MARKERS,
    CODEX_REASONING_EFFORTS,
    CORE_DIR,
    DEFAULT_CONTEXT_DIGEST_MAX_BYTES,
    DEFAULT_DOORBELL_POLL_INTERVAL,
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    DEFAULT_MODEL,
    DEFAULT_OPENCODE_URL,
    DEFAULT_REPO_ROOT,
    DEFAULT_TEAM_LIFESPAN,
    DEFAULT_VIEW_MAX_CHARS,
    DOORBELL_VERIFY_FAIL_STATES,
    DSH_BIN_ENV,
    DSH_ENV_MARKERS,
    DSH_HOME_ENV,
    EMPTY_CONTEXT_DIGEST,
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
from ultron.core.fs_io import _fsync_dir, append_jsonl_event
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
    render_template,
    resolve_antigravity_model,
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
    return _fs_io.atomic_write_json(target_path, data, _fsync_dir_fn=_fsync_dir)


def atomic_write_text(target_path: Path, text: str) -> None:
    return _fs_io.atomic_write_text(target_path, text, _fsync_dir_fn=_fsync_dir)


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
from ultron.core.turn_worker import (
    _ACTIVE_RUNTIME_DIR,
    _atomic_write_json,
    _extract_json_session_id,
    _pid_is_alive,
    _read_turns_log_tail,
    _with_runtime_dir,
    drain_turn_worker,
    get_active_runtime_dir,
    watch_turn_queues,
)


from ultron.core.engine import UltronCore


from ultron.core.formatters import (
    _format_post_preview,
    _format_single_post,
    _format_summary_post,
    _format_thread_header,
    _omitted_replies_banner,
    _slice_thread_posts,
    _truncate_utf8_bytes,
    format_agent_table,
    format_decision_list,
    format_decision_view,
    format_org_tree,
    format_project_info,
    format_project_list,
    format_scope_badge,
    format_thread_markdown,
    format_thread_summary,
    format_thread_view,
    render_view_with_spill,
)


# ----------------------------------------------------------------------
# CLI Entrypoint
# ----------------------------------------------------------------------

AGENT_HELP_FOOTER = (
    "Agent quick-reference:\n"
    "  Run `python3 ultron/core/core.py --skill` for the compact agent CLI cheatsheet."
)

SKILL_QUICK_REFERENCE = """\
# ULTRON Core CLI — Agent Quick-Reference
Invoke as: `python3 ultron/core/core.py <command> [args]`

## 1. Startup Hydration (Run on First Wakeup)
  python3 ultron/core/core.py list --as <team>/<role> --visibility personal
  python3 ultron/core/core.py list --as <team>/<role> --visibility team
  python3 ultron/core/core.py list --as <team>/<role> --visibility global
  python3 ultron/core/core.py directory <team>/<role>

## 2. Board Reads & Search
  python3 ultron/core/core.py list --as <team>/<role> [--visibility personal|team|global] [--status open|resolved]
  python3 ultron/core/core.py view <thread_id> --as <team>/<role> [--tail N] [--summary] [--max-chars N] [--full]
  python3 ultron/core/core.py search "<query>" --as <team>/<role>

## 3. Board Writes (--as aliases --author; --body aliases --content)
  python3 ultron/core/core.py new-thread --author <team>/<role> \\
      --visibility personal|team|global [--with-team <other-team>] \\
      --category task|spec|review|decision|lesson|general \\
      --title "<title>" --content "<body>"
  python3 ultron/core/core.py reply <thread_id> --author <team>/<role> --content "<body>"

## 4. Discovery & Reactive Doorbell (Always Doorbell After Posting)
  python3 ultron/core/core.py directory [--team <slug>] [--owns <topic>]
  python3 ultron/core/core.py whois <agent_id> --id-only
  python3 ultron/core/core.py doorbell <agent_id> "Doorbell: Posted on Thread <thread_id> ..." --from <team>/<role> [--verify] [--verify-timeout N]

## 5. Diagnostics & Prime Lifecycle Flags
  python3 ultron/core/core.py liveness [team] [--explain] [--json]
  python3 ultron/core/core.py model-prefs [--harness <h> | --provider <p>] [--json]
  # Prime only:
  #   create-team --workspace inherit|branch --provider <slug> --model <id|inherit>
  #   stop-team [--cascade] [--force-worktree]
  #   set-model-pref <harness> --small <m> --medium <m> --large <m> [--notes <text>]
  #   remove-model-pref <harness>
  #   add-provider --slug <s> --name <n> --small <m> --medium <m> --large <m> [...]
  #   remove-provider <slug>

## 6. Governance Rules
  - Never poll the board in a loop; post your update, doorbell the next peer, and end your turn.
  - Always pass --as / --author / --from with your <team>/<role> identity.
  - Only `ultron-prime` may create, spawn, activate, or stop teams and roles.
"""


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--root", default=argparse.SUPPRESS, help="Override ULTRON repository root"
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output",
    )

    parser = argparse.ArgumentParser(
        description="ULTRON Core: Pure Git-Native Org Registry, N-Layer Hive Scaffolder & JSONL Message Board",
        epilog=AGENT_HELP_FOOTER,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--skill",
        action="store_true",
        default=False,
        help="Print compact agent CLI quick-reference and exit",
    )
    parser.add_argument(
        "--root", dest="_global_root", default=None, help="Override ULTRON repository root"
    )
    parser.add_argument(
        "--json",
        dest="_global_json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON output",
    )
    sub = parser.add_subparsers(dest="command", required=False)

    def add_cmd(
        name: str, help_text: str, aliases: Optional[List[str]] = None
    ) -> argparse.ArgumentParser:
        return sub.add_parser(name, aliases=aliases or [], help=help_text, parents=[common])

    # register-prime
    p_prime = add_cmd("register-prime", "Register/update ULTRON PRIME's doorbell address")
    p_prime.add_argument("--id", required=True, help="ULTRON PRIME doorbell address (conversation UUID or session name)")
    p_prime.add_argument("--harness", default=None, help=f"Harness running PRIME (default: ${HARNESS_ENV}, then auto-detect)")

    # org-tree
    p_ot = add_cmd("org-tree", "Display full N-layer Hive organization tree")
    p_ot.add_argument("--all", dest="show_all", action="store_true", help="Include archived ephemeral teams")

    # blueprints
    add_cmd("blueprints", "List available Team Blueprints in ultron/core/blueprints/")

    # blueprint-info
    p_bpi = add_cmd("blueprint-info", "Show full details, roster, and workflow of a Team Blueprint")
    p_bpi.add_argument("slug", help="Blueprint slug (e.g. coding-light)")

    # save-blueprint
    p_sbp = add_cmd(
        "save-blueprint",
        "Export an existing Hive team's roster and charters into a reusable Team Blueprint",
    )
    p_sbp.add_argument("team", help="Source Hive team slug")
    p_sbp.add_argument("--slug", required=True, help="New blueprint slug (kebab-case)")
    p_sbp.add_argument("--name", required=True, help="Human-readable blueprint title")
    p_sbp.add_argument("--description", required=True, help="Blueprint summary description")
    p_sbp.add_argument("--when-to-use", default="", help="Guidance on when to select this blueprint")
    p_sbp.add_argument("--workflow-summary", default="", help="One-line pipeline summary")
    p_sbp.add_argument("--overwrite", action="store_true", help="Overwrite existing blueprint")

    # create-team
    p_ct = add_cmd("create-team", "Create a team folder in ultron/hive/ and register it")
    p_ct.add_argument("--slug", required=True, help="Unique team slug (kebab-case)")
    p_ct.add_argument(
        "--name",
        default="",
        help="Human-readable team name (optional when --blueprint is provided)",
    )
    p_ct.add_argument("--mission", required=True, help="Team mission and scope boundaries")
    p_ct.add_argument("--harness", default="", help="Harness this team runs on (default: Prime's)")
    p_ct.add_argument(
        "--blueprint",
        default=None,
        help="Optional Team Blueprint slug (e.g. coding-light) to scaffold full roster and workflow",
    )
    p_ct.add_argument(
        "--parent",
        default=None,
        help="Parent team slug (omit for Layer 1 under ULTRON PRIME)",
    )
    p_ct.add_argument(
        "--model",
        default=None,
        type=normalize_model,
        help="Override model for all roles ('inherit' or explicit model ID; overrides --provider and harness preferences)",
    )
    p_ct.add_argument(
        "--provider",
        default="",
        help="Optional named GPU provider slug from ultron/core/model_preferences.json",
    )
    p_ct.add_argument(
        "--workspace",
        default="inherit",
        choices=sorted(VALID_WORKSPACES),
        help="Workspace mode (default: inherit)",
    )
    p_ct.add_argument(
        "--lead-responsibilities",
        default="",
        help="Optional custom Team Lead responsibilities",
    )
    p_ct.add_argument(
        "--target-repo",
        default="",
        help="Optional external target repository path (e.g. ~/Dev/XCOMBench)",
    )
    p_ct.add_argument(
        "--project",
        default="",
        help="Optional project slug from ultron/core/projects/ to bind this team to",
    )
    p_ct.add_argument(
        "--lifespan",
        default=None,
        choices=sorted(VALID_TEAM_LIFESPANS),
        help=f"Team lifespan: {', '.join(sorted(VALID_TEAM_LIFESPANS))} (default: {DEFAULT_TEAM_LIFESPAN})",
    )
    p_ct.add_argument(
        "--ephemeral",
        action="store_true",
        help="Shorthand for --lifespan ephemeral (auto-archives when disabled)",
    )

    # add-role
    p_ar = add_cmd("add-role", "Add a specialist role to a team")
    p_ar.add_argument("--team", required=True, help="Team slug")
    p_ar.add_argument(
        "--role", required=True, help="Role slug (e.g. coder, reviewer, designer)"
    )
    p_ar.add_argument("--title", required=True, help="Human-readable role title")
    p_ar.add_argument(
        "--responsibilities", required=True, help="Role duties and deliverables"
    )
    p_ar.add_argument(
        "--model",
        default=None,
        type=normalize_model,
        help="Override model ('inherit' or explicit model ID) for this role",
    )
    p_ar.add_argument(
        "--read-only",
        action="store_true",
        help="Enforce [READ-ONLY ROLE MODE] prompt guardrails while preserving run_command for core.py",
    )
    p_ar.add_argument(
        "--no-mcp", action="store_true", help="Disable MCP tools (EnableMCPTools=False)"
    )
    p_ar.add_argument(
        "--target-repo",
        default="",
        help="Optional role-level target repository override",
    )
    p_ar.add_argument(
        "--harness",
        default="",
        help=f"Optional role-level harness override ({', '.join(sorted(HARNESS_ADAPTERS))}); defaults to team harness",
    )

    # set-harness
    p_sh = add_cmd("set-harness", "Set or clear the harness a team or single role runs on (team must be stopped)")
    p_sh.add_argument("team", help="Team slug")
    p_sh.add_argument("harness", nargs="?", default="", help=f"One of {sorted(HARNESS_ADAPTERS)}; omit or pass --clear to inherit")
    p_sh.add_argument("--role", default=None, help="Optional single role slug to override instead of the team default")
    p_sh.add_argument("--clear", action="store_true", help="Clear harness override back to inheriting team/Prime")

    p_sm = add_cmd("set-model", "Update the persisted model ('inherit' or explicit model ID) for a team or single role (Prime-only)")
    p_sm.add_argument("team", help="Team slug")
    p_sm.add_argument("model", nargs="?", default="", help="Explicit model ID or 'inherit'; omit with --role --clear")
    p_sm.add_argument("--role", default=None, help="Optional single role slug to update instead of the whole team")
    p_sm.add_argument("--clear", action="store_true", help="With --role, clear role override to inherit team default_model")

    # model-prefs / set-model-pref / remove-model-pref / add-provider / remove-provider
    p_mp = add_cmd("model-prefs", "Show saved per-harness model preferences and named providers")
    p_mp.add_argument("--harness", default="", help="Filter by harness slug")
    p_mp.add_argument("--provider", default="", help="Filter by provider slug")

    p_smp = add_cmd("set-model-pref", "Set per-harness small/medium/large model preferences (Prime-only)")
    p_smp.add_argument("harness", help=f"Harness slug ({', '.join(sorted(HARNESS_ADAPTERS))})")
    p_smp.add_argument("--small", required=True, type=normalize_model, help="Explicit model ID (or 'inherit') for small tier")
    p_smp.add_argument("--medium", required=True, type=normalize_model, help="Explicit model ID (or 'inherit') for medium tier")
    p_smp.add_argument("--large", required=True, type=normalize_model, help="Explicit model ID (or 'inherit') for large tier")
    p_smp.add_argument("--notes", default="", help="Optional notes for this harness preference")

    p_rmp = add_cmd("remove-model-pref", "Remove saved model preferences for a harness (Prime-only)")
    p_rmp.add_argument("harness", help=f"Harness slug ({', '.join(sorted(HARNESS_ADAPTERS))})")

    p_ap = add_cmd("add-provider", "Register or update a named self-hosted/external GPU provider (Prime-only)")
    p_ap.add_argument("--slug", required=True, help="Provider slug (kebab-case)")
    p_ap.add_argument("--name", required=True, help="Human-readable provider name")
    p_ap.add_argument("--kind", default="local", choices=sorted(VALID_PROVIDER_KINDS), help="Provider kind (local or remote)")
    p_ap.add_argument("--hardware", default="", help="Hardware description (e.g. 'NVIDIA RTX 4070 Ti Super 16GB')")
    p_ap.add_argument("--endpoint", default="", help="Provider API base URL (no embedded credentials)")
    p_ap.add_argument("--context-window", default="", help="Effective context window (e.g. '64K')")
    p_ap.add_argument("--harnesses", default="", help="Comma-separated compatible harness slugs")
    p_ap.add_argument("--models", default="", help="Comma-separated explicit model IDs served by this provider")
    p_ap.add_argument("--small", required=True, type=normalize_model, help="Explicit model ID for small tier")
    p_ap.add_argument("--medium", required=True, type=normalize_model, help="Explicit model ID for medium tier")
    p_ap.add_argument("--large", required=True, type=normalize_model, help="Explicit model ID for large tier")
    p_ap.add_argument("--notes", default="", help="Optional provider notes")

    p_rp = add_cmd("remove-provider", "Remove a named provider from model preferences (Prime-only)")
    p_rp.add_argument("slug", help="Provider slug to remove")

    p_db = add_cmd("doorbell", "Wake an agent on any harness from a shell")
    p_db.add_argument("agent_id", nargs="?", default=None, help="Target agent id (e.g. docs/lead or ultron-prime)")
    p_db.add_argument("message", nargs="?", default=None, help="Message text")
    p_db.add_argument("--target", "--to", dest="target_opt", default=None, help="Alias for positional agent_id")
    p_db.add_argument("--message", "--content", "--body", "-m", dest="message_opt", default=None, help="Alias for positional message")
    p_db.add_argument("--from", "--as", "--author", dest="sender", default="", help="Your agent id, prefixed to the message")
    p_db.add_argument(
        "--verify",
        action="store_true",
        help="Poll briefly after delivery to verify target pickup or surface stalls/errors",
    )
    p_db.add_argument(
        "--verify-timeout",
        type=float,
        default=DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        help=f"Seconds to wait for pickup verification (default: {DEFAULT_DOORBELL_VERIFY_TIMEOUT})",
    )

    p_str = add_cmd(
        "set-target-repo",
        "Set or clear the external target repository for a team or role",
    )
    p_str.add_argument("team", help="Team slug")
    p_str.add_argument(
        "target_repo",
        nargs="?",
        default="",
        help="Target repository path (e.g. ~/Dev/XCOMBench); omit with --clear",
    )
    p_str.add_argument(
        "--role", default=None, help="Optional single role slug to override"
    )
    p_str.add_argument(
        "--cascade",
        action="store_true",
        help="Apply target repository to all descendant child teams",
    )
    p_str.add_argument(
        "--clear",
        action="store_true",
        help="Clear target repository back to local ULTRON repo",
    )

    p_slf = add_cmd("set-lifespan", "Update a team's lifespan or archival state (Prime-only)")
    p_slf.add_argument("team", help="Team slug")
    p_slf.add_argument(
        "lifespan",
        nargs="?",
        default=None,
        choices=sorted(VALID_TEAM_LIFESPANS),
        help="Target lifespan (permanent | ephemeral)",
    )
    slf_arch = p_slf.add_mutually_exclusive_group()
    slf_arch.add_argument("--archive", action="store_true", help="Mark stopped team archived")
    slf_arch.add_argument("--unarchive", action="store_true", help="Unarchive team back into standing views")

    p_sprj = add_cmd("set-project", "Bind or clear a team's Project catalog reference (Prime-only)")
    p_sprj.add_argument("team", help="Team slug")
    p_sprj.add_argument("project_slug", nargs="?", default="", help="Project slug (omit with --clear)")
    p_sprj.add_argument("--clear", action="store_true", help="Unbind team from its project")
    p_sprj.add_argument("--cascade", action="store_true", help="Apply project binding to descendant child teams")

    # teams
    p_tms = add_cmd("teams", "List registered teams")
    p_tms.add_argument(
        "--status", default=None, choices=sorted(VALID_TEAM_STATUSES), help="Filter by status"
    )
    p_tms.add_argument("--project", default=None, help="Filter by bound project slug")
    p_tms.add_argument(
        "--lifespan", default=None, choices=sorted(VALID_TEAM_LIFESPANS), help="Filter by lifespan"
    )
    tms_arch = p_tms.add_mutually_exclusive_group()
    tms_arch.add_argument("--archived", action="store_true", help="List only archived ephemeral teams")
    tms_arch.add_argument("--all", dest="show_all", action="store_true", help="Include archived teams")

    # team-info
    p_ti = add_cmd("team-info", "Show detailed info and role roster for a team")
    p_ti.add_argument("slug", help="Team slug")

    # render-spawn (alias: prepare-spawn)
    p_rs = add_cmd(
        "render-spawn",
        "Render per-harness spawn specs for a team's roles",
        aliases=["prepare-spawn"],
    )
    p_rs.add_argument("team", help="Team slug")
    p_rs.add_argument("--role", default=None, help="Optional single role slug to render")
    p_rs.add_argument(
        "--brief", default="", help="Optional initial directive appended to startup prompt"
    )
    p_rs.add_argument("--harness", default=None, help=f"Harness to render for (default: ${HARNESS_ENV}, then auto-detect)")

    # spawn-team
    p_sp = add_cmd("spawn-team", "Spawn one live session per role (or emit the harness's launch plan)")
    p_sp.add_argument("team", help="Team slug")
    p_sp.add_argument("--brief", default="", help="Optional initial directive for every role")
    p_sp.add_argument("--harness", default=None, help=f"Harness running ULTRON (default: ${HARNESS_ENV}, then auto-detect)")

    # stop-team
    p_st = add_cmd("stop-team", "Stop a team's live sessions and disable it (or emit the harness's stop plan)")
    p_st.add_argument("team", help="Team slug")
    p_st.add_argument("--cascade", action="store_true", help="Include all descendant child teams")
    p_st.add_argument("--harness", default=None, help=f"Harness running ULTRON (default: ${HARNESS_ENV}, then auto-detect)")
    p_st.add_argument(
        "--force-worktree",
        action="store_true",
        help="Force-remove dirty git worktrees during teardown (still preserves git branches)",
    )

    p_lv = add_cmd("liveness", "Check that every active role's session is still running")
    p_lv.add_argument("team", nargs="?", default=None, help="Only this team (default: all active roles)")
    p_lv.add_argument("--harness", default=None, help=f"Harness running ULTRON (default: ${HARNESS_ENV}, auto-detect, then Prime's)")
    p_lv.add_argument(
        "--explain",
        action="store_true",
        help="Print per-role diagnostic details (including trailing turns.log lines for queued-turn roles)",
    )

    # activate-team
    p_at = add_cmd("activate-team", "Bind live doorbell addresses and mark a team active (spawn-team does this on Claude Code)")
    p_at.add_argument("team", help="Team slug")
    p_at.add_argument(
        "--uuids",
        required=True,
        help='JSON object mapping role -> doorbell address (e.g. \'{"lead":"...","coder":"..."}\')',
    )
    p_at.add_argument(
        "--allow-detached",
        action="store_true",
        help="Allow activation even if parent team is disabled",
    )
    p_at.add_argument("--partial", action="store_true", help="Allow partial role activation")
    p_at.add_argument("--harness", default=None, help=f"Harness running the roles (default: ${HARNESS_ENV}, auto-detect, then Prime's)")

    # activate-agent
    p_aa = add_cmd("activate-agent", "Bind a live doorbell address to a single role")
    p_aa.add_argument("agent_id", help="Agent ID (<team>/<role> or ultron-prime)")
    p_aa.add_argument("--id", required=True, help="Doorbell address (conversation UUID or session name)")
    p_aa.add_argument(
        "--allow-detached",
        action="store_true",
        help="Allow activation if parent/lead is disabled",
    )

    # prepare-disable
    p_pd = add_cmd("prepare-disable", "List live sessions to stop before disabling a team")
    p_pd.add_argument("team", help="Team slug")
    p_pd.add_argument(
        "--cascade", action="store_true", help="Include all descendant child teams"
    )

    # disable-team
    p_dt = add_cmd(
        "disable-team", "Clear bindings and mark a team disabled after its sessions are stopped"
    )
    p_dt.add_argument("team", help="Team slug")
    p_dt.add_argument(
        "--cascade", action="store_true", help="Disable entire descendant subtree"
    )

    # disable-agent
    p_da = add_cmd("disable-agent", "Disable a single specialist role")
    p_da.add_argument("agent_id", help="Agent ID (<team>/<role>)")

    # remove-team
    p_rm = add_cmd(
        "remove-team", "Remove a disabled team from registry (preserves board threads)"
    )
    p_rm.add_argument("team", help="Team slug")
    p_rm.add_argument(
        "--cascade", action="store_true", help="Remove child teams recursively"
    )
    p_rm.add_argument(
        "--delete-files",
        action="store_true",
        help="Also delete ultron/hive/<team> folder on disk",
    )

    # agents
    p_ag = add_cmd("agents", "List registered roles and their doorbell addresses")
    p_ag.add_argument("--team", default=None, help="Filter by team slug")
    p_ag.add_argument(
        "--status", default=None, choices=sorted(VALID_AGENT_STATUSES), help="Filter by status"
    )

    # whois
    p_who = add_cmd("whois", "Resolve <team>/<role> or ultron-prime to its doorbell address")
    p_who.add_argument("agent_id", help="Agent ID (e.g. platform/lead or ultron-prime)")
    p_who.add_argument(
        "--id-only",
        action="store_true",
        help="Print ONLY the raw address to stdout (errors go strictly to stderr)",
    )
    p_who.add_argument(
        "--swarm-name",
        action="store_true",
        help="Print ONLY the Antigravity swarm @handle (e.g. @platform-lead or @coordinator) to stdout",
    )

    # set-campaign
    p_sc = add_cmd("set-campaign", "Set team campaign mode (on|off) for safety cron activation (Prime-only)")
    p_sc.add_argument("team", help="Team slug")
    p_sc.add_argument("state", choices=["on", "off", "active", "inactive"], help="Campaign state: on|off")

    # directory
    p_dir = add_cmd(
        "directory", "Query live Hive directory and agent routing information"
    )
    p_dir.add_argument("agent_id", nargs="?", default=None, help="Optional agent ID to inspect")
    p_dir.add_argument("--team", default=None, help="Filter by team slug")
    p_dir.add_argument("--owns", default=None, help="Filter by keyword ownership in mission, responsibilities, or charters")
    p_dir.add_argument("--all", action="store_true", help="Include disabled agents (default: active only)")
    p_dir.add_argument("--no-probe", action="store_true", help="Skip live process probe for instant execution")

    # new-thread
    p_new = add_cmd("new-thread", "Create a visibility-scoped JSONL board thread")
    p_new.add_argument("--title", required=True, help="Thread title")
    p_new.add_argument(
        "--author", "--as", dest="author", required=True, help="Canonical author ID (<team>/<role> or ultron-prime)"
    )
    p_new.add_argument("--content", "--body", "-m", dest="content", required=True, help="Initial post content")
    p_new.add_argument(
        "--category",
        default="general",
        help="Category (task, architecture, review, escalation, lesson, etc.)",
    )
    p_new.add_argument(
        "--visibility",
        default=None,
        choices=sorted(VALID_VISIBILITIES),
        help="Visibility (personal | team | global)",
    )
    p_new.add_argument(
        "--team", default=None, help="Owning team slug (inferred from author if omitted)"
    )
    p_new.add_argument(
        "--with-team",
        default=None,
        help="Secondary team slug for parent/child handoffs (team visibility only)",
    )
    p_new.add_argument("--tags", default="", help="Comma-separated tags")
    p_new.add_argument("--author-id", default="", help="Optional doorbell address override")

    # reply
    p_rep = add_cmd("reply", "Append a reply to an existing JSONL thread")
    p_rep.add_argument("thread_id", help="Thread ID (full ID or unique short suffix/prefix)")
    p_rep.add_argument(
        "--author", "--as", dest="author", required=True, help="Canonical author ID (<team>/<role> or ultron-prime)"
    )
    p_rep.add_argument("--content", "--body", "-m", dest="content", required=True, help="Reply body")
    p_rep.add_argument("--reply-to", default=None, help="Optional parent post ID")
    p_rep.add_argument("--tags", default="", help="Comma-separated tags")
    p_rep.add_argument("--author-id", default="", help="Optional doorbell address override")

    # list
    p_lst = add_cmd("list", "List visible threads (--as <agent_id> or --all required)")
    p_lst.add_argument(
        "--as", dest="as_agent", default=None, help="Caller agent ID (<team>/<role> or ultron-prime)"
    )
    p_lst.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Unfiltered view (ULTRON PRIME / Curator)",
    )
    p_lst.add_argument(
        "--visibility",
        default=None,
        choices=sorted(VALID_VISIBILITIES),
        help="Filter by visibility",
    )
    p_lst.add_argument("--team", default=None, help="Filter by team involvement")
    p_lst.add_argument("--category", default=None, help="Filter by category")
    p_lst.add_argument(
        "--status", default=None, choices=sorted(VALID_THREAD_STATUSES), help="Filter by status"
    )
    p_lst.add_argument("--limit", type=int, default=25, help="Max threads to return")

    # view
    p_vw = add_cmd("view", "View full thread and replies (--as <agent_id> or --all required)")
    p_vw.add_argument("thread_id", help="Thread ID (full ID or unique short suffix/prefix)")
    p_vw.add_argument("--as", dest="as_agent", default=None, help="Caller agent ID")
    p_vw.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Unfiltered view (ULTRON PRIME / Curator)",
    )
    p_vw.add_argument(
        "--tail",
        type=int,
        default=None,
        help="Render root post plus the last N replies (>= 0)",
    )
    p_vw.add_argument(
        "--summary",
        action="store_true",
        default=False,
        help="Render a compact index of posts in the thread",
    )
    p_vw.add_argument(
        "--max-chars",
        dest="max_chars",
        type=int,
        default=DEFAULT_VIEW_MAX_CHARS,
        help=f"Max stdout chars before spilling full Markdown to cache (default: {DEFAULT_VIEW_MAX_CHARS}; 0 disables)",
    )
    p_vw.add_argument(
        "--full",
        action="store_true",
        default=False,
        help="Disable truncation and cache spilling (equivalent to --max-chars 0)",
    )

    # export-thread
    p_exp = add_cmd("export-thread", "Export thread to Markdown or JSON")
    p_exp.add_argument("thread_id", help="Thread ID (full ID or unique short suffix/prefix)")
    p_exp.add_argument(
        "--format",
        default="md",
        choices=["md", "json"],
        help="Export format (md or json, default: md)",
    )
    p_exp.add_argument(
        "--output",
        default=None,
        help="Destination file path (stdout if omitted)",
    )
    p_exp.add_argument("--as", dest="as_agent", default=None, help="Caller agent ID")
    p_exp.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Unfiltered access (ULTRON PRIME / Curator)",
    )

    # search
    p_sr = add_cmd("search", "Search across visible threads (--as <agent_id> or --all required)")
    p_sr.add_argument("query", help="Search query")
    p_sr.add_argument("--as", dest="as_agent", default=None, help="Caller agent ID")
    p_sr.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Unfiltered view (ULTRON PRIME / Curator)",
    )
    p_sr.add_argument(
        "--visibility",
        default=None,
        choices=sorted(VALID_VISIBILITIES),
        help="Filter by visibility",
    )
    p_sr.add_argument("--team", default=None, help="Filter by team involvement")
    p_sr.add_argument("--limit", type=int, default=20, help="Max results")

    # set-status (alias: status)
    p_st = add_cmd(
        "set-status", "Append a thread status update event", aliases=["status"]
    )
    p_st.add_argument("thread_id", help="Thread ID (full ID or unique short suffix/prefix)")
    p_st.add_argument("status", choices=sorted(VALID_THREAD_STATUSES), help="New status")
    p_st.add_argument("--as", dest="as_agent", default=None, help="Caller agent ID")
    p_st.add_argument(
        "--all", dest="show_all", action="store_true", help="Unfiltered access (ULTRON PRIME)"
    )

    # reclassify
    p_rc = add_cmd(
        "reclassify", "Append a visibility/scope reclassification event (ULTRON PRIME / Curator)"
    )
    p_rc.add_argument("thread_id", help="Thread ID (full ID or unique short suffix/prefix)")
    p_rc.add_argument(
        "--visibility",
        required=True,
        choices=sorted(VALID_VISIBILITIES),
        help="Target visibility",
    )
    p_rc.add_argument("--team", default=None, help="Target owning team slug")
    p_rc.add_argument(
        "--with-team", default=None, help="Target secondary team slug (team visibility)"
    )
    p_rc.add_argument(
        "--owner", default=None, help="Target owner agent_id (personal visibility)"
    )
    p_rc.add_argument(
        "--as", dest="as_agent", default=None, help="Caller agent ID (must be ultron-prime)"
    )
    p_rc.add_argument(
        "--all", dest="show_all", action="store_true", help="Authorized ULTRON PRIME override"
    )

    # verify & stats
    p_ver = add_cmd(
        "verify",
        "Verify integrity of Hive manifests, runtime sessions, JSONL threads, and .gitattributes",
    )
    p_ver.add_argument(
        "--prune-orphans",
        action="store_true",
        help="Prune stale runtime session entries not present in ultron/hive/",
    )
    add_cmd("stats", "Show ULTRON Core & Hive statistics")

    # Projects Catalog commands
    p_cp = add_cmd("create-project", "Register a project or sub-project in ultron/core/projects/")
    p_cp.add_argument("--slug", required=True, help="Unique project slug (kebab-case)")
    p_cp.add_argument("--name", required=True, help="Human-readable project name")
    p_cp.add_argument("--description", default="", help="Project scope/description")
    p_cp.add_argument("--repo-path", default="", help="Repository root path (e.g. ~/Dev/game_dev_trial)")
    p_cp.add_argument("--subpath", default="", help="Relative directory inside repo (e.g. the_bearntalist)")
    p_cp.add_argument("--parent", default=None, help="Parent project slug (for nested sub-projects)")
    p_cp.add_argument("--status", default="active", choices=sorted(VALID_PROJECT_STATUSES), help="Initial status")

    p_up = add_cmd("update-project", "Update fields of an existing project")
    p_up.add_argument("slug", help="Project slug")
    p_up.add_argument("--name", default=None, help="New project name")
    p_up.add_argument("--description", default=None, help="New project description")
    p_up.add_argument("--repo-path", default=None, help="New repository path")
    p_up.add_argument("--clear-repo-path", action="store_true", help="Clear repo_path (inherit from parent)")
    p_up.add_argument("--subpath", default=None, help="New relative subpath")
    p_up.add_argument("--clear-subpath", action="store_true", help="Clear subpath")
    p_up.add_argument("--parent", default=None, help="New parent project slug")
    p_up.add_argument("--clear-parent", action="store_true", help="Clear parent_project (promote to root)")
    p_up.add_argument("--status", default=None, choices=sorted(VALID_PROJECT_STATUSES), help="New status")

    p_lp = add_cmd("link-project", "Add or remove a typed relationship edge between projects")
    p_lp.add_argument("source", help="Source project slug")
    p_lp.add_argument("target", help="Target project slug")
    p_lp.add_argument("--relation", default="depends_on", choices=sorted(VALID_PROJECT_RELATIONS), help="Relationship type")
    p_lp.add_argument("--note", default="", help="Relationship context/note")
    p_lp.add_argument("--unlink", action="store_true", help="Remove matching relationship edge")

    p_pjs = add_cmd("projects", "List registered projects in ultron/core/projects/")
    p_pjs.add_argument("--status", default=None, choices=sorted(VALID_PROJECT_STATUSES), help="Filter by status")
    p_pjs.add_argument("--parent", default=None, help="Filter by parent project slug")
    p_pjs.add_argument("--all", dest="show_all", action="store_true", help="Include archived projects")

    p_pi = add_cmd("project-info", "Show full details of a project")
    p_pi.add_argument("slug", help="Project slug")

    p_rp = add_cmd("remove-project", "Remove a project from ultron/core/projects/")
    p_rp.add_argument("slug", help="Project slug")
    p_rp.add_argument("--cascade", action="store_true", help="Remove descendant sub-projects recursively")

    # Prime Decisions Ledger commands
    p_ld = add_cmd("log-decision", "Log a Prime decision in ultron/core/decisions/ (Prime-only)")
    p_ld.add_argument("--title", required=True, help="Decision title")
    p_ld.add_argument("--decision", "-d", required=True, help="Authoritative ruling or choice made")
    p_ld.add_argument("--rationale", default="", help="Context, alternatives weighed, or reasoning")
    p_ld.add_argument(
        "--origin",
        default="prime_autonomous",
        choices=sorted(VALID_DECISION_ORIGINS),
        help="Whether User guided this or Prime decided autonomously while User was away",
    )
    p_ld.add_argument(
        "--scope",
        default=None,
        choices=sorted(VALID_DECISION_SCOPES),
        help="Scope (inferred from --team / --project / global if omitted)",
    )
    p_ld.add_argument("--project", default=None, help="Bound project slug")
    p_ld.add_argument("--team", default=None, help="Bound team slug")
    p_ld.add_argument(
        "--status",
        default=None,
        choices=sorted(VALID_DECISION_REVIEW_STATUSES),
        help="Initial review status (defaults: user_guided->approved, prime_autonomous->pending_review)",
    )
    p_ld.add_argument("--tags", default="", help="Comma-separated tags")

    p_ds = add_cmd("decisions", "List Prime Decisions from ultron/core/decisions/")
    p_ds.add_argument("--status", default=None, choices=sorted(VALID_DECISION_REVIEW_STATUSES), help="Filter by review status")
    p_ds.add_argument("--origin", default=None, choices=sorted(VALID_DECISION_ORIGINS), help="Filter by origin")
    p_ds.add_argument("--scope", default=None, choices=sorted(VALID_DECISION_SCOPES), help="Filter by scope")
    p_ds.add_argument("--project", default=None, help="Filter by project slug")
    p_ds.add_argument("--team", default=None, help="Filter by team slug")
    p_ds.add_argument("--pending", action="store_true", help="Show only decisions awaiting User validation (pending_review)")
    p_ds.add_argument("--limit", type=int, default=50, help="Max decisions to return")

    p_vd = add_cmd("view-decision", "Inspect a decision and its full review history")
    p_vd.add_argument("decision_id", help="Decision ID (full ID or unique short prefix/suffix)")

    p_rd = add_cmd("review-decision", "Validate, refine, or overrule a recorded Prime Decision (Prime-only)")
    p_rd.add_argument("decision_id", help="Decision ID (full ID or unique short prefix/suffix)")
    p_rd.add_argument("--status", required=True, choices=sorted(VALID_DECISION_REVIEW_STATUSES), help="New review status")
    p_rd.add_argument("--notes", default="", help="User feedback, improvement guidance, or rationale")
    p_rd.add_argument("--replacement", default="", help="Replacement ruling text (preserves original_decision)")
    p_rd.add_argument("--reviewer", default="user", help="Reviewer identity (default: user)")

    # Read-only Mission Control Web UI
    p_ui = add_cmd("ui", "Launch local read-only ULTRON Mission Control web dashboard (Prime-only)")
    p_ui.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8420, help="HTTP port (default: 8420)")
    p_ui.add_argument("--no-open", action="store_true", help="Do not open default browser automatically")

    # Internal detached turn-queue drainer & watcher (for pi / dsh / codex turn-based harnesses)
    p_dt = sub.add_parser("_drain-turn", help=argparse.SUPPRESS)
    p_dt.add_argument("worker_dir", help="Path to turn worker directory")
    p_wq = sub.add_parser("_watch-queues", help=argparse.SUPPRESS)
    p_wq.add_argument("runtime_dir", help="Path to ULTRON .runtime directory")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.skill:
        print(SKILL_QUICK_REFERENCE)
        return 0
    if not args.command:
        parser.error("the following arguments are required: command")
    args.root = getattr(args, "root", args._global_root)
    args.json = bool(getattr(args, "json", args._global_json))

    if args.command == "_drain-turn":
        return drain_turn_worker(Path(args.worker_dir))
    if args.command == "_watch-queues":
        return watch_turn_queues(Path(args.runtime_dir))

    try:
        core = UltronCore(repo_root=args.root)
        cmd = args.command
        role_id = os.environ.get(ROLE_ID_ENV, "").strip()
        if role_id and role_id != PRIME_ID and cmd in PRIME_ONLY_COMMANDS:
            raise PermissionError(f"'{cmd}' is for {PRIME_ID} only; this shell belongs to role '{role_id}'.")

        if cmd == "register-prime":
            prime_harness = resolve_harness_or_blank(args.harness)
            res = core.register_prime(args.id, harness=prime_harness)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Registered {PRIME_ID} -> {res['conversation_id']} (status=active)"
                )

        elif cmd == "org-tree":
            if args.json:
                print(
                    json.dumps(
                        {
                            "prime": core.get_agent(PRIME_ID),
                            "teams": core.list_teams(include_archived=args.show_all),
                        },
                        indent=2,
                        sort_keys=True,
                    )
                )
            else:
                print(format_org_tree(core, include_archived=args.show_all))

        elif cmd == "blueprints":
            bps = core.list_blueprints()
            if args.json:
                print(json.dumps(bps, indent=2, sort_keys=True))
            elif not bps:
                print("[ULTRON] No blueprints found in ultron/core/blueprints/.")
            else:
                print(f"[ULTRON] Available Team Blueprints ({len(bps)}):\n")
                for bp in bps:
                    roles_str = ", ".join(bp["role_names"])
                    print(f"  * {bp['slug']} — {bp['name']} ({len(bp['roles'])} roles: [{roles_str}])")
                    print(f"    Description: {bp['description']}")
                    if bp.get("workflow_summary"):
                        print(f"    Workflow:    {bp['workflow_summary']}")
                    if bp.get("when_to_use"):
                        print(f"    When to Use: {bp['when_to_use']}")
                    print()

        elif cmd == "blueprint-info":
            bp = core.get_blueprint(args.slug)
            if args.json:
                print(json.dumps(bp, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Blueprint: {bp['slug']} ({bp['name']})")
                print(f"  Description: {bp['description']}")
                print(f"  When to Use: {bp['when_to_use']}")
                print(f"  Workflow:    {bp['workflow_summary']}")
                print(f"  Roles ({len(bp['roles'])}):")
                for r in bp["roles"]:
                    ro_tag = " [read-only]" if not r["write_tools"] else ""
                    print(
                        f"    - {r['role']:<14} ({r['title']}, recommended_tier={r['recommended_tier']}{ro_tag}): {r['responsibilities']}"
                    )

        elif cmd == "save-blueprint":
            bp = core.save_blueprint(
                team_slug=args.team,
                blueprint_slug=args.slug,
                name=args.name,
                description=args.description,
                when_to_use=args.when_to_use,
                workflow_summary=args.workflow_summary,
                overwrite=args.overwrite,
            )
            if args.json:
                print(json.dumps(bp, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Saved Blueprint '{bp['slug']}' ({bp['name']}) at {bp['blueprint_path']} "
                    f"with roles {bp['role_names']}"
                )

        elif cmd == "create-team":
            if args.ephemeral and args.lifespan == "permanent":
                raise ValueError("Cannot pass both --ephemeral and --lifespan permanent.")
            chosen_lifespan = "ephemeral" if args.ephemeral else (args.lifespan or DEFAULT_TEAM_LIFESPAN)
            res = core.create_team(
                slug=args.slug,
                name=args.name,
                mission=args.mission,
                parent_team=args.parent,
                default_model=args.model,
                workspace_mode=args.workspace,
                lead_responsibilities=args.lead_responsibilities,
                target_repo=args.target_repo,
                blueprint=args.blueprint,
                harness=args.harness,
                lifespan=chosen_lifespan,
                project=args.project,
                provider=args.provider,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                bp_note = f" [blueprint={res['blueprint']}]" if res.get("blueprint") else ""
                proj_note = f" [project={res['project']}]" if res.get("project") else ""
                life_note = f" [lifespan={res['lifespan']}]" if res.get("lifespan") != DEFAULT_TEAM_LIFESPAN else ""
                repo_note = f" [target_repo={res['target_repo']}]" if res.get("target_repo") else ""
                roles_list = [r["agent_id"] for r in res["roles"]]
                print(
                    f"[ULTRON] Created Team '{res['slug']}' (Layer {res['layer']}) at {res['hive_path']} "
                    f"with roles {roles_list} [status=disabled]{bp_note}{proj_note}{life_note}{repo_note}"
                )

        elif cmd == "add-role":
            res = core.add_role(
                team_slug=args.team,
                role=args.role,
                title=args.title,
                responsibilities=args.responsibilities,
                model=args.model,
                write_tools=not args.read_only,
                mcp_tools=not args.no_mcp,
                target_repo=args.target_repo,
                harness=args.harness,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                repo_note = f", target_repo={res['target_repo']}" if res.get("target_repo") else ""
                harness_note = f", harness={res['configured_harness']}" if res.get("configured_harness") else ""
                print(
                    f"[ULTRON] Added Role '{res['agent_id']}' ({res['title']}) at {res['role_path']} "
                    f"[model={res['model']}, write={res['write_tools']}, status=disabled{harness_note}{repo_note}]"
                )

        elif cmd == "set-harness":
            chosen_harness = "" if args.clear else args.harness
            res = core.set_team_harness(args.team, chosen_harness, role=args.role)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            elif args.role:
                eff = res["configured_harness"] or "follow Prime"
                label = res["raw_harness"] or f"inherit ({eff})"
                print(f"[ULTRON] Role '{res['agent_id']}' harness -> {label}")
            else:
                print(f"[ULTRON] Team '{res['slug']}' harness -> {res['harness'] or 'follow Prime'}")

        elif cmd == "set-model":
            if not args.clear and not (args.model or "").strip():
                raise ValueError("Provide a <model> value or pass --role <role> --clear.")
            res = core.set_model(args.team, args.model, role=args.role, clear=args.clear)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            elif args.role:
                print(f"[ULTRON] Role '{res['agent_id']}' model -> {res['model']}")
            else:
                print(f"[ULTRON] Team '{res['slug']}' (and all {len(res['roles'])} role(s)) model -> {res['default_model']}")

        elif cmd == "model-prefs":
            res = core.get_model_preferences(harness=args.harness, provider=args.provider)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                status_note = "present" if res["exists"] else "not yet created (no preferences saved)"
                print(f"[ULTRON] Model Preferences ({res['file']} — {status_note}):")
                if res["harnesses"]:
                    print("  Harnesses:")
                    for h_slug, h_obj in sorted(res["harnesses"].items()):
                        print(
                            f"    - {h_slug}: small={h_obj['small']}, medium={h_obj['medium']}, large={h_obj['large']}"
                        )
                else:
                    print("  Harnesses: (none)")
                if res["providers"]:
                    print("  Providers:")
                    for p_slug, p_obj in sorted(res["providers"].items()):
                        hw = f" [{p_obj['hardware']}]" if p_obj.get("hardware") else ""
                        ep = f" @ {p_obj['endpoint']}" if p_obj.get("endpoint") else ""
                        print(
                            f"    - {p_slug} ({p_obj['name']}, {p_obj['kind']}{hw}{ep}): "
                            f"small={p_obj['tiers']['small']}, medium={p_obj['tiers']['medium']}, large={p_obj['tiers']['large']}"
                        )
                else:
                    print("  Providers: (none)")

        elif cmd == "set-model-pref":
            res = core.set_model_pref(
                harness=args.harness,
                small=args.small,
                medium=args.medium,
                large=args.large,
                notes=args.notes,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Saved model preferences for '{res['harness']}': "
                    f"small={res['small']}, medium={res['medium']}, large={res['large']}"
                )

        elif cmd == "remove-model-pref":
            res = core.remove_model_pref(args.harness)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Removed model preferences for '{res['harness']}'.")

        elif cmd == "add-provider":
            h_list = [h.strip() for h in args.harnesses.split(",") if h.strip()] if args.harnesses else []
            m_list = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else []
            res = core.add_provider(
                slug=args.slug,
                name=args.name,
                small=args.small,
                medium=args.medium,
                large=args.large,
                kind=args.kind,
                hardware=args.hardware,
                endpoint=args.endpoint,
                context_window=args.context_window,
                harnesses=h_list,
                models=m_list,
                notes=args.notes,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Saved provider '{res['slug']}' ({res['name']}): "
                    f"small={res['tiers']['small']}, medium={res['tiers']['medium']}, large={res['tiers']['large']}"
                )

        elif cmd == "remove-provider":
            res = core.remove_provider(args.slug)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Removed provider '{res['slug']}'.")

        elif cmd == "doorbell":
            target_id = args.agent_id or args.target_opt
            msg_text = args.message or args.message_opt
            if not target_id or not msg_text:
                raise ValueError(
                    "doorbell requires <agent_id> and <message> (positional or via --target/--message)."
                )
            res = core.doorbell(
                target_id,
                msg_text,
                sender=args.sender,
                verify=args.verify,
                verify_timeout=args.verify_timeout,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            elif args.verify:
                ver = res.get("verification", {})
                print(
                    f"[ULTRON] Doorbell delivered to {res['agent_id']} on {res['harness']} "
                    f"[verify={ver.get('status', 'unknown')}: {ver.get('detail', '')}]."
                )
            else:
                print(f"[ULTRON] Doorbell delivered to {res['agent_id']} on {res['harness']}.")
            if args.verify and res.get("verification", {}).get("status") in DOORBELL_VERIFY_FAIL_STATES:
                return 1

        elif cmd == "set-target-repo":
            if not args.clear and not (args.target_repo or "").strip():
                raise ValueError(
                    "Provide a <target_repo> path or pass --clear to reset to local ULTRON repo."
                )
            chosen_repo = "" if args.clear else args.target_repo
            res = core.set_target_repo(
                team_slug=args.team,
                target_repo=chosen_repo,
                role=args.role,
                cascade=args.cascade,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                target_label = f"{args.team}/{args.role}" if args.role else args.team
                display_repo = res.get("target_repo") or "Local ULTRON Repository (default)"
                print(f"[ULTRON] Updated target_repo for '{target_label}' -> {display_repo}")

        elif cmd == "set-lifespan":
            if args.lifespan is None and not args.archive and not args.unarchive:
                raise ValueError("Specify <permanent|ephemeral> and/or --archive or --unarchive.")
            arch_arg: Optional[bool] = True if args.archive else (False if args.unarchive else None)
            res = core.set_team_lifespan(args.team, lifespan=args.lifespan, archived=arch_arg)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                arch_note = " [ARCHIVED]" if res.get("archived") else ""
                print(f"[ULTRON] Team '{res['slug']}' lifespan={res['lifespan']}{arch_note}")

        elif cmd == "set-project":
            clean_p = (args.project_slug or "").strip()
            if args.clear and clean_p:
                raise ValueError("Cannot pass both <project_slug> and --clear.")
            if not args.clear and not clean_p:
                raise ValueError("Provide a <project_slug> or pass --clear to unbind.")
            res = core.set_team_project(
                team_slug=args.team,
                project_slug="" if args.clear else clean_p,
                cascade=args.cascade,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Team '{res['slug']}' project -> {res.get('project') or '(unbound)'}")

        elif cmd == "teams":
            res = core.list_teams(
                status=args.status,
                project=args.project,
                lifespan=args.lifespan,
                include_archived=args.show_all or args.archived,
                archived_only=args.archived,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            elif not res:
                print("[ULTRON] No teams registered.")
            else:
                for t in res:
                    proj_suffix = f" project={t['project']}" if t.get("project") else ""
                    life_suffix = f" lifespan={t['lifespan']}" if t.get("lifespan") else ""
                    arch_suffix = " [ARCHIVED]" if t.get("archived") else ""
                    repo_suffix = f" repo={t['target_repo']}" if t.get("target_repo") else ""
                    print(
                        f"[L{t['layer']}] {t['slug']:<20} status={t['status']:<10} "
                        f"parent={t['parent_team'] or PRIME_ID:<16} path={t['hive_path']}"
                        f"{life_suffix}{arch_suffix}{proj_suffix}{repo_suffix}"
                    )

        elif cmd == "team-info":
            res = core.get_team(args.slug)
            if not res:
                print(f"[ULTRON Error] Team '{args.slug}' not found.", file=sys.stderr)
                return 1
            print(json.dumps(res, indent=2, sort_keys=True))

        elif cmd in ("render-spawn", "prepare-spawn"):
            harness = resolve_harness(args.harness, core)
            specs = core.render_spawn(
                team_slug=args.team, role=args.role, mission_brief=args.brief, harness=harness
            )
            if args.json:
                print(json.dumps(specs, indent=2, sort_keys=True))
            else:
                for s in specs:
                    sp_harness = s.get("harness") or harness
                    print("=" * 80)
                    if sp_harness == "claude-code":
                        print(f"SPAWN SPEC FOR: {s['agent_id']} (session {s['session_name']})")
                        print(f"  Model={s['claude_model'] or 'inherit'} | Dir={s['role_dir']}")
                        print("-" * 80)
                        print(s["role_context"])
                    elif sp_harness == "opencode":
                        print(f"SPAWN SPEC FOR: {s['agent_id']} (opencode title={s['session_name']})")
                        print(f"  Model={s['model']} | Dir={s['role_dir']} | ContextFile={s['role_context_path']}")
                        print("-" * 80)
                        print(s["role_context"])
                    else:
                        print(
                            f"SPAWN SPEC FOR: {s['agent_id']} (agentapi title={s['session_name']})"
                        )
                        print(
                            f"  Model={s['antigravity_model'] or 'inherit'} | "
                            f"Workspace={s['workspace_mode']} | "
                            f"ContextFile={s['role_context_path']}"
                        )
                        print("-" * 80)
                        print(s["role_context"])
                        print("-" * 80)
                        print("[INITIAL PROMPT]")
                        print(s["initial_prompt"])

        elif cmd == "spawn-team":
            res = core.spawn_team(team_slug=args.team, mission_brief=args.brief, harness=args.harness)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            elif res["next_steps"]:
                print(f"[ULTRON] Launch plan for team '{res['team_slug']}' on {res['harness']} "
                      f"({len(res['specs'])} role(s)); run with --json for the full specs. Next:")
                for step in res["next_steps"]:
                    print(f"  - {step}")
            else:
                wt_hdr = (
                    f" [worktree={res['worktree_path']} ({res['worktree_branch']})]"
                    if res.get("worktree_path")
                    else ""
                )
                print(f"[ULTRON] Spawned team '{res['team_slug']}' on {res['harness']}{wt_hdr}:")
                for sess in res["sessions"]:
                    print(f"  {sess['agent_id']:<28} {sess['session_name']:<36} id={sess['session_id']} model={sess['model']}")
                print("[ULTRON] Reminder: Arm a recurring Safety Cron while teams work, and commit & push ultron/hive/ and ultron/core/threads/ to origin.")

        elif cmd == "stop-team":
            res = core.stop_team(
                team_slug=args.team,
                cascade=args.cascade,
                harness=args.harness,
                force_worktree=args.force_worktree,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            elif res["next_steps"]:
                print(f"[ULTRON] Stop plan for {res['teams_affected']} on {res['harness']}; "
                      f"the team stays active until disable-team runs. Next:")
                for step in res["next_steps"]:
                    print(f"  - {step}")
            else:
                print(f"[ULTRON] Disabled team(s) {res['teams_affected']}.")
                for wt in res.get("removed_worktrees") or []:
                    forced_tag = " (forced)" if wt.get("forced") else ""
                    print(
                        f"[ULTRON] Removed worktree{forced_tag} for team '{wt['team_slug']}': "
                        f"{wt['worktree_path']} (branch '{wt['worktree_branch']}' preserved)"
                    )
                for wt in res.get("preserved_dirty_worktrees") or []:
                    print(
                        f"[ULTRON WARNING] Preserved dirty worktree for team '{wt['team_slug']}': "
                        f"{wt['worktree_path']} (branch '{wt['worktree_branch']}', reason: {wt.get('reason', 'dirty')}). "
                        f"Commit/clean it manually or re-run stop-team --force-worktree."
                    )
                print("[ULTRON] Reminder: Commit & push ultron/hive/ and ultron/core/threads/ to origin (and cancel your Safety Cron if no active teams remain).")
                for aid, err in sorted(res["stop_failures"].items()):
                    print(f"[ULTRON] Stop failed for {aid}: {err}", file=sys.stderr)
                for aid in res["missing_session_ids"]:
                    print(f"[ULTRON] No session id recorded for {aid}; stop it by hand.", file=sys.stderr)
                for t_slug, err in sorted((res.get("worktree_errors") or {}).items()):
                    print(f"[ULTRON] Worktree teardown failed for team '{t_slug}': {err}", file=sys.stderr)
            if res["stop_failures"] or res["missing_session_ids"] or res.get("worktree_errors"):
                return 1

        elif cmd == "liveness":
            res = core.probe_liveness(team_slug=args.team, harness=args.harness, explain=args.explain)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                if not res["agents"]:
                    print("[ULTRON] No active roles.")
                for aid, r in sorted(res["agents"].items()):
                    camp = r.get("campaign", "off")
                    print(f"  {aid:<28} {r['state']:<8} campaign:{camp:<7} {r['detail']}")
                    if args.explain and isinstance(r.get("explain"), dict):
                        ex = r["explain"]
                        meta_parts = [f"harness={ex.get('harness', '')}"]
                        if ex.get("session_id"):
                            meta_parts.append(f"session_id={ex['session_id']}")
                        if "queue_depth" in ex:
                            meta_parts.append(f"queue_depth={ex['queue_depth']}")
                        if ex.get("last_exit_code") is not None:
                            meta_parts.append(f"last_exit_code={ex['last_exit_code']}")
                        if ex.get("last_finished_at"):
                            meta_parts.append(f"last_finished_at={ex['last_finished_at']}")
                        print(f"      {' | '.join(meta_parts)}")
                        for log_line in ex.get("log_tail") or []:
                            print(f"      | {log_line}")
                for step in res["next_steps"]:
                    print(f"  - {step}")
            if any(r["state"] in ("gone", "errored") for r in res["agents"].values()):
                return 1

        elif cmd == "activate-team":
            try:
                uuid_map = json.loads(args.uuids)
                if not isinstance(uuid_map, dict):
                    raise ValueError("--uuids must decode to a JSON object.")
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON passed to --uuids: {exc}") from exc

            res = core.activate_team(
                team_slug=args.team,
                role_uuids=uuid_map,
                allow_detached=args.allow_detached,
                partial=args.partial,
                harness=resolve_harness_or_blank(args.harness, core),
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                active_list = [
                    f"{r['agent_id']}={r['conversation_id']}"
                    for r in res["roles"]
                    if r["status"] == "active"
                ]
                print(f"[ULTRON] Activated Team '{res['slug']}': {', '.join(active_list)}")
                print("[ULTRON] Reminder: Arm a recurring Safety Cron while teams work, and commit & push ultron/hive/ and ultron/core/threads/ to origin.")

        elif cmd == "activate-agent":
            res = core.activate_agent(
                agent_id=args.agent_id,
                conversation_id=args.id,
                allow_detached=args.allow_detached,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Activated '{res['agent_id']}' -> {res['conversation_id']}")

        elif cmd == "prepare-disable":
            res = core.prepare_disable(team_slug=args.team, cascade=args.cascade)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Teams to disable: {res['teams_affected']}")
                print(
                    f"[ULTRON] ConversationIds to kill ({len(res['conversation_ids_to_kill'])}):"
                )
                for cid in res["conversation_ids_to_kill"]:
                    print(f"  {cid}")

        elif cmd == "disable-team":
            res = core.disable_team(team_slug=args.team, cascade=args.cascade)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Disabled team(s) {res['teams_affected']} "
                    f"(cleared {len(res['conversation_ids_to_kill'])} live binding(s); Hive files & JSONL threads preserved)."
                )
                print("[ULTRON] Reminder: Commit & push ultron/hive/ and ultron/core/threads/ to origin (and cancel your Safety Cron if no active teams remain).")

        elif cmd == "disable-agent":
            res = core.disable_agent(args.agent_id)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Disabled '{res['agent_id']}' (previous address: {res['previous_conversation_id'] or 'none'})."
                )

        elif cmd == "remove-team":
            res = core.remove_team(
                team_slug=args.team,
                cascade=args.cascade,
                delete_files=args.delete_files,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Removed team(s): {res['removed_teams']}")

        elif cmd == "agents":
            res = core.list_agents(team_slug=args.team, status=args.status)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(format_agent_table(res))

        elif cmd == "whois":
            agent = core.get_agent(args.agent_id)
            if not agent:
                print(
                    f"[ULTRON Error] Agent '{args.agent_id}' is not registered.",
                    file=sys.stderr,
                )
                return 1
            if agent["status"] != "active" or not agent["conversation_id"]:
                print(
                    f"[ULTRON Error] Agent '{agent['agent_id']}' is currently DISABLED (no live doorbell address).",
                    file=sys.stderr,
                )
                return 1
            if args.swarm_name:
                print(f"@{agent.get('swarm_name') or swarm_name_for(agent['agent_id'])}")
            elif args.id_only:
                print(agent["conversation_id"])
            elif args.json:
                print(json.dumps(agent, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Agent: {agent['agent_id']}")
                print(f"  Title:           {agent['title']}")
                print(f"  Status:          {agent['status']}")
                print(f"  Model:           {agent['model']}")
                print(f"  Conversation ID: {agent['conversation_id']}")
                print(f"  Swarm Name:      @{agent.get('swarm_name') or swarm_name_for(agent['agent_id'])}")
                print(f"  Role Path:       {agent['role_path']}")

        elif cmd == "set-campaign":
            res = core.set_campaign(args.team, args.state)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Team '{res['slug']}' campaign -> {res['campaign']}")

        elif cmd == "directory":
            res = core.directory(
                agent_id=args.agent_id,
                team_slug=args.team,
                owns=args.owns,
                include_all=args.all,
                no_probe=args.no_probe,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            elif args.agent_id:
                if res.get("probe_error"):
                    print(f"[ULTRON Directory] Warning: Liveness probe failed: {res['probe_error']}", file=sys.stderr)
                print(f"[ULTRON Directory] Agent: {res['agent_id']}")
                print(f"  Title:            {res['title']}")
                print(f"  Team:             {res['team'] or '-'}")
                print(f"  Role:             {res['role']}")
                print(f"  Status:           {res['status']}")
                print(f"  Campaign:         {res['campaign']}")
                print(f"  Running:          {res['running']}")
                print(f"  Harness:          {res['harness'] or '-'}")
                if res['superior']:
                    if res['superior_disabled']:
                        if res['fallback_to_prime']:
                            print(f"  Superior:         {res['superior']} (DISABLED -> fallback to {PRIME_ID})")
                        else:
                            print(f"  Superior:         {res['superior']} (DISABLED)")
                    else:
                        print(f"  Superior:         {res['superior']} ({res['superior_status']})")
                print(f"  Mission:          {res['mission'] or '-'}")
                print(f"  Responsibilities: {res['responsibilities'] or '-'}")
            else:
                probe_err = next((e.get("probe_error") for e in res if e.get("probe_error")), None)
                if probe_err:
                    print(f"[ULTRON Directory] Warning: Liveness probe failed: {probe_err}", file=sys.stderr)
                if not res:
                    print("[ULTRON Directory] No agents found.")
                else:
                    print(f"{'AGENT ID':<24} {'STATUS':<10} {'CAMPAIGN':<10} {'RUNNING':<9} {'HARNESS':<14} {'SUPERIOR':<24} {'TITLE'}")
                    print("-" * 110)
                    for e in res:
                        sup_disp = e['superior'] or "-"
                        if e['superior_disabled']:
                            sup_disp += " (!)"
                        print(f"{e['agent_id']:<24} {e['status']:<10} {e['campaign']:<10} {e['running']:<9} {e['harness'] or '-':<14} {sup_disp:<24} {e['title']}")

        elif cmd == "new-thread":
            res = core.create_thread(
                title=args.title,
                author=args.author,
                content=args.content,
                category=args.category,
                visibility=args.visibility,
                team_slug=args.team,
                with_team=args.with_team,
                tags=args.tags,
                author_id=args.author_id,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Created Thread {res['thread_id']} [{format_scope_badge(res)}]: "
                    f"'{res['title']}' (Post {res['post_id']})"
                )

        elif cmd == "reply":
            res = core.add_post(
                thread_id=args.thread_id,
                author=args.author,
                content=args.content,
                parent_post_id=args.reply_to,
                tags=args.tags,
                author_id=args.author_id,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Added Post {res['post_id']} to Thread {res['thread_id']} by @{res['author']}"
                )

        elif cmd == "list":
            threads = core.list_threads(
                as_agent=args.as_agent,
                show_all=args.show_all,
                visibility=args.visibility,
                team_slug=args.team,
                category=args.category,
                status=args.status,
                limit=args.limit,
            )
            if args.json:
                print(json.dumps(threads, indent=2, sort_keys=True))
            elif not threads:
                print("[ULTRON] No visible threads matched criteria.")
            else:
                print(f"[ULTRON] Visible Threads ({len(threads)}):\n")
                header = (
                    f"{'ID':<21} {'SCOPE':<24} {'CAT':<12} "
                    f"{'STATUS':<12} {'POSTS':<6} {'AUTHOR':<18} {'TITLE'}"
                )
                print(header)
                print("-" * 118)
                for t in threads:
                    print(
                        f"{t['id']:<21} {format_scope_badge(t):<24} {t['category']:<12} "
                        f"{t['status']:<12} {t['post_count']:<6} {t['author']:<18} {t['title']}"
                    )

        elif cmd == "view":
            if args.tail is not None and args.tail < 0:
                raise ValueError("--tail must be >= 0.")
            if args.max_chars < 0:
                raise ValueError("--max-chars must be >= 0.")
            thread = core.get_thread(
                thread_id=args.thread_id,
                as_agent=args.as_agent,
                show_all=args.show_all,
            )
            if not thread:
                print(
                    f"[ULTRON Error] Thread '{args.thread_id}' not found.",
                    file=sys.stderr,
                )
                return 1
            if args.json:
                if args.tail is None and not args.summary:
                    print(json.dumps(thread, indent=2, sort_keys=True))
                else:
                    payload = dict(thread)
                    all_posts = list(thread.get("posts", []))
                    selected, omitted = _slice_thread_posts(all_posts, args.tail)
                    if args.summary:
                        payload["posts"] = [
                            {
                                "id": p.get("id", ""),
                                "author": p.get("author", ""),
                                "created_at": p.get("created_at", ""),
                                "parent_post_id": p.get("parent_post_id"),
                                "tags": p.get("tags", ""),
                                "preview": _format_post_preview(p.get("content", "")),
                            }
                            for p in selected
                        ]
                    else:
                        payload["posts"] = list(selected)
                    if args.tail is not None:
                        payload["total_posts"] = len(all_posts)
                        payload["omitted_posts"] = omitted
                    print(json.dumps(payload, indent=2, sort_keys=True))
            else:
                out_text, _ = render_view_with_spill(
                    thread=thread,
                    runtime_dir=core.runtime_dir,
                    tail=args.tail,
                    summary=args.summary,
                    max_chars=args.max_chars,
                    full=args.full,
                    as_agent=args.as_agent,
                )
                print(out_text)

        elif cmd == "export-thread":
            fmt = "json" if getattr(args, "json", False) and args.format == "md" else args.format
            res = core.export_thread(
                thread_id=args.thread_id,
                format=fmt,
                output_path=args.output,
                as_agent=args.as_agent,
                show_all=args.show_all,
            )
            if args.output:
                print(
                    f"[ULTRON] Exported thread '{args.thread_id}' to {args.output} ({fmt})."
                )
            else:
                if res.endswith("\n"):
                    sys.stdout.write(res)
                else:
                    print(res)

        elif cmd == "search":
            results = core.search(
                query_str=args.query,
                as_agent=args.as_agent,
                show_all=args.show_all,
                visibility=args.visibility,
                team_slug=args.team,
                limit=args.limit,
            )
            if args.json:
                print(json.dumps(results, indent=2, sort_keys=True))
            elif not results:
                print(f"[ULTRON] No visible posts matched query: '{args.query}'")
            else:
                print(f"[ULTRON] Found {len(results)} matching post(s) for '{args.query}':\n")
                for r in results:
                    snippet = r["content"][:140] + (
                        "..." if len(r["content"]) > 140 else ""
                    )
                    print(
                        f"[Post {r['post_id']} in Thread {r['thread_id']} "
                        f"({format_scope_badge(r)}) '{r['thread_title']}' by @{r['author']}]"
                    )
                    print(f"  {snippet}\n")

        elif cmd in ("set-status", "status"):
            has_identity = bool(
                args.as_agent or os.environ.get("ULTRON_AGENT_ID") or args.show_all
            )
            if not has_identity:
                raise PermissionError(
                    "Caller identity required: pass --as <agent_id> (or set ULTRON_AGENT_ID), or --all."
                )
            ok = core.set_thread_status(
                thread_id=args.thread_id,
                status=args.status,
                as_agent=args.as_agent,
                show_all=args.show_all,
            )
            if not ok:
                print(
                    f"[ULTRON Error] Thread '{args.thread_id}' not found.",
                    file=sys.stderr,
                )
                return 1
            print(f"[ULTRON] Thread '{args.thread_id}' status updated to '{args.status}'.")

        elif cmd == "reclassify":
            res = core.reclassify_thread(
                thread_id=args.thread_id,
                visibility=args.visibility,
                team_slug=args.team,
                with_team=args.with_team,
                owner_agent=args.owner,
                as_agent=args.as_agent,
                show_all=args.show_all,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Reclassified Thread {res['id']} -> [{format_scope_badge(res)}]"
                )

        elif cmd == "verify":
            res = core.verify(prune_orphans=args.prune_orphans)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Integrity Verified: {res['teams']} team(s), {res['agents']} role(s), "
                    f"{res['projects']} project(s), {res['decisions']} decision(s), "
                    f"{res['threads']} JSONL thread(s) ({res['posts']} post(s)), "
                    f"pruned_orphans={len(res['pruned_orphan_sessions'])}, "
                    f"merge=union={res['gitattributes_union_merge']}."
                )

        elif cmd == "stats":
            stats = core.get_stats()
            if args.json:
                print(json.dumps(stats, indent=2, sort_keys=True))
            else:
                print("[ULTRON] System Statistics:")
                print(f"  Repo Root:        {stats['repo_root']}")
                print(f"  Hive Directory:   {stats['hive_dir']}")
                print(f"  Threads Dir:      {stats['threads_dir']}")
                print(f"  Runtime Sessions: {stats['sessions_file']}")
                print(
                    f"  Teams:            {stats['active_teams']} active / {stats['total_teams']} total"
                )
                print(
                    f"  Projects:         {stats['total_projects']}"
                )
                print(
                    f"  Decisions:        {stats['total_decisions']} total ({stats['pending_decisions']} pending review)"
                )
                print(
                    f"  Agents / Roles:   {stats['active_agents']} active / {stats['total_agents']} total"
                )
                print(
                    f"  Threads:          {stats['total_threads']} (Visibilities: {stats['visibilities']})"
                )
                print(f"  Posts:            {stats['total_posts']}")

        elif cmd == "create-project":
            res = core.create_project(
                slug=args.slug,
                name=args.name,
                description=args.description,
                repo_path=args.repo_path,
                subpath=args.subpath,
                parent_project=args.parent,
                status=args.status,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                path_note = f" path={res['effective_target_path']}" if res["effective_target_path"] else ""
                print(f"[ULTRON] Created Project '{res['slug']}' ({res['name']}) [{res['status']}]{path_note}")

        elif cmd == "update-project":
            if args.repo_path is not None and args.clear_repo_path:
                raise ValueError("Cannot pass both --repo-path and --clear-repo-path.")
            if args.subpath is not None and args.clear_subpath:
                raise ValueError("Cannot pass both --subpath and --clear-subpath.")
            if args.parent is not None and args.clear_parent:
                raise ValueError("Cannot pass both --parent and --clear-parent.")
            res = core.update_project(
                slug=args.slug,
                name=args.name,
                description=args.description,
                repo_path="" if args.clear_repo_path else args.repo_path,
                subpath="" if args.clear_subpath else args.subpath,
                parent_project="" if args.clear_parent else args.parent,
                status=args.status,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Updated Project '{res['slug']}' [{res['status']}] path={res['effective_target_path'] or '(none)'}")

        elif cmd == "link-project":
            res = core.link_projects(
                source_slug=args.source,
                target_slug=args.target,
                relation=args.relation,
                note=args.note,
                unlink=args.unlink,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                verb = "Unlinked" if args.unlink else "Linked"
                print(f"[ULTRON] {verb} '{args.source}' -[{args.relation}]-> '{args.target}'")

        elif cmd == "projects":
            res = core.list_projects(
                status=args.status,
                parent_project=args.parent,
                include_archived=args.show_all,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(format_project_list(res))

        elif cmd == "project-info":
            res = core.get_project(args.slug)
            if not res:
                print(f"[ULTRON Error] Project '{args.slug}' not found.", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(format_project_info(res))

        elif cmd == "remove-project":
            res = core.remove_project(slug=args.slug, cascade=args.cascade)
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(f"[ULTRON] Removed project(s): {res['removed_projects']}")

        elif cmd == "log-decision":
            res = core.log_decision(
                title=args.title,
                decision=args.decision,
                rationale=args.rationale,
                origin=args.origin,
                scope=args.scope,
                project_slug=args.project,
                team_slug=args.team,
                review_status=args.status,
                tags=args.tags,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Logged Decision {res['id']} [{res['origin']} | {res['review_status']}]: {res['title']}"
                )

        elif cmd == "decisions":
            res = core.list_decisions(
                review_status=args.status,
                origin=args.origin,
                scope=args.scope,
                project_slug=args.project,
                team_slug=args.team,
                pending_only=args.pending,
                limit=args.limit,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(format_decision_list(res))

        elif cmd == "view-decision":
            res = core.get_decision(args.decision_id)
            if not res:
                print(f"[ULTRON Error] Decision '{args.decision_id}' not found.", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(format_decision_view(res))

        elif cmd == "review-decision":
            res = core.review_decision(
                decision_ref=args.decision_id,
                review_status=args.status,
                notes=args.notes,
                replacement_decision=args.replacement,
                reviewer=args.reviewer,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(
                    f"[ULTRON] Reviewed Decision {res['id']} -> {res['review_status']} ({res['title']})"
                )

        elif cmd == "ui":
            try:
                from ultron.core.web import serve as web_serve
            except ImportError:
                from web import serve as web_serve  # type: ignore[no-redef]
            return web_serve(
                core,
                host=args.host,
                port=args.port,
                open_browser=not args.no_open,
            )

        return 0

    except (ValueError, PermissionError, FileNotFoundError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"[ULTRON Error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

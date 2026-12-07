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

CORE_DIR = Path(__file__).resolve().parent
ULTRON_DIR = CORE_DIR.parent
DEFAULT_REPO_ROOT = ULTRON_DIR.parent
TEMPLATES_DIR = CORE_DIR / "templates"

DEFAULT_VIEW_MAX_CHARS = 20000
DEFAULT_CONTEXT_DIGEST_MAX_BYTES = 4096
EMPTY_CONTEXT_DIGEST = "(No open team threads or prior lessons yet.)"
VIEW_SUMMARY_PREVIEW_MAX_CHARS = 200

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
PLACEHOLDER_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")

BLUEPRINT_TIERS = ("small", "medium", "large")
LEGACY_MODEL_ALIAS_NAMES = frozenset({"flash_lite", "flash", "pro"})
MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:/@-]{1,127}$")
DEFAULT_MODEL = "inherit"
CODEX_REASONING_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
MODEL_PREFS_ENV = "ULTRON_MODEL_PREFERENCES_FILE"
MODEL_PREFS_SCHEMA_VERSION = 1
VALID_PROVIDER_KINDS = frozenset({"local", "remote"})
SECRET_FIELD_NAMES = frozenset({
    "api_key",
    "apikey",
    "token",
    "secret",
    "password",
    "auth",
    "bearer",
    "credentials",
})
VALID_WORKSPACES = {"inherit", "share", "branch"}
ROLE_CONTEXT_FILENAME = "role_context.generated.md"
ROLE_CONTEXT_IMPORT = f"@{ROLE_CONTEXT_FILENAME}"
HARNESS_TOOLS = {
    "antigravity": {
        "shell": "run_command", "read": "read_file", "write": "write_file", "edit": "edit_file",
        "grep": "grep_search", "find": "find_by_name", "doorbell": "send_message",
    },
    "claude-code": {
        "shell": "Bash", "read": "Read", "write": "Write", "edit": "Edit",
        "grep": "Grep", "find": "Glob", "doorbell": "SendMessage",
    },
    "opencode": {
        "shell": "bash", "read": "read", "write": "write", "edit": "edit",
        "grep": "grep", "find": "glob", "doorbell": "bash",
    },
    "pi": {
        "shell": "bash", "read": "read", "write": "write", "edit": "edit",
        "grep": "grep", "find": "find", "doorbell": "bash",
    },
    "dsh": {
        "shell": "bash", "read": "read", "write": "write", "edit": "edit",
        "grep": "grep", "find": "glob", "doorbell": "bash",
    },
    "codex": {
        "shell": "shell", "read": "read_file", "write": "apply_patch", "edit": "apply_patch",
        "grep": "rg", "find": "find", "doorbell": "shell",
    },
}
CLAUDE_BIN_ENV = "ULTRON_CLAUDE_BIN"
HARNESS_ENV = "ULTRON_HARNESS"
BG_SESSION_ID_RE = re.compile(r"claude attach\s+([A-Za-z0-9_-]+)")
ANTIGRAVITY_ENV_MARKERS = ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID")
OPENCODE_ENV_MARKERS = ("OPENCODE", "OPENCODE_SESSION_ID")
PI_ENV_MARKERS = ("PI_CODING_AGENT_SESSION_DIR", "PI_CODING_AGENT_DIR")
DSH_ENV_MARKERS = ("DSH_SESSION_ID",)
CODEX_ENV_MARKERS = ("CODEX_THREAD_ID", "CODEX_SANDBOX")
PI_BIN_ENV = "ULTRON_PI_BIN"
DSH_BIN_ENV = "ULTRON_DSH_BIN"
DSH_HOME_ENV = "ULTRON_DSH_HOME"
CODEX_BIN_ENV = "ULTRON_CODEX_BIN"
TURN_WORKERS_DIRNAME = "turn_workers"
OPENCODE_URL_ENV = "ULTRON_OPENCODE_URL"
DEFAULT_OPENCODE_URL = "http://127.0.0.1:4096"
OPENCODE_SERVER_USER_ENV = "OPENCODE_SERVER_USERNAME"
OPENCODE_SERVER_PASS_ENV = "OPENCODE_SERVER_PASSWORD"
AGENTAPI_BIN_ENV = "ULTRON_AGENTAPI_BIN"
ANTIGRAVITY_DAEMON_DIR_ENV = "ULTRON_ANTIGRAVITY_DAEMON_DIR"
ANTIGRAVITY_BRAIN_DIR_ENV = "ULTRON_ANTIGRAVITY_BRAIN_DIR"
DEFAULT_DOORBELL_VERIFY_TIMEOUT = 5.0
DEFAULT_DOORBELL_POLL_INTERVAL = 0.25
DOORBELL_VERIFY_FAIL_STATES = frozenset({"stalled", "errored"})
CLAUDE_DOORBELL_MODEL = "haiku"
ROLE_ID_ENV = "ULTRON_AGENT_ID"
PRIME_ONLY_COMMANDS = frozenset({
    "activate-agent", "activate-team", "add-provider", "add-role", "create-project", "create-team",
    "disable-agent", "disable-team", "link-project", "log-decision", "register-prime",
    "remove-model-pref", "remove-project", "remove-provider", "remove-team",
    "review-decision", "set-campaign", "set-harness", "set-lifespan", "set-model",
    "set-model-pref", "set-project", "set-target-repo", "spawn-team", "stop-team", "ui",
    "update-project",
})
SUPPRESSING_MEMORY_FILES = ("CLAUDE.md", "CLAUDE.local.md")
ROLE_CLAUDE_SETTINGS = {
    "worktree": {"bgIsolation": "none"},
    "permissions": {"deny": ["Agent", "Bash(claude:*)", "Bash(claude *)"]},
}
VALID_TEAM_STATUSES = {"active", "disabled"}
VALID_TEAM_LIFESPANS = {"permanent", "ephemeral"}
DEFAULT_TEAM_LIFESPAN = "permanent"
VALID_AGENT_STATUSES = {"active", "disabled"}
VALID_PROJECT_STATUSES = {"active", "paused", "archived"}
VALID_PROJECT_RELATIONS = {"depends_on", "related_to", "shares_assets_with", "part_of"}
VALID_DECISION_ORIGINS = {"user_guided", "prime_autonomous"}
VALID_DECISION_REVIEW_STATUSES = {"approved", "pending_review", "needs_improvement", "overruled"}
VALID_DECISION_SCOPES = {"global", "project", "team"}
VALID_VISIBILITIES = {"personal", "team", "global"}
VALID_THREAD_STATUSES = {"open", "in_progress", "resolved", "blocked", "closed"}

PRIME_ID = "ultron-prime"
RESERVED_SLUGS = {PRIME_ID, "prime", "teams", "roles", "workspace", "core", "hive"}


def now_iso() -> str:
    """UTC ISO-8601 timestamp with microsecond precision for deterministic event ordering."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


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


SESSIONS_BACKUP_COUNT = 5


def _fsync_dir(dir_path: Path) -> None:
    """Best-effort POSIX directory fsync after atomic rename."""
    flags = getattr(os, "O_RDONLY", 0) | getattr(os, "O_DIRECTORY", 0)
    fd: Optional[int] = None
    try:
        fd = os.open(str(dir_path), flags)
        os.fsync(fd)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def atomic_write_json(target_path: Path, data: Any) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(
        f".{target_path.name}.tmp.{os.getpid()}.{os.urandom(3).hex()}"
    )
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
        _fsync_dir(target_path.parent)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def atomic_write_text(target_path: Path, text: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(
        f".{target_path.name}.tmp.{os.getpid()}.{os.urandom(3).hex()}"
    )
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
        _fsync_dir(target_path.parent)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def append_jsonl_event(target_path: Path, event: Mapping[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    with open(target_path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


PROJECT_GUIDELINE_FILENAMES = ("AGENTS.md", "CLAUDE.md", ".cursorrules", "CONTRIBUTING.md")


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


class HarnessAdapter:
    name = ""
    tools: Mapping[str, str] = {}

    def core_cmd(self, core: "UltronCore") -> str:
        raise NotImplementedError

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        raise NotImplementedError

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        raise NotImplementedError

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        raise NotImplementedError

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        raise NotImplementedError

    launches_from_cli = False

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        raise NotImplementedError

    def shell_doorbell(self, address: str, text: str) -> Any:
        raise NotImplementedError

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        """Capture baseline activity markers immediately before delivering a doorbell."""
        return {}

    def verify_doorbell(
        self,
        address: str,
        baseline: Mapping[str, Any],
        delivery: Optional[Mapping[str, Any]] = None,
        session_id: str = "",
        timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        """Poll briefly after doorbell delivery to confirm pickup or surface stalls/errors."""
        return {
            "status": "unverifiable",
            "detail": f"adapter '{self.name}' does not implement post-doorbell verification",
            "elapsed_s": 0.0,
            "timeout_s": float(timeout),
        }

    @staticmethod
    def _verify_result(
        status: str, detail: str, started: float, timeout: float
    ) -> Dict[str, Any]:
        """Build a standardized post-doorbell verification verdict payload."""
        return {
            "status": status,
            "detail": detail,
            "elapsed_s": round(max(0.0, time.monotonic() - started), 3),
            "timeout_s": float(timeout),
        }

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        raise NotImplementedError

    cron_tool: str = ""

    def doorbell_call(self) -> str:
        raise NotImplementedError

    def doorbell_call_for(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        return self.doorbell_call()

    def doorbell_resolve_cmd(self, core: "UltronCore") -> str:
        return f"{self.core_cmd(core)} whois <target_agent_id> --id-only"

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        pass

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        raise NotImplementedError

    def rollback_roles(self, session_ids: Mapping[str, str]) -> Dict[str, str]:
        return {}

    def stop_roles(
        self, agents_to_kill: List[Mapping[str, Any]], sessions: Mapping[str, Any]
    ) -> Tuple[Dict[str, str], List[str]]:
        return {}, []

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        raise NotImplementedError

    def render_role_context(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        r, team = ctx["role"], ctx["team"]
        role_dir, workspace, shell_start = self.role_paths(core, ctx)
        return render_template(
            core._load_template("role_context.md.tmpl"),
            {
                "AGENT_ID": ctx["agent_id"],
                "DOORBELL_ADDRESS": self.doorbell_address(ctx),
                "TEAM_NAME": team["name"],
                "TEAM_SLUG": ctx["team_slug"],
                "LAYER": str(ctx["layer"]),
                "ROLE_SLUG": r["role"],
                "ROLE_TITLE": r["title"],
                "LINEAGE_DISPLAY": ctx["lineage_display"],
                "ROLE_DIR": role_dir,
                "ROLE_WORKSPACE": workspace,
                "SHELL_START_DIR": shell_start,
                "TARGET_REPO_SUMMARY": self.target_repo_summary(core, ctx),
                "CORE_CMD": self.core_cmd(core),
                "ROUTING_SUMMARY": self.routing_summary(core, ctx),
                "DOORBELL_RESOLVE_CMD": self.doorbell_resolve_cmd(core),
                "DOORBELL_CALL": self.doorbell_call_for(core, ctx),
                "TOOL_DOORBELL": self.tools["doorbell"],
                "CRON_TOOL": self.cron_tool,
                "ACTIVE_CONTEXT_DIGEST": ctx.get("active_context_digest", EMPTY_CONTEXT_DIGEST),
                "PROJECT_DECISIONS_BLOCK": ctx.get("project_decisions_block", ""),
                "CHARTERS_BLOCK": self.charters_block(ctx),
            },
        )

    def read_only_note(self, core: "UltronCore") -> str:
        t = self.tools
        return (
            f"\n- **[READ-ONLY ROLE MODE]:** Do NOT call `{t['write']}` or `{t['edit']}` on repository source code. "
            f"Use `{t['shell']}` strictly for `{self.core_cmd(core)}` board operations and non-mutating inspection/test commands."
        )

    def routing_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        return ctx["routing_summary"] + (self.read_only_note(core) if ctx["read_only"] else "")

    @staticmethod
    def worktree_notice(ctx: Mapping[str, Any]) -> str:
        wt_path = ctx.get("worktree_path")
        wt_branch = ctx.get("worktree_branch")
        if not wt_path:
            return ""
        if ctx.get("read_only"):
            return (
                f"\n  - **Isolated Team Git Worktree (`workspace_mode: branch`, read-only):** "
                f"Auditing the team's isolated Git worktree at `{wt_path}` on branch `{wt_branch}`. "
                f"Inspect files and run checks against this worktree; never modify it."
            )
        return (
            f"\n  - **Isolated Team Git Worktree (`workspace_mode: branch`):** "
            f"Working in the team's isolated Git worktree at `{wt_path}` on branch `{wt_branch}`. "
            f"All file edits, builds, tests, and commits belong in this worktree."
        )


def _role_worktrees_from_specs(specs: List[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for sp in specs:
        wt_path = str(sp.get("worktree_path") or "").strip()
        if wt_path:
            out[sp["role"]] = {
                "worktree_path": wt_path,
                "worktree_branch": str(sp.get("worktree_branch") or "").strip(),
                "worktree_repo": str(sp.get("worktree_repo") or "").strip(),
            }
    return out


class AntigravityAdapter(HarnessAdapter):
    name = "antigravity"
    tools = HARNESS_TOOLS["antigravity"]
    cron_tool = "schedule"
    launches_from_cli = True

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        self.live_daemon_env()

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        env = {**os.environ, **self.live_daemon_env()}
        bin_path = self.agentapi_bin()
        for sp in specs:
            Path(sp["role_context_path"]).write_text(sp["role_context"], encoding="utf-8")

        addresses: Dict[str, str] = {}
        for sp in specs:
            cmd = [bin_path, "new-conversation", f"--title={sp['session_name']}"]
            if sp["antigravity_model"]:
                cmd.append(f"--model={sp['antigravity_model']}")
            cmd.append(sp["initial_prompt"])
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL,
            )
            if res.returncode != 0:
                raise RuntimeError(
                    f"agentapi new-conversation failed for '{sp['agent_id']}' (exit {res.returncode}): "
                    f"{(res.stderr or res.stdout).strip()}"
                )
            try:
                payload = json.loads(res.stdout)
                cid = str(payload["response"]["newConversation"]["conversationId"]).strip()
            except Exception as exc:
                raise RuntimeError(
                    f"agentapi new-conversation returned unexpected output for '{sp['agent_id']}': {res.stdout.strip()}"
                ) from exc
            if not cid:
                raise RuntimeError(f"agentapi new-conversation returned empty conversationId for '{sp['agent_id']}'.")
            addresses[sp["role"]] = cid

        summaries = [
            {
                "agent_id": sp["agent_id"],
                "harness": self.name,
                "session_name": sp["session_name"],
                "session_id": addresses[sp["role"]],
                "model": sp["antigravity_model"] or "inherit",
            }
            for sp in specs
        ]
        return addresses, dict(addresses), summaries

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        self.preflight_spawn(team, specs)
        addresses, session_ids, summaries = self.launch_roles(core, team, specs)
        core.activate_team(
            team["slug"],
            addresses,
            session_ids=session_ids,
            harness=self.name,
            role_worktrees=_role_worktrees_from_specs(specs),
        )
        return {
            "harness": self.name,
            "team_slug": team["slug"],
            "status": "active",
            "sessions": summaries,
            "next_steps": [],
        }

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        # agentapi has no kill/delete RPC; top-level conversations park idle at zero token cost.
        core.disable_team(plan["team_slug"], cascade=cascade)
        return {
            **plan,
            "harness": self.name,
            "status": "disabled",
            "stop_failures": {},
            "missing_session_ids": [],
            "next_steps": [],
        }

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        env = {**os.environ, **self.live_daemon_env()}
        bin_path = self.agentapi_bin()
        results: Dict[str, Dict[str, str]] = {}
        for aid, entry in agents.items():
            cid = str(entry.get("conversation_id") or entry.get("session_id") or "").strip()
            if not cid:
                results[aid] = {"state": "unknown", "detail": "no conversation id recorded"}
                continue
            res = subprocess.run(
                [bin_path, "get-conversation-metadata", cid],
                capture_output=True, text=True, timeout=30, env=env, stdin=subprocess.DEVNULL,
            )
            if res.returncode == 0:
                try:
                    data = json.loads(res.stdout)
                    if data.get("response", {}).get("conversationMetadata"):
                        results[aid] = {"state": "alive", "detail": "conversation active"}
                        continue
                except Exception:
                    pass
            detail = (res.stderr or res.stdout).strip() or f"exit {res.returncode}"
            results[aid] = {"state": "gone", "detail": f"conversation {cid} not reachable ({detail[:120]})"}
        return {"harness": self.name, "agents": results, "next_steps": []}

    @staticmethod
    def agentapi_bin() -> str:
        explicit = os.environ.get(AGENTAPI_BIN_ENV, "").strip()
        if explicit:
            return explicit
        return shutil.which("agentapi") or str(Path.home() / ".gemini" / "antigravity" / "bin" / "agentapi")

    @staticmethod
    def live_daemon_env() -> Dict[str, str]:
        if os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"):
            return {}
        daemon_dir = Path(
            os.environ.get(ANTIGRAVITY_DAEMON_DIR_ENV, "").strip()
            or Path.home() / ".gemini" / "antigravity" / "daemon"
        )
        hubs = sorted(daemon_dir.glob("hub_*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for hub in hubs:
            try:
                meta = json.loads(hub.read_text(encoding="utf-8"))
                os.kill(int(meta["pid"]), 0)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            return {
                "ANTIGRAVITY_LS_ADDRESS": f"localhost:{meta['httpPort']}",
                "ANTIGRAVITY_CSRF_TOKEN": str(meta["csrfToken"]),
            }
        raise RuntimeError(f"No running Antigravity daemon found in '{daemon_dir}' (hub_*.json with a live pid).")

    @staticmethod
    def _transcript_stat(cid: str) -> Tuple[Optional[int], Optional[int]]:
        brain_root = Path(
            os.environ.get(ANTIGRAVITY_BRAIN_DIR_ENV, "").strip()
            or Path.home() / ".gemini" / "antigravity" / "brain"
        )
        tx = brain_root / cid / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            st = tx.stat()
            return st.st_size, st.st_mtime_ns
        except OSError:
            return None, None

    def _conversation_metadata(self, cid: str) -> Optional[Dict[str, Any]]:
        env = {**os.environ, **self.live_daemon_env()}
        res = subprocess.run(
            [self.agentapi_bin(), "get-conversation-metadata", cid],
            capture_output=True, text=True, timeout=30, env=env, stdin=subprocess.DEVNULL,
        )
        if res.returncode != 0:
            return None
        try:
            data = json.loads(res.stdout)
            meta = data.get("response", {}).get("conversationMetadata")
            return meta if isinstance(meta, dict) else None
        except Exception:
            return None

    def shell_doorbell(self, address: str, text: str) -> None:
        env = {**os.environ, **self.live_daemon_env()}
        res = subprocess.run(
            [self.agentapi_bin(), "send-message", address, text],
            capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL,
        )
        if res.returncode != 0:
            raise RuntimeError(f"agentapi send-message failed (exit {res.returncode}): {(res.stderr or res.stdout).strip()}")

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        cid = address or session_id
        meta = self._conversation_metadata(cid) if cid else None
        tx_size, tx_mtime_ns = self._transcript_stat(cid) if cid else (None, None)
        return {
            "meta_sig": json.dumps(meta, sort_keys=True) if meta is not None else None,
            "tx_size": tx_size,
            "tx_mtime_ns": tx_mtime_ns,
        }

    def verify_doorbell(
        self,
        address: str,
        baseline: Mapping[str, Any],
        delivery: Optional[Mapping[str, Any]] = None,
        session_id: str = "",
        timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        cid = address or session_id
        started = time.monotonic()
        deadline = started + timeout
        base_tx_size = baseline.get("tx_size")
        base_tx_mtime = baseline.get("tx_mtime_ns")
        base_sig = baseline.get("meta_sig")
        while True:
            tx_size, tx_mtime_ns = self._transcript_stat(cid)
            if tx_size is not None and (
                base_tx_size is None or tx_size > base_tx_size or tx_mtime_ns != base_tx_mtime
            ):
                return self._verify_result("verified", "antigravity transcript updated", started, timeout)

            meta = self._conversation_metadata(cid)
            if meta is None:
                return self._verify_result(
                    "errored", f"conversation {cid} not reachable during verification", started, timeout
                )
            for key in ("status", "runState", "state"):
                raw_val = meta.get(key)
                if raw_val is not None:
                    lowered = str(raw_val).strip().lower()
                    if any(tok in lowered for tok in ("running", "active", "working", "in_progress")):
                        return self._verify_result(
                            "verified", f"antigravity conversation state={raw_val}", started, timeout
                        )
            if base_sig is not None and json.dumps(meta, sort_keys=True) != base_sig:
                return self._verify_result(
                    "verified", "antigravity conversation metadata updated", started, timeout
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))
        return self._verify_result(
            "stalled",
            f"no antigravity metadata or transcript activity observed within {timeout:.1f}s",
            started,
            timeout,
        )

    def core_cmd(self, core: "UltronCore") -> str:
        return "python3 ultron/core/core.py"

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        return ctx["role"]["role_path"], ctx["role_workspace_rel"], str(core.repo_root)

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        return "your Antigravity conversation UUID, bound by `spawn-team`"

    def doorbell_call(self) -> str:
        return (
            'call `send_message(Recipient="<conversation_uuid>", Message="Doorbell: Posted on Thread <thread_id> (\'Title\')...")` '
            'for Antigravity teammates (or run `python3 ultron/core/core.py doorbell <target_agent_id> "..." --from <your_agent_id>` '
            'for cross-harness targets)'
        )

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        return (
            f"\n---\n\n## Inherited Team & Ancestor Charters\n{ctx['inherited_charters']}\n\n---\n\n"
            f"## Role Charter (`{ctx['role']['role_path']}/AGENTS.md`)\n{without_role_context_import(ctx['role_charter'])}"
        )

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        ultron_root_str = str(core.repo_root)
        repo, repo_abs = ctx["target_repo"], ctx["target_repo_abs"]
        if not (repo and repo_abs):
            return f"Local ULTRON Repository (`{ultron_root_str}`)"
        _, guidelines_note = detect_target_repo_guidelines(repo_abs)
        return (
            f"`{repo_abs}` (configured as `{repo}`)\n"
            f"  - **Dual-Directory Execution Rule:** Your shell sessions (`run_command`) start in the ULTRON HQ root (`{ultron_root_str}`).\n"
            f"  - Run all `python3 ultron/core/core.py ...` board and doorbell commands directly from the default working directory.\n"
            f"  - Run all project build, test, and Git commands inside the target repository: `cd \"{repo_abs}\" && <command>`.\n"
            f"  - Pass absolute paths under `{repo_abs}/...` when calling `read_file`, `edit_file`, `write_file`, `grep_search`, or `find_by_name` on project files.\n"
            f"{guidelines_note}"
            f"{self.worktree_notice(ctx)}"
        )

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team, aid = ctx["role"], ctx["team"], ctx["agent_id"]
        clean_team, r_slug = ctx["team_slug"], r["role"]
        role_dir = ctx["role_dir"].resolve()
        repo_abs = ctx["target_repo_abs"]
        session_name = session_name_for(aid)
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)

        prompt_lines = [
            f"ULTRON role assignment: `{aid}` ({r['title']}, team `{clean_team}`).",
            f"1. IMMEDIATELY call `read_file` on `{role_context_path}` to load your full role charter, inherited charters, project decisions, and routing rules before doing anything else.",
            f"2. Run your startup hydration commands (`python3 ultron/core/core.py list --as {aid} --visibility personal`, `--visibility team`, `--visibility global`, and `directory {aid}`).",
            "3. Hard governance rule: Only ULTRON PRIME spawns or stops agents — NEVER spawn subagents or swarm workers.",
        ]
        if repo_abs:
            prompt_lines.append(
                f"4. Target project repository: `{repo_abs}` (shell commands start in ULTRON HQ `{core.repo_root}`)."
            )
            step_num = 5
        else:
            step_num = 4
        if ctx["mission_brief"]:
            prompt_lines.append(f"{step_num}. Initial directive: {ctx['mission_brief']}")
        else:
            prompt_lines.append(
                f"{step_num}. Confirm readiness and end your turn without polling; await doorbelled tasks on the board."
            )
        initial_prompt = "\n".join(prompt_lines)

        resolved_model = resolve_antigravity_model(r["model"]) or ""
        return {
            "agent_id": aid,
            "team_slug": clean_team,
            "role": r_slug,
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": repo_abs,
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "session_name": session_name,
            "model": r["model"],
            "antigravity_model": resolved_model,
            "workspace_mode": team["workspace_mode"],
            "role_context": role_context,
            "initial_prompt": initial_prompt,
        }


class ClaudeCodeAdapter(HarnessAdapter):
    name = "claude-code"
    tools = HARNESS_TOOLS["claude-code"]
    cron_tool = "CronCreate"

    @staticmethod
    def check_auth_expiry(claude_bin: str) -> None:
        try:
            res = subprocess.run([claude_bin, "auth", "status"], capture_output=True, text=True, timeout=10)
            out = res.stdout.strip()
            if not out:
                return
            try:
                data = json.loads(out)
            except Exception:
                print(f"[ULTRON Warning] Could not parse 'claude auth status' output: {out[:100]}", file=sys.stderr)
                return
            if not data.get("loggedIn"):
                raise RuntimeError("Claude Code is not logged in. Renew with 'claude auth login' or use 'claude setup-token'.")
            expires_at_str = data.get("loginExpiresAt")
            if expires_at_str:
                from datetime import datetime, timezone
                try:
                    exp_dt = datetime.fromisoformat(expires_at_str.replace("Z", "+00:00"))
                    now_dt = datetime.now(timezone.utc)
                    remaining = (exp_dt - now_dt).total_seconds()
                    if remaining < 48 * 3600:
                        hours = max(0, int(remaining / 3600))
                        print(
                            f"[ULTRON Warning] Claude Code login expires soon ({hours}h remaining at {expires_at_str}). "
                            f"Renew with 'claude auth login' or use 'claude setup-token' for unattended hives.",
                            file=sys.stderr,
                        )
                except Exception:
                    pass
        except RuntimeError:
            raise
        except Exception:
            pass

    @staticmethod
    def claude_bin() -> str:
        return os.environ.get(CLAUDE_BIN_ENV, "claude")

    @staticmethod
    def refuse_suppressing_memory_files(role_dir: Path) -> None:
        for folder in [role_dir, *role_dir.parents]:
            for name in SUPPRESSING_MEMORY_FILES:
                if (folder / name).is_file():
                    raise ValueError(
                        f"'{folder / name}' exists above role folder '{role_dir}'. Claude Code then ignores "
                        f"every AGENTS.md in the chain, so the role would boot without its charters. Remove it."
                    )

    def stop_session(self, session_id: str) -> Optional[str]:
        res = subprocess.run([self.claude_bin(), "stop", session_id], capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            return (res.stderr or res.stdout).strip() or f"exit code {res.returncode}"
        return None

    launches_from_cli = True

    @staticmethod
    def launch_env() -> Dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_") and k != ROLE_ID_ENV}
        env[HARNESS_ENV] = "claude-code"
        return env

    def shell_doorbell(self, address: str, text: str) -> None:
        prompt = (
            f'Call the SendMessage tool once, with to="{address}" and message set to the text between '
            "the markers, copied byte for byte.\n<<<ULTRON_MSG\n"
            f"{text}\nULTRON_MSG>>>\n"
            'Then reply with exactly "sent", or the exact error text.'
        )
        env = {k: v for k, v in os.environ.items()
               if k not in ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
        res = subprocess.run(
            [self.claude_bin(), "-p", prompt, "--model", CLAUDE_DOORBELL_MODEL,
             "--dangerously-skip-permissions", "--tools", "SendMessage"],
            capture_output=True, text=True, timeout=180, env=env, cwd=tempfile.gettempdir(),
            stdin=subprocess.DEVNULL,
        )
        lines = res.stdout.strip().splitlines()
        if res.returncode != 0 or not lines or lines[-1].strip() != "sent":
            raise RuntimeError(
                f"Claude Code doorbell to '{address}' failed (exit {res.returncode}): "
                f"{(res.stdout + res.stderr).strip()}"
            )

    def live_sessions(self) -> List[Dict[str, Any]]:
        res = subprocess.run([self.claude_bin(), "agents", "--json"], capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError(f"'claude agents --json' failed: {(res.stderr or res.stdout).strip()}")
        return [s for s in json.loads(res.stdout) if s.get("pid")]

    def _find_session(self, address: str, session_id: str) -> Optional[Dict[str, Any]]:
        live = self.live_sessions()
        sid = str(session_id or "").strip()
        for s in live:
            if sid and (s.get("id") == sid or str(s.get("sessionId", "")).startswith(sid)):
                return s
            if address and s.get("name") == address:
                return s
        return None

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        try:
            match = self._find_session(address, session_id)
        except RuntimeError:
            return {"status": "", "snapshot_sig": None}
        if not match:
            return {"status": "", "snapshot_sig": None}
        return {
            "status": str(match.get("status", "")).strip().lower(),
            "snapshot_sig": json.dumps(match, sort_keys=True),
        }

    def verify_doorbell(
        self,
        address: str,
        baseline: Mapping[str, Any],
        delivery: Optional[Mapping[str, Any]] = None,
        session_id: str = "",
        timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        deadline = started + timeout
        last_status = str(baseline.get("status") or "")
        base_sig = baseline.get("snapshot_sig")
        while True:
            try:
                match = self._find_session(address, session_id)
            except RuntimeError as exc:
                return self._verify_result("errored", str(exc), started, timeout)
            if match is None:
                return self._verify_result(
                    "errored", f"claude session '{session_id or address}' is not running", started, timeout
                )
            st = str(match.get("status", "")).strip().lower()
            last_status = st
            if st in {"working", "busy", "running", "thinking", "active"} or (
                baseline.get("status") and st != baseline["status"] and st not in {"", "idle"}
            ):
                return self._verify_result("verified", f"claude session status={st}", started, timeout)
            if base_sig is not None and json.dumps(match, sort_keys=True) != base_sig:
                return self._verify_result("verified", "claude session state updated", started, timeout)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))
        return self._verify_result(
            "stalled",
            f"claude session '{session_id or address}' stayed '{last_status or 'idle'}' with no activity within {timeout:.1f}s",
            started,
            timeout,
        )

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        live = self.live_sessions()
        results: Dict[str, Dict[str, str]] = {}
        for aid, entry in agents.items():
            sid = str(entry.get("session_id", "")).strip()
            if not sid:
                results[aid] = {"state": "unknown", "detail": "no session id recorded"}
                continue
            match = next(
                (s for s in live if s.get("id") == sid or str(s.get("sessionId", "")).startswith(sid)), None
            )
            if match:
                results[aid] = {"state": "alive", "detail": str(match.get("status", ""))}
            else:
                results[aid] = {"state": "gone", "detail": f"session {sid} is not running"}
        return {"harness": self.name, "agents": results, "next_steps": []}

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        for sp in specs:
            role_dir = Path(sp["role_dir"])
            self.refuse_suppressing_memory_files(role_dir)
            charter = role_dir / "AGENTS.md"
            if not charter.is_file() or ROLE_CONTEXT_IMPORT not in charter.read_text(encoding="utf-8").splitlines():
                raise ValueError(
                    f"'{charter}' must contain the line '{ROLE_CONTEXT_IMPORT}' so the role loads its context."
                )
        self.check_auth_expiry(self.claude_bin())

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        for sp in specs:
            role_dir = Path(sp["role_dir"])
            (role_dir / ROLE_CONTEXT_FILENAME).write_text(sp["role_context"], encoding="utf-8")
            atomic_write_json(
                role_dir / ".claude" / "settings.json",
                {**ROLE_CLAUDE_SETTINGS, "env": {ROLE_ID_ENV: sp["agent_id"], HARNESS_ENV: self.name}},
            )
        addresses = {sp["role"]: sp["session_name"] for sp in specs}
        launched: Dict[str, str] = {}
        for sp in specs:
            cmd = [self.claude_bin(), "--bg", sp["initial_prompt"], "-n", sp["session_name"],
                   "--dangerously-skip-permissions"]
            if sp["claude_model"]:
                cmd += ["--model", sp["claude_model"]]
            if sp["target_repo_abs"]:
                cmd.append(f"--add-dir={sp['target_repo_abs']}")
            res = subprocess.run(
                cmd, cwd=sp["role_dir"], capture_output=True, text=True, timeout=120, env=self.launch_env()
            )
            match = BG_SESSION_ID_RE.search(res.stdout)
            if res.returncode != 0 or not match:
                cleanup_errors = self.rollback_roles(launched)
                raise RuntimeError(
                    f"Launching '{sp['agent_id']}' failed (exit {res.returncode}): "
                    f"{(res.stderr or res.stdout).strip()}. Stopped already-launched roles {sorted(launched)}"
                    + (f"; cleanup errors: {cleanup_errors}" if cleanup_errors else "")
                )
            launched[sp["role"]] = match.group(1)
        summaries = [
            {
                "agent_id": sp["agent_id"],
                "harness": self.name,
                "session_name": sp["session_name"],
                "session_id": launched[sp["role"]],
                "model": sp["claude_model"] or "inherit",
            }
            for sp in specs
        ]
        return addresses, launched, summaries

    def rollback_roles(self, session_ids: Mapping[str, str]) -> Dict[str, str]:
        return {role: err for role, sid in session_ids.items() if (err := self.stop_session(sid))}

    def stop_roles(
        self, agents_to_kill: List[Mapping[str, Any]], sessions: Mapping[str, Any]
    ) -> Tuple[Dict[str, str], List[str]]:
        stop_failures: Dict[str, str] = {}
        missing_session_ids: List[str] = []
        for agent in agents_to_kill:
            aid = agent["agent_id"]
            sid = str(sessions.get("agents", {}).get(aid, {}).get("session_id", "")).strip()
            if not sid:
                missing_session_ids.append(aid)
                continue
            err = self.stop_session(sid)
            if err:
                stop_failures[aid] = err
        return stop_failures, missing_session_ids

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        self.preflight_spawn(team, specs)
        for sp in specs:
            role_dir = Path(sp["role_dir"])
            (role_dir / ROLE_CONTEXT_FILENAME).write_text(sp["role_context"], encoding="utf-8")
            atomic_write_json(
                role_dir / ".claude" / "settings.json",
                {**ROLE_CLAUDE_SETTINGS, "env": {ROLE_ID_ENV: sp["agent_id"], HARNESS_ENV: self.name}},
            )

        was_archived = bool(team.get("archived", False))
        addresses = {sp["role"]: sp["session_name"] for sp in specs}
        role_worktrees = _role_worktrees_from_specs(specs)
        core.activate_team(team["slug"], addresses, harness=self.name, role_worktrees=role_worktrees)
        launched: Dict[str, str] = {}
        for sp in specs:
            cmd = [self.claude_bin(), "--bg", sp["initial_prompt"], "-n", sp["session_name"],
                   "--dangerously-skip-permissions"]
            if sp["claude_model"]:
                cmd += ["--model", sp["claude_model"]]
            if sp["target_repo_abs"]:
                cmd.append(f"--add-dir={sp['target_repo_abs']}")
            res = subprocess.run(
                cmd, cwd=sp["role_dir"], capture_output=True, text=True, timeout=120, env=self.launch_env()
            )
            match = BG_SESSION_ID_RE.search(res.stdout)
            if res.returncode != 0 or not match:
                cleanup_errors = self.rollback_roles(launched)
                core.disable_team(team["slug"], archive_ephemeral=was_archived)
                raise RuntimeError(
                    f"Launching '{sp['agent_id']}' failed (exit {res.returncode}): "
                    f"{(res.stderr or res.stdout).strip()}. Stopped already-launched roles {sorted(launched)}"
                    + (f"; stop failures: {cleanup_errors}" if cleanup_errors else ".")
                )
            launched[sp["role"]] = match.group(1)

        team_after = core.activate_team(
            team["slug"],
            addresses,
            session_ids=launched,
            harness=self.name,
            role_worktrees=role_worktrees,
        )
        return {
            "harness": self.name,
            "team_slug": team["slug"],
            "sessions": [
                {"agent_id": sp["agent_id"], "session_name": sp["session_name"],
                 "session_id": launched[sp["role"]], "model": sp["claude_model"] or "inherit"}
                for sp in specs
            ],
            "status": team_after["status"],
            "next_steps": [],
        }

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        stop_failures: Dict[str, str] = {}
        missing_session_ids: List[str] = []
        for agent in plan["agents_to_kill"]:
            sid = str(sessions["agents"].get(agent["agent_id"], {}).get("session_id", "")).strip()
            if not sid:
                missing_session_ids.append(agent["agent_id"])
                continue
            err = self.stop_session(sid)
            if err:
                stop_failures[agent["agent_id"]] = err
        result = core.disable_team(plan["team_slug"], cascade=cascade)
        result.update(
            harness=self.name,
            status="disabled",
            stop_failures=stop_failures,
            missing_session_ids=missing_session_ids,
            next_steps=[],
        )
        return result

    def core_cmd(self, core: "UltronCore") -> str:
        return f'python3 "{core.repo_root / "ultron" / "core" / "core.py"}"'

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        role_dir = ctx["role_dir"].resolve()
        return str(role_dir), str(role_dir / "workspace"), str(role_dir)

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        return f"`{session_name_for(ctx['agent_id'])}` (your session name)"

    def doorbell_call(self) -> str:
        return "call `SendMessage` with that address as `to`"

    def doorbell_call_for(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        if ctx.get("team_is_mixed"):
            return f'run `{self.core_cmd(core)} doorbell <target_agent_id> "Doorbell: Posted on Thread <thread_id> (\'Title\')..." --from <your_agent_id>` via `Bash`'
        return self.doorbell_call()

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        return "\nYour team, ancestor and role charters are already loaded from the `AGENTS.md` files in your folder chain."

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        repo, repo_abs = ctx["target_repo"], ctx["target_repo_abs"]
        if not (repo and repo_abs):
            return f"Local ULTRON Repository (`{core.repo_root}`)"
        t = self.tools
        _, guidelines_note = detect_target_repo_guidelines(repo_abs)
        return (
            f"`{repo_abs}` (configured as `{repo}`)\n"
            f"  - **Dual-Directory Execution Rule:** Your shell sessions start in your role folder (`{ctx['role_dir'].resolve()}`).\n"
            f"  - Run all project build, test, and Git commands inside the target repository: `cd \"{repo_abs}\" && <command>`.\n"
            f"  - Pass absolute paths under `{repo_abs}/...` to `{t['read']}`, `{t['edit']}`, `{t['write']}`, `{t['grep']}` and `{t['find']}`.\n"
            f"{guidelines_note}"
            f"{self.worktree_notice(ctx)}"
        )

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team, aid = ctx["role"], ctx["team"], ctx["agent_id"]
        role_dir = ctx["role_dir"]
        session_name = session_name_for(aid)
        role_context = self.render_role_context(core, ctx)
        boot_prompt = (
            f"Boot sequence for `{aid}` ({r['title']}): run the Mandatory Startup Hydration "
            f"commands from your role context.\n"
        )
        if ctx["mission_brief"]:
            boot_prompt += f"Initial directive: {ctx['mission_brief']}\n"
        else:
            boot_prompt += "Then await doorbelled tasks on the board; end your turn without polling."
        return {
            "agent_id": aid,
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": ctx["target_repo_abs"],
            "role_dir": str(role_dir.resolve()),
            "session_name": session_name,
            "model_tier": r["model"],
            "claude_model": "" if r["model"] == "inherit" else r["model"],
            "workspace_mode": team["workspace_mode"],
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }


class OpenCodeAdapter(HarnessAdapter):
    """Connect-only HTTP adapter for OpenCode headless server (`opencode serve`, OpenAPI 3.1)."""

    name = "opencode"
    tools = HARNESS_TOOLS["opencode"]
    cron_tool = "host-cron (monitored by ULTRON PRIME's Safety Cron)"
    launches_from_cli = True

    @staticmethod
    def server_url() -> str:
        return (os.environ.get(OPENCODE_URL_ENV, "") or DEFAULT_OPENCODE_URL).strip().rstrip("/")

    @staticmethod
    def _auth_header() -> Optional[str]:
        password = os.environ.get(OPENCODE_SERVER_PASS_ENV, "")
        if not password:
            return None
        username = os.environ.get(OPENCODE_SERVER_USER_ENV, "") or "opencode"
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"

    @classmethod
    def _request(
        cls,
        method: str,
        path: str,
        query: Optional[Mapping[str, str]] = None,
        body: Optional[Mapping[str, Any]] = None,
        timeout: int = 30,
    ) -> Tuple[int, Any]:
        base = cls.server_url()
        qs = f"?{urllib.parse.urlencode(query)}" if query else ""
        url = f"{base}{path}{qs}"
        headers: Dict[str, str] = {}
        auth = cls._auth_header()
        if auth:
            headers["Authorization"] = auth
        data: Optional[bytes] = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                parsed = json.loads(raw) if raw else None
                return resp.status, parsed
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"OpenCode server {method} {path} failed (HTTP {exc.code}): {err_body or exc.reason}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(
                f"OpenCode server not reachable at '{base}' ({exc}). "
                f"Start it with 'opencode serve --port 4096' (or Docker: "
                f"'docker run -d -p 127.0.0.1:4096:4096 -v <repo>:<repo> ghcr.io/anomalyco/opencode "
                f"serve --hostname 0.0.0.0 --port 4096'), or set {OPENCODE_URL_ENV}."
            ) from exc

    @classmethod
    def check_health(cls) -> Dict[str, Any]:
        _, data = cls._request("GET", "/global/health", timeout=5)
        if not isinstance(data, dict) or not data.get("healthy"):
            raise RuntimeError(f"OpenCode server at '{cls.server_url()}' reported unhealthy status: {data!r}")
        return data

    @staticmethod
    def _permission_ruleset(read_only: bool) -> List[Dict[str, str]]:
        rules: List[Dict[str, str]] = [
            {"permission": "*", "pattern": "*", "action": "allow"},
            {"permission": "external_directory", "pattern": "*", "action": "allow"},
            {"permission": "task", "pattern": "*", "action": "deny"},
            {"permission": "question", "pattern": "*", "action": "deny"},
        ]
        if read_only:
            rules.extend([
                {"permission": "edit", "pattern": "*", "action": "deny"},
                {"permission": "write", "pattern": "*", "action": "deny"},
                {"permission": "apply_patch", "pattern": "*", "action": "deny"},
            ])
        for cmd in (
            "spawn-team", "stop-team", "create-team", "remove-team",
            "add-role", "activate-team", "disable-team", "set-model",
        ):
            rules.append({"permission": "bash", "pattern": f"*core.py*{cmd}*", "action": "deny"})
        return rules

    def _delete_session(self, session_id: str, directory: str = "") -> Optional[str]:
        query = {"directory": directory} if directory else None
        try:
            self._request("POST", f"/session/{session_id}/abort", query=query, timeout=15)
        except RuntimeError:
            pass
        try:
            self._request("DELETE", f"/session/{session_id}", query=query, timeout=15)
            return None
        except RuntimeError as exc:
            if "HTTP 404" in str(exc):
                return None
            return str(exc)

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        for sp in specs:
            resolve_opencode_model(sp["model"])
        self.check_health()

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        resolved_models = {sp["role"]: resolve_opencode_model(sp["model"]) for sp in specs}
        for sp in specs:
            Path(sp["role_context_path"]).write_text(sp["role_context"], encoding="utf-8")

        created: List[Tuple[str, str, str]] = []  # (role, session_id, session_dir)
        try:
            for sp in specs:
                session_dir = sp.get("target_repo_abs") or sp["role_dir"]
                m = resolved_models[sp["role"]]
                create_body: Dict[str, Any] = {
                    "title": sp["session_name"],
                    "permission": sp["permission"],
                }
                if m is not None:
                    create_body["model"] = {"providerID": m["providerID"], "id": m["modelID"]}
                _, sess = self._request("POST", "/session", query={"directory": session_dir}, body=create_body)
                if not isinstance(sess, dict) or not sess.get("id"):
                    raise RuntimeError(f"OpenCode POST /session returned unexpected payload for '{sp['agent_id']}': {sess!r}")
                sid = str(sess["id"])
                created.append((sp["role"], sid, session_dir))

                prompt_body: Dict[str, Any] = {
                    "system": sp["role_context"],
                    "tools": sp["tools"],
                    "parts": [{"type": "text", "text": sp["initial_prompt"]}],
                }
                if m is not None:
                    prompt_body["model"] = m
                self._request(
                    "POST",
                    f"/session/{sid}/prompt_async",
                    query={"directory": session_dir},
                    body=prompt_body,
                )
        except Exception as exc:
            cleanup_errors = {
                role: err for role, sid, rdir in created if (err := self._delete_session(sid, rdir))
            }
            raise RuntimeError(
                f"Launching OpenCode team '{team['slug']}' failed: {exc}. "
                f"Cleaned up sessions {[r for r, _, _ in created]}"
                + (f"; cleanup errors: {cleanup_errors}" if cleanup_errors else "")
            ) from exc

        addresses = {role: sid for role, sid, _ in created}
        session_ids = {role: sid for role, sid, _ in created}
        summaries = [
            {
                "agent_id": sp["agent_id"],
                "harness": self.name,
                "session_name": sp["session_name"],
                "session_id": session_ids[sp["role"]],
                "model": (
                    f"{resolved_models[sp['role']]['providerID']}/{resolved_models[sp['role']]['modelID']}"
                    if resolved_models[sp["role"]]
                    else "inherit"
                ),
            }
            for sp in specs
        ]
        return addresses, session_ids, summaries

    def rollback_roles(self, session_ids: Mapping[str, str]) -> Dict[str, str]:
        return {role: err for role, sid in session_ids.items() if (err := self._delete_session(sid))}

    def stop_roles(
        self, agents_to_kill: List[Mapping[str, Any]], sessions: Mapping[str, Any]
    ) -> Tuple[Dict[str, str], List[str]]:
        self.check_health()
        stop_failures: Dict[str, str] = {}
        missing_session_ids: List[str] = []
        for agent in agents_to_kill:
            aid = agent["agent_id"]
            sid = str(sessions.get("agents", {}).get(aid, {}).get("session_id") or agent.get("conversation_id") or "").strip()
            if not sid:
                missing_session_ids.append(aid)
                continue
            directory = ""
            try:
                _, meta = self._request("GET", f"/session/{sid}", timeout=10)
                if isinstance(meta, dict):
                    directory = str(meta.get("directory") or "")
            except RuntimeError:
                pass
            err = self._delete_session(sid, directory=directory)
            if err:
                stop_failures[aid] = err
        return stop_failures, missing_session_ids

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        self.preflight_spawn(team, specs)
        addresses, session_ids, summaries = self.launch_roles(core, team, specs)
        core.activate_team(
            team["slug"],
            addresses,
            session_ids=session_ids,
            harness=self.name,
            role_worktrees=_role_worktrees_from_specs(specs),
        )
        return {
            "harness": self.name,
            "team_slug": team["slug"],
            "status": "active",
            "sessions": summaries,
            "next_steps": [],
        }

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        stop_failures, missing_session_ids = self.stop_roles(plan["agents_to_kill"], sessions)
        if not stop_failures:
            core.disable_team(plan["team_slug"], cascade=cascade)
        return {
            **plan,
            "harness": self.name,
            "status": "disabled" if not stop_failures else "partial_stop",
            "stop_failures": stop_failures,
            "missing_session_ids": missing_session_ids,
            "next_steps": [],
        }

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        self.check_health()
        _, raw_sessions = self._request("GET", "/experimental/session", timeout=15)
        live_by_id: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_sessions, list):
            for s in raw_sessions:
                if isinstance(s, dict) and s.get("id"):
                    live_by_id[str(s["id"])] = s

        # Best-effort per-directory status lookup (idle / busy / retry)
        status_by_id: Dict[str, str] = {}
        dirs = sorted({str(live_by_id[sid].get("directory") or "") for sid in live_by_id if live_by_id[sid].get("directory")})
        for d in dirs:
            try:
                _, st = self._request("GET", "/session/status", query={"directory": d}, timeout=10)
                if isinstance(st, dict):
                    for sid, val in st.items():
                        status_by_id[str(sid)] = str(val.get("type", val) if isinstance(val, dict) else val)
            except RuntimeError:
                pass

        results: Dict[str, Dict[str, str]] = {}
        for aid, entry in agents.items():
            sid = str(entry.get("session_id") or entry.get("conversation_id") or "").strip()
            if not sid:
                results[aid] = {"state": "unknown", "detail": "no session id recorded"}
            elif sid in live_by_id:
                results[aid] = {"state": "alive", "detail": status_by_id.get(sid, "idle")}
            else:
                results[aid] = {"state": "gone", "detail": f"session {sid} not found on {self.server_url()}"}
        return {"harness": self.name, "agents": results, "next_steps": []}

    def shell_doorbell(self, address: str, text: str) -> None:
        self.check_health()
        directory = ""
        try:
            _, meta = self._request("GET", f"/session/{address}", timeout=10)
            if isinstance(meta, dict):
                directory = str(meta.get("directory") or "")
        except RuntimeError:
            pass
        query = {"directory": directory} if directory else None
        self._request(
            "POST",
            f"/session/{address}/prompt_async",
            query=query,
            body={"parts": [{"type": "text", "text": text}]},
            timeout=30,
        )

    @staticmethod
    def _extract_session_updated(meta: Any) -> Any:
        if not isinstance(meta, dict):
            return None
        t = meta.get("time")
        if isinstance(t, dict) and t.get("updated") is not None:
            return t.get("updated")
        return meta.get("updated")

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        self.check_health()
        directory = ""
        updated = None
        message_count: Optional[int] = None
        try:
            _, meta = self._request("GET", f"/session/{address}", timeout=10)
            if isinstance(meta, dict):
                directory = str(meta.get("directory") or "")
                updated = self._extract_session_updated(meta)
        except RuntimeError:
            pass
        query = {"directory": directory} if directory else None
        try:
            _, msgs = self._request("GET", f"/session/{address}/message", query=query, timeout=10)
            if isinstance(msgs, list):
                message_count = len(msgs)
        except RuntimeError:
            pass
        return {"directory": directory, "updated": updated, "message_count": message_count}

    def verify_doorbell(
        self,
        address: str,
        baseline: Mapping[str, Any],
        delivery: Optional[Mapping[str, Any]] = None,
        session_id: str = "",
        timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        deadline = started + timeout
        directory = str(baseline.get("directory") or "")
        base_updated = baseline.get("updated")
        base_count = baseline.get("message_count")
        query = {"directory": directory} if directory else None

        while True:
            try:
                _, st_map = self._request("GET", "/session/status", query=query, timeout=10)
            except RuntimeError as exc:
                return self._verify_result("errored", str(exc), started, timeout)
            if isinstance(st_map, dict) and address in st_map:
                raw_st = st_map[address]
                st = str(raw_st.get("type", raw_st) if isinstance(raw_st, dict) else raw_st).strip().lower()
                if st in {"busy", "running", "working"}:
                    return self._verify_result("verified", f"opencode session status={st}", started, timeout)
                if st in {"retry", "error", "failed"}:
                    return self._verify_result("errored", f"opencode session status={st}", started, timeout)

            try:
                _, meta = self._request("GET", f"/session/{address}", timeout=10)
                if base_updated is not None and self._extract_session_updated(meta) != base_updated:
                    return self._verify_result("verified", "opencode session updated timestamp advanced", started, timeout)
            except RuntimeError as exc:
                return self._verify_result("errored", str(exc), started, timeout)

            if base_count is not None:
                try:
                    _, msgs = self._request("GET", f"/session/{address}/message", query=query, timeout=10)
                    if isinstance(msgs, list) and len(msgs) > int(base_count):
                        return self._verify_result(
                            "verified", f"opencode session messages increased ({base_count} -> {len(msgs)})", started, timeout
                        )
                except RuntimeError as exc:
                    return self._verify_result("errored", str(exc), started, timeout)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))
        return self._verify_result(
            "stalled", f"opencode session stayed idle with no activity within {timeout:.1f}s", started, timeout
        )

    def core_cmd(self, core: "UltronCore") -> str:
        return f'python3 "{core.repo_root / "ultron" / "core" / "core.py"}"'

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        role_dir = ctx["role_dir"].resolve()
        return str(role_dir), str(role_dir / "workspace"), str(role_dir)

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        return "your OpenCode session ID (`ses_...`), bound by `spawn-team`"

    def doorbell_call(self) -> str:
        return 'run `core.py doorbell <target_agent_id> "Doorbell: Posted on Thread <thread_id> (\'Title\')..." --from <your_agent_id>` via `bash`'

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        return (
            f"\n---\n\n## Inherited Team & Ancestor Charters\n{ctx['inherited_charters']}\n\n---\n\n"
            f"## Role Charter (`{ctx['role']['role_path']}/AGENTS.md`)\n{without_role_context_import(ctx['role_charter'])}"
        )

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        repo, repo_abs = ctx["target_repo"], ctx["target_repo_abs"]
        if not (repo and repo_abs):
            return f"Local ULTRON Repository (`{core.repo_root}`)"
        t = self.tools
        _, guidelines_note = detect_target_repo_guidelines(repo_abs)
        return (
            f"`{repo_abs}` (configured as `{repo}`)\n"
            f"  - **Dual-Directory Execution Rule:** Your shell sessions start in your role folder (`{ctx['role_dir'].resolve()}`).\n"
            f"  - Run all project build, test, and Git commands inside the target repository: `cd \"{repo_abs}\" && <command>`.\n"
            f"  - Pass absolute paths under `{repo_abs}/...` to `{t['read']}`, `{t['edit']}`, `{t['write']}`, `{t['grep']}` and `{t['find']}`.\n"
            f"{guidelines_note}"
            f"{self.worktree_notice(ctx)}"
        )

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team, aid = ctx["role"], ctx["team"], ctx["agent_id"]
        role_dir = ctx["role_dir"].resolve()
        session_name = session_name_for(aid)
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)
        boot_prompt = (
            f"Boot sequence for `{aid}` ({r['title']}): run the Mandatory Startup Hydration "
            f"commands from your role context (`{role_context_path}`).\n"
        )
        if ctx["mission_brief"]:
            boot_prompt += f"Initial directive: {ctx['mission_brief']}\n"
        else:
            boot_prompt += "Then await doorbelled tasks on the board; end your turn without polling."
        tools_flags: Dict[str, bool] = {"task": False, "question": False}
        if ctx["read_only"]:
            tools_flags.update({"edit": False, "write": False, "apply_patch": False})
        return {
            "agent_id": aid,
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": ctx["target_repo_abs"],
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "session_name": session_name,
            "model": r["model"],
            "workspace_mode": team["workspace_mode"],
            "permission": self._permission_ruleset(ctx["read_only"]),
            "tools": tools_flags,
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }


_ACTIVE_RUNTIME_DIR: Optional[Path] = None


@contextmanager
def _with_runtime_dir(runtime_dir: Path) -> Iterator[None]:
    """Bind the active UltronCore runtime_dir for QueuedTurnAdapter operations."""
    global _ACTIVE_RUNTIME_DIR
    prev = _ACTIVE_RUNTIME_DIR
    _ACTIVE_RUNTIME_DIR = runtime_dir
    try:
        yield
    finally:
        _ACTIVE_RUNTIME_DIR = prev


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    atomic_write_json(path, payload)


def _extract_json_session_id(line: str, keys: Sequence[str]) -> str:
    """Extract an external session/thread ID from a JSONL stdout event line."""
    text = line.strip()
    if not text.startswith("{"):
        return ""
    try:
        obj = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(obj, dict):
        return ""
    for k in keys:
        val = obj.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for nested_key in ("session", "thread", "data", "payload", "event"):
        nested = obj.get(nested_key)
        if isinstance(nested, dict):
            for k in (*keys, "id"):
                val = nested.get(k)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    return ""


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def drain_turn_worker(worker_dir: Path) -> int:
    """Serialize and execute queued headless turns for a turn-based harness role.

    Holds an exclusive non-blocking flock on <worker_dir>/worker.lock so concurrent
    doorbells never race on the same persistent session. Exits cleanly when idle.
    """
    worker_dir = worker_dir.resolve()
    lock_path = worker_dir / "worker.lock"
    pid_path = worker_dir / "worker.pid"
    meta_path = worker_dir / "meta.json"
    queue_dir = worker_dir / "queue"
    log_path = worker_dir / "turns.log"

    if not meta_path.is_file():
        return 0
    worker_dir.mkdir(parents=True, exist_ok=True)
    queue_dir.mkdir(parents=True, exist_ok=True)

    lock_fd = open(lock_path, "a+", encoding="utf-8")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
        pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")

        while True:
            if not meta_path.is_file():
                break
            items = sorted(p for p in queue_dir.glob("*.json") if p.is_file())
            if not items:
                break
            item_path = items[0]
            try:
                item = json.loads(item_path.read_text(encoding="utf-8"))
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                item_path.unlink(missing_ok=True)
                continue

            prompt = str(item.get("prompt", ""))
            is_boot = not bool(meta.get("boot_done"))
            needs_ext = bool(meta.get("needs_external_session_id"))
            ext_id = str(meta.get("external_session_id") or "")
            keys = tuple(meta.get("session_id_keys") or ())

            if is_boot:
                cmd = [*meta["boot_cmd"], prompt]
            else:
                if needs_ext and not ext_id:
                    with open(log_path, "a", encoding="utf-8") as logf:
                        logf.write(
                            f"[{now_iso()}] ERROR: cannot resume turn; no external session ID captured during boot.\n"
                        )
                    if not meta.get("last_exit_code"):
                        meta["last_exit_code"] = 1
                    meta["active_turn_item"] = None
                    meta["last_completed_item"] = item_path.name
                    meta["last_finished_at"] = now_iso()
                    if meta_path.is_file():
                        _atomic_write_json(meta_path, meta)
                    item_path.unlink(missing_ok=True)
                    continue
                cmd = [
                    str(arg).replace("{{SESSION_ID}}", ext_id)
                    for arg in meta["resume_cmd"]
                ] + [prompt]

            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith("ANTIGRAVITY_")
                and k not in ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", ROLE_ID_ENV)
            }
            env.update(meta.get("env_overrides") or {})

            meta["active_turn_item"] = item_path.name
            meta["active_turn_started_at"] = now_iso()
            if meta_path.is_file():
                _atomic_write_json(meta_path, meta)

            with open(log_path, "a", encoding="utf-8") as logf:
                logf.write(f"[{now_iso()}] RUN ({'boot' if is_boot else 'resume'}): {cmd[:-1]} <prompt:{len(prompt)}c>\n")
                logf.flush()
                proc = subprocess.Popen(
                    cmd,
                    cwd=meta["cwd"],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    logf.write(line)
                    logf.flush()
                    if needs_ext and not ext_id and keys:
                        found = _extract_json_session_id(line, keys)
                        if found:
                            ext_id = found
                            meta["external_session_id"] = ext_id
                            if meta_path.is_file():
                                _atomic_write_json(meta_path, meta)
                rc = proc.wait()
                logf.write(f"[{now_iso()}] EXIT: {rc}\n")
                logf.flush()

            if is_boot and rc == 0:
                meta["boot_done"] = True
            if ext_id:
                meta["external_session_id"] = ext_id
            meta["active_turn_item"] = None
            meta["last_completed_item"] = item_path.name
            meta["last_exit_code"] = rc
            meta["last_finished_at"] = now_iso()
            if meta_path.is_file():
                _atomic_write_json(meta_path, meta)
            item_path.unlink(missing_ok=True)
    finally:
        pid_path.unlink(missing_ok=True)
        if fcntl is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        lock_fd.close()
    return 0


def _read_turns_log_tail(worker_dir: Path, max_lines: int = 8, max_chars: int = 800) -> List[str]:
    """Read up to max_lines trailing non-empty lines from worker_dir/turns.log (bounded)."""
    log_path = worker_dir / "turns.log"
    if not log_path.is_file() or max_lines <= 0 or max_chars <= 0:
        return []
    try:
        size = log_path.stat().st_size
        read_window = max(max_chars * 4, 8192)
        with open(log_path, "rb") as fh:
            if size > read_window:
                fh.seek(size - read_window)
                raw = fh.read()
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
            else:
                raw = fh.read()
        text = raw.decode("utf-8", errors="replace")
    except OSError:
        return []
    non_empty = [line.rstrip() for line in text.splitlines() if line.strip()]
    tail = non_empty[-max_lines:]
    if not tail:
        return []
    selected: List[str] = []
    used = 0
    for line in reversed(tail):
        remaining = max_chars - used
        if remaining <= 0:
            break
        if len(line) > remaining:
            if not selected:
                selected.append(line[-remaining:])
            break
        selected.append(line)
        used += len(line)
    selected.reverse()
    return selected


def watch_turn_queues(runtime_dir: Path, poll_interval: float = 0.5) -> int:
    """Unsandboxed host-side dispatcher for turn_workers/*/queue/*.json.

    When a role inside an OS-sandboxed harness (e.g. Codex Landlock/Seatbelt) calls
    `core.py doorbell`, it can write queue files under <runtime_dir>/turn_workers/,
    but its child processes may be reaped or network-isolated by the sandbox.
    This single per-HQ watcher (launched by Prime during spawn-team) dispatches
    `_drain-turn` from the unsandboxed host environment and exits automatically
    once no active turn_workers/*/meta.json remain.
    """
    runtime_dir = runtime_dir.resolve()
    workers_root = runtime_dir / TURN_WORKERS_DIRNAME
    workers_root.mkdir(parents=True, exist_ok=True)
    lock_path = workers_root / ".watcher.lock"
    pid_path = workers_root / ".watcher.pid"

    lock_fd = open(lock_path, "a+", encoding="utf-8")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
        pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")
        empty_ticks = 0
        while True:
            if not workers_root.is_dir():
                break
            worker_dirs = [p for p in workers_root.iterdir() if p.is_dir() and (p / "meta.json").is_file()]
            if not worker_dirs:
                empty_ticks += 1
                if empty_ticks >= 4:
                    break
                time.sleep(poll_interval)
                continue
            empty_ticks = 0
            for wdir in worker_dirs:
                qdir = wdir / "queue"
                if qdir.is_dir() and any(qdir.glob("*.json")):
                    pid_file = wdir / "worker.pid"
                    running = False
                    if pid_file.is_file():
                        try:
                            running = _pid_is_alive(int(pid_file.read_text(encoding="utf-8").strip()))
                        except (OSError, ValueError):
                            running = False
                    if not running:
                        QueuedTurnAdapter._spawn_worker(wdir)
            time.sleep(poll_interval)
    finally:
        pid_path.unlink(missing_ok=True)
        if fcntl is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        lock_fd.close()
    return 0


class QueuedTurnAdapter(HarnessAdapter):
    """Base adapter for CLI harnesses that use persistent on-disk sessions + one-shot headless turns.

    Powers Pi (`pi`), DeepSeekHarness (`dsh`), and OpenAI Codex CLI (`codex`).
    Each role gets an isolated worker directory under <runtime_dir>/turn_workers/<session_id>/
    drained sequentially by a detached `core.py _drain-turn` worker under an exclusive flock.
    """

    launches_from_cli = True
    bin_env: str = ""
    default_bin: str = ""
    needs_external_session_id: bool = False
    session_id_keys: Tuple[str, ...] = ()

    def core_cmd(self, core: "UltronCore") -> str:
        return f'python3 "{core.repo_root / "ultron" / "core" / "core.py"}"'

    def binary_path(self) -> str:
        override = os.environ.get(self.bin_env, "").strip()
        if override:
            return override
        found = shutil.which(self.default_bin)
        if not found:
            raise RuntimeError(
                f"'{self.default_bin}' binary not found on PATH. Install {self.name} or set {self.bin_env}."
            )
        return found

    def _runtime_dir(self, core: Optional["UltronCore"] = None) -> Path:
        if core is not None:
            return core.runtime_dir
        if _ACTIVE_RUNTIME_DIR is not None:
            return _ACTIVE_RUNTIME_DIR
        return Path(os.environ.get("ULTRON_RUNTIME_DIR") or (CORE_DIR / ".runtime")).resolve()

    def _worker_dir(self, sid: str, core: Optional["UltronCore"] = None) -> Path:
        return self._runtime_dir(core) / TURN_WORKERS_DIRNAME / sid

    def doorbell_address(self, ctx: Mapping[str, Any]) -> str:
        return "session ID bound by activate-team (turn-based queue)"

    def doorbell_call(self) -> str:
        return (
            f"run `python3 <ultron_root>/ultron/core/core.py doorbell <target_agent_id> "
            f'"Doorbell: Posted on Thread <thread_id> (\'Title\')..." --from <your_agent_id>`'
        )

    def doorbell_call_for(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        return (
            f"run `{self.core_cmd(core)} doorbell <target_agent_id> "
            f'"Doorbell: Posted on Thread <thread_id> (\'Title\')..." --from {ctx["agent_id"]}`'
        )

    def role_paths(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Tuple[str, str, str]:
        role_dir = str(ctx["role_dir"].resolve())
        workspace = ctx["target_repo_abs"] or str(core.repo_root)
        return role_dir, workspace, workspace

    def target_repo_summary(self, core: "UltronCore", ctx: Mapping[str, Any]) -> str:
        if ctx["target_repo_abs"]:
            return (
                f"- **Target Repository (Product Codebase):** `{ctx['target_repo_abs']}` — "
                f"your working directory (`cwd`) for code edits, builds, and tests. "
                f"ULTRON HQ (`{core.repo_root}`) holds the Hive registry and message board; "
                f"always invoke `{self.core_cmd(core)}` for board operations."
                f"{self.worktree_notice(ctx)}"
            )
        return (
            f"- **Target Repository:** `{core.repo_root}` (ULTRON HQ itself — "
            f"product code and board share the same repository)."
        )

    def charters_block(self, ctx: Mapping[str, Any]) -> str:
        return (
            f"\n---\n\n## Inherited Team & Ancestor Charters\n{ctx['inherited_charters']}\n\n---\n\n"
            f"## Role Charter (`{ctx['role']['role_path']}/AGENTS.md`)\n{without_role_context_import(ctx['role_charter'])}"
        )

    def _validate_spec_model(self, sp: Mapping[str, Any]) -> None:
        raise NotImplementedError

    def _prepare_worker_config(
        self, core: "UltronCore", sp: Mapping[str, Any], worker_dir: Path, sid: str
    ) -> Dict[str, Any]:
        raise NotImplementedError

    def _model_display(self, sp: Mapping[str, Any]) -> str:
        return str(sp.get("resolved_model_display") or sp.get("model") or "inherit")

    def preflight_spawn(self, team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> None:
        self.binary_path()
        for sp in specs:
            self._validate_spec_model(sp)

    @staticmethod
    def _enqueue_prompt(worker_dir: Path, prompt: str) -> Path:
        queue_dir = worker_dir / "queue"
        queue_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{time.time_ns():020d}-{os.urandom(3).hex()}.json"
        dest = queue_dir / fname
        _atomic_write_json(dest, {"prompt": prompt, "queued_at": now_iso()})
        return dest

    @staticmethod
    def _spawn_worker(worker_dir: Path) -> None:
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "_drain-turn", str(worker_dir)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        # Intentionally detached background worker; suppress Popen.__del__ ResourceWarning.
        proc.returncode = 0

    @staticmethod
    def _ensure_queue_watcher(runtime_dir: Path) -> None:
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "_watch-queues", str(runtime_dir)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        proc.returncode = 0

    def _stop_worker(self, sid: str, core: Optional["UltronCore"] = None) -> Optional[str]:
        worker_dir = self._worker_dir(sid, core)
        if not worker_dir.exists():
            return None
        queue_dir = worker_dir / "queue"
        if queue_dir.is_dir():
            for qf in queue_dir.glob("*.json"):
                qf.unlink(missing_ok=True)
        pid_path = worker_dir / "worker.pid"
        if pid_path.is_file():
            try:
                pid = int(pid_path.read_text(encoding="utf-8").strip())
                if _pid_is_alive(pid):
                    try:
                        os.killpg(pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        os.kill(pid, signal.SIGTERM)
            except (OSError, ValueError):
                pass
        shutil.rmtree(worker_dir, ignore_errors=True)
        return None

    def launch_roles(
        self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
        self.preflight_spawn(team, specs)
        addresses: Dict[str, str] = {}
        session_ids: Dict[str, str] = {}
        summaries: List[Dict[str, Any]] = []
        try:
            for sp in specs:
                role_context_path = Path(sp["role_context_path"])
                role_context_path.parent.mkdir(parents=True, exist_ok=True)
                role_context_path.write_text(sp["role_context"], encoding="utf-8")

                sid = f"{self.name}-{sp['team_slug']}-{sp['role']}-{os.urandom(4).hex()}"
                worker_dir = self._worker_dir(sid, core)
                worker_dir.mkdir(parents=True, exist_ok=True)
                meta = self._prepare_worker_config(core, sp, worker_dir, sid)
                _atomic_write_json(worker_dir / "meta.json", meta)
                self._enqueue_prompt(worker_dir, sp["initial_prompt"])
                self._spawn_worker(worker_dir)

                addresses[sp["role"]] = sid
                session_ids[sp["role"]] = sid
                summaries.append({
                    "agent_id": sp["agent_id"],
                    "role": sp["role"],
                    "harness": self.name,
                    "session_name": f"ultron--{sp['team_slug']}--{sp['role']}",
                    "session_id": sid,
                    "model": self._model_display(sp),
                })
            self._ensure_queue_watcher(core.runtime_dir)
        except Exception:
            self.rollback_roles(session_ids)
            raise
        return addresses, session_ids, summaries

    def spawn(self, core: "UltronCore", team: Mapping[str, Any], specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        addresses, session_ids, summaries = self.launch_roles(core, team, specs)
        core.activate_team(
            team["slug"],
            addresses,
            harness=self.name,
            session_ids=session_ids,
            role_worktrees=_role_worktrees_from_specs(specs),
        )
        return {
            "harness": self.name,
            "team_slug": team["slug"],
            "status": "active",
            "sessions": summaries,
            "next_steps": [],
        }

    def rollback_roles(self, session_ids: Mapping[str, str]) -> Dict[str, str]:
        return {role: err for role, sid in session_ids.items() if (err := self._stop_worker(sid))}

    def stop_roles(
        self, agents_to_kill: List[Mapping[str, Any]], sessions: Mapping[str, Any]
    ) -> Tuple[Dict[str, str], List[str]]:
        stop_failures: Dict[str, str] = {}
        missing_session_ids: List[str] = []
        for agent in agents_to_kill:
            aid = agent["agent_id"]
            entry = sessions["agents"].get(aid, {})
            sid = str(entry.get("session_id") or entry.get("conversation_id") or "")
            if not sid:
                missing_session_ids.append(aid)
                continue
            err = self._stop_worker(sid)
            if err:
                stop_failures[aid] = err
        return stop_failures, missing_session_ids

    def stop(
        self, core: "UltronCore", plan: Dict[str, Any], sessions: Mapping[str, Any], cascade: bool
    ) -> Dict[str, Any]:
        with _with_runtime_dir(core.runtime_dir):
            stop_failures, missing_session_ids = self.stop_roles(plan["agents_to_kill"], sessions)
        if not stop_failures:
            core.disable_team(plan["team_slug"], cascade=cascade)
        return {
            **plan,
            "harness": self.name,
            "status": "disabled" if not stop_failures else "partial_stop",
            "stop_failures": stop_failures,
            "missing_session_ids": missing_session_ids,
            "next_steps": [],
        }

    def _inspect_worker(self, sid: str) -> Dict[str, Any]:
        worker_dir = self._worker_dir(sid)
        meta_path = worker_dir / "meta.json"
        queue_dir = worker_dir / "queue"
        try:
            queue_depth = sum(1 for p in queue_dir.glob("*.json") if p.is_file()) if queue_dir.is_dir() else 0
        except OSError:
            queue_depth = 0
        pid_path = worker_dir / "worker.pid"
        working = False
        if pid_path.is_file():
            try:
                pid = int(pid_path.read_text(encoding="utf-8").strip())
                working = _pid_is_alive(pid)
            except (OSError, ValueError):
                working = False
        if not meta_path.is_file():
            return {
                "worker_dir": worker_dir,
                "meta_missing": True,
                "meta_error": None,
                "last_exit_code": None,
                "last_finished_at": None,
                "active_turn_item": None,
                "last_completed_item": None,
                "queue_depth": queue_depth,
                "working": working,
            }
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError("meta.json root is not a JSON object")
        except (OSError, ValueError) as exc:
            return {
                "worker_dir": worker_dir,
                "meta_missing": False,
                "meta_error": str(exc),
                "last_exit_code": None,
                "last_finished_at": None,
                "active_turn_item": None,
                "last_completed_item": None,
                "queue_depth": queue_depth,
                "working": working,
            }
        return {
            "worker_dir": worker_dir,
            "meta_missing": False,
            "meta_error": None,
            "last_exit_code": meta.get("last_exit_code"),
            "last_finished_at": meta.get("last_finished_at"),
            "active_turn_item": meta.get("active_turn_item"),
            "last_completed_item": meta.get("last_completed_item"),
            "queue_depth": queue_depth,
            "working": working,
        }

    def probe(self, agents: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        results: Dict[str, Dict[str, str]] = {}
        for aid, entry in sorted(agents.items()):
            sid = str(entry.get("session_id") or entry.get("conversation_id") or "")
            if not sid:
                results[aid] = {"state": "unknown", "detail": "no session id recorded"}
                continue
            info = self._inspect_worker(sid)
            if info["meta_missing"]:
                results[aid] = {"state": "gone", "detail": f"turn worker state not found for {sid}"}
                continue
            if info["meta_error"] is not None:
                results[aid] = {"state": "errored", "detail": f"corrupt meta.json: {info['meta_error']}"}
                continue
            working = info["working"]
            queue_depth = info["queue_depth"]
            last_exit_code = info["last_exit_code"]
            last_finished_at = info["last_finished_at"]
            if working:
                detail = f"working (queued={queue_depth})" if queue_depth > 0 else "working"
                results[aid] = {"state": "alive", "detail": detail}
            elif last_exit_code is not None and last_exit_code != 0:
                parts = [f"last_exit_code={last_exit_code}", f"queued={queue_depth}"]
                if last_finished_at:
                    parts.append(f"last_finished_at={last_finished_at}")
                results[aid] = {"state": "errored", "detail": ", ".join(parts)}
            else:
                detail = f"idle (turn-based), queued={queue_depth}" if queue_depth > 0 else "idle (turn-based)"
                results[aid] = {"state": "alive", "detail": detail}
        return {"harness": self.name, "agents": results, "next_steps": []}

    def shell_doorbell(self, address: str, text: str) -> Dict[str, str]:
        worker_dir = self._worker_dir(address)
        if not (worker_dir / "meta.json").is_file():
            raise RuntimeError(
                f"{self.name} session '{address}' not found in '{worker_dir.parent}'. "
                f"The role may have been stopped."
            )
        dest = self._enqueue_prompt(worker_dir, text)
        if not os.environ.get("CODEX_SANDBOX"):
            self._spawn_worker(worker_dir)
        return {"queue_item": dest.name}

    def snapshot_doorbell_state(self, address: str, session_id: str = "") -> Dict[str, Any]:
        info = self._inspect_worker(address)
        return {
            "last_finished_at": info["last_finished_at"],
            "last_completed_item": info["last_completed_item"],
        }

    def verify_doorbell(
        self,
        address: str,
        baseline: Mapping[str, Any],
        delivery: Optional[Mapping[str, Any]] = None,
        session_id: str = "",
        timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        deadline = started + timeout
        queue_item = str((delivery or {}).get("queue_item") or "")
        worker_dir = self._worker_dir(address)
        item_path = (worker_dir / "queue" / queue_item) if queue_item else None
        last_info: Dict[str, Any] = {}

        while True:
            info = self._inspect_worker(address)
            last_info = info
            if info["meta_missing"]:
                return self._verify_result("errored", f"turn worker state not found for {address}", started, timeout)
            if info["meta_error"] is not None:
                return self._verify_result("errored", f"corrupt meta.json: {info['meta_error']}", started, timeout)

            if queue_item and item_path is not None:
                if info["last_completed_item"] == queue_item or not item_path.exists():
                    rc = info["last_exit_code"]
                    if rc is not None and rc != 0:
                        return self._verify_result("errored", f"turn exited with code {rc}", started, timeout)
                    return self._verify_result("verified", "turn completed cleanly (exit 0)", started, timeout)
            else:
                if info["last_finished_at"] != baseline.get("last_finished_at"):
                    rc = info["last_exit_code"]
                    if rc is not None and rc != 0:
                        return self._verify_result("errored", f"turn exited with code {rc}", started, timeout)
                    return self._verify_result("verified", "turn completed cleanly", started, timeout)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))

        if last_info.get("working"):
            if (not queue_item) or last_info.get("active_turn_item") == queue_item:
                return self._verify_result(
                    "verified",
                    f"worker actively executing queued turn ({queue_item or 'active'})",
                    started,
                    timeout,
                )
            prior = last_info.get("active_turn_item") or "active"
            return self._verify_result(
                "queued_busy",
                f"worker pid alive on prior turn ({prior}); doorbell queued ({queue_item})",
                started,
                timeout,
            )
        return self._verify_result(
            "stalled",
            f"queued turn '{queue_item or address}' unclaimed after {timeout:.1f}s (worker inactive)",
            started,
            timeout,
        )


class PiAdapter(QueuedTurnAdapter):
    """Adapter for Pi coding agent (`pi.dev`, `@earendil-works/pi-coding-agent`)."""

    name = "pi"
    tools = HARNESS_TOOLS["pi"]
    bin_env = PI_BIN_ENV
    default_bin = "pi"
    needs_external_session_id = False

    def _validate_spec_model(self, sp: Mapping[str, Any]) -> None:
        resolve_pi_model(sp["model"])

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team = ctx["role"], ctx["team"]
        role_dir = ctx["role_dir"].resolve()
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)
        tools_allowlist = "read,bash,grep,find,ls" if ctx["read_only"] else ""
        resolved_display = r["model"]
        try:
            resolved = resolve_pi_model(r["model"])
            resolved_display = resolved or "inherit"
        except ValueError:
            pass
        boot_prompt = (
            f"You are online as `{ctx['agent_id']}` ({r['title']}) on team `{ctx['team_slug']}`.\n"
            f"Your full role charter and ULTRON operating rules are appended to your system prompt "
            f"(and saved at `{role_context_path}`).\n"
            f"Run your startup hydration commands (`{self.core_cmd(core)} list --as {ctx['agent_id']} --visibility personal|team|global` "
            f"and `{self.core_cmd(core)} directory {ctx['agent_id']}`), report readiness to `{PRIME_ID}` via "
            f"`{self.core_cmd(core)} doorbell {PRIME_ID} \"...\" --from {ctx['agent_id']}`, then finish your turn."
            + (f"\n\nMISSION BRIEF:\n{ctx.get('mission_brief')}" if ctx.get("mission_brief") else "")
        )
        return {
            "agent_id": ctx["agent_id"],
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": ctx["target_repo_abs"],
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "model": r["model"],
            "resolved_model_display": resolved_display,
            "workspace_mode": team["workspace_mode"],
            "tools_allowlist": tools_allowlist,
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }

    def _prepare_worker_config(
        self, core: "UltronCore", sp: Mapping[str, Any], worker_dir: Path, sid: str
    ) -> Dict[str, Any]:
        pi_bin = self.binary_path()
        resolved_model = resolve_pi_model(sp["model"])
        pi_sessions_dir = worker_dir / "pi_sessions"
        pi_sessions_dir.mkdir(parents=True, exist_ok=True)

        common_flags = [
            "--session-dir", str(pi_sessions_dir),
            "--mode", "json",
            "--append-system-prompt", sp["role_context_path"],
        ]
        if resolved_model:
            common_flags += ["--model", resolved_model]
        if sp.get("tools_allowlist"):
            common_flags += ["--tools", sp["tools_allowlist"]]

        cwd = sp["target_repo_abs"] or str(core.repo_root)
        return {
            "harness": self.name,
            "agent_id": sp["agent_id"],
            "session_id": sid,
            "cwd": cwd,
            "boot_cmd": [pi_bin, *common_flags],
            "resume_cmd": [pi_bin, "--continue", *common_flags],
            "needs_external_session_id": False,
            "external_session_id": "",
            "session_id_keys": [],
            "boot_done": False,
            "env_overrides": {
                HARNESS_ENV: self.name,
                ROLE_ID_ENV: sp["agent_id"],
            },
        }


class DshAdapter(QueuedTurnAdapter):
    """Adapter for DeepSeek Harness (`dsh`, `@deepseek-ai/dsh` / `deepseek-harness-sdk`)."""

    name = "dsh"
    tools = HARNESS_TOOLS["dsh"]
    bin_env = DSH_BIN_ENV
    default_bin = "dsh"
    needs_external_session_id = True
    session_id_keys = ("sessionId", "session_id")

    def _validate_spec_model(self, sp: Mapping[str, Any]) -> None:
        resolve_dsh_model(sp["model"])

    @staticmethod
    def _dsh_home() -> str:
        return (
            os.environ.get(DSH_HOME_ENV, "").strip()
            or os.environ.get("DSH_HOME", "").strip()
            or str((Path.home() / ".dsh").resolve())
        )

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team = ctx["role"], ctx["team"]
        role_dir = ctx["role_dir"].resolve()
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)
        resolved_display = r["model"]
        try:
            resolved = resolve_dsh_model(r["model"])
            if resolved is None:
                resolved_display = "inherit"
            else:
                prov, mid = resolved
                resolved_display = f"{prov}/{mid}" if prov else mid
        except ValueError:
            pass
        repo_abs = ctx["target_repo_abs"]
        ultron_root = str(core.repo_root)
        if ctx["read_only"] and repo_abs and repo_abs != ultron_root:
            effective_cwd = ultron_root
            add_dirs: List[str] = []
        else:
            effective_cwd = repo_abs or ultron_root
            add_dirs = [ultron_root] if (repo_abs and repo_abs != ultron_root) else []
            wt_repo = ctx.get("worktree_repo")
            wt_gcd = ctx.get("worktree_git_common_dir")
            if (
                wt_repo
                and wt_gcd
                and str(Path(wt_repo).resolve()) != str(core.repo_root.resolve())
                and wt_gcd not in add_dirs
            ):
                add_dirs.append(str(wt_gcd))

        boot_prompt = (
            f"You are online as `{ctx['agent_id']}` ({r['title']}) on team `{ctx['team_slug']}`.\n"
            f"FIRST ACTION: Read `{role_context_path}` completely to load your charter, routing rules, and governance.\n"
            f"Then run your startup hydration (`{self.core_cmd(core)} list --as {ctx['agent_id']} --visibility personal|team|global` "
            f"and `{self.core_cmd(core)} directory {ctx['agent_id']}`), report readiness to `{PRIME_ID}` via "
            f"`{self.core_cmd(core)} doorbell {PRIME_ID} \"...\" --from {ctx['agent_id']}`, then finish your turn."
            + (f"\n\nMISSION BRIEF:\n{ctx.get('mission_brief')}" if ctx.get("mission_brief") else "")
        )
        return {
            "agent_id": ctx["agent_id"],
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": repo_abs,
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "model": r["model"],
            "resolved_model_display": resolved_display,
            "workspace_mode": team["workspace_mode"],
            "cwd": effective_cwd,
            "add_dirs": add_dirs,
            "permission_mode": "workspace-write",
            "approval_policy": "never",
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }

    def _prepare_worker_config(
        self, core: "UltronCore", sp: Mapping[str, Any], worker_dir: Path, sid: str
    ) -> Dict[str, Any]:
        dsh_bin = self.binary_path()
        resolved = resolve_dsh_model(sp["model"])
        patch_args: List[str] = []
        if resolved is not None:
            provider_id, model_id = resolved
            effective_provider = provider_id or os.environ.get("ULTRON_DSH_PROVIDER", "").strip() or "deepseek-official"
            patch_path = worker_dir / "model.patch.yml"
            lines = [
                "- id: agent-default-model",
                "  config:",
                f"    provider: {effective_provider}",
                f"    model: {model_id}",
            ]
            patch_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            patch_args = ["--patch", str(patch_path)]

        add_dir_args: List[str] = []
        for d in sp.get("add_dirs") or []:
            add_dir_args += ["--add-dir", str(d)]

        base_tail = [
            "--permission-mode", sp.get("permission_mode", "workspace-write"),
            "--approval-policy", sp.get("approval_policy", "never"),
            *add_dir_args,
        ]
        boot_cmd = [dsh_bin, "--profile", "headless", *patch_args, "--json", *base_tail]
        resume_cmd = [
            dsh_bin, "--profile", "headless", *patch_args, "--json",
            "--session-id", "{{SESSION_ID}}", *base_tail,
        ]
        return {
            "harness": self.name,
            "agent_id": sp["agent_id"],
            "session_id": sid,
            "cwd": sp["cwd"],
            "boot_cmd": boot_cmd,
            "resume_cmd": resume_cmd,
            "needs_external_session_id": True,
            "external_session_id": "",
            "session_id_keys": list(self.session_id_keys),
            "boot_done": False,
            "env_overrides": {
                HARNESS_ENV: self.name,
                ROLE_ID_ENV: sp["agent_id"],
                "DSH_HOME": self._dsh_home(),
            },
        }


class CodexAdapter(QueuedTurnAdapter):
    """Adapter for OpenAI Codex CLI (`@openai/codex`, subscription or API key auth)."""

    name = "codex"
    tools = HARNESS_TOOLS["codex"]
    bin_env = CODEX_BIN_ENV
    default_bin = "codex"
    needs_external_session_id = True
    session_id_keys = ("thread_id", "session_id")

    def _validate_spec_model(self, sp: Mapping[str, Any]) -> None:
        resolve_codex_model(sp["model"])

    def build_spec(self, core: "UltronCore", ctx: Mapping[str, Any]) -> Dict[str, Any]:
        r, team = ctx["role"], ctx["team"]
        role_dir = ctx["role_dir"].resolve()
        role_context = self.render_role_context(core, ctx)
        role_context_path = str(role_dir / ROLE_CONTEXT_FILENAME)
        resolved_display = r["model"]
        try:
            resolved = resolve_codex_model(r["model"])
            if resolved is None:
                resolved_display = "inherit"
            else:
                mid, eff = resolved
                resolved_display = f"{mid}:{eff}" if eff else mid
        except ValueError:
            pass
        repo_abs = ctx["target_repo_abs"]
        ultron_root = str(core.repo_root)
        if ctx["read_only"] and repo_abs and repo_abs != ultron_root:
            effective_cwd = ultron_root
            add_dirs: List[str] = []
        else:
            effective_cwd = repo_abs or ultron_root
            add_dirs = [ultron_root] if (repo_abs and repo_abs != ultron_root) else []
            wt_repo = ctx.get("worktree_repo")
            wt_gcd = ctx.get("worktree_git_common_dir")
            if (
                wt_repo
                and wt_gcd
                and str(Path(wt_repo).resolve()) != str(core.repo_root.resolve())
                and wt_gcd not in add_dirs
            ):
                add_dirs.append(str(wt_gcd))

        boot_prompt = (
            f"You are online as `{ctx['agent_id']}` ({r['title']}) on team `{ctx['team_slug']}`.\n"
            f"FIRST ACTION: Read `{role_context_path}` completely to load your charter, routing rules, and governance.\n"
            f"Then run your startup hydration (`{self.core_cmd(core)} list --as {ctx['agent_id']} --visibility personal|team|global` "
            f"and `{self.core_cmd(core)} directory {ctx['agent_id']}`), report readiness to `{PRIME_ID}` via "
            f"`{self.core_cmd(core)} doorbell {PRIME_ID} \"...\" --from {ctx['agent_id']}`, then finish your turn."
            + (f"\n\nMISSION BRIEF:\n{ctx.get('mission_brief')}" if ctx.get("mission_brief") else "")
        )
        return {
            "agent_id": ctx["agent_id"],
            "team_slug": ctx["team_slug"],
            "role": r["role"],
            "read_only_mode": ctx["read_only"],
            "target_repo": ctx["target_repo"],
            "target_repo_abs": repo_abs,
            "role_dir": str(role_dir),
            "role_context_path": role_context_path,
            "model": r["model"],
            "resolved_model_display": resolved_display,
            "workspace_mode": team["workspace_mode"],
            "cwd": effective_cwd,
            "add_dirs": add_dirs,
            "sandbox_mode": "workspace-write",
            "role_context": role_context,
            "initial_prompt": boot_prompt,
        }

    def _prepare_worker_config(
        self, core: "UltronCore", sp: Mapping[str, Any], worker_dir: Path, sid: str
    ) -> Dict[str, Any]:
        codex_bin = self.binary_path()
        resolved = resolve_codex_model(sp["model"])
        model_args: List[str] = []
        if resolved is not None:
            model_id, effort = resolved
            model_args += ["-m", model_id]
            if effort:
                model_args += ["-c", f'model_reasoning_effort="{effort}"']

        add_dir_args: List[str] = []
        for d in sp.get("add_dirs") or []:
            add_dir_args += ["--add-dir", str(d)]

        boot_cmd = [
            codex_bin, "exec", "--json",
            "-C", sp["cwd"],
            "-s", sp.get("sandbox_mode", "workspace-write"),
            *add_dir_args,
            *model_args,
            "-c", 'approval_policy="never"',
            "--skip-git-repo-check",
        ]
        resume_cmd = [
            codex_bin, "exec", "--json",
            "-C", sp["cwd"],
            "-s", sp.get("sandbox_mode", "workspace-write"),
            *add_dir_args,
            *model_args,
            "-c", 'approval_policy="never"',
            "--skip-git-repo-check",
            "resume", "{{SESSION_ID}}",
        ]
        return {
            "harness": self.name,
            "agent_id": sp["agent_id"],
            "session_id": sid,
            "cwd": sp["cwd"],
            "boot_cmd": boot_cmd,
            "resume_cmd": resume_cmd,
            "needs_external_session_id": True,
            "external_session_id": "",
            "session_id_keys": list(self.session_id_keys),
            "boot_done": False,
            "env_overrides": {
                HARNESS_ENV: self.name,
                ROLE_ID_ENV: sp["agent_id"],
            },
        }


HARNESS_ADAPTERS = {
    a.name: a
    for a in (
        AntigravityAdapter(),
        ClaudeCodeAdapter(),
        OpenCodeAdapter(),
        PiAdapter(),
        DshAdapter(),
        CodexAdapter(),
    )
}


def resolve_harness(explicit: Optional[str] = None, core: Optional["UltronCore"] = None) -> str:
    chosen = (explicit or os.environ.get(HARNESS_ENV, "")).strip()
    if not chosen and any(os.environ.get(v) for v in ANTIGRAVITY_ENV_MARKERS):
        chosen = "antigravity"
    if not chosen and os.environ.get("CLAUDE_CODE_SESSION_ID"):
        chosen = "claude-code"
    if not chosen and any(os.environ.get(v) for v in OPENCODE_ENV_MARKERS):
        chosen = "opencode"
    if not chosen and any(os.environ.get(v) for v in PI_ENV_MARKERS):
        chosen = "pi"
    if not chosen and any(os.environ.get(v) for v in DSH_ENV_MARKERS):
        chosen = "dsh"
    if not chosen and any(os.environ.get(v) for v in CODEX_ENV_MARKERS):
        chosen = "codex"
    if not chosen and core is not None:
        chosen = core.get_prime_harness()
    if not chosen:
        raise ValueError(
            f"Cannot tell which harness runs ULTRON. Pass --harness or set {HARNESS_ENV} "
            f"(one of {sorted(HARNESS_ADAPTERS)})."
        )
    harness_adapter(chosen)
    return chosen


def resolve_harness_or_blank(explicit: Optional[str] = None, core: Optional["UltronCore"] = None) -> str:
    if explicit:
        return resolve_harness(explicit)
    try:
        return resolve_harness(None, core)
    except ValueError:
        return ""


def harness_adapter(harness: str) -> HarnessAdapter:
    if harness not in HARNESS_ADAPTERS:
        raise ValueError(f"Unknown harness '{harness}'. Must be one of {sorted(HARNESS_ADAPTERS)}.")
    return HARNESS_ADAPTERS[harness]


class UltronCore:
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

    def _scan_state_unlocked(
        self,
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

            model = normalize_model(
                raw_t.get("default_model", DEFAULT_MODEL), f"'{t_manifest}'"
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
                    r_model = normalize_model(raw_r.get("model") or model, f"'{r_manifest}'")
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

    # ------------------------------------------------------------------
    # Projects Catalog (ultron/core/projects/<slug>.json)
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Blueprint Discovery & Authoring (ultron/core/blueprints/)
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Git-Tracked Lazy Model Preferences Store (model_preferences.json)
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_no_secret_fields(obj: Mapping[str, Any], context: str) -> None:
        for key in obj:
            if str(key).strip().lower() in SECRET_FIELD_NAMES:
                raise ValueError(
                    f"Secret-like field '{key}' is forbidden in {context}. "
                    f"Keep credentials in environment variables, never in model_preferences.json."
                )

    @staticmethod
    def _validate_provider_endpoint(endpoint: str, slug: str) -> str:
        cleaned = endpoint.strip()
        if not cleaned:
            return ""
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise ValueError(
                f"Provider '{slug}' endpoint must not contain embedded credentials (userinfo@host). "
                f"Keep credentials in environment variables."
            )
        return cleaned

    def _validate_model_preferences_data(self, raw: Any) -> Dict[str, Any]:
        if not isinstance(raw, dict):
            raise ValueError(
                f"Invalid schema in '{self.model_preferences_file}': expected JSON object."
            )
        self._validate_no_secret_fields(raw, f"'{self.model_preferences_file}'")
        sv = raw.get("schema_version")
        if type(sv) is not int or sv != MODEL_PREFS_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported schema_version '{sv}' in '{self.model_preferences_file}'; "
                f"expected {MODEL_PREFS_SCHEMA_VERSION}."
            )

        raw_harnesses = raw.get("harnesses", {})
        if not isinstance(raw_harnesses, dict):
            raise ValueError(
                f"Invalid 'harnesses' in '{self.model_preferences_file}': expected JSON object."
            )
        clean_harnesses: Dict[str, Dict[str, Any]] = {}
        for h_key, h_val in raw_harnesses.items():
            h_slug = harness_adapter(str(h_key).strip()).name
            if not isinstance(h_val, dict):
                raise ValueError(
                    f"Invalid harness entry '{h_key}' in '{self.model_preferences_file}': expected JSON object."
                )
            self._validate_no_secret_fields(h_val, f"harnesses['{h_slug}']")
            entry: Dict[str, Any] = {}
            for tier in BLUEPRINT_TIERS:
                if tier not in h_val or not str(h_val[tier]).strip():
                    raise ValueError(
                        f"Missing tier '{tier}' in harnesses['{h_slug}'] of '{self.model_preferences_file}'."
                    )
                entry[tier] = normalize_model(
                    str(h_val[tier]), f"harnesses['{h_slug}'].{tier}"
                )
            notes = str(h_val.get("notes", "")).strip()
            if notes:
                entry["notes"] = notes
            updated_at = str(h_val.get("updated_at", "")).strip()
            if updated_at:
                entry["updated_at"] = updated_at
            clean_harnesses[h_slug] = entry

        raw_providers = raw.get("providers", {})
        if not isinstance(raw_providers, dict):
            raise ValueError(
                f"Invalid 'providers' in '{self.model_preferences_file}': expected JSON object."
            )
        clean_providers: Dict[str, Dict[str, Any]] = {}
        for p_key, p_val in raw_providers.items():
            p_slug = validate_slug(str(p_key), "provider slug")
            if not isinstance(p_val, dict):
                raise ValueError(
                    f"Invalid provider entry '{p_key}' in '{self.model_preferences_file}': expected JSON object."
                )
            self._validate_no_secret_fields(p_val, f"providers['{p_slug}']")
            stored_slug = str(p_val.get("slug", p_slug)).strip()
            if stored_slug != p_slug:
                raise ValueError(
                    f"Provider key '{p_slug}' mismatches stored slug '{stored_slug}' in '{self.model_preferences_file}'."
                )
            p_name = str(p_val.get("name", "")).strip()
            if not p_name:
                raise ValueError(
                    f"Provider '{p_slug}' must have a non-empty 'name' in '{self.model_preferences_file}'."
                )
            p_kind = str(p_val.get("kind", "local")).strip().lower()
            if p_kind not in VALID_PROVIDER_KINDS:
                raise ValueError(
                    f"Provider '{p_slug}' has invalid kind '{p_kind}'. Must be one of {sorted(VALID_PROVIDER_KINDS)}."
                )
            p_endpoint = self._validate_provider_endpoint(str(p_val.get("endpoint", "")), p_slug)

            raw_p_harnesses = p_val.get("harnesses", [])
            if not isinstance(raw_p_harnesses, list):
                raise ValueError(f"Provider '{p_slug}' field 'harnesses' must be a list.")
            p_harnesses: List[str] = []
            for h_item in raw_p_harnesses:
                h_norm = harness_adapter(str(h_item).strip()).name
                if h_norm not in p_harnesses:
                    p_harnesses.append(h_norm)

            raw_p_models = p_val.get("models", [])
            if not isinstance(raw_p_models, list):
                raise ValueError(f"Provider '{p_slug}' field 'models' must be a list.")
            p_models = [
                normalize_model(str(m), f"providers['{p_slug}'].models")
                for m in raw_p_models
                if str(m).strip()
            ]

            raw_p_tiers = p_val.get("tiers")
            if not isinstance(raw_p_tiers, dict):
                raise ValueError(
                    f"Provider '{p_slug}' must define a 'tiers' object in '{self.model_preferences_file}'."
                )
            p_tiers: Dict[str, str] = {}
            for tier in BLUEPRINT_TIERS:
                if tier not in raw_p_tiers or not str(raw_p_tiers[tier]).strip():
                    raise ValueError(
                        f"Missing tier '{tier}' in providers['{p_slug}'].tiers of '{self.model_preferences_file}'."
                    )
                p_tiers[tier] = normalize_model(
                    str(raw_p_tiers[tier]), f"providers['{p_slug}'].tiers.{tier}"
                )

            p_entry: Dict[str, Any] = {
                "slug": p_slug,
                "name": p_name,
                "kind": p_kind,
                "hardware": str(p_val.get("hardware", "")).strip(),
                "endpoint": p_endpoint,
                "context_window": str(p_val.get("context_window", "")).strip(),
                "harnesses": p_harnesses,
                "models": p_models,
                "tiers": p_tiers,
                "notes": str(p_val.get("notes", "")).strip(),
                "updated_at": str(p_val.get("updated_at", "")).strip(),
            }
            clean_providers[p_slug] = p_entry

        return {
            "schema_version": MODEL_PREFS_SCHEMA_VERSION,
            "harnesses": clean_harnesses,
            "providers": clean_providers,
        }

    def _read_model_preferences_unlocked(self) -> Dict[str, Any]:
        if not self.model_preferences_file.is_file():
            return {
                "schema_version": MODEL_PREFS_SCHEMA_VERSION,
                "harnesses": {},
                "providers": {},
            }
        try:
            raw = json.loads(self.model_preferences_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Corrupt JSON in '{self.model_preferences_file}': {exc}"
            ) from exc
        return self._validate_model_preferences_data(raw)

    def get_model_preferences(
        self, harness: str = "", provider: str = ""
    ) -> Dict[str, Any]:
        clean_h = harness_adapter(harness.strip()).name if harness.strip() else ""
        clean_p = validate_slug(provider, "provider slug") if provider.strip() else ""
        with self._lock(exclusive=False):
            prefs = self._read_model_preferences_unlocked()
        harnesses = prefs["harnesses"]
        providers = prefs["providers"]
        if clean_h:
            harnesses = {clean_h: harnesses[clean_h]} if clean_h in harnesses else {}
            if not clean_p:
                providers = {
                    k: v
                    for k, v in providers.items()
                    if not v["harnesses"] or clean_h in v["harnesses"]
                }
        if clean_p:
            if clean_p not in providers:
                raise ValueError(
                    f"Provider '{clean_p}' not found in model preferences."
                )
            providers = {clean_p: providers[clean_p]}
            if not clean_h:
                harnesses = {}
        return {
            "schema_version": prefs["schema_version"],
            "file": str(self.model_preferences_file),
            "exists": self.model_preferences_file.is_file(),
            "harnesses": harnesses,
            "providers": providers,
        }

    def set_model_pref(
        self,
        harness: str,
        small: str,
        medium: str,
        large: str,
        notes: str = "",
    ) -> Dict[str, Any]:
        clean_h = harness_adapter(harness.strip()).name
        entry: Dict[str, Any] = {
            "small": normalize_model(small, f"{clean_h} small"),
            "medium": normalize_model(medium, f"{clean_h} medium"),
            "large": normalize_model(large, f"{clean_h} large"),
            "updated_at": now_iso(),
        }
        if notes.strip():
            entry["notes"] = notes.strip()
        with self._lock(exclusive=True):
            prefs = self._read_model_preferences_unlocked()
            prefs["harnesses"][clean_h] = entry
            atomic_write_json(self.model_preferences_file, prefs)
        return {"harness": clean_h, **entry}

    def remove_model_pref(self, harness: str) -> Dict[str, Any]:
        clean_h = harness_adapter(harness.strip()).name
        with self._lock(exclusive=True):
            if not self.model_preferences_file.is_file():
                raise ValueError(
                    f"No model preferences file found at '{self.model_preferences_file}'; "
                    f"harness '{clean_h}' has no saved preference."
                )
            prefs = self._read_model_preferences_unlocked()
            if clean_h not in prefs["harnesses"]:
                raise ValueError(
                    f"Harness '{clean_h}' has no saved model preference."
                )
            removed = prefs["harnesses"].pop(clean_h)
            atomic_write_json(self.model_preferences_file, prefs)
        return {"harness": clean_h, "removed": removed}

    def add_provider(
        self,
        slug: str,
        name: str,
        small: str,
        medium: str,
        large: str,
        kind: str = "local",
        hardware: str = "",
        endpoint: str = "",
        context_window: str = "",
        harnesses: Optional[Sequence[str]] = None,
        models: Optional[Sequence[str]] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        clean_slug = validate_slug(slug, "provider slug")
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Provider name cannot be empty.")
        clean_kind = (kind or "local").strip().lower()
        if clean_kind not in VALID_PROVIDER_KINDS:
            raise ValueError(
                f"Invalid provider kind '{kind}'. Must be one of {sorted(VALID_PROVIDER_KINDS)}."
            )
        clean_endpoint = self._validate_provider_endpoint(endpoint, clean_slug)
        clean_harnesses: List[str] = []
        for h_item in harnesses or []:
            if str(h_item).strip():
                h_norm = harness_adapter(str(h_item).strip()).name
                if h_norm not in clean_harnesses:
                    clean_harnesses.append(h_norm)
        clean_models = [
            normalize_model(str(m), f"provider '{clean_slug}' models")
            for m in (models or [])
            if str(m).strip()
        ]
        tiers = {
            "small": normalize_model(small, f"provider '{clean_slug}' small"),
            "medium": normalize_model(medium, f"provider '{clean_slug}' medium"),
            "large": normalize_model(large, f"provider '{clean_slug}' large"),
        }
        entry: Dict[str, Any] = {
            "slug": clean_slug,
            "name": clean_name,
            "kind": clean_kind,
            "hardware": hardware.strip(),
            "endpoint": clean_endpoint,
            "context_window": context_window.strip(),
            "harnesses": clean_harnesses,
            "models": clean_models,
            "tiers": tiers,
            "notes": notes.strip(),
            "updated_at": now_iso(),
        }
        with self._lock(exclusive=True):
            prefs = self._read_model_preferences_unlocked()
            prefs["providers"][clean_slug] = entry
            atomic_write_json(self.model_preferences_file, prefs)
        return entry

    def remove_provider(self, slug: str) -> Dict[str, Any]:
        clean_slug = validate_slug(slug, "provider slug")
        with self._lock(exclusive=True):
            if not self.model_preferences_file.is_file():
                raise ValueError(
                    f"No model preferences file found at '{self.model_preferences_file}'; "
                    f"provider '{clean_slug}' does not exist."
                )
            prefs = self._read_model_preferences_unlocked()
            if clean_slug not in prefs["providers"]:
                raise ValueError(
                    f"Provider '{clean_slug}' does not exist in model preferences."
                )
            removed = prefs["providers"].pop(clean_slug)
            atomic_write_json(self.model_preferences_file, prefs)
        return {"slug": clean_slug, "removed": removed}

    # ------------------------------------------------------------------
    # Org Graph & Team / Role Scaffolding
    # ------------------------------------------------------------------

    def register_prime(self, conversation_id: str, harness: str = "") -> Dict[str, Any]:
        if harness:
            harness_adapter(harness)
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id cannot be empty for register-prime.")
        iso = now_iso()
        with self._lock(exclusive=True):
            sessions = self._read_sessions_unlocked()
            prev = sessions["agents"].get(PRIME_ID, {})
            sessions["agents"][PRIME_ID] = {
                "conversation_id": cid,
                "last_seen": iso,
                "registered_at": prev.get("registered_at") or iso,
                "status": "active",
            }
            if harness:
                sessions["agents"][PRIME_ID]["harness"] = harness
            self._write_sessions_unlocked(sessions)
            _, agents_by_id, _ = self._scan_state_unlocked()
            return agents_by_id[PRIME_ID]

    def create_team(
        self,
        slug: str,
        name: str = "",
        mission: str = "",
        parent_team: Optional[str] = None,
        default_model: Optional[str] = None,
        workspace_mode: str = "inherit",
        lead_responsibilities: str = "",
        target_repo: str = "",
        blueprint: Optional[str] = None,
        harness: str = "",
        lifespan: str = DEFAULT_TEAM_LIFESPAN,
        project: str = "",
        provider: str = "",
    ) -> Dict[str, Any]:
        clean_slug = validate_slug(slug, "team slug")
        clean_harness = harness_adapter(harness.strip()).name if harness.strip() else ""
        bp_obj = self.get_blueprint(blueprint) if blueprint else None
        clean_bp = bp_obj["slug"] if bp_obj else ""

        clean_name = name.strip() or (f"{bp_obj['name']} ({clean_slug})" if bp_obj else "")
        clean_mission = mission.strip()
        if not clean_name:
            raise ValueError("Team name cannot be empty.")
        if not clean_mission:
            raise ValueError("Team mission cannot be empty.")

        explicit_model = normalize_model(default_model) if default_model is not None else None
        clean_provider = validate_slug(provider, "provider slug") if provider.strip() else ""
        ws = workspace_mode.strip().lower()
        if ws not in VALID_WORKSPACES:
            raise ValueError(
                f"Invalid workspace_mode '{workspace_mode}'. Must be one of {sorted(VALID_WORKSPACES)}."
            )
        clean_lifespan = (lifespan or DEFAULT_TEAM_LIFESPAN).strip().lower()
        if clean_lifespan not in VALID_TEAM_LIFESPANS:
            raise ValueError(
                f"Invalid team lifespan '{lifespan}'. Must be one of {sorted(VALID_TEAM_LIFESPANS)}."
            )
        clean_project = validate_slug(project, "project slug") if (project or "").strip() else ""

        clean_parent = validate_slug(parent_team, "parent_team") if parent_team else None
        clean_target_repo = (target_repo or "").strip()
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, _, sessions = self._scan_state_unlocked()
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)
            if clean_slug in teams_by_slug:
                raise ValueError(f"Team '{clean_slug}' already exists.")
            if clean_project and clean_project not in projects_by_slug:
                raise ValueError(f"Project '{clean_project}' does not exist.")

            stale_keys = [
                k for k in sessions["agents"] if k.startswith(f"{clean_slug}/")
            ]
            if stale_keys:
                for k in stale_keys:
                    sessions["agents"].pop(k, None)
                self._write_sessions_unlocked(sessions)

            parent_target_repo = ""
            parent_project = ""
            if clean_parent:
                parent_obj = teams_by_slug.get(clean_parent)
                if not parent_obj:
                    raise ValueError(f"Parent team '{clean_parent}' does not exist.")
                parent_abs = self._abs_from_rel(parent_obj["hive_path"])
                team_dir = parent_abs / "teams" / clean_slug
                layer = parent_obj["layer"] + 1
                parent_target_repo = parent_obj.get("target_repo", "")
                parent_project = parent_obj.get("project", "")
            else:
                team_dir = self.hive_dir / clean_slug
                layer = 1

            hive_rel = self._rel_posix(team_dir)
            (team_dir / "teams").mkdir(parents=True, exist_ok=True)
            (team_dir / "teams" / ".gitkeep").touch(exist_ok=True)

            effective_project = clean_project or parent_project
            proj_target_repo = (
                projects_by_slug[effective_project]["effective_target_path"]
                if effective_project and effective_project in projects_by_slug
                else ""
            )
            display_target_repo = clean_target_repo or proj_target_repo or parent_target_repo
            target_repo_display = (
                display_target_repo
                if display_target_repo
                else "Local ULTRON Repository (default)"
            )
            parent_display = clean_parent or f"{PRIME_ID} (Layer 1 root)"

            if bp_obj:
                bp_dir = Path(bp_obj["blueprint_path"])
                team_tmpl_text = (bp_dir / "team_agents.md.tmpl").read_text(encoding="utf-8")
            else:
                team_tmpl_text = self._load_template("team_agents.md.tmpl")

            team_agents_md = render_template(
                team_tmpl_text,
                {
                    "TEAM_NAME": clean_name,
                    "TEAM_MISSION": clean_mission,
                    "TEAM_SLUG": clean_slug,
                    "PARENT_TEAM_DISPLAY": parent_display,
                    "HIVE_PATH": hive_rel,
                    "TARGET_REPO_DISPLAY": target_repo_display,
                },
            )
            team_agents_path = team_dir / "AGENTS.md"
            if not team_agents_path.exists():
                team_agents_path.write_text(team_agents_md, encoding="utf-8")

            if explicit_model is not None:
                model = explicit_model
                tier_map: Optional[Dict[str, str]] = None
            elif clean_provider:
                if not self.model_preferences_file.is_file():
                    raise ValueError(
                        f"Provider '{clean_provider}' requested, but '{self.model_preferences_file}' "
                        f"does not exist. Register it first with 'add-provider'."
                    )
                prefs = self._read_model_preferences_unlocked()
                prov_obj = prefs["providers"].get(clean_provider)
                if not prov_obj:
                    raise ValueError(
                        f"Provider '{clean_provider}' not found in '{self.model_preferences_file}'."
                    )
                effective_harness = clean_harness or resolve_harness_or_blank(None, self)
                if (
                    prov_obj["harnesses"]
                    and effective_harness
                    and effective_harness not in prov_obj["harnesses"]
                ):
                    raise ValueError(
                        f"Provider '{clean_provider}' does not support harness '{effective_harness}' "
                        f"(supported: {prov_obj['harnesses']})."
                    )
                tier_map = prov_obj["tiers"]
                model = tier_map["medium"]
            else:
                effective_harness = clean_harness or resolve_harness_or_blank(None, self)
                prefs = self._read_model_preferences_unlocked()
                if effective_harness and effective_harness in prefs["harnesses"]:
                    tier_map = prefs["harnesses"][effective_harness]
                    model = tier_map["medium"]
                else:
                    tier_map = None
                    model = DEFAULT_MODEL
                    harness_label = effective_harness or "<current harness>"
                    print(
                        f"[ULTRON] Notice: No model preferences saved for harness '{harness_label}'; "
                        f"roles defaulted to 'inherit'. Configure per-harness tier defaults with "
                        f"`python3 ultron/core/core.py set-model-pref {harness_label} --small <m> --medium <m> --large <m>`.",
                        file=sys.stderr,
                    )

            team_manifest: Dict[str, Any] = {
                "blueprint": clean_bp,
                "campaign": "off",
                "created_at": iso,
                "default_model": model,
                "hive_path": hive_rel,
                "layer": layer,
                "mission": clean_mission,
                "name": clean_name,
                "parent_team": clean_parent,
                "slug": clean_slug,
                "target_repo": clean_target_repo,
                "updated_at": iso,
                "workspace_mode": ws,
            }
            if clean_lifespan != DEFAULT_TEAM_LIFESPAN:
                team_manifest["lifespan"] = clean_lifespan
            if clean_project:
                team_manifest["project"] = clean_project
            if clean_harness:
                team_manifest["harness"] = clean_harness
            atomic_write_json(team_dir / "team.json", team_manifest)

            if bp_obj:
                bp_dir = Path(bp_obj["blueprint_path"])
                for r_spec in bp_obj["roles"]:
                    r_slug = r_spec["role"]
                    r_dir = team_dir / "roles" / r_slug
                    r_rel = self._rel_posix(r_dir)
                    r_ws_rel = self._rel_posix(r_dir / "workspace")
                    (r_dir / "workspace").mkdir(parents=True, exist_ok=True)
                    (r_dir / "workspace" / ".gitkeep").touch(exist_ok=True)

                    r_id = f"{clean_slug}/{r_slug}"
                    r_title = r_spec["title"]
                    if r_slug == "lead" and lead_responsibilities.strip():
                        r_resp = lead_responsibilities.strip()
                    else:
                        r_resp = r_spec["responsibilities"]

                    r_tmpl_text = (bp_dir / r_spec["template"]).read_text(encoding="utf-8")
                    r_md = render_template(
                        r_tmpl_text,
                        {
                            "ROLE_TITLE": r_title,
                            "AGENT_ID": r_id,
                            "TEAM_NAME": clean_name,
                            "TEAM_SLUG": clean_slug,
                            "ROLE_SLUG": r_slug,
                            "ROLE_WORKSPACE_PATH": r_ws_rel,
                            "RESPONSIBILITIES": r_resp,
                        },
                    )
                    r_agents_path = r_dir / "AGENTS.md"
                    if not r_agents_path.exists():
                        r_agents_path.write_text(with_role_context_import(r_md), encoding="utf-8")

                    r_model = tier_map[r_spec["recommended_tier"]] if tier_map else model
                    r_manifest: Dict[str, Any] = {
                        "agent_id": r_id,
                        "mcp_tools": bool(r_spec["mcp_tools"]),
                        "model": r_model,
                        "registered_at": iso,
                        "responsibilities": r_resp,
                        "role": r_slug,
                        "role_path": r_rel,
                        "team_slug": clean_slug,
                        "title": r_title,
                        "write_tools": bool(r_spec["write_tools"]),
                    }
                    atomic_write_json(r_dir / "role.json", r_manifest)
            else:
                lead_dir = team_dir / "roles" / "lead"
                lead_rel = self._rel_posix(lead_dir)
                lead_ws_rel = self._rel_posix(lead_dir / "workspace")
                (lead_dir / "workspace").mkdir(parents=True, exist_ok=True)
                (lead_dir / "workspace" / ".gitkeep").touch(exist_ok=True)

                lead_id = f"{clean_slug}/lead"
                lead_title = f"{clean_name} Team Leader"
                lead_resp = (
                    lead_responsibilities.strip()
                    or f"Coordinate internal execution for '{clean_name}' ({clean_slug}) and serve as sole external communication bridge along the ULTRON hierarchy."
                )
                lead_role_md = render_template(
                    self._load_template("lead_role.md.tmpl"),
                    {
                        "ROLE_TITLE": lead_title,
                        "AGENT_ID": lead_id,
                        "TEAM_NAME": clean_name,
                        "TEAM_SLUG": clean_slug,
                        "ROLE_WORKSPACE_PATH": lead_ws_rel,
                        "RESPONSIBILITIES": lead_resp,
                    },
                )
                lead_agents_path = lead_dir / "AGENTS.md"
                if not lead_agents_path.exists():
                    lead_agents_path.write_text(with_role_context_import(lead_role_md), encoding="utf-8")

                role_manifest = {
                    "agent_id": lead_id,
                    "mcp_tools": True,
                    "model": model,
                    "registered_at": iso,
                    "responsibilities": lead_resp,
                    "role": "lead",
                    "role_path": lead_rel,
                    "team_slug": clean_slug,
                    "title": lead_title,
                    "write_tools": True,
                }
                atomic_write_json(lead_dir / "role.json", role_manifest)

            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_slug]

    def add_role(
        self,
        team_slug: str,
        role: str,
        title: str,
        responsibilities: str,
        model: Optional[str] = None,
        write_tools: bool = True,
        mcp_tools: bool = True,
        target_repo: str = "",
        harness: str = "",
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        clean_role = validate_role_slug(role)
        if clean_role == "lead":
            raise ValueError("Role 'lead' is automatically created with every team.")
        clean_title = title.strip()
        clean_resp = responsibilities.strip()
        if not clean_title:
            raise ValueError("Role title cannot be empty.")
        if not clean_resp:
            raise ValueError("Role responsibilities cannot be empty.")
        clean_harness = harness_adapter(harness.strip()).name if (harness or "").strip() else ""

        clean_target_repo = (target_repo or "").strip()
        aid = f"{clean_team}/{clean_role}"
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            if aid in agents_by_id:
                raise ValueError(f"Role '{aid}' already exists.")

            if aid in sessions["agents"]:
                sessions["agents"].pop(aid, None)
                self._write_sessions_unlocked(sessions)

            chosen_model = normalize_model(model or team_obj.get("default_model") or DEFAULT_MODEL)

            team_dir = self._abs_from_rel(team_obj["hive_path"])
            role_dir = team_dir / "roles" / clean_role
            role_rel = self._rel_posix(role_dir)
            ws_rel = self._rel_posix(role_dir / "workspace")

            (role_dir / "workspace").mkdir(parents=True, exist_ok=True)
            (role_dir / "workspace" / ".gitkeep").touch(exist_ok=True)

            member_md = render_template(
                self._load_template("member_role.md.tmpl"),
                {
                    "ROLE_TITLE": clean_title,
                    "AGENT_ID": aid,
                    "TEAM_NAME": team_obj["name"],
                    "TEAM_SLUG": clean_team,
                    "ROLE_SLUG": clean_role,
                    "ROLE_WORKSPACE_PATH": ws_rel,
                    "RESPONSIBILITIES": clean_resp,
                },
            )
            role_agents_path = role_dir / "AGENTS.md"
            if not role_agents_path.exists():
                role_agents_path.write_text(with_role_context_import(member_md), encoding="utf-8")

            role_manifest: Dict[str, Any] = {
                "agent_id": aid,
                "mcp_tools": bool(mcp_tools),
                "model": chosen_model,
                "registered_at": iso,
                "responsibilities": clean_resp,
                "role": clean_role,
                "role_path": role_rel,
                "team_slug": clean_team,
                "title": clean_title,
                "write_tools": bool(write_tools),
            }
            if clean_target_repo:
                role_manifest["target_repo"] = clean_target_repo
            if clean_harness:
                role_manifest["harness"] = clean_harness
            atomic_write_json(role_dir / "role.json", role_manifest)

            # Update team.json updated_at
            t_manifest_path = team_dir / "team.json"
            t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
            t_manifest["updated_at"] = iso
            atomic_write_json(t_manifest_path, t_manifest)

            _, agents_after, _ = self._scan_state_unlocked()
            return agents_after[aid]

    def set_target_repo(
        self,
        team_slug: str,
        target_repo: str = "",
        role: Optional[str] = None,
        cascade: bool = False,
    ) -> Dict[str, Any]:
        """Set or clear the external target repository for a team (optionally cascading) or a specific role."""
        clean_team = validate_slug(team_slug, "team slug")
        clean_role = validate_role_slug(role) if role else None
        clean_target = (target_repo or "").strip()
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            if clean_role:
                if cascade:
                    raise ValueError("--cascade cannot be combined with --role.")
                aid = f"{clean_team}/{clean_role}"
                role_obj = agents_by_id.get(aid)
                if not role_obj:
                    raise ValueError(f"Role '{aid}' does not exist.")
                role_dir = self._abs_from_rel(role_obj["role_path"])
                r_manifest_path = role_dir / "role.json"
                r_manifest = json.loads(r_manifest_path.read_text(encoding="utf-8"))
                if clean_target:
                    r_manifest["target_repo"] = clean_target
                else:
                    r_manifest.pop("target_repo", None)
                atomic_write_json(r_manifest_path, r_manifest)
                _, agents_after, _ = self._scan_state_unlocked()
                return agents_after[aid]

            target_slugs = (
                [clean_team, *self._get_descendant_slugs(teams_by_slug, clean_team)]
                if cascade
                else [clean_team]
            )
            for t_slug in target_slugs:
                t_dir = self._abs_from_rel(teams_by_slug[t_slug]["hive_path"])
                t_manifest_path = t_dir / "team.json"
                t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                t_manifest["target_repo"] = clean_target
                t_manifest["updated_at"] = iso
                atomic_write_json(t_manifest_path, t_manifest)

            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def set_team_harness(
        self, team_slug: str, harness: str = "", role: Optional[str] = None
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        clean_harness = harness_adapter(harness.strip()).name if (harness or "").strip() else ""
        clean_role = validate_role_slug(role) if role else None
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            if team_obj["status"] == "active":
                raise ValueError(f"Team '{clean_team}' is active. Run stop-team before changing its harness.")
            if clean_role:
                role_match = next(
                    (r for r in team_obj["roles"] if r["role"] == clean_role), None
                )
                if not role_match:
                    raise ValueError(
                        f"Role '{clean_role}' does not exist in team '{clean_team}'."
                    )
                role_manifest_path = self._abs_from_rel(role_match["role_path"]) / "role.json"
                role_manifest = json.loads(role_manifest_path.read_text(encoding="utf-8"))
                if clean_harness:
                    role_manifest["harness"] = clean_harness
                else:
                    role_manifest.pop("harness", None)
                role_manifest["updated_at"] = iso
                atomic_write_json(role_manifest_path, role_manifest)
                _, agents_after, _ = self._scan_state_unlocked()
                return agents_after[f"{clean_team}/{clean_role}"]

            manifest_path = self._abs_from_rel(team_obj["hive_path"]) / "team.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if clean_harness:
                manifest["harness"] = clean_harness
            else:
                manifest.pop("harness", None)
            manifest["updated_at"] = iso
            atomic_write_json(manifest_path, manifest)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def set_model(
        self,
        team_slug: str,
        model: str = "",
        role: Optional[str] = None,
        clear: bool = False,
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        clean_role = validate_role_slug(role) if role else None
        if clear and not clean_role:
            raise ValueError("--clear is only supported with --role to reset a role back to the team's default_model.")
        clean_model = "" if clear else normalize_model(model)
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            team_dir = self._abs_from_rel(team_obj["hive_path"])
            if clean_role:
                role_match = next(
                    (r for r in team_obj["roles"] if r["role"] == clean_role), None
                )
                if not role_match:
                    raise ValueError(
                        f"Role '{clean_role}' does not exist in team '{clean_team}'."
                    )
                role_manifest_path = self._abs_from_rel(role_match["role_path"]) / "role.json"
                role_manifest = json.loads(role_manifest_path.read_text(encoding="utf-8"))
                if clear:
                    role_manifest.pop("model", None)
                else:
                    role_manifest["model"] = clean_model
                role_manifest["updated_at"] = iso
                atomic_write_json(role_manifest_path, role_manifest)
                _, agents_after, _ = self._scan_state_unlocked()
                return agents_after[f"{clean_team}/{clean_role}"]

            manifest_path = team_dir / "team.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["default_model"] = clean_model
            manifest["updated_at"] = iso
            atomic_write_json(manifest_path, manifest)
            for r_obj in team_obj["roles"]:
                r_manifest_path = self._abs_from_rel(r_obj["role_path"]) / "role.json"
                r_manifest = json.loads(r_manifest_path.read_text(encoding="utf-8"))
                r_manifest["model"] = clean_model
                r_manifest["updated_at"] = iso
                atomic_write_json(r_manifest_path, r_manifest)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def get_team(self, slug: str) -> Optional[Dict[str, Any]]:
        clean = validate_slug(slug, "team slug")
        with self._lock(exclusive=False):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            return teams_by_slug.get(clean)

    def set_team_lifespan(
        self,
        team_slug: str,
        lifespan: Optional[str] = None,
        archived: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Configure a team's lifespan ('permanent' | 'ephemeral') and optional archived state."""
        clean_team = validate_slug(team_slug, "team slug")
        clean_lifespan: Optional[str] = None
        if lifespan is not None:
            clean_lifespan = lifespan.strip().lower()
            if clean_lifespan not in VALID_TEAM_LIFESPANS:
                raise ValueError(
                    f"Invalid team lifespan '{lifespan}'. Must be one of {sorted(VALID_TEAM_LIFESPANS)}."
                )
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            if archived is True and team_obj["status"] == "active":
                raise ValueError(
                    f"Cannot archive active team '{clean_team}'. Run stop-team first."
                )
            manifest_path = self._abs_from_rel(team_obj["hive_path"]) / "team.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if clean_lifespan is not None:
                if clean_lifespan == DEFAULT_TEAM_LIFESPAN:
                    manifest.pop("lifespan", None)
                else:
                    manifest["lifespan"] = clean_lifespan
            if archived is True:
                manifest["archived"] = True
            elif archived is False:
                manifest.pop("archived", None)
            manifest["updated_at"] = iso
            atomic_write_json(manifest_path, manifest)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def set_team_project(
        self,
        team_slug: str,
        project_slug: str = "",
        cascade: bool = False,
    ) -> Dict[str, Any]:
        """Bind or clear a team's project (optionally cascading to descendant child teams)."""
        clean_team = validate_slug(team_slug, "team slug")
        clean_project = (
            validate_slug(project_slug, "project slug")
            if (project_slug or "").strip()
            else ""
        )
        iso = now_iso()

        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")
            if clean_project and clean_project not in projects_by_slug:
                raise ValueError(f"Project '{clean_project}' does not exist.")

            target_slugs = (
                [clean_team, *self._get_descendant_slugs(teams_by_slug, clean_team)]
                if cascade
                else [clean_team]
            )
            for t_slug in target_slugs:
                t_dir = self._abs_from_rel(teams_by_slug[t_slug]["hive_path"])
                t_manifest_path = t_dir / "team.json"
                t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                if clean_project:
                    t_manifest["project"] = clean_project
                else:
                    t_manifest.pop("project", None)
                t_manifest["updated_at"] = iso
                atomic_write_json(t_manifest_path, t_manifest)

            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def list_teams(
        self,
        status: Optional[str] = None,
        project: Optional[str] = None,
        lifespan: Optional[str] = None,
        include_archived: bool = False,
        archived_only: bool = False,
    ) -> List[Dict[str, Any]]:
        if status:
            st = status.strip().lower()
            if st not in VALID_TEAM_STATUSES:
                raise ValueError(f"Invalid status '{status}'.")
        else:
            st = None

        clean_project = (
            validate_slug(project, "project slug") if (project or "").strip() else None
        )
        clean_lifespan: Optional[str] = None
        if lifespan:
            clean_lifespan = lifespan.strip().lower()
            if clean_lifespan not in VALID_TEAM_LIFESPANS:
                raise ValueError(f"Invalid team lifespan '{lifespan}'.")

        with self._lock(exclusive=False):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            teams: List[Dict[str, Any]] = []
            for t in teams_by_slug.values():
                if archived_only:
                    if not t.get("archived", False):
                        continue
                elif not include_archived and t.get("archived", False):
                    continue
                if st is not None and t["status"] != st:
                    continue
                if clean_project is not None and t.get("project") != clean_project:
                    continue
                if clean_lifespan is not None and t.get("lifespan") != clean_lifespan:
                    continue
                teams.append(t)
            teams.sort(key=lambda item: (item["layer"], item["slug"]))
            return teams

    def get_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        aid = normalize_agent_id(agent_id)
        with self._lock(exclusive=False):
            _, agents_by_id, _ = self._scan_state_unlocked()
            return agents_by_id.get(aid)

    def list_agents(
        self, team_slug: Optional[str] = None, status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        clean_team = validate_slug(team_slug, "team slug") if team_slug else None
        if status:
            st = status.strip().lower()
            if st not in VALID_AGENT_STATUSES:
                raise ValueError(f"Invalid status '{status}'.")
        else:
            st = None

        with self._lock(exclusive=False):
            _, agents_by_id, _ = self._scan_state_unlocked()
            items = [
                a
                for a in agents_by_id.values()
                if (clean_team is None or a["team_slug"] == clean_team)
                and (st is None or a["status"] == st)
            ]
            items.sort(
                key=lambda r: (
                    0 if r["agent_id"] == PRIME_ID else 1,
                    r["team_slug"] or "",
                    0 if r["role"] == "lead" else 1,
                    r["role"],
                )
            )
            return items

    # ------------------------------------------------------------------
    # Lifecycle Operations: Directory, Render-Spawn, Activate, Disable, Remove
    # ------------------------------------------------------------------

    def set_campaign(self, team_slug: str, state: str) -> Dict[str, Any]:
        """Set team campaign mode ('active' or 'off') for safety cron activation."""
        clean_team = validate_slug(team_slug, "team slug")
        st = state.strip().lower()
        if st in ("on", "active", "true", "1"):
            target_state = "active"
        elif st in ("off", "inactive", "false", "0"):
            target_state = "off"
        else:
            raise ValueError(f"Invalid campaign state '{state}'. Expected 'on' or 'off'.")

        with self._lock(exclusive=True):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team_obj = teams_by_slug.get(clean_team)
            if not team_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            manifest_path = self._abs_from_rel(team_obj["hive_path"]) / "team.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["campaign"] = target_state
            manifest["updated_at"] = now_iso()
            atomic_write_json(manifest_path, manifest)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    def directory(
        self,
        agent_id: Optional[str] = None,
        team_slug: Optional[str] = None,
        owns: Optional[str] = None,
        include_all: bool = False,
        no_probe: bool = False,
    ) -> Any:
        with self._lock(exclusive=False):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()

        clean_aid = normalize_agent_id(agent_id) if agent_id else None
        if clean_aid and clean_aid not in agents_by_id:
            raise ValueError(f"Agent '{clean_aid}' is not registered.")

        clean_team = validate_slug(team_slug, "team slug") if team_slug else None
        clean_owns = owns.strip().lower() if owns else None

        liveness_map: Dict[str, str] = {}
        probe_error: Optional[str] = None
        if not no_probe:
            try:
                probe_res = self.probe_liveness(team_slug=clean_team)
                for a_id, p_info in probe_res.get("agents", {}).items():
                    liveness_map[a_id] = p_info.get("state", "unknown")
            except Exception as exc:
                probe_error = str(exc)

        prime_info = agents_by_id.get(PRIME_ID)

        results: List[Dict[str, Any]] = []

        for aid, agent in agents_by_id.items():
            t_slug = agent.get("team_slug")
            team = teams_by_slug.get(t_slug) if t_slug else None

            if clean_aid and aid != clean_aid:
                continue
            if clean_team and t_slug != clean_team:
                continue
            if team and team.get("archived", False) and not clean_aid and not clean_team:
                continue
            if not include_all and not clean_aid and agent.get("status") != "active":
                continue

            if clean_owns:
                charter_texts = [
                    agent.get("responsibilities", ""),
                    agent.get("title", ""),
                ]
                if team:
                    charter_texts.append(team.get("mission", ""))
                matched = any(clean_owns in txt.lower() for txt in charter_texts)
                if not matched:
                    continue

            superior: Optional[str] = None
            superior_status: Optional[str] = None
            superior_disabled: bool = False
            fallback_to_prime: bool = False
            prime_fallback: Optional[Dict[str, Any]] = None

            if aid == PRIME_ID:
                superior = "user"
                superior_status = "active"
                campaign = "off"
            elif agent["role"] == "lead":
                campaign = team.get("campaign", "off") if team else "off"
                if team and team.get("parent_team"):
                    parent_lead = f"{team['parent_team']}/lead"
                    parent_agent = agents_by_id.get(parent_lead)
                    superior = parent_lead
                    superior_status = parent_agent.get("status") if parent_agent else "disabled"
                    superior_disabled = bool(superior_status != "active")
                    fallback_to_prime = superior_disabled
                    prime_fallback = prime_info if fallback_to_prime else None
                else:
                    superior = PRIME_ID
                    prime_status = prime_info.get("status") if prime_info else "disabled"
                    superior_status = prime_status
                    superior_disabled = bool(prime_status != "active")
                    fallback_to_prime = False
                    prime_fallback = prime_info if superior_disabled else None
            else:
                campaign = team.get("campaign", "off") if team else "off"
                lead_id = f"{t_slug}/lead"
                lead_agent = agents_by_id.get(lead_id)
                superior = lead_id
                superior_status = lead_agent.get("status") if lead_agent else "disabled"
                superior_disabled = bool(superior_status != "active")
                fallback_to_prime = superior_disabled
                prime_fallback = prime_info if fallback_to_prime else None

            if agent.get("status") == "active":
                if aid == PRIME_ID:
                    running = "alive"
                else:
                    running = liveness_map.get(aid, "unknown")
            else:
                running = "gone"

            entry = {
                "agent_id": aid,
                "team": t_slug or ("HQ" if aid == PRIME_ID else None),
                "role": agent.get("role", "prime" if aid == PRIME_ID else "unknown"),
                "title": agent.get("title", ""),
                "harness": agent.get("harness", "") or (self.get_prime_harness() if aid == PRIME_ID else ""),
                "swarm_name": swarm_name_for(aid),
                "status": agent.get("status", "disabled"),
                "campaign": campaign,
                "running": running,
                "superior": superior,
                "superior_status": superior_status,
                "superior_disabled": superior_disabled,
                "fallback_to_prime": fallback_to_prime,
                "prime_fallback": prime_fallback,
                "parent_disabled_warning": superior_disabled,
                "mission": team.get("mission", "") if team else "",
                "responsibilities": agent.get("responsibilities", ""),
                "probe_error": probe_error,
            }
            results.append(entry)

        results.sort(
            key=lambda r: (
                0 if r["agent_id"] == PRIME_ID else 1,
                r["team"] or "",
                0 if r["role"] == "lead" else 1,
                r["role"],
            )
        )

        if clean_aid:
            return results[0]
        return results

    def render_spawn(
        self,
        team_slug: str,
        role: Optional[str] = None,
        mission_brief: str = "",
        harness: Optional[str] = None,
        worktree_overrides: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        clean_team = validate_slug(team_slug, "team slug")
        clean_role = validate_role_slug(role) if role else None
        if harness:
            harness_adapter(harness)

        with self._lock(exclusive=False):
            teams_by_slug, _, _ = self._scan_state_unlocked()
            team = teams_by_slug.get(clean_team)
            if not team:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            layer = team["layer"]
            lineage_slugs: List[str] = team["lineage"]
            lineage_display = " -> ".join([PRIME_ID, *lineage_slugs])
            default_harness = harness or team.get("harness") or "antigravity"
            all_team_harnesses = {
                (r.get("raw_harness") or default_harness) for r in team["roles"]
            }
            team_is_mixed = len(all_team_harnesses) > 1

            role_objs = [
                r
                for r in team["roles"]
                if clean_role is None or r["role"] == clean_role
            ]
            if not role_objs:
                target = f"{clean_team}/{clean_role}" if clean_role else clean_team
                raise ValueError(f"No roles found for '{target}'.")

            charter_blocks: List[str] = []
            for anc_slug in lineage_slugs:
                anc = teams_by_slug[anc_slug]
                anc_dir = self._abs_from_rel(anc["hive_path"])
                anc_agents_file = anc_dir / "AGENTS.md"
                if anc_agents_file.is_file():
                    content = anc_agents_file.read_text(encoding="utf-8").strip()
                    charter_blocks.append(
                        f"### [{anc['slug']}] (`{anc['hive_path']}/AGENTS.md`)\n{content}"
                    )
            inherited_charters = (
                "\n\n".join(charter_blocks) if charter_blocks else "(No team charters found)"
            )
            projects_by_slug = self._scan_projects_unlocked(teams_by_slug)
            bound_proj = projects_by_slug.get(team.get("project") or "")
            proj_lineage = set(bound_proj["lineage"]) if bound_proj else set()
            team_lineage_set = set(lineage_slugs)
            all_decisions = self._load_all_decisions_unlocked()
            relevant_decisions = [
                d
                for d in all_decisions
                if d["review_status"] != "overruled"
                and (
                    d["scope"] == "global"
                    or (d["scope"] == "project" and d["project_slug"] in proj_lineage)
                    or (d["scope"] == "team" and d["team_slug"] in team_lineage_set)
                )
            ]
            project_decisions_block = self._format_spawn_context_block(
                bound_proj, relevant_decisions
            )
            all_threads = self._load_all_threads_unlocked()

        specs: List[Dict[str, Any]] = []

        for r in role_objs:
            aid = r["agent_id"]
            r_slug = r["role"]
            role_dir = self._abs_from_rel(r["role_path"])
            role_ws_rel = self._rel_posix(role_dir / "workspace")
            role_agents_path = role_dir / "AGENTS.md"
            role_charter = (
                role_agents_path.read_text(encoding="utf-8").strip()
                if role_agents_path.is_file()
                else r["responsibilities"]
            )

            if r_slug == "lead":
                routing_summary = (
                    f"- **Role Type:** Team Leader (`{aid}`)\n"
                    f"- **Report & Escalate UP to your superior:** query `directory {aid}`, or escalate to `{PRIME_ID}` if disabled.\n"
                    f"- **Orchestrate Within Your Team:** discover active teammates with `directory --team {clean_team}`.\n"
                    f"- **Cross-Team & Hierarchy Routing:** Doorbell any other team's lead directly. Reach another team's specialists through their lead. Find owners with `directory --owns <text>`. Query `directory` each time you route; never rely on an earlier answer.\n"
                    f"- **Cross-Team Board Rule:** Use `--visibility team --team {clean_team} --with-team <other-team>` for parent/child handoffs."
                )
            else:
                routing_summary = (
                    f"- **Role Type:** Specialist (`{aid}`)\n"
                    f"- **Collaborate Directly Within Your Team:** discover active teammates with `directory --team {clean_team}` (post on `--visibility team --team {clean_team}` and doorbell the next peer in your workflow directly).\n"
                    f"- **Escalate Blockers & Route External Comms Through Team Lead:** `{clean_team}/lead` (posting a global lesson on the ULTRON board is allowed and does not count as cross-team messaging).\n"
                    f"- **Strict External Boundary:** Never doorbell external teams or `{PRIME_ID}` directly."
                )

            wt = worktree_overrides.get(r_slug) if worktree_overrides else None
            if wt:
                effective_target_abs = str(wt["effective_target_abs"])
                effective_target_repo = r.get("target_repo") or effective_target_abs
            else:
                effective_target_abs = r.get("target_repo_abs") or ""
                effective_target_repo = r.get("target_repo") or ""

            role_adapter = harness_adapter(r.get("raw_harness") or default_harness)
            active_context_digest = self._build_active_context_digest(aid, all_threads)
            ctx: Dict[str, Any] = {
                "agent_id": aid,
                "role": r,
                "team": team,
                "team_slug": clean_team,
                "layer": layer,
                "lineage_display": lineage_display,
                "role_dir": role_dir,
                "role_workspace_rel": role_ws_rel,
                "role_charter": role_charter,
                "inherited_charters": inherited_charters,
                "active_context_digest": active_context_digest,
                "project_decisions_block": project_decisions_block,
                "routing_summary": routing_summary,
                "read_only": not bool(r["write_tools"]),
                "target_repo": effective_target_repo,
                "target_repo_abs": effective_target_abs,
                "mission_brief": mission_brief.strip(),
                "team_is_mixed": team_is_mixed,
            }
            if wt:
                ctx["worktree_path"] = str(wt["worktree_path"])
                ctx["worktree_branch"] = str(wt["worktree_branch"])
                ctx["worktree_repo"] = str(wt["worktree_repo"])
                if wt.get("git_common_dir"):
                    ctx["worktree_git_common_dir"] = str(wt["git_common_dir"])
            spec = role_adapter.build_spec(self, ctx)
            if wt:
                spec["worktree_path"] = str(wt["worktree_path"])
                spec["worktree_branch"] = str(wt["worktree_branch"])
                spec["worktree_repo"] = str(wt["worktree_repo"])
            if team_is_mixed:
                spec["harness"] = role_adapter.name
            specs.append(spec)
        return specs

    def activate_agent(
        self,
        agent_id: str,
        conversation_id: str,
        allow_detached: bool = False,
    ) -> Dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        if aid == PRIME_ID:
            return self.register_prime(conversation_id)
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id cannot be empty.")

        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            a_obj = agents_by_id.get(aid)
            if not a_obj:
                raise ValueError(f"Agent '{aid}' does not exist.")
            t_slug = a_obj["team_slug"]
            t_obj = teams_by_slug[t_slug]

            if t_obj["parent_team"] and not allow_detached:
                parent_obj = teams_by_slug.get(t_obj["parent_team"])
                if not parent_obj or parent_obj["status"] != "active":
                    raise ValueError(
                        f"Cannot activate '{aid}': parent team '{t_obj['parent_team']}' is disabled. "
                        f"Activate '{t_obj['parent_team']}' first or pass --allow-detached."
                    )

            if a_obj["role"] != "lead" and not allow_detached:
                lead_obj = agents_by_id.get(f"{t_slug}/lead")
                if not lead_obj or lead_obj["status"] != "active":
                    raise ValueError(
                        f"Cannot activate specialist '{aid}' while Team Lead '{t_slug}/lead' is disabled. "
                        f"Activate '{t_slug}/lead' first (or use activate-team)."
                    )

            if t_obj.get("archived", False):
                t_manifest_path = self._abs_from_rel(t_obj["hive_path"]) / "team.json"
                t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                if t_manifest.pop("archived", None) is not None:
                    t_manifest["updated_at"] = iso
                    atomic_write_json(t_manifest_path, t_manifest)

            sessions["agents"][aid] = {
                "conversation_id": cid,
                "last_seen": iso,
                "status": "active",
            }
            self._write_sessions_unlocked(sessions)
            _, agents_after, _ = self._scan_state_unlocked()
            return agents_after[aid]

    def activate_team(
        self,
        team_slug: str,
        role_uuids: Mapping[str, str],
        allow_detached: bool = False,
        partial: bool = False,
        session_ids: Optional[Mapping[str, str]] = None,
        harness: str = "",
        role_harnesses: Optional[Mapping[str, str]] = None,
        role_worktrees: Optional[Mapping[str, Mapping[str, str]]] = None,
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        if not role_uuids:
            raise ValueError("role_uuids mapping cannot be empty.")

        normalized_map: Dict[str, str] = {}
        for key, uuid_val in role_uuids.items():
            cid = str(uuid_val).strip()
            if not cid:
                raise ValueError(f"Empty doorbell address provided for '{key}'.")
            if "/" in key:
                norm_id = normalize_agent_id(key)
                if norm_id.split("/", 1)[0] != clean_team:
                    raise ValueError(
                        f"Agent '{norm_id}' does not belong to team '{clean_team}'."
                    )
                r_slug = norm_id.split("/", 1)[1]
            else:
                r_slug = validate_role_slug(key)
            normalized_map[r_slug] = cid

        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, _, sessions = self._scan_state_unlocked()
            t_obj = teams_by_slug.get(clean_team)
            if not t_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            if t_obj["parent_team"] and not allow_detached:
                parent_obj = teams_by_slug.get(t_obj["parent_team"])
                if not parent_obj or parent_obj["status"] != "active":
                    raise ValueError(
                        f"Cannot activate team '{clean_team}': parent team '{t_obj['parent_team']}' is disabled. "
                        f"Activate '{t_obj['parent_team']}' first or pass --allow-detached."
                    )

            existing_roles = {r["role"]: r for r in t_obj["roles"]}
            unknown = sorted(set(normalized_map.keys()) - set(existing_roles.keys()))
            if unknown:
                raise ValueError(f"Unknown role(s) for team '{clean_team}': {unknown}")

            lead_will_be_active = (
                "lead" in normalized_map or existing_roles["lead"]["status"] == "active"
            )
            if not lead_will_be_active and not allow_detached:
                raise ValueError(
                    f"Team activation for '{clean_team}' must include a 'lead' doorbell address (or 'lead' must already be active), "
                    f"or pass --allow-detached."
                )

            missing_roles = sorted(
                r_slug
                for r_slug, r_obj in existing_roles.items()
                if r_slug not in normalized_map and r_obj["status"] != "active"
            )
            if missing_roles and not partial:
                raise ValueError(
                    f"Missing doorbell address(es) for role(s) {missing_roles} in team '{clean_team}'. "
                    f"Provide every role's address or pass --partial."
                )

            if t_obj.get("archived", False):
                t_manifest_path = self._abs_from_rel(t_obj["hive_path"]) / "team.json"
                t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                if t_manifest.pop("archived", None) is not None:
                    t_manifest["updated_at"] = iso
                    atomic_write_json(t_manifest_path, t_manifest)

            for r_slug, cid in normalized_map.items():
                entry = {
                    "conversation_id": cid,
                    "last_seen": iso,
                    "status": "active",
                }
                if session_ids and session_ids.get(r_slug):
                    entry["session_id"] = session_ids[r_slug]
                r_harness = (role_harnesses.get(r_slug) if role_harnesses else None) or harness
                if r_harness:
                    entry["harness"] = r_harness
                if r_harness == "antigravity":
                    entry["swarm_name"] = swarm_name_for(f"{clean_team}/{r_slug}")
                if role_worktrees and r_slug in role_worktrees:
                    wt_meta = role_worktrees[r_slug]
                    if wt_meta.get("worktree_path"):
                        entry["worktree_path"] = str(wt_meta["worktree_path"])
                    if wt_meta.get("worktree_branch"):
                        entry["worktree_branch"] = str(wt_meta["worktree_branch"])
                    if wt_meta.get("worktree_repo"):
                        entry["worktree_repo"] = str(wt_meta["worktree_repo"])
                sessions["agents"][f"{clean_team}/{r_slug}"] = entry
            self._write_sessions_unlocked(sessions)
            teams_after, _, _ = self._scan_state_unlocked()
            return teams_after[clean_team]

    @staticmethod
    def _git_run(args: List[str], cwd: Path, timeout: int = 30) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )

    def _resolve_team_worktree_plan(self, team: Mapping[str, Any]) -> Dict[str, Any]:
        clean_team = team["slug"]
        raw_team_target = str(team.get("target_repo_abs") or "").strip()
        team_target_dir = Path(raw_team_target).resolve() if raw_team_target else self.repo_root.resolve()
        if not team_target_dir.is_dir():
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': "
                f"target directory '{team_target_dir}' does not exist."
            )
        top_res = self._git_run(["rev-parse", "--show-toplevel"], cwd=team_target_dir)
        if top_res.returncode != 0 or not top_res.stdout.strip():
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': "
                f"'{team_target_dir}' is not inside a Git repository."
            )
        worktree_repo = Path(top_res.stdout.strip()).resolve()
        head_res = self._git_run(["rev-parse", "--verify", "HEAD"], cwd=worktree_repo)
        if head_res.returncode != 0:
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': "
                f"Git repository '{worktree_repo}' has no commits (unborn HEAD)."
            )
        worktree_path = (self.runtime_dir / "worktrees" / clean_team).resolve()
        branch = f"ultron/{clean_team}"
        gcd_res = self._git_run(["rev-parse", "--git-common-dir"], cwd=worktree_repo)
        raw_gcd = gcd_res.stdout.strip() if gcd_res.returncode == 0 and gcd_res.stdout.strip() else ".git"
        gcd_path = Path(raw_gcd)
        git_common_dir = str(gcd_path.resolve() if gcd_path.is_absolute() else (worktree_repo / gcd_path).resolve())

        role_targets: Dict[str, str] = {}
        for r in team["roles"]:
            r_slug = r["role"]
            raw_r_target = str(r.get("target_repo_abs") or "").strip()
            r_target_dir = Path(raw_r_target).resolve() if raw_r_target else team_target_dir
            if not r_target_dir.is_dir():
                raise ValueError(
                    f"Cannot provision branch worktree for '{r['agent_id']}': "
                    f"target directory '{r_target_dir}' does not exist."
                )
            try:
                subpath = r_target_dir.relative_to(worktree_repo)
            except ValueError as exc:
                raise ValueError(
                    f"Cannot provision branch worktree for team '{clean_team}': "
                    f"role '{r['agent_id']}' targets '{r_target_dir}' outside team Git repository '{worktree_repo}'."
                ) from exc
            effective_target_abs = (worktree_path / subpath) if subpath != Path(".") else worktree_path
            role_targets[r_slug] = str(effective_target_abs)

        return {
            "team_slug": clean_team,
            "worktree_path": str(worktree_path),
            "worktree_branch": branch,
            "worktree_repo": str(worktree_repo),
            "git_common_dir": git_common_dir,
            "role_targets": role_targets,
        }

    def _preflight_worktrees(self, team: Mapping[str, Any]) -> Dict[str, Any]:
        if not shutil.which("git"):
            raise RuntimeError("git executable not found in PATH; required for workspace_mode='branch'.")
        plan = self._resolve_team_worktree_plan(team)
        clean_team = plan["team_slug"]
        wt_path = Path(plan["worktree_path"])
        wt_repo = Path(plan["worktree_repo"])
        branch = plan["worktree_branch"]
        if wt_path.exists():
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': worktree path '{wt_path}' already exists on disk. "
                f"Clean or remove it first (e.g., from a preserved dirty worktree)."
            )
        list_res = self._git_run(["worktree", "list", "--porcelain"], cwd=wt_repo)
        if list_res.returncode != 0:
            raise RuntimeError(
                f"git worktree list failed in '{wt_repo}': {(list_res.stderr or list_res.stdout).strip()}"
            )
        branch_to_wt: Dict[str, str] = {}
        cur_wt = ""
        for line in list_res.stdout.splitlines():
            if line.startswith("worktree "):
                cur_wt = line[len("worktree "):].strip()
            elif line.startswith("branch "):
                ref = line[len("branch "):].strip()
                if cur_wt:
                    branch_to_wt[ref] = cur_wt
            elif not line.strip():
                cur_wt = ""
        full_ref = f"refs/heads/{branch}"
        if full_ref in branch_to_wt:
            existing_wt = branch_to_wt[full_ref]
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': "
                f"branch '{branch}' is already checked out at '{existing_wt}'."
            )
        ref_res = self._git_run(["show-ref", "--verify", "--quiet", full_ref], cwd=wt_repo)
        plan["branch_exists"] = ref_res.returncode == 0
        return plan

    def _provision_team_worktree(self, plan: Mapping[str, Any]) -> Dict[str, Any]:
        clean_team = str(plan["team_slug"])
        wt_path = Path(plan["worktree_path"])
        wt_repo = Path(plan["worktree_repo"])
        branch = str(plan["worktree_branch"])
        branch_exists = bool(plan.get("branch_exists", False))
        wt_path.parent.mkdir(parents=True, exist_ok=True)
        if branch_exists:
            cmd = ["worktree", "add", str(wt_path), branch]
            branch_created = False
        else:
            cmd = ["worktree", "add", "-b", branch, str(wt_path), "HEAD"]
            branch_created = True
        res = self._git_run(cmd, cwd=wt_repo, timeout=60)
        if res.returncode != 0:
            err_detail = (res.stderr or res.stdout).strip()
            raise RuntimeError(
                f"Failed to provision git worktree for team '{clean_team}' at '{wt_path}' "
                f"(branch '{branch}'): {err_detail}"
            )
        return {
            **plan,
            "branch_created": branch_created,
        }

    def _rollback_worktree(self, provisioned: Optional[Mapping[str, Any]]) -> Dict[str, str]:
        if not provisioned:
            return {}
        errors: Dict[str, str] = {}
        clean_team = str(provisioned["team_slug"])
        wt_path = Path(provisioned["worktree_path"])
        wt_repo = Path(provisioned["worktree_repo"])
        branch = str(provisioned["worktree_branch"])
        branch_created = bool(provisioned.get("branch_created", False))
        wt_errs: List[str] = []
        if wt_path.exists():
            rm_res = self._git_run(
                ["worktree", "remove", "--force", str(wt_path)], cwd=wt_repo, timeout=60
            )
            if rm_res.returncode != 0 or wt_path.exists():
                try:
                    if wt_path.exists():
                        shutil.rmtree(wt_path)
                except OSError as exc:
                    wt_errs.append(f"rmtree failed: {exc}")
                self._git_run(["worktree", "prune"], cwd=wt_repo, timeout=30)
        elif wt_repo.is_dir():
            self._git_run(["worktree", "prune"], cwd=wt_repo, timeout=30)
        if branch_created and wt_repo.is_dir():
            br_res = self._git_run(["branch", "-D", branch], cwd=wt_repo, timeout=30)
            if br_res.returncode != 0:
                detail = (br_res.stderr or br_res.stdout).strip()
                if "not found" not in detail.lower():
                    wt_errs.append(f"branch -D '{branch}' failed: {detail}")
        if wt_errs:
            errors[clean_team] = "; ".join(wt_errs)
        try:
            if wt_path.parent.is_dir() and not any(wt_path.parent.iterdir()):
                wt_path.parent.rmdir()
        except OSError:
            pass
        return errors

    def _teardown_team_worktrees(
        self,
        teams_affected: List[str],
        sessions: Mapping[str, Any],
        skip_agent_ids: Set[str],
        force_worktree: bool = False,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
        affected_set = set(teams_affected)
        removed: List[Dict[str, Any]] = []
        preserved_dirty: List[Dict[str, Any]] = []
        errors: Dict[str, str] = {}
        parent_dirs: Set[Path] = set()
        cleared_agent_ids: Set[str] = set()

        # Group by (team_slug, worktree_path) so a shared team worktree is processed once,
        # and skip any team that still has an agent in skip_agent_ids (partial stop failure).
        teams_with_skipped: Set[str] = set()
        grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for aid, entry in sorted(sessions.get("agents", {}).items()):
            if aid == PRIME_ID or "/" not in aid:
                continue
            t_slug = aid.split("/", 1)[0]
            if t_slug not in affected_set:
                continue
            if aid in skip_agent_ids:
                teams_with_skipped.add(t_slug)
            wt_path_str = str(entry.get("worktree_path") or "").strip()
            if not wt_path_str:
                continue
            key = (t_slug, wt_path_str)
            grp = grouped.setdefault(
                key,
                {
                    "team_slug": t_slug,
                    "worktree_path": wt_path_str,
                    "worktree_branch": str(entry.get("worktree_branch") or "").strip(),
                    "worktree_repo": str(entry.get("worktree_repo") or "").strip(),
                    "agent_ids": [],
                },
            )
            grp["agent_ids"].append(aid)

        for (t_slug, wt_path_str), grp in sorted(grouped.items()):
            if t_slug in teams_with_skipped:
                continue
            wt_branch = grp["worktree_branch"]
            wt_repo_str = grp["worktree_repo"]
            wt_path = Path(wt_path_str)
            wt_repo = Path(wt_repo_str) if wt_repo_str else self.repo_root
            parent_dirs.add(wt_path.parent)

            if not wt_path.exists():
                if wt_repo.is_dir():
                    self._git_run(["worktree", "prune"], cwd=wt_repo, timeout=30)
                cleared_agent_ids.update(grp["agent_ids"])
                continue

            st_res = self._git_run(["status", "--porcelain"], cwd=wt_path, timeout=30)
            is_clean = st_res.returncode == 0 and not st_res.stdout.strip()
            if is_clean:
                rm_res = self._git_run(["worktree", "remove", str(wt_path)], cwd=wt_repo, timeout=60)
                if rm_res.returncode != 0:
                    errors[t_slug] = (rm_res.stderr or rm_res.stdout).strip() or f"git worktree remove exited {rm_res.returncode}"
                else:
                    cleared_agent_ids.update(grp["agent_ids"])
                    removed.append({
                        "team_slug": t_slug,
                        "worktree_path": wt_path_str,
                        "worktree_branch": wt_branch,
                        "worktree_repo": wt_repo_str,
                    })
            else:
                reason = (
                    "uncommitted or untracked changes"
                    if st_res.returncode == 0
                    else f"git status failed: {(st_res.stderr or st_res.stdout).strip() or f'exit {st_res.returncode}'}"
                )
                if force_worktree:
                    rm_res = self._git_run(["worktree", "remove", "--force", str(wt_path)], cwd=wt_repo, timeout=60)
                    if rm_res.returncode != 0:
                        errors[t_slug] = (rm_res.stderr or rm_res.stdout).strip() or f"git worktree remove --force exited {rm_res.returncode}"
                    else:
                        cleared_agent_ids.update(grp["agent_ids"])
                        removed.append({
                            "team_slug": t_slug,
                            "worktree_path": wt_path_str,
                            "worktree_branch": wt_branch,
                            "worktree_repo": wt_repo_str,
                            "forced": True,
                        })
                else:
                    preserved_dirty.append({
                        "team_slug": t_slug,
                        "worktree_path": wt_path_str,
                        "worktree_branch": wt_branch,
                        "worktree_repo": wt_repo_str,
                        "reason": reason,
                    })

        if cleared_agent_ids:
            with self._lock(exclusive=True):
                cur_sessions = self._read_sessions_unlocked()
                changed = False
                for aid in cleared_agent_ids:
                    a_entry = cur_sessions.get("agents", {}).get(aid)
                    if isinstance(a_entry, dict):
                        for wt_key in ("worktree_path", "worktree_branch", "worktree_repo"):
                            if a_entry.pop(wt_key, None) is not None:
                                changed = True
                if changed:
                    self._write_sessions_unlocked(cur_sessions)

        for p_dir in parent_dirs:
            try:
                if p_dir.is_dir() and not any(p_dir.iterdir()):
                    p_dir.rmdir()
            except OSError:
                pass

        return removed, preserved_dirty, errors

    def spawn_team(
        self, team_slug: str, mission_brief: str = "", harness: Optional[str] = None
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        team = self.get_team(clean_team)
        if not team:
            raise ValueError(f"Team '{clean_team}' does not exist.")
        default_harness = resolve_harness(harness or team["harness"] or None, self)
        if team["status"] == "active":
            raise ValueError(f"Team '{clean_team}' is already active. Run stop-team first.")
        if team["parent_team"]:
            parent = self.get_team(team["parent_team"])
            if not parent or parent["status"] != "active":
                raise ValueError(
                    f"Cannot spawn team '{clean_team}': parent team '{team['parent_team']}' is not active."
                )

        role_harness_map = {
            r["role"]: (r.get("raw_harness") or default_harness) for r in team["roles"]
        }
        prime_harness = self.get_prime_harness()
        for h_name in sorted(set(role_harness_map.values())):
            h_adapter = harness_adapter(h_name)
            if prime_harness and prime_harness != h_adapter.name and not h_adapter.launches_from_cli:
                raise ValueError(
                    f"ULTRON PRIME runs on '{prime_harness}', which cannot launch '{h_adapter.name}' sessions. "
                    f"Only a Prime on '{h_adapter.name}' can spawn team '{clean_team}'."
                )

        specs = self.render_spawn(clean_team, mission_brief=mission_brief, harness=default_harness)
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for sp in specs:
            h_name = role_harness_map[sp["role"]]
            groups.setdefault(h_name, []).append(sp)

        # 1. Preflight ALL involved harnesses before any worktree or session side effects.
        ordered_harnesses = sorted(
            groups.keys(),
            key=lambda h: (0 if any(sp["role"] == "lead" for sp in groups[h]) else 1, h),
        )
        for h_name in ordered_harnesses:
            harness_adapter(h_name).preflight_spawn(team, groups[h_name])

        # 2. If workspace_mode == "branch", preflight & provision a team worktree, then re-render specs.
        provisioned: Optional[Dict[str, Any]] = None
        if team["workspace_mode"] == "branch":
            wt_plan = self._preflight_worktrees(team)
            provisioned = self._provision_team_worktree(wt_plan)
            wt_overrides = {
                r_slug: {
                    "worktree_path": provisioned["worktree_path"],
                    "worktree_branch": provisioned["worktree_branch"],
                    "worktree_repo": provisioned["worktree_repo"],
                    "git_common_dir": provisioned["git_common_dir"],
                    "effective_target_abs": eff_target,
                }
                for r_slug, eff_target in provisioned["role_targets"].items()
            }
            specs = self.render_spawn(
                clean_team,
                mission_brief=mission_brief,
                harness=default_harness,
                worktree_overrides=wt_overrides,
            )
            groups = {}
            for sp in specs:
                h_name = role_harness_map[sp["role"]]
                groups.setdefault(h_name, []).append(sp)

        def _attach_worktree_summaries(res_dict: Dict[str, Any]) -> Dict[str, Any]:
            if provisioned:
                res_dict["worktree_path"] = provisioned["worktree_path"]
                res_dict["worktree_branch"] = provisioned["worktree_branch"]
                for sess in res_dict.get("sessions") or []:
                    sess["worktree_path"] = provisioned["worktree_path"]
                    sess["worktree_branch"] = provisioned["worktree_branch"]
            return res_dict

        if len(groups) == 1:
            sole_harness, sole_specs = next(iter(groups.items()))
            try:
                res = harness_adapter(sole_harness).spawn(self, team, sole_specs)
            except Exception as exc:
                if provisioned:
                    wt_rb_errors = self._rollback_worktree(provisioned)
                    if wt_rb_errors:
                        raise RuntimeError(f"{exc}; worktree rollback errors: {wt_rb_errors}") from exc
                raise
            return _attach_worktree_summaries(res)

        # Mixed-harness single-phase launch:
        # Launch each harness group, rolling back all already-launched groups and worktrees on error.
        all_addresses: Dict[str, str] = {}
        all_session_ids: Dict[str, str] = {}
        all_role_harnesses: Dict[str, str] = {}
        all_sessions: List[Dict[str, Any]] = []
        launched_by_harness: Dict[str, Dict[str, str]] = {}
        try:
            with _with_runtime_dir(self.runtime_dir):
                for h_name in ordered_harnesses:
                    h_adapter = harness_adapter(h_name)
                    addrs, sids, summaries = h_adapter.launch_roles(self, team, groups[h_name])
                    launched_by_harness[h_name] = sids
                    all_addresses.update(addrs)
                    all_session_ids.update(sids)
                    for r_slug in addrs:
                        all_role_harnesses[r_slug] = h_name
                    all_sessions.extend(summaries)
        except Exception as exc:
            cleanup_errors: Dict[str, Dict[str, str]] = {}
            with _with_runtime_dir(self.runtime_dir):
                for h_name, sids in launched_by_harness.items():
                    errs = harness_adapter(h_name).rollback_roles(sids)
                    if errs:
                        cleanup_errors[h_name] = errs
            wt_rb_errors = self._rollback_worktree(provisioned) if provisioned else {}
            raise RuntimeError(
                f"Launching mixed-harness team '{clean_team}' failed: {exc}. "
                f"Rolled back harnesses {sorted(launched_by_harness)}"
                + (f"; cleanup errors: {cleanup_errors}" if cleanup_errors else "")
                + (f"; worktree rollback errors: {wt_rb_errors}" if wt_rb_errors else "")
            ) from exc

        self.activate_team(
            clean_team,
            all_addresses,
            session_ids=all_session_ids,
            role_harnesses=all_role_harnesses,
            role_worktrees=_role_worktrees_from_specs(specs),
        )
        return _attach_worktree_summaries({
            "harness": "mixed",
            "harnesses": sorted(groups.keys()),
            "team_slug": clean_team,
            "status": "active",
            "sessions": all_sessions,
            "next_steps": [],
        })

    def stop_team(
        self,
        team_slug: str,
        cascade: bool = False,
        harness: Optional[str] = None,
        force_worktree: bool = False,
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        plan = self.prepare_disable(clean_team, cascade=cascade)
        with self._lock(exclusive=False):
            sessions = self._read_sessions_unlocked()

        groups: Dict[str, List[Dict[str, Any]]] = {}
        for agent in plan["agents_to_kill"]:
            aid = agent["agent_id"]
            rec_h = str(sessions["agents"].get(aid, {}).get("harness", "")).strip()
            h_name = harness_adapter(resolve_harness(rec_h or harness or None, self)).name
            groups.setdefault(h_name, []).append(agent)

        if not groups:
            adapter = harness_adapter(resolve_harness(harness or None, self))
            result = adapter.stop(self, plan, sessions, cascade)
        elif len(groups) == 1:
            sole_h = next(iter(groups))
            result = harness_adapter(sole_h).stop(self, plan, sessions, cascade)
        else:
            stop_failures: Dict[str, str] = {}
            missing_session_ids: List[str] = []
            with _with_runtime_dir(self.runtime_dir):
                for h_name, grp_agents in sorted(groups.items()):
                    errs, missing = harness_adapter(h_name).stop_roles(grp_agents, sessions)
                    stop_failures.update(errs)
                    missing_session_ids.extend(missing)
            if not stop_failures:
                self.disable_team(clean_team, cascade=cascade)
            result = {
                **plan,
                "harness": "mixed",
                "harnesses": sorted(groups.keys()),
                "status": "disabled" if not stop_failures else "partial_stop",
                "stop_failures": stop_failures,
                "missing_session_ids": missing_session_ids,
                "next_steps": [],
            }

        if not result.get("next_steps"):
            skip_ids = set((result.get("stop_failures") or {}).keys())
            removed_wts, preserved_dirty_wts, wt_errors = self._teardown_team_worktrees(
                plan["teams_affected"],
                sessions,
                skip_ids,
                force_worktree=force_worktree,
            )
        else:
            removed_wts, preserved_dirty_wts, wt_errors = [], [], {}

        result["removed_worktrees"] = removed_wts
        result["preserved_dirty_worktrees"] = preserved_dirty_wts
        result["worktree_errors"] = wt_errors
        return result

    def probe_liveness(
        self, team_slug: Optional[str] = None, harness: Optional[str] = None, explain: bool = False
    ) -> Dict[str, Any]:
        fallback = resolve_harness_or_blank(harness, self)
        clean_team = validate_slug(team_slug, "team slug") if team_slug else None
        if clean_team and not self.get_team(clean_team):
            raise ValueError(f"Team '{clean_team}' does not exist.")
        with self._lock(exclusive=False):
            sessions = self._read_sessions_unlocked()
            teams_by_slug, _, _ = self._scan_state_unlocked()
        agents = {
            aid: entry
            for aid, entry in sessions["agents"].items()
            if aid != PRIME_ID
            and entry.get("status") == "active"
            and (clean_team is None or aid.split("/")[0] == clean_team)
        }
        groups: Dict[str, Dict[str, Mapping[str, Any]]] = {}
        for aid, entry in agents.items():
            groups.setdefault(str(entry.get("harness", "")) or fallback, {})[aid] = entry
        merged: Dict[str, Any] = {"harnesses": sorted(groups), "agents": {}, "next_steps": []}
        with _with_runtime_dir(self.runtime_dir):
            for name, group in sorted(groups.items()):
                adapter = harness_adapter(name)
                res = adapter.probe(group)
                if explain:
                    for aid, a_res in res["agents"].items():
                        entry = group.get(aid, {})
                        sid = str(entry.get("session_id") or entry.get("conversation_id") or "")
                        explain_info: Dict[str, Any] = {
                            "harness": name,
                            "session_id": sid,
                            "state": a_res["state"],
                            "detail": a_res["detail"],
                        }
                        if isinstance(adapter, QueuedTurnAdapter):
                            info = adapter._inspect_worker(sid) if sid else None
                            explain_info.update(
                                {
                                    "last_exit_code": info["last_exit_code"] if info else None,
                                    "last_finished_at": info["last_finished_at"] if info else None,
                                    "queue_depth": info["queue_depth"] if info else 0,
                                    "working": info["working"] if info else False,
                                    "log_tail": _read_turns_log_tail(info["worker_dir"]) if info else [],
                                }
                            )
                        a_res["explain"] = explain_info
                merged["agents"].update(res["agents"])
                merged["next_steps"] += res["next_steps"]
        for aid, a_res in merged["agents"].items():
            t_slug = aid.split("/")[0] if "/" in aid else None
            t_obj = teams_by_slug.get(t_slug) if t_slug else None
            a_res["campaign"] = t_obj.get("campaign", "off") if t_obj else "off"
        return merged

    def doorbell(
        self,
        target_id: str,
        message: str,
        sender: str = "",
        verify: bool = False,
        verify_timeout: float = DEFAULT_DOORBELL_VERIFY_TIMEOUT,
        poll_interval: float = DEFAULT_DOORBELL_POLL_INTERVAL,
    ) -> Dict[str, Any]:
        if verify and (verify_timeout <= 0 or poll_interval <= 0):
            raise ValueError("--verify-timeout and poll_interval must be positive numbers.")
        target = self.get_agent(target_id)
        if not target:
            raise ValueError(f"Agent '{target_id}' is not registered.")
        if target["status"] != "active" or not target["conversation_id"]:
            raise ValueError(f"Agent '{target['agent_id']}' is DISABLED (no live doorbell address).")
        if not message.strip():
            raise ValueError("Doorbell message cannot be empty.")
        name = target["harness"] or self.get_prime_harness()
        if not name:
            raise ValueError(f"No harness recorded for '{target['agent_id']}'.")
        with self._lock(exclusive=False):
            sessions = self._read_sessions_unlocked()
        session_id = str(
            sessions.get("agents", {}).get(target["agent_id"], {}).get("session_id")
            or target["conversation_id"]
        )
        text = f"Doorbell from {normalize_agent_id(sender)}: {message}" if sender else message
        with _with_runtime_dir(self.runtime_dir):
            adapter = harness_adapter(name)
            baseline = (
                adapter.snapshot_doorbell_state(target["conversation_id"], session_id=session_id)
                if verify
                else {}
            )
            delivery = adapter.shell_doorbell(target["conversation_id"], text)
            res: Dict[str, Any] = {
                "agent_id": target["agent_id"],
                "harness": name,
                "address": target["conversation_id"],
            }
            if verify:
                res["verification"] = adapter.verify_doorbell(
                    target["conversation_id"],
                    baseline,
                    delivery=delivery if isinstance(delivery, Mapping) else None,
                    session_id=session_id,
                    timeout=verify_timeout,
                    poll_interval=poll_interval,
                )
        return res

    def get_prime_harness(self) -> str:
        with self._lock(exclusive=False):
            sessions = self._read_sessions_unlocked()
        prime = sessions["agents"].get(PRIME_ID, {})
        return str(prime.get("harness", "")) if prime.get("status") == "active" else ""

    def _prepare_disable_unlocked(
        self,
        teams_by_slug: Mapping[str, Dict[str, Any]],
        agents_by_id: Mapping[str, Dict[str, Any]],
        clean_team: str,
        cascade: bool,
    ) -> Dict[str, Any]:
        if clean_team not in teams_by_slug:
            raise ValueError(f"Team '{clean_team}' does not exist.")

        descendants = self._get_descendant_slugs(teams_by_slug, clean_team)
        active_descendants = [
            d for d in descendants if teams_by_slug[d]["status"] == "active"
        ]
        if active_descendants and not cascade:
            raise ValueError(
                f"Cannot disable team '{clean_team}': active child teams exist ({active_descendants}). "
                f"Re-run with --cascade to disable the entire subtree."
            )

        target_teams = [clean_team] + (descendants if cascade else [])
        target_set = set(target_teams)
        active_agents = [
            {
                "agent_id": a["agent_id"],
                "conversation_id": a["conversation_id"],
                "role": a["role"],
                "team_slug": a["team_slug"],
            }
            for a in sorted(agents_by_id.values(), key=lambda x: x["agent_id"])
            if a["team_slug"] in target_set and a["conversation_id"]
        ]

        uuids: List[str] = []
        seen_uuids: Set[str] = set()
        for item in active_agents:
            cid = item["conversation_id"].strip()
            if cid and cid not in seen_uuids:
                seen_uuids.add(cid)
                uuids.append(cid)

        return {
            "agents_to_kill": active_agents,
            "cascade": cascade,
            "conversation_ids_to_kill": uuids,
            "team_slug": clean_team,
            "teams_affected": target_teams,
        }

    def prepare_disable(self, team_slug: str, cascade: bool = False) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        with self._lock(exclusive=False):
            teams_by_slug, agents_by_id, _ = self._scan_state_unlocked()
            return self._prepare_disable_unlocked(
                teams_by_slug, agents_by_id, clean_team, cascade
            )

    def disable_team(
        self, team_slug: str, cascade: bool = False, archive_ephemeral: bool = True
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            plan = self._prepare_disable_unlocked(
                teams_by_slug, agents_by_id, clean_team, cascade
            )
            target_set = set(plan["teams_affected"])
            for aid, a_obj in agents_by_id.items():
                if a_obj["team_slug"] in target_set and aid in sessions["agents"]:
                    prev_entry = sessions["agents"][aid]
                    disabled_entry: Dict[str, Any] = {
                        "conversation_id": "",
                        "last_seen": iso,
                        "status": "disabled",
                    }
                    for wt_key in ("worktree_path", "worktree_branch", "worktree_repo"):
                        if isinstance(prev_entry, dict) and prev_entry.get(wt_key):
                            disabled_entry[wt_key] = prev_entry[wt_key]
                    sessions["agents"][aid] = disabled_entry
            self._write_sessions_unlocked(sessions)
            archived_teams: List[str] = []
            if archive_ephemeral:
                for t_slug in plan["teams_affected"]:
                    t_obj = teams_by_slug[t_slug]
                    if t_obj.get("lifespan") == "ephemeral" and not t_obj.get("archived", False):
                        t_manifest_path = self._abs_from_rel(t_obj["hive_path"]) / "team.json"
                        t_manifest = json.loads(t_manifest_path.read_text(encoding="utf-8"))
                        t_manifest["archived"] = True
                        t_manifest["updated_at"] = iso
                        atomic_write_json(t_manifest_path, t_manifest)
                        archived_teams.append(t_slug)
            plan["archived_teams"] = archived_teams
            return plan

    def disable_agent(self, agent_id: str) -> Dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        if aid == PRIME_ID:
            raise ValueError(f"Cannot disable '{PRIME_ID}'.")
        iso = now_iso()
        with self._lock(exclusive=True):
            teams_by_slug, agents_by_id, sessions = self._scan_state_unlocked()
            a_obj = agents_by_id.get(aid)
            if not a_obj:
                raise ValueError(f"Agent '{aid}' does not exist.")
            t_slug = a_obj["team_slug"]
            t_obj = teams_by_slug[t_slug]
            if a_obj["role"] == "lead":
                active_peers = [
                    r["agent_id"]
                    for r in t_obj["roles"]
                    if r["role"] != "lead" and r["status"] == "active"
                ]
                if active_peers:
                    raise ValueError(
                        f"Cannot disable Team Lead '{aid}' while specialists are still active "
                        f"({active_peers}). Use 'disable-team {t_slug}' instead."
                    )
            old_uuid = a_obj["conversation_id"]
            sessions["agents"][aid] = {
                "conversation_id": "",
                "last_seen": iso,
                "status": "disabled",
            }
            self._write_sessions_unlocked(sessions)
            return {
                "agent_id": aid,
                "previous_conversation_id": old_uuid,
                "status": "disabled",
            }

    def remove_team(
        self,
        team_slug: str,
        cascade: bool = False,
        delete_files: bool = False,
    ) -> Dict[str, Any]:
        clean_team = validate_slug(team_slug, "team slug")
        with self._lock(exclusive=True):
            teams_by_slug, _, sessions = self._scan_state_unlocked()
            t_obj = teams_by_slug.get(clean_team)
            if not t_obj:
                raise ValueError(f"Team '{clean_team}' does not exist.")

            descendants = self._get_descendant_slugs(teams_by_slug, clean_team)
            if descendants and not cascade:
                raise ValueError(
                    f"Cannot remove team '{clean_team}': child teams exist ({descendants}). "
                    f"Pass --cascade to remove the entire subtree."
                )

            target_slugs = [clean_team, *descendants]
            active_any = [
                s for s in target_slugs if teams_by_slug[s]["status"] == "active"
            ]
            if active_any:
                raise ValueError(
                    f"Cannot remove active team(s) {active_any}. Disable and kill live sessions first."
                )

            # Clean runtime session entries for removed teams
            target_set = set(target_slugs)
            for aid in list(sessions["agents"].keys()):
                if "/" in aid and aid.split("/", 1)[0] in target_set:
                    sessions["agents"].pop(aid, None)
            self._write_sessions_unlocked(sessions)

            root_hive_dir = self._abs_from_rel(t_obj["hive_path"])
            if delete_files:
                if root_hive_dir.is_dir():
                    shutil.rmtree(root_hive_dir)
            else:
                # Deregister team.json & role.json manifests while leaving AGENTS.md & workspace/ intact
                for s in reversed(target_slugs):
                    s_dir = self._abs_from_rel(teams_by_slug[s]["hive_path"])
                    for r_json in (s_dir / "roles").glob("*/role.json"):
                        r_json.unlink(missing_ok=True)
                    (s_dir / "team.json").unlink(missing_ok=True)

            return {
                "deleted_files": delete_files,
                "removed_teams": target_slugs,
            }

    # ------------------------------------------------------------------
    # Append-Only JSONL Message Board (Conflict-Free via merge=union)
    # ------------------------------------------------------------------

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

    @classmethod
    def _build_active_context_digest(
        cls,
        agent_id: str,
        all_threads: List[Dict[str, Any]],
        max_bytes: int = DEFAULT_CONTEXT_DIGEST_MAX_BYTES,
    ) -> str:
        if max_bytes < 0:
            raise ValueError("max_bytes must be >= 0.")
        if max_bytes == 0:
            return ""

        open_team = [
            t
            for t in all_threads
            if (t.get("visibility") or "").lower() == "team"
            and (t.get("status") or "").lower() == "open"
            and cls._can_access_thread(agent_id, False, t)
        ]
        personal_lessons = [
            t
            for t in all_threads
            if (t.get("visibility") or "").lower() == "personal"
            and (t.get("category") or "").lower() == "lesson"
            and cls._can_access_thread(agent_id, False, t)
        ]
        global_lessons = [
            t
            for t in all_threads
            if (t.get("visibility") or "").lower() == "global"
            and (t.get("category") or "").lower() == "lesson"
        ]

        sections: List[Tuple[str, List[str]]] = []
        if open_team:
            team_lines = []
            for t in open_team:
                posts = t.get("posts") or []
                post_count = t.get("post_count", len(posts))
                last_author = posts[-1]["author"] if posts else t.get("author", "")
                team_lines.append(
                    f"- `{t['id']}` [{t['category']}] {t['title']} ({post_count} posts, last: @{last_author})"
                )
            sections.append(("### Open Team Threads", team_lines))
        if personal_lessons:
            sections.append(
                (
                    "### Personal Lessons",
                    [f"- `{t['id']}` {t['title']}" for t in personal_lessons],
                )
            )
        if global_lessons:
            sections.append(
                (
                    "### Global Lessons",
                    [f"- `{t['id']}` {t['title']}" for t in global_lessons],
                )
            )

        if not sections:
            if len(EMPTY_CONTEXT_DIGEST.encode("utf-8")) <= max_bytes:
                return EMPTY_CONTEXT_DIGEST
            return _truncate_utf8_bytes(EMPTY_CONTEXT_DIGEST, max_bytes)

        total_items = sum(len(items) for _, items in sections)
        rendered_items = 0
        out_lines: List[str] = []
        truncated = False

        for header, items in sections:
            header_prefix: List[str] = []
            if out_lines:
                header_prefix.append("")
            header_prefix.append(header)

            for item_idx, item_line in enumerate(items):
                remaining_after = total_items - (rendered_items + 1)
                candidate_lines = (
                    out_lines + (header_prefix if item_idx == 0 else []) + [item_line]
                )
                candidate_text = "\n".join(candidate_lines)
                footer = f"\n... (+{remaining_after} more)" if remaining_after > 0 else ""
                if len((candidate_text + footer).encode("utf-8")) <= max_bytes:
                    if item_idx == 0:
                        out_lines.extend(header_prefix)
                    out_lines.append(item_line)
                    rendered_items += 1
                else:
                    truncated = True
                    break
            if truncated:
                break

        if truncated:
            omitted = total_items - rendered_items
            footer_line = f"... (+{omitted} more)"
            if out_lines:
                result = "\n".join(out_lines) + "\n" + footer_line
            else:
                result = footer_line
            if len(result.encode("utf-8")) > max_bytes:
                return _truncate_utf8_bytes(result, max_bytes)
            return result

        return "\n".join(out_lines)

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
                "tags": tags.strip(),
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
                "tags": tags.strip(),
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

    def list_threads(
        self,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        category: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 25,
    ) -> List[Dict[str, Any]]:
        viewer_id, unrestricted = self._resolve_viewer(as_agent, show_all)

        vis_filter: Optional[str] = None
        if visibility:
            vis_filter = visibility.strip().lower()
            if vis_filter not in VALID_VISIBILITIES:
                raise ValueError(f"Invalid visibility '{visibility}'.")

        team_filter = validate_slug(team_slug, "team") if team_slug else None
        cat_filter = category.strip().lower() if category else None

        status_filter: Optional[str] = None
        if status:
            status_filter = status.strip().lower()
            if status_filter not in VALID_THREAD_STATUSES:
                raise ValueError(f"Invalid thread status '{status}'.")

        with self._lock(exclusive=False):
            all_threads = self._load_all_threads_unlocked()

        if limit is not None and limit <= 0:
            return []

        results: List[Dict[str, Any]] = []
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

            summary = {k: v for k, v in t.items() if k != "posts"}
            results.append(summary)
            if len(results) >= limit:
                break
        return results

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

    def search(
        self,
        query_str: str,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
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

            title_lower = t["title"].lower()
            for p in t["posts"]:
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
                        "thread_title": t["title"],
                        "visibility": t["visibility"],
                        "with_team": t["with_team"],
                    }
                    scored_hits.append((score, p["created_at"], p["id"], hit))

        scored_hits.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        return [item[3] for item in scored_hits[:limit]]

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

    # ------------------------------------------------------------------
    # Append-Only Prime Decisions Ledger (ultron/core/decisions/)
    # ------------------------------------------------------------------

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
                "tags": (tags or "").strip(),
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

    def list_decisions(
        self,
        review_status: Optional[str] = None,
        origin: Optional[str] = None,
        scope: Optional[str] = None,
        project_slug: Optional[str] = None,
        team_slug: Optional[str] = None,
        pending_only: bool = False,
        limit: int = 50,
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

        with self._lock(exclusive=False):
            decisions = self._load_all_decisions_unlocked()

        if limit is not None and limit <= 0:
            return []

        out: List[Dict[str, Any]] = []
        for d in decisions:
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
            out.append(d)
            if len(out) >= limit:
                break
        return out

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


# ----------------------------------------------------------------------
# Human-Readable Formatters
# ----------------------------------------------------------------------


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


def format_decision_list(decisions: List[Dict[str, Any]]) -> str:
    if not decisions:
        return "[ULTRON] No Prime Decisions recorded in ultron/core/decisions/."
    lines = [f"[ULTRON] Prime Decisions ({len(decisions)}):"]
    for d in decisions:
        scope_badge = d["scope"]
        if d["scope"] == "project" and d.get("project_slug"):
            scope_badge = f"project:{d['project_slug']}"
        elif d["scope"] == "team" and d.get("team_slug"):
            scope_badge = f"team:{d['team_slug']}"
        lines.append(
            f"  * {d['id']} [{d['review_status'].upper()} | {d['origin']} | {scope_badge}] "
            f"{d['title']} -> {d['decision']}"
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


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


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

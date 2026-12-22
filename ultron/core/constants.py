"""Shared constants, path roots, regexes, and validation sets for ULTRON Core."""

from __future__ import annotations

from pathlib import Path
import re

CORE_DIR = Path(__file__).resolve().parent
ULTRON_DIR = CORE_DIR.parent
DEFAULT_REPO_ROOT = ULTRON_DIR.parent
TEMPLATES_DIR = CORE_DIR / "templates"

DEFAULT_VIEW_MAX_CHARS = 20000
VIEW_SUMMARY_PREVIEW_MAX_CHARS = 200

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
PLACEHOLDER_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")

BLUEPRINT_TIERS = ("small", "medium", "large")
LEGACY_MODEL_ALIAS_NAMES = frozenset({"flash_lite", "flash", "pro"})
MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:/@-]{1,127}$")
DEFAULT_MODEL = "inherit"
CODEX_REASONING_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
CLAUDE_EFFORT_LEVELS = frozenset({"low", "medium", "high", "xhigh", "max"})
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
CODEX_NETWORK_ACCESS_ENV = "ULTRON_CODEX_NETWORK_ACCESS"
TURN_WORKERS_DIRNAME = "turn_workers"
DOORBELL_OUTBOX_DIRNAME = "_doorbell_outbox"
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

SESSIONS_BACKUP_COUNT = 5
PROJECT_GUIDELINE_FILENAMES = ("AGENTS.md", "CLAUDE.md", ".cursorrules", "CONTRIBUTING.md")

"""Harness adapter registry and environment auto-detection."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Dict, Optional

from ..constants import (
    ANTIGRAVITY_ENV_MARKERS,
    CODEX_ENV_MARKERS,
    DSH_ENV_MARKERS,
    HARNESS_ENV,
    OPENCODE_ENV_MARKERS,
    PI_ENV_MARKERS,
)
from .antigravity import AntigravityAdapter
from .base import HarnessAdapter, _role_worktrees_from_specs
from .claude_code import ClaudeCodeAdapter
from .opencode import OpenCodeAdapter
from .queued_turn import CodexAdapter, DshAdapter, PiAdapter, QueuedTurnAdapter

if TYPE_CHECKING:
    from ..engine import UltronCore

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


__all__ = [
    "AntigravityAdapter",
    "ClaudeCodeAdapter",
    "CodexAdapter",
    "DshAdapter",
    "HARNESS_ADAPTERS",
    "HarnessAdapter",
    "OpenCodeAdapter",
    "PiAdapter",
    "QueuedTurnAdapter",
    "_role_worktrees_from_specs",
    "harness_adapter",
    "resolve_harness",
    "resolve_harness_or_blank",
]

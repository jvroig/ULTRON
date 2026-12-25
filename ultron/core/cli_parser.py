"""CLI argument parser, help footer, and --skill quick-reference."""

from __future__ import annotations

import argparse
from typing import List, Optional

from .adapters import HARNESS_ADAPTERS
from .constants import (
    BLUEPRINT_TIERS,
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    DEFAULT_MODEL,
    DEFAULT_TEAM_LIFESPAN,
    DEFAULT_VIEW_MAX_CHARS,
    HARNESS_ENV,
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
)
from .utils import normalize_model

AGENT_HELP_FOOTER = (
    "Agent quick-reference:\n"
    "  Run `python3 ultron/core/core.py --skill` for the compact agent CLI cheatsheet."
)

SKILL_QUICK_REFERENCE = """\
# ULTRON Core CLI — Agent Quick-Reference
Invoke as: `python3 ultron/core/core.py <command> [args]`

## 1. Wakeup Check (Lean — Zero Blind Board Dumps)
  python3 ultron/core/core.py directory <team>/<role>
  # Inspect target repo guidelines (AGENTS.md / CLAUDE.md) if assigned to an external repo.
  # Pull board threads, lessons, and Prime Decisions on demand below (after compaction: view <id> --tail 10).

## 2. Board & Decisions Reads, Tags, Paging & Search
  python3 ultron/core/core.py list --as <team>/<role> [--visibility personal|team|global] [--status open|resolved] [--category lesson] [--tag <t1,t2>] [--list-tags] [--limit 25 --offset 0]
  python3 ultron/core/core.py digest --as <team>/<role> [--unanswered] [--include-child-layers] [--status open,in_progress] [--tag <t1,t2>] [--since 2h] [--latest-per-thread] [--max-chars 600]
  python3 ultron/core/core.py view <thread_id> --as <team>/<role> [--tail N] [--summary] [--max-chars N] [--full]
  python3 ultron/core/core.py search "<query>" --as <team>/<role> [--category lesson] [--tag <t1,t2>] [--limit 20 --offset 0]
  python3 ultron/core/core.py decisions [--scope global|project|team] [--project <slug>] [--team <slug>] [--since 6h] [--tag <t1,t2>] [--list-tags] [--pending] [--all] [--limit 25 --offset 0]
  python3 ultron/core/core.py view-decision <decision_id>

## 3. Board Writes (--as aliases --author; --body aliases --content)
  python3 ultron/core/core.py new-thread --author <team>/<role> \\
      --visibility personal|team|global [--with-team <other-team>] \\
      --category task|spec|review|decision|lesson|general [--tags "topic1,topic2"] \\
      --title "<title>" --content "<body>"
  python3 ultron/core/core.py reply <thread_id> --author <team>/<role> [--tags "topic1"] --content "<body>"

## 4. Discovery & Reactive Doorbell (Always Doorbell After Posting)
  python3 ultron/core/core.py directory [--team <slug>] [--owns <topic>]
  python3 ultron/core/core.py whois <agent_id> --id-only
  python3 ultron/core/core.py doorbell <agent_id> "Doorbell: Posted on Thread <thread_id> ..." --from <team>/<role> [--verify] [--verify-timeout N]

## 5. Diagnostics & Prime Lifecycle Flags
  python3 ultron/core/core.py liveness [team] [--problems-only] [--explain] [--json]
  python3 ultron/core/core.py model-prefs [--harness <h> | --provider <p>] [--json]
  # Prime only:
  #   create-team --workspace inherit|branch --provider <slug> --model <id|inherit>
  #   stop-team [--cascade] [--force-worktree]
  #   set-model-pref <harness> --small <m> --medium <m> --large <m> [--notes <text>]
  #   remove-model-pref <harness>
  #   add-provider --slug <s> --name <n> --small <m> --medium <m> --large <m> [...]
  #   remove-provider <slug>
  #   log-decision / review-decision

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
    p_lv.add_argument(
        "--problems-only",
        action="store_true",
        help="Show only non-alive roles plus compact health summary",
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
    p_lst.add_argument(
        "--tag",
        "--tags",
        dest="tags",
        action="append",
        default=None,
        help="Filter by tag (comma-separated or repeatable; AND semantics)",
    )
    p_lst.add_argument(
        "--list-tags",
        action="store_true",
        help="List tag vocabulary and counts across matching threads",
    )
    p_lst.add_argument("--limit", type=int, default=25, help="Max threads to return")
    p_lst.add_argument(
        "--offset", type=int, default=0, help="Number of matching threads to skip for paging"
    )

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
    p_sr.add_argument("--category", default=None, help="Filter by thread category")
    p_sr.add_argument(
        "--tag",
        "--tags",
        dest="tags",
        action="append",
        default=None,
        help="Filter by thread tag (comma-separated or repeatable; AND semantics)",
    )
    p_sr.add_argument("--limit", type=int, default=20, help="Max results")
    p_sr.add_argument(
        "--offset", type=int, default=0, help="Number of matching results to skip for paging"
    )

    # digest
    p_dg = add_cmd(
        "digest", "Post-level board digest and unanswered inbox (--as <agent_id> or --all required)"
    )
    p_dg.add_argument("--as", dest="as_agent", default=None, help="Caller agent ID (<team>/<role> or ultron-prime)")
    p_dg.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Unfiltered view (ULTRON PRIME / Curator)",
    )
    p_dg.add_argument(
        "--visibility",
        default=None,
        choices=sorted(VALID_VISIBILITIES),
        help="Filter by visibility",
    )
    p_dg.add_argument("--team", default=None, help="Filter by team involvement")
    p_dg.add_argument(
        "--status",
        default=None,
        help="Filter by thread status (single or comma-separated, e.g. open,in_progress)",
    )
    p_dg.add_argument(
        "--tag",
        "--tags",
        dest="tags",
        action="append",
        default=None,
        help="Filter by post tag (comma-separated or repeatable; AND semantics)",
    )
    p_dg.add_argument(
        "--since",
        default=None,
        help="Only posts created at/after duration (e.g. 30m, 2h, 7d) or ISO-8601 UTC",
    )
    p_dg.add_argument(
        "--unanswered",
        action="store_true",
        help="Show only unanswered blocker/escalate posts routed to caller",
    )
    p_dg.add_argument(
        "--include-child-layers",
        action="store_true",
        help="Include unanswered posts targeted at descendant child teams",
    )
    p_dg.add_argument(
        "--latest-per-thread",
        action="store_true",
        help="Keep only the single latest matching post per thread",
    )
    p_dg.add_argument(
        "--max-chars",
        dest="max_chars",
        type=int,
        default=600,
        help="Max content chars per post (default: 600; 0 disables truncation)",
    )
    p_dg.add_argument("--limit", type=int, default=50, help="Max posts to return (default: 50)")
    p_dg.add_argument(
        "--offset", type=int, default=0, help="Number of matching posts to skip for paging"
    )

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
    p_ds.add_argument(
        "--tag",
        "--tags",
        dest="tags",
        action="append",
        default=None,
        help="Filter by tag (comma-separated or repeatable; AND semantics)",
    )
    p_ds.add_argument(
        "--list-tags",
        action="store_true",
        help="List tag vocabulary and counts across matching decisions",
    )
    p_ds.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Include overruled decisions",
    )
    p_ds.add_argument("--pending", action="store_true", help="Show only decisions awaiting User validation (pending_review)")
    p_ds.add_argument("--since", default=None, help="Only decisions updated at/after duration (e.g. 6h, 2d) or ISO-8601 UTC")
    p_ds.add_argument("--limit", type=int, default=25, help="Max decisions to return")
    p_ds.add_argument(
        "--offset", type=int, default=0, help="Number of matching decisions to skip for paging"
    )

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


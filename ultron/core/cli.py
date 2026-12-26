"""CLI command dispatcher for ULTRON Core."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List, Optional

from .adapters import resolve_harness, resolve_harness_or_blank
from .cli_parser import AGENT_HELP_FOOTER, SKILL_QUICK_REFERENCE, build_parser
from .constants import (
    DEFAULT_DOORBELL_VERIFY_TIMEOUT,
    DEFAULT_TEAM_LIFESPAN,
    DOORBELL_VERIFY_FAIL_STATES,
    PRIME_ID,
    PRIME_ONLY_COMMANDS,
    ROLE_ID_ENV,
)
from .engine import UltronCore
from .formatters import (
    _format_post_preview,
    _slice_thread_posts,
    format_agent_table,
    format_decision_list,
    format_decision_view,
    format_digest_posts,
    format_org_tree,
    format_pagination_summary,
    format_project_info,
    format_project_list,
    format_scope_badge,
    format_tag_counts,
    format_thread_markdown,
    render_view_with_spill,
)
from .turn_worker import drain_turn_worker, watch_turn_queues
from .utils import normalize_agent_id, swarm_name_for, validate_slug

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
            relay_note = " (relayed via host outbox)" if res.get("relayed") else ""
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            elif args.verify:
                ver = res.get("verification", {})
                print(
                    f"[ULTRON] Doorbell delivered to {res['agent_id']} on {res['harness']}{relay_note} "
                    f"[verify={ver.get('status', 'unknown')}: {ver.get('detail', '')}]."
                )
            else:
                print(f"[ULTRON] Doorbell delivered to {res['agent_id']} on {res['harness']}{relay_note}.")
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
                active_campaigns = [
                    slug
                    for slug in (res.get("teams_affected") or [])
                    if (core.get_team(slug) or {}).get("campaign") == "active"
                ]
                if active_campaigns:
                    print(
                        f"[ULTRON] Note: campaign is still 'active' on {active_campaigns} "
                        f"(preserved for crash-respawn; run 'set-campaign <team> off' if standing down permanently)."
                    )
                for aid, err in sorted(res["stop_failures"].items()):
                    print(f"[ULTRON] Stop failed for {aid}: {err}", file=sys.stderr)
                for aid in res["missing_session_ids"]:
                    print(f"[ULTRON] No session id recorded for {aid}; stop it by hand.", file=sys.stderr)
                for t_slug, err in sorted((res.get("worktree_errors") or {}).items()):
                    print(f"[ULTRON] Worktree teardown failed for team '{t_slug}': {err}", file=sys.stderr)
            if res["stop_failures"] or res["missing_session_ids"] or res.get("worktree_errors"):
                return 1

        elif cmd == "liveness":
            res = core.probe_liveness(
                team_slug=args.team,
                harness=args.harness,
                explain=args.explain,
                problems_only=args.problems_only,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                if not res["agents"]:
                    if args.problems_only and res.get("summary", {}).get("total", 0) > 0:
                        s = res["summary"]
                        print(
                            f"[ULTRON Liveness] All {s['alive']}/{s['total']} active role(s) "
                            f"across {s['teams_total']} team(s) are alive (0 problems)."
                        )
                    else:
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
                active_campaigns = [
                    slug
                    for slug in (res.get("teams_affected") or [])
                    if (core.get_team(slug) or {}).get("campaign") == "active"
                ]
                if active_campaigns:
                    print(
                        f"[ULTRON] Note: campaign is still 'active' on {active_campaigns} "
                        f"(preserved for crash-respawn; run 'set-campaign <team> off' if standing down permanently)."
                    )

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
                if res.get("role") == "lead":
                    print(f"  Active Child Teams: {res.get('active_child_teams', 0)}")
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
            if args.list_tags:
                tag_rows = core.list_thread_tags(
                    as_agent=args.as_agent,
                    show_all=args.show_all,
                    visibility=args.visibility,
                    team_slug=args.team,
                    category=args.category,
                    status=args.status,
                    tags=args.tags,
                    limit=args.limit,
                    offset=args.offset,
                )
                if args.json:
                    print(json.dumps(tag_rows, indent=2, sort_keys=True))
                else:
                    print(format_tag_counts(tag_rows, "board"))
                return 0
            threads, total = core.list_threads_page(
                as_agent=args.as_agent,
                show_all=args.show_all,
                visibility=args.visibility,
                team_slug=args.team,
                category=args.category,
                status=args.status,
                tags=args.tags,
                limit=args.limit,
                offset=args.offset,
            )
            if args.json:
                print(json.dumps(threads, indent=2, sort_keys=True))
            elif not threads:
                if args.offset > 0 and total > 0:
                    print(
                        f"[ULTRON] No visible threads at offset {args.offset} (total matching: {total})."
                    )
                else:
                    print("[ULTRON] No visible threads matched criteria.")
            else:
                summary = format_pagination_summary(len(threads), total, args.offset)
                print(f"[ULTRON] Visible Threads ({summary}):\n")
                header = (
                    f"{'ID':<21} {'SCOPE':<24} {'CAT':<12} "
                    f"{'STATUS':<12} {'POSTS':<6} {'AUTHOR':<18} {'TITLE'}"
                )
                print(header)
                print("-" * 118)
                for t in threads:
                    tags_part = f" [tags: {t['tags']}]" if t.get("tags") else ""
                    print(
                        f"{t['id']:<21} {format_scope_badge(t):<24} {t['category']:<12} "
                        f"{t['status']:<12} {t['post_count']:<6} {t['author']:<18} {t['title']}{tags_part}"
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
            results, total = core.search_page(
                query_str=args.query,
                as_agent=args.as_agent,
                show_all=args.show_all,
                visibility=args.visibility,
                team_slug=args.team,
                category=args.category,
                tags=args.tags,
                limit=args.limit,
                offset=args.offset,
            )
            if args.json:
                print(json.dumps(results, indent=2, sort_keys=True))
            elif not results:
                if args.offset > 0 and total > 0:
                    print(
                        f"[ULTRON] No matching posts at offset {args.offset} (total matching: {total}) for '{args.query}'."
                    )
                else:
                    print(f"[ULTRON] No visible posts matched query: '{args.query}'")
            else:
                if args.offset == 0 and len(results) == total:
                    print(f"[ULTRON] Found {len(results)} matching post(s) for '{args.query}':\n")
                else:
                    summary = format_pagination_summary(len(results), total, args.offset)
                    print(f"[ULTRON] Matching posts ({summary}) for '{args.query}':\n")
                for r in results:
                    snippet = r["content"][:140] + (
                        "..." if len(r["content"]) > 140 else ""
                    )
                    shown_tags = r.get("tags") or r.get("thread_tags") or ""
                    tags_part = f" [tags: {shown_tags}]" if shown_tags else ""
                    print(
                        f"[Post {r['post_id']} in Thread {r['thread_id']} "
                        f"({format_scope_badge(r)}) '{r['thread_title']}' by @{r['author']}{tags_part}]"
                    )
                    print(f"  {snippet}\n")

        elif cmd == "digest":
            res = core.digest_posts(
                as_agent=args.as_agent,
                show_all=args.show_all,
                visibility=args.visibility,
                team_slug=args.team,
                status=args.status,
                tags=args.tags,
                since=args.since,
                unanswered=args.unanswered,
                include_child_layers=args.include_child_layers,
                latest_per_thread=args.latest_per_thread,
                max_chars=args.max_chars,
                limit=args.limit,
                offset=args.offset,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(format_digest_posts(res))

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
            if args.list_tags:
                tag_rows = core.list_decision_tags(
                    review_status=args.status,
                    origin=args.origin,
                    scope=args.scope,
                    project_slug=args.project,
                    team_slug=args.team,
                    pending_only=args.pending,
                    tags=args.tags,
                    include_overruled=args.show_all,
                    since=args.since,
                    limit=args.limit,
                    offset=args.offset,
                )
                if args.json:
                    print(json.dumps(tag_rows, indent=2, sort_keys=True))
                else:
                    print(format_tag_counts(tag_rows, "decision"))
                return 0
            res, total = core.list_decisions_page(
                review_status=args.status,
                origin=args.origin,
                scope=args.scope,
                project_slug=args.project,
                team_slug=args.team,
                pending_only=args.pending,
                tags=args.tags,
                include_overruled=args.show_all,
                since=args.since,
                limit=args.limit,
                offset=args.offset,
            )
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                print(format_decision_list(res, total=total, offset=args.offset))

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
            from .web import serve as web_serve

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


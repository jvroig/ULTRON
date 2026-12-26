#!/usr/bin/env python3
"""
Comprehensive unit & integration test suite for pure Git-native ULTRON Core (ultron/core/core.py).
Verifies N-layer Hive scaffolding, ephemeral .runtime/sessions.json separation,
append-only JSONL event folding, real Git branch `merge=union` conflict-free merges,
short-ID resolution, visibility isolation, authorization, and CLI contracts.
"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from ultron.core.utils import (  # noqa: E402
    normalize_tags_str,
    parse_tags,
    tags_match,
)
from ultron.core.core import (  # noqa: E402
    ANTIGRAVITY_BRAIN_DIR_ENV,
    AntigravityAdapter,
    BG_SESSION_ID_RE,
    ClaudeCodeAdapter,
    HarnessAdapter,
    OpenCodeAdapter,
    PRIME_ID,
    QueuedTurnAdapter,
    ROLE_CONTEXT_FILENAME,
    ROLE_CONTEXT_IMPORT,
    ROLE_ID_ENV,
    UltronCore,
    main as ultron_main,
    normalize_model,
    normalize_project_subpath,
    resolve_codex_model,
    resolve_dsh_model,
    resolve_pi_model,
    resolve_antigravity_model,
    resolve_opencode_model,
    swarm_name_for,
)


class UltronCoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name).resolve()
        (self.root / "ultron" / "core" / "threads").mkdir(parents=True)
        (self.root / "ultron" / "hive").mkdir(parents=True)

        # Copy real templates & .gitignore/.gitattributes into isolated test repo root
        shutil.copytree(
            REPO_ROOT / "ultron" / "core" / "templates",
            self.root / "ultron" / "core" / "templates",
        )
        shutil.copy2(
            REPO_ROOT / "ultron" / "core" / ".gitignore",
            self.root / "ultron" / "core" / ".gitignore",
        )
        shutil.copy2(
            REPO_ROOT / "ultron" / "core" / "threads" / ".gitattributes",
            self.root / "ultron" / "core" / "threads" / ".gitattributes",
        )

        self.core = UltronCore(repo_root=self.root)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def run_cli(
        self, *args: str, cwd: Path | None = None, env_extra: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.pop("ULTRON_AGENT_ID", None)
        env["ULTRON_REPO_ROOT"] = str(self.root)
        if env_extra:
            env.update(env_extra)
        cmd = [sys.executable, str(REPO_ROOT / "ultron" / "core" / "core.py"), *args]
        return subprocess.run(
            cmd,
            cwd=str(cwd or self.root),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def test_zero_state_and_verify(self) -> None:
        stats = self.core.get_stats()
        self.assertEqual(stats["total_teams"], 0)
        self.assertEqual(stats["total_agents"], 0)
        self.assertEqual(stats["total_threads"], 0)

        ver = self.core.verify()
        self.assertTrue(ver["ok"])
        self.assertTrue(ver["gitattributes_union_merge"])

        res_tree = self.run_cli("org-tree")
        self.assertEqual(res_tree.returncode, 0)
        self.assertIn("No teams created", res_tree.stdout)

        res_list = self.run_cli("list", "--all")
        self.assertEqual(res_list.returncode, 0)
        self.assertIn("No visible threads", res_list.stdout)

    def test_arbitrary_n_layer_hierarchy_and_repo_relocation(self) -> None:
        parent = None
        for depth in range(1, 7):
            slug = f"layer-{depth}"
            t = self.core.create_team(
                slug=slug,
                name=f"Layer {depth} Team",
                mission=f"Operate at depth {depth}",
                parent_team=parent,
            )
            self.assertEqual(t["layer"], depth)
            self.assertFalse(t["hive_path"].startswith("/"))
            parent = slug

        self.core.create_team(slug="ops-root", name="Ops Root", mission="Operations")
        ops_child = self.core.create_team(
            slug="ops-audit",
            name="Ops Audit",
            mission="Audit operations",
            parent_team="ops-root",
        )
        self.assertEqual(ops_child["layer"], 2)

        deep_team = self.core.get_team("layer-6")
        assert deep_team is not None
        self.assertEqual(
            deep_team["lineage"],
            ["layer-1", "layer-2", "layer-3", "layer-4", "layer-5", "layer-6"],
        )
        expected_rel = (
            "ultron/hive/layer-1/teams/layer-2/teams/layer-3/"
            "teams/layer-4/teams/layer-5/teams/layer-6"
        )
        self.assertEqual(deep_team["hive_path"], expected_rel)

        deep_dir = self.root / expected_rel
        self.assertTrue((deep_dir / "team.json").is_file())
        self.assertTrue((deep_dir / "AGENTS.md").is_file())
        self.assertTrue((deep_dir / "roles" / "lead" / "role.json").is_file())
        self.assertTrue((deep_dir / "roles" / "lead" / "AGENTS.md").is_file())
        self.assertTrue((deep_dir / "roles" / "lead" / "workspace" / ".gitkeep").is_file())

        # Verify zero absolute paths in team.json and role.json
        team_raw = (deep_dir / "team.json").read_text(encoding="utf-8")
        role_raw = (deep_dir / "roles" / "lead" / "role.json").read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), team_raw)
        self.assertNotIn(str(self.root), role_raw)

        # Relocate entire repo to a brand-new path and verify immediate operation without rebuild
        with tempfile.TemporaryDirectory() as moved_parent:
            moved_root = Path(moved_parent).resolve() / "relocated_project"
            shutil.copytree(self.root, moved_root)
            relocated_core = UltronCore(repo_root=moved_root)
            self.assertEqual(relocated_core.get_stats()["total_teams"], 8)
            self.assertTrue(relocated_core.verify()["ok"])

    def test_slug_validation_and_reserved_names(self) -> None:
        for bad in ["../escape", "Upper", "-leading", "trailing-", "a/b", "ultron-prime", "teams", "roles"]:
            with self.assertRaises(ValueError):
                self.core.create_team(slug=bad, name="Bad", mission="Bad")

        self.core.create_team(slug="alpha", name="Alpha", mission="Alpha mission")
        with self.assertRaises(ValueError):
            self.core.add_role("alpha", "lead", "Duplicate Lead", "Should fail")
        with self.assertRaises(ValueError):
            self.core.add_role("alpha", "prime", "Reserved Role", "Should fail")

    def test_render_spawn_invariants_and_brace_safety(self) -> None:
        self.core.create_team(slug="core-eng", name="Core Eng", mission="Build systems")
        self.core.add_role(
            team_slug="core-eng",
            role="auditor",
            title="Security Auditor",
            responsibilities="Audit code with zero write privileges",
            model="gemini-4-hydrogen-medium",
            write_tools=False,
        )
        charter_file = self.root / "ultron" / "hive" / "core-eng" / "AGENTS.md"
        charter_file.write_text(
            charter_file.read_text(encoding="utf-8") + '\nExample config: `{"strict": true, "retries": 3}`\n',
            encoding="utf-8",
        )

        specs = self.core.render_spawn("core-eng", mission_brief="Audit repository layout.")
        self.assertEqual(len(specs), 2)
        lead_spec, auditor_spec = specs[0], specs[1]

        self.assertEqual(lead_spec["agent_id"], "core-eng/lead")
        self.assertEqual(lead_spec["session_name"], "ultron--core-eng--lead")
        self.assertEqual(lead_spec["antigravity_model"], "")
        self.assertIn('{"strict": true, "retries": 3}', lead_spec["role_context"])
        self.assertIn("--visibility personal", lead_spec["role_context"])

        self.assertEqual(auditor_spec["agent_id"], "core-eng/auditor")
        self.assertTrue(auditor_spec["read_only_mode"])
        self.assertEqual(auditor_spec["session_name"], "ultron--core-eng--auditor")
        self.assertIn("[READ-ONLY ROLE MODE]", auditor_spec["role_context"])
        self.assertEqual(auditor_spec["antigravity_model"], "gemini-4-hydrogen-medium")

    def test_lifecycle_guards_whois_and_clean_git_working_tree(self) -> None:
        self.core.create_team(slug="parent-t", name="Parent", mission="Parent team")
        self.core.add_role("parent-t", "coder", "Coder", "Write code")
        self.core.create_team(
            slug="child-t", name="Child", mission="Child team", parent_team="parent-t"
        )

        team_json_before = (self.root / "ultron" / "hive" / "parent-t" / "team.json").read_text(encoding="utf-8")
        role_json_before = (
            self.root / "ultron" / "hive" / "parent-t" / "roles" / "lead" / "role.json"
        ).read_text(encoding="utf-8")

        self.core.register_prime("00000000-0000-0000-0000-000000000001")

        # Cannot activate child while parent is disabled
        with self.assertRaises(ValueError):
            self.core.activate_team("child-t", {"lead": "uuid-child-lead"})

        # Cannot activate specialist while team lead is disabled
        with self.assertRaises(ValueError):
            self.core.activate_agent("parent-t/coder", "uuid-parent-coder")

        # Activate parent, then child
        self.core.activate_team(
            "parent-t", {"lead": "uuid-parent-lead", "coder": "uuid-parent-coder"}
        )
        self.core.activate_team("child-t", {"lead": "uuid-child-lead"})

        # Ephemeral activations MUST NOT mutate Git-tracked team.json or role.json!
        self.assertEqual(
            team_json_before,
            (self.root / "ultron" / "hive" / "parent-t" / "team.json").read_text(encoding="utf-8"),
        )
        self.assertEqual(
            role_json_before,
            (self.root / "ultron" / "hive" / "parent-t" / "roles" / "lead" / "role.json").read_text(
                encoding="utf-8"
            ),
        )

        # Verify whois --id-only contract on active agent
        ok_who = self.run_cli("whois", "parent-t/lead", "--id-only")
        self.assertEqual(ok_who.returncode, 0)
        self.assertEqual(ok_who.stdout.strip(), "uuid-parent-lead")
        self.assertEqual(ok_who.stderr, "")

        # Cannot disable lead alone while specialist is active
        with self.assertRaises(ValueError):
            self.core.disable_agent("parent-t/lead")

        # Cannot disable parent-t without --cascade while child-t is active
        with self.assertRaises(ValueError):
            self.core.prepare_disable("parent-t", cascade=False)
        with self.assertRaises(ValueError):
            self.core.disable_team("parent-t", cascade=False)

        # Cascade disable succeeds and returns all 3 UUIDs
        plan = self.core.disable_team("parent-t", cascade=True)
        self.assertEqual(
            set(plan["conversation_ids_to_kill"]),
            {"uuid-parent-lead", "uuid-parent-coder", "uuid-child-lead"},
        )

        # Verify whois --id-only on disabled agent writes NOTHING to stdout and exits 1
        disabled_who = self.run_cli("whois", "parent-t/lead", "--id-only")
        self.assertEqual(disabled_who.returncode, 1)
        self.assertEqual(disabled_who.stdout, "")
        self.assertIn("DISABLED", disabled_who.stderr)

    def test_visibility_isolation_append_only_jsonl_and_short_ids(self) -> None:
        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="team-a", name="Team A", mission="Alpha")
        self.core.add_role("team-a", "coder", "Coder", "Code")
        self.core.create_team(
            slug="team-a1", name="Team A1", mission="Alpha Sub", parent_team="team-a"
        )
        self.core.create_team(slug="team-b", name="Team B", mission="Beta")

        self.core.activate_team("team-a", {"lead": "uuid-a-lead-v1", "coder": "uuid-a-coder-v1"})
        self.core.activate_team("team-a1", {"lead": "uuid-a1-lead-v1"})
        self.core.activate_team("team-b", {"lead": "uuid-b-lead-v1"})

        t_personal = self.core.create_thread(
            title="Coder JSONL Lesson",
            author="team-a/coder",
            visibility="personal",
            category="lesson",
            content="Use append_jsonl_event with fcntl.flock.",
        )
        t_team_a = self.core.create_thread(
            title="Team A Sprint Plan",
            author="team-a/lead",
            visibility="team",
            category="task",
            content="Implement parser module.",
        )
        t_handoff = self.core.create_thread(
            title="Subtask Delegation to A1",
            author="team-a/lead",
            visibility="team",
            with_team="team-a1",
            category="task",
            content="Please validate token schema.",
        )
        t_global = self.core.create_thread(
            title="Global Coding Standard",
            author="ultron-prime",
            visibility="global",
            category="architecture",
            content="Zero third-party dependencies in core.",
        )

        # Verify pure append-only JSONL behavior (earlier lines never mutated)
        handoff_file = self.root / "ultron" / "core" / "threads" / f"{t_handoff['thread_id']}.jsonl"
        line1_before = handoff_file.read_text(encoding="utf-8").splitlines()[0]

        # Reply and set-status using ONLY the 8-hex short suffix of thread_id!
        short_handoff = t_handoff["thread_id"].rsplit("-", 1)[-1]
        self.core.add_post(
            short_handoff,
            author="team-a1/lead",
            content="Acknowledged via short ID, starting validation.",
        )
        self.assertTrue(self.core.set_thread_status(short_handoff, "resolved", as_agent="team-a/lead"))

        lines_after = handoff_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines_after), 3)
        self.assertEqual(lines_after[0], line1_before)

        # Missing identity must fail loud
        with self.assertRaises(PermissionError):
            self.core.list_threads()
        with self.assertRaises(PermissionError):
            self.core.get_thread(t_global["thread_id"])
        with self.assertRaises(PermissionError):
            self.core.search("fcntl.flock")
        with self.assertRaises(PermissionError):
            self.core.list_threads(as_agent="team-b/lead", show_all=True)

        # Visibility checks per role
        coder_ids = {t["id"] for t in self.core.list_threads(as_agent="team-a/coder")}
        self.assertEqual(
            coder_ids,
            {
                t_personal["thread_id"],
                t_team_a["thread_id"],
                t_handoff["thread_id"],
                t_global["thread_id"],
            },
        )
        lead_a_ids = {t["id"] for t in self.core.list_threads(as_agent="team-a/lead")}
        self.assertEqual(
            lead_a_ids,
            {t_team_a["thread_id"], t_handoff["thread_id"], t_global["thread_id"]},
        )
        lead_a1_ids = {t["id"] for t in self.core.list_threads(as_agent="team-a1/lead")}
        self.assertEqual(lead_a1_ids, {t_handoff["thread_id"], t_global["thread_id"]})
        lead_b_ids = {t["id"] for t in self.core.list_threads(as_agent="team-b/lead")}
        self.assertEqual(lead_b_ids, {t_global["thread_id"]})

        # Search respects visibility
        self.assertEqual(len(self.core.search("fcntl.flock", as_agent="team-a/coder")), 1)
        self.assertEqual(len(self.core.search("fcntl.flock", as_agent="team-a/lead")), 0)
        self.assertEqual(len(self.core.search("fcntl.flock", show_all=True)), 1)

        # Unauthorized view & reply blocked
        with self.assertRaises(PermissionError):
            self.core.get_thread(t_personal["thread_id"], as_agent="team-a/lead")
        with self.assertRaises(PermissionError):
            self.core.add_post(t_team_a["thread_id"], author="team-b/lead", content="Intrusion!")
        with self.assertRaises(PermissionError):
            self.core.add_post(t_handoff["thread_id"], author="team-b/lead", content="Intrusion!")

        # Disable & respawn team-a with brand-new UUIDs -> personal memory still belongs to team-a/coder
        self.core.disable_team("team-a", cascade=True)
        self.core.activate_team("team-a", {"lead": "uuid-a-lead-v2", "coder": "uuid-a-coder-v2"})
        personal_after = self.core.list_threads(as_agent="team-a/coder", visibility="personal")
        self.assertEqual(len(personal_after), 1)
        self.assertEqual(personal_after[0]["id"], t_personal["thread_id"])

        # Non-prime cannot reclassify
        with self.assertRaises(PermissionError):
            self.core.reclassify_thread(
                t_personal["thread_id"], visibility="global", as_agent="team-a/lead"
            )

        # Reclassify personal lesson -> global standard by ULTRON PRIME
        self.core.reclassify_thread(
            t_personal["thread_id"], visibility="global", as_agent="ultron-prime"
        )
        self.assertEqual(len(self.core.search("fcntl.flock", as_agent="team-b/lead")), 1)

    def test_reclassify_target_existence_and_set_status_auth(self) -> None:
        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="team-a", name="Team A", mission="Alpha")
        self.core.create_team(slug="team-b", name="Team B", mission="Beta")

        t = self.core.create_thread(
            title="Scoped Task",
            author="team-a/lead",
            visibility="team",
            content="Task body",
        )
        tid = t["thread_id"]

        self.assertTrue(self.core.set_thread_status(tid, "resolved", as_agent="team-a/lead"))
        with self.assertRaises(PermissionError):
            self.core.set_thread_status(tid, "open", as_agent="team-b/lead")

        with self.assertRaises(ValueError):
            self.core.reclassify_thread(
                tid, visibility="team", team_slug="ghost-team", show_all=True
            )
        with self.assertRaises(ValueError):
            self.core.reclassify_thread(
                tid, visibility="team", team_slug="team-a", with_team="ghost-subteam", show_all=True
            )
        with self.assertRaises(ValueError):
            self.core.reclassify_thread(
                tid, visibility="personal", owner_agent="ghost-team/coder", show_all=True
            )

    def test_punctuation_and_multitoken_search_plus_directory_warning(self) -> None:
        self.core.register_prime("uuid-prime-live")
        self.core.create_team(slug="parent-t", name="Parent", mission="Parent")
        self.core.create_team(
            slug="child-t", name="Child", mission="Child", parent_team="parent-t"
        )

        self.core.activate_team("child-t", {"lead": "uuid-child"}, allow_detached=True)
        dir_entry = self.core.directory("child-t/lead")
        self.assertTrue(dir_entry["superior_disabled"])
        self.assertTrue(dir_entry["parent_disabled_warning"])
        self.assertEqual(dir_entry["prime_fallback"]["conversation_id"], "uuid-prime-live")

        self.core.create_thread(
            title="JSON Config Syntax",
            author="child-t/lead",
            visibility="personal",
            content='Config snippet: {"strict": true} and status:active OR ("unclosed C++',
        )
        self.assertEqual(
            len(self.core.search('status:active OR ("unclosed', as_agent="child-t/lead")), 1
        )
        # Multi-token split search across title + content
        self.assertEqual(
            len(self.core.search("config c++", as_agent="child-t/lead")), 1
        )
        self.assertEqual(
            len(self.core.search('status:active OR ("unclosed', as_agent="parent-t/lead")), 0
        )

    def test_real_git_branch_union_merge_conflict_free(self) -> None:
        """
        End-to-end Git test: two divergent Git branches concurrently append replies/status
        to the EXACT SAME .jsonl thread AND create separate teams, then `git merge` cleanly
        with zero conflicts thanks to `.gitattributes` (`*.jsonl merge=union`) and Hive manifests!
        """
        def git(*gargs: str) -> None:
            res = subprocess.run(
                ["git", *gargs],
                cwd=str(self.root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=f"git {gargs} failed: {res.stderr}\n{res.stdout}")

        git("init", "-b", "main")
        git("config", "user.name", "ULTRON Test")
        git("config", "user.email", "ultron@example.com")

        self.core.create_team(slug="shared", name="Shared Team", mission="Shared coordination")
        t = self.core.create_thread(
            title="Cross-Branch Design Thread",
            author="shared/lead",
            visibility="team",
            content="Initial proposal on main.",
        )
        tid = t["thread_id"]

        # Activate team -> verify .runtime/ is gitignored so git status only sees real files!
        self.core.activate_team("shared", {"lead": "uuid-shared-lead"})
        git("add", ".")
        git("commit", "-m", "feat: initial shared team and thread")

        status_after_commit = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(status_after_commit, "")

        # Branch A: reply + status update + create team-alpha
        git("checkout", "-b", "branch-a")
        core_a = UltronCore(repo_root=self.root)
        core_a.create_team(slug="team-alpha", name="Alpha", mission="Branch A team")
        core_a.add_post(tid, author="shared/lead", content="Reply from branch-a")
        core_a.set_thread_status(tid, "in_progress", as_agent="shared/lead")
        git("add", ".")
        git("commit", "-m", "feat(a): reply and team-alpha")

        # Branch B (from main): reply to SAME thread + create team-beta
        git("checkout", "main")
        git("checkout", "-b", "branch-b")
        core_b = UltronCore(repo_root=self.root)
        core_b.create_team(slug="team-beta", name="Beta", mission="Branch B team")
        core_b.add_post(tid, author="shared/lead", content="Concurrent reply from branch-b")
        git("add", ".")
        git("commit", "-m", "feat(b): concurrent reply and team-beta")

        # Merge branch-a into branch-b -> MUST succeed with zero conflicts!
        git("merge", "--no-edit", "branch-a")

        merged_core = UltronCore(repo_root=self.root)
        self.assertTrue(merged_core.verify()["ok"])
        self.assertEqual(
            {tm["slug"] for tm in merged_core.list_teams()},
            {"shared", "team-alpha", "team-beta"},
        )
        merged_thread = merged_core.get_thread(tid, show_all=True)
        assert merged_thread is not None
        self.assertEqual(merged_thread["status"], "in_progress")
        self.assertEqual(merged_thread["post_count"], 3)
        bodies = [p["content"] for p in merged_thread["posts"]]
        self.assertIn("Reply from branch-a", bodies)
        self.assertIn("Concurrent reply from branch-b", bodies)

    def test_soft_reference_survival_on_team_removal_and_nested_cwd(self) -> None:
        self.core.create_team(slug="root-t", name="Root", mission="Root")
        nested_ws = self.root / "ultron" / "hive" / "root-t" / "roles" / "lead" / "workspace"

        res = self.run_cli("stats", "--json", cwd=nested_ws)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertEqual(json.loads(res.stdout)["total_teams"], 1)

        t1 = self.core.create_thread(
            title="Persistent Knowledge",
            author="root-t/lead",
            visibility="team",
            content="Keep this history across team removals.",
        )
        self.core.remove_team("root-t", delete_files=True)
        self.assertEqual(self.core.get_stats()["total_teams"], 0)
        surviving = self.core.get_thread(t1["thread_id"], show_all=True)
        assert surviving is not None
        self.assertEqual(surviving["title"], "Persistent Knowledge")

    def test_tier2_audit_regressions_ghost_sessions_partial_and_directory(self) -> None:
        # 1. Layer-1 lead directory before register-prime must warn superior_disabled=True
        self.core.create_team(slug="ghost", name="Ghost Team", mission="Test ghost sessions")
        self.core.add_role("ghost", "coder", "Coder", "Write code")
        c_unreg = self.core.directory("ghost/lead")
        self.assertEqual(c_unreg["superior"], "ultron-prime")
        self.assertTrue(c_unreg["superior_disabled"])
        self.assertTrue(c_unreg["parent_disabled_warning"])

        # 2. activate_team --partial MUST still reject inactive lead unless --allow-detached
        with self.assertRaises(ValueError):
            self.core.activate_team("ghost", {"coder": "uuid-coder"}, partial=True)
        # Missing specialist UUID without partial=True must also fail loud
        with self.assertRaises(ValueError):
            self.core.activate_team("ghost", {"lead": "uuid-lead"}, partial=False)
        # With partial=True and lead included, activation succeeds cleanly
        self.core.activate_team("ghost", {"lead": "uuid-lead"}, partial=True)
        self.core.activate_agent("ghost/coder", "uuid-coder")

        # 3. Simulate external branch checkout deleting ultron/hive/ghost while .runtime/sessions.json stays
        shutil.rmtree(self.root / "ultron" / "hive" / "ghost")

        # verify() must detect orphan runtime sessions fail-loud, and --prune-orphans repairs them
        with self.assertRaises(ValueError):
            self.core.verify(prune_orphans=False)

        # Re-inject ghost sessions to also test create_team / add_role automatic purge
        recreated = self.core.create_team(slug="ghost", name="Ghost Reborn", mission="Fresh start")
        self.assertEqual(recreated["status"], "disabled")
        self.assertEqual(recreated["roles"][0]["status"], "disabled")
        self.assertEqual(recreated["roles"][0]["conversation_id"], "")

        # Inject stale role session manually before add_role -> add_role must purge it and start disabled
        sess_path = self.root / "ultron" / "core" / ".runtime" / "sessions.json"
        sess_data = json.loads(sess_path.read_text(encoding="utf-8"))
        sess_data["agents"]["ghost/coder"] = {
            "conversation_id": "stale-coder-uuid",
            "last_seen": "2026-11-07T00:00:00Z",
            "status": "active",
        }
        sess_data["agents"]["orphan-team/lead"] = {
            "conversation_id": "stale-orphan-uuid",
            "last_seen": "2026-11-07T00:00:00Z",
            "status": "active",
        }
        sess_path.write_text(json.dumps(sess_data) + "\n", encoding="utf-8")

        reborn_coder = self.core.add_role("ghost", "coder", "Coder", "Fresh coder")
        self.assertEqual(reborn_coder["status"], "disabled")
        self.assertEqual(reborn_coder["conversation_id"], "")

        # verify --prune-orphans cleans orphan-team/lead
        healed = self.core.verify(prune_orphans=True)
        self.assertEqual(healed["pruned_orphan_sessions"], ["orphan-team/lead"])
        self.assertTrue(self.core.verify(prune_orphans=False)["ok"])

    def test_external_target_repo_inheritance_override_and_spawn(self) -> None:
        ext_game = self.root.parent / "game_dev_trial"
        ext_xcom = self.root.parent / "XCOMBench"

        t_game = self.core.create_team(
            slug="game-team",
            name="Game Dev Team",
            mission="Build game prototype",
            target_repo=str(ext_game),
        )
        self.assertEqual(t_game["target_repo"], str(ext_game))
        self.assertEqual(t_game["target_repo_abs"], str(ext_game.resolve()))

        # Child team inherits parent target_repo automatically when omitted
        t_child = self.core.create_team(
            slug="game-ui",
            name="Game UI Subteam",
            mission="Build HUD",
            parent_team="game-team",
        )
        self.assertEqual(t_child["target_repo"], str(ext_game))

        # Role can optionally override target_repo
        r_override = self.core.add_role(
            team_slug="game-team",
            role="benchmarker",
            title="Benchmark Specialist",
            responsibilities="Run XCOM benchmarks",
            target_repo="~/Dev/XCOMBench",
        )
        self.assertEqual(r_override["target_repo"], "~/Dev/XCOMBench")
        self.assertTrue(r_override["target_repo_abs"].endswith("XCOMBench"))

        # render-spawn injects Dual-Directory Execution Rule
        specs = {s["role"]: s for s in self.core.render_spawn("game-team")}
        self.assertIn("Dual-Directory Execution Rule", specs["lead"]["role_context"])
        self.assertIn(str(ext_game.resolve()), specs["lead"]["role_context"])
        self.assertIn("XCOMBench", specs["benchmarker"]["role_context"])

        # Target repo guideline detection
        ext_game.mkdir(parents=True, exist_ok=True)
        (ext_game / "AGENTS.md").write_text("# Game Repo Guidelines\nCommit early and often.\n", encoding="utf-8")
        specs_with_guidelines = {s["role"]: s for s in self.core.render_spawn("game-team")}
        prompt = specs_with_guidelines["lead"]["role_context"]
        self.assertIn("Project Guidelines Detected:", prompt)
        self.assertIn("`AGENTS.md`", prompt)
        self.assertIn("Target Project Guidelines", prompt)

        # set-target-repo CLI updates and clears cleanly
        res_set = self.run_cli("set-target-repo", "game-team", str(ext_xcom), "--cascade")
        self.assertEqual(res_set.returncode, 0, msg=res.stderr if "res" in locals() else res_set.stderr)
        self.assertEqual(self.core.get_team("game-ui")["target_repo"], str(ext_xcom))

        res_clear = self.run_cli("set-target-repo", "game-team", "--clear", "--cascade")
        self.assertEqual(res_clear.returncode, 0, msg=res_clear.stderr)
        self.assertEqual(self.core.get_team("game-team")["target_repo"], "")
        self.assertEqual(self.core.get_team("game-ui")["target_repo"], "")

    def test_team_blueprints_coding_light_direct_peers_and_save_blueprint(self) -> None:
        bps = self.core.list_blueprints()
        bp_slugs = [b["slug"] for b in bps]
        self.assertIn("coding-light", bp_slugs)
        self.assertIn("tech-docs", bp_slugs)
        self.assertIn("thought-leadership", bp_slugs)

        bp_info = self.core.get_blueprint("coding-light")
        self.assertEqual(bp_info["role_names"], ["lead", "spec", "dev", "qa"])

        td_info = self.core.get_blueprint("tech-docs")
        self.assertEqual(td_info["role_names"], ["lead", "writer", "visualizer", "auditor"])

        tl_info = self.core.get_blueprint("thought-leadership")
        self.assertEqual(
            tl_info["role_names"],
            ["lead", "drafter", "fact-checker", "voice-style-qa", "anti-slop-qa"],
        )

        # Instantiate a thought-leadership team and verify all three QA gates are read-only
        tl_team = self.core.create_team(
            slug="editorial-pod",
            blueprint="thought-leadership",
            mission="Write launch essay on pure Git-native multi-agent systems",
        )
        self.assertEqual(tl_team["blueprint"], "thought-leadership")
        tl_specs = {s["role"]: s for s in self.core.render_spawn("editorial-pod")}
        self.assertTrue(tl_specs["fact-checker"]["read_only_mode"])
        self.assertTrue(tl_specs["voice-style-qa"]["read_only_mode"])
        self.assertTrue(tl_specs["anti-slop-qa"]["read_only_mode"])
        for qa_role in ("fact-checker", "voice-style-qa", "anti-slop-qa"):
            self.assertIn("[READ-ONLY ROLE MODE]", tl_specs[qa_role]["role_context"])
        self.assertIn("FACTS & PROVENANCE CERTIFIED", tl_specs["fact-checker"]["role_context"])
        self.assertIn("git log --all -S", tl_specs["fact-checker"]["role_context"])
        self.assertIn("<!-- SOURCE:", tl_specs["fact-checker"]["role_context"])
        self.assertIn("<!-- SOURCE:", tl_specs["drafter"]["role_context"])
        self.assertIn("STYLE_GUIDE.md", tl_specs["drafter"]["role_context"])
        self.assertIn("STYLE_GUIDE.md", tl_specs["voice-style-qa"]["role_context"])
        self.assertIn("Triple Read-Only QA", tl_specs["lead"]["role_context"])
        self.assertIn(
            "Mandatory Anti-Slop Inspection Categories",
            tl_specs["anti-slop-qa"]["role_context"],
        )

        # Instantiate a tech-docs team and verify auditor is read-only
        td_team = self.core.create_team(
            slug="docs-pod",
            blueprint="tech-docs",
            mission="Document system architecture and visual showcase",
        )
        self.assertEqual(td_team["blueprint"], "tech-docs")
        td_specs = {s["role"]: s for s in self.core.render_spawn("docs-pod")}
        self.assertTrue(td_specs["auditor"]["read_only_mode"])
        self.assertIn(
            "[READ-ONLY ROLE MODE]",
            td_specs["auditor"]["role_context"],
        )
        self.assertIn(
            "Strict Inline SVG Markup Hygiene",
            td_specs["visualizer"]["role_context"],
        )

        # Instantiate a team from coding-light blueprint via CLI without needing --name
        res_ct = self.run_cli(
            "create-team",
            "--slug",
            "alpha-code",
            "--blueprint",
            "coding-light",
            "--mission",
            "Build high-speed parser module",
            "--target-repo",
            "~/Dev/game_dev_trial",
        )
        self.assertEqual(res_ct.returncode, 0, msg=res_ct.stderr)

        team = self.core.get_team("alpha-code")
        assert team is not None
        self.assertEqual(team["blueprint"], "coding-light")
        self.assertEqual(team["name"], "Coding Team Light (alpha-code)")
        self.assertEqual(
            [r["agent_id"] for r in team["roles"]],
            ["alpha-code/lead", "alpha-code/dev", "alpha-code/qa", "alpha-code/spec"],
        )

        # Verify direct intra-team peer discovery via directory
        dev_dir = self.core.directory("alpha-code/dev")
        self.assertEqual(dev_dir["superior"], "alpha-code/lead")
        team_members = self.core.directory(team_slug="alpha-code", include_all=True)
        self.assertEqual(
            [m["agent_id"] for m in team_members],
            ["alpha-code/lead", "alpha-code/dev", "alpha-code/qa", "alpha-code/spec"],
        )

        # Verify render-spawn includes blueprint workflow & role-specific protocols
        specs = {s["role"]: s for s in self.core.render_spawn("alpha-code")}
        self.assertIn(
            "Formal Intra-Team Workflow (`coding-light` State Machine)",
            specs["spec"]["role_context"],
        )
        self.assertIn(
            "Phase 4 — Final Spec & Architectural Compliance Audit",
            specs["spec"]["role_context"],
        )
        self.assertIn(
            "Phase 3 — Rigorous Verification Against the Spec",
            specs["qa"]["role_context"],
        )
        self.assertIn(
            "Collaborate Directly Within Your Team:",
            specs["dev"]["role_context"],
        )

        # Test user-extensible save-blueprint -> instantiate round-trip
        saved_bp = self.core.save_blueprint(
            team_slug="alpha-code",
            blueprint_slug="custom-pod",
            name="Custom Engineering Pod",
            description="Exported from alpha-code",
        )
        self.assertEqual(saved_bp["slug"], "custom-pod")
        cloned_team = self.core.create_team(
            slug="beta-code",
            blueprint="custom-pod",
            mission="Build second module",
        )
        self.assertEqual(cloned_team["blueprint"], "custom-pod")
        self.assertEqual(len(cloned_team["roles"]), 4)
        self.assertIn(
            "beta-code/spec",
            (self.root / "ultron" / "hive" / "beta-code" / "AGENTS.md").read_text(encoding="utf-8"),
        )

    def test_coding_light_incorporates_target_repo_guidelines(self) -> None:
        spec_tmpl = (REPO_ROOT / "ultron" / "core" / "blueprints" / "coding-light" / "roles" / "spec.md.tmpl").read_text(encoding="utf-8")
        dev_tmpl = (REPO_ROOT / "ultron" / "core" / "blueprints" / "coding-light" / "roles" / "dev.md.tmpl").read_text(encoding="utf-8")
        qa_tmpl = (REPO_ROOT / "ultron" / "core" / "blueprints" / "coding-light" / "roles" / "qa.md.tmpl").read_text(encoding="utf-8")

        self.assertIn("Project Guidelines & Invariants", spec_tmpl)
        self.assertIn("Project Developer Guidelines", dev_tmpl)
        self.assertIn("target repository's developer guidelines", qa_tmpl)

    def test_brainstorm_blueprints_are_generic_and_render_cleanly(self) -> None:
        bp_slugs = {b["slug"] for b in self.core.list_blueprints()}
        self.assertIn("brainstorm", bp_slugs)
        self.assertIn("brainstorm-deep", bp_slugs)

        for bp_slug in ("brainstorm", "brainstorm-deep"):
            bp_info = self.core.get_blueprint(bp_slug)
            self.assertEqual(bp_info["role_names"], ["lead", "explorer", "analyst", "critic"])
            for role in bp_info["roles"]:
                self.assertIn(role["recommended_tier"], ("small", "medium", "large"))

            bp_dir = REPO_ROOT / "ultron" / "core" / "blueprints" / bp_slug
            for tmpl_path in [bp_dir / "team_agents.md.tmpl", *sorted((bp_dir / "roles").glob("*.md.tmpl"))]:
                text = tmpl_path.read_text(encoding="utf-8")
                self.assertTrue(text.strip(), msg=f"Empty template {tmpl_path}")

            team_slug = f"test-{bp_slug}"
            team = self.core.create_team(
                slug=team_slug,
                blueprint=bp_slug,
                mission="Design next-gen telemetry CLI",
                target_repo="~/Dev/sample_repo",
            )
            self.assertEqual(team["blueprint"], bp_slug)
            agy_specs = {s["role"]: s for s in self.core.render_spawn(team_slug, harness="antigravity")}
            cc_specs = {s["role"]: s for s in self.core.render_spawn(team_slug, harness="claude-code")}
            self.assertEqual(set(agy_specs.keys()), {"lead", "explorer", "analyst", "critic"})
            for r_slug in ("lead", "explorer", "analyst", "critic"):
                prompt = agy_specs[r_slug]["role_context"]
                self.assertNotIn("{{", prompt, msg=f"Unrendered placeholder in {bp_slug}/{r_slug}")
                self.assertIn(f"{team_slug}/{r_slug}", prompt)
                self.assertEqual(agy_specs[r_slug]["antigravity_model"], "")
                self.assertEqual(cc_specs[r_slug]["claude_model"], "")

    def test_ui_studio_blueprint_renders_cleanly_and_enforces_read_only_critic(self) -> None:
        bp_slugs = {b["slug"] for b in self.core.list_blueprints()}
        self.assertIn("ui-studio", bp_slugs)

        bp_info = self.core.get_blueprint("ui-studio")
        self.assertEqual(
            bp_info["role_names"],
            ["lead", "ux-architect", "visual-crafter", "ux-critic"],
        )
        for role in bp_info["roles"]:
            self.assertIn(role["recommended_tier"], ("small", "medium", "large"))

        team = self.core.create_team(
            slug="ui-pod",
            blueprint="ui-studio",
            mission="Design mobile tactical HUD, design tokens, and SVG asset kit",
            target_repo="~/Dev/sample_app",
        )
        self.assertEqual(team["blueprint"], "ui-studio")
        agy_specs = {s["role"]: s for s in self.core.render_spawn("ui-pod", harness="antigravity")}
        cc_specs = {s["role"]: s for s in self.core.render_spawn("ui-pod", harness="claude-code")}
        self.assertEqual(
            set(agy_specs.keys()),
            {"lead", "ux-architect", "visual-crafter", "ux-critic"},
        )
        self.assertFalse(agy_specs["lead"]["read_only_mode"])
        self.assertFalse(agy_specs["ux-architect"]["read_only_mode"])
        self.assertFalse(agy_specs["visual-crafter"]["read_only_mode"])
        self.assertTrue(agy_specs["ux-critic"]["read_only_mode"])
        self.assertIn(
            "[READ-ONLY ROLE MODE]",
            agy_specs["ux-critic"]["role_context"],
        )
        self.assertIn(
            "Mandatory Form-Factor Envelope Profiles",
            agy_specs["ux-architect"]["role_context"],
        )
        for r_slug in ("lead", "ux-architect", "visual-crafter", "ux-critic"):
            prompt = agy_specs[r_slug]["role_context"]
            self.assertNotIn("{{", prompt, msg=f"Unrendered placeholder in ui-studio/{r_slug}")
            self.assertIn(f"ui-pod/{r_slug}", prompt)
            self.assertEqual(agy_specs[r_slug]["antigravity_model"], "")
            self.assertEqual(cc_specs[r_slug]["claude_model"], "")

    def test_shared_service_blueprints_render_read_only_and_roundtrip_save(self) -> None:
        bp_slugs = {b["slug"] for b in self.core.list_blueprints()}
        expected_rosters = {
            "shared-code-audit": [
                "lead",
                "security-auditor",
                "perf-reliability-auditor",
                "arch-auditor",
            ],
            "shared-qa": [
                "lead",
                "integration-qa",
                "regression-qa",
                "env-packaging-qa",
            ],
        }
        for bp_slug, expected_roles in expected_rosters.items():
            self.assertIn(bp_slug, bp_slugs)
            bp_info = self.core.get_blueprint(bp_slug)
            self.assertEqual(bp_info["role_names"], expected_roles)
            for role in bp_info["roles"]:
                self.assertIn(role["recommended_tier"], ("small", "medium", "large"))
                self.assertFalse(role["write_tools"], msg=f"{bp_slug}/{role['role']} must be read-only")

            t_slug = f"{bp_slug}-inst"
            ext_path = "~/Dev/sample_shared_target"
            team = self.core.create_team(
                slug=t_slug,
                blueprint=bp_slug,
                lifespan="permanent",
                mission=f"Standing {bp_slug} service",
                target_repo=ext_path,
            )
            self.assertEqual(team["blueprint"], bp_slug)
            self.assertEqual(team["lifespan"], "permanent")

            for h_name in ("antigravity", "claude-code", "codex"):
                specs = {s["role"]: s for s in self.core.render_spawn(t_slug, harness=h_name)}
                self.assertEqual(set(specs.keys()), set(expected_roles))
                for r_slug in expected_roles:
                    sp = specs[r_slug]
                    self.assertTrue(sp["read_only_mode"], msg=f"{bp_slug}/{r_slug} on {h_name} must be read-only")
                    ctx = sp["role_context"]
                    self.assertNotIn("{{", ctx, msg=f"Unrendered placeholder in {bp_slug}/{r_slug} ({h_name})")
                    self.assertIn("[READ-ONLY ROLE MODE]", ctx)
                    self.assertIn(f"{t_slug}/{r_slug}", ctx)
                    if h_name == "antigravity":
                        if r_slug == "lead":
                            self.assertIn("*/30 * * * *", ctx)
                        else:
                            self.assertIn("Do **not** arm a recurring cron", ctx)

            # Verify save_blueprint() round-trip re-parameterizes Target Project Repository cleanly
            saved_slug = f"{bp_slug}-saved"
            saved = self.core.save_blueprint(
                team_slug=t_slug,
                blueprint_slug=saved_slug,
                name=f"Saved {bp_slug}",
                description="Round-trip check",
            )
            saved_team_tmpl = (Path(saved["blueprint_path"]) / "team_agents.md.tmpl").read_text(encoding="utf-8")
            self.assertIn("{{TARGET_REPO_DISPLAY}}", saved_team_tmpl)
            self.assertNotIn(ext_path, saved_team_tmpl)

    def test_projects_catalog_hierarchy_relationships_and_cli(self) -> None:
        self.assertFalse((self.root / "ultron" / "core" / "projects").exists())

        # Root monorepo project + 2-level nested subprojects
        suite = self.core.create_project(
            slug="game-suite",
            name="Game Dev Suite",
            description="Monorepo of experimental games and shared native addons",
            repo_path="~/Dev/game_suite",
        )
        self.assertEqual(suite["layer"], 1)
        self.assertEqual(suite["effective_target_path"], "~/Dev/game_suite")
        self.assertEqual(suite["subpath"], "")

        apps = self.core.create_project(
            slug="mobile-apps",
            name="Mobile Apps Folder",
            subpath="\\apps\\",
            parent_project="game-suite",
        )
        self.assertEqual(apps["subpath"], "apps")
        self.assertEqual(apps["effective_target_path"], "~/Dev/game_suite/apps")

        noir = self.core.create_project(
            slug="noir-mystery",
            name="Noir Mystery",
            subpath="noir_mystery/",
            parent_project="mobile-apps",
        )
        self.assertEqual(noir["layer"], 3)
        self.assertEqual(noir["lineage"], ["game-suite", "mobile-apps", "noir-mystery"])
        self.assertEqual(noir["effective_repo_path"], "~/Dev/game_suite")
        self.assertEqual(noir["effective_target_path"], "~/Dev/game_suite/apps/noir_mystery")

        # Subproject overriding repo_path resets ancestor subpath segments
        addon = self.core.create_project(
            slug="local-llm-addon",
            name="Local LLM Addon",
            repo_path="~/Dev/local_llm_addon",
            subpath="  /  ",
            parent_project="game-suite",
        )
        self.assertEqual(addon["subpath"], "")
        self.assertEqual(addon["effective_target_path"], "~/Dev/local_llm_addon")

        # Reject invalid subpaths (absolute, ~, traversal)
        for bad_sub in ("../escape", "/etc/passwd", "~/escape", "a/../b"):
            with self.subTest(bad_sub=bad_sub):
                with self.assertRaises(ValueError):
                    self.core.create_project(slug="bad-p", name="Bad", subpath=bad_sub)

        # Pre-write cycle detection & missing parent rejection
        with self.assertRaisesRegex(ValueError, "Cycle detected"):
            self.core.update_project("game-suite", parent_project="noir-mystery")
        self.assertIsNone(self.core.get_project("game-suite")["parent_project"])
        with self.assertRaisesRegex(ValueError, "missing|does not exist"):
            self.core.update_project("noir-mystery", parent_project="nonexistent")

        # Relationships: link-project, upsert, unlink, and cascade removal pruning
        self.core.link_projects("noir-mystery", "local-llm-addon", relation="depends_on", note="Inference")
        self.core.link_projects("noir-mystery", "local-llm-addon", relation="depends_on", note="Updated note")
        fetched = self.core.get_project("noir-mystery")
        assert fetched is not None
        self.assertEqual(len(fetched["relationships"]), 1)
        self.assertEqual(fetched["relationships"][0]["note"], "Updated note")

        res_cli = self.run_cli("projects", "--json")
        self.assertEqual(res_cli.returncode, 0, msg=res_cli.stderr)
        self.assertEqual(len(json.loads(res_cli.stdout)), 4)

        # Archiving parent with non-archived subprojects must fail loud
        with self.assertRaisesRegex(ValueError, "non-archived subprojects"):
            self.core.update_project("game-suite", status="archived")

        # Archiving leaf hides it from default list_projects() unless include_archived=True
        self.core.update_project("local-llm-addon", status="archived")
        self.assertEqual(len(self.core.list_projects()), 3)
        self.assertEqual(len(self.core.list_projects(include_archived=True)), 4)

        # Role shell cannot mutate projects, but can inspect them
        role_env = {"ULTRON_AGENT_ID": "eng/dev"}
        denied = self.run_cli("create-project", "--slug", "rogue", "--name", "Rogue", env_extra=role_env)
        self.assertEqual(denied.returncode, 1)
        self.assertIn("ultron-prime only", denied.stderr)
        allowed = self.run_cli("project-info", "noir-mystery", env_extra=role_env)
        self.assertEqual(allowed.returncode, 0, msg=allowed.stderr)

        # Non-cascade remove refuses when subprojects exist; remove pruned relationships
        with self.assertRaisesRegex(ValueError, "--cascade"):
            self.core.remove_project("game-suite", cascade=False)
        removed = self.core.remove_project("local-llm-addon")
        self.assertEqual(removed["removed_projects"], ["local-llm-addon"])
        self.assertIn("noir-mystery", removed["pruned_relationships_in"])
        self.assertEqual(self.core.get_project("noir-mystery")["relationships"], [])
        self.assertTrue(self.core.verify()["ok"])

    def test_team_lifespan_permanent_vs_ephemeral_and_project_binding(self) -> None:
        # 1. Bind a standing permanent team + child team to a monorepo subproject
        self.core.create_project(slug="suite", name="Suite", repo_path="~/Dev/suite")
        self.core.create_project(
            slug="app-a", name="App A", subpath="app_a", parent_project="suite"
        )
        perm = self.core.create_team(
            slug="app-a-dev",
            blueprint="coding-light",
            mission="Maintain App A permanently",
            project="app-a",
        )
        self.assertEqual(perm["lifespan"], "permanent")
        self.assertFalse(perm["archived"])
        self.assertEqual(perm["project"], "app-a")
        self.assertEqual(perm["target_repo"], "~/Dev/suite/app_a")

        child_perm = self.core.create_team(
            slug="app-a-ui",
            name="App A UI",
            mission="Maintain UI",
            parent_team="app-a-dev",
        )
        self.assertEqual(child_perm["project"], "app-a")
        self.assertEqual(child_perm["target_repo"], "~/Dev/suite/app_a")

        # Updating subproject path dynamically propagates to bound teams without mutating team.json
        self.core.update_project("app-a", subpath="apps/app_a_v2")
        self.assertEqual(self.core.get_team("app-a-dev")["target_repo"], "~/Dev/suite/apps/app_a_v2")
        self.assertEqual(self.core.get_team("app-a-ui")["target_repo"], "~/Dev/suite/apps/app_a_v2")

        # Permanent team stays visible even after disable_team()
        self.core.register_prime("prime-uuid", harness="antigravity")
        self.core.activate_team(
            "app-a-dev",
            {"lead": "u1", "spec": "u2", "dev": "u3", "qa": "u4"},
        )
        t_json_before = (self.root / "ultron" / "hive" / "app-a-dev" / "team.json").read_text(encoding="utf-8")
        self.core.disable_team("app-a-dev")
        t_json_after = (self.root / "ultron" / "hive" / "app-a-dev" / "team.json").read_text(encoding="utf-8")
        self.assertEqual(t_json_before, t_json_after)
        self.assertIn("app-a-dev", {t["slug"] for t in self.core.list_teams()})

        # 2. Ephemeral team auto-archives on disable_team and hides from default views
        res_eph = self.run_cli(
            "create-team",
            "--slug",
            "temp-spike",
            "--blueprint",
            "brainstorm",
            "--mission",
            "Explore options",
            "--project",
            "app-a",
            "--ephemeral",
        )
        self.assertEqual(res_eph.returncode, 0, msg=res_eph.stderr)
        self.assertEqual(self.core.get_team("temp-spike")["lifespan"], "ephemeral")
        self.core.activate_team(
            "temp-spike",
            {"lead": "e1", "explorer": "e2", "analyst": "e3", "critic": "e4"},
        )
        # Active team cannot be manually archived
        with self.assertRaisesRegex(ValueError, "stop-team"):
            self.core.set_team_lifespan("temp-spike", archived=True)

        # Standalone standing child under ephemeral parent must remain visible in org-tree when parent archives
        self.core.create_team(
            slug="orphan-perm",
            name="Orphan Standing",
            mission="Keep standing knowledge",
            parent_team="temp-spike",
            lifespan="permanent",
        )
        self.core.disable_team("temp-spike", cascade=False)
        self.assertTrue(self.core.get_team("temp-spike")["archived"])
        self.assertNotIn("temp-spike", {t["slug"] for t in self.core.list_teams()})
        self.assertIn("temp-spike", {t["slug"] for t in self.core.list_teams(include_archived=True)})
        self.assertEqual(
            [t["slug"] for t in self.core.list_teams(archived_only=True)],
            ["temp-spike"],
        )

        tree_default = self.run_cli("org-tree")
        self.assertEqual(tree_default.returncode, 0, msg=tree_default.stderr)
        self.assertNotIn("temp-spike", tree_default.stdout)
        self.assertIn("orphan-perm", tree_default.stdout)
        self.assertIn("project=app-a", tree_default.stdout)

        tree_all = self.run_cli("org-tree", "--all")
        self.assertEqual(tree_all.returncode, 0, msg=tree_all.stderr)
        self.assertIn("temp-spike", tree_all.stdout)
        self.assertIn("[ARCHIVED]", tree_all.stdout)

        # Re-activating or unarchiving clears archived flag automatically
        self.core.activate_team(
            "temp-spike",
            {"lead": "e1b", "explorer": "e2b", "analyst": "e3b", "critic": "e4b"},
        )
        self.assertFalse(self.core.get_team("temp-spike")["archived"])
        self.assertIn("temp-spike", {t["slug"] for t in self.core.list_teams()})

        # Project cannot be removed while teams are still bound; set-project --clear unbinds it
        with self.assertRaisesRegex(ValueError, "bound"):
            self.core.remove_project("app-a")
        self.core.disable_team("temp-spike")
        self.assertEqual(self.run_cli("set-project", "temp-spike", "--clear").returncode, 0)
        self.assertEqual(self.run_cli("set-project", "app-a-dev", "--clear", "--cascade").returncode, 0)
        self.assertEqual(self.core.get_team("app-a-ui")["project"], "")
        self.core.remove_project("app-a")
        self.assertIsNone(self.core.get_project("app-a"))
        self.assertTrue(self.core.verify()["ok"])

    def test_prime_decisions_ledger_review_workflow_and_hydration(self) -> None:
        self.assertFalse((self.root / "ultron" / "core" / "decisions").exists())

        self.core.create_project(slug="suite", name="Suite", repo_path="~/Dev/suite")
        self.core.create_project(
            slug="subapp", name="Subapp", subpath="subapp", parent_project="suite"
        )
        self.core.create_team(
            slug="subapp-dev",
            name="Subapp Dev",
            mission="Build Subapp permanently",
            project="subapp",
        )
        self.core.create_team(
            slug="other-team",
            name="Other Team",
            mission="Unrelated team",
        )

        # 1. user_guided defaults to approved; prime_autonomous defaults to pending_review
        d_user = self.core.log_decision(
            title="Zero third-party deps",
            decision="Use stdlib only across ULTRON core.",
            origin="user_guided",
        )
        self.assertEqual(d_user["scope"], "global")
        self.assertEqual(d_user["review_status"], "approved")

        d_suite = self.core.log_decision(
            title="Unified token schema",
            decision="Store visual tokens in tokens.json.",
            rationale="Decided overnight so UI & dev teams stay unblocked.",
            origin="prime_autonomous",
            project_slug="suite",
            tags="ui,tokens",
        )
        self.assertEqual(d_suite["scope"], "project")
        self.assertEqual(d_suite["review_status"], "pending_review")

        d_team = self.core.log_decision(
            title="Keep S22 smoke test",
            decision="Verify APK on S22 Ultra before sign-off.",
            origin="prime_autonomous",
            team_slug="subapp-dev",
        )
        # team-scoped decision infers bound project_slug automatically
        self.assertEqual(d_team["scope"], "team")
        self.assertEqual(d_team["project_slug"], "subapp")
        self.assertEqual(d_team["review_status"], "pending_review")

        d_overruled = self.core.log_decision(
            title="Skip QA gate",
            decision="Merge without QA.",
            origin="prime_autonomous",
            project_slug="subapp",
        )

        # Scope conflicts fail loud
        with self.assertRaisesRegex(ValueError, "Global"):
            self.core.log_decision(
                title="Bad global", decision="x", scope="global", project_slug="suite"
            )
        with self.assertRaisesRegex(ValueError, "cannot specify --team"):
            self.core.log_decision(
                title="Bad proj", decision="x", scope="project", project_slug="suite", team_slug="subapp-dev"
            )

        # Pending inbox surfaces only pending_review items
        pending = self.core.list_decisions(pending_only=True)
        self.assertEqual(
            {d["id"] for d in pending},
            {d_suite["id"], d_team["id"], d_overruled["id"]},
        )
        res_bad_cli = self.run_cli("decisions", "--pending", "--status", "approved")
        self.assertEqual(res_bad_cli.returncode, 1)

        # 2. Chronological review folding: Review 1 sets replacement_decision; Review 2 approves without clearing replacement
        short_suite = d_suite["id"].rsplit("-", 1)[-1]
        d_file = self.root / "ultron" / "core" / "decisions" / f"{d_suite['id']}.jsonl"
        line1_before = d_file.read_text(encoding="utf-8").splitlines()[0]

        rev1 = self.run_cli(
            "review-decision",
            short_suite,
            "--status",
            "needs_improvement",
            "--notes",
            "Also enforce 48dp touch targets.",
            "--replacement",
            "Store visual tokens and 48dp touch metrics in tokens.json.",
        )
        self.assertEqual(rev1.returncode, 0, msg=rev1.stderr)
        rev2 = self.run_cli(
            "review-decision",
            d_suite["id"],
            "--status",
            "approved",
            "--notes",
            "Verified updated token schema.",
        )
        self.assertEqual(rev2.returncode, 0, msg=rev2.stderr)
        # Ensure original root line stayed immutable (append-only)
        self.assertEqual(d_file.read_text(encoding="utf-8").splitlines()[0], line1_before)

        folded_suite = self.core.get_decision(short_suite)
        assert folded_suite is not None
        self.assertEqual(folded_suite["review_status"], "approved")
        self.assertEqual(
            folded_suite["decision"],
            "Store visual tokens and 48dp touch metrics in tokens.json.",
        )
        self.assertEqual(folded_suite["original_decision"], "Store visual tokens in tokens.json.")
        self.assertEqual(folded_suite["review_count"], 2)

        # Mark d_team needs_improvement and d_overruled overruled
        self.core.review_decision(
            d_team["id"],
            "needs_improvement",
            notes="Record frametime benchmark too.",
        )
        self.core.review_decision(d_overruled["id"], "overruled", notes="Never skip QA.")

        # 3. Role context renders static Project Context metadata only (no forced Prime Decisions injection), cleanly before Charters
        specs_sub = self.core.render_spawn("subapp-dev", harness="antigravity")
        prompt_sub = specs_sub[0]["role_context"]
        self.assertIn("## Project Context", prompt_sub)
        self.assertNotIn("## Project & Prime Decisions Context", prompt_sub)
        self.assertIn("Assigned Project:** `subapp` (Subapp) — `~/Dev/suite/subapp`", prompt_sub)
        self.assertNotIn("Zero third-party deps", prompt_sub)
        self.assertNotIn("Store visual tokens and 48dp touch metrics in tokens.json.", prompt_sub)
        self.assertNotIn("Keep S22 smoke test", prompt_sub)
        self.assertNotIn("Record frametime benchmark too.", prompt_sub)
        self.assertNotIn("Skip QA gate", prompt_sub)
        # Ensure ## Chain-of-Command & Doorbell Rules bullets stayed intact before ## Project Context
        self.assertLess(
            prompt_sub.index("The ULTRON Board Visibility Discipline"),
            prompt_sub.index("## Project Context"),
        )
        self.assertLess(
            prompt_sub.index("## Project Context"),
            prompt_sub.index("## Inherited Team & Ancestor Charters"),
        )

        # Unrelated team without bound project has no ## Project Context block and no forced global decisions
        cc_other = self.core.render_spawn("other-team", harness="claude-code")
        ctx_other = cc_other[0]["role_context"]
        self.assertNotIn("## Project Context", ctx_other)
        self.assertNotIn("Zero third-party deps", ctx_other)
        self.assertNotIn("Store visual tokens", ctx_other)

        # verify() passes and reports decision count & union merge attribute
        ver = self.core.verify()
        self.assertTrue(ver["ok"])
        self.assertEqual(ver["decisions"], 4)

        # Role shell cannot call log-decision or review-decision, can read active decisions on demand (hides overruled unless --all)
        role_env = {"ULTRON_AGENT_ID": "subapp-dev/lead"}
        denied = self.run_cli(
            "log-decision", "--title", "Rogue", "--decision", "Nope", env_extra=role_env
        )
        self.assertEqual(denied.returncode, 1)
        self.assertIn("ultron-prime only", denied.stderr)
        allowed = self.run_cli("decisions", "--json", env_extra=role_env)
        self.assertEqual(allowed.returncode, 0, msg=allowed.stderr)
        self.assertEqual(len(json.loads(allowed.stdout)), 3)
        allowed_all = self.run_cli("decisions", "--all", "--json", env_extra=role_env)
        self.assertEqual(allowed_all.returncode, 0, msg=allowed_all.stderr)
        self.assertEqual(len(json.loads(allowed_all.stdout)), 4)

    def test_tier2_audit_regression_edge_cases(self) -> None:
        # 1. Windows UNC, tilde, and drive-letter subpaths must be rejected while '\apps\' normalizes per spec
        self.assertEqual(normalize_project_subpath("\\apps\\"), "apps")
        for bad_subpath in ("\\\\server\\share", "~/secret", "C:\\Windows"):
            with self.assertRaises(ValueError):
                normalize_project_subpath(bad_subpath)

        # 2. update_project archival guard prevents un-archiving a child under an archived parent
        self.core.create_project(slug="parent-p", name="Parent P", repo_path="~/Dev/p1")
        self.core.create_project(
            slug="child-p", name="Child P", parent_project="parent-p", subpath="sub"
        )
        self.core.update_project("child-p", status="archived")
        self.core.update_project("parent-p", status="archived")
        with self.assertRaisesRegex(ValueError, "archived parent project"):
            self.core.update_project("child-p", status="active")
        # Detaching from archived parent while activating succeeds
        detached = self.core.update_project("child-p", parent_project="", status="active")
        self.assertEqual(detached["status"], "active")
        self.assertIsNone(detached["parent_project"])

        # Reactivate parent-p, bind team to child, and verify remove_project cascade guards
        self.core.update_project("parent-p", status="active")
        self.core.create_project(slug="p2", name="Project Two", repo_path="~/Dev/p2")
        self.core.update_project("child-p", parent_project="parent-p")
        self.core.create_team(
            slug="bound-pod",
            name="Bound Pod",
            mission="m",
            lifespan="ephemeral",
            project="child-p",
        )
        self.core.disable_team("bound-pod")
        self.assertTrue(self.core.get_team("bound-pod")["archived"])
        with self.assertRaisesRegex(ValueError, "still bound to them"):
            self.core.remove_project("parent-p", cascade=True)
        self.core.set_team_project("bound-pod", "")
        removed = self.core.remove_project("parent-p", cascade=True)
        self.assertEqual(sorted(removed["removed_projects"]), ["child-p", "parent-p"])

        # 3. Multi-layer team inheritance & §2.3.3 precedence + save_blueprint parameterization
        self.core.create_project(slug="p1", name="Project One", repo_path="~/Dev/p1")
        self.core.create_team(
            slug="p-parent",
            name="Parent Pod",
            mission="Own P1 overall",
            project="p1",
            target_repo="~/Dev/override",
        )
        child_c = self.core.create_team(
            slug="c-child",
            name="Child Pod",
            mission="Work on inherited project",
            parent_team="p-parent",
        )
        self.assertEqual(child_c["project"], "p1")
        self.assertEqual(child_c["target_repo"], "~/Dev/p1")
        c_agents_md = (self.root / child_c["hive_path"] / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("- **Target Project Repository:** `~/Dev/p1`", c_agents_md)

        sub_d = self.core.create_team(
            slug="d-child",
            name="D Pod",
            mission="Override to p2",
            parent_team="p-parent",
            project="p2",
        )
        grand_g = self.core.create_team(
            slug="g-grand",
            name="G Pod",
            mission="Grandchild inherits p2",
            parent_team="d-child",
        )
        self.assertEqual(grand_g["project"], "p2")
        self.assertEqual(grand_g["target_repo"], "~/Dev/p2")

        # save_blueprint parameterizes target_repo and parent_team cleanly
        self.core.save_blueprint("c-child", "bp-proj", "Project BP", "Reusable project team")
        reinstantiated = self.core.create_team(
            slug="p2-runner",
            name="P2 Runner",
            mission="Run on p2",
            blueprint="bp-proj",
            project="p2",
        )
        reinst_md = (self.root / reinstantiated["hive_path"] / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("- **Target Project Repository:** `~/Dev/p2`", reinst_md)
        self.assertNotIn("~/Dev/p1", reinst_md)

        # 4. JSON null fields do not coerce into literal "None"/"none"
        proj_p2_file = self.root / "ultron/core/projects/p2.json"
        p2_json = json.loads(proj_p2_file.read_text(encoding="utf-8"))
        p2_json["description"] = None
        p2_json["subpath"] = None
        proj_p2_file.write_text(json.dumps(p2_json), encoding="utf-8")
        g_team_file = self.root / grand_g["hive_path"] / "team.json"
        g_json = json.loads(g_team_file.read_text(encoding="utf-8"))
        g_json["harness"] = None
        g_json["lifespan"] = None
        g_json["target_repo"] = None
        g_team_file.write_text(json.dumps(g_json), encoding="utf-8")
        g_loaded = self.core.get_team("g-grand")
        self.assertEqual(g_loaded["lifespan"], "permanent")
        self.assertEqual(g_loaded["harness"], "")
        self.assertEqual(g_loaded["target_repo"], "~/Dev/p2")

        # 5. directory() filtering & get_stats() counters for archived teams, projects, and decisions
        res_dir_all = self.run_cli("directory", "--all", "--json")
        self.assertEqual(res_dir_all.returncode, 0, msg=res_dir_all.stderr)
        dir_ids = {a["agent_id"] for a in json.loads(res_dir_all.stdout)}
        self.assertNotIn("bound-pod/lead", dir_ids)
        self.assertIn("p-parent/lead", dir_ids)
        res_dir_explicit = self.run_cli("directory", "--team", "bound-pod", "--all", "--json")
        self.assertEqual(res_dir_explicit.returncode, 0, msg=res_dir_explicit.stderr)
        self.assertEqual(
            [a["agent_id"] for a in json.loads(res_dir_explicit.stdout)], ["bound-pod/lead"]
        )

        # Decisions edge cases: parent team decisions inherited into child render_spawn, limit=0, short-ID ambiguity
        d_p = self.core.log_decision(
            title="Parent team ruling",
            decision="Use strict typed DTOs between p-parent and d-child.",
            scope="team",
            team_slug="p-parent",
            origin="prime_autonomous",
        )
        d_p1 = self.core.log_decision(
            title="P1 project ruling",
            decision="All p1 repos run pytest -q.",
            scope="project",
            project_slug="p1",
            origin="user_guided",
        )
        self.assertEqual(self.core.list_decisions(limit=0), [])
        self.assertEqual(len(self.core.list_decisions(project_slug="p1")), 2)
        self.assertEqual(len(self.core.list_decisions(team_slug="p-parent")), 1)
        self.assertEqual(len(self.core.list_decisions(origin="user_guided")), 1)
        self.assertEqual(len(self.core.list_decisions(scope="project")), 1)
        self.assertEqual(self.core.list_threads(show_all=True, limit=0), [])

        # Neither parent-team nor project decisions are force-injected; roles query them on demand
        d_child_ctx = self.core.render_spawn("d-child", harness="claude-code")[0]["role_context"]
        self.assertNotIn("Use strict typed DTOs between p-parent and d-child.", d_child_ctx)
        self.assertNotIn("All p1 repos run pytest -q.", d_child_ctx)
        self.assertEqual(len(self.core.list_decisions(team_slug="p-parent")), 1)

        # Short-ID ambiguity raises ValueError
        dup_path = self.root / "ultron/core/decisions/d-20261118-deadbeef.jsonl"
        dup_path2 = self.root / "ultron/core/decisions/d-20261119-deadbeef.jsonl"
        sample_ev = {
            "created_at": "2026-11-18T00:00:00Z",
            "decided_by": "ultron-prime",
            "decision": "A",
            "decision_id": "d-20261118-deadbeef",
            "event_id": "e-1",
            "origin": "prime_autonomous",
            "project_slug": "",
            "rationale": "",
            "review_status": "pending_review",
            "scope": "global",
            "tags": "",
            "team_slug": "",
            "title": "A",
            "type": "decision",
        }
        dup_path.write_text(json.dumps(sample_ev) + "\n", encoding="utf-8")
        sample_ev2 = {**sample_ev, "decision_id": "d-20261119-deadbeef", "event_id": "e-2"}
        dup_path2.write_text(json.dumps(sample_ev2) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.core.get_decision("deadbeef")
        dup_path.unlink()
        dup_path2.unlink()

        stats = self.core.get_stats()
        self.assertEqual(stats["archived_teams"], 1)
        self.assertEqual(stats["ephemeral_teams"], 0)
        self.assertEqual(stats["permanent_teams"], 5)
        self.assertEqual(stats["total_teams"], 5)
        self.assertEqual(stats["total_projects"], 2)
        self.assertEqual(stats["total_decisions"], 2)
        self.assertEqual(stats["pending_decisions"], 1)

        # 6. Dangling missing project degrades gracefully on scan/decision and fails loud in verify()
        self.core.create_team(slug="ghost", name="Ghost", mission="m", project="p1")
        (self.root / "ultron/core/projects/p1.json").unlink()
        ghost = self.core.get_team("ghost")
        self.assertTrue(ghost["project_missing"])
        self.assertEqual(ghost["target_repo"], "")
        d_ghost = self.core.log_decision(
            title="Ghost team ruling", decision="Keep logs.", scope="team", team_slug="ghost"
        )
        self.assertEqual(d_ghost["project_slug"], "")
        with self.assertRaisesRegex(ValueError, "missing project 'p1'"):
            self.core.verify()

        # Re-check clean verify() after fixing missing ref
        self.core.set_team_project("ghost", "")
        self.core.set_team_project("p-parent", "p2", cascade=True)
        # Note c-child had no own project so it inherits p2 from p-parent once cleared, wait p1 had a decision d_p1
        ver = self.core.verify()
        self.assertTrue(ver["ok"])
        self.assertEqual(ver["decisions"], 3)
        self.assertEqual(d_p["id"][:2], "d-")
        self.assertEqual(d_p1["origin"], "user_guided")

    def test_export_thread_cli_and_api(self) -> None:
        # Create team and roles for authorization testing
        self.core.create_team(slug="eng", name="Engineering", mission="Engineering pod")
        self.core.add_role("eng", "dev", "Developer", "Code features")
        self.core.create_team(slug="ops", name="Operations", mission="Operations pod")

        # Create a thread with tags and reply
        t = self.core.create_thread(
            title="Export Feature Architecture",
            author="eng/lead",
            visibility="team",
            category="architecture",
            tags="export,cli,api",
            content="Initial proposal for export-thread capability.",
        )
        tid = t["thread_id"]
        short_id = tid.rsplit("-", 1)[-1]
        root_post_id = t["post_id"]

        # Add reply with parent pointer
        reply = self.core.add_post(
            tid,
            author="eng/dev",
            content="Looks solid, proceeding to implement.",
            parent_post_id=root_post_id,
            tags="implementation",
        )
        reply_post_id = reply["post_id"]

        # AC-1: CLI parser registration and help
        res_help = self.run_cli("export-thread", "--help")
        self.assertEqual(res_help.returncode, 0)
        self.assertIn("--format", res_help.stdout)
        self.assertIn("--output", res_help.stdout)
        self.assertIn("--as", res_help.stdout)
        self.assertIn("--all", res_help.stdout)

        # AC-2: Core Python API signature and behavior (full, short, and '#' prefixed ID)
        md_full = self.core.export_thread(tid, format="md", show_all=True)
        md_short = self.core.export_thread(short_id, format="md", show_all=True)
        md_hash = self.core.export_thread(f"#{tid}", format="md", show_all=True)
        self.assertEqual(md_full, md_short)
        self.assertEqual(md_full, md_hash)
        self.assertIsInstance(md_full, str)

        json_full = self.core.export_thread(tid, format="json", show_all=True)
        json_short = self.core.export_thread(short_id, format="json", show_all=True)
        self.assertEqual(json_full, json_short)

        # Case-insensitivity check in API
        self.assertEqual(self.core.export_thread(tid, format="MD", show_all=True), md_full)
        self.assertEqual(self.core.export_thread(tid, format="JSON", show_all=True), json_full)

        # Edge case: single-post thread with empty tags (no replies, tags omitted)
        solo = self.core.create_thread(
            title="Solo Note",
            author="eng/lead",
            visibility="team",
            category="task",
            content="Just a note without replies or tags.",
        )
        md_solo = self.core.export_thread(solo["thread_id"], show_all=True)
        self.assertIn(f"# Thread: Solo Note ({solo['thread_id']})", md_solo)
        self.assertIn("- **Total Posts:** 1", md_solo)
        self.assertNotIn("- **Tags:**", md_solo)
        self.assertIn("## Root Post", md_solo)
        self.assertNotIn("## Reply", md_solo)

        # AC-3: Markdown export formatting fidelity
        self.assertTrue(md_full.startswith(f"# Thread: Export Feature Architecture ({tid})"))
        self.assertIn(f"- **Thread ID:** `{tid}`", md_full)
        self.assertIn("- **Category:** `architecture`", md_full)
        self.assertIn("- **Status:** `open`", md_full)
        self.assertIn("- **Visibility:** `team`", md_full)
        self.assertIn("- **Scope:** `team:eng`", md_full)
        self.assertIn("- **Author:** `@eng/lead`", md_full)
        self.assertIn("- **Total Posts:** 2", md_full)
        self.assertIn("---", md_full)
        self.assertIn(f"## Root Post ({root_post_id})", md_full)
        self.assertIn("- **Author:** `@eng/lead`", md_full)
        self.assertIn("- **Tags:** [export,cli,api]", md_full)
        self.assertIn("Initial proposal for export-thread capability.", md_full)
        self.assertIn(f"## Reply ({reply_post_id})", md_full)
        self.assertIn("- **Author:** `@eng/dev`", md_full)
        self.assertIn(f"- **In Reply To:** {root_post_id}", md_full)
        self.assertIn("- **Tags:** [implementation]", md_full)
        self.assertIn("Looks solid, proceeding to implement.", md_full)

        # AC-4: JSON export formatting fidelity
        data = json.loads(json_full)
        self.assertEqual(data["id"], tid)
        self.assertEqual(data["title"], "Export Feature Architecture")
        self.assertEqual(data["category"], "architecture")
        self.assertEqual(data["status"], "open")
        self.assertEqual(data["visibility"], "team")
        self.assertEqual(data["team_slug"], "eng")
        self.assertEqual(data["post_count"], 2)
        self.assertEqual(len(data["posts"]), 2)
        self.assertEqual(data["posts"][0]["id"], root_post_id)
        self.assertEqual(data["posts"][0]["tags"], "export,cli,api")
        self.assertEqual(data["posts"][1]["id"], reply_post_id)
        self.assertEqual(data["posts"][1]["parent_post_id"], root_post_id)
        self.assertEqual(data["posts"][1]["tags"], "implementation")
        # Ensure indent=2 sort_keys=True
        expected_json = json.dumps(data, indent=2, sort_keys=True)
        self.assertEqual(json_full, expected_json)

        # AC-5: CLI output routing - stdout (default md and explicit json)
        res_cli_md = self.run_cli("export-thread", tid, "--as", "eng/lead")
        self.assertEqual(res_cli_md.returncode, 0)
        self.assertEqual(res_cli_md.stdout, md_full)

        res_cli_json = self.run_cli("export-thread", tid, "--format", "json", "--as", "eng/lead")
        self.assertEqual(res_cli_json.returncode, 0)
        self.assertEqual(json.loads(res_cli_json.stdout), data)

        # AC-6: CLI file output with nested directory creation and confirmation message
        nested_out_md = self.root / "exports" / "nested" / "dirs" / "thread.md"
        self.assertFalse(nested_out_md.parent.exists())
        res_file_md = self.run_cli(
            "export-thread", tid, "--output", str(nested_out_md), "--as", "eng/lead"
        )
        self.assertEqual(res_file_md.returncode, 0)
        self.assertIn(
            f"[ULTRON] Exported thread '{tid}' to {nested_out_md} (md).",
            res_file_md.stdout,
        )
        self.assertTrue(nested_out_md.is_file())
        self.assertEqual(nested_out_md.read_text(encoding="utf-8"), md_full)

        # File export overwrite test via API and CLI
        nested_out_json = self.root / "exports" / "nested" / "dirs" / "thread.json"
        res_api_file = self.core.export_thread(
            tid, format="json", output_path=nested_out_json, as_agent="eng/lead"
        )
        self.assertEqual(res_api_file, json_full)
        self.assertEqual(nested_out_json.read_text(encoding="utf-8"), json_full)

        # Overwrite with CLI
        res_file_ovw = self.run_cli(
            "export-thread",
            tid,
            "--format",
            "json",
            "--output",
            str(nested_out_json),
            "--as",
            "eng/lead",
        )
        self.assertEqual(res_file_ovw.returncode, 0)
        self.assertIn(
            f"[ULTRON] Exported thread '{tid}' to {nested_out_json} (json).",
            res_file_ovw.stdout,
        )

        # AC-7: Fail-loud missing thread handling
        with self.assertRaises(ValueError) as ctx_missing:
            self.core.export_thread("t-20261108-nonexistent", show_all=True)
        self.assertIn("not found", str(ctx_missing.exception))

        res_missing_cli = self.run_cli("export-thread", "t-20261108-nonexistent", "--all")
        self.assertEqual(res_missing_cli.returncode, 1)
        self.assertIn("[ULTRON Error]", res_missing_cli.stderr)
        self.assertIn("not found", res_missing_cli.stderr)

        # AC-8: Fail-loud visibility and permission enforcement
        # ops/lead should NOT be able to view eng team-private thread
        with self.assertRaises(PermissionError) as ctx_perm:
            self.core.export_thread(tid, as_agent="ops/lead")
        self.assertIn("not authorized", str(ctx_perm.exception))

        res_perm_cli = self.run_cli("export-thread", tid, "--as", "ops/lead")
        self.assertEqual(res_perm_cli.returncode, 1)
        self.assertIn("[ULTRON Error]", res_perm_cli.stderr)
        self.assertIn("not authorized", res_perm_cli.stderr)

        # But with --all or show_all=True it succeeds
        res_perm_all = self.run_cli("export-thread", tid, "--all")
        self.assertEqual(res_perm_all.returncode, 0)

        # AC-9: Fail-loud format validation
        with self.assertRaises(ValueError) as ctx_fmt:
            self.core.export_thread(tid, format="xml", show_all=True)
        self.assertIn("Invalid export format 'xml'", str(ctx_fmt.exception))

        res_bad_fmt = self.run_cli("export-thread", tid, "--format", "xml", "--all")
        self.assertNotEqual(res_bad_fmt.returncode, 0)
        self.assertIn("invalid choice", res_bad_fmt.stderr)

    def test_legacy_model_names_and_symbolic_tiers_are_rejected_at_runtime(self) -> None:
        for legacy in ("small", "medium", "large", "flash_lite", "flash", "pro"):
            with self.assertRaisesRegex(ValueError, "set-model-pref"):
                self.core.create_team(slug="api", name="API", mission="m", default_model=legacy)

        self.core.create_team(slug="api", name="API", mission="m", default_model="gemini-4-argon-medium")
        self.core.add_role(
            team_slug="api",
            role="coder",
            title="Coder",
            responsibilities="r",
            model="gemini-4-hydrogen-medium",
        )
        agents = {a["agent_id"]: a for a in self.core.list_agents(team_slug="api")}
        self.assertEqual(agents["api/lead"]["model"], "gemini-4-argon-medium")
        self.assertEqual(agents["api/coder"]["model"], "gemini-4-hydrogen-medium")

        role_json = self.root / "ultron/hive/api/roles/coder/role.json"
        raw = json.loads(role_json.read_text(encoding="utf-8"))
        raw["model"] = "flash"
        role_json.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "set-model-pref"):
            self.core.list_agents(team_slug="api")

    def test_unknown_model_tier_is_refused(self) -> None:
        for bad in ("", "bad model!", "gemini;rm -rf /", "a" * 129, "ollama/../evil", "ollama/model/", "pro", "medium"):
            with self.assertRaises(ValueError):
                self.core.create_team(slug="api", name="API", mission="m", default_model=bad)
        res = self.run_cli("create-team", "--slug", "api", "--name", "API", "--mission", "m", "--model", "bad model!")
        self.assertNotEqual(res.returncode, 0)
        res = self.run_cli("create-team", "--slug", "api", "--name", "API", "--mission", "m", "--model", "pro")
        self.assertNotEqual(res.returncode, 0)
        res = self.run_cli("create-team", "--slug", "api", "--name", "API", "--mission", "m", "--model", "gemini-4-argon-medium")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.core.get_team("api")["default_model"], "gemini-4-argon-medium")

    def test_cli_skill_flag_and_help_footer(self) -> None:
        # F2-AC1: in-process main(["--skill"]) exits 0 without subcommand or valid repo root
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {ROLE_ID_ENV: "worker-team/dev"}):
            with redirect_stdout(buf):
                rc = ultron_main(["--skill"])
        self.assertEqual(rc, 0)
        skill_out = buf.getvalue()

        # F2-AC1: subprocess in an unrelated directory with non-Prime identity also exits 0
        with tempfile.TemporaryDirectory() as unrelated_dir:
            env = dict(os.environ)
            env[ROLE_ID_ENV] = "worker-team/dev"
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "ultron" / "core" / "core.py"), "--skill"],
                cwd=unrelated_dir,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, skill_out)

        # F2-AC2: compact and includes all canonical agent commands
        lines = skill_out.splitlines()
        self.assertLessEqual(len(lines), 65)
        for token in (
            "list --as",
            "directory",
            "view ",
            "search ",
            "new-thread",
            "--with-team",
            "reply ",
            "doorbell ",
            "whois ",
            "liveness",
            "--explain",
        ):
            with self.subTest(token=token):
                self.assertIn(token, skill_out)

        # F2-AC3: --help includes concise agent help footer referencing --skill
        help_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "ultron" / "core" / "core.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("--skill", help_proc.stdout)
        self.assertIn("Agent quick-reference", help_proc.stdout)

        # F2-AC4: invoking core.py with no arguments exits with argparse code 2
        noargs_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "ultron" / "core" / "core.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(noargs_proc.returncode, 2)
        self.assertIn("required: command", noargs_proc.stderr)

    def test_atomic_write_json_parent_dir_fsync(self) -> None:
        from ultron.core import core as core_mod

        target = self.root / "subdir" / "state.json"

        # F3-AC1: _fsync_dir is called with target.parent after os.replace
        events: list[str] = []
        orig_replace = core_mod.os.replace
        orig_fsync_dir = core_mod._fsync_dir

        def spy_replace(src, dst):
            events.append("replace")
            return orig_replace(src, dst)

        def spy_fsync_dir(d):
            events.append(f"fsync_dir:{Path(d).resolve()}")
            return orig_fsync_dir(d)

        with mock.patch.object(core_mod.os, "replace", side_effect=spy_replace), mock.patch.object(
            core_mod, "_fsync_dir", side_effect=spy_fsync_dir
        ):
            core_mod.atomic_write_json(target, {"ok": True})

        self.assertEqual(events, ["replace", f"fsync_dir:{target.parent.resolve()}"])
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})

        # F3-AC2: OSError on directory open or directory fsync is silently tolerated
        with mock.patch.object(core_mod.os, "open", side_effect=OSError("dir open unsupported")):
            core_mod.atomic_write_json(target, {"ok": "open_err"})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": "open_err"})

        orig_fsync = core_mod.os.fsync
        fsync_calls = []

        def fail_second_fsync(fd):
            fsync_calls.append(fd)
            if len(fsync_calls) >= 2:
                raise OSError("dir fsync unsupported")
            return orig_fsync(fd)

        with mock.patch.object(core_mod.os, "fsync", side_effect=fail_second_fsync):
            core_mod.atomic_write_json(target, {"ok": "fsync_err"})
        self.assertGreaterEqual(len(fsync_calls), 2)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": "fsync_err"})

    def test_sessions_rolling_backups_bounded(self) -> None:
        from ultron.core.core import SESSIONS_BACKUP_COUNT

        backups_dir = self.core.runtime_dir / "sessions-backups"

        # F3-AC3: initial write when sessions.json does not yet exist creates NO backups
        self.assertFalse(self.core.sessions_file.exists())
        self.core._write_sessions_unlocked({"agents": {"ultron-prime": {"v": 1}}})
        self.assertTrue(self.core.sessions_file.is_file())
        self.assertFalse(backups_dir.exists())

        # F3-AC3 & F3-AC4: perform 6 additional writes (total 7) -> bounded to SESSIONS_BACKUP_COUNT (5)
        for version in range(2, 8):
            self.core._write_sessions_unlocked({"agents": {"ultron-prime": {"v": version}}})

        self.assertEqual(
            json.loads(self.core.sessions_file.read_text(encoding="utf-8"))["agents"]["ultron-prime"]["v"],
            7,
        )
        bak_files = sorted(p.name for p in backups_dir.iterdir() if p.is_file())
        self.assertEqual(
            bak_files,
            [f"sessions.json.bak.{i}" for i in range(1, SESSIONS_BACKUP_COUNT + 1)],
        )
        # .bak.1 matches immediately prior state (v=6), .bak.5 matches 5th-prior state (v=2)
        for idx, expected_v in enumerate((6, 5, 4, 3, 2), start=1):
            data = json.loads((backups_dir / f"sessions.json.bak.{idx}").read_text(encoding="utf-8"))
            self.assertEqual(data["agents"]["ultron-prime"]["v"], expected_v)

    def test_tags_list_tags_offset_paging_and_active_decisions(self) -> None:
        # 1. Pure tag helpers
        self.assertEqual(parse_tags(" Git, worktree , git , , AUTH "), ["git", "worktree", "auth"])
        self.assertEqual(parse_tags(["a, b", "b, c"]), ["a", "b", "c"])
        self.assertEqual(normalize_tags_str(" Auth, git , auth "), "auth,git")
        self.assertTrue(tags_match("git,worktree", "WORKTREE, git"))
        self.assertFalse(tags_match("digital,auth", "git"))  # exact token, no substring match
        self.assertFalse(tags_match("git", "git,auth"))  # AND semantics

        # 2. Board tag aggregation across root + replies, visibility isolation, filtering & --list-tags
        self.core.create_team(slug="alpha", name="Alpha", mission="Alpha team")
        self.core.add_role(team_slug="alpha", role="dev", title="Dev", responsibilities="Code")
        self.core.create_team(slug="beta", name="Beta", mission="Beta team")
        self.core.add_role(team_slug="beta", role="dev", title="Dev", responsibilities="Code")

        t1 = self.core.create_thread(
            title="Alpha auth setup",
            author="alpha/lead",
            content="Auth token rotation workflow details.",
            category="lesson",
            visibility="team",
            tags=" Auth , git ",
        )
        # Reply adds another tag that aggregates onto thread summary
        self.core.add_post(
            t1["thread_id"],
            author="alpha/dev",
            content="Worktree caveat on token refresh",
            tags="worktree, git",
        )
        t2 = self.core.create_thread(
            title="Global digital guide",
            author="ultron-prime",
            content="Digital assets guide across teams",
            category="lesson",
            visibility="global",
            tags="digital,guide",
        )
        t3 = self.core.create_thread(
            title="Beta private git note",
            author="beta/dev",
            content="Secret beta git note",
            category="lesson",
            visibility="personal",
            tags="beta-secret,git",
        )
        # Extra thread for pagination
        t4 = self.core.create_thread(
            title="Alpha deploy checklist",
            author="alpha/lead",
            content="Deploy verification checklist",
            category="task",
            visibility="team",
            tags="deploy,git",
        )

        # list_threads surfaces aggregated normalized thread tags
        alpha_threads = self.core.list_threads(as_agent="alpha/dev", visibility="team")
        t1_summary = next(x for x in alpha_threads if x["id"] == t1["thread_id"])
        self.assertEqual(t1_summary["tags"], "auth,git,worktree")

        # --tag / --tags filtering (exact token + AND semantics)
        res_git = self.run_cli("list", "--as", "alpha/dev", "--tag", "git", "--json")
        self.assertEqual(res_git.returncode, 0, msg=res_git.stderr)
        git_ids = {x["id"] for x in json.loads(res_git.stdout)}
        self.assertEqual(git_ids, {t1["thread_id"], t4["thread_id"]})
        self.assertNotIn(t2["thread_id"], git_ids)  # 'digital' != 'git'
        self.assertNotIn(t3["thread_id"], git_ids)  # beta personal isolated

        res_multi = self.run_cli(
            "list", "--as", "alpha/dev", "--tags", "auth", "--tag", "worktree", "--json"
        )
        self.assertEqual(res_multi.returncode, 0, msg=res_multi.stderr)
        self.assertEqual([x["id"] for x in json.loads(res_multi.stdout)], [t1["thread_id"]])

        # --list-tags aggregates across ALL matching threads even when --limit=1
        res_tags = self.run_cli(
            "list", "--as", "alpha/dev", "--list-tags", "--limit", "1", "--json"
        )
        self.assertEqual(res_tags.returncode, 0, msg=res_tags.stderr)
        self.assertEqual(json.loads(res_tags.stdout), [{"tag": "git", "count": 2}])
        res_all_tags = self.run_cli("list", "--as", "alpha/dev", "--list-tags")
        self.assertEqual(res_all_tags.returncode, 0, msg=res_all_tags.stderr)
        self.assertIn("git (2)", res_all_tags.stdout)
        self.assertNotIn("beta-secret", res_all_tags.stdout)

        # list --limit + --offset pagination + banner
        p1 = self.run_cli("list", "--as", "alpha/dev", "--limit", "2", "--offset", "0")
        p2 = self.run_cli("list", "--as", "alpha/dev", "--limit", "2", "--offset", "2")
        self.assertEqual(p1.returncode, 0)
        self.assertEqual(p2.returncode, 0)
        self.assertIn("showing 1-2 of 3; pass --offset 2 for next page", p1.stdout)
        self.assertIn("showing 3-3 of 3", p2.stdout)
        self.assertIn("[tags:", p1.stdout)
        bad_off = self.run_cli("list", "--as", "alpha/dev", "--offset", "-1")
        self.assertEqual(bad_off.returncode, 1)
        self.assertIn("--offset must be >= 0", bad_off.stderr)

        # search --category + --tag matches post-level p["tags"] (no thread-level agg_tags bleed) + --offset paging
        sr_match = self.run_cli(
            "search", "caveat", "--as", "alpha/dev", "--category", "lesson", "--tag", "worktree", "--json"
        )
        self.assertEqual(sr_match.returncode, 0, msg=sr_match.stderr)
        hits = json.loads(sr_match.stdout)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["thread_id"], t1["thread_id"])
        sr_root_tag = self.run_cli(
            "search", "rotation", "--as", "alpha/dev", "--category", "lesson", "--tag", "auth", "--json"
        )
        self.assertEqual(sr_root_tag.returncode, 0, msg=sr_root_tag.stderr)
        self.assertEqual(len(json.loads(sr_root_tag.stdout)), 1)
        sr_no_bleed = self.run_cli(
            "search", "caveat", "--as", "alpha/dev", "--category", "lesson", "--tag", "auth", "--json"
        )
        self.assertEqual(sr_no_bleed.returncode, 0, msg=sr_no_bleed.stderr)
        self.assertEqual(json.loads(sr_no_bleed.stdout), [])
        sr_miss = self.run_cli(
            "search", "caveat", "--as", "alpha/dev", "--category", "task", "--json"
        )
        self.assertEqual(json.loads(sr_miss.stdout), [])
        sr_p1 = self.run_cli("search", "git", "--as", "alpha/dev", "--limit", "1", "--offset", "0")
        self.assertIn("showing 1-1 of", sr_p1.stdout)

        # 3. Decisions: overruled hidden by default (--all / --status overruled), tags, --list-tags, limit=25 + offset
        self.core.create_project(slug="proj-x", name="Project X", repo_path="~/Dev/x")
        d1 = self.core.log_decision(
            title="Use SQLite WAL",
            decision="Enable WAL mode.",
            scope="project",
            project_slug="proj-x",
            origin="user_guided",
            tags="storage, sqlite",
        )
        d2 = self.core.log_decision(
            title="Private repos",
            decision="Default to private GH repos.",
            scope="global",
            origin="user_guided",
            tags="git, policy",
        )
        d3 = self.core.log_decision(
            title="Old lint rule",
            decision="Skip ruff.",
            scope="global",
            origin="prime_autonomous",
            tags="obsolete, lint",
        )
        self.core.review_decision(d3["id"], "overruled", notes="Always run ruff.")

        # Default list hides d3 and its tags
        ds_def = self.run_cli("decisions", "--json")
        self.assertEqual(ds_def.returncode, 0, msg=ds_def.stderr)
        self.assertEqual({d["id"] for d in json.loads(ds_def.stdout)}, {d1["id"], d2["id"]})
        ds_tag = self.run_cli("decisions", "--tag", "sqlite", "--json")
        self.assertEqual([d["id"] for d in json.loads(ds_tag.stdout)], [d1["id"]])

        dtags_def = self.run_cli("decisions", "--list-tags", "--json")
        self.assertNotIn("obsolete", [x["tag"] for x in json.loads(dtags_def.stdout)])
        dtags_all = self.run_cli("decisions", "--all", "--list-tags", "--json")
        self.assertIn("obsolete", [x["tag"] for x in json.loads(dtags_all.stdout)])

        # --all or --status overruled reveals d3
        ds_all = self.run_cli("decisions", "--all", "--json")
        self.assertEqual({d["id"] for d in json.loads(ds_all.stdout)}, {d1["id"], d2["id"], d3["id"]})
        ds_ov = self.run_cli("decisions", "--status", "overruled", "--json")
        self.assertEqual([d["id"] for d in json.loads(ds_ov.stdout)], [d3["id"]])

        # Paging on decisions
        dp1 = self.run_cli("decisions", "--limit", "1", "--offset", "0")
        dp2 = self.run_cli("decisions", "--limit", "1", "--offset", "1")
        self.assertIn("showing 1-1 of 2; pass --offset 1 for next page", dp1.stdout)
        self.assertIn("showing 2-2 of 2", dp2.stdout)


FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
    log.write(json.dumps({"args": args, "cwd": os.getcwd(), "harness_env": os.environ.get("ULTRON_HARNESS"), "role_env": os.environ.get("ULTRON_AGENT_ID"),
                          "antigravity_env": sorted(k for k in os.environ if k.startswith("ANTIGRAVITY_")),
                          "sessions": json.load(open(os.environ["FAKE_SESSIONS_FILE"])) if os.path.exists(os.environ.get("FAKE_SESSIONS_FILE", "")) else None}) + "\\n")
if args[0] == "-p":
    print("network error" if os.environ.get("FAKE_CLAUDE_DOORBELL_FAIL") else "sent")
elif args[:2] == ["auth", "status"]:
    if os.environ.get("FAKE_CLAUDE_AUTH_LOGGED_OUT"):
        print(json.dumps({"loggedIn": False}))
        sys.exit(1)
    elif os.environ.get("FAKE_CLAUDE_AUTH_EXPIRES_SOON"):
        import datetime
        soon = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5)
        print(json.dumps({"loggedIn": True, "loginExpiresAt": soon.strftime("%Y-%m-%dT%H:%M:%S.000Z")}))
    elif os.environ.get("FAKE_CLAUDE_AUTH_GARBAGE"):
        print("not json output")
    else:
        print(json.dumps({"loggedIn": True, "loginExpiresAt": "2030-01-01T00:00:00.000Z"}))
elif args[0] == "--bg":
    name = args[args.index("-n") + 1]
    if name == os.environ.get("FAKE_CLAUDE_FAIL_NAME"):
        print("launch refused", file=sys.stderr)
        sys.exit(1)
    calls = [json.loads(l)["args"] for l in open(os.environ["FAKE_CLAUDE_LOG"])]
    count = sum(1 for c in calls if c and c[0] == "--bg")
    print(f"  claude attach {count:08x}    open in this terminal")
elif args[0] == "stop":
    if args[1] == os.environ.get("FAKE_CLAUDE_FAIL_STOP"):
        print("No job matching", file=sys.stderr)
        sys.exit(1)
    print(f"stopped {args[1]}")
elif args[0] == "agents":
    if os.environ.get("FAKE_CLAUDE_AGENTS_FAIL"):
        print("not signed in", file=sys.stderr)
        sys.exit(1)
    calls = [json.loads(l)["args"] for l in open(os.environ["FAKE_CLAUDE_LOG"])]
    bg_calls = [c for c in calls if c and c[0] == "--bg"]
    launched = {f"{i:08x}": c[c.index("-n") + 1] for i, c in enumerate(bg_calls, 1)}
    stopped = {c[1] for c in calls if c and c[0] == "stop"} | set(os.environ.get("FAKE_CLAUDE_DEAD", "").split())
    print(json.dumps([{"pid": 1, "id": i, "name": n, "kind": "background", "status": "idle"}
                      for i, n in launched.items() if i not in stopped]))
"""


FAKE_AGENTAPI = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
log_path = os.environ.get("FAKE_AGENTAPI_LOG")
if log_path:
    with open(log_path, "a") as log:
        log.write(json.dumps({"args": args}) + "\\n")
cmd = args[0] if args else ""
if cmd == "new-conversation":
    if os.environ.get("FAKE_AGENTAPI_FAIL_NEW"):
        print("daemon error", file=sys.stderr)
        sys.exit(1)
    n = 1
    if log_path and os.path.exists(log_path):
        n = sum(1 for l in open(log_path) if json.loads(l)["args"][:1] == ["new-conversation"])
    cid = f"agy-uuid-{n:04d}"
    print(json.dumps({"response": {"newConversation": {"conversationId": cid, "prompt": args[-1]}}}))
elif cmd == "get-conversation-metadata":
    cid = args[1] if len(args) > 1 else ""
    dead = set(os.environ.get("FAKE_AGENTAPI_DEAD", "").split())
    if cid in dead:
        print("not found", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"response": {"conversationMetadata": {"metadata": {"rootConversationId": cid}}}}))
elif cmd == "send-message":
    print(json.dumps({"response": {"sendMessage": {"recipientId": args[1], "content": args[2]}}}))
"""


class ClaudeCodeLifecycleTestCase(unittest.TestCase):
    tearDown = UltronCoreTestCase.tearDown
    run_cli = UltronCoreTestCase.run_cli

    def setUp(self) -> None:
        UltronCoreTestCase.setUp(self)
        self.fake_bin = self.root / "fake_claude"
        self.fake_bin.write_text(FAKE_CLAUDE, encoding="utf-8")
        self.fake_bin.chmod(0o755)
        self.call_log = self.root / "claude_calls.jsonl"
        self.fake_agentapi = self.root / "fake_agentapi"
        self.fake_agentapi.write_text(FAKE_AGENTAPI, encoding="utf-8")
        self.fake_agentapi.chmod(0o755)
        self.agentapi_log = self.root / "agentapi_calls.jsonl"
        env = {
            "ULTRON_CLAUDE_BIN": str(self.fake_bin),
            "FAKE_CLAUDE_LOG": str(self.call_log),
            "ULTRON_AGENTAPI_BIN": str(self.fake_agentapi),
            "FAKE_AGENTAPI_LOG": str(self.agentapi_log),
            "ANTIGRAVITY_LS_ADDRESS": "localhost:12345",
            "ANTIGRAVITY_CSRF_TOKEN": "test-csrf",
            "ULTRON_HARNESS": "claude-code",
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for marker in ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID"):
            os.environ.pop(marker, None)
        self.core.create_team(slug="api", name="API", mission="m", default_model="opus")
        self.core.add_role(team_slug="api", role="coder", title="Coder", responsibilities="r", model="haiku")

    def calls(self) -> list[dict]:
        if not self.call_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.call_log.read_text(encoding="utf-8").splitlines()
            if json.loads(line).get("args", [])[:2] != ["auth", "status"]
        ]

    def role_dir(self, role: str) -> Path:
        return self.root / "ultron" / "hive" / "api" / "roles" / role

    def test_scaffolded_role_charters_import_the_generated_context(self) -> None:
        for role in ("lead", "coder"):
            lines = (self.role_dir(role) / "AGENTS.md").read_text(encoding="utf-8").splitlines()
            self.assertIn(ROLE_CONTEXT_IMPORT, lines)

    def test_spawn_launches_each_role_in_its_own_folder_lead_first_and_binds_names(self) -> None:
        res = self.core.spawn_team("api", mission_brief="Build it")
        bg_calls = [c for c in self.calls() if c["args"][0] == "--bg"]
        self.assertEqual([Path(c["cwd"]).resolve() for c in bg_calls],
                         [self.role_dir("lead").resolve(), self.role_dir("coder").resolve()])
        lead_args = bg_calls[0]["args"]
        self.assertIn("Build it", lead_args[1])
        self.assertEqual(lead_args[lead_args.index("-n") + 1], "ultron--api--lead")
        self.assertEqual(lead_args[lead_args.index("--model") + 1], "opus")
        self.assertIn("--dangerously-skip-permissions", lead_args)
        coder_args = bg_calls[1]["args"]
        self.assertEqual(coder_args[coder_args.index("--model") + 1], "haiku")

        self.assertEqual(self.core.get_team("api")["status"], "active")
        whois = self.run_cli("whois", "api/coder", "--id-only")
        self.assertEqual(whois.stdout.strip(), "ultron--api--coder")
        self.assertEqual({s["agent_id"] for s in res["sessions"]}, {"api/lead", "api/coder"})

    def test_generated_context_uses_absolute_core_path_and_is_gitignored(self) -> None:
        self.core.spawn_team("api")
        ctx = (self.role_dir("coder") / ROLE_CONTEXT_FILENAME).read_text(encoding="utf-8")
        self.assertIn(str(self.root / "ultron" / "core" / "core.py"), ctx)
        self.assertNotIn("python3 ultron/core/core.py", ctx)
        self.assertIn("ultron--api--coder", ctx)
        self.assertNotIn("{{", ctx)

        shutil.copy2(REPO_ROOT / ".gitignore", self.root / ".gitignore")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", str(self.role_dir("coder") / ROLE_CONTEXT_FILENAME)],
            cwd=self.root,
        )
        self.assertEqual(ignored.returncode, 0)

    def test_spawn_lets_each_role_edit_the_shared_checkout_without_a_worktree(self) -> None:
        self.core.spawn_team("api")
        settings_path = self.role_dir("coder") / ".claude" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertEqual(settings["worktree"]["bgIsolation"], "none")
        self.assertIn("Agent", settings["permissions"]["deny"])
        self.assertIn("Bash(claude *)", settings["permissions"]["deny"])

        shutil.copy2(REPO_ROOT / ".gitignore", self.root / ".gitignore")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        ignored = subprocess.run(["git", "check-ignore", "-q", str(settings_path)], cwd=self.root)
        self.assertEqual(ignored.returncode, 0)

    def test_target_repo_is_passed_as_add_dir_with_equals_so_it_cannot_swallow_the_prompt(self) -> None:
        target = self.root / "target"
        target.mkdir()
        self.core.set_target_repo(team_slug="api", target_repo=str(target))
        self.core.spawn_team("api")
        for call in (c for c in self.calls() if c["args"][0] == "--bg"):
            self.assertEqual(call["args"][0:1], ["--bg"])
            self.assertNotIn("--add-dir", call["args"])
            self.assertIn(f"--add-dir={target.resolve()}", call["args"])

    def test_spawn_refuses_a_claude_md_above_the_role_folder(self) -> None:
        (self.root / "ultron" / "CLAUDE.md").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "CLAUDE.md"):
            self.core.spawn_team("api")
        self.assertEqual(self.calls(), [])

    def test_spawn_refuses_a_role_charter_without_the_context_import(self) -> None:
        charter = self.role_dir("coder") / "AGENTS.md"
        charter.write_text("# charter only\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, ROLE_CONTEXT_IMPORT):
            self.core.spawn_team("api")
        self.assertEqual(self.calls(), [])

    def test_every_teammate_is_doorbellable_before_the_first_role_starts(self) -> None:
        os.environ["FAKE_SESSIONS_FILE"] = str(self.core.sessions_file)
        self.core.spawn_team("api")
        first = next(c for c in self.calls() if c["args"][0] == "--bg")
        self.assertIn("ultron--api--lead", first["args"])
        agents = first["sessions"]["agents"]
        for role in ("lead", "coder"):
            self.assertEqual(agents[f"api/{role}"]["status"], "active")
            self.assertEqual(agents[f"api/{role}"]["conversation_id"], f"ultron--api--{role}")

    def test_a_failed_launch_stops_the_roles_already_launched_and_leaves_team_disabled(self) -> None:
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_FAIL_NAME": "ultron--api--coder"}):
            with self.assertRaisesRegex(RuntimeError, "launch refused"):
                self.core.spawn_team("api")
        stops = [c["args"] for c in self.calls() if c["args"][0] == "stop"]
        self.assertEqual(stops, [["stop", "00000001"]])
        self.assertEqual(self.core.get_team("api")["status"], "disabled")

    def test_stop_team_stops_by_session_id_not_name_then_disables(self) -> None:
        self.core.spawn_team("api")
        res = self.core.stop_team("api")
        stops = sorted(c["args"][1] for c in self.calls() if c["args"][0] == "stop")
        self.assertEqual(stops, ["00000001", "00000002"])
        self.assertEqual(res["stop_failures"], {})
        self.assertEqual(self.core.get_team("api")["status"], "disabled")

    def test_stop_team_cli_exits_nonzero_when_a_session_will_not_stop(self) -> None:
        self.core.spawn_team("api")
        res = self.run_cli("stop-team", "api", env_extra={"FAKE_CLAUDE_FAIL_STOP": "00000002"})
        self.assertEqual(res.returncode, 1)
        self.assertIn("api/coder", res.stderr)
        self.assertEqual(self.core.get_team("api")["status"], "disabled")

    def test_harness_comes_from_flag_then_env_then_claude_code_detection(self) -> None:
        from ultron.core.core import resolve_harness

        self.assertEqual(resolve_harness("antigravity"), "antigravity")
        self.assertEqual(resolve_harness(), "claude-code")
        with mock.patch.dict(os.environ, {"ULTRON_HARNESS": "", "CLAUDE_CODE_SESSION_ID": "x"}):
            self.assertEqual(resolve_harness(), "claude-code")
        with mock.patch.dict(os.environ, {"ULTRON_HARNESS": ""}):
            os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
            with self.assertRaisesRegex(ValueError, "--harness"):
                resolve_harness()
        with self.assertRaisesRegex(ValueError, "Unknown harness"):
            resolve_harness("cursor")

    def test_antigravity_spawn_launches_via_agentapi_and_activates_team(self) -> None:
        res = self.core.spawn_team("api", harness="antigravity")
        self.assertEqual(res["status"], "active")
        self.assertEqual(res["harness"], "antigravity")
        self.assertEqual({s["agent_id"] for s in res["sessions"]}, {"api/lead", "api/coder"})
        self.assertEqual(res["next_steps"], [])
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.core.get_team("api")["status"], "active")
        agy_calls = [json.loads(l)["args"] for l in self.agentapi_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(agy_calls), 2)
        self.assertEqual(agy_calls[0][:3], ["new-conversation", "--title=ultron--api--lead", "--model=opus"])
        self.assertEqual(agy_calls[1][:3], ["new-conversation", "--title=ultron--api--coder", "--model=haiku"])

    def test_antigravity_stop_disables_team_directly(self) -> None:
        self.core.activate_team("api", {"lead": "uuid-lead", "coder": "uuid-coder"}, harness="antigravity")
        res = self.core.stop_team("api", harness="antigravity")
        self.assertEqual(res["status"], "disabled")
        self.assertEqual(res["next_steps"], [])
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.core.get_team("api")["status"], "disabled")

    def test_antigravity_prime_launches_a_claude_code_team_without_leaking_its_env(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        self.core.set_team_harness("api", "claude-code")
        os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "secret"
        res = self.core.spawn_team("api")
        self.assertEqual(res["harness"], "claude-code")
        launches = [c for c in self.calls() if c["args"][0] == "--bg"]
        self.assertEqual(len(launches), 2)
        for c in launches:
            self.assertEqual(c["harness_env"], "claude-code")
            self.assertEqual(c["antigravity_env"], [])

    def test_each_role_identity_lives_in_its_own_settings_not_the_launch_env(self) -> None:
        os.environ["ULTRON_AGENT_ID"] = "ultron-prime"
        self.core.spawn_team("api")
        self.assertEqual({c["role_env"] for c in self.calls() if c["args"][0] == "--bg"}, {None})
        for role in ("lead", "coder"):
            settings = json.loads((self.role_dir(role) / ".claude" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(settings["env"], {"ULTRON_AGENT_ID": f"api/{role}", "ULTRON_HARNESS": "claude-code"})

    def test_a_role_shell_cannot_run_lifecycle_commands_but_can_doorbell(self) -> None:
        self.core.spawn_team("api")
        role = {"ULTRON_AGENT_ID": "api/coder"}
        for args in (("stop-team", "api"), ("spawn-team", "api"), ("create-team", "--slug", "x", "--name", "X", "--mission", "m")):
            with self.subTest(cmd=args[0]):
                res = self.run_cli(*args, env_extra=role)
                self.assertEqual(res.returncode, 1)
                self.assertIn("ultron-prime only", res.stderr)
        self.assertEqual(self.core.get_team("api")["status"], "active")
        res = self.run_cli("doorbell", "api/lead", "hi", "--from", "api/coder", env_extra=role)
        self.assertEqual(res.returncode, 0, res.stderr)
        res = self.run_cli("stop-team", "api", env_extra={"ULTRON_AGENT_ID": "ultron-prime"})
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_claude_code_prime_can_spawn_an_antigravity_team(self) -> None:
        self.core.register_prime("prime-session", harness="claude-code")
        self.core.set_team_harness("api", "antigravity")
        res = self.core.spawn_team("api")
        self.assertEqual(res["harness"], "antigravity")
        self.assertEqual(res["status"], "active")
        self.assertEqual(self.calls(), [])

    def test_team_harness_beats_the_environment(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        self.core.set_team_harness("api", "antigravity")
        res = self.core.spawn_team("api")
        self.assertEqual(res["harness"], "antigravity")
        self.assertEqual(res["status"], "active")
        self.assertEqual(self.calls(), [])

    def test_create_team_records_harness_and_rejects_unknown(self) -> None:
        res = self.run_cli("create-team", "--slug", "web", "--name", "Web", "--mission", "m", "--harness", "antigravity")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.core.get_team("web")["harness"], "antigravity")
        with self.assertRaisesRegex(ValueError, "Unknown harness"):
            self.core.set_team_harness("web", "bogus-harness")

    def test_set_harness_refuses_an_active_team(self) -> None:
        self.core.spawn_team("api")
        with self.assertRaisesRegex(ValueError, "stop-team"):
            self.core.set_team_harness("api", "antigravity")

    def test_stop_team_uses_the_team_recorded_harness(self) -> None:
        self.core.activate_team("api", {"lead": "u1", "coder": "u2"}, harness="antigravity")
        res = self.core.stop_team("api")
        self.assertEqual(res["harness"], "antigravity")
        self.assertEqual(self.calls(), [])

    def test_cascade_stop_across_harnesses_stops_both_harnesses(self) -> None:
        self.core.spawn_team("api")
        self.core.create_team(slug="web", name="Web", mission="m", parent_team="api")
        self.core.activate_team("web", {"lead": "u3"}, harness="antigravity")
        res = self.core.stop_team("api", cascade=True)
        self.assertEqual(res["harness"], "mixed")
        self.assertEqual(res["harnesses"], ["antigravity", "claude-code"])
        self.assertEqual(res["status"], "disabled")
        self.assertEqual(self.core.get_team("api")["status"], "disabled")
        self.assertEqual(self.core.get_team("web")["status"], "disabled")

    def test_liveness_covers_a_mixed_hive(self) -> None:
        self.core.spawn_team("api")
        self.core.create_team(slug="web", name="Web", mission="m")
        self.core.activate_team("web", {"lead": "u3"}, harness="antigravity")
        res = self.core.probe_liveness()
        self.assertEqual(res["agents"]["api/lead"]["state"], "alive")
        self.assertEqual(res["agents"]["web/lead"]["state"], "alive")
        self.assertEqual(res["harnesses"], ["antigravity", "claude-code"])

    def test_doorbell_to_claude_code_sends_the_exact_text_via_a_headless_sender(self) -> None:
        self.core.spawn_team("api")
        res = self.run_cli("doorbell", "api/coder", 'see "thread" $X', "--from", "web/lead")
        self.assertEqual(res.returncode, 0, res.stderr)
        call = self.calls()[-1]
        self.assertEqual(call["args"][0], "-p")
        self.assertIn('to="ultron--api--coder"', call["args"][1])
        self.assertIn('\nDoorbell from web/lead: see "thread" $X\n', call["args"][1])
        self.assertEqual(call["args"][call["args"].index("--tools") + 1], "SendMessage")
        self.assertEqual(Path(call["cwd"]).resolve(), Path(tempfile.gettempdir()).resolve())

    def test_doorbell_fails_loudly_when_the_sender_does_not_confirm(self) -> None:
        self.core.spawn_team("api")
        os.environ["FAKE_CLAUDE_DOORBELL_FAIL"] = "1"
        res = self.run_cli("doorbell", "api/coder", "hi")
        self.assertEqual(res.returncode, 1)
        self.assertIn("network error", res.stderr)

    def test_doorbell_refuses_a_disabled_agent(self) -> None:
        with self.assertRaisesRegex(ValueError, "DISABLED"):
            self.core.doorbell("api/lead", "hi")

    def test_doorbell_to_antigravity_uses_agentapi_with_a_live_daemon(self) -> None:
        log = self.root / "agentapi.jsonl"
        fake = self.root / "agentapi"
        fake.write_text(
            "#!/usr/bin/env python3\nimport json, os, sys\n"
            f"open({str(log)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], "
            "'addr': os.environ.get('ANTIGRAVITY_LS_ADDRESS'), 'csrf': os.environ.get('ANTIGRAVITY_CSRF_TOKEN')}) + '\\n')\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        daemon = self.root / "daemon"
        daemon.mkdir()
        (daemon / "hub_1.json").write_text(json.dumps({"pid": os.getpid(), "httpPort": 111, "csrfToken": "live"}))
        stale = daemon / "hub_2.json"
        stale.write_text(json.dumps({"pid": 2**22 + 12345, "httpPort": 222, "csrfToken": "stale"}))
        os.utime(stale, (2_000_000_000, 2_000_000_000))
        for k in ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN"):
            os.environ.pop(k, None)
        os.environ.update({"ULTRON_AGENTAPI_BIN": str(fake), "ULTRON_ANTIGRAVITY_DAEMON_DIR": str(daemon)})
        self.core.register_prime("prime-uuid", harness="antigravity")
        res = self.run_cli("doorbell", "ultron-prime", "done", "--from", "api/lead")
        self.assertEqual(res.returncode, 0, res.stderr)
        sent = json.loads(log.read_text(encoding="utf-8"))
        self.assertEqual(sent["argv"], ["send-message", "prime-uuid", "Doorbell from api/lead: done"])
        self.assertEqual((sent["addr"], sent["csrf"]), ("localhost:111", "live"))

    def test_register_prime_records_the_detected_harness(self) -> None:
        res = self.run_cli("register-prime", "--id", "prime-session")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.core.get_prime_harness(), "claude-code")

    def test_render_spawn_cli_prints_each_harness_without_crashing(self) -> None:
        for harness, marker in (
            ("claude-code", "ultron--api--coder"),
            ("antigravity", "agentapi title=ultron--api--coder"),
            ("opencode", "opencode title=ultron--api--coder"),
        ):
            with self.subTest(harness=harness):
                res = self.run_cli("render-spawn", "api", "--harness", harness)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(marker, res.stdout)

    def test_an_antigravity_session_needs_no_harness_flag(self) -> None:
        del os.environ["ULTRON_HARNESS"]
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "conv-1"
        res = self.run_cli("render-spawn", "api")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("agentapi title=ultron--api--coder", res.stdout)

    def test_without_env_markers_the_harness_follows_prime(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        del os.environ["ULTRON_HARNESS"]
        res = self.run_cli("stop-team", "api")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Disabled team(s) ['api']", res.stdout)

    def test_activate_team_records_the_harness(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        del os.environ["ULTRON_HARNESS"]
        res = self.run_cli("activate-team", "api", "--uuids", json.dumps({"lead": "u1", "coder": "u2"}))
        self.assertEqual(res.returncode, 0, res.stderr)
        sessions = json.loads((self.core.sessions_file).read_text(encoding="utf-8"))
        self.assertEqual(sessions["agents"]["api/coder"]["harness"], "antigravity")

    def test_antigravity_system_prompt_omits_the_claude_import_line(self) -> None:
        for spec in self.core.render_spawn("api", harness="antigravity"):
            self.assertNotIn(ROLE_CONTEXT_IMPORT, spec["role_context"])

    def test_session_id_parsing_accepts_non_hex_ids(self) -> None:
        match = BG_SESSION_ID_RE.search("  claude attach 3f2a9c1e-bg_Z7    open in this terminal")
        self.assertEqual(match.group(1), "3f2a9c1e-bg_Z7")

    def test_liveness_reports_every_spawned_role_alive(self) -> None:
        self.core.spawn_team("api")
        res = self.core.probe_liveness("api")
        self.assertEqual({a: r["state"] for a, r in res["agents"].items()}, {"api/lead": "alive", "api/coder": "alive"})

    def test_liveness_flags_a_dead_session_and_exits_nonzero(self) -> None:
        spawned = self.core.spawn_team("api")
        dead = next(s["session_id"] for s in spawned["sessions"] if s["agent_id"] == "api/coder")
        os.environ["FAKE_CLAUDE_DEAD"] = dead
        res = self.run_cli("liveness", "api")
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertRegex(res.stdout, r"api/coder\s+gone")
        self.assertRegex(res.stdout, r"api/lead\s+alive")

    def test_liveness_ignores_prime_and_disabled_teams(self) -> None:
        self.core.register_prime("prime-session", harness="claude-code")
        self.core.spawn_team("api")
        self.core.stop_team("api")
        self.assertEqual(self.core.probe_liveness()["agents"], {})

    def test_liveness_fails_loudly_when_claude_agents_fails(self) -> None:
        self.core.spawn_team("api")
        os.environ["FAKE_CLAUDE_AGENTS_FAIL"] = "1"
        res = self.run_cli("liveness")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("claude agents --json", res.stderr)

    def test_antigravity_liveness_probes_via_agentapi_metadata(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        self.core.activate_team("api", {"lead": "u1", "coder": "u2"}, harness="antigravity")
        res = self.core.probe_liveness(harness="antigravity")
        self.assertEqual({a: r["state"] for a, r in res["agents"].items()}, {"api/lead": "alive", "api/coder": "alive"})
        with mock.patch.dict(os.environ, {"FAKE_AGENTAPI_DEAD": "u2"}):
            res2 = self.core.probe_liveness(harness="antigravity")
            self.assertEqual(res2["agents"]["api/lead"]["state"], "alive")
            self.assertEqual(res2["agents"]["api/coder"]["state"], "gone")

    def test_spawn_refuses_an_already_active_team(self) -> None:
        self.core.spawn_team("api")
        with self.assertRaisesRegex(ValueError, "already active"):
            self.core.spawn_team("api")

    def test_ephemeral_team_spawn_failure_rollback_and_stop_auto_archive(self) -> None:
        self.core.create_team(
            slug="ephem", name="Ephem", mission="m", default_model="opus", lifespan="ephemeral"
        )
        self.core.add_role(
            team_slug="ephem", role="coder", title="Coder", responsibilities="r", model="haiku"
        )
        # Failure mid-launch keeps newly created ephemeral team unarchived
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_FAIL_NAME": "ultron--ephem--coder"}):
            with self.assertRaises(RuntimeError):
                self.core.spawn_team("ephem")
        ephem = self.core.get_team("ephem")
        self.assertEqual(ephem["status"], "disabled")
        self.assertFalse(ephem["archived"])

        # Successful spawn followed by stop_team auto-archives ephemeral team
        self.core.spawn_team("ephem")
        self.core.stop_team("ephem")
        self.assertTrue(self.core.get_team("ephem")["archived"])

        # Re-spawn failure of an already-archived ephemeral team restores archived=True
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_FAIL_NAME": "ultron--ephem--coder"}):
            with self.assertRaises(RuntimeError):
                self.core.spawn_team("ephem")
        self.assertTrue(self.core.get_team("ephem")["archived"])

    def test_claude_code_model_effort_resolution_and_spawn_flags(self) -> None:
        from ultron.core.core import CLAUDE_EFFORT_LEVELS, resolve_claude_model

        self.assertIsNone(resolve_claude_model("inherit"))
        self.assertEqual(resolve_claude_model("sonnet"), ("sonnet", None))
        self.assertEqual(resolve_claude_model("ollama/qwen3-coder:32b"), ("ollama/qwen3-coder:32b", None))
        for level in sorted(CLAUDE_EFFORT_LEVELS):
            self.assertEqual(resolve_claude_model(f"claude-opus-5-5:{level}"), ("claude-opus-5-5", level))
            self.assertEqual(resolve_claude_model(f"inherit:{level}"), ("", level))
        with self.assertRaises(ValueError):
            resolve_claude_model("medium")

        self.core.create_team(
            slug="eff",
            name="Effort Pod",
            mission="Verify --effort forwarding",
            default_model="claude-opus-5-5:medium",
        )
        self.core.add_role(
            team_slug="eff", role="dev", title="Dev", responsibilities="r", model="haiku"
        )
        self.core.add_role(
            team_slug="eff", role="qa", title="QA", responsibilities="r", model="inherit:low", write_tools=False
        )
        res = self.core.spawn_team("eff")
        by_agent = {s["agent_id"]: s for s in res["sessions"]}
        self.assertEqual(by_agent["eff/lead"]["model"], "claude-opus-5-5:medium")
        self.assertEqual(by_agent["eff/dev"]["model"], "haiku")
        self.assertEqual(by_agent["eff/qa"]["model"], "inherit:low")

        bg_by_name = {
            c["args"][c["args"].index("-n") + 1]: c["args"]
            for c in self.calls()
            if c["args"] and c["args"][0] == "--bg"
        }
        lead_args = bg_by_name["ultron--eff--lead"]
        self.assertEqual(lead_args[lead_args.index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(lead_args[lead_args.index("--effort") + 1], "medium")

        dev_args = bg_by_name["ultron--eff--dev"]
        self.assertEqual(dev_args[dev_args.index("--model") + 1], "haiku")
        self.assertNotIn("--effort", dev_args)

        qa_args = bg_by_name["ultron--eff--qa"]
        self.assertNotIn("--model", qa_args)
        self.assertEqual(qa_args[qa_args.index("--effort") + 1], "low")

        self.core.stop_team("eff")


class RenderSpawnGoldenTestCase(unittest.TestCase):
    def assert_matches_golden(self, harness: str) -> None:
        sys.path.insert(0, str(REPO_ROOT / "tests"))
        from render_spawn_fixture import build_fixture_hive, render_all

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            rendered = render_all(build_fixture_hive(root), root, harness) + "\n"
        golden = (REPO_ROOT / "tests" / "golden" / f"render_spawn_{harness}.json").read_text(encoding="utf-8")
        self.assertEqual(rendered, golden)

    def test_antigravity_spawn_output_is_unchanged(self) -> None:
        self.assert_matches_golden("antigravity")

    def test_claude_code_spawn_output_is_unchanged(self) -> None:
        self.assert_matches_golden("claude-code")

    def test_opencode_spawn_output_is_unchanged(self) -> None:
        self.assert_matches_golden("opencode")


class HarnessAdapterContractTestCase(unittest.TestCase):
    FOREIGN_TOOL_NAMES = {
        "claude-code": ["run_command", "write_file", "edit_file", "read_file", "grep_search",
                        "find_by_name", "send_message", "post_message", "manage_task", "WaitMsBeforeAsync"],
        "antigravity": ["SendMessage", "EnterWorktree", "`Bash`", "`Write`", "`Edit`"],
        "opencode": ["run_command", "write_file", "edit_file", "read_file", "grep_search",
                     "find_by_name", "send_message", "post_message", "SendMessage", "EnterWorktree",
                     "`Bash`", "`Write`", "`Edit`", "manage_task", "WaitMsBeforeAsync"],
    }
    SHARED_SPEC_KEYS = {"agent_id", "team_slug", "role", "read_only_mode", "target_repo", "target_repo_abs"}

    def setUp(self) -> None:
        sys.path.insert(0, str(REPO_ROOT / "tests"))
        from render_spawn_fixture import build_fixture_hive

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.core = build_fixture_hive(Path(tmp.name).resolve())

    def render(self, harness: str) -> list[dict]:
        return [sp for team in ("api", "auth") for sp in self.core.render_spawn(team, harness=harness)]

    def test_no_adapter_leaks_another_harness_tool_names(self) -> None:
        for harness, foreign in self.FOREIGN_TOOL_NAMES.items():
            text = json.dumps(self.render(harness))
            for name in foreign:
                with self.subTest(harness=harness, tool=name):
                    self.assertNotIn(name, text)

    def test_every_adapter_omits_legacy_model_for_tier(self) -> None:
        from ultron.core.core import HARNESS_ADAPTERS

        for adapter in HARNESS_ADAPTERS.values():
            with self.subTest(harness=adapter.name):
                self.assertFalse(hasattr(adapter, "model_for_tier"))

    def test_inherit_omits_model_across_all_adapters(self) -> None:
        from ultron.core.core import (
            resolve_antigravity_model,
            resolve_codex_model,
            resolve_dsh_model,
            resolve_opencode_model,
            resolve_pi_model,
        )

        self.assertIsNone(resolve_antigravity_model("inherit"))
        self.assertIsNone(resolve_opencode_model("inherit"))
        self.assertIsNone(resolve_pi_model("inherit"))
        self.assertIsNone(resolve_dsh_model("inherit"))
        self.assertIsNone(resolve_codex_model("inherit"))

    def test_every_adapter_reports_the_same_role_identity_fields(self) -> None:
        by_harness = {h: self.render(h) for h in self.FOREIGN_TOOL_NAMES}
        for harness, specs in by_harness.items():
            for sp in specs:
                with self.subTest(harness=harness, agent=sp["agent_id"]):
                    self.assertLessEqual(self.SHARED_SPEC_KEYS, set(sp))
        identity = {h: [{k: sp[k] for k in self.SHARED_SPEC_KEYS} for sp in specs] for h, specs in by_harness.items()}
        self.assertEqual(identity["antigravity"], identity["claude-code"])
        self.assertEqual(identity["antigravity"], identity["opencode"])

    def test_unknown_harness_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown harness"):
            self.render("cursor")

    def test_every_adapter_implements_the_full_contract(self) -> None:
        from ultron.core.core import HARNESS_ADAPTERS, HarnessAdapter

        required = ("core_cmd", "target_repo_summary", "build_spec", "spawn", "stop", "role_paths",
                    "doorbell_address", "doorbell_call", "charters_block", "probe", "shell_doorbell")
        for adapter in HARNESS_ADAPTERS.values():
            for method in required:
                with self.subTest(harness=adapter.name, method=method):
                    self.assertIsNot(getattr(type(adapter), method), getattr(HarnessAdapter, method))
            self.assertIsInstance(adapter.launches_from_cli, bool)


class DirectoryAndBoardUseTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "ultron" / "core" / "threads").mkdir(parents=True)
        (self.root / "ultron" / "hive").mkdir(parents=True)
        shutil.copytree(REPO_ROOT / "ultron" / "core" / "templates", self.root / "ultron" / "core" / "templates")
        shutil.copytree(REPO_ROOT / "ultron" / "core" / "blueprints", self.root / "ultron" / "core" / "blueprints")
        self.core = UltronCore(repo_root=self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_directory_lists_a_team_created_after_spawn(self) -> None:
        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="team-one", name="Team One", mission="First team")
        self.core.activate_team("team-one", {"lead": "uuid-one"})

        # Team one is spawned and active. Now create a second team.
        self.core.create_team(slug="team-two", name="Team Two", mission="Second team created later")
        self.core.activate_team("team-two", {"lead": "uuid-two"})

        # Live directory lookup must find team-two immediately
        entries = self.core.directory(no_probe=True)
        agent_ids = [e["agent_id"] for e in entries]
        self.assertIn("team-one/lead", agent_ids)
        self.assertIn("team-two/lead", agent_ids)

        entry_two = self.core.directory("team-two/lead", no_probe=True)
        self.assertEqual(entry_two["team"], "team-two")
        self.assertEqual(entry_two["mission"], "Second team created later")

    def test_owns_matches_a_mission_and_charters(self) -> None:
        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="data-eng", name="Data Engineering", mission="High throughput Postgres stream pipelines")
        self.core.add_role("data-eng", "pipeline", "Stream Developer", "Kafka and Postgres CDC")
        self.core.activate_team("data-eng", {"lead": "uuid-lead", "pipeline": "uuid-pipe"})

        self.core.create_team(slug="web-ui", name="Web UI", mission="Frontend React dashboard")
        self.core.activate_team("web-ui", {"lead": "uuid-web"})

        # Matches team mission
        matches_postgres = self.core.directory(owns="postgres", no_probe=True)
        ids = [m["agent_id"] for m in matches_postgres]
        self.assertIn("data-eng/lead", ids)
        self.assertIn("data-eng/pipeline", ids)
        self.assertNotIn("web-ui/lead", ids)

        # Matches role responsibilities
        matches_kafka = self.core.directory(owns="kafka", no_probe=True)
        kafka_ids = [m["agent_id"] for m in matches_kafka]
        self.assertEqual(kafka_ids, ["data-eng/pipeline"])

        # No match
        self.assertEqual(self.core.directory(owns="nonexistent-xyz", no_probe=True), [])
        # Template boilerplate words from AGENTS.md must NOT match
        self.assertEqual(self.core.directory(owns="doorbell", no_probe=True), [])
        self.assertEqual(self.core.directory(owns="discipline", no_probe=True), [])

    def test_disabled_superior_falls_back_to_prime(self) -> None:
        self.core.register_prime("uuid-prime-live")
        self.core.create_team(slug="parent-pod", name="Parent Pod", mission="Parent")
        self.core.create_team(slug="child-pod", name="Child Pod", mission="Child", parent_team="parent-pod")
        self.core.activate_team("child-pod", {"lead": "uuid-child"}, allow_detached=True)

        entry = self.core.directory("child-pod/lead", no_probe=True)
        self.assertEqual(entry["superior"], "parent-pod/lead")
        self.assertTrue(entry["superior_disabled"])
        self.assertTrue(entry["fallback_to_prime"])
        self.assertEqual(entry["prime_fallback"]["conversation_id"], "uuid-prime-live")

    def test_wakeup_check_is_pull_on_demand(self) -> None:
        self.core.create_team(slug="sample", name="Sample", mission="Sample mission")
        self.core.add_role(team_slug="sample", role="dev", title="Dev", responsibilities="Build")
        for harness in ("antigravity", "claude-code", "opencode", "pi", "dsh", "codex"):
            with self.subTest(harness=harness):
                specs = self.core.render_spawn("sample", harness=harness)
                by_role = {sp["role"]: sp for sp in specs}
                for r_slug, sp in by_role.items():
                    prompt_to_check = sp.get("role_context") or sp.get("define_subagent", {}).get("SystemPrompt", "")
                    boot_prompt = sp.get("initial_prompt") or sp.get("boot_prompt") or ""
                    self.assertIn("## Wakeup Check", prompt_to_check)
                    self.assertIn("directory sample/" + r_slug, prompt_to_check)
                    self.assertIn("--list-tags", prompt_to_check)
                    self.assertIn("--tail 10", prompt_to_check)
                    self.assertIn("--offset", prompt_to_check)
                    self.assertNotIn("Mandatory Startup Hydration", prompt_to_check)
                    self.assertNotIn(f"list --as sample/{r_slug} --visibility global\n", prompt_to_check)
                    self.assertNotIn("Mandatory Startup Hydration", boot_prompt)
                    self.assertNotIn("--visibility personal|team|global", boot_prompt)
                    self.assertNotIn("doorbell ultron-prime", boot_prompt)
                lead_ctx = by_role["lead"]["role_context"]
                dev_ctx = by_role["dev"]["role_context"]
                self.assertIn("Context Curation", lead_ctx)
                self.assertNotIn("Context Curation", dev_ctx)

    def test_respawn_keeps_campaign_active(self) -> None:
        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="respawn-team", name="Respawn Team", mission="Mission")
        self.core.set_campaign("respawn-team", "on")
        self.core.activate_team("respawn-team", {"lead": "uuid-1"})
        self.assertEqual(self.core.get_team("respawn-team")["campaign"], "active")

        # Stopping / disabling the team must preserve campaign: active
        self.core.disable_team("respawn-team")
        self.assertEqual(self.core.get_team("respawn-team")["campaign"], "active")

        # Respawning the team
        self.core.activate_team("respawn-team", {"lead": "uuid-2"})
        entry = self.core.directory("respawn-team/lead", no_probe=True)
        self.assertEqual(entry["campaign"], "active")

        # Only set-campaign off clears it
        self.core.set_campaign("respawn-team", "off")
        self.assertEqual(self.core.get_team("respawn-team")["campaign"], "off")

    def test_probe_failure_reports_warning_and_error_field(self) -> None:
        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="probe-t", name="Probe Team", mission="Probe")
        self.core.activate_team("probe-t", {"lead": "uuid-lead"})

        with mock.patch.object(self.core, "probe_liveness", side_effect=RuntimeError("Claude process crashed")):
            entry = self.core.directory("probe-t/lead", no_probe=False)
            self.assertEqual(entry["running"], "unknown")
            self.assertEqual(entry["probe_error"], "Claude process crashed")

    def test_claude_auth_expiry_warning_and_logged_out_refusal(self) -> None:
        from ultron.core.core import ClaudeCodeAdapter
        fake_bin = self.root / "fake_claude"
        fake_bin.write_text(FAKE_CLAUDE, encoding="utf-8")
        fake_bin.chmod(0o755)

        # 1. Logged out raises RuntimeError
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_AUTH_LOGGED_OUT": "1", "FAKE_CLAUDE_LOG": str(self.root / "log.jsonl")}):
            with self.assertRaisesRegex(RuntimeError, "not logged in"):
                ClaudeCodeAdapter.check_auth_expiry(str(fake_bin))

        # 2. Expiry within 48h prints warning
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_AUTH_EXPIRES_SOON": "1", "FAKE_CLAUDE_LOG": str(self.root / "log.jsonl")}):
            err = io.StringIO()
            with redirect_stderr(err):
                ClaudeCodeAdapter.check_auth_expiry(str(fake_bin))
            self.assertIn("expires soon (4h remaining", err.getvalue())

        # 3. Unparseable output warns and continues without raising
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_AUTH_GARBAGE": "1", "FAKE_CLAUDE_LOG": str(self.root / "log.jsonl")}):
            err = io.StringIO()
            with redirect_stderr(err):
                ClaudeCodeAdapter.check_auth_expiry(str(fake_bin))
            self.assertIn("Could not parse 'claude auth status'", err.getvalue())

    def test_set_campaign_is_prime_only(self) -> None:
        from ultron.core.core import main, ROLE_ID_ENV
        self.core.create_team(slug="camp-test", name="Campaign Test", mission="Mission")

        # Prime sets campaign on
        res = self.core.set_campaign("camp-test", "on")
        self.assertEqual(res["campaign"], "active")
        team = self.core.get_team("camp-test")
        self.assertEqual(team["campaign"], "active")

        # Prime sets campaign off
        res_off = self.core.set_campaign("camp-test", "off")
        self.assertEqual(res_off["campaign"], "off")

        # Role attempting to run set-campaign via CLI must be rejected
        old_env = os.environ.get(ROLE_ID_ENV)
        try:
            os.environ[ROLE_ID_ENV] = "camp-test/coder"
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["--root", str(self.root), "set-campaign", "camp-test", "on"])
            self.assertEqual(code, 1)
            self.assertIn("is for ultron-prime only", err.getvalue())
        finally:
            if old_env is None:
                os.environ.pop(ROLE_ID_ENV, None)
            else:
                os.environ[ROLE_ID_ENV] = old_env

    def test_rendered_prompt_contains_no_other_agent_id(self) -> None:
        self.core.create_team(slug="alpha", name="Alpha", mission="Alpha mission")
        self.core.add_role("alpha", "coder", "Coder", "Code")
        self.core.add_role("alpha", "reviewer", "Reviewer", "Audit", write_tools=False)
        self.core.create_team(slug="sub", name="Sub", parent_team="alpha", mission="Child")
        self.core.add_role("sub", "worker", "Worker", "Work")

        specs = self.core.render_spawn("alpha", harness="claude-code")
        spec_by_role = {s["role"]: s for s in specs}

        # For lead: no member agent IDs ('alpha/coder', 'alpha/reviewer') and no child lead ('sub/lead')
        lead_prompt = spec_by_role["lead"]["role_context"]
        self.assertNotIn("alpha/coder", lead_prompt)
        self.assertNotIn("alpha/reviewer", lead_prompt)
        self.assertNotIn("sub/lead", lead_prompt)

        # For coder: no peer specialist IDs ('alpha/reviewer') and no external team IDs ('sub/lead', 'sub/worker')
        coder_prompt = spec_by_role["coder"]["role_context"]
        self.assertNotIn("alpha/reviewer", coder_prompt)
        self.assertNotIn("sub/lead", coder_prompt)
        self.assertNotIn("sub/worker", coder_prompt)


class AntigravitySwarmTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name).resolve()
        (self.root / "ultron" / "core" / "threads").mkdir(parents=True)
        (self.root / "ultron" / "hive").mkdir(parents=True)
        shutil.copytree(REPO_ROOT / "ultron" / "core" / "templates", self.root / "ultron" / "core" / "templates")
        self.core = UltronCore(repo_root=self.root)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_swarm_name_for_determinism_length_and_reserved_guards(self) -> None:
        import re

        valid_re = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
        self.assertEqual(swarm_name_for(PRIME_ID), "coordinator")
        self.assertEqual(swarm_name_for("api/coder"), "api-coder")
        self.assertEqual(swarm_name_for("xcom-dev/lead"), "xcom-dev-lead")

        # Reserved prefix guard ('coordinator' / 'coordinator-*')
        guarded = swarm_name_for("coordinator/lead")
        self.assertTrue(valid_re.match(guarded))
        self.assertFalse(guarded == "coordinator" or guarded.startswith("coordinator-"))

        # Long slug truncation + deterministic 4-char hash suffix
        long_a = swarm_name_for("very-long-team-slug/very-long-role-name-a")
        long_b = swarm_name_for("very-long-team-slug/very-long-role-name-b")
        self.assertLessEqual(len(long_a), 24)
        self.assertLessEqual(len(long_b), 24)
        self.assertTrue(valid_re.match(long_a))
        self.assertTrue(valid_re.match(long_b))
        self.assertEqual(long_a, swarm_name_for("very-long-team-slug/very-long-role-name-a"))
        self.assertNotEqual(long_a, long_b)

    def test_normalize_and_resolve_antigravity_models(self) -> None:
        # 'inherit' resolves to None; symbolic tiers & legacy aliases are rejected
        self.assertIsNone(resolve_antigravity_model(normalize_model("inherit")))
        for symbolic in ("small", "medium", "large", "flash_lite", "flash", "pro"):
            with self.assertRaisesRegex(ValueError, "set-model-pref"):
                normalize_model(symbolic)

        # Explicit model IDs pass through verbatim (normalized lowercase)
        for explicit in ("gemini-4-argon-high", "gemini-4-neon-xhigh", "claude-opus-5-5-high", "gpt-oss-120b-medium"):
            self.assertEqual(resolve_antigravity_model(normalize_model(explicit)), explicit)

        # Invalid/unsafe strings rejected
        for bad in ("", "   ", "gemini 4", "model;ls", "$(whoami)", "-leading-dash", "x" * 129, "a//b", "a/../b"):
            with self.assertRaises(ValueError):
                normalize_model(bad)

    def test_opencode_model_validation_and_resolution(self) -> None:
        self.assertIsNone(resolve_opencode_model("inherit"))
        self.assertEqual(
            resolve_opencode_model("ollama/qwen3-coder:32b"),
            {"providerID": "ollama", "modelID": "qwen3-coder:32b"},
        )
        self.assertEqual(
            resolve_opencode_model("openrouter/qwen/qwen3-coder:free"),
            {"providerID": "openrouter", "modelID": "qwen/qwen3-coder:free"},
        )
        self.assertEqual(
            resolve_opencode_model("vllm/devstral@v2"),
            {"providerID": "vllm", "modelID": "devstral@v2"},
        )

        # Symbolic tiers fail loud at runtime
        for tier in ("small", "medium", "large"):
            with self.assertRaisesRegex(ValueError, "set-model-pref"):
                resolve_opencode_model(tier)

        # Explicit model without provider/ prefix fails loud for OpenCode
        with self.assertRaisesRegex(ValueError, "provider/model"):
            resolve_opencode_model("gemini-4-argon-high")

    def test_antigravity_spawn_writes_role_context_and_keeps_brief_short(self) -> None:
        fake_agentapi = self.root / "fake_agentapi"
        fake_agentapi.write_text(FAKE_AGENTAPI, encoding="utf-8")
        fake_agentapi.chmod(0o755)
        call_log = self.root / "agentapi_calls.jsonl"
        with mock.patch.dict(os.environ, {
            "ULTRON_AGENTAPI_BIN": str(fake_agentapi),
            "FAKE_AGENTAPI_LOG": str(call_log),
            "ANTIGRAVITY_LS_ADDRESS": "localhost:12345",
            "ANTIGRAVITY_CSRF_TOKEN": "test-csrf",
        }):
            self.core.register_prime("prime-uuid", harness="antigravity")
            self.core.create_team(slug="solver", name="Solver", mission="Solve puzzles", default_model="gemini-4-neon-high")
            self.core.add_role("solver", "arch", "Architect", "Design search", model="gemini-4-argon-high")
            self.core.add_role("solver", "qa", "QA", "Verify", model="inherit", write_tools=False)

            spawned = self.core.spawn_team("solver", harness="antigravity")
            self.assertEqual(spawned["status"], "active")
            specs = {s["role"]: s for s in self.core.render_spawn("solver", harness="antigravity")}

            # Model resolution: explicit passed verbatim, medium/inherit omits --model
            self.assertEqual(specs["lead"]["antigravity_model"], "gemini-4-neon-high")
            self.assertEqual(specs["arch"]["antigravity_model"], "gemini-4-argon-high")
            self.assertEqual(specs["qa"]["antigravity_model"], "")
            calls = [json.loads(l)["args"] for l in call_log.read_text(encoding="utf-8").splitlines()]
            self.assertIn("--model=gemini-4-neon-high", calls[0])
            self.assertIn("--model=gemini-4-argon-high", calls[1])
            self.assertFalse(any(a.startswith("--model=") for a in calls[2]))

            # role_context.generated.md written on disk; initial prompt stays concise and points to it
            for r_slug, sp in specs.items():
                ctx_path = Path(sp["role_context_path"])
                self.assertTrue(ctx_path.is_file(), f"Missing {ctx_path}")
                self.assertEqual(ctx_path.read_text(encoding="utf-8"), sp["role_context"])
                prompt = sp["initial_prompt"]
                self.assertIn(str(ctx_path), prompt)
                self.assertNotIn("## Inherited Team & Ancestor Charters", prompt)
                self.assertLess(len(prompt), len(sp["role_context"]))

            self.assertIn("[READ-ONLY ROLE MODE]", specs["qa"]["role_context"])

    def test_set_model_cli_team_role_and_prime_only_guard(self) -> None:
        self.core.create_team(slug="xcom", name="XCOM", mission="Tactics", default_model="inherit")
        self.core.add_role("xcom", "dev", "Developer", "Code")
        self.core.add_role("xcom", "qa", "QA", "Test")

        # Team-wide set-model updates team default_model AND all roles
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), "set-model", "xcom", "gemini-4-argon-medium"])
        self.assertEqual(rc, 0, err.getvalue())
        team = self.core.get_team("xcom")
        assert team is not None
        self.assertEqual(team["default_model"], "gemini-4-argon-medium")
        self.assertEqual({r["role"]: r["model"] for r in team["roles"]}, {
            "lead": "gemini-4-argon-medium",
            "dev": "gemini-4-argon-medium",
            "qa": "gemini-4-argon-medium",
        })

        # Single-role set-model updates only that role
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), "set-model", "xcom", "--role", "dev", "gemini-4-argon-high"])
        self.assertEqual(rc, 0, err.getvalue())
        team = self.core.get_team("xcom")
        assert team is not None
        self.assertEqual({r["role"]: r["model"] for r in team["roles"]}, {
            "lead": "gemini-4-argon-medium",
            "dev": "gemini-4-argon-high",
            "qa": "gemini-4-argon-medium",
        })

        # Non-prime role cannot run set-model
        old_env = os.environ.get(ROLE_ID_ENV)
        try:
            os.environ[ROLE_ID_ENV] = "xcom/dev"
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = ultron_main(["--root", str(self.root), "set-model", "xcom", "gemini-4-hydrogen-medium"])
            self.assertEqual(rc, 1)
            self.assertIn("is for ultron-prime only", err.getvalue())
        finally:
            if old_env is None:
                os.environ.pop(ROLE_ID_ENV, None)
            else:
                os.environ[ROLE_ID_ENV] = old_env

    def test_whois_swarm_name_and_directory_expose_swarm_handles(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        self.core.create_team(slug="xcom", name="XCOM", mission="Tactics")
        self.core.add_role("xcom", "dev", "Developer", "Code")
        self.core.activate_team("xcom", {"lead": "u-lead", "dev": "u-dev"}, harness="antigravity")

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), "whois", "xcom/dev", "--swarm-name"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(out.getvalue().strip(), "@xcom-dev")

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), "whois", "ultron-prime", "--swarm-name"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(out.getvalue().strip(), "@coordinator")

        # --id-only still returns conversation_id UUID for cross-harness compatibility
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), "whois", "xcom/dev", "--id-only"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(out.getvalue().strip(), "u-dev")

        # directory exposes swarm_name
        dev_entry = self.core.directory("xcom/dev", no_probe=True)
        self.assertEqual(dev_entry["swarm_name"], "xcom-dev")

    def test_opencode_prime_can_spawn_antigravity_team_and_edge_cases(self) -> None:
        fake_agentapi = self.root / "fake_agentapi"
        fake_agentapi.write_text(FAKE_AGENTAPI, encoding="utf-8")
        fake_agentapi.chmod(0o755)
        call_log = self.root / "agentapi_calls.jsonl"
        env = {
            "ULTRON_AGENTAPI_BIN": str(fake_agentapi),
            "FAKE_AGENTAPI_LOG": str(call_log),
            "ANTIGRAVITY_LS_ADDRESS": "localhost:12345",
            "ANTIGRAVITY_CSRF_TOKEN": "test-csrf",
        }
        with mock.patch.dict(os.environ, env):
            self.core.register_prime("ses_opencode_prime", harness="opencode")
            self.core.create_team(
                slug="agy-pod", name="AGY Pod", mission="Test any-Prime spawn",
                default_model="gemini-4-hydrogen-medium", harness="antigravity",
            )
            spawned = self.core.spawn_team("agy-pod")
            self.assertEqual(spawned["harness"], "antigravity")
            self.assertEqual(spawned["status"], "active")
            self.assertEqual(spawned["sessions"][0]["session_id"], "agy-uuid-0001")

            # Liveness CLI exits 1 when get-conversation-metadata reports gone
            with mock.patch.dict(os.environ, {"FAKE_AGENTAPI_DEAD": "agy-uuid-0001"}):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = ultron_main(["--root", str(self.root), "liveness", "agy-pod"])
                self.assertEqual(rc, 1)
                self.assertIn("gone", out.getvalue())

            # branch workspace mode fails loud against non-Git root
            self.core.create_team(
                slug="agy-br", name="Branch", mission="m",
                workspace_mode="branch", harness="antigravity",
            )
            with self.assertRaisesRegex(ValueError, "not inside a Git repository"):
                self.core.spawn_team("agy-br")

            # agentapi failure leaves team disabled
            self.core.create_team(slug="agy-fail", name="Fail", mission="m", harness="antigravity")
            with mock.patch.dict(os.environ, {"FAKE_AGENTAPI_FAIL_NEW": "1"}):
                with self.assertRaisesRegex(RuntimeError, "agentapi new-conversation failed"):
                    self.core.spawn_team("agy-fail")
            self.assertEqual(self.core.get_team("agy-fail")["status"], "disabled")

    def test_per_role_harness_and_model_inheritance_and_cli_overrides(self) -> None:
        self.core.create_team(
            slug="mix-cfg", name="Mix Cfg", mission="Test inheritance",
            default_model="sonnet", harness="claude-code",
        )
        r_dev = self.core.add_role(
            "mix-cfg", "dev", "Dev", "Code",
            model="llamacpp/qwen3.5-9b", harness="opencode",
        )
        r_qa = self.core.add_role("mix-cfg", "qa", "QA", "Test")

        # Inherited vs overridden harness & model
        self.assertEqual(r_dev["raw_harness"], "opencode")
        self.assertEqual(r_dev["configured_harness"], "opencode")
        self.assertEqual(r_dev["model"], "llamacpp/qwen3.5-9b")
        self.assertEqual(r_qa["raw_harness"], "")
        self.assertEqual(r_qa["configured_harness"], "claude-code")
        self.assertEqual(r_qa["model"], "sonnet")

        # CLI set-harness --role overrides lead, and --clear resets it back to team harness
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), "set-harness", "mix-cfg", "--role", "lead", "antigravity"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(self.core.get_agent("mix-cfg/lead")["raw_harness"], "antigravity")
        self.assertEqual(self.core.get_agent("mix-cfg/lead")["configured_harness"], "antigravity")

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), "set-harness", "mix-cfg", "--role", "lead", "--clear"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(self.core.get_agent("mix-cfg/lead")["raw_harness"], "")
        self.assertEqual(self.core.get_agent("mix-cfg/lead")["configured_harness"], "claude-code")

        # CLI set-model --role --clear resets dev back to team default_model
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), "set-model", "mix-cfg", "--role", "dev", "--clear"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(self.core.get_agent("mix-cfg/dev")["model"], "sonnet")

        # activate_team with role_harnesses binds per-role harnesses atomically
        self.core.activate_team(
            "mix-cfg",
            {"lead": "u-lead", "dev": "ses-dev", "qa": "ultron--mix-cfg--qa"},
            role_harnesses={"lead": "antigravity", "dev": "opencode", "qa": "claude-code"},
        )
        self.assertEqual(self.core.get_agent("mix-cfg/lead")["harness"], "antigravity")
        self.assertEqual(self.core.get_agent("mix-cfg/dev")["harness"], "opencode")
        self.assertEqual(self.core.get_agent("mix-cfg/qa")["harness"], "claude-code")


class OpenCodeLifecycleTestCase(unittest.TestCase):
    """Tests OpenCodeAdapter end-to-end against a stdlib ThreadingHTTPServer mock of `opencode serve`."""

    def setUp(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        import urllib.parse

        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name).resolve()
        (self.root / "ultron" / "core" / "threads").mkdir(parents=True)
        (self.root / "ultron" / "hive").mkdir(parents=True)
        shutil.copytree(REPO_ROOT / "ultron" / "core" / "templates", self.root / "ultron" / "core" / "templates")
        self.core = UltronCore(repo_root=self.root)

        self.state = {
            "sessions": {},
            "statuses": {},
            "requests": [],
            "counter": 0,
            "fail_prompt_on_call": None,
            "prompt_calls": 0,
            "required_auth": None,
        }
        state = self.state

        class MockOpenCodeHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def _send(self, code: int, payload: object = None) -> None:
                raw = b"" if payload is None else json.dumps(payload).encode("utf-8")
                self.send_response(code)
                if raw:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def _check_auth(self) -> bool:
                req_auth = state["required_auth"]
                if req_auth and self.headers.get("Authorization") != req_auth:
                    self._send(401, {"error": "unauthorized"})
                    return False
                return True

            def _read_json(self) -> object:
                length = int(self.headers.get("Content-Length") or "0")
                if not length:
                    return None
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def do_GET(self) -> None:
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                state["requests"].append(("GET", parsed.path, qs, None, self.headers.get("Authorization")))
                if parsed.path == "/global/health":
                    self._send(200, {"healthy": True, "version": "1.19.6-mock"})
                elif parsed.path == "/experimental/session":
                    self._send(200, list(state["sessions"].values()))
                elif parsed.path == "/session/status":
                    directory = (qs.get("directory") or [""])[0]
                    out = {
                        sid: {"type": state["statuses"].get(sid, "idle")}
                        for sid, s in state["sessions"].items()
                        if not directory or s.get("directory") == directory
                    }
                    self._send(200, out)
                elif parsed.path.startswith("/session/"):
                    sid = parsed.path.split("/", 2)[2]
                    if sid in state["sessions"]:
                        self._send(200, state["sessions"][sid])
                    else:
                        self._send(404, {"error": "not found"})
                else:
                    self._send(404, {"error": "unknown route"})

            def do_POST(self) -> None:
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                body = self._read_json()
                state["requests"].append(("POST", parsed.path, qs, body, self.headers.get("Authorization")))
                if parsed.path == "/session":
                    state["counter"] += 1
                    sid = f"ses_mock_{state['counter']:04d}"
                    directory = (qs.get("directory") or [""])[0]
                    sess = {
                        "id": sid,
                        "directory": directory,
                        "title": (body or {}).get("title", ""),
                        "permission": (body or {}).get("permission", []),
                        "model": (body or {}).get("model"),
                    }
                    state["sessions"][sid] = sess
                    state["statuses"][sid] = "idle"
                    self._send(200, sess)
                elif parsed.path.endswith("/prompt_async"):
                    sid = parsed.path.split("/")[2]
                    if sid not in state["sessions"]:
                        self._send(404, {"error": "session not found"})
                        return
                    state["prompt_calls"] += 1
                    if state["fail_prompt_on_call"] == state["prompt_calls"]:
                        self._send(500, {"error": "simulated provider failure"})
                        return
                    self._send(204, None)
                elif parsed.path.endswith("/abort"):
                    sid = parsed.path.split("/")[2]
                    if sid in state["sessions"]:
                        self._send(200, True)
                    else:
                        self._send(404, {"error": "not found"})
                else:
                    self._send(404, {"error": "unknown route"})

            def do_DELETE(self) -> None:
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                state["requests"].append(("DELETE", parsed.path, qs, None, self.headers.get("Authorization")))
                if parsed.path.startswith("/session/"):
                    sid = parsed.path.split("/", 2)[2]
                    if sid in state["sessions"]:
                        del state["sessions"][sid]
                        state["statuses"].pop(sid, None)
                        self._send(200, True)
                    else:
                        self._send(404, {"error": "not found"})
                else:
                    self._send(404, {"error": "unknown route"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), MockOpenCodeHandler)
        port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"http://127.0.0.1:{port}"
        self._env_patch = mock.patch.dict(os.environ, {"ULTRON_OPENCODE_URL": self.url}, clear=False)
        self._env_patch.start()
        os.environ.pop("OPENCODE_SERVER_PASSWORD", None)
        os.environ.pop("OPENCODE_SERVER_USERNAME", None)

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
        self._tmpdir.cleanup()

    def test_opencode_spawn_permissions_read_only_and_role_context(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        self.core.create_team(
            slug="local-dev", name="Local Dev", mission="Local GPU coding",
            default_model="ollama/qwen3-coder:32b", harness="opencode",
        )
        self.core.add_role("local-dev", "coder", "Coder", "Write code", model="inherit")
        self.core.add_role("local-dev", "qa", "QA", "Audit", model="vllm/deepseek-r1:32b", write_tools=False)

        res = self.core.spawn_team("local-dev", mission_brief="Verify local loop")
        self.assertEqual(res["harness"], "opencode")
        self.assertEqual(res["status"], "active")
        self.assertEqual(len(res["sessions"]), 3)
        self.assertEqual(len(self.state["sessions"]), 3)

        # Verify POST /session payloads: model schema uses {"providerID", "id"} and omits on inherit
        create_reqs = [r for r in self.state["requests"] if r[0] == "POST" and r[1] == "/session"]
        by_title = {r[3]["title"]: r for r in create_reqs}
        self.assertEqual(by_title["ultron--local-dev--lead"][3]["model"], {"providerID": "ollama", "id": "qwen3-coder:32b"})
        self.assertNotIn("model", by_title["ultron--local-dev--coder"][3])
        self.assertEqual(by_title["ultron--local-dev--qa"][3]["model"], {"providerID": "vllm", "id": "deepseek-r1:32b"})

        # Hard permission rulesets: external_directory allowed; task & question denied; edit/write/apply_patch denied for read-only qa
        qa_perms = {(p["permission"], p["action"]) for p in by_title["ultron--local-dev--qa"][3]["permission"]}
        self.assertIn(("external_directory", "allow"), qa_perms)
        self.assertIn(("task", "deny"), qa_perms)
        self.assertIn(("question", "deny"), qa_perms)
        self.assertIn(("edit", "deny"), qa_perms)
        self.assertIn(("write", "deny"), qa_perms)
        self.assertIn(("apply_patch", "deny"), qa_perms)

        # Verify POST /prompt_async uses {"providerID", "modelID"} + system prompt + role_context.generated.md on disk
        prompt_reqs = [r for r in self.state["requests"] if r[0] == "POST" and r[1].endswith("/prompt_async")]
        self.assertEqual(len(prompt_reqs), 3)
        self.assertEqual(prompt_reqs[0][3]["model"], {"providerID": "ollama", "modelID": "qwen3-coder:32b"})
        self.assertIn("ULTRON_ROLE_ASSIGNMENT", prompt_reqs[0][3]["system"])
        lead_ctx = self.root / "ultron" / "hive" / "local-dev" / "roles" / "lead" / ROLE_CONTEXT_FILENAME
        self.assertTrue(lead_ctx.is_file())

    def test_opencode_spawn_rollback_on_partial_failure(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        self.core.create_team(
            slug="rb-team", name="Rollback", mission="Test rollback",
            default_model="ollama/qwen3-coder:32b", harness="opencode",
        )
        self.core.add_role("rb-team", "coder", "Coder", "Code", model="ollama/qwen3-coder:32b")
        self.state["fail_prompt_on_call"] = 2

        with self.assertRaisesRegex(RuntimeError, "simulated provider failure"):
            self.core.spawn_team("rb-team")

        # Already-created sessions were rolled back (aborted & deleted), team stayed disabled
        self.assertEqual(self.state["sessions"], {})
        self.assertEqual(self.core.get_team("rb-team")["status"], "disabled")

    def test_opencode_liveness_stop_and_cross_harness_doorbell_with_basic_auth(self) -> None:
        import base64

        expected_auth = "Basic " + base64.b64encode(b"opencode:secret123").decode("ascii")
        self.state["required_auth"] = expected_auth
        with mock.patch.dict(os.environ, {"OPENCODE_SERVER_PASSWORD": "secret123"}):
            self.core.register_prime("prime-uuid", harness="antigravity")
            self.core.create_team(
                slug="gpu-pod", name="GPU Pod", mission="Local inference",
                default_model="vllm/devstral:24b", harness="opencode",
            )
            self.core.add_role("gpu-pod", "dev", "Dev", "Code", model="vllm/devstral:24b")

            spawned = self.core.spawn_team("gpu-pod")
            lead_sid = next(s["session_id"] for s in spawned["sessions"] if s["agent_id"] == "gpu-pod/lead")
            dev_sid = next(s["session_id"] for s in spawned["sessions"] if s["agent_id"] == "gpu-pod/dev")
            self.state["statuses"][dev_sid] = "busy"

            # Liveness reports alive with idle/busy detail
            live = self.core.probe_liveness("gpu-pod")
            self.assertEqual(live["agents"]["gpu-pod/lead"]["state"], "alive")
            self.assertEqual(live["agents"]["gpu-pod/lead"]["detail"], "idle")
            self.assertEqual(live["agents"]["gpu-pod/dev"]["state"], "alive")
            self.assertEqual(live["agents"]["gpu-pod/dev"]["detail"], "busy")

            # Cross-harness doorbell (Antigravity Prime -> OpenCode role) with Basic Auth
            db_res = self.core.doorbell("gpu-pod/dev", "Run benchmark suite", sender="ultron-prime")
            self.assertEqual(db_res["harness"], "opencode")
            db_req = self.state["requests"][-1]
            self.assertEqual(db_req[0], "POST")
            self.assertEqual(db_req[1], f"/session/{dev_sid}/prompt_async")
            self.assertEqual(db_req[4], expected_auth)
            self.assertIn("Doorbell from ultron-prime: Run benchmark suite", db_req[3]["parts"][0]["text"])

            # Simulate vanished session -> liveness CLI exits 1 and flags 'gone'
            del self.state["sessions"][dev_sid]
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = ultron_main(["--root", str(self.root), "liveness", "gpu-pod"])
            self.assertEqual(rc, 1)
            self.assertIn("gone", out.getvalue())

            # Stop team aborts & deletes remaining session and disables team
            stopped = self.core.stop_team("gpu-pod")
            self.assertEqual(stopped["status"], "disabled")
            self.assertEqual(self.state["sessions"], {})
            self.assertEqual(self.core.get_team("gpu-pod")["status"], "disabled")
            self.assertTrue(any(r[0] == "POST" and r[1] == f"/session/{lead_sid}/abort" for r in self.state["requests"]))

    def test_opencode_fail_loud_unreachable_server_unmapped_tier_and_branch_mode(self) -> None:
        self.core.register_prime("prime-uuid", harness="antigravity")
        self.core.create_team(slug="unmapped", name="Unmapped", mission="m", default_model="qwen3-without-provider", harness="opencode")
        with self.assertRaisesRegex(ValueError, "provider/model"):
            self.core.spawn_team("unmapped")
        self.assertEqual(self.state["sessions"], {})

        self.core.create_team(
            slug="br-team", name="Branch", mission="m",
            default_model="ollama/qwen3-coder:32b", workspace_mode="branch", harness="opencode",
        )
        with self.assertRaisesRegex(ValueError, "not inside a Git repository"):
            self.core.spawn_team("br-team")

        self.core.create_team(
            slug="down-team", name="Down", mission="m",
            default_model="ollama/qwen3-coder:32b", harness="opencode",
        )
        with mock.patch.dict(os.environ, {"ULTRON_OPENCODE_URL": "http://127.0.0.1:1"}):
            with self.assertRaisesRegex(RuntimeError, "opencode serve"):
                self.core.spawn_team("down-team")

    def test_mixed_three_harness_coding_light_team_lifecycle_and_rollback(self) -> None:
        shutil.copytree(REPO_ROOT / "ultron" / "core" / "blueprints", self.root / "ultron" / "core" / "blueprints")
        fake_claude = self.root / "fake_claude"
        fake_claude.write_text(FAKE_CLAUDE, encoding="utf-8")
        fake_claude.chmod(0o755)
        claude_log = self.root / "claude_calls.jsonl"
        fake_agentapi = self.root / "fake_agentapi"
        fake_agentapi.write_text(FAKE_AGENTAPI, encoding="utf-8")
        fake_agentapi.chmod(0o755)
        agy_log = self.root / "agentapi_calls.jsonl"

        env = {
            "ULTRON_CLAUDE_BIN": str(fake_claude),
            "FAKE_CLAUDE_LOG": str(claude_log),
            "ULTRON_AGENTAPI_BIN": str(fake_agentapi),
            "FAKE_AGENTAPI_LOG": str(agy_log),
            "ANTIGRAVITY_LS_ADDRESS": "localhost:12345",
            "ANTIGRAVITY_CSRF_TOKEN": "test-csrf",
        }
        with mock.patch.dict(os.environ, env):
            self.core.register_prime("prime-uuid", harness="antigravity")
            self.core.create_team(
                slug="xcom-mix",
                blueprint="coding-light",
                mission="Mixed 3-harness solver pod",
                default_model="sonnet",
                harness="claude-code",
            )
            self.core.set_team_harness("xcom-mix", "antigravity", role="lead")
            self.core.set_model("xcom-mix", "gemini-4-hydrogen-medium", role="lead")
            self.core.set_team_harness("xcom-mix", "opencode", role="dev")
            self.core.set_model("xcom-mix", "llamacpp/qwen3.5-9b", role="dev")

            # 1. render-spawn routes each role to its harness & switches Claude Code roles to core.py doorbell
            specs = {s["role"]: s for s in self.core.render_spawn("xcom-mix")}
            self.assertEqual(
                {r: s["harness"] for r, s in specs.items()},
                {"lead": "antigravity", "spec": "claude-code", "qa": "claude-code", "dev": "opencode"},
            )
            self.assertIn("doorbell <target_agent_id>", specs["spec"]["role_context"])
            self.assertNotIn("call `SendMessage` with that address", specs["spec"]["role_context"])

            # 2. Single-step spawn-team across all 3 harnesses
            spawned = self.core.spawn_team("xcom-mix", mission_brief="Build solver")
            self.assertEqual(spawned["harness"], "mixed")
            self.assertEqual(spawned["harnesses"], ["antigravity", "claude-code", "opencode"])
            self.assertEqual(spawned["status"], "active")
            self.assertEqual(len(spawned["sessions"]), 4)
            self.assertEqual(self.core.get_agent("xcom-mix/lead")["harness"], "antigravity")
            self.assertEqual(self.core.get_agent("xcom-mix/spec")["harness"], "claude-code")
            self.assertEqual(self.core.get_agent("xcom-mix/qa")["harness"], "claude-code")
            self.assertEqual(self.core.get_agent("xcom-mix/dev")["harness"], "opencode")

            # 3. Liveness probes all 3 harnesses
            live = self.core.probe_liveness("xcom-mix")
            self.assertEqual(live["harnesses"], ["antigravity", "claude-code", "opencode"])
            self.assertEqual({a: r["state"] for a, r in live["agents"].items()}, {
                "xcom-mix/lead": "alive",
                "xcom-mix/spec": "alive",
                "xcom-mix/qa": "alive",
                "xcom-mix/dev": "alive",
            })

            # 4. Doorbell wakes each harness cleanly
            self.assertEqual(self.core.doorbell("xcom-mix/lead", "ping", sender="ultron-prime")["harness"], "antigravity")
            self.assertEqual(self.core.doorbell("xcom-mix/spec", "ping", sender="xcom-mix/lead")["harness"], "claude-code")
            self.assertEqual(self.core.doorbell("xcom-mix/dev", "ping", sender="xcom-mix/spec")["harness"], "opencode")

            # 5. Stop-team tears down all 3 harnesses cleanly
            stopped = self.core.stop_team("xcom-mix")
            self.assertEqual(stopped["harness"], "mixed")
            self.assertEqual(stopped["status"], "disabled")
            self.assertEqual(self.state["sessions"], {})
            self.assertEqual(self.core.get_team("xcom-mix")["status"], "disabled")

            # 6. Cross-harness rollback: OpenCode fails after Claude Code launched -> Claude Code sessions stopped
            self.state["prompt_calls"] = 0
            self.state["fail_prompt_on_call"] = 1
            claude_stops_before = sum(
                1 for l in claude_log.read_text(encoding="utf-8").splitlines()
                if json.loads(l)["args"][:1] == ["stop"]
            )
            with self.assertRaisesRegex(RuntimeError, "Rolled back harnesses"):
                self.core.spawn_team("xcom-mix")
            claude_stops_after = sum(
                1 for l in claude_log.read_text(encoding="utf-8").splitlines()
                if json.loads(l)["args"][:1] == ["stop"]
            )
            self.assertGreaterEqual(claude_stops_after - claude_stops_before, 2)
            self.assertEqual(self.state["sessions"], {})
            self.assertEqual(self.core.get_team("xcom-mix")["status"], "disabled")


class QueuedTurnHarnessesTestCase(unittest.TestCase):
    """End-to-end QA tests for Pi, DeepSeekHarness (dsh), and OpenAI Codex CLI adapters."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.core = UltronCore(repo_root=self.root)
        self.target_repo = self.root / "ext-app"
        self.target_repo.mkdir(parents=True, exist_ok=True)

    def _make_fake_cli(self, name: str, log_path: Path, emit_json: str = "") -> Path:
        script = self.root / f"fake_{name}.py"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            f"log_path = {str(log_path)!r}\n"
            "rec = {\n"
            "    'args': sys.argv[1:],\n"
            "    'cwd': os.getcwd(),\n"
            "    'harness': os.environ.get('ULTRON_HARNESS', ''),\n"
            "    'agent_id': os.environ.get('ULTRON_AGENT_ID', ''),\n"
            "    'dsh_home': os.environ.get('DSH_HOME', ''),\n"
            "}\n"
            "with open(log_path, 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps(rec) + '\\n')\n"
            + (f"print({emit_json!r}, flush=True)\n" if emit_json else "")
            + "sys.exit(0)\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return script

    def _wait_for_log_count(self, log_path: Path, expected: int, timeout: float = 8.0) -> list[dict]:
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if log_path.is_file():
                lines = [l for l in log_path.read_text(encoding="utf-8").splitlines() if l.strip()]
                if len(lines) >= expected:
                    return [json.loads(l) for l in lines]
            time.sleep(0.05)
        actual = log_path.read_text(encoding="utf-8").splitlines() if log_path.is_file() else []
        self.fail(f"Timed out waiting for {expected} entries in {log_path}; got {len(actual)}: {actual}")

    def test_model_resolvers_for_pi_dsh_and_codex(self) -> None:
        # Pi: inherit -> None; symbolic tiers rejected; explicit passes through
        self.assertIsNone(resolve_pi_model("inherit"))
        with self.assertRaisesRegex(ValueError, "set-model-pref"):
            resolve_pi_model("small")
        self.assertEqual(resolve_pi_model("anthropic/claude-sonnet-4-5:high"), "anthropic/claude-sonnet-4-5:high")

        # DSH: inherit -> None; symbolic tiers rejected; provider/model split
        self.assertIsNone(resolve_dsh_model("inherit"))
        with self.assertRaisesRegex(ValueError, "set-model-pref"):
            resolve_dsh_model("large")
        self.assertEqual(resolve_dsh_model("deepseek-reasoner"), (None, "deepseek-reasoner"))
        self.assertEqual(resolve_dsh_model("openai/gpt-5"), ("openai", "gpt-5"))

        # Codex: inherit -> None; symbolic tiers rejected; model:effort split
        self.assertIsNone(resolve_codex_model("inherit"))
        with self.assertRaisesRegex(ValueError, "set-model-pref"):
            resolve_codex_model("medium")
        self.assertEqual(resolve_codex_model("gpt-5.6-terra"), ("gpt-5.6-terra", None))
        self.assertEqual(resolve_codex_model("gpt-5.6-terra:high"), ("gpt-5.6-terra", "high"))

    def test_pi_full_lifecycle_and_serialized_doorbells(self) -> None:
        log_path = self.root / "pi.log"
        fake_pi = self._make_fake_cli("pi", log_path, emit_json='{"type":"agent_end"}')
        with mock.patch.dict(os.environ, {"ULTRON_PI_BIN": str(fake_pi)}):
            self.core.register_prime("prime-1", harness="antigravity")
            self.core.create_team(
                slug="pi-pod",
                blueprint="coding-light",
                mission="Pi test pod",
                default_model="anthropic/claude-sonnet-4-5:medium",
                harness="pi",
                target_repo=str(self.target_repo),
            )
            self.core.add_role("pi-pod", role="auditor", title="Auditor", responsibilities="Read-only audit", write_tools=False)
            specs = {s["role"]: s for s in self.core.render_spawn("pi-pod")}
            self.assertEqual(specs["auditor"]["tools_allowlist"], "read,bash,grep,find,ls")
            self.assertEqual(specs["dev"]["tools_allowlist"], "")

            spawned = self.core.spawn_team("pi-pod", mission_brief="Verify Pi")
            self.assertEqual(spawned["harness"], "pi")
            self.assertEqual(spawned["status"], "active")
            self.assertEqual(len(spawned["sessions"]), 5)
            self.assertTrue(all(s["session_name"].startswith("ultron--pi-pod--") for s in spawned["sessions"]))

            # Wait for all 5 boot turns to complete
            boot_recs = self._wait_for_log_count(log_path, 5)
            self.assertTrue(all(r["harness"] == "pi" for r in boot_recs))
            dev_boot = [r for r in boot_recs if r["agent_id"] == "pi-pod/dev"][0]
            self.assertIn("--append-system-prompt", dev_boot["args"])
            self.assertIn("--model", dev_boot["args"])
            self.assertIn("anthropic/claude-sonnet-4-5:medium", dev_boot["args"])
            self.assertNotIn("--continue", dev_boot["args"])
            self.assertNotIn("--", dev_boot["args"])

            # Send two consecutive doorbells to dev -> must serialize and pass --continue
            self.core.doorbell("pi-pod/dev", "first ping", sender="ultron-prime")
            self.core.doorbell("pi-pod/dev", "second ping", sender="ultron-prime")
            all_recs = self._wait_for_log_count(log_path, 7)
            dev_resumes = [r for r in all_recs if r["agent_id"] == "pi-pod/dev" and "--continue" in r["args"]]
            self.assertEqual(len(dev_resumes), 2)
            self.assertIn("first ping", dev_resumes[0]["args"][-1])
            self.assertIn("second ping", dev_resumes[1]["args"][-1])

            # Probe reports alive, stop cleans up worker dirs
            live = self.core.probe_liveness("pi-pod")
            self.assertEqual(live["agents"]["pi-pod/dev"]["state"], "alive")
            stopped = self.core.stop_team("pi-pod")
            self.assertEqual(stopped["status"], "disabled")
            with self.assertRaisesRegex(ValueError, "DISABLED"):
                self.core.doorbell("pi-pod/dev", "after stop", sender="ultron-prime")

    def test_dsh_full_lifecycle_session_capture_and_patch(self) -> None:
        log_path = self.root / "dsh.log"
        fake_dsh = self._make_fake_cli("dsh", log_path, emit_json='{"type":"session.created","sessionId":"dsh-sess-42"}')
        env = {"ULTRON_DSH_BIN": str(fake_dsh)}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("DSH_HOME", None)
            self.core.register_prime("prime-1", harness="antigravity")
            self.core.create_team(
                slug="dsh-pod",
                name="DSH Pod",
                mission="DSH test",
                default_model="deepseek-reasoner",
                harness="dsh",
                target_repo=str(self.target_repo),
            )
            self.core.add_role("dsh-pod", role="spec", title="Spec", responsibilities="Spec", write_tools=False)
            self.core.add_role("dsh-pod", role="dev", title="Dev", responsibilities="Dev", write_tools=True)

            spawned = self.core.spawn_team("dsh-pod", mission_brief="Verify DSH")
            self.assertEqual(spawned["harness"], "dsh")
            boot_recs = self._wait_for_log_count(log_path, 3)
            spec_boot = [r for r in boot_recs if r["agent_id"] == "dsh-pod/spec"][0]
            dev_boot = [r for r in boot_recs if r["agent_id"] == "dsh-pod/dev"][0]

            # Explicit DSH_HOME injected even when unset in parent env
            self.assertTrue(dev_boot["dsh_home"])
            # Read-only spec runs in ultron_root (no --add-dir ext-app); dev runs in ext-app with --add-dir ultron_root
            self.assertEqual(Path(spec_boot["cwd"]).resolve(), self.root.resolve())
            self.assertEqual(Path(dev_boot["cwd"]).resolve(), self.target_repo.resolve())
            self.assertIn("--add-dir", dev_boot["args"])
            self.assertIn("--patch", dev_boot["args"])
            patch_idx = dev_boot["args"].index("--patch") + 1
            patch_text = Path(dev_boot["args"][patch_idx]).read_text(encoding="utf-8")
            self.assertIn("id: agent-default-model", patch_text)
            self.assertIn("provider: deepseek-official", patch_text)
            self.assertIn("model: deepseek-reasoner", patch_text)

            # Doorbell resumes with captured sessionId
            self.core.doorbell("dsh-pod/dev", "resume check", sender="ultron-prime")
            all_recs = self._wait_for_log_count(log_path, 4)
            resumes = [r for r in all_recs if "--session-id" in r["args"]]
            self.assertEqual(len(resumes), 1)
            self.assertEqual(resumes[0]["args"][resumes[0]["args"].index("--session-id") + 1], "dsh-sess-42")
            self.assertIn("resume check", resumes[0]["args"][-1])

            stopped = self.core.stop_team("dsh-pod")
            self.assertEqual(stopped["status"], "disabled")

    def test_codex_full_lifecycle_thread_capture_and_effort(self) -> None:
        log_path = self.root / "codex.log"
        fake_codex = self._make_fake_cli("codex", log_path, emit_json='{"type":"thread.started","thread_id":"codex-thr-99"}')
        with mock.patch.dict(os.environ, {"ULTRON_CODEX_BIN": str(fake_codex)}):
            self.core.register_prime("prime-1", harness="antigravity")
            self.core.create_team(
                slug="cdx-pod",
                name="Codex Pod",
                mission="Codex test",
                default_model="gpt-5.2-codex:high",
                harness="codex",
                target_repo=str(self.target_repo),
            )
            self.core.add_role("cdx-pod", role="spec", title="Spec", responsibilities="Spec", write_tools=False)
            self.core.add_role("cdx-pod", role="dev", title="Dev", responsibilities="Dev", write_tools=True)

            spawned = self.core.spawn_team("cdx-pod", mission_brief="Verify Codex")
            self.assertEqual(spawned["harness"], "codex")
            boot_recs = self._wait_for_log_count(log_path, 3)
            spec_boot = [r for r in boot_recs if r["agent_id"] == "cdx-pod/spec"][0]
            dev_boot = [r for r in boot_recs if r["agent_id"] == "cdx-pod/dev"][0]

            # Read-only spec scoped to ultron_root; dev scoped to target_repo + --add-dir ultron_root
            self.assertEqual(Path(spec_boot["args"][spec_boot["args"].index("-C") + 1]).resolve(), self.root.resolve())
            self.assertEqual(Path(dev_boot["args"][dev_boot["args"].index("-C") + 1]).resolve(), self.target_repo.resolve())
            self.assertIn("--add-dir", dev_boot["args"])
            self.assertIn("-m", dev_boot["args"])
            self.assertEqual(dev_boot["args"][dev_boot["args"].index("-m") + 1], "gpt-5.2-codex")
            self.assertIn('model_reasoning_effort="high"', dev_boot["args"])
            self.assertIn("sandbox_workspace_write.network_access=true", dev_boot["args"])

            # Doorbell resumes with captured thread_id AND preserves -C, -s workspace-write, --add-dir, network_access
            self.core.doorbell("cdx-pod/dev", "codex follow-up", sender="ultron-prime")
            all_recs = self._wait_for_log_count(log_path, 4)
            resumes = [r for r in all_recs if "resume" in r["args"]]
            self.assertEqual(len(resumes), 1)
            self.assertEqual(resumes[0]["args"][resumes[0]["args"].index("resume") + 1], "codex-thr-99")
            self.assertIn("-s", resumes[0]["args"])
            self.assertEqual(resumes[0]["args"][resumes[0]["args"].index("-s") + 1], "workspace-write")
            self.assertIn("--add-dir", resumes[0]["args"])
            self.assertIn("sandbox_workspace_write.network_access=true", resumes[0]["args"])
            self.assertIn("codex follow-up", resumes[0]["args"][-1])

            stopped = self.core.stop_team("cdx-pod")
            self.assertEqual(stopped["status"], "disabled")

    def test_codex_network_opt_out_and_role_context_templates(self) -> None:
        (self.target_repo / "AGENTS.md").write_text("# Target Guidelines\n", encoding="utf-8")
        self.core.create_team(
            slug="ctx-ext",
            name="Context Ext",
            mission="Verify role_context rendering across queued-turn harnesses",
            default_model="inherit",
            harness="codex",
            target_repo=str(self.target_repo),
        )
        self.core.add_role("ctx-ext", role="qa", title="QA", responsibilities="Audit", write_tools=False)
        self.core.add_role("ctx-ext", role="ds", title="DSH", responsibilities="Audit", harness="dsh", write_tools=False)
        self.core.add_role("ctx-ext", role="pi", title="Pi", responsibilities="Code", harness="pi", write_tools=True)

        fake_bin = self._make_fake_cli("codex", self.root / "fake_ctx.log")
        # 1. Default ULTRON_CODEX_NETWORK_ACCESS enables network_access=true; ULTRON_CODEX_NETWORK_ACCESS=0 omits it
        with mock.patch.dict(os.environ, {"ULTRON_CODEX_BIN": str(fake_bin), "ULTRON_CODEX_NETWORK_ACCESS": "0"}):
            cx_specs_off = self.core.render_spawn("ctx-ext", harness="codex")
            qa_spec_off = [s for s in cx_specs_off if s["role"] == "qa"][0]
            self.assertFalse(qa_spec_off["network_access"])
            from ultron.core.core import CodexAdapter

            qa_meta_off = CodexAdapter()._prepare_worker_config(
                self.core, qa_spec_off, self.root / "w_off", "sid-off"
            )
            self.assertFalse(qa_meta_off["network_access"])
            self.assertNotIn("sandbox_workspace_write.network_access=true", qa_meta_off["boot_cmd"])
            self.assertNotIn("sandbox_workspace_write.network_access=true", qa_meta_off["resume_cmd"])

        with mock.patch.dict(os.environ, {"ULTRON_CODEX_BIN": str(fake_bin)}):
            cx_specs = self.core.render_spawn("ctx-ext", harness="codex")
            dsh_specs = self.core.render_spawn("ctx-ext", harness="dsh")
            pi_specs = self.core.render_spawn("ctx-ext", harness="pi")

            qa_spec = [s for s in cx_specs if s["role"] == "qa"][0]
            lead_spec = [s for s in cx_specs if s["role"] == "lead"][0]
            ds_ro_spec = [s for s in dsh_specs if s["role"] == "ds"][0]
            pi_rw_spec = [s for s in pi_specs if s["role"] == "pi"][0]

            self.assertTrue(qa_spec["network_access"])
            # Read-only Codex/DSH pin cwd to ultron_root and explain Dual-Directory Read-Only Rule consistently
            self.assertEqual(Path(qa_spec["cwd"]).resolve(), self.root.resolve())
            self.assertEqual(Path(ds_ro_spec["cwd"]).resolve(), self.root.resolve())
            self.assertEqual(Path(lead_spec["cwd"]).resolve(), self.target_repo.resolve())

            for sp in (qa_spec, lead_spec, ds_ro_spec, pi_rw_spec):
                rc_text = sp["role_context"]
                self.assertNotIn("(tool: ``)", rc_text)
                self.assertIn("monitored externally by ULTRON PRIME's Safety Cron", rc_text)
                self.assertNotIn("- **Target Project Repository:** - **Target Repository", rc_text)
                self.assertIn("- **Target Project Repository:** `", rc_text)
                role_ws = str((Path(sp["role_dir"]) / "workspace").resolve())
                self.assertIn(f"- **Private Scratch Workspace:** `{role_ws}`", rc_text)
                self.assertIn("\n  - **Project Guidelines Detected:**", rc_text)
                self.assertIn("AGENTS.md", rc_text)

            # Read-only Codex & DSH report ultron_root as Shell Commands Start In + Dual-Directory Read-Only Rule
            self.assertIn(f"- **Shell Commands Start In:** `{self.root.resolve()}`", qa_spec["role_context"])
            self.assertIn("Dual-Directory Read-Only Rule", qa_spec["role_context"])
            self.assertIn(f"- **Shell Commands Start In:** `{self.root.resolve()}`", ds_ro_spec["role_context"])
            self.assertIn("Dual-Directory Read-Only Rule", ds_ro_spec["role_context"])
            # Codex read-only notice deduplicates identical write/edit tool names
            self.assertIn("Do NOT call `apply_patch` on repository source code.", qa_spec["role_context"])
            self.assertNotIn("`apply_patch` or `apply_patch`", qa_spec["role_context"])
            # Read-write roles still start in target_repo
            self.assertIn(f"- **Shell Commands Start In:** `{self.target_repo.resolve()}`", lead_spec["role_context"])
            self.assertIn(f"- **Shell Commands Start In:** `{self.target_repo.resolve()}`", pi_rw_spec["role_context"])

            # Local HQ repo renders cleanly without duplicate Target Repository bullet
            self.core.create_team(slug="ctx-hq", name="HQ", mission="Local", harness="codex")
            hq_spec = self.core.render_spawn("ctx-hq", harness="codex")[0]
            self.assertIn(
                f"- **Target Project Repository:** Local ULTRON Repository (`{self.root.resolve()}`",
                hq_spec["role_context"],
            )
            self.assertNotIn("- **Target Project Repository:** - **Target Repository", hq_spec["role_context"])

    def test_mixed_team_combining_pi_dsh_and_codex(self) -> None:
        pi_log = self.root / "mix_pi.log"
        dsh_log = self.root / "mix_dsh.log"
        cdx_log = self.root / "mix_cdx.log"
        fake_pi = self._make_fake_cli("pi", pi_log, emit_json='{"type":"agent_end"}')
        fake_dsh = self._make_fake_cli("dsh", dsh_log, emit_json='{"sessionId":"dsh-mix-1"}')
        fake_cdx = self._make_fake_cli("codex", cdx_log, emit_json='{"type":"thread.started","thread_id":"cdx-mix-1"}')
        env = {
            "ULTRON_PI_BIN": str(fake_pi),
            "ULTRON_DSH_BIN": str(fake_dsh),
            "ULTRON_CODEX_BIN": str(fake_cdx),
        }
        with mock.patch.dict(os.environ, env):
            self.core.register_prime("prime-1", harness="antigravity")
            self.core.create_team(
                slug="tri-new",
                blueprint="coding-light",
                mission="Mixed Pi + DSH + Codex team",
                default_model="inherit",
                harness="pi",
            )
            self.core.set_team_harness("tri-new", "codex", role="lead")
            self.core.set_team_harness("tri-new", "dsh", role="dev")

            spawned = self.core.spawn_team("tri-new")
            self.assertEqual(spawned["harness"], "mixed")
            self.assertEqual(spawned["harnesses"], ["codex", "dsh", "pi"])
            self._wait_for_log_count(cdx_log, 1)
            self._wait_for_log_count(dsh_log, 1)
            self._wait_for_log_count(pi_log, 2)

            live = self.core.probe_liveness("tri-new")
            self.assertEqual(live["harnesses"], ["codex", "dsh", "pi"])
            self.assertTrue(all(r["state"] == "alive" for r in live["agents"].values()))

            stopped = self.core.stop_team("tri-new")
            self.assertEqual(stopped["harness"], "mixed")
            self.assertEqual(stopped["status"], "disabled")

    def _wait_for_meta(self, meta_path: Path, predicate, timeout: float = 8.0) -> dict:
        import time

        deadline = time.monotonic() + timeout
        last_meta = {}
        while time.monotonic() < deadline:
            if meta_path.is_file():
                try:
                    last_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if predicate(last_meta):
                        return last_meta
                except (OSError, ValueError):
                    pass
            time.sleep(0.05)
        self.fail(f"Timed out waiting for meta predicate on {meta_path}; last={last_meta}")

    def test_liveness_surfaces_nonzero_exit_code_and_explain(self) -> None:
        fail_cli = self.root / "fake_pi_fail.py"
        fail_cli.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "print('FATAL: upstream model quota exceeded', flush=True)\n"
            "sys.exit(42)\n",
            encoding="utf-8",
        )
        fail_cli.chmod(0o755)

        with mock.patch.dict(os.environ, {"ULTRON_PI_BIN": str(fail_cli)}):
            self.core.register_prime("prime-1", harness="antigravity")
            self.core.create_team(
                slug="err-pod",
                name="Error Pod",
                mission="Verify non-zero exit code surfacing",
                default_model="inherit",
                harness="pi",
            )
            spawned = self.core.spawn_team("err-pod", mission_brief="Trigger failure")
            lead_sid = spawned["sessions"][0]["session_id"]
            meta_path = self.core.runtime_dir / "turn_workers" / lead_sid / "meta.json"

            # Wait until drain_turn_worker persists last_exit_code=42 and last_finished_at
            meta = self._wait_for_meta(
                meta_path,
                lambda m: m.get("last_exit_code") == 42 and bool(m.get("last_finished_at")),
            )
            self.assertEqual(meta["last_exit_code"], 42)
            self.assertTrue(meta["last_finished_at"])

            # Wait briefly for worker.pid to be cleaned up so role is idle (not working)
            pid_path = self.core.runtime_dir / "turn_workers" / lead_sid / "worker.pid"
            import time

            deadline = time.monotonic() + 5.0
            while pid_path.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)

            # probe_liveness without explain returns errored state and diagnostic detail
            live = self.core.probe_liveness("err-pod")
            lead_res = live["agents"]["err-pod/lead"]
            self.assertEqual(lead_res["state"], "errored")
            self.assertIn("last_exit_code=42", lead_res["detail"])
            self.assertIn("queued=0", lead_res["detail"])
            self.assertIn(f"last_finished_at={meta['last_finished_at']}", lead_res["detail"])
            self.assertNotIn("explain", lead_res)

            # CLI liveness returns exit code 1 when any role is errored
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = ultron_main(["--root", str(self.root), "liveness", "err-pod"])
            self.assertEqual(rc, 1)
            self.assertIn("errored", buf.getvalue())
            self.assertIn("last_exit_code=42", buf.getvalue())

            # CLI liveness --explain prints human diagnostics + trailing turns.log lines
            buf_exp = io.StringIO()
            with redirect_stdout(buf_exp):
                rc_exp = ultron_main(["--root", str(self.root), "liveness", "err-pod", "--explain"])
            self.assertEqual(rc_exp, 1)
            exp_out = buf_exp.getvalue()
            self.assertIn("harness=pi", exp_out)
            self.assertIn(f"session_id={lead_sid}", exp_out)
            self.assertIn("queue_depth=0", exp_out)
            self.assertIn("last_exit_code=42", exp_out)
            self.assertIn("FATAL: upstream model quota exceeded", exp_out)

            # CLI liveness --explain --json emits valid JSON with per-agent explain dict
            buf_json = io.StringIO()
            with redirect_stdout(buf_json):
                rc_json = ultron_main(["--root", str(self.root), "--json", "liveness", "err-pod", "--explain"])
            self.assertEqual(rc_json, 1)
            payload = json.loads(buf_json.getvalue())
            ex = payload["agents"]["err-pod/lead"]["explain"]
            self.assertEqual(ex["harness"], "pi")
            self.assertEqual(ex["session_id"], lead_sid)
            self.assertEqual(ex["state"], "errored")
            self.assertEqual(ex["last_exit_code"], 42)
            self.assertEqual(ex["last_finished_at"], meta["last_finished_at"])
            self.assertEqual(ex["queue_depth"], 0)
            self.assertFalse(ex["working"])
            self.assertTrue(any("FATAL: upstream model quota exceeded" in ln for ln in ex["log_tail"]))

            self.core.stop_team("err-pod")

    def test_liveness_corrupt_meta_working_queue_depth_and_missing_ext_id(self) -> None:
        from ultron.core.core import _read_turns_log_tail, drain_turn_worker

        log_path = self.root / "ok_pi.log"
        fake_pi = self._make_fake_cli("pi_ok", log_path, emit_json='{"type":"agent_end"}')
        with mock.patch.dict(os.environ, {"ULTRON_PI_BIN": str(fake_pi)}):
            self.core.register_prime("prime-1", harness="antigravity")
            self.core.create_team(
                slug="diag-pod",
                name="Diag Pod",
                mission="Verify probe edge cases",
                default_model="inherit",
                harness="pi",
            )
            spawned = self.core.spawn_team("diag-pod", mission_brief="Boot")
            self._wait_for_log_count(log_path, 1)
            lead_sid = spawned["sessions"][0]["session_id"]
            worker_dir = self.core.runtime_dir / "turn_workers" / lead_sid
            meta_path = worker_dir / "meta.json"
            queue_dir = worker_dir / "queue"
            pid_path = worker_dir / "worker.pid"

            # Wait for worker to finish boot cleanly
            self._wait_for_meta(meta_path, lambda m: m.get("last_exit_code") == 0 and bool(m.get("last_finished_at")))
            import time

            deadline = time.monotonic() + 5.0
            while pid_path.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)

            # 1) Idle with last_exit_code=0 and 1 queued item -> alive with queued=1
            (queue_dir / "0001_pending.json").write_text('{"prompt": "later"}', encoding="utf-8")
            live_q = self.core.probe_liveness("diag-pod")
            self.assertEqual(live_q["agents"]["diag-pod/lead"]["state"], "alive")
            self.assertIn("idle (turn-based), queued=1", live_q["agents"]["diag-pod/lead"]["detail"])

            # 2) Working (live PID) overrides non-zero last_exit_code -> alive with working (queued=1)
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["last_exit_code"] = 7
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            pid_path.write_text(str(os.getpid()), encoding="utf-8")
            live_w = self.core.probe_liveness("diag-pod")
            self.assertEqual(live_w["agents"]["diag-pod/lead"]["state"], "alive")
            self.assertEqual(live_w["agents"]["diag-pod/lead"]["detail"], "working (queued=1)")

            # 2b) Active turn item still in queue/ is excluded from pending count while working
            meta["active_turn_item"] = "0001_pending.json"
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            live_active_only = self.core.probe_liveness("diag-pod")
            self.assertEqual(live_active_only["agents"]["diag-pod/lead"]["detail"], "working")

            (queue_dir / "0002_waiting.json").write_text('{"prompt": "queued behind active"}', encoding="utf-8")
            live_active_plus_one = self.core.probe_liveness("diag-pod")
            self.assertEqual(live_active_plus_one["agents"]["diag-pod/lead"]["detail"], "working (queued=1)")

            meta["active_turn_item"] = None
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            pid_path.unlink(missing_ok=True)
            (queue_dir / "0001_pending.json").unlink(missing_ok=True)
            (queue_dir / "0002_waiting.json").unlink(missing_ok=True)

            # 3) Missing external session ID on resume persists last_exit_code=1 & last_finished_at
            meta["boot_done"] = True
            meta["needs_external_session_id"] = True
            meta["external_session_id"] = ""
            meta["last_exit_code"] = 0
            meta["last_finished_at"] = None
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            (queue_dir / "0002_resume.json").write_text('{"prompt": "resume without ext id"}', encoding="utf-8")
            self.assertEqual(drain_turn_worker(worker_dir), 0)
            after_missing = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(after_missing["last_exit_code"], 1)
            self.assertTrue(after_missing["last_finished_at"])
            live_ext = self.core.probe_liveness("diag-pod", explain=True)
            self.assertEqual(live_ext["agents"]["diag-pod/lead"]["state"], "errored")
            self.assertTrue(
                any("no external session ID captured" in ln for ln in live_ext["agents"]["diag-pod/lead"]["explain"]["log_tail"])
            )

            # 4) Corrupt meta.json -> state="errored" with corrupt meta.json detail
            meta_path.write_text("{not valid json", encoding="utf-8")
            live_corrupt = self.core.probe_liveness("diag-pod")
            self.assertEqual(live_corrupt["agents"]["diag-pod/lead"]["state"], "errored")
            self.assertIn("corrupt meta.json", live_corrupt["agents"]["diag-pod/lead"]["detail"])

            # 5) _read_turns_log_tail handles large logs boundedly
            big_log = worker_dir / "turns.log"
            big_log.write_text(("x" * 200 + "\n") * 120 + "\nline-a\n\nline-b\n", encoding="utf-8")
            tail = _read_turns_log_tail(worker_dir, max_lines=3, max_chars=50)
            self.assertEqual(tail, ["line-a", "line-b"])

            self.core.stop_team("diag-pod")


class TestWorktreeIsolation(unittest.TestCase):
    """End-to-end real Git worktree isolation tests for workspace_mode='branch' (AC-1..AC-11)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = (Path(self.tmp.name) / "ultron_hq").resolve()
        (self.root / "ultron" / "core" / "threads").mkdir(parents=True, exist_ok=True)
        (self.root / "ultron" / "hive").mkdir(parents=True, exist_ok=True)
        shutil.copytree(REPO_ROOT / "ultron" / "core" / "templates", self.root / "ultron" / "core" / "templates")
        shutil.copy2(REPO_ROOT / "ultron" / "core" / ".gitignore", self.root / "ultron" / "core" / ".gitignore")
        shutil.copy2(
            REPO_ROOT / "ultron" / "core" / "threads" / ".gitattributes",
            self.root / "ultron" / "core" / "threads" / ".gitattributes",
        )
        self.core = UltronCore(self.root)
        self.core.register_prime("prime-uuid", harness="antigravity")

        self.fake_agentapi = self.root / "fake_agentapi"
        self.fake_agentapi.write_text(FAKE_AGENTAPI, encoding="utf-8")
        self.fake_agentapi.chmod(0o755)
        self.agy_log = self.root / "agy_calls.jsonl"

        self.fake_claude = self.root / "fake_claude"
        self.fake_claude.write_text(FAKE_CLAUDE, encoding="utf-8")
        self.fake_claude.chmod(0o755)
        self.claude_log = self.root / "claude_calls.jsonl"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _git(self, cwd: Path, *args: str) -> subprocess.CompletedProcess:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        if res.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed in {cwd}: {res.stderr or res.stdout}")
        return res

    def _init_git_repo(self, path: Path, commit: bool = True, subdirs: Optional[List[str]] = None) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        self._git(path, "init")
        self._git(path, "config", "user.name", "ULTRON Test")
        self._git(path, "config", "user.email", "test@ultron.local")
        if commit:
            (path / "shared.txt").write_text("base-content\n", encoding="utf-8")
            for sd in subdirs or []:
                d = path / sd
                d.mkdir(parents=True, exist_ok=True)
                (d / "README.md").write_text(f"# {sd}\n", encoding="utf-8")
            self._git(path, "add", ".")
            self._git(path, "commit", "-m", "initial commit")
        return path

    def _agy_env(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        env = {
            "ULTRON_AGENTAPI_BIN": str(self.fake_agentapi),
            "FAKE_AGENTAPI_LOG": str(self.agy_log),
            "ANTIGRAVITY_LS_ADDRESS": "localhost:9999",
            "ANTIGRAVITY_CSRF_TOKEN": "test-csrf",
        }
        if extra:
            env.update(extra)
        return env

    def _claude_env(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        env = {
            "ULTRON_CLAUDE_BIN": str(self.fake_claude),
            "FAKE_CLAUDE_LOG": str(self.claude_log),
        }
        if extra:
            env.update(extra)
        return env

    def test_ac1_ac2_ac3_ac4_provisioning_readonly_parallel_teams_and_verify(self) -> None:
        ext_repo = self._init_git_repo(Path(self.tmp.name) / "ext_repo")
        for t_slug, t_name in (("team-a", "Team A"), ("team-b", "Team B")):
            self.core.create_team(
                slug=t_slug,
                name=t_name,
                mission=f"Isolated team work for {t_slug}",
                workspace_mode="branch",
                harness="antigravity",
                target_repo=str(ext_repo),
            )
            self.core.add_role(t_slug, "dev", "Dev", "Implement feature", write_tools=True)
            self.core.add_role(t_slug, "reviewer", "Reviewer", "Audit read-only", write_tools=False)

        with mock.patch.dict(os.environ, self._agy_env()):
            spawned_a = self.core.spawn_team("team-a")
            spawned_b = self.core.spawn_team("team-b")

        self.assertEqual(spawned_a["status"], "active")
        self.assertEqual(spawned_b["status"], "active")
        wt_a = (self.root / "ultron" / "core" / ".runtime" / "worktrees" / "team-a").resolve()
        wt_b = (self.root / "ultron" / "core" / ".runtime" / "worktrees" / "team-b").resolve()

        # AC-1: One isolated Git worktree per team on ultron/<team>
        self.assertTrue(wt_a.is_dir())
        self.assertTrue(wt_b.is_dir())
        self.assertEqual(self._git(wt_a, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "ultron/team-a")
        self.assertEqual(self._git(wt_b, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "ultron/team-b")
        # No per-role subdirectories or per-role branches
        self.assertFalse((wt_a / "lead").exists())
        self.assertFalse((wt_a / "dev").exists())
        self.assertEqual(self._git(ext_repo, "branch", "--list", "ultron/team-a/*").stdout.strip(), "")

        # AC-2 & AC-4: ALL roles in the team (including read-only reviewer) share the team worktree
        sessions = json.loads((self.root / "ultron" / "core" / ".runtime" / "sessions.json").read_text(encoding="utf-8"))
        for r_slug in ("lead", "dev", "reviewer"):
            entry = sessions["agents"][f"team-a/{r_slug}"]
            self.assertEqual(entry["worktree_path"], str(wt_a))
            self.assertEqual(entry["worktree_branch"], "ultron/team-a")
            self.assertEqual(entry["worktree_repo"], str(ext_repo.resolve()))

        # Read-only reviewer context points to team-a worktree with read-only auditing notice
        rev_ctx = (self.root / "ultron" / "hive" / "team-a" / "roles" / "reviewer" / ROLE_CONTEXT_FILENAME).read_text(encoding="utf-8")
        self.assertIn(str(wt_a), rev_ctx)
        self.assertIn("ultron/team-a", rev_ctx)
        self.assertIn("Auditing the team's isolated Git worktree", rev_ctx)
        self.assertNotIn("All file edits, builds, tests, and commits belong in this worktree", rev_ctx)

        self.assertEqual(spawned_a["worktree_path"], str(wt_a))
        self.assertEqual(spawned_a["worktree_branch"], "ultron/team-a")
        sess_by_aid = {s["agent_id"]: s for s in spawned_a["sessions"]}
        for r_slug in ("lead", "dev", "reviewer"):
            self.assertEqual(sess_by_aid[f"team-a/{r_slug}"]["worktree_path"], str(wt_a))
            self.assertEqual(sess_by_aid[f"team-a/{r_slug}"]["worktree_branch"], "ultron/team-a")
        self.core.verify()

        # AC-3: Parallel isolated writes + commits from team-a and team-b to the exact same filename
        (wt_a / "shared.txt").write_text("from-team-a\n", encoding="utf-8")
        (wt_b / "shared.txt").write_text("from-team-b\n", encoding="utf-8")
        self._git(wt_a, "add", "shared.txt")
        self._git(wt_a, "commit", "-m", "team-a edit")
        self._git(wt_b, "add", "shared.txt")
        self._git(wt_b, "commit", "-m", "team-b edit")

        self.assertEqual((wt_a / "shared.txt").read_text(encoding="utf-8"), "from-team-a\n")
        self.assertEqual((wt_b / "shared.txt").read_text(encoding="utf-8"), "from-team-b\n")
        self.assertEqual((ext_repo / "shared.txt").read_text(encoding="utf-8"), "base-content\n")

        with mock.patch.dict(os.environ, self._agy_env()):
            stopped_a = self.core.stop_team("team-a")
        self.assertEqual(len(stopped_a["removed_worktrees"]), 1)
        self.assertEqual(stopped_a["removed_worktrees"][0]["team_slug"], "team-a")
        self.assertEqual(stopped_a["preserved_dirty_worktrees"], [])
        self.assertEqual(stopped_a["worktree_errors"], {})
        self.assertFalse(wt_a.exists())
        # Sibling team-b worktree remains intact!
        self.assertTrue(wt_b.is_dir())
        with mock.patch.dict(os.environ, self._agy_env()):
            stopped_b = self.core.stop_team("team-b")
        self.assertEqual(len(stopped_b["removed_worktrees"]), 1)
        self.assertFalse(wt_b.exists())

    def test_ac5_all_six_harnesses_local_hq_and_monorepo_subpath(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        # 1) External monorepo subpath for claude-code, opencode, pi, dsh, codex (rw + ro), antigravity
        mono_repo = self._init_git_repo(Path(self.tmp.name) / "mono", subdirs=["packages/app"])
        subpath_dir = mono_repo / "packages" / "app"

        # Fake queued-turn CLIs (exit 0 immediately)
        fake_cli = self.root / "fake_qt_cli"
        fake_cli.write_text("#!/usr/bin/env python3\nimport sys\nprint('{\"type\":\"thread.started\",\"thread_id\":\"t1\",\"sessionId\":\"s1\"}')\n", encoding="utf-8")
        fake_cli.chmod(0o755)

        # Minimal fake OpenCode server recording POST /session?directory=...
        oc_dirs: List[str] = []

        class _FakeOC(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if self.path.startswith("/global/health"):
                    self.wfile.write(b'{"healthy": true}')
                else:
                    self.wfile.write(b"{}")

            def do_POST(self) -> None:
                from urllib.parse import parse_qs, urlparse
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                if parsed.path == "/session":
                    qs = parse_qs(parsed.query)
                    oc_dirs.extend(qs.get("directory", []))
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"id": f"ses_{len(oc_dirs)}"}).encode("utf-8"))
                else:
                    self.send_response(204)
                    self.end_headers()

            def do_DELETE(self) -> None:
                self.send_response(200)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOC)
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()
        try:
            self.core.create_team(
                slug="six-h",
                name="Six Harness Branch",
                mission="Verify all 6 harnesses",
                workspace_mode="branch",
                harness="antigravity",
                target_repo=str(subpath_dir),
            )
            self.core.add_role("six-h", "cc", "CC", "Claude role", harness="claude-code")
            self.core.add_role("six-h", "oc", "OC", "OpenCode role", harness="opencode", model="ollama/qwen3:8b")
            self.core.add_role("six-h", "pi", "Pi", "Pi role", harness="pi", model="inherit")
            self.core.add_role("six-h", "ds", "Dsh", "Dsh role", harness="dsh", model="inherit")
            self.core.add_role("six-h", "cx", "Codex", "Codex role", harness="codex", model="inherit")
            self.core.add_role("six-h", "qa", "QA", "Read-only Codex QA", harness="codex", model="inherit", write_tools=False)

            env = {
                **self._agy_env(),
                **self._claude_env(),
                "ULTRON_OPENCODE_URL": f"http://127.0.0.1:{srv.server_address[1]}",
                "ULTRON_PI_BIN": str(fake_cli),
                "ULTRON_DSH_BIN": str(fake_cli),
                "ULTRON_CODEX_BIN": str(fake_cli),
            }
            with mock.patch.dict(os.environ, env):
                res = self.core.spawn_team("six-h")
                self.assertEqual(res["harness"], "mixed")

                wt_team = (self.root / "ultron" / "core" / ".runtime" / "worktrees" / "six-h").resolve()
                eff_subpath = str(wt_team / "packages" / "app")
                git_common_dir = str((mono_repo / ".git").resolve())

                # Antigravity role_context & initial prompt
                agy_ctx = (self.root / "ultron" / "hive" / "six-h" / "roles" / "lead" / ROLE_CONTEXT_FILENAME).read_text(encoding="utf-8")
                self.assertIn(eff_subpath, agy_ctx)
                self.assertIn("ultron/six-h", agy_ctx)

                # Claude Code --add-dir and cwd == role_dir
                cc_calls = [json.loads(ln) for ln in self.claude_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
                bg_calls = [c for c in cc_calls if c["args"] and c["args"][0] == "--bg"]
                self.assertEqual(len(bg_calls), 1)
                self.assertIn(f"--add-dir={eff_subpath}", bg_calls[0]["args"])
                self.assertEqual(bg_calls[0]["cwd"], str((self.root / "ultron" / "hive" / "six-h" / "roles" / "cc").resolve()))

                # OpenCode directory query param
                self.assertEqual(oc_dirs, [eff_subpath])

                # Pi, Dsh, Codex meta.json cwd + add_dirs (including git_common_dir for external repo)
                sessions = json.loads((self.root / "ultron" / "core" / ".runtime" / "sessions.json").read_text(encoding="utf-8"))
                tw_dir = self.root / "ultron" / "core" / ".runtime" / "turn_workers"

                pi_meta = json.loads((tw_dir / sessions["agents"]["six-h/pi"]["session_id"] / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(pi_meta["cwd"], eff_subpath)

                dsh_meta = json.loads((tw_dir / sessions["agents"]["six-h/ds"]["session_id"] / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(dsh_meta["cwd"], eff_subpath)
                self.assertIn(str(self.root.resolve()), dsh_meta["boot_cmd"])
                self.assertIn(git_common_dir, dsh_meta["boot_cmd"])

                cx_meta = json.loads((tw_dir / sessions["agents"]["six-h/cx"]["session_id"] / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(cx_meta["cwd"], eff_subpath)
                self.assertIn("-C", cx_meta["boot_cmd"])
                self.assertIn(str(self.root.resolve()), cx_meta["boot_cmd"])
                self.assertIn(git_common_dir, cx_meta["boot_cmd"])

                # Read-only Codex QA: role_context points to team worktree, but write sandbox stays pinned to ultron_root
                qa_meta = json.loads((tw_dir / sessions["agents"]["six-h/qa"]["session_id"] / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(qa_meta["cwd"], str(self.root.resolve()))
                self.assertNotIn(git_common_dir, qa_meta["boot_cmd"])
                qa_ctx = (self.root / "ultron" / "hive" / "six-h" / "roles" / "qa" / ROLE_CONTEXT_FILENAME).read_text(encoding="utf-8")
                self.assertIn(eff_subpath, qa_ctx)
                self.assertIn("Auditing the team's isolated Git worktree", qa_ctx)

                self.core.stop_team("six-h")
        finally:
            srv.shutdown()
            srv.server_close()

        # 2) Local ULTRON HQ (target_repo="") when self.root itself is a Git repo
        self._init_git_repo(self.root, commit=True)
        self.core.create_team(
            slug="hq-br",
            name="Local HQ Branch",
            mission="Target local ULTRON HQ",
            workspace_mode="branch",
            harness="dsh",
        )
        with mock.patch.dict(os.environ, {"ULTRON_DSH_BIN": str(fake_cli)}):
            res_hq = self.core.spawn_team("hq-br")
            self.assertEqual(res_hq["status"], "active")
            wt_hq = (self.root / "ultron" / "core" / ".runtime" / "worktrees" / "hq-br").resolve()
            self.assertTrue(wt_hq.is_dir())
            hq_ctx = (self.root / "ultron" / "hive" / "hq-br" / "roles" / "lead" / ROLE_CONTEXT_FILENAME).read_text(encoding="utf-8")
            self.assertIn(str(wt_hq), hq_ctx)
            self.assertIn("ultron/hq-br", hq_ctx)
            # For local HQ, worktree_repo == ultron_root so .git is not separately added
            sid_hq = res_hq["sessions"][0]["session_id"]
            hq_meta = json.loads((self.root / "ultron" / "core" / ".runtime" / "turn_workers" / sid_hq / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(hq_meta["cwd"], str(wt_hq))
            self.assertNotIn(str((self.root / ".git").resolve()), hq_meta["boot_cmd"])
            self.core.stop_team("hq-br")

    def test_ac6_preflight_fail_loud_non_git_and_unborn_head(self) -> None:
        non_git = Path(self.tmp.name) / "plain_dir"
        non_git.mkdir(parents=True, exist_ok=True)
        self.core.create_team(
            slug="no-git", name="No Git", mission="m",
            workspace_mode="branch", harness="antigravity", target_repo=str(non_git),
        )
        with mock.patch.dict(os.environ, self._agy_env()):
            with self.assertRaisesRegex(ValueError, "not inside a Git repository"):
                self.core.spawn_team("no-git")
        self.assertEqual(self.core.get_team("no-git")["status"], "disabled")
        self.assertFalse((self.root / "ultron" / "core" / ".runtime" / "worktrees" / "no-git").exists())

        unborn = self._init_git_repo(Path(self.tmp.name) / "unborn_repo", commit=False)
        self.core.create_team(
            slug="unborn", name="Unborn", mission="m",
            workspace_mode="branch", harness="antigravity", target_repo=str(unborn),
        )
        with mock.patch.dict(os.environ, self._agy_env()):
            with self.assertRaisesRegex(ValueError, "unborn HEAD"):
                self.core.spawn_team("unborn")
        self.assertEqual(self.core.get_team("unborn")["status"], "disabled")
        self.assertFalse((self.root / "ultron" / "core" / ".runtime" / "worktrees" / "unborn").exists())

    def test_ac7_collision_guard_and_branch_reuse(self) -> None:
        ext_repo = self._init_git_repo(Path(self.tmp.name) / "reuse_repo")
        self.core.create_team(
            slug="reuse-pod", name="Reuse Pod", mission="m",
            workspace_mode="branch", harness="antigravity", target_repo=str(ext_repo),
        )
        wt_team = (self.root / "ultron" / "core" / ".runtime" / "worktrees" / "reuse-pod").resolve()

        # First spawn + commit + clean teardown -> branch preserved
        with mock.patch.dict(os.environ, self._agy_env()):
            self.core.spawn_team("reuse-pod")
            (wt_team / "work.txt").write_text("prior-commit\n", encoding="utf-8")
            self._git(wt_team, "add", "work.txt")
            self._git(wt_team, "commit", "-m", "save progress")
            self.core.stop_team("reuse-pod")
        self.assertFalse(wt_team.exists())

        # Re-spawn re-attaches to existing branch without losing prior commit
        with mock.patch.dict(os.environ, self._agy_env()):
            self.core.spawn_team("reuse-pod")
            self.assertTrue((wt_team / "work.txt").is_file())
            self.assertEqual((wt_team / "work.txt").read_text(encoding="utf-8"), "prior-commit\n")
            # Leave dirty file -> stop preserves it
            (wt_team / "dirty.txt").write_text("keep-me\n", encoding="utf-8")
            stopped_dirty = self.core.stop_team("reuse-pod")
            self.assertEqual(len(stopped_dirty["preserved_dirty_worktrees"]), 1)

            # Collision guard 1: existing worktree_path on disk
            with self.assertRaisesRegex(ValueError, "already exists on disk"):
                self.core.spawn_team("reuse-pod")
            self.assertEqual((wt_team / "dirty.txt").read_text(encoding="utf-8"), "keep-me\n")

        # Clean up dirty worktree manually, then check out the branch elsewhere -> Collision guard 2
        self._git(ext_repo, "worktree", "remove", "--force", str(wt_team))
        other_wt = Path(self.tmp.name) / "elsewhere_wt"
        self._git(ext_repo, "worktree", "add", str(other_wt), "ultron/reuse-pod")
        with mock.patch.dict(os.environ, self._agy_env()):
            with self.assertRaisesRegex(ValueError, "already checked out"):
                self.core.spawn_team("reuse-pod")

    def test_ac8_atomic_rollback_single_and_mixed_harness(self) -> None:
        ext_repo = self._init_git_repo(Path(self.tmp.name) / "rb_repo")
        # Pre-create branch for rb-single so we verify pre-existing branches are preserved on rollback
        self._git(ext_repo, "branch", "ultron/rb-single")

        self.core.create_team(
            slug="rb-single", name="Rollback Single", mission="m",
            workspace_mode="branch", harness="antigravity", target_repo=str(ext_repo),
        )
        self.core.add_role("rb-single", "dev", "Dev", "Code")

        with mock.patch.dict(os.environ, self._agy_env({"FAKE_AGENTAPI_FAIL_NEW": "1"})):
            with self.assertRaisesRegex(RuntimeError, "agentapi new-conversation failed"):
                self.core.spawn_team("rb-single")

        self.assertEqual(self.core.get_team("rb-single")["status"], "disabled")
        self.assertFalse((self.root / "ultron" / "core" / ".runtime" / "worktrees" / "rb-single").exists())
        wt_list = self._git(ext_repo, "worktree", "list", "--porcelain").stdout
        self.assertNotIn("rb-single", wt_list)
        # Pre-existing branch ultron/rb-single was preserved!
        branches = self._git(ext_repo, "branch", "--list", "ultron/rb-single").stdout
        self.assertIn("ultron/rb-single", branches)

        # Mixed-harness rollback: claude-code lead succeeds, antigravity dev fails -> newly created branch deleted
        self.core.create_team(
            slug="rb-mixed", name="Rollback Mixed", mission="m",
            workspace_mode="branch", harness="claude-code", target_repo=str(ext_repo),
        )
        self.core.add_role("rb-mixed", "dev", "Dev", "Code", harness="antigravity")
        env_mixed = {
            **self._claude_env(),
            **self._agy_env({"FAKE_AGENTAPI_FAIL_NEW": "1"}),
        }
        with mock.patch.dict(os.environ, env_mixed):
            with self.assertRaisesRegex(RuntimeError, "Launching mixed-harness team 'rb-mixed' failed"):
                self.core.spawn_team("rb-mixed")
        self.assertEqual(self.core.get_team("rb-mixed")["status"], "disabled")
        self.assertFalse((self.root / "ultron" / "core" / ".runtime" / "worktrees" / "rb-mixed").exists())
        self.assertEqual(self._git(ext_repo, "branch", "--list", "ultron/rb-mixed").stdout.strip(), "")

    def test_ac9_ac10_cascade_clean_teardown_dirty_preservation_and_force_cli(self) -> None:
        ext_repo = self._init_git_repo(Path(self.tmp.name) / "td_repo")
        self.core.create_team(
            slug="parent-wt", name="Parent WT", mission="m",
            workspace_mode="branch", harness="antigravity", target_repo=str(ext_repo),
        )
        self.core.create_team(
            slug="child-wt", name="Child WT", mission="m", parent_team="parent-wt",
            workspace_mode="branch", harness="antigravity", target_repo=str(ext_repo),
        )

        # AC-9: Clean cascade teardown removes both team worktrees and keeps branches + commits
        with mock.patch.dict(os.environ, self._agy_env()):
            self.core.spawn_team("parent-wt")
            self.core.spawn_team("child-wt")
            p_wt = (self.root / "ultron" / "core" / ".runtime" / "worktrees" / "parent-wt").resolve()
            c_wt = (self.root / "ultron" / "core" / ".runtime" / "worktrees" / "child-wt").resolve()
            (p_wt / "p.txt").write_text("p-commit\n", encoding="utf-8")
            self._git(p_wt, "add", "p.txt")
            self._git(p_wt, "commit", "-m", "parent commit")
            (c_wt / "c.txt").write_text("c-commit\n", encoding="utf-8")
            self._git(c_wt, "add", "c.txt")
            self._git(c_wt, "commit", "-m", "child commit")

            stopped = self.core.stop_team("parent-wt", cascade=True)
            self.assertEqual(stopped["status"], "disabled")
            self.assertEqual(len(stopped["removed_worktrees"]), 2)
            self.assertEqual(
                sorted(w["team_slug"] for w in stopped["removed_worktrees"]),
                ["child-wt", "parent-wt"],
            )
            self.assertEqual(stopped["preserved_dirty_worktrees"], [])
            self.assertFalse(p_wt.exists())
            self.assertFalse(c_wt.exists())
            # Branches and commits preserved
            self.assertIn("parent commit", self._git(ext_repo, "log", "-1", "--oneline", "ultron/parent-wt").stdout)
            self.assertIn("child commit", self._git(ext_repo, "log", "-1", "--oneline", "ultron/child-wt").stdout)

        # AC-10: Dirty worktree preservation (uncommitted + untracked) & CLI --force-worktree
        self.core.create_team(
            slug="dirty-pod", name="Dirty Pod", mission="m",
            workspace_mode="branch", harness="antigravity", target_repo=str(ext_repo),
        )
        self.core.add_role("dirty-pod", "dev1", "Dev 1", "Code")
        self.core.add_role("dirty-pod", "qa", "QA", "Audit", write_tools=False)
        wt_team = (self.root / "ultron" / "core" / ".runtime" / "worktrees" / "dirty-pod").resolve()

        with mock.patch.dict(os.environ, self._agy_env()):
            self.core.spawn_team("dirty-pod")
            (wt_team / "shared.txt").write_text("uncommitted-edit\n", encoding="utf-8")
            (wt_team / "untracked.txt").write_text("new-untracked\n", encoding="utf-8")

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = ultron_main(["--root", str(self.root), "stop-team", "dirty-pod"])
            self.assertEqual(rc, 0)
            self.assertEqual(out.getvalue().count("Preserved dirty worktree"), 1)
            self.assertIn("team 'dirty-pod'", out.getvalue())
            self.assertEqual((wt_team / "shared.txt").read_text(encoding="utf-8"), "uncommitted-edit\n")
            self.assertEqual((wt_team / "untracked.txt").read_text(encoding="utf-8"), "new-untracked\n")

            # sessions.json preserved worktree_* keys until removed
            sess_mid = json.loads((self.root / "ultron" / "core" / ".runtime" / "sessions.json").read_text(encoding="utf-8"))
            for r_slug in ("lead", "dev1", "qa"):
                self.assertIn("worktree_path", sess_mid["agents"][f"dirty-pod/{r_slug}"])
            self.core.verify()

            # Follow the CLI hint directly: re-run stop-team --force-worktree without manual git worktree remove
            out_r, err_r = io.StringIO(), io.StringIO()
            with redirect_stdout(out_r), redirect_stderr(err_r):
                rc_r = ultron_main(["--root", str(self.root), "stop-team", "dirty-pod", "--force-worktree", "--json"])
            self.assertEqual(rc_r, 0)
            payload_r = json.loads(out_r.getvalue())
            self.assertEqual(payload_r["preserved_dirty_worktrees"], [])
            self.assertEqual(
                [w["team_slug"] for w in payload_r["removed_worktrees"] if w.get("forced")],
                ["dirty-pod"],
            )
            self.assertFalse(wt_team.exists())
            sess_after = json.loads((self.root / "ultron" / "core" / ".runtime" / "sessions.json").read_text(encoding="utf-8"))
            for r_slug in ("lead", "dev1", "qa"):
                self.assertNotIn("worktree_path", sess_after["agents"][f"dirty-pod/{r_slug}"])

            # Single-shot --force-worktree on active dirty team still keeps branch + committed work
            self.core.spawn_team("dirty-pod")
            (wt_team / "kept.txt").write_text("committed\n", encoding="utf-8")
            self._git(wt_team, "add", "kept.txt")
            self._git(wt_team, "commit", "-m", "team committed")
            (wt_team / "scratch.txt").write_text("dirty-scratch\n", encoding="utf-8")

            out_f, err_f = io.StringIO(), io.StringIO()
            with redirect_stdout(out_f), redirect_stderr(err_f):
                rc_f = ultron_main(["--root", str(self.root), "stop-team", "dirty-pod", "--force-worktree", "--json"])
            self.assertEqual(rc_f, 0)
            payload = json.loads(out_f.getvalue())
            self.assertEqual(payload["preserved_dirty_worktrees"], [])
            self.assertEqual(len(payload["removed_worktrees"]), 1)
            self.assertTrue(payload["removed_worktrees"][0].get("forced"))
            self.assertEqual(payload["removed_worktrees"][0]["team_slug"], "dirty-pod")
            self.assertFalse(wt_team.exists())
            # Branch and its committed work still exist in Git
            self.assertIn("team committed", self._git(ext_repo, "log", "-1", "--oneline", "ultron/dirty-pod").stdout)


class StashTier1ContextHygieneTests(unittest.TestCase):
    """Comprehensive tests for Strands Stash Tier-1 context hygiene upgrades (AC-1..AC-12)."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)
        (self.root / "ultron" / "core" / "threads").mkdir(parents=True)
        (self.root / "ultron" / "hive").mkdir(parents=True)
        shutil.copytree(
            REPO_ROOT / "ultron" / "core" / "templates",
            self.root / "ultron" / "core" / "templates",
        )
        self.core = UltronCore(repo_root=self.root)
        self.core.register_prime("prime-uuid")
        self.core.create_team(slug="alpha", name="Alpha", mission="Alpha mission")
        self.core.add_role("alpha", "dev", "Dev", "Implement")
        self.core.add_role("alpha", "qa", "QA", "Verify", write_tools=False)
        self.core.create_team(slug="beta", name="Beta", mission="Beta mission")

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ultron_main(["--root", str(self.root), *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_view_tail_modes_and_negative_validation(self) -> None:
        t = self.core.create_thread(
            author="alpha/lead",
            title="Tail Test Thread",
            category="task",
            content="ROOT_CONTENT",
            visibility="team",
            team_slug="alpha",
        )
        tid = t["thread_id"]
        for i in range(1, 6):
            self.core.add_post(
                thread_id=tid,
                author="alpha/dev",
                content=f"REPLY_{i}_BODY",
            )

        # --tail 2: root + omitted banner (3 omitted) + last 2 replies
        rc, out, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--tail", "2"])
        self.assertEqual(rc, 0, err)
        self.assertIn("ROOT_CONTENT", out)
        self.assertIn("3 earlier replies omitted", out)
        self.assertNotIn("REPLY_1_BODY", out)
        self.assertNotIn("REPLY_3_BODY", out)
        self.assertIn("REPLY_4_BODY", out)
        self.assertIn("REPLY_5_BODY", out)

        # --tail 0: root + omitted banner (5 omitted)
        rc, out, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--tail", "0"])
        self.assertEqual(rc, 0, err)
        self.assertIn("ROOT_CONTENT", out)
        self.assertIn("5 earlier replies omitted", out)
        self.assertNotIn("REPLY_5_BODY", out)

        # --tail 10: all posts, no omitted banner
        rc, out, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--tail", "10"])
        self.assertEqual(rc, 0, err)
        self.assertIn("ROOT_CONTENT", out)
        self.assertIn("REPLY_1_BODY", out)
        self.assertIn("REPLY_5_BODY", out)
        self.assertNotIn("omitted", out)

        # --tail -1: fails loud with exit code 1
        rc, out, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--tail", "-1"])
        self.assertEqual(rc, 1)
        self.assertIn("[ULTRON Error]", err)
        self.assertIn("--tail must be >= 0", err)

    def test_view_summary_text_and_json_and_empty_post(self) -> None:
        long_line = "X" * 250
        t = self.core.create_thread(
            author="alpha/lead",
            title="Summary Thread",
            category="spec",
            content="\n\nFirst non-empty line\nSecond non-empty line\nThird line hidden",
            visibility="team",
            team_slug="alpha",
            tags="spec,tier1",
        )
        tid = t["thread_id"]
        # Append a blank-content post directly to JSONL to exercise empty-post resilience
        jsonl_path = self.root / "ultron" / "core" / "threads" / f"{tid}.jsonl"
        with open(jsonl_path, "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "type": "post",
                        "thread_id": tid,
                        "post_id": "p-blank001",
                        "event_id": "e-blank001",
                        "author": "alpha/dev",
                        "author_id": "",
                        "content": "   \n\n  ",
                        "created_at": "2026-12-05T09:00:01Z",
                        "parent_post_id": t["post_id"],
                        "tags": "",
                    }
                )
                + "\n"
            )
        self.core.add_post(thread_id=tid, author="alpha/qa", content=long_line, tags="qa")

        rc, out, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--summary"])
        self.assertEqual(rc, 0, err)
        self.assertIn("[tags: spec,tier1]", out)
        self.assertIn("First non-empty line | Second non-empty line...", out)
        self.assertNotIn("Third line hidden", out)
        self.assertIn("(empty)", out)
        self.assertIn("[tags: qa]", out)
        self.assertIn(("X" * 197) + "...", out)
        self.assertNotIn("X" * 201, out)

        # --summary --tail 1 composes cleanly
        rc, out_t, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--summary", "--tail", "1"])
        self.assertEqual(rc, 0, err)
        self.assertIn("1 earlier reply omitted", out_t)
        self.assertIn("[tags: qa]", out_t)
        self.assertNotIn("(empty)", out_t)

        # --summary --json emits structured summary JSON
        rc, out_j, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--summary", "--json"])
        self.assertEqual(rc, 0, err)
        data = json.loads(out_j)
        self.assertEqual(len(data["posts"]), 3)
        self.assertEqual(data["posts"][0]["tags"], "spec,tier1")
        self.assertEqual(
            data["posts"][0]["preview"],
            "First non-empty line | Second non-empty line...",
        )
        self.assertEqual(data["posts"][1]["preview"], "(empty)")
        self.assertEqual(len(data["posts"][2]["preview"]), 200)
        self.assertNotIn("content", data["posts"][0])

    def test_view_max_chars_spill_preview_and_jsonl_immutability(self) -> None:
        t = self.core.create_thread(
            author="alpha/lead",
            title="Large Spill Thread",
            category="task",
            content="ROOT_MARKER: initial requirements.",
            visibility="team",
            team_slug="alpha",
        )
        tid = t["thread_id"]
        for i in range(1, 15):
            self.core.add_post(
                thread_id=tid,
                author="alpha/dev",
                content=f"REPLY_{i:02d}_MARKER: " + ("payload " * 80),
            )

        jsonl_path = self.root / "ultron" / "core" / "threads" / f"{tid}.jsonl"
        before_bytes = jsonl_path.read_bytes()

        max_chars = 2500
        rc, out, err = self._run_cli(
            ["view", tid, "--as", "alpha/dev", "--max-chars", str(max_chars)]
        )
        self.assertEqual(rc, 0, err)
        # Strict budget invariant (excluding trailing newline from print)
        preview_text = out.rstrip("\n")
        self.assertLessEqual(len(preview_text), max_chars)
        self.assertIn("ROOT_MARKER", preview_text)
        self.assertIn("REPLY_14_MARKER", preview_text)
        self.assertIn("Output truncated", preview_text)
        self.assertIn("Full thread saved to:", preview_text)
        self.assertIn("grep -n", preview_text)
        self.assertIn("sed -n", preview_text)
        self.assertIn("--full", preview_text)

        spill_path = self.core.runtime_dir / "cache" / f"view_{tid}.md"
        self.assertTrue(spill_path.is_file())
        spill_content = spill_path.read_text(encoding="utf-8")
        self.assertIn("ROOT_MARKER", spill_content)
        for i in range(1, 15):
            self.assertIn(f"REPLY_{i:02d}_MARKER", spill_content)

        # JSONL source file is byte-for-byte untouched
        self.assertEqual(jsonl_path.read_bytes(), before_bytes)

        # Pathologically tiny --max-chars still emits spill path and --full hint
        rc, tiny_out, err = self._run_cli(
            ["view", tid, "--as", "alpha/dev", "--max-chars", "50"]
        )
        self.assertEqual(rc, 0, err)
        self.assertIn(str(spill_path), tiny_out)
        self.assertIn("--full", tiny_out)

        # Negative --max-chars fails loud
        rc, _, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--max-chars", "-5"])
        self.assertEqual(rc, 1)
        self.assertIn("[ULTRON Error]", err)
        self.assertIn("--max-chars must be >= 0", err)

    def test_view_full_and_max_chars_zero_no_spill(self) -> None:
        t = self.core.create_thread(
            author="alpha/lead",
            title="No Spill Thread",
            category="task",
            content="A" * 25000,
            visibility="team",
            team_slug="alpha",
        )
        tid = t["thread_id"]
        spill_path = self.core.runtime_dir / "cache" / f"view_{tid}.md"

        rc, out_full, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--full"])
        self.assertEqual(rc, 0, err)
        self.assertIn("A" * 25000, out_full)
        self.assertFalse(spill_path.exists())

        rc, out_zero, err = self._run_cli(["view", tid, "--as", "alpha/dev", "--max-chars", "0"])
        self.assertEqual(rc, 0, err)
        self.assertIn("A" * 25000, out_zero)
        self.assertFalse(spill_path.exists())

    def test_view_json_lossless_and_tail_metadata(self) -> None:
        t = self.core.create_thread(
            author="alpha/lead",
            title="JSON Contract Thread",
            category="task",
            content="Z" * 25000,
            visibility="team",
            team_slug="alpha",
        )
        tid = t["thread_id"]
        for i in range(1, 5):
            self.core.add_post(thread_id=tid, author="alpha/dev", content=f"R{i}")

        spill_path = self.core.runtime_dir / "cache" / f"view_{tid}.md"

        # Default --json is lossless and never spills regardless of --max-chars
        rc, out, err = self._run_cli(
            ["view", tid, "--as", "alpha/dev", "--json", "--max-chars", "500"]
        )
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(len(data["posts"]), 5)
        self.assertEqual(data["posts"][0]["content"], "Z" * 25000)
        self.assertFalse(spill_path.exists())

        # --tail N --json slices posts and includes total_posts and omitted_posts
        rc, out_t, err = self._run_cli(
            ["view", tid, "--as", "alpha/dev", "--json", "--tail", "2"]
        )
        self.assertEqual(rc, 0, err)
        data_t = json.loads(out_t)
        self.assertEqual(len(data_t["posts"]), 3)
        self.assertEqual(data_t["total_posts"], 5)
        self.assertEqual(data_t["omitted_posts"], 2)
        self.assertEqual(data_t["posts"][-1]["content"], "R4")

    def test_skill_quick_reference_mentions_view_flags(self) -> None:
        rc, out, err = self._run_cli(["--skill"])
        self.assertEqual(rc, 0, err)
        self.assertIn("view <thread_id>", out)
        self.assertIn("--tail N", out)
        self.assertIn("--summary", out)
        self.assertIn("--full", out)

    def test_role_context_has_lesson_template_and_no_static_digest(self) -> None:
        specs = self.core.render_spawn("alpha", role="dev", harness="antigravity")
        self.assertEqual(len(specs), 1)
        role_ctx = specs[0]["role_context"]
        self.assertNotIn("## Active Context Digest", role_ctx)
        self.assertNotIn("{{ACTIVE_CONTEXT_DIGEST}}", role_ctx)
        self.assertFalse(hasattr(UltronCore, "_build_active_context_digest"))
        # 4-section structured lesson template remains intact
        self.assertIn("## Key facts", role_ctx)
        self.assertIn("## Workflows", role_ctx)
        self.assertIn("## Decisions", role_ctx)
        self.assertIn("## Diagnosis", role_ctx)


class ModelPreferencesTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        shutil.copytree(REPO_ROOT / "ultron" / "core" / "templates", self.root / "ultron" / "core" / "templates")
        shutil.copytree(REPO_ROOT / "ultron" / "core" / "blueprints", self.root / "ultron" / "core" / "blueprints")
        self.core = UltronCore(repo_root=self.root)

    def run_cli(self, *args: str, env_override: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop(ROLE_ID_ENV, None)
        if env_override:
            env.update(env_override)
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "ultron" / "core" / "core.py"), "--root", str(self.root), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_legacy_tier_tables_and_aliases_removed(self) -> None:
        import ultron.core.core as core_mod

        for sym in (
            "LEGACY_MODEL_ALIASES",
            "MODEL_TIERS",
            "VALID_MODELS",
            "DEFAULT_MODEL_TIER",
            "CLAUDE_MODEL_FOR_TIER",
            "OPENCODE_MODEL_TIER_ENVS",
            "PI_MODEL_TIER_ENVS",
            "DSH_MODEL_FOR_TIER",
            "DSH_MODEL_TIER_ENVS",
            "CODEX_MODEL_FOR_TIER",
            "CODEX_MODEL_TIER_ENVS",
            "ANTIGRAVITY_MODEL_FOR_TIER",
        ):
            self.assertFalse(hasattr(core_mod, sym), msg=f"Legacy symbol {sym} still present")

    def test_lazy_store_invariant_and_virgin_repo_clean(self) -> None:
        self.assertFalse((REPO_ROOT / "ultron" / "core" / "model_preferences.json").exists())
        self.assertFalse(self.core.model_preferences_file.exists())

        prefs = self.core.get_model_preferences()
        self.assertFalse(prefs["exists"])
        self.assertEqual(prefs["harnesses"], {})
        self.assertEqual(prefs["providers"], {})
        self.assertFalse(self.core.model_preferences_file.exists())

        res_cli = self.run_cli("model-prefs", "--json")
        self.assertEqual(res_cli.returncode, 0, res_cli.stderr)
        self.assertFalse(json.loads(res_cli.stdout)["exists"])
        self.assertFalse(self.core.model_preferences_file.exists())

        self.core.verify()
        self.assertFalse(self.core.model_preferences_file.exists())

    def test_harness_prefs_crud_reuse_and_prime_only_guards(self) -> None:
        res_set = self.run_cli(
            "set-model-pref",
            "antigravity",
            "--small",
            "gemini-4-hydrogen-medium",
            "--medium",
            "gemini-4-hydrogen-medium",
            "--large",
            "gemini-4-argon-medium",
            "--notes",
            "Pro subscription",
        )
        self.assertEqual(res_set.returncode, 0, res_set.stderr)
        self.assertTrue(self.core.model_preferences_file.is_file())

        prefs = self.core.get_model_preferences(harness="antigravity")
        self.assertTrue(prefs["exists"])
        self.assertEqual(prefs["harnesses"]["antigravity"]["small"], "gemini-4-hydrogen-medium")
        self.assertEqual(prefs["harnesses"]["antigravity"]["medium"], "gemini-4-hydrogen-medium")
        self.assertEqual(prefs["harnesses"]["antigravity"]["large"], "gemini-4-argon-medium")

        # Rejects symbolic tiers & legacy aliases
        for bad in ("small", "medium", "large", "flash_lite", "flash", "pro"):
            res_bad = self.run_cli("set-model-pref", "claude-code", "--small", bad, "--medium", "sonnet", "--large", "opus")
            self.assertNotEqual(res_bad.returncode, 0)

        # PRIME_ONLY_COMMANDS guard
        for cmd_args in (
            ("set-model-pref", "claude-code", "--small", "haiku", "--medium", "sonnet", "--large", "opus"),
            ("remove-model-pref", "antigravity"),
            ("add-provider", "--slug", "p1", "--name", "P1", "--small", "m1", "--medium", "m2", "--large", "m3"),
            ("remove-provider", "p1"),
        ):
            denied = self.run_cli(*cmd_args, env_override={ROLE_ID_ENV: "alpha/dev"})
            self.assertEqual(denied.returncode, 1)
            self.assertIn("ultron-prime only", denied.stderr)

        res_rm = self.run_cli("remove-model-pref", "antigravity")
        self.assertEqual(res_rm.returncode, 0, res_rm.stderr)
        with self.assertRaisesRegex(ValueError, "no saved model preference"):
            self.core.remove_model_pref("antigravity")

    def test_provider_crud_and_secret_refusal(self) -> None:
        res_add = self.run_cli(
            "add-provider",
            "--slug",
            "fedora-4070ti-16gb",
            "--name",
            "Fedora RTX 4070 Ti Super 16GB",
            "--kind",
            "local",
            "--hardware",
            "NVIDIA RTX 4070 Ti Super 16GB",
            "--endpoint",
            "http://127.0.0.1:11434/v1",
            "--context-window",
            "64K",
            "--harnesses",
            "opencode,pi,dsh",
            "--models",
            "ollama/qwen3-coder:14b,ollama/qwen3-coder:32b,ollama/deepseek-r1:14b",
            "--small",
            "ollama/qwen3-coder:14b",
            "--medium",
            "ollama/qwen3-coder:32b",
            "--large",
            "ollama/deepseek-r1:14b",
        )
        self.assertEqual(res_add.returncode, 0, res_add.stderr)

        # Embedded credentials in endpoint refused
        with self.assertRaisesRegex(ValueError, "embedded credentials"):
            self.core.add_provider(
                slug="bad-ep",
                name="Bad Endpoint",
                endpoint="http://user:secret@127.0.0.1:11434/v1",
                small="ollama/m1",
                medium="ollama/m2",
                large="ollama/m3",
            )

        # Secret-like fields in JSON refused by verify()
        raw = json.loads(self.core.model_preferences_file.read_text(encoding="utf-8"))
        raw["providers"]["fedora-4070ti-16gb"]["api_key"] = "sk-live-secret"
        self.core.model_preferences_file.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Secret-like field"):
            self.core.verify()

        # Restore clean provider and test remove-provider
        del raw["providers"]["fedora-4070ti-16gb"]["api_key"]
        self.core.model_preferences_file.write_text(json.dumps(raw), encoding="utf-8")
        self.core.verify()
        res_rm = self.run_cli("remove-provider", "fedora-4070ti-16gb")
        self.assertEqual(res_rm.returncode, 0, res_rm.stderr)
        with self.assertRaisesRegex(ValueError, "does not exist"):
            self.core.remove_provider("fedora-4070ti-16gb")

    def test_create_team_option_a_precedence_and_stderr_notice(self) -> None:
        self.core.set_model_pref(
            "claude-code",
            small="haiku",
            medium="sonnet",
            large="opus",
        )
        self.core.add_provider(
            slug="gpu-box",
            name="GPU Box",
            harnesses=["opencode", "pi"],
            small="ollama/qwen3:8b",
            medium="ollama/qwen3-coder:32b",
            large="ollama/deepseek-r1:32b",
        )

        # 3. Mapped harness (no --model, no --provider) resolves recommended_tier from harnesses[harness]
        t_cc = self.core.create_team(
            slug="cc-pod",
            blueprint="coding-light",
            mission="CC pod",
            harness="claude-code",
        )
        cc_roles = {r["role"]: r["model"] for r in t_cc["roles"]}
        self.assertEqual(cc_roles, {"lead": "sonnet", "spec": "opus", "dev": "sonnet", "qa": "sonnet"})

        # 2. --provider resolves recommended_tier from provider["tiers"]
        t_gpu = self.core.create_team(
            slug="gpu-pod",
            blueprint="coding-light",
            mission="GPU pod",
            harness="opencode",
            provider="gpu-box",
        )
        gpu_roles = {r["role"]: r["model"] for r in t_gpu["roles"]}
        self.assertEqual(
            gpu_roles,
            {
                "lead": "ollama/qwen3-coder:32b",
                "spec": "ollama/deepseek-r1:32b",
                "dev": "ollama/qwen3-coder:32b",
                "qa": "ollama/qwen3-coder:32b",
            },
        )

        # Incompatible harness for provider fails loud
        with self.assertRaisesRegex(ValueError, "does not support harness"):
            self.core.create_team(
                slug="bad-prov",
                blueprint="coding-light",
                mission="Incompatible",
                harness="claude-code",
                provider="gpu-box",
            )

        # 1. Explicit --model (including explicit --model inherit) overrides both --provider and harness prefs
        t_ovr = self.core.create_team(
            slug="ovr-pod",
            blueprint="coding-light",
            mission="Override pod",
            harness="claude-code",
            default_model="inherit",
            provider="gpu-box",
        )
        self.assertEqual({r["role"]: r["model"] for r in t_ovr["roles"]}, {r: "inherit" for r in ("lead", "spec", "dev", "qa")})

        # 4. Unmapped harness defaults to 'inherit' and emits stderr notice mentioning set-model-pref
        res_unmapped = self.run_cli(
            "create-team",
            "--slug",
            "unmapped-pod",
            "--blueprint",
            "coding-light",
            "--mission",
            "Unmapped pod",
            "--harness",
            "codex",
        )
        self.assertEqual(res_unmapped.returncode, 0, res_unmapped.stderr)
        self.assertIn("set-model-pref", res_unmapped.stderr)
        unmapped_team = self.core.get_team("unmapped-pod")
        assert unmapped_team is not None
        self.assertEqual(
            {r["role"]: r["model"] for r in unmapped_team["roles"]},
            {r: "inherit" for r in ("lead", "spec", "dev", "qa")},
        )

    def test_verify_rejects_corrupt_model_preferences_and_invalid_blueprint_tier(self) -> None:
        self.core.model_preferences_file.write_text("{corrupt", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Corrupt JSON"):
            self.core.verify()

        self.core.model_preferences_file.write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unsupported schema_version"):
            self.core.verify()
        self.core.model_preferences_file.unlink()

        # Invalid recommended_tier in custom blueprint fails loud
        bp_dir = self.root / "ultron" / "core" / "blueprints" / "bad-bp"
        (bp_dir / "roles").mkdir(parents=True)
        (bp_dir / "team_agents.md.tmpl").write_text("# Team\n", encoding="utf-8")
        (bp_dir / "roles" / "lead.md.tmpl").write_text("# Lead\n", encoding="utf-8")
        (bp_dir / "blueprint.json").write_text(
            json.dumps(
                {
                    "slug": "bad-bp",
                    "name": "Bad BP",
                    "roles": [{"role": "lead", "title": "Lead", "recommended_tier": "huge"}],
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "recommended_tier"):
            self.core.get_blueprint("bad-bp")

    def test_skill_flag_documents_model_prefs_commands(self) -> None:
        res = self.run_cli("--skill")
        self.assertEqual(res.returncode, 0, res.stderr)
        for token in ("model-prefs", "set-model-pref", "remove-model-pref", "add-provider", "remove-provider", "--provider"):
            self.assertIn(token, res.stdout)

    def test_set_model_repairs_legacy_tier_hive_end_to_end(self) -> None:
        # Scaffold two old-format teams with symbolic tiers / legacy aliases on disk
        for slug, t_model, roles in [
            ("legacy-a", "medium", [("lead", "large"), ("dev", "flash")]),
            ("legacy-b", "small", [("lead", "pro")]),
        ]:
            t_dir = self.root / "ultron" / "hive" / slug
            t_dir.mkdir(parents=True, exist_ok=True)
            (t_dir / "AGENTS.md").write_text(f"# {slug}\n", encoding="utf-8")
            (t_dir / "team.json").write_text(
                json.dumps(
                    {
                        "slug": slug,
                        "name": slug.upper(),
                        "mission": "Legacy team",
                        "layer": 1,
                        "parent_team": None,
                        "default_model": t_model,
                        "workspace_mode": "inherit",
                        "hive_path": f"ultron/hive/{slug}",
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            for r_slug, r_model in roles:
                r_dir = t_dir / "roles" / r_slug
                (r_dir / "workspace").mkdir(parents=True, exist_ok=True)
                (r_dir / "AGENTS.md").write_text(f"# {slug}/{r_slug}\n", encoding="utf-8")
                (r_dir / "role.json").write_text(
                    json.dumps(
                        {
                            "agent_id": f"{slug}/{r_slug}",
                            "role": r_slug,
                            "title": r_slug.title(),
                            "responsibilities": "Work",
                            "model": r_model,
                            "write_tools": True,
                            "mcp_tools": True,
                            "role_path": f"ultron/hive/{slug}/roles/{r_slug}",
                            "team_slug": slug,
                        },
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )

        # verify() fails loud on legacy symbolic tiers
        with self.assertRaisesRegex(ValueError, "Invalid runtime model"):
            self.core.verify()

        # Writing another legacy tier stays forbidden
        with self.assertRaisesRegex(ValueError, "Invalid runtime model"):
            self.core.set_model("legacy-a", "large")

        # Per-role repair works even while legacy-a/lead and legacy-b still hold legacy tiers
        res_role = self.run_cli("set-model", "legacy-a", "--role", "dev", "gemini-4-hydrogen-medium")
        self.assertEqual(res_role.returncode, 0, res_role.stderr)
        dev_data = json.loads(
            (self.root / "ultron" / "hive" / "legacy-a" / "roles" / "dev" / "role.json").read_text(encoding="utf-8")
        )
        self.assertEqual(dev_data["model"], "gemini-4-hydrogen-medium")

        # Team-wide repair works even while legacy-b still holds legacy tiers
        res_team_a = self.run_cli("set-model", "legacy-a", "inherit")
        self.assertEqual(res_team_a.returncode, 0, res_team_a.stderr)

        # verify() still fails loud until legacy-b is also repaired
        with self.assertRaisesRegex(ValueError, "Invalid runtime model"):
            self.core.verify()

        res_team_b = self.run_cli("set-model", "legacy-b", "gemini-4-neon-medium")
        self.assertEqual(res_team_b.returncode, 0, res_team_b.stderr)

        verified = self.core.verify()
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["teams"], 2)


class DoorbellVerificationTestCase(unittest.TestCase):
    """Verify opt-in post-doorbell activity verification across all harness adapters."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "ultron" / "core" / "threads").mkdir(parents=True)
        (self.root / "ultron" / "hive").mkdir(parents=True)
        shutil.copytree(
            REPO_ROOT / "ultron" / "core" / "templates",
            self.root / "ultron" / "core" / "templates",
        )
        shutil.copy2(
            REPO_ROOT / "ultron" / "core" / ".gitignore",
            self.root / "ultron" / "core" / ".gitignore",
        )
        self.core = UltronCore(repo_root=self.root)
        self.core.register_prime("prime-cid", harness="antigravity")

    def _run_main(self, argv: list[str], env_extra: dict[str, str] | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {"ULTRON_REPO_ROOT": str(self.root), **(env_extra or {})}
        with mock.patch.dict(os.environ, env):
            with redirect_stdout(out), redirect_stderr(err):
                rc = ultron_main(["--root", str(self.root), *argv])
        return rc, out.getvalue(), err.getvalue()

    def _setup_active_role(self, harness: str, sid: str, address: str | None = None) -> str:
        slug = f"team-{harness.replace('-', '')}"
        self.core.create_team(slug=slug, name=slug.upper(), mission="Verify doorbell")
        self.core.activate_team(
            slug,
            {"lead": address or sid},
            harness=harness,
            session_ids={"lead": sid},
        )
        return f"{slug}/lead"

    def test_base_adapter_and_default_non_verify_contract(self) -> None:
        base = HarnessAdapter()
        base.name = "custom"
        self.assertEqual(base.snapshot_doorbell_state("addr-1"), {})
        ver = base.verify_doorbell("addr-1", {}, timeout=1.0)
        self.assertEqual(ver["status"], "unverifiable")
        self.assertIn("does not implement", ver["detail"])

        aid = self._setup_active_role("opencode", "ses_noop")
        with mock.patch.object(OpenCodeAdapter, "shell_doorbell", return_value=None):
            res = self.core.doorbell(aid, "Wake without verify", sender="ultron-prime")
        self.assertNotIn("verification", res)

        # Invalid timeout fails loud
        with self.assertRaisesRegex(ValueError, "positive"):
            self.core.doorbell(aid, "Bad timeout", verify=True, verify_timeout=0)
        rc, _, err = self._run_main(["doorbell", aid, "Bad timeout", "--verify", "--verify-timeout", "-1"])
        self.assertEqual(rc, 1)
        self.assertIn("positive", err)

    def test_queued_turn_verify_verified_and_errored_via_cli(self) -> None:
        aid = self._setup_active_role("pi", "pi-team-lead-01")
        worker_dir = self.core.runtime_dir / "turn_workers" / "pi-team-lead-01"
        worker_dir.mkdir(parents=True, exist_ok=True)
        exit_script = self.root / "stub_pi.py"
        exit_script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "rc = int(os.environ.get('STUB_EXIT_CODE', '0'))\n"
            "if rc == 0:\n"
            "    print(json.dumps({'session_id': 'ext-pi-1'}), flush=True)\n"
            "sys.exit(rc)\n",
            encoding="utf-8",
        )
        exit_script.chmod(0o755)
        (worker_dir / "meta.json").write_text(
            json.dumps({
                "cwd": str(self.root),
                "boot_cmd": [sys.executable, str(exit_script)],
                "resume_cmd": [sys.executable, str(exit_script)],
                "boot_done": True,
                "needs_external_session_id": False,
                "external_session_id": "",
                "session_id_keys": ["session_id"],
                "env_overrides": {},
            }),
            encoding="utf-8",
        )

        # 1. Clean turn completion -> verified, CLI exit 0
        rc, out, err = self._run_main(
            ["--json", "doorbell", aid, "Run turn OK", "--from", "ultron-prime", "--verify", "--verify-timeout", "5"],
            env_extra={"STUB_EXIT_CODE": "0"},
        )
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["verification"]["status"], "verified")

        # 2. Non-zero exit turn -> errored, CLI exit 1 with JSON payload intact
        rc, out, err = self._run_main(
            ["--json", "doorbell", aid, "Run turn fail", "--from", "ultron-prime", "--verify", "--verify-timeout", "5"],
            env_extra={"STUB_EXIT_CODE": "2"},
        )
        self.assertEqual(rc, 1, err)
        payload = json.loads(out)
        self.assertEqual(payload["verification"]["status"], "errored")
        self.assertIn("code 2", payload["verification"]["detail"])

    def test_queued_turn_verify_queued_busy_and_stalled(self) -> None:
        aid = self._setup_active_role("codex", "codex-team-lead-01")
        worker_dir = self.core.runtime_dir / "turn_workers" / "codex-team-lead-01"
        worker_dir.mkdir(parents=True, exist_ok=True)
        (worker_dir / "meta.json").write_text(
            json.dumps({
                "cwd": str(self.root),
                "boot_cmd": ["/bin/echo"],
                "resume_cmd": ["/bin/echo"],
                "boot_done": True,
                "needs_external_session_id": False,
                "external_session_id": "",
                "session_id_keys": [],
                "active_turn_item": "0001-prior.json",
                "env_overrides": {},
            }),
            encoding="utf-8",
        )
        # Simulate another live process holding worker.pid while new doorbell queues behind it
        (worker_dir / "worker.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        with mock.patch("ultron.core.core.QueuedTurnAdapter._spawn_worker"):
            rc, out, err = self._run_main(
                ["--json", "doorbell", aid, "Queued behind active", "--verify", "--verify-timeout", "0.15"],
            )
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["verification"]["status"], "queued_busy")

        # Simulate active worker picking up THIS queued turn and running longer than timeout -> verified
        target_q = worker_dir / "queue" / "target-item.json"
        target_q.parent.mkdir(parents=True, exist_ok=True)
        target_q.write_text('{"prompt": "Active long turn"}\n', encoding="utf-8")
        with (
            mock.patch.object(
                QueuedTurnAdapter,
                "_inspect_worker",
                return_value={
                    "worker_dir": worker_dir,
                    "meta_missing": False,
                    "meta_error": None,
                    "last_exit_code": None,
                    "last_finished_at": None,
                    "active_turn_item": "target-item.json",
                    "last_completed_item": None,
                    "queue_depth": 1,
                    "working": True,
                },
            ),
            mock.patch.object(QueuedTurnAdapter, "shell_doorbell", return_value={"queue_item": "target-item.json"}),
        ):
            res = self.core.doorbell(aid, "Active long turn", verify=True, verify_timeout=0.1, poll_interval=0.04)
        self.assertEqual(res["verification"]["status"], "verified")
        self.assertIn("actively executing", res["verification"]["detail"])

        # Simulate dead/missing watcher in CODEX_SANDBOX -> stalled, CLI exit 1
        (worker_dir / "worker.pid").unlink()
        rc, out, err = self._run_main(
            ["doorbell", aid, "Watcher dead", "--verify", "--verify-timeout", "0.15"],
            env_extra={"CODEX_SANDBOX": "seatbelt"},
        )
        self.assertEqual(rc, 1, err)
        self.assertIn("verify=stalled", out)

    def test_opencode_verify_states(self) -> None:
        aid = self._setup_active_role("opencode", "ses_oc_1")

        # 1. Busy transition -> verified
        def req_busy(method: str, path: str, query=None, body=None, timeout=30):
            if path == "/session/ses_oc_1":
                return 200, {"directory": "/tmp/app", "time": {"updated": 100}}
            if path == "/session/ses_oc_1/message":
                return 200, [{"id": "m1"}]
            if path == "/session/status":
                return 200, {"ses_oc_1": {"type": "busy"}}
            if path == "/session/ses_oc_1/prompt_async":
                return 204, None
            raise AssertionError(f"Unexpected request {method} {path}")

        with (
            mock.patch.object(OpenCodeAdapter, "check_health", return_value={"healthy": True}),
            mock.patch.object(OpenCodeAdapter, "_request", side_effect=req_busy),
        ):
            res = self.core.doorbell(aid, "Wake OC", verify=True, verify_timeout=0.3, poll_interval=0.05)
        self.assertEqual(res["verification"]["status"], "verified")

        # 2. Retry status -> errored
        def req_retry(method: str, path: str, query=None, body=None, timeout=30):
            if path == "/session/status":
                return 200, {"ses_oc_1": {"type": "retry"}}
            if path == "/session/ses_oc_1":
                return 200, {"directory": "/tmp/app", "time": {"updated": 100}}
            if path == "/session/ses_oc_1/message":
                return 200, [{"id": "m1"}]
            return 204, None

        with (
            mock.patch.object(OpenCodeAdapter, "check_health", return_value={"healthy": True}),
            mock.patch.object(OpenCodeAdapter, "_request", side_effect=req_retry),
        ):
            res = self.core.doorbell(aid, "Retry OC", verify=True, verify_timeout=0.3, poll_interval=0.05)
        self.assertEqual(res["verification"]["status"], "errored")

        # 3. Stays idle unchanged -> stalled
        def req_idle(method: str, path: str, query=None, body=None, timeout=30):
            if path == "/session/status":
                return 200, {"ses_oc_1": {"type": "idle"}}
            if path == "/session/ses_oc_1":
                return 200, {"directory": "/tmp/app", "time": {"updated": 100}}
            if path == "/session/ses_oc_1/message":
                return 200, [{"id": "m1"}]
            return 204, None

        with (
            mock.patch.object(OpenCodeAdapter, "check_health", return_value={"healthy": True}),
            mock.patch.object(OpenCodeAdapter, "_request", side_effect=req_idle),
        ):
            res = self.core.doorbell(aid, "Stall OC", verify=True, verify_timeout=0.15, poll_interval=0.04)
        self.assertEqual(res["verification"]["status"], "stalled")

    def test_antigravity_verify_states(self) -> None:
        cid = "ag-conv-123"
        aid = self._setup_active_role("antigravity", cid)
        brain_dir = self.root / "ag_brain"
        tx_path = brain_dir / cid / ".system_generated" / "logs" / "transcript.jsonl"
        tx_path.parent.mkdir(parents=True, exist_ok=True)
        tx_path.write_text('{"step": 1}\n', encoding="utf-8")

        def send_and_grow(address: str, text: str) -> None:
            with open(tx_path, "a", encoding="utf-8") as fh:
                fh.write('{"step": 2}\n')

        with (
            mock.patch.dict(os.environ, {ANTIGRAVITY_BRAIN_DIR_ENV: str(brain_dir)}),
            mock.patch.object(AntigravityAdapter, "_conversation_metadata", return_value={"status": "IDLE"}),
            mock.patch.object(AntigravityAdapter, "shell_doorbell", side_effect=send_and_grow),
        ):
            res = self.core.doorbell(aid, "Wake AG tx", verify=True, verify_timeout=0.2, poll_interval=0.05)
        self.assertEqual(res["verification"]["status"], "verified")

        # Running state in metadata without transcript growth -> verified
        with (
            mock.patch.dict(os.environ, {ANTIGRAVITY_BRAIN_DIR_ENV: str(brain_dir)}),
            mock.patch.object(
                AntigravityAdapter,
                "_conversation_metadata",
                side_effect=[{"status": "IDLE"}, {"status": "RUNNING"}],
            ),
            mock.patch.object(AntigravityAdapter, "shell_doorbell", return_value=None),
        ):
            res = self.core.doorbell(aid, "Wake AG meta", verify=True, verify_timeout=0.2, poll_interval=0.05)
        self.assertEqual(res["verification"]["status"], "verified")

        # Unreachable conversation -> errored
        with (
            mock.patch.dict(os.environ, {ANTIGRAVITY_BRAIN_DIR_ENV: str(brain_dir)}),
            mock.patch.object(AntigravityAdapter, "_conversation_metadata", side_effect=[{"status": "IDLE"}, None]),
            mock.patch.object(AntigravityAdapter, "shell_doorbell", return_value=None),
        ):
            res = self.core.doorbell(aid, "Missing AG", verify=True, verify_timeout=0.2, poll_interval=0.05)
        self.assertEqual(res["verification"]["status"], "errored")

        # Unchanged idle -> stalled
        with (
            mock.patch.dict(os.environ, {ANTIGRAVITY_BRAIN_DIR_ENV: str(brain_dir)}),
            mock.patch.object(AntigravityAdapter, "_conversation_metadata", return_value={"status": "IDLE"}),
            mock.patch.object(AntigravityAdapter, "shell_doorbell", return_value=None),
        ):
            res = self.core.doorbell(aid, "Stall AG", verify=True, verify_timeout=0.15, poll_interval=0.04)
        self.assertEqual(res["verification"]["status"], "stalled")

    def test_claude_code_verify_states(self) -> None:
        aid = self._setup_active_role("claude-code", "cc-sess-uuid", address="ultron--teamclaudecode--lead")

        # 1. Transitions idle -> working -> verified
        with (
            mock.patch.object(
                ClaudeCodeAdapter,
                "live_sessions",
                side_effect=[
                    [{"id": "cc-sess-uuid", "pid": 1234, "status": "idle"}],
                    [{"id": "cc-sess-uuid", "pid": 1234, "status": "working"}],
                ],
            ),
            mock.patch.object(ClaudeCodeAdapter, "shell_doorbell", return_value=None),
        ):
            res = self.core.doorbell(aid, "Wake CC", verify=True, verify_timeout=0.2, poll_interval=0.05)
        self.assertEqual(res["verification"]["status"], "verified")

        # 2. Session missing after doorbell -> errored
        with (
            mock.patch.object(
                ClaudeCodeAdapter,
                "live_sessions",
                side_effect=[[{"id": "cc-sess-uuid", "pid": 1234, "status": "idle"}], []],
            ),
            mock.patch.object(ClaudeCodeAdapter, "shell_doorbell", return_value=None),
        ):
            res = self.core.doorbell(aid, "Missing CC", verify=True, verify_timeout=0.2, poll_interval=0.05)
        self.assertEqual(res["verification"]["status"], "errored")

        # 3. Stays idle unchanged -> stalled
        with (
            mock.patch.object(
                ClaudeCodeAdapter,
                "live_sessions",
                return_value=[{"id": "cc-sess-uuid", "pid": 1234, "status": "idle"}],
            ),
            mock.patch.object(ClaudeCodeAdapter, "shell_doorbell", return_value=None),
        ):
            res = self.core.doorbell(aid, "Stall CC", verify=True, verify_timeout=0.15, poll_interval=0.04)
        self.assertEqual(res["verification"]["status"], "stalled")

    def test_contending_turn_worker_and_watcher_preserve_live_pid(self) -> None:
        import fcntl
        from ultron.core.core import drain_turn_worker, watch_turn_queues

        worker_dir = self.root / "ultron" / "core" / ".runtime" / "turn_workers" / "codex-lock-test"
        worker_dir.mkdir(parents=True, exist_ok=True)
        (worker_dir / "meta.json").write_text("{}", encoding="utf-8")
        (worker_dir / "queue").mkdir(exist_ok=True)
        pid_file = worker_dir / "worker.pid"
        pid_file.write_text("999999\n", encoding="utf-8")

        wlock = open(worker_dir / "worker.lock", "a+", encoding="utf-8")
        try:
            fcntl.flock(wlock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(drain_turn_worker(worker_dir), 0)
            self.assertTrue(pid_file.is_file())
            self.assertEqual(pid_file.read_text(encoding="utf-8").strip(), "999999")
        finally:
            fcntl.flock(wlock.fileno(), fcntl.LOCK_UN)
            wlock.close()

        rt_dir = self.root / "ultron" / "core" / ".runtime"
        workers_root = rt_dir / "turn_workers"
        watcher_pid = workers_root / ".watcher.pid"
        watcher_pid.write_text("888888\n", encoding="utf-8")
        rlock = open(workers_root / ".watcher.lock", "a+", encoding="utf-8")
        try:
            fcntl.flock(rlock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(watch_turn_queues(rt_dir), 0)
            self.assertTrue(watcher_pid.is_file())
            self.assertEqual(watcher_pid.read_text(encoding="utf-8").strip(), "888888")
        finally:
            fcntl.flock(rlock.fileno(), fcntl.LOCK_UN)
            rlock.close()

    def test_codex_sandbox_cross_harness_doorbell_relays_via_outbox(self) -> None:
        from ultron.core.core import DOORBELL_OUTBOX_DIRNAME, TURN_WORKERS_DIRNAME, drain_doorbell_outbox

        self.core.create_team(slug="teamcodex", name="Team Codex", mission="Sandbox relay test", harness="codex")
        self.core.activate_team("teamcodex", {"lead": "codex-sid-1"}, harness="codex")

        # 1. From inside CODEX_SANDBOX, cross-harness doorbell to Antigravity Prime queues to _doorbell_outbox
        with (
            mock.patch.dict(os.environ, {"CODEX_SANDBOX": "seatbelt"}),
            mock.patch.object(AntigravityAdapter, "shell_doorbell", side_effect=AssertionError("must not call daemon inside sandbox")),
        ):
            rc, out, err = self._run_main(
                ["doorbell", PRIME_ID, "Mission complete", "--from", "teamcodex/lead", "--json"],
                env_extra={"CODEX_SANDBOX": "seatbelt"},
            )
            self.assertEqual(rc, 0, err)
            res = json.loads(out)
            self.assertTrue(res["relayed"])
            self.assertEqual(res["agent_id"], PRIME_ID)
            outbox_dir = self.root / "ultron" / "core" / ".runtime" / TURN_WORKERS_DIRNAME / DOORBELL_OUTBOX_DIRNAME
            items = list(outbox_dir.glob("*.json"))
            self.assertEqual(len(items), 1)

            # Without active watcher, --verify reports stalled cleanly (exit 1)
            rc_st, out_st, err_st = self._run_main(
                ["doorbell", PRIME_ID, "Mission complete 2", "--from", "teamcodex/lead", "--verify", "--verify-timeout", "0.15"],
                env_extra={"CODEX_SANDBOX": "seatbelt"},
            )
            self.assertEqual(rc_st, 1, err_st)
            self.assertIn("relayed via host outbox", out_st)
            self.assertIn("verify=stalled", out_st)

        # 2. Host drain_doorbell_outbox strips CODEX_SANDBOX and runs core.py doorbell
        seen_calls = []

        def fake_subproc(cmd, **kwargs):
            seen_calls.append((cmd, kwargs.get("env", {})))
            cp = mock.Mock()
            cp.returncode = 0
            cp.stdout = "[ULTRON] Doorbell delivered"
            cp.stderr = ""
            return cp

        with (
            mock.patch.dict(os.environ, {"CODEX_SANDBOX": "seatbelt"}),
            mock.patch("ultron.core.turn_worker.subprocess.run", side_effect=fake_subproc),
        ):
            drained = drain_doorbell_outbox(self.root / "ultron" / "core" / ".runtime")
        self.assertEqual(drained, 2)
        self.assertEqual(len(seen_calls), 2)
        for cmd, env in seen_calls:
            self.assertNotIn("CODEX_SANDBOX", env)
            self.assertIn("doorbell", cmd)
            self.assertIn(PRIME_ID, cmd)
            self.assertIn("teamcodex/lead", cmd)
        self.assertEqual(list(outbox_dir.glob("*.json")), [])

    def test_parse_iso_utc_and_since_cutoff(self) -> None:
        from datetime import datetime, timedelta, timezone
        from ultron.core.core import parse_iso_utc, parse_since_cutoff

        # Microsecond=0 vs !=0 compares chronologically rather than ASCII '.' < 'Z'
        dt_zero = parse_iso_utc("2026-12-25T10:00:00Z")
        dt_frac = parse_iso_utc("2026-12-25T10:00:00.500000Z")
        self.assertLess(dt_zero, dt_frac)
        self.assertEqual(dt_zero.tzinfo, timezone.utc)

        dt_offset = parse_iso_utc("2026-12-25T18:00:00+08:00")
        self.assertEqual(dt_offset, dt_zero)

        ref = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(parse_since_cutoff("90s", ref), ref - timedelta(seconds=90))
        self.assertEqual(parse_since_cutoff("30m", ref), ref - timedelta(minutes=30))
        self.assertEqual(parse_since_cutoff("2h", ref), ref - timedelta(hours=2))
        self.assertEqual(parse_since_cutoff("7d", ref), ref - timedelta(days=7))
        self.assertEqual(parse_since_cutoff("2026-12-25T10:00:00Z", ref), dt_zero)
        # Naive now_utc normalizes cleanly to UTC
        self.assertEqual(parse_since_cutoff("1h", datetime(2026, 12, 25, 12, 0, 0)), ref - timedelta(hours=1))

        for bad in ("", "   ", "0s", "0m", "0h", "-5m", "bad-ts", "2w"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_since_cutoff(bad, ref)

    def test_digest_post_level_filtering_tags_since_and_search_fix(self) -> None:
        from datetime import datetime, timedelta, timezone

        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="alpha", name="Alpha", mission="Digest test")
        self.core.add_role("alpha", role="dev", title="Dev", responsibilities="Code")

        t = self.core.create_thread(
            title="Buried Status Thread",
            author="alpha/lead",
            content="Initial kickoff",
            visibility="team",
            tags="task",
        )
        tid = t["thread_id"]
        status_post = self.core.add_post(
            tid,
            author="alpha/lead",
            content="Done: X\nNow: Y\nDecisions: none\nRisks: none\nNeeded: none",
            tags="status,milestone",
        )
        # Bury the status post behind 12 routine replies
        for i in range(12):
            self.core.add_post(tid, author="alpha/dev", content=f"Routine update {i} about milestone", tags="note")

        # Post-level digest recovers the buried status post cleanly
        res = self.core.digest_posts(
            as_agent="alpha/lead",
            tags=["status", "milestone"],
            latest_per_thread=True,
        )
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["items"][0]["post_id"], status_post["post_id"])

        # Strict AND-semantics: status + nonexistent fails
        res_and = self.core.digest_posts(as_agent="alpha/lead", tags="status,nonexistent")
        self.assertEqual(res_and["total"], 0)

        # Comma-separated --status validation + filtering
        self.core.set_thread_status(tid, "in_progress", as_agent="alpha/lead")
        res_st = self.core.digest_posts(
            as_agent="alpha/lead", status="open,in_progress", tags="status"
        )
        self.assertEqual(res_st["total"], 1)
        with self.assertRaises(ValueError):
            self.core.digest_posts(as_agent="alpha/lead", status="open,bogus")
        with self.assertRaises(ValueError):
            self.core.digest_posts(as_agent="alpha/lead", status=" , ")
        with self.assertRaises(ValueError):
            self.core.digest_posts(as_agent="alpha/lead", max_chars=-1)

        # search --tag fix (board.py:717): matches post-level p["tags"], NOT thread-level agg_tags
        hits = self.core.search("Routine update", as_agent="alpha/lead", tags="status")
        self.assertEqual(hits, [])
        hits_status = self.core.search("Done: X", as_agent="alpha/lead", tags="status")
        self.assertEqual(len(hits_status), 1)
        self.assertEqual(hits_status[0]["post_id"], status_post["post_id"])

        # Truncation in --json + CLI footer without --tail 5
        rc, out, err = self._run_main(
            [
                "digest",
                "--as",
                "alpha/lead",
                "--tag",
                "status",
                "--max-chars",
                "20",
                "--json",
            ]
        )
        self.assertEqual(rc, 0, err)
        parsed = json.loads(out)
        self.assertTrue(parsed["items"][0]["truncated"])
        self.assertLessEqual(len(parsed["items"][0]["content"]), 20)

        rc_txt, out_txt, err_txt = self._run_main(
            ["digest", "--as", "alpha/lead", "--tag", "status", "--max-chars", "20"]
        )
        self.assertEqual(rc_txt, 0, err_txt)
        self.assertIn(status_post["post_id"], out_txt)
        self.assertIn(f"view {tid} --full", out_txt)
        self.assertIn("--max-chars 0", out_txt)
        self.assertNotIn("--tail 5", out_txt)

        # Lossless --max-chars 0
        res_full = self.core.digest_posts(as_agent="alpha/lead", tags="status", max_chars=0)
        self.assertFalse(res_full["items"][0]["truncated"])
        self.assertIn("Needed: none", res_full["items"][0]["content"])

        # --since inclusive >= UTC comparison (also tests microsecond=0 vs !=0)
        t_path = self.core.threads_dir / f"{tid}.jsonl"
        lines = t_path.read_text(encoding="utf-8").splitlines()
        events = [json.loads(line) for line in lines]
        base_dt = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
        for idx, ev in enumerate(events):
            if idx == 0:
                ev["created_at"] = "2026-12-25T08:00:00Z"
            elif ev.get("post_id") == status_post["post_id"]:
                ev["created_at"] = "2026-12-25T10:00:00Z"
            else:
                ev["created_at"] = (base_dt + timedelta(minutes=idx + 1)).isoformat().replace("+00:00", "Z")
        t_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

        since_eq = self.core.digest_posts(
            as_agent="alpha/lead", tags="status", since="2026-12-25T10:00:00Z"
        )
        self.assertEqual(since_eq["total"], 1)
        since_after = self.core.digest_posts(
            as_agent="alpha/lead", tags="status", since="2026-12-25T10:00:00.100000Z"
        )
        self.assertEqual(since_after["total"], 0)

    def test_digest_unanswered_channels_fractal_routing_and_virgin_repo(self) -> None:
        # 1. Virgin-repo lazy-store invariant in isolated TemporaryDirectory
        with tempfile.TemporaryDirectory() as tmpdir:
            vroot = Path(tmpdir)
            vcore = UltronCore(repo_root=vroot)
            self.assertFalse((vroot / "ultron" / "core" / ".runtime" / ".lock").exists())
            self.assertFalse((vroot / "ultron" / "core" / ".runtime" / "sessions.json").exists())

            empty_d = vcore.digest_posts(as_agent=PRIME_ID, unanswered=True)
            self.assertEqual(empty_d["items"], [])
            self.assertEqual(empty_d["total"], 0)
            self.assertEqual(vcore.list_decisions(since="6h"), [])
            lv_empty = vcore.probe_liveness(problems_only=True)
            self.assertEqual(lv_empty["summary"]["total"], 0)
            self.assertFalse((vroot / "ultron" / "core" / ".runtime" / ".lock").exists())
            self.assertFalse((vroot / "ultron" / "core" / ".runtime" / "sessions.json").exists())

        # 2. Setup L1 + L2 + lateral sibling
        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="l1", name="Layer 1", mission="Supervisor")
        self.core.create_team(slug="l2", parent_team="l1", name="Layer 2", mission="Worker pod")
        self.core.add_role("l2", role="dev", title="Dev", responsibilities="Code")
        self.core.add_role("l2", role="qa", title="QA", responsibilities="Test")
        self.core.create_team(slug="audit", name="Audit", mission="Sibling guild")
        self.core.activate_team("l1", {"lead": "uuid-l1"})
        self.core.activate_team("l2", {"lead": "uuid-l2", "dev": "uuid-dev", "qa": "uuid-qa"})
        self.core.activate_team("audit", {"lead": "uuid-audit"})

        # Thread A: L2 specialist blocker -> L2/lead, then L2/lead escalates -> L1/lead (not PRIME!)
        th_a = self.core.create_thread(
            title="L2 Work",
            author="l2/lead",
            content="Start L2 work",
            visibility="team",
            with_team="audit",  # must NOT hijack escalation target
        )
        b_post = self.core.add_post(th_a["thread_id"], author="l2/dev", content="Blocked on schema", tags="blocker")

        # Tagless --unanswered for l2/lead surfaces blocker; PRIME sees 0 leaks
        l2_inbox = self.core.digest_posts(as_agent="l2/lead", unanswered=True)
        self.assertEqual([i["post_id"] for i in l2_inbox["items"]], [b_post["post_id"]])
        self.assertEqual(l2_inbox["items"][0]["unanswered_channel"], "blocker")
        self.assertEqual(l2_inbox["items"][0]["unanswered_target"], "l2/lead")
        self.assertEqual(self.core.digest_posts(as_agent=PRIME_ID, unanswered=True)["total"], 0)

        # Simultaneous independent channel check on th_a (team=l2, with_team=audit):
        # l2/qa posts escalate while l2/dev blocker is still open -> l2/lead still sees b_post (not swallowed),
        # and l1/lead cannot see th_a (strict visibility isolation)
        e_qa = self.core.add_post(th_a["thread_id"], author="l2/qa", content="Need L1 ruling", tags="escalate")
        self.assertEqual(self.core.digest_posts(as_agent="l1/lead", unanswered=True)["total"], 0)
        self.assertEqual([i["post_id"] for i in self.core.digest_posts(as_agent="l2/lead", unanswered=True)["items"]], [b_post["post_id"]])

        # L2/lead replies with escalate -> clears l2/lead blocker AND opens L2->L1 escalate (visible to PRIME only with --include-child-layers)
        e_lead = self.core.add_post(th_a["thread_id"], author="l2/lead", content="Escalating to L1", tags="escalate")
        self.assertEqual(self.core.digest_posts(as_agent="l2/lead", unanswered=True)["total"], 0)
        self.assertEqual(self.core.digest_posts(as_agent=PRIME_ID, unanswered=True)["total"], 0)

        # Thread B (team=l2, with_team=l1): simultaneous blocker->l2/lead + escalate->l1/lead on same thread, 0 leaks to PRIME
        th_b = self.core.create_thread(
            title="L2->L1 Escalation",
            author="l2/lead",
            content="Joint L2-L1 thread",
            visibility="team",
            with_team="l1",
        )
        b_b = self.core.add_post(th_b["thread_id"], author="l2/dev", content="Need l2/lead", tags="blocker")
        e_b = self.core.add_post(th_b["thread_id"], author="l2/lead", content="Escalating scope issue", tags="escalation")  # legacy synonym
        #Wait: l2/lead posting e_b cleared b_b; test simultaneous open channels by adding another blocker after e_b
        b_b2 = self.core.add_post(th_b["thread_id"], author="l2/dev", content="Another blocker", tags="blocker")
        self.assertEqual(self.core.digest_posts(as_agent=PRIME_ID, unanswered=True)["total"], 0)
        self.assertEqual([i["post_id"] for i in self.core.digest_posts(as_agent="l2/lead", unanswered=True)["items"]], [b_b2["post_id"]])
        l1_th_b = self.core.digest_posts(as_agent="l1/lead", unanswered=True)
        self.assertEqual([i["post_id"] for i in l1_th_b["items"]], [e_b["post_id"]])
        # audit/lead (unrelated) cannot see th_b
        self.assertEqual(self.core.digest_posts(as_agent="audit/lead", unanswered=True)["total"], 0)

        # --include-child-layers exposes L2->L1 escalation to PRIME
        prime_incl = self.core.digest_posts(as_agent=PRIME_ID, unanswered=True, include_child_layers=True)
        incl_pids = {i["post_id"] for i in prime_incl["items"]}
        self.assertIn(e_b["post_id"], incl_pids)
        self.assertIn(e_lead["post_id"], incl_pids)

        # Legacy category="escalation" root thread on L1 routes to PRIME
        th_leg = self.core.create_thread(
            title="Legacy Category Escalation",
            author="l1/lead",
            content="Urgent L1 escalation",
            category="escalation",
            visibility="team",
        )
        prime_inbox = self.core.digest_posts(as_agent=PRIME_ID, unanswered=True)
        self.assertEqual([i["post_id"] for i in prime_inbox["items"]], [th_leg["post_id"]])

        # PRIME reply (even with --tags escalate/blocker) clears open_escalates and never sets author_team=team_slug
        self.core.add_post(th_leg["thread_id"], author=PRIME_ID, content="Resolved by Prime", tags="blocker,escalate")
        self.assertEqual(self.core.digest_posts(as_agent=PRIME_ID, unanswered=True)["total"], 0)
        self.assertEqual(self.core.digest_posts(as_agent="l1/lead", unanswered=True)["items"][0]["post_id"], e_b["post_id"])

        # L1/lead reply clears th_b escalation; empty unanswered CLI output check
        self.core.add_post(th_b["thread_id"], author="l1/lead", content="Approved pivot")
        self.assertEqual(self.core.digest_posts(as_agent="l1/lead", unanswered=True)["total"], 0)
        rc, out, err = self._run_main(["digest", "--as", "l1/lead", "--unanswered"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "[ULTRON Digest] 0 unanswered post(s) matched.")

        # Disabled parent fallback: when l1 is disabled, unresolved L2 escalations fail-safe to PRIME
        self.core.set_thread_status(th_a["thread_id"], "resolved", as_agent=PRIME_ID)
        self.core.disable_team("l2")
        self.core.disable_team("l1")
        self.core.activate_team("l2", {"lead": "uuid-l2-2"}, allow_detached=True, partial=True)
        th_fb = self.core.create_thread(
            title="Fallback Escalation",
            author="l2/lead",
            content="Parent disabled fallback",
            visibility="team",
            tags="escalate",
        )
        self.assertEqual(
            [i["post_id"] for i in self.core.digest_posts(as_agent=PRIME_ID, unanswered=True)["items"]],
            [th_fb["post_id"]],
        )
        # Resolved thread skipped by default when --status is omitted
        self.core.set_thread_status(th_fb["thread_id"], "resolved", as_agent=PRIME_ID)
        self.assertEqual(self.core.digest_posts(as_agent=PRIME_ID, unanswered=True)["total"], 0)

    def test_decisions_since_and_cli(self) -> None:
        from datetime import datetime, timedelta, timezone

        d_old = self.core.log_decision(title="Old", decision="Keep old", tags="arch")
        d_new = self.core.log_decision(title="Recent", decision="Use new", tags="arch")

        # Rewrite d_old timestamps to 10 days ago
        old_path = self.core.decisions_dir / f"{d_old['id']}.jsonl"
        old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat().replace("+00:00", "Z")
        ev = json.loads(old_path.read_text(encoding="utf-8").strip())
        ev["created_at"] = old_ts
        old_path.write_text(json.dumps(ev) + "\n", encoding="utf-8")

        recent = self.core.list_decisions(since="2h")
        self.assertEqual([d["id"] for d in recent], [d_new["id"]])

        # Reviewing d_old updates its updated_at so it shows up in --since 2h
        self.core.review_decision(d_old["id"], "approved", notes="Re-confirmed")
        rc, out, err = self._run_main(["decisions", "--since", "2h", "--json"])
        self.assertEqual(rc, 0, err)
        ids = {d["id"] for d in json.loads(out)}
        self.assertEqual(ids, {d_old["id"], d_new["id"]})

        rc_bad, _, err_bad = self._run_main(["decisions", "--since", "0h"])
        self.assertEqual(rc_bad, 1)
        self.assertIn("--since duration must be > 0", err_bad)

    def test_liveness_problems_only_scoped_directory_and_parallel_probes(self) -> None:
        import subprocess
        from ultron.core.core import AntigravityAdapter, OpenCodeAdapter

        self.core.register_prime("uuid-prime")
        self.core.create_team(slug="parent", name="Parent", mission="Lead child", harness="antigravity")
        self.core.create_team(slug="child-a", parent_team="parent", name="Child A", mission="A", harness="antigravity")
        self.core.create_team(slug="child-b", parent_team="parent", name="Child B", mission="B", harness="antigravity")
        self.core.activate_team("parent", {"lead": "cid-p-lead"})
        self.core.activate_team("child-a", {"lead": "cid-a-lead"})
        # child-b stays disabled -> active_child_teams == 1

        def fake_agentapi_run(cmd, **kwargs):
            cid = cmd[-1]
            if cid == "cid-p-lead":
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 5))
            cp = mock.Mock()
            cp.returncode = 0
            cp.stdout = json.dumps({"response": {"conversationMetadata": {"status": "idle"}}})
            cp.stderr = ""
            return cp

        with (
            mock.patch.object(AntigravityAdapter, "live_daemon_env", return_value={"ANTIGRAVITY_LS_ADDRESS": "x", "ANTIGRAVITY_CSRF_TOKEN": "y"}),
            mock.patch.object(AntigravityAdapter, "agentapi_bin", return_value="agentapi"),
            mock.patch("ultron.core.adapters.antigravity.subprocess.run", side_effect=fake_agentapi_run),
        ):
            # Healthy child-a -> --problems-only returns < 500B summary and exit 0
            rc_ok, out_ok, err_ok = self._run_main(["liveness", "child-a", "--problems-only"])
            self.assertEqual(rc_ok, 0, err_ok)
            self.assertLess(len(out_ok.encode("utf-8")), 500)
            self.assertIn("1/1 active role(s)", out_ok)

            # All teams: parent/lead timed out -> state='errored', child-a/lead alive -> filtered out by problems_only
            rc_err, out_err, _ = self._run_main(["liveness", "--problems-only", "--json"])
            self.assertEqual(rc_err, 1)
            payload = json.loads(out_err)
            self.assertEqual(payload["summary"], {
                "total": 2,
                "alive": 1,
                "gone": 0,
                "errored": 1,
                "other": 0,
                "teams_total": 2,
                "teams_with_problems": 1,
            })
            self.assertEqual(list(payload["agents"].keys()), ["parent/lead"])
            self.assertEqual(payload["agents"]["parent/lead"]["state"], "errored")

        # directory <team>/<role> scopes probe_liveness to that team; ultron-prime skips probe
        with mock.patch.object(self.core, "probe_liveness", return_value={"agents": {"parent/lead": {"state": "alive"}}}) as probe_mock:
            d_lead = self.core.directory("parent/lead")
            self.assertEqual(d_lead["active_child_teams"], 1)
            probe_mock.assert_called_once_with(team_slug="parent")

            probe_mock.reset_mock()
            d_prime = self.core.directory(PRIME_ID)
            self.assertEqual(d_prime["active_child_teams"], 0)
            probe_mock.assert_not_called()

        # directory parent/lead CLI shows Active Child Teams: 1
        with mock.patch.object(UltronCore, "probe_liveness", return_value={"agents": {"parent/lead": {"state": "alive"}}}):
            rc_dir, out_dir, err_dir = self._run_main(["directory", "parent/lead"])
            self.assertEqual(rc_dir, 0, err_dir)
            self.assertIn("Active Child Teams: 1", out_dir)

        # OpenCodeAdapter.probe scopes /session/status to queried agents' directories only
        oc = OpenCodeAdapter()
        seen_queries = []

        def fake_req(method, path, query=None, **kwargs):
            if path == "/experimental/session":
                return 200, [
                    {"id": "ses-1", "directory": "/tmp/dir1"},
                    {"id": "ses-2", "directory": "/tmp/dir2"},
                ]
            if path == "/session/status":
                seen_queries.append(query)
                return 200, {"ses-1": {"type": "idle"}}
            return 200, {}

        with (
            mock.patch.object(oc, "check_health", return_value={}),
            mock.patch.object(oc, "_request", side_effect=fake_req),
        ):
            oc_res = oc.probe({"parent/lead": {"session_id": "ses-1"}})
            self.assertEqual(oc_res["agents"]["parent/lead"]["state"], "alive")
            self.assertEqual(seen_queries, [{"directory": "/tmp/dir1"}])

    def test_gitignore_ignores_role_workspace_scratch_but_preserves_gitkeep(self) -> None:
        cp_ign = subprocess.run(
            ["git", "check-ignore", "ultron/hive/demo/roles/dev/workspace/scratch.py"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(cp_ign.returncode, 0, cp_ign.stderr)
        cp_keep = subprocess.run(
            ["git", "check-ignore", "ultron/hive/demo/roles/dev/workspace/.gitkeep"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(cp_keep.returncode, 1, cp_keep.stdout)

    def test_zero_cron_specialists_dynamic_lead_cron_and_ssot_blueprints(self) -> None:
        from ultron.core.core import AntigravityAdapter, ClaudeCodeAdapter, OpenCodeAdapter

        # 1. Backward-compatible campaign_cron_instruction(ctx=None) + dynamic role awareness
        self.assertIn("Do **not** arm a recurring cron", AntigravityAdapter().campaign_cron_instruction())
        self.assertIn("Cancel your cron immediately when reporting final completion to your superior", ClaudeCodeAdapter().campaign_cron_instruction({"role": {"role": "lead"}}))
        self.assertIn("Do **not** arm a recurring cron", ClaudeCodeAdapter().campaign_cron_instruction({"role": {"role": "dev"}}))
        self.assertIn("monitored externally by ULTRON PRIME's Safety Cron", OpenCodeAdapter().campaign_cron_instruction({"role": {"role": "lead"}}))

        # 2. Custom team renders routing_summary SSOT (Lane A, 6 Red Lines, Milestone Pulse, specialist blocker)
        self.core.create_team(slug="custom-pod", name="Custom", mission="Verify SSOT")
        self.core.add_role("custom-pod", role="dev", title="Dev", responsibilities="Build")
        for harness in ("antigravity", "claude-code"):
            specs = {s["role"]: s for s in self.core.render_spawn("custom-pod", harness=harness)}
            lead_rc = specs["lead"]["role_context"]
            dev_rc = specs["dev"]["role_context"]
            self.assertIn("team safety cron", lead_rc)
            self.assertIn("re-arm if a new task arrives", lead_rc)
            self.assertIn("Cancel your cron immediately when reporting final completion to your superior", lead_rc)
            self.assertIn("Autonomous Authority (Lane A", lead_rc)
            self.assertIn("Escalate UP Only on the 6 Red Lines", lead_rc)
            self.assertIn("decisions --since 6h", lead_rc)
            self.assertIn("Do **not** doorbell your superior for routine `status` posts", lead_rc)
            self.assertIn("Do **not** arm a recurring cron", dev_rc)
            self.assertIn('--tags "blocker"', dev_rc)
            self.assertIn("never ask PRIME to proxy-execute team scripts", lead_rc)

        # 3. 4 execution blueprints have Active Conductor Leads + non-waivable certification
        for bp in ("coding-light", "ui-studio", "tech-docs", "thought-leadership"):
            slug = f"bp-{bp}"
            self.core.create_team(slug=slug, blueprint=bp, mission=f"Test {bp}")
            lead_spec = self.core.render_spawn(slug, role="lead", harness="antigravity")[0]
            self.assertIn("Active Conductor Supervision", lead_spec["role_context"])
            self.assertIn("non-waivable", lead_spec["role_context"])
            self.assertIn("Early Direction Check", lead_spec["role_context"])
            self.assertIn("Immediate `blocker` Sweep", lead_spec["role_context"])
            self.assertIn("Milestone `status` Pulse", lead_spec["role_context"])

        # 4. 5 blueprints have lateral External Boundary parity
        for bp in ("coding-light", "tech-docs", "thought-leadership", "brainstorm", "brainstorm-deep"):
            slug = f"bp-{bp}" if bp in ("coding-light", "tech-docs", "thought-leadership") else f"lat-{bp}"
            if not self.core.get_team(slug):
                self.core.create_team(slug=slug, blueprint=bp, mission=f"Test {bp}")
            team_agents = (self.root / "ultron" / "hive" / slug / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("may doorbell external teams (parent/child or lateral", team_agents)


if __name__ == "__main__":
    unittest.main()

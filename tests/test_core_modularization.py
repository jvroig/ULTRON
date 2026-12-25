"""Tests for the modularized ultron.core pure-stdlib package architecture."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
CORE_DIR = REPO_ROOT / "ultron" / "core"
CORE_ENTRY = CORE_DIR / "core.py"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import ultron.core.core as core_mod
from ultron.core import adapters as adapters_mod
from ultron.core import constants as constants_mod
from ultron.core import engine as engine_mod
from ultron.core import turn_worker as turn_worker_mod
from ultron.core import utils as utils_mod


SUBMODULES = [
    "ultron.core",
    "ultron.core.constants",
    "ultron.core.fs_io",
    "ultron.core.utils",
    "ultron.core.formatters",
    "ultron.core.turn_worker",
    "ultron.core.adapters",
    "ultron.core.adapters.base",
    "ultron.core.adapters.antigravity",
    "ultron.core.adapters.claude_code",
    "ultron.core.adapters.opencode",
    "ultron.core.adapters.queued_turn",
    "ultron.core.state",
    "ultron.core.projects",
    "ultron.core.blueprints",
    "ultron.core.model_prefs",
    "ultron.core.worktrees",
    "ultron.core.teams",
    "ultron.core.lifecycle",
    "ultron.core.board",
    "ultron.core.decisions",
    "ultron.core.engine",
    "ultron.core.cli_parser",
    "ultron.core.cli",
    "ultron.core.core",
    "ultron.core.web",
]

FORBIDDEN_LEGACY_SYMBOLS = (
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
)


class CoreModularizationTestCase(unittest.TestCase):
    def test_direct_cli_invocation_from_unrelated_cwd_without_pythonpath(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        with tempfile.TemporaryDirectory() as tmpdir:
            for args, expected in [
                (["--skill"], "ULTRON Core CLI"),
                (["--help"], "usage:"),
                (["--root", str(REPO_ROOT), "verify"], "Integrity Verified:"),
            ]:
                with self.subTest(args=args):
                    res = subprocess.run(
                        [sys.executable, str(CORE_ENTRY), *args],
                        cwd=tmpdir,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(res.returncode, 0, f"stderr={res.stderr}\nstdout={res.stdout}")
                    self.assertIn(expected, res.stdout)

    def test_standalone_submodule_imports_in_fresh_subprocesses(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        for mod_name in SUBMODULES:
            with self.subTest(module=mod_name):
                res = subprocess.run(
                    [sys.executable, "-c", f"import importlib; importlib.import_module('{mod_name}')"],
                    cwd=str(REPO_ROOT),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(res.returncode, 0, f"Failed importing {mod_name}: {res.stderr}")

    def test_static_ast_dag_is_acyclic_and_stdlib_only(self) -> None:
        py_files = sorted(CORE_DIR.rglob("*.py"))
        mod_map: dict[str, Path] = {}
        for p in py_files:
            rel_to_core = p.relative_to(CORE_DIR)
            if ".runtime" in rel_to_core.parts:
                continue
            rel = p.relative_to(REPO_ROOT).with_suffix("")
            parts = list(rel.parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            mod_map[".".join(parts)] = p

        edges: dict[str, set[str]] = {m: set() for m in mod_map}
        stdlib_names = sys.stdlib_module_names

        for mod_name, path in mod_map.items():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            pkg_parts = mod_name.split(".")[:-1] if path.name != "__init__.py" else mod_name.split(".")

            def record_import(node: ast.stmt, *, add_edge: bool) -> None:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertTrue(
                            top in stdlib_names or top == "ultron",
                            f"{mod_name} imports non-stdlib module {alias.name}",
                        )
                        if add_edge and alias.name in mod_map and alias.name != mod_name:
                            edges[mod_name].add(alias.name)
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                        target = ".".join(base + ([node.module] if node.module else []))
                    else:
                        target = node.module or ""
                    top = target.split(".")[0]
                    if top:
                        self.assertTrue(
                            top in stdlib_names or top in {"ultron", "core"},
                            f"{mod_name} imports non-stdlib module {target}",
                        )
                    if add_edge:
                        if target in mod_map and target != mod_name:
                            edges[mod_name].add(target)
                        for alias in node.names:
                            cand = f"{target}.{alias.name}" if target else alias.name
                            if cand in mod_map and cand != mod_name:
                                edges[mod_name].add(cand)

            def walk_runtime_top(stmts: list[ast.stmt], *, is_top_scope: bool) -> None:
                for node in stmts:
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        record_import(node, add_edge=is_top_scope)
                    elif isinstance(node, ast.If):
                        is_tc = isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"
                        walk_runtime_top(node.body, is_top_scope=is_top_scope and not is_tc)
                        walk_runtime_top(node.orelse, is_top_scope=is_top_scope)
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        walk_runtime_top(node.body, is_top_scope=False)
                    elif isinstance(node, ast.ClassDef):
                        walk_runtime_top(node.body, is_top_scope=is_top_scope)
                    elif isinstance(node, ast.Try):
                        walk_runtime_top(node.body, is_top_scope=is_top_scope)
                        for handler in node.handlers:
                            walk_runtime_top(handler.body, is_top_scope=is_top_scope)
                        walk_runtime_top(node.orelse, is_top_scope=is_top_scope)
                        walk_runtime_top(node.finalbody, is_top_scope=is_top_scope)

            walk_runtime_top(tree.body, is_top_scope=True)

        # Verify zero cycles via DFS 3-color traversal
        state: dict[str, int] = {}

        def dfs(u: str, stack: list[str]) -> None:
            state[u] = 1
            for v in sorted(edges[u]):
                if state.get(v) == 1:
                    self.fail(f"Circular import detected: {' -> '.join(stack + [v])}")
                if state.get(v, 0) == 0:
                    dfs(v, stack + [v])
            state[u] = 2

        self.assertGreaterEqual(len(mod_map), 25)
        for m in sorted(edges):
            if state.get(m, 0) == 0:
                dfs(m, [m])

    def test_facade_completeness_identity_and_forbidden_legacy_symbols(self) -> None:
        expected_identities = {
            "PRIME_ID": constants_mod.PRIME_ID,
            "ROLE_ID_ENV": constants_mod.ROLE_ID_ENV,
            "ROLE_CONTEXT_FILENAME": constants_mod.ROLE_CONTEXT_FILENAME,
            "ROLE_CONTEXT_IMPORT": constants_mod.ROLE_CONTEXT_IMPORT,
            "SESSIONS_BACKUP_COUNT": constants_mod.SESSIONS_BACKUP_COUNT,
            "ANTIGRAVITY_BRAIN_DIR_ENV": constants_mod.ANTIGRAVITY_BRAIN_DIR_ENV,
            "BG_SESSION_ID_RE": constants_mod.BG_SESSION_ID_RE,
            "now_iso": utils_mod.now_iso,
            "normalize_model": utils_mod.normalize_model,
            "normalize_project_subpath": utils_mod.normalize_project_subpath,
            "swarm_name_for": utils_mod.swarm_name_for,
            "resolve_antigravity_model": utils_mod.resolve_antigravity_model,
            "resolve_opencode_model": utils_mod.resolve_opencode_model,
            "resolve_pi_model": utils_mod.resolve_pi_model,
            "resolve_dsh_model": utils_mod.resolve_dsh_model,
            "resolve_codex_model": utils_mod.resolve_codex_model,
            "HARNESS_ADAPTERS": adapters_mod.HARNESS_ADAPTERS,
            "HarnessAdapter": adapters_mod.HarnessAdapter,
            "AntigravityAdapter": adapters_mod.AntigravityAdapter,
            "ClaudeCodeAdapter": adapters_mod.ClaudeCodeAdapter,
            "OpenCodeAdapter": adapters_mod.OpenCodeAdapter,
            "QueuedTurnAdapter": adapters_mod.QueuedTurnAdapter,
            "resolve_harness": adapters_mod.resolve_harness,
            "drain_turn_worker": turn_worker_mod.drain_turn_worker,
            "_read_turns_log_tail": turn_worker_mod._read_turns_log_tail,
            "UltronCore": engine_mod.UltronCore,
        }
        for name, canonical in expected_identities.items():
            self.assertIs(getattr(core_mod, name), canonical, f"Facade mismatch for {name}")
        self.assertTrue(callable(core_mod.main))

        for legacy in FORBIDDEN_LEGACY_SYMBOLS:
            self.assertFalse(hasattr(core_mod, legacy), f"Forbidden legacy symbol {legacy} present")

    def test_queued_turn_worker_and_watcher_resolve_core_py_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            with mock.patch("subprocess.Popen") as popen_mock:
                popen_mock.return_value = mock.MagicMock()
                core_mod.QueuedTurnAdapter._spawn_worker(tmp / "worker")
                core_mod.QueuedTurnAdapter._ensure_queue_watcher(tmp / "runtime")

        self.assertEqual(popen_mock.call_count, 2)
        spawn_cmd = popen_mock.call_args_list[0].args[0]
        watch_cmd = popen_mock.call_args_list[1].args[0]
        self.assertEqual(spawn_cmd[:3], [sys.executable, str(CORE_ENTRY), "_drain-turn"])
        self.assertEqual(watch_cmd[:3], [sys.executable, str(CORE_ENTRY), "_watch-queues"])
        self.assertNotIn("queued_turn.py", spawn_cmd[1])
        self.assertNotIn("queued_turn.py", watch_cmd[1])

    def test_with_runtime_dir_live_binding_and_fsync_dir_mock_seams(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            adapter = core_mod.QueuedTurnAdapter()
            with core_mod._with_runtime_dir(tmp):
                self.assertEqual(adapter._runtime_dir(), tmp)

            fsync_calls: list[Path] = []
            replace_calls: list[tuple[Path, Path]] = []
            orig_replace = os.replace

            def spy_fsync_dir(p: Path) -> None:
                fsync_calls.append(p)

            def spy_replace(src: Path, dst: Path) -> None:
                replace_calls.append((Path(src), Path(dst)))
                orig_replace(src, dst)

            target_json = tmp / "a.json"
            target_text = tmp / "b.txt"
            with mock.patch.object(core_mod, "_fsync_dir", side_effect=spy_fsync_dir), mock.patch.object(
                core_mod.os, "replace", side_effect=spy_replace
            ):
                core_mod.atomic_write_json(target_json, {"ok": True})
                core_mod.atomic_write_text(target_text, "hello\n")

            self.assertEqual(len(fsync_calls), 2)
            self.assertEqual(len(replace_calls), 2)

    def test_thin_facade_size_and_executable_bit(self) -> None:
        lines = CORE_ENTRY.read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines[0].startswith("#!/usr/bin/env python3"))
        self.assertLessEqual(len(lines), 250)
        self.assertTrue(os.access(CORE_ENTRY, os.X_OK), "ultron/core/core.py must be executable")

    def test_lifecycle_does_not_import_board(self) -> None:
        tree = ast.parse((CORE_DIR / "lifecycle.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn("board", alias.name.split("."))
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn("board", node.module.split("."))

    def test_prompt_charter_byte_budgets(self) -> None:
        # Strict net-negative byte ceilings relative to pre-refactor golden baselines
        # (Leads <= baseline - 400 B, Specialists <= baseline - 1500 B).
        max_golden_bytes = {
            ("antigravity", "api/lead"): 11154 - 400,
            ("antigravity", "api/coder"): 10244 - 1500,
            ("antigravity", "api/reviewer"): 10550 - 1500,
            ("antigravity", "auth/lead"): 13399 - 400,
            ("antigravity", "auth/dev"): 12446 - 1500,
            ("claude-code", "api/lead"): 8278 - 400,
            ("claude-code", "api/coder"): 7724 - 1500,
            ("claude-code", "api/reviewer"): 8008 - 1500,
            ("claude-code", "auth/lead"): 8886 - 400,
            ("claude-code", "auth/dev"): 8286 - 1500,
            ("opencode", "api/lead"): 11389 - 400,
            ("opencode", "api/coder"): 10480 - 1500,
            ("opencode", "api/reviewer"): 10781 - 1500,
            ("opencode", "auth/lead"): 13489 - 400,
            ("opencode", "auth/dev"): 12534 - 1500,
        }
        golden_dir = REPO_ROOT / "tests" / "golden"
        seen: set[tuple[str, str]] = set()
        for harness in ("antigravity", "claude-code", "opencode"):
            specs = json.loads((golden_dir / f"render_spawn_{harness}.json").read_text(encoding="utf-8"))
            for sp in specs:
                key = (harness, sp["agent_id"])
                seen.add(key)
                actual = len(sp["role_context"].encode("utf-8"))
                self.assertLessEqual(
                    actual,
                    max_golden_bytes[key],
                    f"{key} role_context byte budget exceeded: {actual} > {max_golden_bytes[key]}",
                )
        self.assertEqual(seen, set(max_golden_bytes.keys()))
        prime_bytes = (CORE_DIR / "ULTRON_PRIME.md").stat().st_size
        self.assertLessEqual(prime_bytes, 26000, f"ULTRON_PRIME.md exceeded 26000 B: {prime_bytes}")

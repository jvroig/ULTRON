# HLD & Technical Specification: Modularize `ultron/core/core.py` into Pure-Stdlib Package

**Team:** `core-modularize` | **Thread:** `t-20261208-3f5dc559` | **Branch:** `ultron/core-modularize`  
**Worktree:** `/Users/jvroig/Dev/ULTRON/ultron/core/.runtime/worktrees/core-modularize`  
**Baseline Verified:** `python3 -W error -m unittest discover -s tests` → **140 tests OK** (42.9s)

---

## 1. Architecture & Proposed Module Layout

Split `ultron/core/core.py` (~9,912 lines) into cohesive, pure-Python 3.10+ stdlib modules under `ultron/core/`, keeping `ultron/core/core.py` executable (`chmod +x`, `#!/usr/bin/env python3`) as a thin entrypoint and 100% backward-compatible import facade.

```text
ultron/core/
├── __init__.py              # Lightweight package marker (docstring only; zero eager imports)
├── constants.py             # Layer 0 (~140L): Path constants, regexes, enums, env vars, HARNESS_TOOLS, PRIME_ONLY_COMMANDS
├── fs_io.py                 # Layer 1 (~75L):  _fsync_dir, atomic_write_json, atomic_write_text, append_jsonl_event
├── utils.py                 # Layer 1 (~325L): ID/time helpers, templating, model resolvers, slug/subpath/agent validation, guideline detection, tag/paging helpers
├── formatters.py            # Layer 2 (~450L): All format_* functions, render_view_with_spill
├── turn_worker.py           # Layer 2 (~310L): _ACTIVE_RUNTIME_DIR, _with_runtime_dir, get_active_runtime_dir, drain_turn_worker, watch_turn_queues, _read_turns_log_tail
├── adapters/
│   ├── __init__.py          # Layer 3 (~65L):  HARNESS_ADAPTERS, resolve_harness, resolve_harness_or_blank, harness_adapter + class re-exports
│   ├── base.py              # Layer 2 (~175L): HarnessAdapter base class + _role_worktrees_from_specs
│   ├── antigravity.py       # Layer 3 (~330L): AntigravityAdapter
│   ├── claude_code.py       # Layer 3 (~400L): ClaudeCodeAdapter
│   ├── opencode.py          # Layer 3 (~440L): OpenCodeAdapter
│   └── queued_turn.py       # Layer 3 (~760L): QueuedTurnAdapter, PiAdapter, DshAdapter, CodexAdapter
├── state.py                 # Layer 4 (~425L): StateBase (__init__, path helpers, _lock, sessions.json R/W + rolling backups, _scan_state_unlocked, _get_descendant_slugs)
├── projects.py              # Layer 4 (~460L): ProjectsMixin (_format_project_context_block, project scan, CRUD, linking, descendants)
├── blueprints.py            # Layer 4 (~195L): BlueprintsMixin (_load_blueprint_dir, list/get/save_blueprint)
├── model_prefs.py           # Layer 4 (~320L): ModelPrefsMixin (validation, prefs CRUD, provider CRUD)
├── worktrees.py             # Layer 4 (~300L): WorktreesMixin (_git_run, worktree plan/preflight/provision/rollback/teardown)
├── teams.py                 # Layer 4 (~700L): TeamsMixin (register_prime, create_team, add_role, set_*, get/list teams & agents, set_campaign, directory)
├── lifecycle.py             # Layer 4 (~750L): LifecycleMixin (render_spawn, activate_*, spawn_team, stop_team, probe_liveness, doorbell, prepare_disable, disable_*, remove_team)
├── board.py                 # Layer 4 (~900L): BoardMixin (visibility, JSONL thread folding, thread CRUD, export, tag filtering/listing, paged search, status, reclassify)
├── decisions.py             # Layer 4 (~480L): DecisionsMixin (JSONL decision folding, log/review/get/list_decisions, tag filtering/listing, paging)
├── engine.py                # Layer 5 (~180L): UltronCore class composition + verify() + get_stats()
├── cli_parser.py            # Layer 5 (~770L): AGENT_HELP_FOOTER, SKILL_QUICK_REFERENCE, build_parser()
├── cli.py                   # Layer 6 (~1060L): main(argv=None) CLI dispatcher (lazy-imports ultron.core.web on `ui`)
├── core.py                  # Layer 7 (~160L): Thin executable entrypoint + sys.path bootstrap + 100% backward-compatible import facade
└── web.py                   # (Unchanged) Mission Control HTTP server (imports PRIME_ID, UltronCore, now_iso from ultron.core.core)
```

---

## 2. Strict Unidirectional Dependency DAG (Zero Circular Imports)

```text
Layer 0: constants
Layer 1: fs_io (stdlib only)
         utils -> constants
Layer 2: formatters -> constants, fs_io
         turn_worker -> constants, fs_io, utils
         adapters.base -> constants, utils
Layer 3: adapters.antigravity -> constants, utils, adapters.base
         adapters.claude_code -> constants, fs_io, utils, adapters.base
         adapters.opencode -> constants, utils, adapters.base
         adapters.queued_turn -> constants, fs_io, utils, turn_worker, adapters.base
         adapters.__init__ -> constants, adapters.{base,antigravity,claude_code,opencode,queued_turn}
Layer 4: state -> constants, fs_io, utils, adapters
         projects -> constants, fs_io, utils
         blueprints -> constants, fs_io, utils
         model_prefs -> constants, fs_io, utils, adapters
         worktrees -> constants, utils
         teams -> constants, fs_io, utils, adapters
         lifecycle -> constants, fs_io, utils, turn_worker, adapters
         board -> constants, fs_io, utils, formatters
         decisions -> constants, fs_io, utils
Layer 5: engine -> Layer 4 mixins, constants, fs_io, utils, adapters
         cli_parser -> constants, adapters
Layer 6: cli -> constants, utils, turn_worker, adapters, engine, formatters, cli_parser
         (lazy-imports ultron.core.web inside `ui` handler)
Layer 7: core (facade + __main__) -> Layers 0..6
```

**Verified DAG invariants:**
- `board.py` calls `format_thread_markdown`; placing `formatters.py` at Layer 2 keeps this edge strictly downward.
- Every `UltronCore` reference in `adapters/*` is a type annotation only (`from __future__ import annotations`, guarded under `if TYPE_CHECKING:`). Zero runtime dependency from `adapters/` to `engine.py`.
- `ultron/core/__init__.py` contains ONLY a module docstring (no eager imports), so importing any leaf module (`ultron.core.constants`, `ultron.core.web`, etc.) never triggers full package loading or import cycles.

---

## 3. Mandatory Architectural Invariants & Critical Seams

### Invariant 1: Zero External Dependencies
- Pure Python 3.10+ stdlib only across every new and modified module. No third-party packages.

### Invariant 2: Direct Script Invocation from ANY `cwd` Without `PYTHONPATH`
1. **Top-level `sys.path` bootstrap in `ultron/core/core.py`:**
   Before any `from ultron.core...` import, `core.py` runs:
   ```python
   _REPO_ROOT = str(Path(__file__).resolve().parents[2])
   if _REPO_ROOT not in sys.path:
       sys.path.insert(0, _REPO_ROOT)
   ```
   Placing this at module top-level (not only inside `if __name__ == "__main__":`) ensures BOTH direct CLI runs (`python3 /abs/path/to/ultron/core/core.py --skill` from `/tmp`) AND script-relative fallback imports (`python3 /abs/path/to/ultron/core/web.py` falling back to `from core import ...`) succeed with zero `PYTHONPATH`.
2. **Entrypoint resolution in `QueuedTurnAdapter`:**
   - `CORE_DIR` in `ultron/core/constants.py` is `Path(__file__).resolve().parent` (which resolves to `<repo>/ultron/core`).
   - `QueuedTurnAdapter._spawn_worker` and `QueuedTurnAdapter._ensure_queue_watcher` MUST invoke `str(CORE_DIR / "core.py")` — NEVER `str(Path(__file__).resolve())` (which would point to `adapters/queued_turn.py` and fail!).

### Invariant 3: 100% Backward-Compatible Facade & `mock.patch` Seam Preservation
Every symbol imported or patched by `tests/test_ultron_core.py`, `tests/test_ultron_web.py`, `tests/render_spawn_fixture.py`, and `ultron/core/web.py` MUST remain importable from `ultron.core.core`, with every `mock.patch` seam preserved verbatim:
1. **`os` module seam (`test_atomic_write_json_parent_dir_fsync`):**
   - `ultron/core/core.py` imports `os` (`import os`), and `ultron/core/fs_io.py` imports `os` and invokes `os.replace`, `os.open`, `os.fsync`, `os.close` via the module attribute (NEVER `from os import replace`). Because `os` is a singleton stdlib module, `mock.patch.object(core_mod.os, "replace"|"open"|"fsync", ...)` intercepts calls inside `fs_io.py` automatically.
2. **`_fsync_dir` seam (`test_atomic_write_json_parent_dir_fsync`):**
   - `test_ultron_core.py:1769-1772` patches `mock.patch.object(core_mod, "_fsync_dir", side_effect=spy_fsync_dir)` and calls `core_mod.atomic_write_json(target, {"ok": True})`.
   - `fs_io.atomic_write_json` and `fs_io.atomic_write_text` MUST accept an optional keyword-only parameter `_fsync_dir_fn: Optional[Callable[[Path], None]] = None` (defaulting to `fs_io._fsync_dir`).
   - `ultron/core/core.py` re-exports `_fsync_dir` and defines thin facade wrappers:
     ```python
     def atomic_write_json(target_path: Path, data: Any) -> None:
         return _fs_io.atomic_write_json(target_path, data, _fsync_dir_fn=_fsync_dir)

     def atomic_write_text(target_path: Path, text: str) -> None:
         return _fs_io.atomic_write_text(target_path, text, _fsync_dir_fn=_fsync_dir)
     ```
     This guarantees `mock.patch.object(core_mod, "_fsync_dir", ...)` is honored when calling `core_mod.atomic_write_json` / `atomic_write_text`, with zero `sys.modules` hacks.
3. **`_ACTIVE_RUNTIME_DIR` mutable global seam (`turn_worker.py` <-> `queued_turn.py`):**
   - `turn_worker.py` owns `_ACTIVE_RUNTIME_DIR: Optional[Path] = None`, `_with_runtime_dir(runtime_dir)`, and `get_active_runtime_dir() -> Optional[Path]`.
   - `queued_turn.py` MUST read the active runtime dir via `turn_worker.get_active_runtime_dir()` (NEVER `from ..turn_worker import _ACTIVE_RUNTIME_DIR`, which would snapshot `None` by value!).
4. **Adapter class identity seam:**
   - `core.py` re-exports the exact class objects `HarnessAdapter`, `AntigravityAdapter`, `ClaudeCodeAdapter`, `OpenCodeAdapter`, `QueuedTurnAdapter`, `PiAdapter`, `DshAdapter`, `CodexAdapter`, and `HARNESS_ADAPTERS` from `ultron.core.adapters`. Thus `mock.patch("ultron.core.core.QueuedTurnAdapter._spawn_worker")` and `mock.patch.object(OpenCodeAdapter, ...)` patch the live class objects directly.
5. **`UltronCore` method seam:**
   - `UltronCore` composes all Layer 4 mixins via standard Python MRO inheritance, so `mock.patch.object(self.core, "probe_liveness", ...)` and all direct attribute accesses (`self.core.runtime_dir`, `self.core.model_preferences_file`, etc.) work identically.
6. **Lazy `web.serve` import seam:**
   - `cli.py`'s `ui` command preserves the lazy `from ultron.core.web import serve as web_serve` (with `except ImportError: from web import serve as web_serve`) inside `main()`, keeping `mock.patch("ultron.core.web.serve", ...)` intact.
7. **Forbidden legacy symbols MUST NOT exist on `ultron.core.core`:**
   - `LEGACY_MODEL_ALIASES`, `MODEL_TIERS`, `VALID_MODELS`, `DEFAULT_MODEL_TIER`, `CLAUDE_MODEL_FOR_TIER`, `OPENCODE_MODEL_TIER_ENVS`, `PI_MODEL_TIER_ENVS`, `DSH_MODEL_FOR_TIER`, `DSH_MODEL_TIER_ENVS`, `CODEX_MODEL_FOR_TIER`, `CODEX_MODEL_TIER_ENVS`, `ANTIGRAVITY_MODEL_FOR_TIER` (verified by `test_legacy_tier_tables_and_aliases_removed`).

### Invariant 4: Clean DAG / 1:1 HPP Portability
- Preserve standard `ULTRON` / `Ultron` / `ultron` naming throughout all new modules so mechanical port to `TheHousePartyProtocol` (`HPP`/`Hpp`/`hpp`) remains 1:1.
- No hardcoded machine-specific or repo-specific paths.

### Invariant 5: Verification & New Tests
- All **140 existing unit tests** (`tests/test_ultron_core.py`, `tests/test_ultron_web.py`) and golden fixtures (`tests/golden/`) MUST pass **unmodified** under `python3 -W error -m unittest discover -s tests`.
- Add a new focused test module `tests/test_core_modularization.py` covering:
  1. Direct CLI invocation (`--skill`, `--help`, `verify`, `stats`) via `python3 /abs/path/to/ultron/core/core.py ...` from an unrelated `cwd` (`/tmp` / `tempfile.TemporaryDirectory()`) with `PYTHONPATH` stripped.
  2. Standalone fresh-subprocess import of EVERY submodule under `ultron.core` (and `ultron.core.adapters.*`) verifying zero `ImportError` and zero circular imports regardless of import order.
  3. Facade parity: every public/tested symbol imported from `ultron.core.core` resolves to the exact canonical object from its owning submodule, and forbidden legacy symbols remain absent.
  4. `QueuedTurnAdapter._spawn_worker` and `_ensure_queue_watcher` spawn `str(CORE_DIR / "core.py")` (verified via `mock.patch("subprocess.Popen")`), never `adapters/queued_turn.py`.
  5. `_with_runtime_dir` + `QueuedTurnAdapter._runtime_dir()` cross-module live binding (ensuring `_ACTIVE_RUNTIME_DIR` is not stale/copied by value).
  6. `ultron.core.core.atomic_write_json` / `atomic_write_text` honoring `mock.patch.object(core_mod, "_fsync_dir", ...)` and `mock.patch.object(core_mod.os, "replace", ...)`.

### Invariant 6: Documentation Updates
- Update `docs/ARCHITECTURE.md` with the new modular `ultron/core/` package layout and module responsibilities (while preserving existing CLI examples using `python3 ultron/core/core.py`).
- Update `ultron/core/README.md` §1 Directory & Storage Architecture to document the new `ultron/core/` submodules and `core.py` thin entrypoint/facade.
- Update `INTERNAL_DEV/2026-12-04_Herdr_vs_ULTRON_HPP_Analysis.md` §5 #6 (`Modularize core.py`) to `[DONE]`, describing the implemented `ultron/core/` module layout and test baseline.

---

## 4. Project Guidelines & Incremental Commit Plan

Per `AGENTS.md` and Prime's directive:
- Work exclusively in `/Users/jvroig/Dev/ULTRON/ultron/core/.runtime/worktrees/core-modularize` on branch `ultron/core-modularize`.
- **DO NOT run `git push`** (Prime audits, merges, and pushes).
- **Every commit MUST pass:**
  1. `python3 -W error -m unittest discover -s tests`
  2. `python3 ultron/core/core.py verify`
- Keep working trees clean and virgin state intact (do NOT create `ultron/core/model_preferences.json`, `ultron/core/projects/`, or `ultron/core/decisions/` in the repo).

### Planned Small Verified Commits
1. `docs: add core modularization HLD specification` (`docs/CORE_MODULARIZATION_SPEC.md`) *(if Lead approves adding spec doc; otherwise start at Commit 1 below)*
2. `refactor(core): extract constants, fs_io, utils, and formatters modules` (`__init__.py`, `constants.py`, `fs_io.py`, `utils.py`, `formatters.py`, wired into `core.py`)
3. `refactor(core): extract turn_worker and harness adapters subpackage` (`turn_worker.py`, `adapters/{__init__,base,antigravity,claude_code,opencode,queued_turn}.py`, fixing `_spawn_worker`/`_ensure_queue_watcher` to `CORE_DIR / "core.py"`, wired into `core.py`)
4. `refactor(core): extract UltronCore domain mixins and engine composition` (`state.py`, `projects.py`, `blueprints.py`, `model_prefs.py`, `worktrees.py`, `teams.py`, `lifecycle.py`, `board.py`, `decisions.py`, `engine.py`, wired into `core.py`)
5. `refactor(core): extract cli_parser and cli dispatcher; convert core.py to thin facade` (`cli_parser.py`, `cli.py`, slim executable `core.py` with `sys.path` bootstrap)
6. `test(core): add modularization, standalone CLI, DAG, and facade parity tests` (`tests/test_core_modularization.py`)
7. `docs: update architecture, core README, and analysis for modular ultron/core package` (`docs/ARCHITECTURE.md`, `ultron/core/README.md`, `INTERNAL_DEV/2026-12-04_Herdr_vs_ULTRON_HPP_Analysis.md`)

---

## 5. Numbered Testable Acceptance Criteria

- **AC-1 (Zero External Deps):** Every `.py` file under `ultron/core/` imports exclusively Python 3.10+ stdlib modules and internal `ultron.core.*` modules.
- **AC-2 (Unmodified Existing Suite):** All 140 existing tests in `tests/test_ultron_core.py` and `tests/test_ultron_web.py` (including golden fixtures) pass unmodified under `python3 -W error -m unittest discover -s tests`, and `git diff tests/test_ultron_core.py tests/test_ultron_web.py tests/golden/` is empty.
- **AC-3 (CLI Verification):** `python3 ultron/core/core.py verify` exits `0` with zero integrity errors and zero warnings under `-W error`.
- **AC-4 (Direct Script Invocation from Unrelated CWD):** Running `python3 /abs/path/to/ultron/core/core.py --skill`, `--help`, and `verify` from a temporary directory outside the repo with `PYTHONPATH` unset exits `0` and produces expected output.
- **AC-5 (Worker Entrypoint Resolution):** `QueuedTurnAdapter._spawn_worker` and `QueuedTurnAdapter._ensure_queue_watcher` invoke `[sys.executable, str(CORE_DIR / "core.py"), "_drain-turn"|"_watch-queues", ...]` (never `adapters/queued_turn.py`).
- **AC-6 (Facade Completeness & Identity):** Every symbol imported from `ultron.core.core` by `tests/test_ultron_core.py`, `tests/test_ultron_web.py`, `tests/render_spawn_fixture.py`, and `ultron/core/web.py` is importable from `ultron.core.core`, and all 12 legacy tier symbols remain absent.
- **AC-7 (Mock & Global Seam Preservation):** `mock.patch.object(core_mod.os, "replace"|"open"|"fsync")`, `mock.patch.object(core_mod, "_fsync_dir")`, `mock.patch("ultron.core.core.QueuedTurnAdapter._spawn_worker")`, `mock.patch("ultron.core.web.serve")`, and `_with_runtime_dir` -> `QueuedTurnAdapter._runtime_dir()` all pass.
- **AC-8 (Zero Circular Imports / Clean DAG):** Importing every submodule in `ultron/core/` and `ultron/core/adapters/` individually in a fresh Python interpreter succeeds with exit code `0`, and static AST import inspection confirms strictly acyclic downward edges.
- **AC-9 (Thin Facade Size & Executable Bit):** `ultron/core/core.py` is executable (`-rwxr-xr-x`), has `#!/usr/bin/env python3`, and is a thin facade/entrypoint (~120–220 lines) with no business logic remaining inline.
- **AC-10 (New Modularization Test Suite):** `tests/test_core_modularization.py` exists and passes under `python3 -W error -m unittest discover -s tests`.
- **AC-11 (Documentation Updated):** `docs/ARCHITECTURE.md`, `ultron/core/README.md`, and `INTERNAL_DEV/2026-12-04_Herdr_vs_ULTRON_HPP_Analysis.md` (§5 #6 marked `[DONE]`) accurately reflect the implemented module layout.
- **AC-12 (Git & Virgin-State Hygiene):** All commits are small, logical, verified commits on `ultron/core-modularize`, working tree is clean (`git status` clean), no `git push` was run, and no lazy state files (`model_preferences.json`, `projects/`, `decisions/`) were created in the repo.

# Implementation Plan: Per-Role Harness & Model Overrides

- **Date:** 2026-11-29
- **Status:** Implemented (2026-11-29 — 102/102 unit tests passing with `-W error`)
- **Prerequisite (Complete):** All three harnesses (`antigravity`, `claude-code`, `opencode`) now have `launches_from_cli = True` (`60c8fa3`..`a8c9378`), enabling single-phase CLI spawning and teardown across mixed-harness teams with zero two-phase `awaiting_prime` complexity.

---

## 1. Goal & Motivation

Enable a **single flat ULTRON team** (including turnkey blueprints like `coding-light`, `ui-studio`, `brainstorm`) to mix roles across multiple independent harnesses and quota/compute pools — for example:
- `lead` → `antigravity` (`gemini-4-hydrogen-medium`) — Antigravity quota
- `spec` / `qa` → `claude-code` (`sonnet`) — Claude Code subscription quota
- `dev` → `opencode` (`llamacpp/qwen3.5-9b`) — local GPU (zero quota / free)

While keeping the common single-harness case effortless via clean **team → role inheritance**:
- Setting `--harness` and `--model` on the team sets the default for **all roles** in that team.
- Per-role overrides are strictly optional (`add-role --harness ... --model ...`, `set-harness <team> --role <role> <harness>`, `set-model <team> --role <role> <model>`).

---

## 2. Inheritance & Manifest Design

### 2.1 Resolution Precedence
1. **Harness:**
   `role.json["harness"]` (if non-empty) → `team.json["harness"]` (if non-empty) → explicit `--harness` / `$ULTRON_HARNESS` / Prime's registered harness.
2. **Model:**
   `role.json["model"]` (if non-empty) → `team.json["default_model"]` → `DEFAULT_MODEL_TIER` (`"medium"`).

### 2.2 Manifest & State Fields
- **`role.json`:** Optional `"harness"` key (omitted when inheriting team harness; validated against `HARNESS_ADAPTERS` when present).
- **`_scan_state_unlocked()`:**
  - Validate `raw_r_harness = str(raw_r.get("harness") or "").strip()`.
  - Expose `"configured_harness": raw_r_harness or team_harness` and `"raw_harness": raw_r_harness` on each `role_obj` (keeping `"harness"` equal to the active runtime session harness for 100% backwards compatibility with existing callers/tests).
  - Resolve `r_model = normalize_model(raw_r.get("model") or model, f"'{r_manifest}'")` so clearing a role's model (`""` or omitted) cleanly inherits `team["default_model"]`.

### 2.3 CLI Surface
- **`add-role`:** Add optional `--harness <antigravity|claude-code|opencode>` (defaults to `""` = inherit team harness).
- **`set-harness <team> [<harness>] [--role <role>] [--clear]`:**
  - Without `--role`: sets/clears `team.json["harness"]` (existing behavior; requires team to be stopped).
  - With `--role <role>`: sets/clears `roles/<role>/role.json["harness"]` (requires team to be stopped; `--clear` or omitted `<harness>` resets the role to inherit `team.json["harness"]`).
- **`set-model <team> [<model>] [--role <role>] [--clear]`:**
  - Without `--role`: updates `team.json["default_model"]` and all roles in the team (existing behavior).
  - With `--role <role>`: updates `roles/<role>/role.json["model"]`; `--clear` removes the override so the role inherits `team.json["default_model"]`.

---

## 3. Mixed-Harness Team Lifecycle (`render_spawn`, `spawn_team`, `stop_team`, `doorbell`)

### 3.1 `render_spawn()` (Per-Role Adapter Resolution + Mixed-Team Doorbell Rule)
- Resolve each role's effective harness:
  - If an explicit `harness` argument is passed to `render_spawn(..., harness=...)` AND the role has no explicit `raw_harness` override (or `--force-harness` is not set?):
    - **Rule:** Role override (`raw_harness`) > Team harness (`team["harness"]`) > caller's fallback `harness` (`resolve_harness(...)`). *(When `render-spawn --harness <h>` is called explicitly on a team whose roles have no per-role harness overrides, all roles render for `<h>`, preserving 100% of existing golden & contract tests!)*
- Detect `team_is_mixed = len({effective_harness(r) for r in team["roles"]}) > 1`.
- **Intra-team doorbell routing when `team_is_mixed` is True:**
  - `antigravity` and `opencode` already use `core.py doorbell <target> "<msg>" --from <you>` for all wakes.
  - For `claude-code` roles inside a mixed-harness team, override `doorbell_call` in `render_role_context()` to also use `core.py doorbell <target> "<msg>" --from <you>` (so a Claude Code `spec`/`qa` never tries to `SendMessage` an Antigravity `lead` or OpenCode `dev`).
  - For single-harness `claude-code` teams (`team_is_mixed == False`), keep native `SendMessage` unchanged (zero golden-fixture drift!).
- Tag every rendered spec with `"harness": adapter.name`.

### 3.2 `spawn_team()` (Single-Phase Multi-Harness Launch & Cross-Harness Rollback)
Because all three adapters (`antigravity`, `claude-code`, `opencode`) have `launches_from_cli = True`:
1. Render all specs for the team (each tagged with `"harness"`).
2. Group specs by `sp["harness"]` (preserving lead-first order within each group).
3. **Single-harness fast path** (`len(groups) == 1`): delegate directly to `adapter.spawn(self, team, specs)` (100% identical to today).
4. **Mixed-harness path** (`len(groups) > 1`):
   - **Upfront preflight across ALL involved harnesses before launching any role:**
     - Validate `workspace_mode != "branch"` (none of the 3 CLI harnesses support `branch`).
     - `claude-code`: check `refuse_suppressing_memory_files`, `ROLE_CONTEXT_IMPORT`, and `check_auth_expiry`.
     - `opencode`: resolve all OpenCode role models (`resolve_opencode_model`) and `check_health()`.
     - `antigravity`: verify `live_daemon_env()`.
   - **Launch each harness group** (lead's harness group first so `lead` is bound before or alongside specialists; activate each role with its own `"harness"` in `.runtime/sessions.json` via `activate_team(..., role_harnesses={r: h, ...})`).
   - **Cross-harness rollback on failure:** If harness group B fails after group A already launched roles, stop any already-launched `claude-code` / `opencode` sessions and leave the team `disabled` (restoring `archived` state if ephemeral) before raising `RuntimeError`.
   - Return `{"harness": "mixed", "harnesses": sorted(groups), "team_slug": ..., "status": "active", "sessions": [...], "next_steps": []}`.

### 3.3 `stop_team()` (Multi-Harness Teardown & `--cascade`)
- Remove the old `if len(recorded) > 1: raise ValueError(...)` restriction!
- Group `plan["agents_to_kill"]` by each agent's recorded `"harness"` in `.runtime/sessions.json`.
- For each harness group: stop its sessions (without calling `disable_team` until ALL groups finish cleanly).
- Merge `stop_failures` and `missing_session_ids` across all groups; if `not stop_failures`, call `core.disable_team(clean_team, cascade=cascade)` once at the end.
- Return `{"harness": single_or_mixed, "harnesses": sorted(groups), "status": "disabled" | "partial_stop", ...}`.

### 3.4 `probe_liveness()` & `doorbell()`
- **Already per-agent by harness!** Zero changes needed to `probe_liveness()` or `doorbell()`.

### 3.5 `activate_team()`
- Add optional `role_harnesses: Optional[Mapping[str, str]] = None` parameter alongside `harness: str = ""` so mixed-harness `spawn_team()` binds every role's individual harness in one atomic write to `.runtime/sessions.json`.

---

## 4. Incremental Commit Breakdown

1. **Commit 1 — `feat(core): add per-role harness inheritance and CLI overrides (add-role, set-harness, set-model)`**
   - Add `raw_harness` / `configured_harness` to `_scan_state_unlocked()`, `add-role --harness`, `set-harness --role [--clear]`, `set-model --role --clear`, and `activate_team(..., role_harnesses=...)`.
   - Add unit tests for inheritance, overrides, clearing, and validation.
   - Verify `unittest` green → commit & push.
2. **Commit 2 — `feat(core): support mixed-harness render-spawn, spawn-team, and stop-team`**
   - Update `render_spawn()` (per-role adapter resolution + mixed-team `core.py doorbell` rule for Claude Code roles + `"harness"` key on specs).
   - Update `spawn_team()` (upfront multi-harness preflight, per-harness launch, cross-harness rollback) and `stop_team()` (per-harness teardown + `--cascade` across harnesses).
   - Update `render-spawn` CLI human formatter to dispatch per-spec on `s["harness"]`.
   - Verify `unittest` green (existing golden fixtures & contract tests untouched and passing!) → commit & push.
3. **Commit 3 — `test(core): add end-to-end mixed-harness single-team lifecycle tests`**
   - Test a single `coding-light` team mixing `antigravity` (`lead` on `gemini-4-hydrogen-medium`) + `claude-code` (`spec`/`qa` on `sonnet`) + `opencode` (`dev` on `llamacpp/qwen3.5-9b`):
     - `spawn-team` launches all 4 roles across all 3 harnesses in one step
     - `liveness` probes all 3 harnesses and reports all 4 roles `alive`
     - `doorbell` wakes every role across harnesses
     - Mixed-team `role_context` instructs Claude Code roles to use `core.py doorbell` (not `SendMessage`)
     - Rollback on mid-spawn failure cleans up already-launched sessions across harnesses
     - `stop-team` (and `stop-team --cascade` across mixed parent/child teams) stops all 3 harnesses cleanly
   - Verify `unittest` green → commit & push.
4. **Commit 4 — `docs: document per-role harness & model overrides in HARNESSES.md, ARCHITECTURE.md, and ULTRON_PRIME.md`**
   - Document per-role `--harness` / `set-harness --role` / `set-model --role` inheritance and the 3-pool `coding-light` example.
   - Mark this plan implemented, verify `unittest` green → commit & push.

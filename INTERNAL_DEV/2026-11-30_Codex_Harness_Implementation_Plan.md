# Implementation Plan: OpenAI Codex CLI Harness (`codex`)

- **Date:** 2026-11-30
- **Status:** Implemented, Unit-Tested & Live Subscription E2E Verified (Phase 3 Complete — `codex-cli 0.172.0`, ChatGPT `--device-auth`, `gpt-5.6-terra` & `gpt-6-luna`)
- **Prerequisite Findings:** [2026-11-30_Codex_Harness_Findings.md](2026-11-30_Codex_Harness_Findings.md)
- **Smoke-Test Verified:** `npx -y @openai/codex` (`codex-cli 0.172.0` — verified `codex exec --help` and `codex exec resume --help`)

---

## 1. Smoke-Test Findings Incorporated

1. **Exact Verified Flag Placement (`codex-cli 0.172.0`):**
   - `codex exec` accepts `-C/--cd`, `-s/--sandbox`, `--add-dir`, `-m/--model`, `-c/--config`, `--json`, `--skip-git-repo-check`.
   - `codex exec resume [OPTIONS] <SESSION_ID> [PROMPT]` accepts `-m/--model`, `-c/--config`, `--json`, `--skip-git-repo-check` — while `-C/--cd`, `-s/--sandbox`, and `--add-dir` belong on the `codex exec` root (or are inherited from the original session).
   - **Design:** Place `-C`, `-s`, and `--add-dir` on `codex exec` (boot turn), and on `resume` pass `codex exec --json -m <model> -c approval_policy="never" --skip-git-repo-check resume <thread_id> <prompt>`.
2. **Deterministic `thread_id` Capture (`codex-rs/exec/src/exec_events.rs`):**
   - First JSONL line emitted by `codex exec --json` is `{"type": "thread.started", "thread_id": "<uuid>"}`.
   - `_drain-turn` captures `thread_id` from `thread.started` into `meta.json["external_session_id"]` and uses it on every subsequent `resume` turn.

---

## 2. `CodexAdapter` Specification (Built on `QueuedTurnAdapter`)

- **Harness Name:** `"codex"`
- **Binary Discovery:** `ULTRON_CODEX_BIN` env var, falling back to `shutil.which("codex")`.
- **Auth:** Uses existing ChatGPT subscription login (`codex login` → `~/.codex/auth.json` / `$CODEX_HOME`) or `CODEX_API_KEY` / `OPENAI_API_KEY`.
- **Tool Mapping (`HARNESS_TOOLS["codex"]`):**
  `shell="shell"`, `read="read_file"`, `write="apply_patch"`, `edit="apply_patch"`, `grep="rg"`, `find="find"`, `doorbell="shell"`.
- **Model Resolution (`resolve_codex_model`):**
  - `"inherit"` → `None` (omit `-m`, follows `~/.codex/config.toml` default).
  - Tier defaults (`CODEX_MODEL_FOR_TIER`, overridable via `ULTRON_CODEX_MODEL_{SMALL,MEDIUM,LARGE}`):
    - `small -> gpt-5.1-codex-mini` (or `o4-mini` / env override)
    - `medium -> inherit` (uses account's default Codex model)
    - `large -> gpt-5.2-codex` (env-overridable)
  - Supports optional `:<effort>` suffix (e.g. `gpt-5.2-codex:high` → `-m gpt-5.2-codex -c model_reasoning_effort="high"`).
- **Sandbox & Read-Only Strategy:**
  - Always passes `-c approval_policy="never"` and `--skip-git-repo-check` so headless turns never prompt or fail in non-git temp dirs.
  - Normal role (`read_only=False`): `-C <target_repo_abs> -s workspace-write` + (`--add-dir <ultron_root>` when `target_repo_abs != ultron_root`).
  - Read-only role (`read_only=True`): when `target_repo_abs != ultron_root`, sets `-C <ultron_root> -s workspace-write` (without `--add-dir <target_repo_abs>`), using OS-level Landlock/Seatbelt to physically block writes to `<target_repo_abs>` while allowing `core.py` writes inside `<ultron_root>`.
- **System Prompt Delivery:**
  - Writes `<role_dir>/role_context.generated.md` and directs the role to read it in the boot prompt (avoids OS `ARG_MAX` limits and stays consistent with Antigravity/Claude/DSH).

---

## 3. QA & Verification Plan (Live Test Deferred)

1. Unit tests with a fake `codex` executable (`ULTRON_CODEX_BIN`):
   - `render-spawn` spec structure (`codex exec --json`, `-C`, `-s workspace-write`, `--add-dir`, `-m`, `-c model_reasoning_effort=...`, `-c approval_policy="never"`, read-only vs read-write `-C` scoping).
   - `resolve_codex_model()` tier defaults, `inherit`, explicit IDs, and `model:effort` splitting.
   - Full `spawn-team` → `thread.started` JSONL capture → queued `doorbell` (`codex exec ... resume <thread_id>`) → `probe` → `stop-team` + rollback.
   - Multi-harness team combining `codex` + `pi` + `dsh` (and existing harnesses).
2. Golden fixture: `tests/golden/render_spawn_codex.json`.
3. `python3 -W error -m unittest discover -s tests` passing 100%.
4. **Deferred:** Live E2E test with `codex login` (ChatGPT subscription) — clearly marked in `docs/HARNESSES.md`.

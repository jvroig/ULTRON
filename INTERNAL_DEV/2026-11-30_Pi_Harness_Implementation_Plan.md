# Implementation Plan: Pi Harness (`pi`)

- **Date:** 2026-11-30
- **Status:** Implemented & Unit-Tested (Phase 3 Complete)
- **Prerequisite Findings:** [2026-11-30_Pi_Harness_Findings.md](2026-11-30_Pi_Harness_Findings.md)
- **Smoke-Test Verified:** `npx -y @earendil-works/pi-coding-agent` (`v0.74.2` on Node `v22.15.1`, plus `v1.7.0` docs on Node `>=22.19`)

---

## 1. Smoke-Test Findings Incorporated

1. **Cross-Version Session Continuity (`0.74.x` and `1.x`):**
   - `pi --session-id` was introduced in `1.x`, while `0.74.x` only has `--session-dir` + `--continue` / `--session`.
   - **Design:** Give each spawned Pi role its own isolated `--session-dir <worker_dir>/pi_sessions`.
     - **Turn 1 (boot):** `pi --session-dir <dir> --mode json ... <boot_prompt>` creates the role's session inside `<dir>`.
     - **Turn 2+ (doorbells):** `pi --session-dir <dir> --continue --mode json ... <doorbell_msg>` resumes that exact session.
   - Works identically on **both** `0.74.x` and `1.x`, requires zero stdout UUID scraping, and lets `spawn-team` return immediately.

---

## 2. Shared Queued-Turn Engine (`QueuedTurnAdapter`)

Because Pi, DeepSeekHarness (`dsh`), and Codex (`codex`) all use persistent on-disk sessions + one-shot headless turns rather than an always-on idle daemon, implement a reusable pure-stdlib `QueuedTurnAdapter(HarnessAdapter)` base class in `ultron/core/core.py`:

- **Worker Directory:** `<runtime_dir>/turn_workers/<session_id>/`
  - `meta.json` — role config (`harness`, `agent_id`, `session_id`, `cwd`, `boot_cmd`, `resume_cmd`, `env_overrides`, `boot_done`, `external_session_id`, `session_id_keys`)
  - `queue/` — atomically written numbered JSON message files (`<seq>-<rand>.json`)
  - `worker.lock` — `fcntl.flock` exclusive lock serializing all turns for this role (zero concurrent-resume races)
  - `worker.pid` — PID of the active detached `_drain-turn` worker (own process group via `start_new_session=True`)
  - `turns.log` — append-only stdout/stderr log for debugging
- **Internal Subcommand (`core.py _drain-turn <worker_dir>`):**
  - Acquires `LOCK_EX | LOCK_NB` on `worker.lock`; exits 0 immediately if another worker is already draining.
  - Writes its PID to `worker.pid`, drains queued messages one-by-one in sorted filename order, invokes `boot_cmd` on first turn (capturing `external_session_id` from JSONL stdout if configured) and `resume_cmd` on subsequent turns, marks `boot_done = True`, removes processed queue files, and exits cleanly when the queue is empty (0 idle RAM).
- **Liveness (`probe`):**
  - `meta.json` missing → `gone`
  - `worker.pid` alive → `alive` (`working`)
  - `meta.json` present and `worker.pid` not running → `alive` (`idle (turn-based)`)
- **Hard Stop (`stop_roles` / `rollback_roles`):**
  - Clears `queue/`, sends `SIGTERM` to the active worker's process group (`os.killpg`), and removes `<worker_dir>`.

---

## 3. `PiAdapter` Specification

- **Harness Name:** `"pi"`
- **Binary Discovery:** `ULTRON_PI_BIN` env var, falling back to `shutil.which("pi")`.
- **Tool Mapping (`HARNESS_TOOLS["pi"]`):**
  `shell="bash"`, `read="read"`, `write="write"`, `edit="edit"`, `grep="grep"`, `find="find"`, `doorbell="bash"`.
- **Model Resolution (`resolve_pi_model`):**
  - `"inherit"` → omit `--model` (uses Pi's configured default model).
  - Generic tiers (`small`, `medium`, `large`) → check `ULTRON_PI_MODEL_{SMALL,MEDIUM,LARGE}` env vars; if unset, fail loud with clear guidance (same fail-loud pattern as `OpenCodeAdapter`, since Pi is multi-provider).
  - Explicit models (e.g. `anthropic/claude-sonnet-4-5:high`, `sonnet:medium`, `openai/gpt-5`) → passed verbatim via `--model <value>`.
- **Read-Only Enforcement:**
  - When `read_only=True`: pass `--tools read,bash,grep,find,ls` (removes `edit` and `write` at the harness level while preserving `bash` for `core.py` board commands).
- **System Prompt Delivery:**
  - Writes `<role_dir>/role_context.generated.md` and passes `--append-system-prompt <role_context_path>`.
- **Launch Commands:**
  - **Boot:** `[pi_bin, "--session-dir", pi_sessions_dir, "--mode", "json", "--append-system-prompt", role_context_path, *model_args, *tool_args, "--", "<prompt>"]`
  - **Resume:** `[pi_bin, "--session-dir", pi_sessions_dir, "--continue", "--mode", "json", "--append-system-prompt", role_context_path, *model_args, *tool_args, "--", "<prompt>"]`
- **Env Hygiene:** Strips `ANTIGRAVITY_*`, `CLAUDE_CODE_*`, `ULTRON_AGENT_ID`; sets `ULTRON_HARNESS=pi`.

---

## 4. QA & Verification Plan

1. Unit tests with a fake `pi` executable (`ULTRON_PI_BIN`):
   - `render-spawn` spec structure (boot/resume args, `--append-system-prompt`, `--tools` on read-only vs read-write, `--model`).
   - `resolve_pi_model()` tier fail-loud, env override, `inherit`, and explicit `provider/model:thinking`.
   - Full `spawn-team` → queued `doorbell` (including concurrent doorbells serialized in order) → `probe` (`alive`) → `stop-team` (hard `SIGTERM` + cleanup).
   - Mixed-harness team combining `pi` with existing harnesses + rollback on failure.
2. Golden fixture: `tests/golden/render_spawn_pi.json`.
3. `python3 -W error -m unittest discover -s tests` passing 100%.

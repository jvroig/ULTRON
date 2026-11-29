# Harness Research & Findings: OpenAI Codex CLI (`codex`)

- **Date:** 2026-11-30
- **Goal:** Evaluate OpenAI Codex CLI (`@openai/codex`, [openai/codex](https://github.com/openai/codex)) as a supported ULTRON harness with subscription authentication.
- **Verdict:** **SUPPORTED (High Confidence — Tentative Implementation; Live Testing Deferred Until Account Available)**
- **Version Evaluated:** `@openai/codex` `v0.172.0` (`openai/codex` `main`)

---

## 1. Overview & Runtime Requirements

OpenAI Codex CLI is a mature, native Rust coding agent distributed via npm (`@openai/codex` `v0.172.0`). It supports full headless execution (`codex exec`), native session resumption (`codex exec resume`), structured JSONL streaming, OS-level sandboxing (Linux Landlock/seccomp, macOS Seatbelt), and ChatGPT subscription authentication.

- **Installation:** `npm install -g @openai/codex` (wraps a prebuilt native Rust binary; works on current Node `v22.15.1` without Node 24).
- **Binary:** `codex` (overridable in ULTRON via `ULTRON_CODEX_BIN`).

---

## 2. Authentication & Model Support

- **ChatGPT Subscription Auth (Primary Goal):**
  - `codex login` authenticates via browser/device OAuth against a ChatGPT Plus, Pro, Team, or Enterprise subscription and stores credentials in `~/.codex/auth.json` (respecting `CODEX_HOME`).
  - Works seamlessly in headless `codex exec` runs without requiring a separate pay-as-you-go API key.
- **API Key Fallback:** Also supports `CODEX_API_KEY` / `OPENAI_API_KEY` for CI/headless runners.
- **Local OSS Providers:** Supports `--oss` (`--local-provider ollama|lmstudio`) for local open-weight models.
- **Model & Reasoning Selection (Verified in `codex-rs/utils/cli/src/shared_options.rs` & `codex-rs/exec/src/cli.rs`):**
  - `-m, --model <model>` (global flag, accepted on both `codex exec` and `codex exec resume`).
  - `-c model_reasoning_effort=<low|medium|high|xhigh>` via `CliConfigOverrides` (`-c key=value`).

---

## 3. Session Persistence, Headless Execution & ULTRON Fit

### Verified CLI Surface (`codex-rs/exec/src/cli.rs`, `shared_options.rs`, `exec_events.rs`)
1. **Initial Boot Turn:**
   ```bash
   codex exec --json \
     -C <workspace_dir> \
     -m <model> \
     --sandbox workspace-write \
     --add-dir <ultron_root> \
     -c approval_policy="never" \
     --skip-git-repo-check \
     "<boot_prompt>"
   ```
2. **Deterministic `thread_id` Capture (`codex-rs/exec/src/exec_events.rs`):**
   - The very first JSONL event emitted by `codex exec --json` is:
     ```json
     {"type": "thread.started", "thread_id": "<uuid>"}
     ```
   - ULTRON reads stdout line-by-line during spawn until `thread.started` arrives (milliseconds, before model inference finishes), persists `thread_id` into `.runtime/sessions.json`, and returns immediately while the boot turn continues in the background!
3. **Doorbell Turn (`resume`):**
   ```bash
   codex exec --json \
     --add-dir <ultron_root> \
     -m <model> \
     resume <thread_id> \
     "<doorbell_message>"
   ```
   - `codex exec resume <SESSION_ID> <PROMPT>` inherits the original session's working directory and sandbox configuration automatically (`inherit_exec_root_options`), while keeping `-m/--model` global.
4. **System Prompt Delivery:**
   - Role context is written to `<role_dir>/role_context.generated.md` and referenced in the boot prompt (or optionally passed via `-c developer_instructions=...`; file-based delivery avoids OS `ARG_MAX` limits on large multi-charter prompts and stays uniform with Antigravity and Claude Code).
5. **Sandboxing & `read_only` Nuance (Critical Edge Case):**
   - Codex's `--sandbox read-only` uses OS-level Landlock/Seatbelt to block **all** filesystem writes — which would prevent a read-only ULTRON role (`spec`, `qa`, `reviewer`) from running `python3 ultron/core/core.py reply` (writing to `ultron/core/threads/*.jsonl`)!
   - **Solution:**
     - For normal coding roles (`read_only=False`): `-C <target_repo_abs> --sandbox workspace-write --add-dir <ultron_root>` (writable in both target repo and ULTRON HQ).
     - For read-only roles (`read_only=True`): when `<target_repo_abs>` is external to `<ultron_root>`, set `-C <ultron_root> --sandbox workspace-write` (without adding `<target_repo_abs>` as writable!) so OS sandboxing **physically prevents writes to `<target_repo_abs>`** while still permitting `core.py` writes inside `<ultron_root>`! When targeting ULTRON HQ itself, keep `--sandbox workspace-write` with prompt-level read-only constraints.
6. **Queued-Turn Runtime:**
   - Plugs directly into ULTRON's shared serialized **Queued-Turn Runner** (`fcntl.flock` + `.runtime/queues/<team>/<role>/`), giving non-blocking doorbells, zero concurrent-resume races, and hard `SIGTERM` kill.

---

## 4. Tentative Status & Verification Plan

Per Commander instructions (no OpenAI/Codex account available yet):
- **Phase 2 (Smoke Test):** We can install `@openai/codex` (or test `npx @openai/codex --help` / `codex exec --help` / `codex exec resume --help`) **without an account** to empirically verify every single CLI flag on the exact installed binary!
- **Phase 3 (Implementation & QA):** Implement `CodexAdapter` cleanly with full mock-binary unit tests (testing spawn, `thread.started` capture, queued doorbells, mixed-harness team lifecycle, rollback, and hard stop) + golden fixture, while explicitly marking **live subscription E2E testing as deferred** in `docs/HARNESSES.md` until an account is linked (`codex login`).

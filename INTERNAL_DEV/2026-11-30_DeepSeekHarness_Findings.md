# Harness Research & Findings: DeepSeek Harness (`dsh`)

- **Date:** 2026-11-30
- **Goal:** Evaluate DeepSeek Harness ([deepseek.com/en/harness](https://www.deepseek.com/en/harness/), `@deepseek-ai/dsh`, [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness)) as a supported ULTRON harness.
- **Verdict:** **SUPPORTED WITH CAVEATS (Developer Preview — CLI & Config Volatility)**
- **Version Evaluated:** `@deepseek-ai/dsh` `v0.2.2-rc.5` (`master` branch)

---

## 1. Overview & Runtime Requirements

DeepSeek Harness (`dsh`) is an open-source, plugin-based ("everything is a plugin", powered by Cordis) agent harness developed by DeepSeek AI. Its README explicitly flags:

> *"DeepSeek Harness is in developer preview and iterating rapidly. **THERE WILL BE COMPATIBILITY-BREAKING CHANGES.**"*

- **Installation Options:**
  1. **Node.js / npm:** `npx @deepseek-ai/dsh` or `npm install -g @deepseek-ai/dsh` — **requires Node.js >= 24.9.0** (`engines.node: ">=24.9.0"`). *(Local host currently has Node `v22.15.1`.)*
  2. **Python SDK wheel (bundled native runtime):** `pip install deepseek-harness-sdk` (Python >= 3.10) — bundles a matching native runtime wheel and the `dsh` CLI command with **no system Node.js required**.
- **Binary:** `dsh` (overridable in ULTRON via `ULTRON_DSH_BIN`).

---

## 2. Authentication & Model Support

- **Primary Auth:** API-key driven (`DEEPSEEK_API_KEY`, plus optional `DEEPSEEK_BASE_URL` for custom gateways or self-hosted OpenAI-compatible servers).
- **Third-Party Providers:** Ships built-in provider adapters (`anthropic`, `openai`, `moonshotai`, `zai`, custom OpenAI-compatible APIs) configured in `$DSH_HOME` (`~/.dsh`) via `dsh web` or profile YAML/patch overlays. Credentials are stored in `$DSH_HOME/.credentials.yaml` or read from environment variables.
- **Important CLI Gap (Model Selection):**
  - Verified directly from `docs/cli-help.md` (`dsh --profile headless --help`): **`dsh headless` does NOT expose a `--model` CLI flag or `--system-prompt` CLI flag.**
  - Model/provider overrides in `dsh` are controlled either by the profile's saved configuration in `$DSH_HOME` or via `--patch <path>` (a YAML Cordis patch-list overlay applied after the profile layer).

---

## 3. Session Persistence, Headless Modes & ULTRON Fit

`dsh` ships five profiles (`web`, `headless`, `acp`, `sdk`, `sdk-minimal`). For ULTRON:

### Verified `dsh --profile headless` Flags (`docs/cli-help.md`)
```text
Usage: dsh --profile headless [options] [task...]

Options:
  --json                      write newline-delimited run events to stdout
  --session-id <id>           adopt the persisted Session with this id; an unknown id is an error
  --permission-mode <preset>  select a configured permission preset for this task, including on resume
  --approval-policy <policy>  set approval behavior after selecting the permission preset ("ask", "never")
  --add-dir <path>            allow an additional physical absolute directory under workspace-write (repeatable)
```

### Key Findings for ULTRON Integration
1. **Create-then-Resume Session Lifecycle (Unlike Pi):**
   - Passing `--session-id <id>` with an unknown ID is an **error** in `dsh headless`.
   - Therefore, on initial boot ULTRON must run `dsh --profile headless --json ...` **without** `--session-id`, parse the created `session_id` from the JSONL event stream, record it in `.runtime/sessions.json`, and pass `--session-id <captured_id>` on all subsequent doorbells.
2. **Permissions & External Repo Sandboxing (Strong Point):**
   - `--approval-policy never` ensures headless ULTRON roles never hang waiting for interactive approval.
   - `--permission-mode workspace-write --add-dir <ultron_root>` cleanly allows a role working inside an external `--target-repo` to run `python3 ultron/core/core.py` and write to `ultron/core/threads/`.
   - For `read_only=True` roles, `--permission-mode read-only` would block `core.py` thread writes; we should test whether `--permission-mode workspace-write` scoped with `cwd=<ultron_root>` + prompt-level read-only on `<target_repo>` (or `--add-dir`) works cleanly.
3. **System Prompt Delivery:**
   - No `--system-prompt` flag in `dsh headless`; role context is delivered via `<role_dir>/role_context.generated.md` referenced in the boot prompt (identical to `AntigravityAdapter` and `ClaudeCodeAdapter`).
4. **Per-Role Model Override:**
   - Because `dsh headless` lacks `--model`, either:
     - Rely on the configured profile model when `model == "inherit"`, and
     - Investigate during Phase 2 smoke testing whether a tiny generated `--patch <role_dir>/dsh_model.patch.yml` reliably overrides the model per role (or fail-loud if unsupported in `0.2.2-rc.5`).
5. **Queued-Turn Runtime:**
   - Like Pi and Codex, `dsh headless` is turn-based, so it plugs directly into ULTRON's shared serialized **Queued-Turn Runner** (`fcntl.flock` + `.runtime/queues/<team>/<role>/`), giving non-blocking doorbells and hard `SIGTERM` stop.

---

## 4. Risks & Smoke-Test Checklist (Phase 2)

1. **Runtime Install:** Test installing `dsh` cleanly (preferring `pip install deepseek-harness-sdk` in an isolated venv to avoid requiring Node >= 24.9.0 on host).
2. **JSONL Session ID Capture:** Run `dsh --profile headless --json` against a local OpenAI-compatible endpoint (`DEEPSEEK_BASE_URL` or mock) to verify the exact JSON event key that carries `session_id`.
3. **Resume Verification:** Pass `--session-id <captured_id>` on a second `dsh --profile headless --json` invocation and confirm context continuity.
4. **Model Patch Test:** Test `dsh --profile headless --dump-default-config` to see if `--patch` cleanly supports per-role model overrides.
5. **Preview Stability Warning:** Document clearly in `docs/HARNESSES.md` that `dsh` is `0.2.2-rc.5` developer preview and subject to upstream CLI/schema changes.

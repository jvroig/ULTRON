# Harness Research & Findings: Pi (`pi.dev`)

- **Date:** 2026-11-30
- **Goal:** Evaluate Pi ([pi.dev](https://pi.dev/), `@earendil-works/pi-coding-agent`) as a supported ULTRON harness.
- **Verdict:** **SUPPORTED (High Confidence — Cleanest Fit)**
- **Version Evaluated:** `@earendil-works/pi-coding-agent` `v1.7.0` ([earendil-works/pi](https://github.com/earendil-works/pi))

---

## 1. Overview & Runtime Requirements

Pi is a minimal, extensible terminal-based coding agent built by Earendil (`@earendil-works/pi-coding-agent`). It ships lean defaults (`read`, `bash`, `edit`, `write`, `grep`, `find`, `ls`) and explicitly skips built-in sub-agents/plan modes in favor of composability — making it a natural philosophical match for ULTRON's harness-agnostic orchestration.

- **Installation:**
  - Recommended standalone installer (pins dependencies and installs Node.js if needed):
    `curl -fsSL https://pi.dev/install.sh | sh`
  - Or via npm: `npm install -g --ignore-scripts @earendil-works/pi-coding-agent`
- **Node.js Requirement:** Requires **Node.js >= 22.19**. *(Note: local host currently has `v22.15.1`, so `install.sh` or a Node 22.19+ upgrade is needed for live runs.)*
- **Binary:** `pi` (overridable in ULTRON via `ULTRON_PI_BIN`).

---

## 2. Authentication & Model Support

- **Subscriptions & OAuth:** Supports interactive `/login` and CLI `pi auth login <provider>` for provider subscriptions (e.g., Claude Pro/Max, ChatGPT Plus/Pro, GitHub Copilot).
- **API Keys:** Recognizes standard provider env vars (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, etc.) plus `--api-key <key>`.
- **Local Models:** First-class support for local `llama.cpp`, Ollama, and custom OpenAI-compatible providers (`packages/coding-agent/docs/llama-cpp.md`, `custom-provider.md`).
- **Model Selection CLI:**
  - `--model <pattern>` accepts `provider/id` and an optional `:<thinking>` suffix (e.g. `--model anthropic/claude-sonnet-4-5:high`, `--model sonnet:medium`).
  - `--provider <name>` restricts lookup to one provider.
  - `--thinking <level>` sets `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `max`.
  - `--list-models [search]` lists available models.

---

## 3. Session Persistence, Headless Modes & ULTRON Fit

Pi provides two headless integration surfaces:

| Mode | Command | Lifecycle | ULTRON Fit |
|---|---|---|---|
| **One-shot Print / JSON + Persistent Session** | `pi --session-id <id> --session-dir <dir> --mode json <prompt>` | Runs one turn, persists to JSONL session tree, exits cleanly | **Best fit** — zero idle RAM, deterministic `--session-id` (create-or-resume!), trivial `SIGTERM` kill, works with ULTRON's serialized turn queue |
| **Long-lived RPC Mode** | `pi --mode rpc --session-id <id> --session-dir <dir>` | Long-lived subprocess speaking JSONL over stdin/stdout | Overkill — would require ULTRON to host a persistent bridge daemon per role |

### Key Verified Capabilities (`packages/coding-agent/docs/cli.md`)
1. **Deterministic Create-or-Resume Session IDs:**
   - `--session-id <id>` *"Opens the current directory's existing session with the ID, or creates it otherwise. IDs accept letters, numbers, `.`, `_`, and `-` (must start and end with a letter or number)."*
   - Combined with `--session-dir <dir>` (e.g. `<ultron_root>/.runtime/pi-sessions/<team>/<role>`), ULTRON does **not** need to scrape a generated UUID on boot — the session ID is 100% deterministic!
2. **Native System Prompt Injection:**
   - `--append-system-prompt <path>` appends `<role_dir>/role_context.generated.md` directly to Pi's lean system prompt without losing Pi's built-in tool instructions.
3. **Tool Allowlisting (`read_only` Enforcement):**
   - `-t, --tools <list>` replaces default tools (`read,bash,edit,write`).
   - For ULTRON `read_only=True` roles, passing `--tools read,bash,grep,find,ls` **removes `edit` and `write` at the harness level** while preserving `bash` so the role can still run `python3 ultron/core/core.py reply` and `doorbell`.
   - Note: Pi has no OS-level filesystem sandbox (it runs with the invoking user's permissions); containerization (Docker/Gondolin/OpenShell) is documented for hard OS isolation.
4. **Trust & Offline Hygiene:**
   - `-na, --no-approve` or `-nc, --no-context-files` can be evaluated during smoke testing so untrusted project configs never stall headless runs.

---

## 4. Concurrency & Reactive Doorbell Architecture

Because Pi's `--mode json` / `--print` mode is turn-based rather than an idle daemon:
- **Spawning (`spawn-team`):** Writes `role_context.generated.md`, binds deterministic `session_id` in `.runtime/sessions.json`, enqueues the boot prompt into the role's turn queue, and launches a detached background turn worker (returns immediately).
- **Doorbells (`core.py doorbell`):** Appends the doorbell message to `.runtime/queues/<team>/<role>/` and ensures a detached turn worker is running under a per-role `fcntl.flock` lock. Concurrent doorbells are safely serialized one turn at a time against `--session-id <id>` with zero session-file race conditions.
- **Liveness (`status` / `liveness`):** Checks both active turn worker PID and persisted session directory/file presence (`idle` when session exists and no turn is running; `working` when a turn worker PID is alive).
- **Hard Stop (`stop-team`):** Clears pending queue items, sends `SIGTERM` to any active turn worker PID, and unlinks the session binding.

---

## 5. Risks & Smoke-Test Checklist (Phase 2)

1. Verify `pi --version` and `--help` after installing via `pi.dev/install.sh` (or Node >= 22.19).
2. Verify `pi --session-id <id> --session-dir <dir> --mode json --append-system-prompt <file> --tools read,bash,grep,find,ls` creates and resumes a session cleanly across two consecutive invocations (using a local `llama-server` or configured provider).
3. Verify behavior when `pi` is invoked with `cwd=<target_repo_abs>` while reading `role_context.generated.md` and running `core.py` in `<ultron_root>`.
4. Confirm exact exit codes and JSONL event lines on success vs auth/model error.

# Evaluation: Antigravity Python SDK (`google-antigravity`) vs `agentapi`, Claude Code, and OpenCode

- **Date:** 2026-11-29
- **Status:** Rejected as `AntigravityAdapter` replacement (keep `agentapi new-conversation` / `send-message`). Retained as a reference ADR in case a separate headless/API-billed/LiteRT 4th harness (`antigravity-sdk`) is ever desired.
- **SDK Version Evaluated:** `google-antigravity` `v0.1.24` ([google-antigravity/antigravity-sdk-python](https://github.com/google-antigravity/antigravity-sdk-python))

---

## 1. Decision Summary

**Decision:** Do **not** migrate ULTRON's `antigravity` harness from `agentapi` to the Antigravity Python SDK (`google-antigravity`).

**Primary Dealbreaker — No Antigravity Subscription Support:**
Direct inspection of `google/antigravity/connections/local/local_connection.py` (lines 249–280) confirms that `LocalAgentConfig` / `localharness` only accepts two cloud endpoint types:
1. `types.GeminiAPIEndpoint` (`GEMINI_API_KEY`, pay-as-you-go AI Studio / Gemini API)
2. `types.VertexEndpoint` (GCP `project`/`location` ADC or Vertex AI Express `api_key`)
3. Any other endpoint raises `ValueError("Unrecognized endpoint type")`.

Separately, `LiteRTAgentConfig` and `LocalOpenAIAgentConfig` support local offline models (`.litertlm` checkpoints and local OpenAI-compatible servers such as Ollama/vLLM/llama-server).

There is **no consumer OAuth (`oauth-personal`) or Antigravity Pro/Ultra subscription authentication** in the Python SDK, nor can a `GEMINI_API_KEY` be minted against an Antigravity subscription quota (the monthly AI Studio credit perk included with AI Pro/Ultra is a small capped API credit, not the Antigravity subscription pool). The SDK also cannot access Antigravity-hosted third-party models such as `claude-opus-5-5-*` or `claude-sonnet-5-5-*`.

By contrast, `agentapi` connects directly to the user's live Antigravity App/IDE daemon (`hub_*.json`), using the full Antigravity subscription quota and full model roster with zero external Python dependencies.

---

## 2. Four-Way Harness Comparison

| Dimension | Antigravity (`agentapi`, current) | Antigravity Python SDK (`google-antigravity`) | Claude Code (`claude --bg`) | OpenCode (`opencode serve`) |
|---|---|---|---|---|
| **Auth & Billing** | Antigravity App OAuth subscription (Pro/Ultra) | `GEMINI_API_KEY`, Vertex AI (ADC/key), or local models — **no App subscription** | Claude subscription (`claude login`) or `ANTHROPIC_API_KEY` | Any provider API key or local server (`llama-server`, Ollama, vLLM) |
| **Model Roster** | Full Antigravity App roster (Gemini 4 Argon/Neon/Hydrogen, Claude 5.5, GPT-OSS) | Gemini API / Vertex models (default `gemini-4-hydrogen`), local `.litertlm` (Gemma 4), local OpenAI-compat | Anthropic Claude models (`haiku`, `sonnet`, `opus`, explicit IDs) | Any configured provider (`provider/model`) + local LLMs |
| **Runtime Architecture** | Existing Antigravity App/IDE daemon (`hub_*.json`) | Go `localharness` subprocess over WebSockets, owned by a Python `asyncio` process | Detached background `claude --bg` OS process per role | Connect-only HTTP client to external `opencode serve` daemon |
| **UI Visibility** | **Yes** — conversations appear live in Antigravity sidebar | **No** — headless only | **No** (terminal logs / JSONL) | Optional (OpenCode TUI / Web UI attached to same server) |
| **Headless / Server / CI** | **No** (requires Antigravity App running locally) | **Yes** (fully standalone headless) | **Yes** | **Yes** (Docker / remote HTTP) |
| **Dependencies in ULTRON** | Zero (stdlib + `agentapi` binary) | `pip install google-antigravity` + ULTRON-maintained worker daemon | Zero (stdlib + `claude` CLI) | Zero (stdlib `urllib.request`) |
| **Spawn & Liveness** | `agentapi new-conversation` / `get-conversation-metadata` | ULTRON daemon spawns `Agent(config)` / tracks `agent.is_idle` + PID | `claude --bg` / `ps` PID check | `POST /session` / `GET /session/{id}` |
| **Doorbell Delivery** | `agentapi send-message <uuid> <msg>` | Local HTTP/Unix-socket RPC into ULTRON daemon → `agent.chat(msg)` | Headless `claude` CLI wake / socket | `POST /session/{id}/prompt_async` |
| **Hard Stop / Kill** | **No** (soft stop doorbell only) | **Yes** — `agent.cancel()` + `__aexit__` deterministically reaps `localharness` | **Yes** (`SIGTERM` / kill PID) | **Yes** (`POST /session/{id}/abort` + `DELETE /session/{id}`) |
| **Read-Only Enforcement** | Prompt-level only | **Hard runtime-enforced** (`CapabilitiesConfig(enabled_tools=BuiltinTools.read_only())` + `policies`) | CLI flags / prompt-level | **Hard runtime-enforced** (`PermissionRuleset` deny `edit`/`bash`) |
| **Workspace Sandboxing** | Prompt-level + App workspace | **Hard runtime-enforced** (`workspaces=[repo_abs]` + canonical path traversal normalization) | `--cwd` / worktree | `directory` query param + `external_directory` permission |
| **System Prompt Delivery** | File-based (`role_context.generated.md`) | **Native** `system_instructions` + `inline_skills` | File-based (`role_context.generated.md`) | **Native** `system` field / file-based |
| **Budgets, Hooks & Telemetry** | None programmatic | `BudgetConfig`, `CompactionConfig`, `RetryConfig`, `usage_metadata`, `@hooks.pre_turn`, `@hooks.on_tool_error`, custom Python tools | Basic CLI output | Provider/server logs |

---

## 3. Strengths of the Python SDK (What It Would Have Solved)

Had subscription auth been available, the Python SDK cleanly addresses every technical limitation of `agentapi`:
1. **Deterministic Hard Stop / Kill:** `agent.cancel()` and exiting `async with Agent(config)` terminate and reap `localharness` subprocesses and close transports cleanly (hardened in `v0.1.24`). `agentapi` currently has no `kill` or `archive` subcommand.
2. **Runtime-Enforced Read-Only & Workspace Boundaries:** `BuiltinTools.read_only()`, declarative `policies` (`allow`/`deny`), and automatic `workspaces` path enforcement with traversal normalization (`ToolCall.canonical_path`).
3. **True Headless / CI / Server Execution:** No desktop app or `hub_*.json` required.
4. **Native Local Model Execution:** `LiteRTAgentConfig` (on-device `.litertlm` / Gemma 4 with vision & KV prefix caching) and `LocalOpenAIAgentConfig(...).lightweight()` for Ollama/vLLM/llama-server.
5. **First-Class Observability & Custom Tools:** Native token/cost tracking (`usage_metadata`), budgets, compaction thresholds, lifecycle hooks, and Python-callable tools.

---

## 4. Operational Trade-offs Beyond Billing

Even setting aside the subscription dealbreaker, adopting the Python SDK would introduce two non-trivial costs:
1. **ULTRON Would Need to Host Its Own Daemon:** Unlike `agentapi` (Antigravity App daemon), `claude --bg` (detached OS process), and `opencode serve` (external HTTP server), the SDK is an in-process Python library whose `Agent` terminates when the Python script exits. Because `ultron/core/core.py` is a short-lived CLI, ULTRON would need to ship and supervise a persistent background Python daemon (holding `dict[agent_id, Agent]` in an `asyncio` event loop with a local HTTP/Unix-socket doorbell endpoint and `save_dir` + `conversation_id` session persistence).
2. **External Dependencies & Loss of UI Visibility:** Breaks `core.py`'s pure-stdlib zero-dependency design (`pip install google-antigravity`, `pydantic`, compiled Go `localharness` wheel) and loses live conversation visibility in the Antigravity desktop sidebar.

---

## 5. Future Revisit Criteria

Re-evaluate adding an optional **4th harness (`antigravity-sdk`)** — alongside, not replacing, `antigravity` (`agentapi`) — only if:
- Google adds `oauth-personal` / subscription auth to `antigravity-sdk-python`, **or**
- A specific workload explicitly requires API-billed / Vertex AI headless Antigravity workers (e.g., CI pipelines, strict runtime read-only sandboxing, or on-device LiteRT Gemma 4 execution without OpenCode).

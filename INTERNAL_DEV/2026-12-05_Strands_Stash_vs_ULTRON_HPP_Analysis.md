# Comparative Technical Report & Roadmap: AWS Strands Stash vs. ULTRON / HPP

- **Date:** 2026-12-05
- **Primary Sources Audited:**
  - **Strands Stash:** [`strands-agents/stash`](https://github.com/strands-agents/stash) (`v0.1.0`, HEAD commit `d2de98fba4345284281092560f797ddce5f58e86`, `Apache-2.0`, 16-crate Rust workspace)
  - **ULTRON / HPP:** `/home/jvroig/Dev/ULTRON` (`10f4bfb`, `main`, `MIT`) and `/home/jvroig/Dev/TheHousePartyProtocol` (`6e63abd`, `main`, `MIT`)

---

## 1. Executive Summary & TL;DR Verdict

### TL;DR Verdict
**Strands Stash and ULTRON / HPP are complementary layers, not competitors — and Stash validates ULTRON's core "files over prompt-stuffing" bet while exposing high-leverage context-hygiene primitives ULTRON does not yet have.**

- **Strands Stash** (*"Give your agent its context as files"*) is an **Apache-2.0 Rust daemon + CLI + stdio MCP server** that projects external/heavy context sources (Amazon Bedrock AgentCore Memory, AgentCore Gateway / Bedrock KBs, web search, AWS Context, arbitrary MCP servers, and custom plugins) into a **bounded local directory of Markdown/JSON files**. Its signature engineering contribution is **progressive disclosure** (lossless JSON tabular compaction up to 20K chars, spill-to-disk + preview past 20K chars), **budgeted session-start digests** (`MAX_CONTEXT_BYTES`), **structured compaction-surviving notes** (`Key facts / Workflows / Decisions / Diagnosis`), and **strict ownership/safety invariants** (`projection.json` SHA-256 manifest, never-exit-2 hooks, never-calling-a-model).
- **ULTRON / HPP** is a **zero-dependency, zero-daemon, Git-native Python organizational orchestration and governance plane** (`ultron-prime` → Layer-1..N Leads → flat specialist peers) across **6 CLI-spawnable harnesses** (`antigravity`, `claude-code`, `opencode`, `pi`, `dsh`, `codex`), with per-team Git worktrees (`workspace_mode: branch`), visibility-scoped JSONL threads (`personal` / `team` / `--with-team` / `global`), Prime Decisions Ledger, centralized single-spawner governance, harness-enforced `--read-only` critics, and reactive doorbells.

### Strategic Takeaway
1. **Do NOT adopt Stash's daemon or AWS/Bedrock coupling** — ULTRON's zero-daemon, pure-Git simplicity is a major operational advantage.
2. **DO borrow Stash's runtime context-control primitives** directly into pure-Python `core.py` (while **not** stuffing static spawn-time digests into agent charters):
   - **Progressive disclosure on `core.py view` / `search` / `list`** (`--tail N`, `--summary`, and automatic spill-to-file preview when thread output exceeds a threshold).
   - **Structured `personal` lesson template** (mirroring Stash's 4-section schema: `Key facts / Workflows / Decisions / Diagnosis` with evidence/revisit metadata) and *(tentative Tier 2)* **Team Artifact Stash** (`ultron/hive/<team>/artifacts/` or `.runtime/stash/<team>/`) so bulky test logs, traces, and diffs stop bloating `threads/*.jsonl`.
   - **Optional zero-coupling Stash interop** (`--stash-dir <path>` on `create-team` / `set-stash`) for teams that already run a Strands Stash mount for Bedrock/MCP sources.

---

## 2. What is Strands Stash? (Architecture Deep-Dive)

### Workspace & Stack (`Cargo.toml`, `docs/user/how-it-works.md`)
Strands Stash is a **16-crate Rust workspace** (`resolver = "3"`) distributed as prebuilt Linux (`x86_64`/`arm64`) and Apple Silicon macOS binaries via `npm`, `pipx`/`uv`, or `install.sh`:
- **Core crates:** `stash-cli`, `stash-daemon`, `stash-core` (`hydrate`, `index`, `eviction`, `expiry`, `read_detection`, `search`, `write`), `stash-config`, `stash-persistence`, `stash-prompts`, `stash-sync`, `stash-path`, `stash-backend`, `stash-telemetry`.
- **Pluggable backends (`crates/backends/`):** `agentcore-memory`, `gateway` (Bedrock KBs, web search, AWS Context), `mcp` (local stdio or remote MCP servers), `plugin` (Python plugin SDK), and `local` (daemon-local structured notes).

### Three-Layer Architecture
```text
Harness (Claude Code / Codex / Kiro / Strands SDK)
  ├── Steering block (<!-- BEGIN/END strands-stash --> in CLAUDE.md / AGENTS.md)
  ├── Hooks (SessionStart digest, PostToolUse, Stop/TurnEnd capture — NEVER exit 2)
  └── Optional `stash mcp NAME` stdio server (returns preview, writes full result to mount)
        │
        ▼ (Unix domain socket: /tmp/stash-control/control.sock)
Local Stash Daemon (1 daemon → N mounts, liveness = daemon.lock)
  ├── Mount tree (/tmp/stash/):
  │     ├── _sources/*.md                 # Self-describing guide per source
  │     ├── agentcore-memory/<src>/       # Hydrated memory records by namespace
  │     ├── mcp/<src>/_tools/*.json       # One JSON schema file per tool
  │     ├── mcp/<src>/_tools_results/     # Full tool-call outputs on disk
  │     └── local/memories/               # Structured agent notes (never evicted)
  ├── Bounded LRU cache (cache_max_bytes >= 10 MB; single file <= 25% of budget)
  ├── Durable write-back queue (mounts/<name>/writers/ + redrive on failure)
  └── Projection ownership manifest (projection.json with SHA-256 per owned file)
        │
        ▼
Sources (AgentCore Memory, Bedrock KBs, MCP servers, Plugins — authoritative retention & ACLs)
```

### Standout Engineering Decisions (`docs/design/decisions.md` & `product.md`)
Several of Stash's design tenets are remarkably crisp and directly transferable:

1. **Progressive Disclosure (`docs/user/capabilities/progressive-disclosure.md`):**
   - Tool results and search hits **≤ 20,000 chars** are returned whole, with **lossless JSON tabular compaction** (writing field names once and hoisting repeated constant fields into `same {...}` when it saves ≥ 300 chars).
   - Results **> 20,000 chars** are written to disk under `_tools_results/` and the model receives a compact preview (e.g., 8% of payload) + exact file path + suggested `jq`/`grep`/`sed` command.
2. **Zero-Model-Call Principle (`product.md#the-main-agent-writes-each-note`):**
   - Stash **never calls an LLM itself** (no hidden API keys, no background summarizer costs). When extraction is due, it prompts the *active agent* to write a structured Markdown note (`stash note save`) with 4 bounded sections: `## Key facts`, `## Workflows`, `## Decisions`, `## Diagnosis`.
3. **Bounded Session-Start Digest (`decisions.md#the-notes-of-earlier-sessions-at-a-session-start`):**
   - At session start, Stash injects a byte-capped (`MAX_CONTEXT_BYTES`) digest listing each source's file count, recently accessed keywords, and one-line summaries of prior local notes — so the agent knows what is on disk *before* spending a turn listing directories.
4. **Read Detection for Smart LRU (`crates/stash-core/src/read_detection/`):**
   - The daemon inspects turn transcripts/tool calls to detect *which* mounted files the agent actually read (`cat`/`grep`/`jq`), refreshing their LRU timestamps so hot context stays cached while unread hydration dumps are evicted first.
5. **SHA-256 Projection Ownership (`decisions.md#projection-ownership-is-durable`):**
   - `projection.json` records the SHA-256 of every file Stash wrote *before* writing; Stash never overwrites or deletes a user-modified file whose hash drifted. Similarly, steering blocks use explicit `<!-- BEGIN/END strands-stash -->` markers and preserve every byte outside them.
6. **Non-Blocking Failure Discipline (`decisions.md#a-hook-never-exits-2`):**
   - Hooks **never exit 2** (which harnesses interpret as "abort agent turn") and tool calls that actually executed exit `0` even if the remote tool returned an error (recording `is_error` in `call_metadata.json`) so agents don't blindly retry side-effecting calls.
7. **Isolated Child-Process Environments (`decisions.md#a-local-mcp-server-...`):**
   - Local MCP server child processes receive only a minimal `INHERITED` allowlist + their own explicit `env` block, preventing credential leakage across sources.

---

## 3. Side-by-Side Comparison: Strands Stash vs. ULTRON / HPP

| Dimension | Strands Stash (`v0.1.0`) | ULTRON / HPP (`main`) |
| :--- | :--- | :--- |
| **Primary Mission** | Context-as-files layer: project external memory, KBs, and MCP outputs into a bounded local directory to cut token bloat. | Organizational orchestration & governance: N-layer teams, charters, scoped boards, decisions, worktree isolation, and review gates. |
| **Runtime Model** | Persistent Rust background daemon + Unix control socket (`control.sock`) + `daemon.lock`. | Zero-daemon pure Python 3.10+ stdlib CLI (`core.py`) + Git-tracked files + per-role `flock` turn workers (`QueuedTurnAdapter`). |
| **Supported Harnesses** | 3 coding CLIs (`claude-code`, `codex`, `kiro`) + Strands SDK (Python/TS) + generic shell/MCP fallback. | **6 first-class adapters** (`antigravity`, `claude-code`, `opencode`, `pi`, `dsh`, `codex`) with mixed-harness teams & rollback. |
| **Memory & Persistence** | Ephemeral LRU-bounded cache (`≥ 10 MB`) for external sources + durable `local/memories/` notes + async write-back to AgentCore Memory. | Pure Git-native append-only JSONL threads (`merge=union`), Prime Decisions Ledger (`decisions/d-*.jsonl`), Projects catalog, and per-role `workspace/`. |
| **Access Control / Governance** | Explicitly **not** a governance layer (`product.md`: *"Each agent that reads the mount point sees it all"*). | Strict 3-tier visibility (`personal` / `team` / `--with-team` / `global`), single-spawner `PRIME_ONLY_COMMANDS`, harness-enforced `--read-only` critics. |
| **Large Output / Context Hygiene** | **Best-in-class:** 20K-char progressive disclosure, lossless JSON tabular compaction, spill-to-disk + `jq`/`grep` pointers, `MAX_CONTEXT_BYTES` session-start digest. | **Gap:** `core.py view <thread_id>` dumps the entire thread verbatim to stdout; startup hydration requires 4 manual CLI calls; bulky logs often get pasted inline into JSONL posts. |
| **External Context Sources** | Native AgentCore Memory, Bedrock KBs, web search, AWS Context, arbitrary MCP servers, Python plugins. | Local Git repos (`--target-repo`, `--project`, monorepo subpaths) + whatever MCPs the underlying harness already configures. |
| **Workspace Isolation** | None (delegates to Strands Box or host). | Native **per-team Git worktrees** (`--workspace branch`, `ultron/<team>` / `hpp/<team>`) with atomic rollback & dirty-worktree preservation. |

---

## 4. What NOT to Borrow from Strands Stash

1. **No Mandatory Background Daemon:** Introducing a persistent `ultron-daemon` + Unix socket would add lifecycle fragility, platform surface area, and operational overhead for minimal gain — ULTRON's pure-Git + `flock` model is dramatically simpler and debuggable with `cat` and `git log`.
2. **No AWS / Bedrock Coupling in Core:** ULTRON / HPP must remain 100% vendor-neutral, zero-dependency Python stdlib. Users who want Bedrock AgentCore Memory or Bedrock KBs can run `strands-agents/stash` externally and mount it into an ULTRON team (see Tier 3).
3. **No Implicit Hook-Driven Turn Capture:** ULTRON intentionally uses explicit, deliberate board posts (`new-thread` / `reply`) + reactive doorbells rather than passively scraping raw transcripts into a vector store. Explicit structured communication keeps organizational memory high-signal and auditable.
4. **No Automatic Background Summarizer LLM:** Stash's own tenet (*"Stash calls no model: the main agent writes each note"*) reinforces ULTRON's existing design — keep `core.py` 100% deterministic and zero-LLM.
5. **No Static Spawn-Time Context Digests in `role_context.generated.md`:** Strands Stash's `SessionStart` hook is built for solo agents opening blank terminals. Stuffing a static spawn-time board snapshot (`{{ACTIVE_CONTEXT_DIGEST}}`) into ULTRON's `role_context.generated.md` runs counter to progressive on-demand loading, goes stale immediately after spawn, and conflates recency with relevance across a multi-year, multi-project hive (evergreen rules belong in `AGENTS.md` charters and `decisions/`; situational lessons are queried on demand via `search` and `list`).

---

## 5. Prioritized Roadmap for ULTRON & HPP

All Tier-1 and Tier-2 items preserve **zero external dependencies** (pure Python stdlib) and **zero daemon overhead**, and port cleanly 1:1 to `TheHousePartyProtocol`.

### Tier 1 — High-Impact, Low-Risk Context Hygiene — **UPDATED (2026-12-09)**

> **Status:** Items **#1** (`view` progressive disclosure) and **#3** (4-section lesson template) originally shipped in `ULTRON` (`bddd338`) and `TheHousePartyProtocol` (`2d936a0`) remain **DONE & VERIFIED**. Item **#2** (static `{{ACTIVE_CONTEXT_DIGEST}}` in `role_context.generated.md`) was **REVERTED (2026-12-09)** because static spawn-time injection added stale startup context cruft instead of controlling context loaded during work.

1. **[DONE] Progressive Disclosure on `core.py view` (`--tail`, `--summary`, `--max-chars`, `--full`)**
   - Implemented `--tail N` (root + last `N` replies with omitted banner), `--summary` (compact index with tags and 2-line / 200-char previews), `--max-chars N` (default `20000`, `0` or `--full` disables), atomic spill to gitignored `.runtime/cache/view_<thread_id>.md` with preview + `grep`/`sed`/`--full` hints, lossless `--json` contract, and `--skill` update.

2. **[REVERTED — 2026-12-09] Bounded Startup Memory Digest in `role_context.generated.md`**
   - Originally implemented in `bddd338` (`ULTRON`) / `2d936a0` (`HPP`) via `UltronCore._build_active_context_digest` and `{{ACTIVE_CONTEXT_DIGEST}}`, then cleanly stripped: static snapshots at `spawn-team` time go stale immediately, inject unwanted context cruft at spawn, and rely on recency rather than relevance; ULTRON roles hydrate live state via `list`/`directory`/`search`/`view` and receive doorbells naming the relevant `thread_id`.

3. **[DONE] Structured `personal` Lesson Schema (Stash's 4-Section Pattern)**
   - Added concise 4-section lesson guidance (`## Key facts`, `## Workflows`, `## Decisions`, `## Diagnosis`) to `role_context.md.tmpl` and documented in `docs/ARCHITECTURE.md` §3.4 & §6.6.

---

### Tier 2 — Team Artifact Stash & Workspace Hygiene — **TENTATIVE**

4. **[TENTATIVE] Two-Bucket Team Artifact Stash + `compact-cache`**
   - **Problem:** Agents frequently paste 200-line pytest tracebacks, build logs, or JSON dumps directly into `threads/*.jsonl`, permanently bloating Git history and every future `core.py view`.
   - **Design (Git-Portability Safe Split):**
     - **Ephemeral debug spill (`<core_dir>/.runtime/stash/<team>/`, gitignored):** Strictly for disposable raw noise during an active run (raw tracebacks, build logs). Charter invariant: any board post referencing `.runtime/stash/` must still include a self-contained root-cause summary so threads stay intelligible after `.runtime/` is wiped or cloned elsewhere.
     - **Durable Git-portable artifacts (`ultron/hive/<team>/artifacts/`, Git-tracked):** For bulky outputs that matter across sessions/machines (benchmark CSVs, profiling reports, audit tables), referenced by relative repo path instead of pasted inline into `threads/*.jsonl`.
     - Optional `core.py compact-cache [--older-than 7d]` cleans stale `.runtime/cache/` and `.runtime/stash/` files cleanly (inspired by `stash compact`).
   - **Effort:** Medium (~150 LOC + tests + charter guidance).

5. **[TENTATIVE] Safe-Ownership Markers for Generated Role Files**
   - **Problem:** When `render_spawn` or `ClaudeCodeAdapter` touches harness config/steering files, preserving user-edited regions cleanly prevents accidental clobbering.
   - **Design:** Audit all generated files (`role_context.generated.md`, `.claude/settings.json`) and, anywhere ULTRON appends to a user-editable file, adopt Stash's explicit `<!-- BEGIN/END ultron -->` marker discipline.
   - **Effort:** Small (audit + targeted hardening).

---

### Tier 3 — Optional Zero-Coupling Interop with `strands-agents/stash` — **TENTATIVE**

6. **[TENTATIVE] Optional `--stash-dir <path>` Mount on Teams (`create-team --stash-dir` / `set-stash`)**
   - **Use Case:** Teams operating in AWS/enterprise environments that *already* run `strands-agents/stash` (for Bedrock AgentCore Memory, Bedrock KBs, or MCP tool result caching) want ULTRON roles to query that mount seamlessly.
   - **Design:** Store an optional host-local `stash_dir` path in `team.json` (same host-local semantics as `--target-repo`). During `render_spawn`:
     - Inject a short pointer in `role_context.generated.md` (`Shared Stash Mount: <stash_dir> — read _sources/*.md before querying`).
     - On sandboxed harnesses (`claude-code`, `codex`, `dsh`), pass `--add-dir <stash_dir>` (or read-only access) so roles can `ls`/`cat`/`grep`/`jq` the mount cleanly without ULTRON ever depending on or starting the Stash daemon.
   - **Effort:** Small–Medium (~100 LOC across `core.py` + adapter tests).

---

## 6. Current Status & Next Steps

- **Phase A (Tier 1):** Items #1 (`view` progressive disclosure) and #3 (4-section lesson template) remain **active & verified**; Item #2 (static `{{ACTIVE_CONTEXT_DIGEST}}`) was **reverted on 2026-12-09**.
- **Phase B (Tier 2 & Tier 3):** **Tentative / deferred pending explicit go-ahead** — evaluate after real-world campaign usage of Tier 1 to confirm whether Team Artifact Stash or `--stash-dir` interop justifies the added surface area.

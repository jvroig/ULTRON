# Comparative Technical Report: `herdr` vs. ULTRON / HPP

- **Date:** 2026-12-04
- **Consolidated From:**
  - `ULTRON_IMPERATIVE` `herdr-research` Pod (`lead`, `herdr-scout`, `ultron-analyst`, audited by `critic`) — primary-source code audit
  - `ULTRON` live shakedown synthesis (`ULTRON_standard_tests` 30-run campaign, 2026-12-02 – 2026-12-03)
- **Primary Sources Audited:**
  - **`herdr`:** [`herdrdev/herdr`](https://github.com/herdrdev/herdr) (`v0.9.5`, HEAD commit `e8d7d9705a7a2c89cef4dd42079379f05685af87`, `Apache-2.0`)
  - **ULTRON / HPP:** Local repositories `/home/jvroig/Dev/ULTRON` (`94c5f86`, `main`, `MIT`), `/home/jvroig/Dev/ULTRON_IMPERATIVE` (`47c72f7`), and `/home/jvroig/Dev/TheHousePartyProtocol` (`908a14a`) — *note: "The House Party Protocol (HPP)" is a copyright-safe rebranding of ULTRON itself, not a separate subsystem.*

---

## 1. Executive Summary & TL;DR Verdict

### TL;DR Verdict
**`herdr` and ULTRON / HPP are not direct drop-in competitors — they operate at complementary layers of the multi-agent stack.**

- **`herdr`** (*"the runtime your coding agents live on"*) is a **high-polish, Rust-based, agent-native terminal multiplexer and persistent PTY execution runtime** (*"tmux, purpose-built for AI coding agents"*). It excels at owning real terminal PTYs, multiplexing 24+ coding agents side-by-side in a mouse- and keyboard-first TUI, detecting live semantic agent state (`idle` / `working` / `blocked` / `done`), managing native Git worktrees, aggregating SSH/Tailscale remote machines, and exposing a 100+ method typed local JSON socket API with zero-downtime live server upgrades.
- **ULTRON / HPP** (*Universal Layered Team and Role Orchestration Network* / *The House Party Protocol*) is a **Git-native, zero-dependency Python organizational orchestration and governance plane**. It excels at multi-layer team hierarchy (`ultron-prime` → Layer-1..N Leads → specialist peers), persistent Git-mergeable threaded communication (`*.jsonl` with `merge=union`), scoped visibility (`personal` / `team` / `--with-team` / `global`), cross-session role memory & Prime Decisions Ledger, turnkey Team Blueprints, centralized single-spawner governance, harness-enforced `--read-only` reviewers, and rigorous two-layer skeptical review gates.

### Bottom-Line Strategic Conclusion
1. **If a developer wants to interactively run and supervise multiple coding agents across repos, worktrees, and SSH hosts in one terminal UI**, `herdr` is vastly more polished out of the box.
2. **If a developer wants autonomous, governed multi-agent teams with persistent organizational memory, hierarchical delegation, strict role boundaries, and auditable Git-backed boards/decisions**, ULTRON / HPP provides an entire organizational layer that `herdr` intentionally does not build.
3. **Highest-Leverage Architectural Opportunity:** Rather than treating `herdr` purely as a rival, ULTRON / HPP can **borrow key runtime patterns** from `herdr` (native Git worktree lifecycle, self-teaching `--skill` CLI output, post-submission activity verification, and rolling state snapshots) — and **even target `herdr` as a unified 7th `HarnessAdapter` (`HerdrAdapter`)**, letting ULTRON / HPP govern 24+ interactive CLI coding agents through `herdr`'s PTY/socket runtime while gaining real-time `blocked` detection and instant human TUI takeover.

---

## 2. What is `herdr`?

### Disambiguation (`herdrdev` Ecosystem & Community Tools)
The open-source AI coding agent project named `herdr` is maintained by the **`herdrdev`** organization on GitHub under the **Apache-2.0** license (snapshot queried via `api.github.com/orgs/herdrdev/repos` on `2026-12-04`):

| Repository | Stars | Language | Role in Ecosystem |
| :--- | ---: | :--- | :--- |
| **[`herdrdev/herdr`](https://github.com/herdrdev/herdr)** | 54,149 | Rust | **Primary audited repo.** Single-binary TUI + persistent background PTY server + CLI + local JSON socket API (`v0.9.5`, created `2026-03-27`, last pushed `2026-12-01`). |
| [`herdrdev/herdr-app`](https://github.com/herdrdev/herdr-app) | 3,860 | Rust | Native desktop GUI client for Herdr (created `2026-10-16`, pushed `2026-12-03`). |
| [`herdrdev/herdr-core`](https://github.com/herdrdev/herdr-core) | 1,067 | Rust | Extracted terminal management core / background server (`hc`, *"herdr-core: terminals for coding agents"*, created `2026-10-16`, pushed `2026-12-03`). |
| [`herdrdev/herdr-layout-examples`](https://github.com/herdrdev/herdr-layout-examples) | 38 | JS | Unofficial example Herdr layouts. |
| [`herdrdev/herdr-nix`](https://github.com/herdrdev/herdr-nix) | 30 | Shell | Nix/Cachix release publisher. |

*Note:* Third-party community orchestrators/plugins (such as `herdr-swarm`, `herdr-orchestrator`, or `vladzima/herd`) build multi-agent workflows *on top of* Herdr's CLI/socket API; they are not part of `herdrdev/herdr` core.

### Origin, Tech Stack & Maturity
- **Maintainer & Velocity:** Maintained by Can Celik (`ogulcancelik`, `AGENTS.md:170`, `git log -1`) with broad external contributor activity (`54,149` stars, `4,375` forks, `544` open issues, `6,100+` PRs/issues, `1,342`-line `CHANGELOG.md`, tested at 500+ pane sessions per commit `e8d7d9705`).
- **Core Abstraction:** *"terminal workspace manager for AI coding agents"* (`Cargo.toml:6`). Herdr does **not** call LLM APIs directly or impose an org chart; it owns OS PTYs, renders workspaces/tabs/BSP pane trees, tracks which coding agent is running in each pane and whether it is `idle`/`working`/`blocked`/`done`, and exposes a programmable local socket API so both humans and agents can orchestrate panes (`README.md:29-38`, `skills/herdr/SKILL.md:8-18`).
- **Tech Stack (`Cargo.toml:23-99`):** Pure Rust (edition 2021) single binary (no Electron):
  - Embedded VT emulation via `ghostty-vt` (`crates/ghostty-vt`) and vendored `portable-pty = "=0.9.0"` (`vendor/portable-pty`).
  - TUI via `ratatui 0.30` + `crossterm 0.29`.
  - Async & IPC via `tokio 1`, `interprocess 2.4.2` (Unix domain sockets / Windows named pipes), `bincode 2`, `serde_json`, `schemars 1.2.1`.
  - Native OS hooks via `zbus` (Linux `logind` shutdown delay inhibitor), macOS `launchd`/power hooks (`src/platform/macos/`), and Windows Notification Center / SDDL named-pipe DACLs.
- **Distribution (`README.md:44-48`):** `curl -fsSL https://herdr.dev/install.sh | sh`, `brew install herdr`, `mise use -g herdr`, Windows PowerShell `install.ps1`, Nix (`flake.nix`), and GitHub Releases binaries.

---

## 3. Architecture Deep-Dive: `herdr` vs. ULTRON / HPP

### Side-by-Side Comparison Matrix

| Axis | `herdr` (`herdrdev/herdr` `v0.9.5`) | ULTRON / HPP (`ULTRON` `94c5f86` / `IMPERATIVE` `47c72f7`) |
| :--- | :--- | :--- |
| **1. Identity, Stack & Maturity** | Single-binary **Rust** TUI + background PTY daemon (`ghostty-vt`, `ratatui`, `tokio`). Apache-2.0. Production-hardened at massive community scale (`54.1k` stars, `6,100+` PRs). Decoupling server into `herdr-core`. | Zero-dependency **Python 3.10+ stdlib** CLI (`core.py`, ~7,980 lines) + stdlib read-only web UI (`web.py` + vanilla JS SPA). MIT. `107/107` passing `-W error` tests + 30-run `ULTRON_standard_tests` shakeout baseline; high architectural rigor, earlier adoption/UX polish. |
| **2. Orchestration Topology & Lifecycle** | **Flat spatial topology:** `Workspace (w1)` → `Tab (w1:t1)` → `Pane (w1:p1)` BSP tree. No built-in org hierarchy, teams, leads, or charters. **Native Git worktrees** (`herdr worktree create/open/remove`) + **multi-machine SSH aggregation**. | **Arbitrary N-layer org hierarchy:** `ultron-prime` → Layer-1..N `<team>/lead` → flat intra-team peers (`<team>/<role>`). Strict lifecycle invariants (`create-team`, `spawn-team`, `stop-team --cascade`, `permanent` vs `ephemeral`). Multi-repo via `--target-repo`/`--project`, **but no Git worktree isolation** (`workspace_mode: branch` is declared yet unimplemented across all 6 adapters). |
| **3. Harness, Provider & Runtime Model** | **24 built-in recognized agents** (`Agent::ALL`), 22 TOML screen manifests, 17 native hook integrations, plus self-reporting API. Runs real interactive CLIs inside managed PTYs. Effortless mixed-harness panes; model flags passed verbatim after `--`. | **6 implemented `HarnessAdapter`s** (`antigravity`, `claude-code`, `opencode`, `pi`, `dsh`, `codex`), all CLI-spawnable (`any-Prime × any-Team × any-Role` mixed-harness teams with cross-harness rollback). Portable model tiers (`small`/`medium`/`large`/`inherit`) + explicit model IDs. |
| **4. Messaging, IPC & Coordination** | Local Unix socket / Windows named pipe with **100+ typed JSON API methods** (`herdr api schema --json`). Terminal-level `agent prompt --wait` (bracketed paste + **5s post-submission activity gate**) and `agent read`. Reactive streaming `events.subscribe` (27 event types). **No persistent message board or visibility scopes.** | **Git-native append-only JSONL Board** (`threads/t-*.jsonl`, `*.jsonl merge=union`, 4 event types) with 3-tier visibility (`personal`, `team`, `--with-team`, `global`). **Reactive Doorbell Pattern** (native tool same-harness, `core.py doorbell` cross-harness; zero-polling rule). Machine-local transports; Codex sandbox uses 0.5s `_watch-queues` host poller. |
| **5. State, Memory & Persistence** | Crash-safe atomic JSON (`session.json`, `session-history.json`, **48 rolling `session-snapshots/`**) with write→fsync→replace→dir-fsync. Auto-saves on OS shutdown (`logind`/macOS/Windows) and auto-resumes native agent sessions on restart. **No cross-session memory, lessons, or decision ledger.** | Clean Git-tracked vs gitignored `.runtime/` split (`atomic_write_json` + POSIX `fcntl.flock`). Persistent per-role `personal` lessons, `global` standards, **Prime Decisions Ledger** (`decisions/d-*.jsonl`), Projects catalog, and automatic `role_context.generated.md` hydration. |
| **6. Permissions, Sandboxing & Governance** | Socket/named-pipe ACLs (Unix perms, Windows SDDL DACL elevation check), Git `safe.directory` opt-in (`--trust-repository`), and `agent_blocked` refusal on approval prompts. **No agent sandboxing, no read-only roles, no single-spawner governance, no review gates.** | **Centralized single-spawner governance** (23 `PRIME_ONLY_COMMANDS` blocked by `$ULTRON_AGENT_ID` + harness rulesets). Per-harness sandboxing & `--read-only` enforcement (strongest on `opencode`/`pi`/`codex`/`dsh`; softest/prompt-based on `antigravity`). **Two-Layer Skeptical Review Gate** (Tier-1 UX + Tier-2 Technical, mandatory punchlists). |
| **7. Liveness, Observability & Failure Recovery** | Dual-authority state machine (`Idle`/`Working`/`Blocked`/`Done`/`Unknown`) + `agent explain` diagnostics. **Zero-downtime live server upgrades** via `SCM_RIGHTS` PTY FD handoff (Unix). Rich TUI sidebar + native OS notifications. **No autonomous Safety Cron / stall nudger.** | `liveness` probing across all 6 adapters (gap: `QueuedTurnAdapter` hides non-zero `last_exit_code` as `idle`, and headless probes cannot detect interactive UI approval stalls), `verify --prune-orphans`, read-only **Mission Control Web UI** (`core.py ui`, ETag/304), and **Safety Cron** pattern (`schedule`/`CronCreate`) for liveness + HQ Git checkpoints. No auto-restart daemon; `antigravity` `stop-team` cannot kill running UI chats. |
| **8. CLI / UX & Developer Ergonomics** | Single binary, zero config, mouse+keyboard TUI, multi-prefix tmux keys. **Self-teaching binary** (`herdr --skill` + `AGENT_HELP_FOOTER`). Structured JSON stdout/stderr + clean exit codes (`1` server, `2` syntax). Friction: PTY scrollback truncation, Windows quirks, upstream TUI manifest churn. | 54 CLI subcommands (50 public + 2 aliases + 2 internal), `--json`, short 8-hex IDs, turnkey `create-team --blueprint` & `spawn-team`, plus unified CLI flag aliases (`--as`/`--body`/`--target`/`--message` in `c9c0235`) and unified CLI quick-reference (`94c5f86`). Friction: shared working-tree collisions, Claude Code `CLAUDE.md` suppression trap & `haiku` doorbell LLM cost, external-folder interactive trust/approval blocks, monolithic `core.py`, and doc drift (`README`/`ARCHITECTURE` still list 2–3 harnesses). |
| **9. Extensibility, Templates & Blueprints** | Live-reloadable `config.toml`, language-agnostic **GitHub-installable plugins** (`herdr-plugin.toml`) with **generational `.in-use` lease-locked updates**, `layout.export/apply`, hot-reloadable TOML detection manifests. **No team blueprints or role charters.** | **6 turnkey team blueprints** (`brainstorm`, `coding-light`, `tech-docs`, `ui-studio`, etc.) + bidirectional `save-blueprint`. Hierarchical `AGENTS.md` charter inheritance + auto-detected target-repo guidelines. Clean `HarnessAdapter` + `QueuedTurnAdapter` (~85–120 LOC per headless CLI) contract. No plugin manager or MCP server. |

---

### Deep-Dive Analysis Across Key Architectural Dimensions

#### A. Orchestration Topology & Workspace Isolation
`herdr` models work spatially: **Workspaces → Tabs → Panes** in a Binary Space Partitioning (BSP) tree (`src/persist/snapshot.rs:139-147`). Public IDs (`w1`, `w1:t1`, `w1:p1`) are monotonically allocated and never recycled (`skills/herdr/SKILL.md:63-69`). Crucially, `herdr` treats **Git worktrees as first-class citizens** (`src/worktree.rs`, `herdr worktree create/open/remove`), auto-generating branch slugs (`worktree/brave-river-xxxx`) and grouping primary + linked worktree workspaces (`worktree_space`). It also aggregates **remote SSH machines** into the same local TUI and CLI (`herdr --machine <id> <cmd>`, `src/remote/`). However, `herdr` deliberately has no concept of teams, leads, role charters, or organizational boundaries — any coordinator/worker topology must be improvised by an agent reading `skills/herdr/SKILL.md` or by an external community tool.

ULTRON / HPP inverts this: it models work **organizationally**. `ultron-prime` sits at the root of an arbitrary N-layer tree (`ultron/hive/<team>/teams/<child>/`), enforcing strict structural invariants (parent must be active before child spawns; lead must be active before specialists; lead is the sole external communication bridge while intra-team specialists collaborate flatly as peers, `docs/ARCHITECTURE.md:68-85,473-495`). Teams can cleanly target external repositories (`--target-repo`, `--project` with monorepo `subpath` resolution). ULTRON's glaring weakness on this axis is **workspace isolation**: while `workspace_mode: branch` is declared in `VALID_WORKSPACES` (`core.py:99`), it is explicitly rejected by `AntigravityAdapter`, `ClaudeCodeAdapter`, and `OpenCodeAdapter` and ignored by `QueuedTurnAdapter`. Parallel write-enabled ULTRON roles share one working tree and rely purely on charter file-ownership discipline to avoid git collisions.

#### B. Runtime Model, Agent State Detection & Live Shakedown Evidence
`herdr` owns real OS PTYs via `portable-pty` + `ghostty-vt` and recognizes **24 coding agents** (`src/detect/mod.rs:42-96`) through a **dual-authority state engine** combining:
1. **17 native hook/plugin integrations** (`herdr integration install <name>`, `src/integration/registry.rs:7-29`),
2. **22 hot-reloadable TOML screen-detection manifests** (`src/detect/manifests/*.toml`) using explicit AND/OR/NOT regex gates (including `visible_blocker` rules that can override stale hook states), and
3. A **self-reporting API** (`pane.report_agent*`).

This lets `herdr` distinguish `Idle`, `Working`, `Blocked` (stuck on an approval/question prompt), `Done`, and `Unknown`, and explain *why* via `herdr agent explain <target>`.

ULTRON instead builds **native per-harness adapters** (`HARNESS_ADAPTERS`, `core.py:2390-2400`) targeting each harness's highest-fidelity control plane: `agentapi` for Antigravity, `claude --bg` daemon for Claude Code, HTTP `/session` + `/prompt_async` for OpenCode, and a reusable `QueuedTurnAdapter` (`flock`-serialized file queue + `_drain-turn` worker) for `pi`, `dsh`, and `codex`. This enables **true mixed-harness teams with portable model tiers (`small`/`medium`/`large`) and cross-harness rollback on spawn failure** (`core.py:4586-4638`), without brittle terminal screen-scraping — and makes automated E2E verification (`ULTRON_standard_tests`, 30 runs across `opencode`, `pi`, `dsh`, `codex`, and `antigravity`) deterministic.

**Empirical Shakedown Validation (2026-12-02 – 2026-12-03):** Our live shakedown campaign directly confirmed the exact runtime gap highlighted above:
- When `t001-ag/writer` (Antigravity `gemini-4-hydrogen-medium`) attempted `write_file` in an external repo (`~/Dev/ULTRON_testing_sandboxes/`), the conversation silently paused waiting for an interactive IDE approval click; `liveness` still reported it alive until manual transcript inspection.
- Similarly, `claude-code` (`haiku`) refused `--add-dir` on an untrusted external repo until a human interactively opens `claude` there once.
- Under `herdr`, both states surface immediately as `blocked` in the TUI sidebar and allow an operator to attach (even over SSH/Tailscale), approve, and detach without killing the session.
- Conversely, `QueuedTurnAdapter.probe()` currently reports a role as `alive (idle (turn-based))` even when `meta["last_exit_code"]` is non-zero (`core.py:1710,2030-2043`).

#### C. Messaging, Persistence & Organizational Memory
`herdr`'s IPC is **ephemeral, synchronous/streaming, and terminal-centric**. Agents prompt each other via `herdr agent prompt <target> "<text>" --wait`, which honors bracketed paste, refuses to stomp on already-`blocked` agents (`agent_blocked`), and enforces a **5-second post-submission activity gate** (`agent_prompt_stalled` if no `working`/`blocked` transition is observed, `skills/herdr/SKILL.md:145-147`). Streaming `events.subscribe` delivers 27 typed event variants in real time. Persistence (`session.json`, `session-history.json`, 48 rolling `session-snapshots/`) is engineered for **crash-safe layout and native session resumption** (integrating with Linux `logind`, macOS shutdown hooks, and Windows power hooks to save before reboot). Yet `herdr` has **zero persistent message board, zero visibility scoping, zero cross-session lessons, and zero decision tracking** — `SKILL.md:202` explicitly advises falling back to temp Markdown files when output overflows terminal scrollback.

ULTRON's IPC and persistence are **structured, Git-native, and memory-centric**. Every discussion, task, review, and lesson lives in an append-only JSONL thread (`ultron/core/threads/t-*.jsonl`) with `*.jsonl merge=union` and deterministic event folding (`_fold_thread_jsonl`, `core.py:4986-5111`), making concurrent branch merges conflict-free. Visibility is strictly enforced (`personal`, `team`, `--with-team`, `global`). On every spawn, `render_spawn` (`core.py:4272-4396`) compiles `role_context.generated.md` with inherited `AGENTS.md` charters, bound Project metadata, and all active non-overruled entries from the **Prime Decisions Ledger** (`decisions/d-*.jsonl`). The Reactive Doorbell Pattern (`whois` → native `send_message` / `core.py doorbell`) wakes peers without polling loops, though cross-harness doorbells into Claude Code currently pay a headless `claude -p --model haiku` LLM call (`core.py:942-962`), and Codex's OS sandbox requires a local 0.5s `_watch-queues` host daemon (`core.py:1725-1782`).

#### D. Governance, Safety & Failure Recovery
`herdr` secures the **host/IPC perimeter** (Unix socket permissions, Windows SDDL DACLs rejecting unelevated clients when elevated, Git `safe.directory` opt-in via `--trust-repository`) and protects **human-in-the-loop approval dialogs** (`agent_blocked`). It also achieves extraordinary **infrastructure resilience** via `SCM_RIGHTS` live PTY file-descriptor handoff (`src/server/handoff.rs:20-66`), allowing zero-downtime server upgrades without killing running agents. However, `herdr` imposes **no intra-session agent governance**: any agent running in a pane with `HERDR_ENV=1` can spawn, prompt, or close panes via the socket API, with no read-only role enforcement or critic gates.

ULTRON secures **organizational and quality governance**:
- Only `ultron-prime` can spawn/stop/create/remove teams (23 `PRIME_ONLY_COMMANDS` enforced in `core.py:149-154,7109-7111` plus harness-level rulesets — strong on `opencode` `PermissionRuleset`, `pi --tools`, and `codex`/`dsh` Landlock/Seatbelt `--read-only` pinning; softer/prompt-based on `antigravity` because `agentapi` does not strip subagent tools or inject `$ULTRON_AGENT_ID`).
- Mandatory **Two-Layer Skeptical Review Gates** (Tier-1 UX + Tier-2 Technical, zero rubber-stamping, concrete punchlists on rejection) and **Fail-Loud Authentic Data Integrity** (`AGENTS.md:23-46`).
- Campaign liveness relies on the **Safety Cron** pattern (`schedule`/`CronCreate`) + `liveness` + HQ Git checkpointing rather than an automatic restart supervisor.

---

## 4. Where `herdr` Excels vs. Where ULTRON / HPP Excels

### Where `herdr` Excels
1. **Interactive Developer UX & TUI Craft:** Zero-config single binary, mouse+keyboard TUI, agent attention sidebar, Go To fuzzy switcher, native OS click-to-focus notifications, and companion desktop GUI (`herdr-app`).
2. **Breadth of Coding Agent Support (24 Agents) & Live State Detection:** Dual-authority hook + hot-reloadable TOML screen-manifest detection (`Idle`/`Working`/`Blocked`/`Done`) with `agent explain` diagnostics and `agent_blocked` safety gates.
3. **First-Class Git Worktrees & Multi-Machine SSH Aggregation:** Built-in worktree creation/grouping/cleanup (`src/worktree.rs`) and seamless local + remote SSH/Tailscale machine multiplexing (`src/remote/`).
4. **Systems-Level Runtime Engineering:** Zero-downtime `SCM_RIGHTS` PTY FD live handoff, OS shutdown inhibitors (`logind`/macOS/Windows) with auto-resumed agent sessions, 48 rolling atomic layout snapshots, and generational lease-locked plugin updates.
5. **Agent-Ergonomic CLI Design:** Self-teaching `herdr --skill` + `AGENT_HELP_FOOTER`, machine-readable JSON Schema (`herdr api schema --json`), and verified 5s post-submission activity gating on `agent prompt --wait`.

### Where ULTRON / HPP Excels
1. **True Multi-Team Organizational Governance:** Arbitrary N-layer hierarchy (`ultron-prime` → Leads → Peers/Child Teams), centralized single-spawner authority, strict lifecycle invariants, and role-level `--read-only` / permission enforcement.
2. **Git-Native Persistent Communication & Institutional Memory:** Conflict-free `merge=union` JSONL threads, 3-tier visibility scoping (`personal`/`team`/`global` + `--with-team`), persistent per-role lessons across respawns, Projects catalog, and the Prime Decisions Ledger.
3. **Turnkey Team Blueprints & Charter Inheritance:** 6 built-in reusable team blueprints (`create-team --blueprint`), bidirectional `save-blueprint`, and automatic `AGENTS.md` + external `--target-repo` guideline inheritance.
4. **Mixed-Harness Portability with Native Control Planes:** Unified `HarnessAdapter` contract spanning interactive IDE/daemon agents (`antigravity`, `claude-code`, `opencode`) and headless turn-based CLIs (`pi`, `dsh`, `codex`) with portable model tiers (`small`/`medium`/`large`) and atomic cross-harness spawn rollback.
5. **Quality Assurance, Auditability & Benchmark Determinism:** Institutionalized Two-Layer Skeptical Review Gates, fail-loud integrity rules, read-only Mission Control Web UI (`core.py ui`), reproducible headless testing (`107/107` unit tests + `ULTRON_standard_tests`), and zero third-party dependencies (pure Python 3.10+ stdlib).

---

## 5. Actionable Takeaways: What ULTRON / HPP Should Borrow (or Integrate) from `herdr`

Prioritized by impact and architectural fit:

### P0 — High Impact, High Architectural Fit

1. **`[DONE]` Implement `workspace_mode: branch` Using `herdr`'s Git Worktree Pattern**
   - **What to borrow:** First-class `<worktree_root>/<repo>/<branch-slug>` creation, safe-directory trust gating (`--trust-repository`), and clean teardown (`herdr` `src/worktree.rs`).
   - **ULTRON / HPP Fit:** `VALID_WORKSPACES` (`core.py:99`) and `team.json` (`core.py:3593`) **already declare `workspace_mode: branch`**, but all 6 adapters currently reject or ignore it. Implementing per-role (or per-team) git worktree provisioning in `spawn_team` / `stop_team` directly eliminates ULTRON's #1 parallel-coding sharp edge (shared working-tree collisions).

2. **`[DONE]` Add a Self-Teaching `--skill` Flag & Concise Agent Help Footer to `core.py`**
   - **What to borrow:** `herdr --skill` + `AGENT_HELP_FOOTER` (`src/cli.rs:47-53`) embedding the canonical agent quick-reference directly in the CLI binary.
   - **ULTRON / HPP Fit:** We already saw smaller models (Qwen3.5 9B) burn turns guessing CLI flags during our shakedown, which prompted our `--as`/`--body`/`--target`/`--message` aliases (`c9c0235`) and unified `role_context.md.tmpl` quick-reference (`94c5f86`). Adding `python3 ultron/core/core.py --skill` + a concise `--help` footer makes `core.py` self-teaching even outside `role_context.generated.md`.

3. **`[DONE]` Surface Non-Zero Turn Exit Codes & Post-Doorbell Activity Verification in `liveness` / `doorbell`**
   - **What to borrow:** `herdr`'s `agent_blocked` / `agent_prompt_stalled` post-submission activity gate (`skills/herdr/SKILL.md:145-147`) and `agent explain` diagnostics (`src/api/schema.rs:84`).
   - **ULTRON / HPP Fit:** Immediately fix `QueuedTurnAdapter.probe()` (`core.py:2030-2043`) to inspect `meta["last_exit_code"]` (`core.py:1710`) and report `errored` instead of `alive (idle (turn-based))`, and add a `core.py liveness --explain` / optional `--verify` check on `doorbell` to confirm the target worker picked up the turn (and detect stalled/approval-blocked turns early).

### P1 — Medium-Term High-Leverage Upgrades

4. **`[ABSTAIN / NO-IMPLEMENT]` Build a `HerdrAdapter` (7th Harness Adapter) to Use `herdr` as a Unified PTY Execution Plane**
   - **Decision (2026-12-07):** Explicitly deferred/abstained — ULTRON/HPP will not target `herdr` as a runtime adapter.
   - *(Original architectural notes preserved below for historical context:)*
   - **What to borrow / integrate:** `herdr`'s local JSON socket API (`agent.start`, `agent.prompt` with `wait`, `agent.get`/`agent.list`, `agent.explain`, `events.subscribe`) + 24-agent PTY runtime.
   - **ULTRON / HPP Fit:** Subclass `HarnessAdapter` (`core.py:534-637`) to launch ULTRON roles inside `herdr` panes. This would instantaneously give ULTRON / HPP:
     - Access to all **24 coding agents** (`gemini`, `cursor`, `amp`, `cline`, `copilot`, etc.) without writing 18 separate Python adapters,
     - Zero-LLM-cost interactive doorbells into Claude Code panes (eliminating the `claude -p --model haiku` cross-harness doorbell latency/cost at `core.py:942-962`),
     - Real-time `blocked` detection and instant human TUI takeover via `herdr`'s sidebar (even over SSH/Tailscale) when a role hits a trust/approval prompt.
   - **Caveat:** Because `herdr` panes expose `HERDR_ENV=1`, `HerdrAdapter` should still inject `ULTRON_AGENT_ID` so `core.py`'s `PRIME_ONLY_COMMANDS` guard remains active, and document that pane-level socket access is a softer sandbox than `codex`/`dsh` Landlock/Seatbelt.

5. **`[DONE]` Harden `.runtime/` Persistence with Dir-`fsync` + Bounded Rolling Snapshots**
   - **What to borrow:** `write -> fsync -> atomic replace -> fsync parent dir` (`src/persist/io.rs:49-67`) plus a bounded rolling backup ring (`session-snapshots/`, `src/persist/writer.rs:82,118`).
   - **ULTRON / HPP Fit:** `atomic_write_json` (`core.py:478-495`) already does temp-file + `fsync` + `os.replace`, so adding parent-directory `fsync` and keeping a small rolling backup of `.runtime/sessions.json` is a ~20-line hardening win that protects live session bindings from abrupt host crashes.

### P2 — Nice-to-Have / Housekeeping

6. **Close ULTRON's Documentation Drift (`[DONE]`) & Modularize `core.py` (`[DONE]`)**
   - **ULTRON / HPP Fit:** Update `README.md`, `docs/ARCHITECTURE.md`, and `ultron/core/ULTRON_PRIME.md` to match the 6 implemented harnesses in `core.py` and `docs/HARNESSES.md:145`. `ultron/core/core.py` has now been modularized into a clean, acyclic pure-Python 3.10+ stdlib package under `ultron/core/` (`constants.py`, `fs_io.py`, `utils.py`, `formatters.py`, `turn_worker.py`, `adapters/{__init__,base,antigravity,claude_code,opencode,queued_turn}.py`, `state.py`, `projects.py`, `blueprints.py`, `model_prefs.py`, `worktrees.py`, `teams.py`, `lifecycle.py`, `board.py`, `decisions.py`, `engine.py`, `cli_parser.py`, `cli.py`), retaining `ultron/core/core.py` (~180 lines) as a thin executable entrypoint and 100% backward-compatible import facade (verified at **147 passing tests** under `python3 -W error -m unittest discover -s tests`).

---

## 6. Primary Sources & Evidence Appendix

### A. `herdr` Primary Sources (`herdrdev/herdr`)
- **Repository:** `https://github.com/herdrdev/herdr` | **Homepage:** `https://herdr.dev`
- **Verified Commit:** `e8d7d9705a7a2c89cef4dd42079379f05685af87` (`2026-11-20`, Can Celik, PR #6107) | **Package Version:** `0.9.5` (`CHANGELOG.md:5`, `2026-10-14`)
- **GitHub Org Snapshot (`api.github.com/orgs/herdrdev/repos`, `2026-12-04`):** `herdr` (54,149 stars, 4,375 forks, 544 open issues, Apache-2.0), `herdr-app` (3,860 stars), `herdr-core` (1,067 stars), `herdr-layout-examples` (38 stars), `herdr-nix` (30 stars).
- **Key Inspected Source Files:**
  - `Cargo.toml:6-7,23-99` — package description, Apache-2.0 license, Rust deps (`ghostty-vt`, `portable-pty = "=0.9.0"`, `ratatui 0.30`, `crossterm 0.29`, `tokio 1`, `interprocess 2.4.2`, `bincode 2`, `schemars 1.2.1`, `zbus`).
  - `README.md:29-56`, `AGENTS.md:36,66-95,170` — core abstraction, install paths, Generation-1 wire contract, `herdr-core` split.
  - `skills/herdr/SKILL.md:8-18,45,55-75,91-105,134,145-147,200-214` — agent operating manual, ID allocation, `HERDR_ENV` vars, `agent prompt --wait` 5s activity gate & `agent_blocked`, temp-file scrollback fallback, exit codes.
  - `src/cli.rs:47-53,114-138,157-244` — `AGENT_HELP_FOOTER`, `--skill`, CLI command groups, self-update channels.
  - `src/detect/mod.rs:11-39,42-121`, `src/detect/manifests/claude.toml:7-120`, `src/detect/manifest_update.rs` — `Agent::ALL` (24 agents), `SCREEN_MANIFEST_AGENTS` (22 manifests), dual-authority arbitration, hot-reloadable manifests.
  - `src/integration/registry.rs:7-29` — 17 native hook/plugin integrations.
  - `src/ipc.rs:39-126,181-182`, `src/api/schema.rs:45-148`, `src/api/schema/agents.rs:11-21,71-197,244-246`, `src/api/schema/events.rs:18-85`, `src/api/schema/plugins.rs:49-80` — socket/named-pipe IPC, 100+ typed JSON methods, 27 event variants, plugin schema.
  - `src/worktree.rs:21-32,154-169`, `src/remote/` — native Git worktree lifecycle, `--trust-repository` safe-directory gating, SSH remote machine aggregation.
  - `src/persist/io.rs:11-67`, `src/persist/snapshot.rs:12-154`, `src/persist/writer.rs:82,118`, `src/agent_resume.rs:58-89`, `src/config/model.rs:61-81,267-326,1042-1044` — atomic persistence with dir-`fsync`, `SNAPSHOT_VERSION = 3`, 48 rolling snapshots, validated agent resume, TOML config sections.
  - `src/server/handoff.rs:20-66,146` — Unix `SCM_RIGHTS` live PTY FD handoff (`FDS_PER_MESSAGE = 64`, `READY_TIMEOUT = 30s`).
  - `src/plugin_installations.rs:9-176` — generational `.in-use` `lock_shared()` plugin updates.

### B. ULTRON / HPP Primary Sources (`/home/jvroig/Dev/ULTRON` & `/home/jvroig/Dev/ULTRON_IMPERATIVE`)
- **Repositories:** `ULTRON` (`94c5f86`, MIT), `ULTRON_IMPERATIVE` (`47c72f7`), `TheHousePartyProtocol` (`908a14a`)
- **Verification Baseline:** `python3 -W error -m unittest discover -s tests -q` → **107 tests passing** (`tests/test_ultron_core.py`: 3,397 lines; `tests/test_ultron_web.py`: 400 lines) + 30-run `ULTRON_standard_tests` shakeout suite (`opencode`, `pi`, `dsh`, `codex`, `antigravity`).
- **Key Inspected Source Files:**
  - `ultron/core/core.py` (~7,980 lines):
    - `L5,19-42,52-99,149-162` — stdlib imports, portable model tiers, `VALID_WORKSPACES`, 23 `PRIME_ONLY_COMMANDS`, `ROLE_CLAUDE_SETTINGS` (`bgIsolation: none`), `lifespan`.
    - `L199-207,228-309,347-377,478-495,510-531` — brace-safe templating, model resolution, `atomic_write_json`, `detect_target_repo_guidelines`.
    - `L534-637,640-870,873-1197,1200-1547,1725-2387,2390-2400` — `HarnessAdapter` contract and all 6 adapters (`AntigravityAdapter`, `ClaudeCodeAdapter`, `OpenCodeAdapter`, `QueuedTurnAdapter`, `PiAdapter`, `DshAdapter`, `CodexAdapter`, `HARNESS_ADAPTERS`, `_watch-queues`, `probe()` gap at `L1710,2030-2043`).
    - `L2495-2541,2825-3245,3251-3438,3466-4910` — POSIX `flock`, Projects catalog, 6 blueprints + `save-blueprint`, team/role lifecycle (`create-team`, `spawn-team`, `stop-team`, `liveness`, `directory`, `render_spawn`).
    - `L4917-5111,5587-5724,5726-6165,6468-7111` — JSONL board visibility & `_fold_thread_jsonl`, `reclassify`, `_format_spawn_context_block`, Prime Decisions Ledger, `verify --prune-orphans`, 54-subcommand CLI parser (with `--as`/`--body`/`--target`/`--message` aliases in `c9c0235`) & `PRIME_ONLY_COMMANDS` guard.
  - `ultron/core/templates/role_context.md.tmpl` — unified Board & Doorbell CLI quick reference (`94c5f86`).
  - `ultron/core/web.py` (535 lines) + `ultron/core/web/` (4,407 lines) — read-only Mission Control HTTP server & ETag/304 SPA.
  - `ultron/core/threads/.gitattributes:1-2`, `ultron/core/.gitignore:1-7` — `*.jsonl merge=union` and `.runtime/` gitignore split.
  - `docs/HARNESSES.md:77-79,145-158`, `docs/ARCHITECTURE.md:68-97,161-162,250-332,394,473-495,634,648-668`, `ultron/core/ULTRON_PRIME.md:9,19-20,50,183-218`, `AGENTS.md:3,17-46`, `README.md:5,7,134-136,183` — architecture, harness matrix, governance rules, and verified documentation drift.

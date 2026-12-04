# Competitive & Architectural Analysis: Herdr vs. ULTRON / HPP

- **Date:** 2026-12-04
- **Subject:** [`herdrdev/herdr`](https://github.com/herdrdev/herdr) ([`herdr.dev`](https://herdr.dev)) vs. **ULTRON** / **The House Party Protocol (HPP)**
- **License:** Apache 2.0 (Herdr)

---

## 1. Executive Summary

**Herdr** and **ULTRON / HPP** solve adjacent problems at **different layers of the multi-agent stack** — they are far more **complementary** than mutually exclusive:

- **Herdr** is an **agent-aware terminal runtime & multiplexer** (*"tmux rebuilt for AI coding agents"*), written in Rust (`herdr-core` / `hc`). It owns persistent pseudo-terminals (PTYs), detects semantic agent states (`working`, `blocked`, `idle`, `done`), isolates parallel work via native Git worktrees, and exposes a JSON CLI + socket API (`herdr agent prompt`, `herdr agent wait`) plus TUI/desktop clients for local and remote SSH/Tailscale supervision.
- **ULTRON / HPP** is a **pure Git-native organizational orchestration & governance framework** (Python stdlib, zero daemon). It owns the *organizational* layer: an arbitrary `N`-layer team hierarchy (`Layer 1..N`), centralized Prime provisioning authority, inherited role charters and Team Blueprints, harness-enforced `--read-only` reviewers, visibility-scoped JSONL message boards (`personal` | `team` | `global` + `--with-team`), and autonomous Prime Decision logs across 6 mixed harnesses (`antigravity`, `claude-code`, `codex`, `opencode`, `pi`, `dsh`).

**Bottom line:** Herdr excels at **runtime supervision, PTY state visibility (`blocked`), Git worktrees, and interactive human attach/detach**. ULTRON / HPP excels at **org governance, durable Git-native institutional memory, strict role boundaries, and structured multi-team protocols**. In fact, ULTRON / HPP could run *on top of* Herdr (via a future `HerdrAdapter`) to get the best of both worlds.

---

## 2. Side-by-Side Architecture Comparison

| Dimension | Herdr (`herdrdev/herdr`) | ULTRON / HPP |
|---|---|---|
| **Primary Abstraction** | `Session -> Workspace -> Tab -> Pane` (terminal runtime) | `Prime -> N-Layer Teams -> Flat Peer Roles` (org chart) |
| **Core Stack** | Rust daemon (`herdr-core` / `hc`) + TUI / desktop app | Pure Python 3 stdlib + Git (no persistent daemon required) |
| **How Agents Run** | Interactive CLIs hosted inside persistent PTYs | Headless CLI / HTTP / daemon adapters (`HarnessAdapter`) |
| **Supported Agents / Harnesses** | 15+ CLI agents via PTY wrapping (Claude Code, Codex, OpenCode, Pi, Cursor, Copilot CLI, Devin, Qwen Code, Grok CLI, Antigravity CLI, plain shells) | 6 structured adapters (`antigravity`, `claude-code`, `codex`, `opencode`, `pi`, `dsh`), mixable per-team and per-role |
| **State Detection & Liveness** | Semantic PTY/UI inspection: `working`, `blocked` (e.g., waiting on permission/trust prompt), `idle`, `done` | Process/session existence (`liveness`) + Safety Cron ticks; cannot currently detect interactive permission-prompt stalls inside a live session |
| **Inter-Agent Communication** | Ephemeral terminal IPC via CLI/socket (`herdr agent prompt`, `herdr agent wait`) | Persistent, auditable Git-native JSONL message board (`*.jsonl`, `merge=union`) + reactive doorbell (`whois` + `doorbell`/`send_message`) |
| **Persistence & Memory** | Restores terminal layouts and resumes supported CLI sessions | Durable `personal` / `team` / `global` threads, `decisions` logs, `projects` catalog, and `TRANSCRIPT.md` exports versioned in Git |
| **Parallel File Isolation** | First-class `herdr worktree create` (each agent gets its own Git worktree + branch) | Shared `--target-repo` across most CLI adapters (relies on charter file-ownership discipline; `branch` mode not uniform across harnesses) |
| **Provisioning Governance** | Decentralized — any agent with the Herdr skill can spawn panes/workers | Strictly centralized — only `PRIME` can `create-team`, `spawn-team`, `stop-team`; specialists are blocked from spawning |
| **Read-Only Reviewer Enforcement** | Convention / prompt-based (depends on external orchestrator skill) | First-class `--read-only` flag enforced at the harness level (Pi `--tools`, Codex Landlock sandbox, OpenCode `PermissionRuleset`, DSH cwd isolation) |
| **Multi-Machine / Remote UX** | Unified window supervising local + remote SSH/Tailscale hosts; attach/detach without killing agents | Local HQ + external `--target-repo` paths; headless operation (human cannot easily attach to an interactive sub-agent prompt) |
| **Workflow & Team Templates** | Community plugin/skill marketplace (`herdr-orchestrator`, etc.) | Built-in `blueprints` + `save-blueprint`, inherited `AGENTS.md` charters, and `permanent` vs `--ephemeral` lifespans |

---

## 3. Similarities

1. **Both reject ad-hoc terminal chaos and manual prompt-pasting** in favor of programmatic, JSON-emitting CLI primitives (`herdr ...` vs. `core.py --json ...`).
2. **Both are harness-agnostic** — designed to host Claude Code, Codex, OpenCode, Pi, and others rather than locking into a single vendor's agent loop.
3. **Both solve reactive agent wakeup without naive polling** — Herdr via `herdr agent wait` / `--wait` state transitions, ULTRON / HPP via the reactive doorbell + serialized `flock` turn queues (`QueuedTurnAdapter`).
4. **Both keep the core open-source and local-first** (no SaaS control plane required).

---

## 4. Where Herdr Has Clear Advantages (Gaps in ULTRON / HPP)

1. **Semantic `blocked` State Detection (Huge Operational Gap):**
   - Herdr immediately detects when a pane is `blocked` waiting for a trust/permission prompt or human input.
   - In ULTRON / HPP, we saw this exact pain point during our 2026-12-03 shakedown: when `t001-ag/writer` paused on an external-workspace `write_file` approval prompt, `liveness` still reported the conversation alive and nothing surfaced the block until manual transcript inspection.
2. **First-Class Git Worktree Isolation (`herdr worktree create`):**
   - Running multiple read-write specialists concurrently in the same directory works when roles own disjoint files (as in `TEST_004` and `TEST_005`), but invites `.git/index.lock` collisions and edit conflicts on overlapping refactors. Herdr solves this cleanly at the workspace layer with managed worktrees.
3. **Interactive Attach / Detach for Human Unblocking:**
   - Because Herdr hosts real interactive PTYs inside a persistent server, a human can attach to a `blocked` pane (even over SSH/Tailscale), click/type approval (e.g., Claude Code's folder trust prompt), and detach without killing the agent. ULTRON / HPP's headless `exec`/`--json` adapters cannot be interactively attached to mid-turn.
4. **Broader CLI Coverage with Lower Maintenance:**
   - Wrapping any CLI in a PTY gives Herdr 15+ agents out of the box, whereas ULTRON / HPP must maintain bespoke headless flag/JSONL parsing per harness (e.g., Pi `0.74.x` vs `1.x`, DSH Cordis YAML patches, Codex `resume` sandbox flags).

---

## 5. Where ULTRON / HPP Has Clear Advantages (Gaps in Herdr)

1. **Formal Org Design & Anti-Sprawl Governance:**
   - Herdr intentionally stays unopinionated at the org layer — any agent given the Herdr CLI skill can spawn arbitrarily many sibling panes. ULTRON / HPP enforces **sole Prime provisioning**, **`N`-layer team trees**, **single-external-bridge leads**, and **auto-archiving `--ephemeral` pods** to prevent runaway token burn and uncontrolled agent sprawl.
2. **Durable, Visibility-Scoped Git-Native Board & Institutional Memory:**
   - Herdr's `prompt` / `wait` IPC is runtime-only (ephemeral terminal streams). ULTRON / HPP's append-only JSONL threads (`personal`, `team`, `--with-team`, `global`) and `decisions` records give teams persistent cross-campaign memory, auditable review trails, and conflict-free Git sync (`merge=union`).
3. **Built-In Review Rigor & Harness-Level `--read-only` Enforcement:**
   - ULTRON / HPP treats skeptical Tier-2 review as a first-class architectural primitive, physically restricting `qa` / `reviewer` roles from mutating source code across harnesses. Herdr has no native read-only role enforcement.
4. **Structured Headless Determinism & Zero-Daemon Simplicity:**
   - PTY screen scraping can be brittle when upstream CLI TUIs change formatting. ULTRON / HPP's structured headless adapters (`--json`, HTTP `/session`, `agentapi`) plus zero-daemon Python stdlib make it trivially scriptable, CI-testable (`107/107` deterministic unit tests), and easy to benchmark (`ULTRON_standard_tests`).

---

## 6. Actionable Takeaways for ULTRON / HPP

Rather than competing with Herdr, there are **three high-leverage ideas** worth considering for ULTRON / HPP's roadmap:

1. **Add First-Class Git Worktree Support (`--workspace worktree`):**
   - Auto-provision per-role or per-team Git worktrees under `<target_repo>` (or `~/.ultron/worktrees/`) on `spawn-team` and clean/merge on `stop-team`, eliminating `.git/index.lock` and file-collision risks for parallel read-write specialists.
2. **Richer `liveness` States (`working` / `idle` / `stalled` / `blocked`):**
   - Extend `liveness` beyond alive/dead to inspect turn-worker queue depth, last stdout timestamp, and known error/approval patterns so Safety Cron immediately flags a stalled or approval-blocked role.
3. **Optional `HerdrAdapter` (Complementary Integration):**
   - Because Herdr exposes a clean JSON CLI (`herdr workspace create`, `herdr agent prompt`, `herdr agent wait`, `herdr agent list`), a thin `HerdrAdapter` in ULTRON / HPP would let ULTRON / HPP serve as the **org/governance/board brain** while delegating **PTY hosting, 15+ CLI agents, remote SSH machines, and interactive human attach** to Herdr.

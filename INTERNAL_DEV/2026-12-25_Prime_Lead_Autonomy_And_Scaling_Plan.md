# Spec & Implementation Plan: PRIME↔Lead Autonomy & O(exceptions) Scaling Defaults

- **Date:** 2026-12-25 *(Updated 2026-12-26 with Carbon Council `SURGICAL-SCALPEL+` Upgrades)*
- **Status:** Implemented
- **Scope:** Mainstream `ULTRON` (`/Users/jvroig/Dev/ULTRON`) first, then `TheHousePartyProtocol` (`/Users/jvroig/Dev/TheHousePartyProtocol`) once all tests pass (`ULTRON_IMPERATIVE` synced later on explicit User go-ahead).
- **Origin:** Multi-day `BenchmarkWorld_RND` stress test in `ULTRON_IMPERATIVE` (Dec 22–25: 36 teams, 181 threads, 4,991 posts, 98 decisions) + two independent read-only councils (`org-autonomy-council` on 4× `gemini-4-neon-medium` + `carbon-org-council` on 4× `gemini-4-carbon-medium`).

---

## 1. Problem Statement & Root Causes

During multi-day multi-team R&D in `ULTRON_IMPERATIVE`, **ULTRON PRIME** became the operational bottleneck — acting as de facto Team Lead while actual Team Leads behaved like passive relays:

| Day | Total Posts | PRIME Posts | Lead Posts | Specialists | `prime_autonomous` Decisions |
|---|---:|---:|---:|---:|---:|
| Dec 22 *(pre-intervention)* | 1,819 | 173 (9.5%) | 662 (36.4%) | 984 (54.1%) | **44** |
| Dec 23 *(LEAD_CHARTER.md added)* | 2,225 | 167 (7.5%) | 1,080 (48.5%) | 978 (44.0%) | **19** |
| Dec 24 *(post-intervention)* | 191 | 23 (12.0%) | 105 (55.0%) | 63 (33.0%) | **2** |
| Dec 25 *(morning direction)* | 24 | 11 (45.8%) | 12 (50.0%) | 1 (4.2%) | **0** |

Auditing `/Users/jvroig/Dev/ULTRON` against that real workload revealed **6 structural root causes** in ULTRON's defaults:

1. **No PRIME↔Lead Decision Boundary:** Neither `lifecycle.py:routing_summary`, `lead_role.md.tmpl`, nor `ULTRON_PRIME.md` states what a Lead can decide autonomously vs. what requires PRIME. Leads default to asking permission ("Ask PRIME" gravity well), and Red Line #5 ambiguity caused teams to pause before pivoting `v1 -> v2`.
2. **O(N_teams) Safety Cron Scraping & Thread-Level Tag Folding:** `ULTRON_PRIME.md:220` instructs PRIME to run `liveness`, `list --all --status open`, and `view --tail 10` every 10–15 minutes.
   - At 50 teams / 200 agents, `liveness` dumps **200 rows (~14.8 KB)** even when every agent is healthy.
   - `board.py:216` folds tags at the **thread level** (`agg_tags`), not the post level: `list --tag status` and `search --tag` (`board.py:717`) return noisy thread matches, and `view --tail 10` missed **50% (7/14)** of real `ULTRON_IMPERATIVE` latest `status` posts (buried 12–89 replies back) while burning **240.8 KB**.
3. **200-Agent Role Cron Storm, Antigravity Zombie Crons & Sequential `O(N)` Probes:**
   - `adapters/base.py:87` instructs **every role** (all 4–5 per team) to arm a `*/30` cron when `"campaign": "active"` — burning ~400 idle LLM turns/hr at 50 teams.
   - `stop-team` intentionally leaves `"campaign": "active"` in `team.json` (for crash-respawns), and Antigravity has no kill-conversation RPC. Without a self-disarm check, stopped Antigravity roles keep firing zombie crons for hours (verified live on `carbon-org-council/analyst`: fired nearly 5 hours post-stand-down at ~228K context tokens/tick).
   - `teams.py:790` (`directory <team>/<role>`) probes all 200 agents instead of scoping to that agent's team, and `AntigravityAdapter.probe()` runs sequentially (`14.74s` for 200 agents vs `4.74s` parallelized).
4. **Passive Middle-Phase Blueprint Leads:** All 4 execution blueprints (`coding-light`, `ui-studio`, `tech-docs`, `thought-leadership`) tell Leads to step back during middle phases ("step in only if escalated"), creating a leadership vacuum that PRIME fills.
5. **No Standing Service / Non-Blocking Audit Guilds or Span-of-Control Trigger:** `ULTRON_PRIME.md §3` omits horizontal standing service/audit guilds (`--with-team`, zero veto) and a `<= 6–8` L1 team span-of-control trigger (grouping larger domains under L1 Program Leads).
6. **Unsafe Shared-Tree HQ Git Checkpoints:** Raw `git add ultron/core/threads ultron/hive && git commit` sweeps concurrent specialist staged files in `.git/index`, omits `decisions`/`projects`/`model_preferences.json`, and sweeps untracked `roles/*/workspace/*` scratch files into Git.

---

## 2. Design Principles & Anti-Features ("What We Will NOT Build")

- **Net-Negative / Zero-Cruft Prompts:** Deduplicate `role_context.md.tmpl` so rendered role prompts are **smaller** than today (`-478..-2,050 B` across golden fixtures), locked by `test_prompt_charter_byte_budgets`. Never force-inject board threads or decisions at spawn.
- **Single Source of Truth (`lifecycle.py:routing_summary`):** Define Lane A, 6 Red Lines, 5-field `status` schema, and `blocker`/`escalate` rules **once** in `routing_summary`; custom and blueprint templates reference them rather than duplicating them.
- **No Manual `set-status blocked/open` Escalation Choreography:** Used `0 / 181` times in `ULTRON_IMPERATIVE`; manual toggling causes silent drops and infinite re-alert loops. Replaced by fold-time **`digest --unanswered`**.
- **Two-Cron Model for PRIME (Zero Mental Tick/Clock Counting):** Staggered **Cron 1** (`*/10` or `*/15` Exception Heartbeat — owns HQ git checkpoints & respawns) + **Cron 2** (`5 * * * *` Hourly Portfolio Pulse & Spot-Audit — strictly read-only).
- **No Blocking Approval/Veto Power for Audit Guilds:** Standing audit/review teams sample, challenge, and flag — they never gate delivery.
- **No Registry Schema Migrations & No Module DAG Coupling:** Zero `team.json`/JSONL schema changes; `lifecycle.py:probe_liveness` MUST NOT import `board.py` (preserves `test_static_ast_dag_is_acyclic_and_stdlib_only`).
- **No `git stash` / `--autostash` in HQ Checkpoints:** Both race concurrent specialist edits/index state. Use `.gitignore` `workspace/` rules + 7-line stash-free pathspec-isolated `git add -N && git commit --only`.
- **Preserve `test_respawn_keeps_campaign_active`:** Do NOT clear `"campaign": "active"` in `disable_team`; disarm role crons dynamically via `Status: disabled` / `Campaign: off` / `Active Child Teams: 0`.
- **Non-Waivable Independent QA:** Active Conductor Leads may never waive independent QA / Auditor / Critic certification.

---

## 3. Specification

*(Ordered by bisectable commit order: **Commit 1 = Phase 1b CLI & Runtime Primitives**, **Commit 2 = Phase 1a Net-Negative Charter/Template/Blueprint Defaults** so Commit 1 never instructs agents to run unimplemented CLI flags.)*

### Commit 1 (Phase 1b) — Minimal Exception-Surface CLI & Runtime Primitives (~180 LOC)

#### 1b.1 Shared UTC Timestamp Parsing (`ultron/core/utils.py`, ~26 LOC)
- **`parse_iso_utc(raw: str) -> datetime`:** Parses ISO-8601 strings (converting `Z` or offsets to tz-aware UTC `datetime`) using `now_iso()` conventions — avoids ASCII lexicographical bugs when `microsecond == 0` vs `!= 0` (`'.' < 'Z'`).
- **`parse_since_cutoff(since: str, now_utc: Optional[datetime] = None) -> datetime`:** Accepts relative durations `^(\d+)([smhd])$` (`value > 0`, e.g., `30m`, `2h`, `7d`, `90s`) OR ISO-8601 timestamps; normalizes naive `now_utc` to UTC; fails loud with `ValueError` on invalid/non-positive input.

#### 1b.2 Post-Level Digest (`--unanswered`), Fractal Scoping & `search --tag` Fix (`ultron/core/board.py`, ~78 LOC)
- **`BoardMixin.digest_posts(...)`:**
  - Signature (matching `BoardMixin` naming `as_agent` / `show_all`):
    ```python
    def digest_posts(
        self,
        *,
        as_agent: Optional[str] = None,
        show_all: bool = False,
        visibility: Optional[str] = None,
        team_slug: Optional[str] = None,
        status: Optional[str] = None,
        tags: Optional[Any] = None,
        since: Optional[str] = None,
        unanswered: bool = False,
        include_child_layers: bool = False,
        latest_per_thread: bool = False,
        max_chars: int = 600,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
    ```
  - **Validation Guards:** `max_chars < 0` → `ValueError`; validate `visibility`, `team_slug`, `since`, and comma-separated `status` tokens against `VALID_THREAD_STATUSES` (no single-value argparse `choices`).
  - **Lazy-Store Precision:** Short-circuit `if not self.threads_dir.is_dir():` (after input/viewer validation so `PermissionError`/`ValueError` still fire) before acquiring `self._lock`.
  - **Access Control:** Reuses `_resolve_viewer(as_agent, show_all)` and `_can_access_thread(...)` verbatim.
  - **Post-Level Filtering & Strict AND-Semantics:** Filters each post's own `p["tags"]` via `tags_match` (with `escalate`/`escalation` + root `category == "escalation"` canonicalization so legacy escalation posts are caught), and filters `parse_iso_utc(p["created_at"]) >= cutoff_dt` (inclusive) when `since` is set.
  - **Fold-Time `--unanswered` (Channel-Separated & Fractal-Scoped):**
    - Tracks two independent channels per thread (`open_blocker_targets` for internal `blocker` posts vs. `open_escalate_targets` for upward `escalate` posts) so a specialist `blocker` → Lead `escalate` chain on the same thread never swallows either channel.
    - Routes each `escalate` post strictly to the team's **direct superior** (`parent_team/lead`, falling back to `PRIME_ID` if parent is disabled or absent — never leaking `L2 -> PRIME` unless `--include-child-layers` is explicitly passed, and never misrouting via `with_team`).
    - When the target superior (or `PRIME_ID`) posts a subsequent reply on that thread, that channel clears automatically (zero manual `set-status blocked/open` needed).
    - Tagless `--unanswered` returns the viewer's unified unanswered inbox across both channels.
  - **Ordering, Paging & Item Fields:** Sorts descending by `(parse_iso_utc(created_at), post_id)`, pages via `utils.slice_page(items, limit, offset)`, truncates `content` to `max_chars` (`0` = lossless, honored in `--json`), and includes `thread_id`, `post_id`, `thread_title`, `thread_status`, `visibility`, `team_slug`, `with_team`, `owner_agent`, `author`, `created_at`, `tags`, `content`, `truncated` (works directly with `format_scope_badge(item)`).
- **`BoardMixin.search_page` (`board.py:717`, 1-line fix):** When `--tag` is supplied to `search`, match against each post's own `p["tags"]` rather than thread-level `agg_tags` (eliminates ~93.7% false-positive noise).

#### 1b.3 On-Demand Decision Pulls (`ultron/core/decisions.py`, ~10 LOC)
- Add optional `since: Optional[str] = None` to `list_decisions(...)` via `parse_since_cutoff` (with virgin-repo lazy short-circuit before `self._lock`), wired to `decisions --since <dur|iso>` so Leads pull recent rulings in `O(1)` at milestones without `--limit 5` burst loss.

#### 1b.4 Scoped `directory`, Parallel `probe()`, & Exception-Only `liveness` (`teams.py`, `lifecycle.py`, `adapters/antigravity.py`, `adapters/opencode.py`, ~45 LOC)
- **`teams.py:790` (`directory`):** When positional `<team>/<role>` is queried without `--team`, infer `probe_team = clean_aid.split("/")[0]` so `directory` probes only that team's roles (`200 -> 4` probes) instead of the entire Hive. Also expose `Active Child Teams: <N>` on Lead directory output so Leads dynamically know whether they supervise active child teams.
- **`lifecycle.py` (`probe_liveness`):**
  - Short-circuit lock-free when `sessions.json` does not exist (virgin-repo clean).
  - Add `problems_only: bool = False` and additive `summary` dict: `{"total", "alive", "gone", "errored", "other", "teams_total", "teams_with_problems"}`.
  - When `problems_only=True`, filter `agents` to `state != "alive"`; preserve exit code `1` in `cli.py` whenever any agent is in `("gone", "errored")`; handle `total == 0` cleanly.
  - **Zero `board.py` import** in `lifecycle.py`.
- **`adapters/antigravity.py:119` (`probe`):** Parallelize `agentapi get-conversation-metadata` calls with `ThreadPoolExecutor(max_workers=16)` and per-call `timeout=5` (3× faster live, isolated per-agent timeout errors).
- **`adapters/opencode.py:274` (`probe`):** Scope status-directory scan to queried `agents` (`1 LOC`, 50× faster OpenCode `directory`).

#### 1b.5 CLI, Formatter, Facade, `.gitignore` & Docs Wiring
- **`cli_parser.py`:** Add `digest` (`--as`, `--all`, `--visibility`, `--team`, `--status`, `--tag`/`--tags` `action="append"`, `--since`, `--unanswered`, `--include-child-layers`, `--latest-per-thread`, `--max-chars`, `--limit`, `--offset`, `--json`), `liveness --problems-only`, `decisions --since`, and update `SKILL_QUICK_REFERENCE`.
- **`formatters.py`:** Add `format_digest_posts(result)` using `format_scope_badge(item)`. Emit `[ULTRON Digest] 0 unanswered post(s) matched.` when `unanswered=True` and empty. Truncation footer names exact `post_id` and `view <thread_id> --full` or `digest ... --max-chars 0` (**never** `--tail 5`).
- **`cli.py` & `core.py`:** Wire `digest`, `liveness --problems-only`, `decisions --since`; update singular `"Safety Cron"` reminders (`cli.py:489, 552`); re-export `format_digest_posts` in `core.py` (stays well under 250 lines).
- **`.gitignore`:** Add `ultron/hive/**/roles/*/workspace/*` and `!ultron/hive/**/roles/*/workspace/.gitkeep` (`hpp/hive/...` in HPP) so specialist scratch files are never swept into HQ commits.
- **Docs (`ultron/core/README.md`, `docs/ARCHITECTURE.md`):** Document `digest`, `liveness --problems-only`, and `decisions --since` (explicitly noting `digest` is on-demand, never auto-injected at spawn).

---

### Commit 2 (Phase 1a) — Net-Negative Charter, Template & Blueprint Defaults

#### 1a.1 Zero-Cron Specialists + Dynamic Self-Disarm Supervisor Crons (`ultron/core/adapters/base.py`, ~8 LOC)
- Update `HarnessAdapter.campaign_cron_instruction(self, ctx=None)` (passing `ctx` at `base.py:145`):
  - **Specialists (`role != "lead"`):** *"Do **not** arm a recurring cron (you are reactive to doorbells; your Lead and PRIME monitor liveness)."*
  - **Leads (`role == "lead"`):** *"If `directory` shows `Campaign: active` AND `Active Child Teams > 0`, arm a `*/30 * * * *` supervisor cron (tool: `{self.cron_tool}`). On every tick, check `directory` first: if `Status: disabled`, `Campaign: off`, or `Active Child Teams: 0`, immediately cancel your cron and end your turn."*

#### 1a.2 Universal Org Contract (SSOT) in `ultron/core/lifecycle.py` (`routing_summary`, lines 105–120)
- **Lead branch (`r_slug == "lead"`):**
  - Update Cross-Team Board Rule to include lateral service/audit guilds (`--with-team <other-team>` for parent/child or lateral service/audit handoffs).
  - Add 3 razor-terse bullets:
    - **Autonomous Authority (Lane A — Announce & Go On):** Decide everything inside your team's mission (designs, task order, tradeoffs, test plans, killing/pivoting a missed `v1 -> v2` with a fresh pre-run bar), announce on the team thread, and keep moving — silence means proceed. Never waive independent QA/Audit/Critic certification.
    - **Escalate UP Only on the 6 Red Lines (Lane B):** Post `--tags "escalate"` and doorbell your superior **only** for: (1) User input/approval or external publishing/paid spend, (2) spawning/stopping/re-orging teams, (3) mission scope or Dispatch Resource/Quota Envelope breach, (4) unresolved cross-team conflict, (5) retroactively lowering acceptance bars after results are known, or (6) unrecoverable tool/auth/permission deadlock (for Claude Code heredoc/parser false alarms, write scripts to `workspace/` first; never ask PRIME to proxy-execute team scripts).
    - **Milestone Pulse & Decision Pull (Doorbell Silence):** At milestones or blockers, check `decisions --since 6h` for fresh rulings and post a ≤10-line `--tags "status"` update (`Done / Now / Decisions / Risks / Needed: none|<item>`). Do **not** doorbell your superior for routine `status` posts — doorbell only for final delivery, blockers, or Lane B Red Lines.
- **Specialist branch (`else`):**
  - Replace/merge line 118 (`Escalate Blockers & Route External Comms Through Team Lead`) to eliminate verb collision with `--tags "escalate"`:
    - **Internal Blockers & External Comms:** Route blockers and all external comms through `{clean_team}/lead`. Never pause waiting for User input or silently stall on a refused command — post the exact command/question with `--tags "blocker"` (reserve `--tags "escalate"` for Leads), doorbell `{clean_team}/lead`, and continue unblocked work. *(Posting a global lesson on the ULTRON board is allowed.)*

#### 1a.3 `ultron/core/ULTRON_PRIME.md`
1. **§1 Item 6 & §2 Boot:** Align to Two-Cron Model; add `liveness --problems-only` and `digest --all --unanswered` to Boot Sequence.
2. **§3 Hive Design:** Add **`<= 6–8` L1 Team Span-of-Control Trigger** (group larger domains under an L1 Program Lead team), **Dispatch Operating Envelopes** (explicit resource/quota/scope bounds upfront), **Horizontal Standing Service & Non-Blocking Audit Guilds** (`--with-team`, zero blocking veto), and **`@<team>/lead`-only PRIME replies** (do not bypass Leads).
3. **§4 Step 4 & §5 Stand-Down:** Arm Cron 1 whenever any team is active; arm Cron 2 for multi-team/long campaigns; deduplicate HQ git checkpoint to reference §6; explicitly list and cancel **all** active crons on stand-down (`manage_task(Action="list")` → kill all on Antigravity; `CronList` → `CronDelete` all on Claude Code).
4. **§6 Safety Cron Protocol — Staggered Two-Cron Model + Stash-Free Pathspec-Isolated HQ Checkpoint:**
   - **Cron 1 — Exception Heartbeat (`*/10 * * * *` or `*/15 * * * *`, mandatory while any team is active; exclusively owns HQ git checkpoints & respawns):**
     1. Run (chained with `;`, **never** `&&` since `liveness` exits `1` on `gone`/`errored`):
        ```bash
        python3 ultron/core/core.py liveness --problems-only ; \
        python3 ultron/core/core.py digest --all --unanswered
        ```
     2. **Hard Discipline:** Do **not** open healthy team threads or reply uninvited inside internal discussions. Never proxy-execute team scripts as a sudo workaround.
     3. **Stash-Free Pathspec-Isolated HQ Git Checkpoint** (never sweeps concurrent specialist staged files or `workspace/` scratch):
        ```bash
        set --
        for p in ultron/core/threads ultron/hive ultron/core/projects ultron/core/decisions ultron/core/model_preferences.json; do
          [ -e "$p" ] && set -- "$@" "$p"
        done
        if [ $# -gt 0 ] && [ -n "$(git status --porcelain -- "$@" ':(glob,exclude)ultron/hive/**/workspace/**')" ]; then
          git add -N -- "$@" ':(glob,exclude)ultron/hive/**/workspace/**' && \
          git commit --only -m "docs(board): checkpoint HQ state" -- "$@" ':(glob,exclude)ultron/hive/**/workspace/**' && \
          (git push origin main || { [ -z "$(git status --porcelain -uno)" ] && git pull --rebase origin main && git push origin main; })
        fi
        ```
     4. Inspect `errored`/`stalled` workers via `liveness <team> --explain` before unblocking/respawning; respawn `gone` teams (`stop-team` → `spawn-team`).
   - **Cron 2 — Hourly Portfolio Pulse & Spot-Audit (`5 * * * *` — staggered off `:00`, strictly read-only, recommended for multi-team or multi-hour campaigns):**
     1. Run `python3 ultron/core/core.py digest --all --status open,in_progress --tag status --since 90m --latest-per-thread` and check `list --all --status open,in_progress` for active work threads silent `> 60m` while roles are `alive` (nudging `@<team>/lead`).
     2. Spot-audit 1–2 active teams directly from source deliverables/transcripts for direction drift, and always inspect before final delivery to the User.
   - **Multi-Harness Note:** Host-cron harnesses (`opencode`, `pi`, `dsh`, `codex`) schedule two host crontab entries doorbelling `ultron-prime` with distinct payloads (`"Cron 1: Exception Heartbeat"` vs `"Cron 2: Hourly Portfolio Pulse"`); Claude Code campaigns >72h re-arm expired `CronCreate` jobs on wakeup.

#### 1a.4 Net-Negative Templates & Active Conductor Blueprints
- **`ultron/core/templates/role_context.md.tmpl`:** Deduplicate repeated board/doorbell instructions (`lines 30–41` vs `60–80`) for **net-negative role prompts (`-478..-2,050 B`)**; add compact `digest`, `decisions --since`, and `set-status <tid> <open|in_progress|blocked|resolved> --as {{AGENT_ID}}` quick-ref lines; note `status`, `blocker`, `escalate` as reserved operational tags.
- **`lead_role.md.tmpl`, `member_role.md.tmpl`, `team_agents.md.tmpl`:** Reference `routing_summary` SSOT cleanly without duplicating lists; include lateral service/audit guilds in `--with-team` wording.
- **Active Conductor Execution Blueprints (`{coding-light,ui-studio,tech-docs,thought-leadership}/roles/lead.md.tmpl`):** Upgrade middle-phase paragraphs to the 3-beat Active Conductor cadence (non-blocking 1-artifact direction check, immediate `blocker` sweep, ≤10-line milestone `status` pulse with Doorbell Silence; independent QA/Audit/Critic non-waivable). Align `thought-leadership` editorial escalations with Red Line #1 / `--tags "escalate"` and specialist `--tags "blocker"`.
- **Lateral `External Boundary` Parity across all 5 Blueprints:** Update `External Boundary` in `{coding-light,tech-docs,thought-leadership,brainstorm,brainstorm-deep}/team_agents.md.tmpl` for lateral Lead-to-Lead `--with-team` parity.

#### 1a.5 Golden Fixtures & Prompt Byte-Budget Guardrail
- Regenerate `tests/golden/render_spawn_{antigravity,claude-code,opencode}.json`.
- Add `test_prompt_charter_byte_budgets` in `tests/test_core_modularization.py` locking net-negative role prompt ceilings and `ULTRON_PRIME.md` byte cap.

---

## 4. Verification & Acceptance Criteria

| ID | Criterion | Verification Method |
|---|---|---|
| **AC-1** | `digest` filters strictly at the **post level** (`100%` recall on buried `status` posts), supports comma-separated `--status`, strict **AND-semantics** for `--tag`/`--tags`, tz-aware UTC `datetime` comparison, `max_chars < 0` guard, and `board.py:717` `search --tag` post-level fix. | Unit tests in `tests/test_ultron_core.py`. |
| **AC-2** | `digest --unanswered` separates `blocker` vs `escalate` channels, enforces direct-superior fractal scoping (`0` `L2 -> PRIME` leaks unless `--include-child-layers`), clears automatically on superior reply, enforces visibility isolation, and creates zero `.runtime/` side effects on virgin repos. | Unit tests + `test_lazy_store_invariant_and_virgin_repo_clean`. |
| **AC-3** | `decisions --since <dur|iso>` filters accurately with tz-aware UTC `datetime`s and virgin-repo short-circuit. | Unit tests in `tests/test_ultron_core.py`. |
| **AC-4** | `liveness --problems-only` returns `<500 B` healthy stdout, includes `errored` in `summary`, preserves exit code `1` on `gone`/`errored`, short-circuits lock-free on virgin repos; `directory <team>/<role>` scopes probes to that team + exposes `Active Child Teams`; `AntigravityAdapter.probe()` runs parallel (`ThreadPoolExecutor(w=16, timeout=5)`); `OpenCodeAdapter.probe()` scopes to queried agents. | Unit tests + `test_core_modularization.py` (acyclic DAG, zero `lifecycle -> board` import). |
| **AC-5** | 0-cron specialists + dynamic `Active Child Teams > 0` supervisor Lead cron with self-disarm on `Status: disabled` / `Campaign: off` / `Active Child Teams: 0`; `test_respawn_keeps_campaign_active` passes unchanged. | Unit tests + regenerated golden fixtures. |
| **AC-6** | Universal SSOT inheritance in `routing_summary` (custom + all 6 blueprints), net-negative `role_context.generated.md` byte counts locked by `test_prompt_charter_byte_budgets`, Active Conductor Leads across 4 execution blueprints, and lateral `--with-team` parity across all 5 blueprints. | Golden fixtures + `test_prompt_charter_byte_budgets`. |
| **AC-7** | `ULTRON_PRIME.md` implements staggered Two-Cron Model (`*/10` or `*/15` Cron 1 + `5 * * * *` read-only Cron 2), 7-line stash-free pathspec-isolated HQ git checkpoint, `.gitignore` `workspace/` rules, `<= 6–8` L1 span-of-control trigger, Dispatch Envelopes, and cancel-all stand-down. | Diff review + `.gitignore` verification. |
| **AC-8** | Full HPP parity with **0** `ultron` brand leaks (`grep -rni "ultron" hpp/ docs/ tests/` = 0 matches) and 100% passing test suites in both `ULTRON` and `TheHousePartyProtocol`. | `python3 -W error -m unittest discover -s tests -v` in both repos. |

---

## 5. Rollout Sequence

1. **Greenlight:** User approves this finalized plan.
2. **ULTRON Implementation (bisectable 2-commit rollout, pushed to `origin/main`):**
   - **Commit 1 (Phase 1b):** CLI & runtime primitives (`utils.py`, `board.py`, `decisions.py`, `teams.py`, `lifecycle.py`, `adapters/antigravity.py`, `adapters/opencode.py`, `formatters.py`, `cli_parser.py`, `cli.py`, `core.py`, `.gitignore`, `README.md`, `ARCHITECTURE.md`, and unit tests).
   - **Commit 2 (Phase 1a):** Net-negative charter/template/blueprint defaults (`adapters/base.py`, `lifecycle.py:routing_summary`, `ULTRON_PRIME.md`, `templates/*`, `blueprints/*`), regenerated golden fixtures, `test_prompt_charter_byte_budgets`, and this finalized `INTERNAL_DEV/` spec.
   - Verify `python3 -W error -m unittest discover -s tests -v` passes 100%.
3. **HPP Port:** Port both commits cleanly to `/Users/jvroig/Dev/TheHousePartyProtocol` with full HPP branding, verify **0** `ultron` matches and 100% passing test suite, commit & push to `origin/main`.
4. **IMPERATIVE Sync:** Hold until User explicitly asks to sync `ULTRON_IMPERATIVE`.

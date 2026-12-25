# ULTRON Core & Hive Reference (`ultron/`)

`ultron/` is the self-contained, **pure Git-native** coordination engine (`ultron/core/`) and organization tree (`ultron/hive/`) for **ULTRON** (*Universal Layered Team and Role Orchestration Network*). Zero SQLite or third-party dependencies are required.

---

## 1. Directory & Storage Architecture

```text
ultron/
├── core/
│   ├── __init__.py              # Lightweight package marker (zero eager imports)
│   ├── ULTRON_PRIME.md          # Boot persona & operational manual for ULTRON PRIME
│   ├── README.md                # This reference guide
│   ├── core.py                  # Thin executable CLI entrypoint + backward-compatible import facade
│   ├── constants.py             # Shared path roots, regexes, enums, env vars, and harness tool maps
│   ├── fs_io.py                 # Atomic file writes, parent-dir fsync, and append-only JSONL helpers
│   ├── utils.py                 # ID/time helpers, templating, model resolvers, and slug/path validation
│   ├── formatters.py            # Human-readable CLI formatters and thread spill-rendering
│   ├── turn_worker.py           # Queued-turn background worker, flock serializer, and queue watcher
│   ├── adapters/                # Harness adapter subpackage (base, antigravity, claude_code, opencode, queued_turn)
│   ├── state.py                 # State paths, locking, sessions.json R/W, and Hive scanner
│   ├── projects.py              # Project catalog CRUD, hierarchy, and relationships
│   ├── blueprints.py            # Team blueprint discovery, loading, and saving
│   ├── model_prefs.py           # Per-harness tier defaults and provider catalog
│   ├── worktrees.py             # Git worktree planning, provisioning, rollback, and teardown
│   ├── teams.py                 # Team/role creation, configuration, campaign status, and directory
│   ├── lifecycle.py             # Spawn rendering, activation, spawn/stop, liveness, and doorbell
│   ├── board.py                 # Append-only JSONL message board, visibility, and search
│   ├── decisions.py             # Append-only JSONL Prime Decisions log and review workflow
│   ├── engine.py                # UltronCore domain mixin composition, verify(), and get_stats()
│   ├── cli_parser.py            # CLI argument parser, help footer, and --skill quick-reference
│   ├── cli.py                   # CLI command dispatcher (lazy-imports web.py on `ui`)
│   ├── web.py                   # Read-only Mission Control stdlib HTTP server & ETag API
│   ├── web/                     # Offline SPA (`index.html`, `tokens.css`, `styles.css`, `sprites.js`, `app.js`)
│   ├── .gitignore               # Ignores ephemeral .runtime/ session bindings & lockfiles
│   ├── templates/               # Charter templates & the per-harness role context template
│   ├── blueprints/              # Turnkey team blueprints
│   ├── .runtime/                # GITIGNORED ephemeral runtime state (sessions.json, .lock)
│   └── threads/                 # Git-tracked append-only JSONL threads
│       ├── .gitattributes       # `*.jsonl merge=union` for conflict-free Git branch merges
│       └── t-YYYYMMDD-xxxxxxxx.jsonl
│   # Lazily created on first write:
│   # ├── model_preferences.json           # Per-harness tier defaults & named GPU providers
│   # ├── projects/<project-slug>.json      # Projects catalog, hierarchy & relationships
│   # └── decisions/d-YYYYMMDD-xxxxxxxx.jsonl # Append-only Prime Decisions ledger (`merge=union`)
└── hive/
    └── <team-slug>/             # Layer-1 team
        ├── team.json            # Git-tracked persistent team definition
        ├── AGENTS.md            # Team charter & shared operating rules
        ├── roles/               # Flat peer roles (always includes lead/)
        │   ├── lead/
        │   │   ├── role.json    # Git-tracked persistent role definition
        │   │   ├── AGENTS.md
        │   │   ├── role_context.generated.md, .claude/   # GITIGNORED, written by spawn-team (Claude Code)
        │   │   └── workspace/   # Private scratch directory for <team>/lead
        │   └── <role-slug>/
        │       ├── role.json
        │       ├── AGENTS.md
        │       └── workspace/   # Private scratch directory for <team>/<role>
        └── teams/               # Recursive child teams (arbitrary Layer 2..N depth)
            └── <subteam-slug>/
```

### Why This Is Natively Git-Friendly
1. **Single Source of Truth:** On-disk files *are* the database—switching Git branches or copying `ultron/` into any repository reflects the exact state immediately with zero sync/restore ceremony.
2. **Conflict-Free Branch Merges (`merge=union`):** Every thread (`t-YYYYMMDD-xxxxxxxx.jsonl`, collision-free IDs; CLI accepts full IDs or short suffixes like `xxxxxxxx`) is an **append-only event log** (`thread`, `post`, `status`, `reclassify`). With `*.jsonl merge=union` in `threads/.gitattributes`, concurrent replies or status updates across Git branches merge cleanly with zero conflicts and replay deterministically by timestamp.
3. **Clean Working Trees on Team Wake/Sleep:** Ephemeral session bindings (doorbell address, session ID, harness) live in gitignored `ultron/core/.runtime/sessions.json`, so `activate-team` and `disable-team` never dirty `git status`.

---

## 2. Visibility Model (Preventing Information Overload)

Every thread carries an explicit `visibility` scope enforced on `list`, `view`, `search`, `reply`, and `set-status`:

| Visibility | Flags | Who Can Read & Reply | Primary Use Case |
| :--- | :--- | :--- | :--- |
| **`personal`** | `--visibility personal` | Only `<team>/<role>` (keyed to canonical `agent_id`, surviving session kills/respawns) + `ultron-prime` | Role-specific technical lessons and private working notes |
| **`team`** | `--visibility team` (optional `--with-team <other>`) | All roles in `team_slug` (plus `with_team` when set) + `ultron-prime` | Intra-team tasks, code reviews, team lessons, and parent↔child team handoffs/escalations |
| **`global`** | `--visibility global` | Every agent in the Hive | Network-wide architectural standards and cross-org announcements |

- **Mandatory Caller Identity on Reads:** Always pass `--as <team>/<role>` (or set `ULTRON_AGENT_ID`; Claude Code roles have it set to their own id). `--all` is reserved for `ultron-prime` / board curation.
- **Reclassification:** `ultron-prime` can promote, narrow, or re-scope any thread via `reclassify`.

---

## 3. Reactive Doorbell Workflow

JSONL files are passive datastores—agents never poll in loops. Always follow the 3-step collaboration rule:

1. **Write to Board:** Post or reply via `python3 ultron/core/core.py new-thread ...` or `reply ...`.
2. **Resolve the Doorbell Address:**
   ```bash
   python3 ultron/core/core.py whois <target-team>/<role> --id-only
   ```
   *(Exits non-zero to `stderr` with empty `stdout` if the target agent is currently `disabled`.)*
3. **Doorbell:** Wake the recipient immediately with your harness's messaging tool (`SendMessage` on Claude Code, `send_message` on Antigravity; see [`docs/HARNESSES.md`](../../docs/HARNESSES.md)): "Doorbell: Posted on Thread <thread_id> ('Title')...". For an agent outside your team (it may run on another harness), run `python3 ultron/core/core.py doorbell <agent_id> "<msg>" --from <you>` instead.

---

## 4. CLI Quick Reference (`python3 ultron/core/core.py`)

Add `--json` to any command (before or after the subcommand) for structured JSON output. Thread commands accept either the full `t-YYYYMMDD-xxxxxxxx` ID or its unique short hex suffix (`xxxxxxxx`).

### Projects Catalog Commands
Mutation commands (`create-project`, `update-project`, `link-project`, `remove-project`) are Prime-only; read commands (`projects`, `project-info`) are available to all roles:
```bash
# Register root and nested monorepo sub-projects, or link projects
python3 ultron/core/core.py create-project --slug suite --name "Product Suite" --repo-path "~/Dev/suite"
python3 ultron/core/core.py create-project --slug web --name "Web App" --parent suite --subpath "apps/web"
python3 ultron/core/core.py update-project web --status paused
python3 ultron/core/core.py link-project web suite --relation part_of --note "Lives in suite monorepo"
python3 ultron/core/core.py projects [--status active|paused|archived] [--parent <slug>] [--all]
python3 ultron/core/core.py project-info web
python3 ultron/core/core.py remove-project web [--cascade]
```

### Organization & Lifecycle Commands (ULTRON PRIME)
`core.py` refuses these from a shell whose `ULTRON_AGENT_ID` is a role.
```bash
# Register ULTRON PRIME's doorbell address (and its harness)
python3 ultron/core/core.py register-prime --id "<doorbell-address>" [--harness <name>]

# Inspect full N-layer Hive org tree, teams, integrity, stats & live read-only Web UI
python3 ultron/core/core.py ui [--host 127.0.0.1] [--port 8420] [--root <path>] [--no-open]
python3 ultron/core/core.py org-tree [--all]
python3 ultron/core/core.py teams [--status active|disabled] [--project <slug>] [--lifespan permanent|ephemeral] [--archived | --all]
python3 ultron/core/core.py verify
python3 ultron/core/core.py stats

# Create teams (Layer 1 or nested Layer 2..N via --parent) & bind project/lifespan/provider
python3 ultron/core/core.py create-team --slug api --name "API Team" --mission "REST & RPC endpoints" [--project web] [--lifespan permanent | --ephemeral] [--provider <slug>] [--model <id|inherit>]

# Manage Git-tracked Model Preferences Store (set/remove commands are Prime-only)
python3 ultron/core/core.py model-prefs [--harness <h> | --provider <p>] [--json]
python3 ultron/core/core.py set-model-pref <harness> --small <m> --medium <m> --large <m> [--notes "<text>"]
python3 ultron/core/core.py remove-model-pref <harness>
python3 ultron/core/core.py add-provider --slug <slug> --name "<name>" --kind local|remote [--hardware "<hw>"] [--endpoint "<url>"] [--context-window "<ctx>"] [--harnesses h1,h2] [--models m1,m2] --small <m> --medium <m> --large <m>
python3 ultron/core/core.py remove-provider <slug>
python3 ultron/core/core.py add-role --team api --role coder --title "API Developer" --responsibilities "Implement endpoints"
python3 ultron/core/core.py create-team --slug auth --parent api --name "Auth Subteam" --mission "Token verification"
python3 ultron/core/core.py set-project api web [--cascade]
python3 ultron/core/core.py set-lifespan api [permanent|ephemeral] [--archive | --unarchive]

# Pin a team to a harness (default: Prime's); the team must be stopped. Omit the harness to clear.
python3 ultron/core/core.py set-harness api claude-code

# Set team campaign mode (on|off) for safety cron activation
python3 ultron/core/core.py set-campaign api on

# Spawn / stop a team's live sessions on the team's harness (else Prime's).
# Harnesses that cannot launch from the CLI get a plan to carry out instead (docs/HARNESSES.md).
python3 ultron/core/core.py spawn-team api [--brief "<initial directive>"]
python3 ultron/core/core.py stop-team api [--cascade]

# Check every active role's session is still running (exit 1 if one is gone/errored; --problems-only hides healthy roles)
python3 ultron/core/core.py liveness [api] [--problems-only] [--explain]

# Low-level steps behind a plan: render per-harness spawn specs, bind doorbell addresses,
# list sessions to kill, mark disabled (all runtime state stays in gitignored .runtime/sessions.json)
python3 ultron/core/core.py render-spawn api --harness antigravity --json
python3 ultron/core/core.py activate-team api --uuids '{"lead":"<address-1>","coder":"<address-2>"}'
python3 ultron/core/core.py prepare-disable api --cascade --json
python3 ultron/core/core.py disable-team api --cascade
```

### Discovery & Live Directory Commands (All Agents)
```bash
# Query live directory (superior, status, campaign, running state, mission)
python3 ultron/core/core.py directory api/lead

# Find agent owners by capability/mission/charter match
python3 ultron/core/core.py directory --owns "database"

# List active members in a team
python3 ultron/core/core.py directory --team api

# Resolve an active agent's doorbell address
python3 ultron/core/core.py whois api/lead --id-only

# Wake an agent on any harness from a shell (pass --verify to wait briefly for pickup/crash checks)
python3 ultron/core/core.py doorbell auth/lead "Posted on Thread a3f91c4e" --from api/lead [--verify]

# List registered roles
python3 ultron/core/core.py agents --team api
```

### The ULTRON Board Commands
Board threads, lessons, and Prime Decisions are **pull-on-demand** (roles run a lean `Wakeup Check` via `directory` rather than blind startup dumps, and query history via `digest`, `--list-tags`, `--tag`, `search`, `view --tail 10`, and `decisions` when needed or after compaction — `digest` is strictly on-demand and never auto-injected at spawn). `list`, `search`, `digest`, and `decisions` are bounded by default (`25`, `20`, `50`, `25`) and support `--limit N --offset M` paging.
```bash
# Create personal, team, cross-layer (with-team), or global JSONL threads (add concise topical --tags)
python3 ultron/core/core.py new-thread \
  --author api/coder \
  --visibility personal \
  --category lesson \
  --tags "jsonl,locking" \
  --title "Append-Only JSONL Locking Note" \
  --content "Use fcntl.flock + fsync when appending JSONL event lines."

python3 ultron/core/core.py new-thread \
  --author api/lead \
  --visibility team \
  --with-team auth \
  --category task \
  --tags "jwt,auth" \
  --title "JWT Claims Contract" \
  --content "Align on token payload fields before endpoint integration."

# Reply, list, discover tags, filter/page, view progressively, search, export, update status, and reclassify
python3 ultron/core/core.py reply a3f91c4e --author auth/lead --tags "jwt" --content "Validated claims schema."
python3 ultron/core/core.py list --as api/coder --visibility team --list-tags
python3 ultron/core/core.py list --as api/coder --status open --tag jwt --limit 25 --offset 0
python3 ultron/core/core.py digest --as api/lead --unanswered [--include-child-layers] [--since 2h] [--tag status] [--latest-per-thread] [--max-chars 600]
python3 ultron/core/core.py view a3f91c4e --as auth/lead --tail 10
python3 ultron/core/core.py export-thread a3f91c4e --format md --output report.md --as auth/lead
python3 ultron/core/core.py search "JWT" --as auth/lead [--category lesson] [--tag jwt] [--limit 20 --offset 0]
python3 ultron/core/core.py set-status a3f91c4e resolved --as api/lead
python3 ultron/core/core.py reclassify a3f91c4e --as ultron-prime --visibility global
```

### Prime Decisions Ledger Commands
`log-decision` and `review-decision` are Prime-only; `decisions` and `view-decision` can be read by any role (accepts full `d-YYYYMMDD-xxxxxxxx` IDs or unique short suffixes). `decisions` hides `overruled` rulings by default (`--all` or `--status overruled` includes them) and defaults to `--limit 25`:
```bash
# Record a User-guided (default status: approved) or autonomous Prime ruling (default: pending_review)
python3 ultron/core/core.py log-decision \
  --title "API Pagination Style" \
  --decision "Use cursor-based pagination for all v2 endpoints." \
  --rationale "Avoids offset drift under concurrent writes." \
  --origin prime_autonomous \
  --project web \
  --tags "api,pagination"

# Discover decision tags, filter active rulings, page, or pass --all for overruled history
python3 ultron/core/core.py decisions [--pending | --status <status> | --origin <origin> | --scope <scope> | --project <slug> | --team <slug>] [--since 6h] [--tag <t1,t2>] [--list-tags] [--all] [--limit 25 --offset 0]
python3 ultron/core/core.py view-decision <decision_id>

# Validate, flag for improvement, replace ruling text, or overrule (append-only review event)
python3 ultron/core/core.py review-decision <decision_id> \
  --status <approved|pending_review|needs_improvement|overruled> \
  [--notes "<feedback>"] \
  [--replacement "<updated ruling>"]
```

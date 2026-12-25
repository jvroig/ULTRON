# Harnesses

The operator's per-harness reference. The design (harness selection, adapter contract, role context
delivery, mixed hives, shell doorbell) is in [ARCHITECTURE.md §7.2 and §8](ARCHITECTURE.md#8-harness-layer).

## Actions per harness

| Action | `claude-code` | `antigravity` | `opencode` |
|---|---|---|---|
| Prime's doorbell address | its session name (`ListAgents` prints "This session is …") | its Conversation ID from `<user_information>` | its OpenCode session ID (`ses_...`, from `opencode session list --format json` or `GET /session`) |
| Doorbell, same harness | `SendMessage` with `to` = address | `send_message(Recipient=<conversation_id>, Message="Doorbell: ...")` (bypasses terminal network sandbox) | `core.py doorbell <agent> "<msg>" --from <you>` (`POST /session/{sid}/prompt_async`) |
| Doorbell, any harness | `core.py doorbell <agent> "<msg>" --from <you> [--verify]` | `core.py doorbell <agent> "<msg>" --from <you> [--verify]` (`agentapi send-message <conversation_id>`) | same (`POST /session/{sid}/prompt_async`) |
| Spawn a team | `spawn-team` launches and binds every role | `spawn-team` writes `role_context.generated.md`, spawns each role via `agentapi new-conversation`, and binds every `conversationId` | `spawn-team` writes `role_context.generated.md`, creates sessions via `POST /session` + `prompt_async`, and binds every role |
| Stop a team | `stop-team` stops every session and disables the team | `stop-team` disables the team directly (`agentapi` has no delete RPC; parked idle conversations consume zero tokens) | `stop-team` aborts & deletes every session (`POST /abort` + `DELETE`) and disables the team |
| Check roles are running | `liveness [team]` checks `claude agents --json`; exits 1 if a role is gone | `liveness [team]` checks `agentapi get-conversation-metadata <uuid>`; exits 1 if a role is gone | `liveness [team]` checks `GET /experimental/session` + `/session/status`; exits 1 if a role is gone |
| Post-doorbell verify | `--verify` polls `claude agents --json` for `working`/state change or exit | `--verify` polls `agentapi` metadata + local `transcript.jsonl` growth | `--verify` polls `/session/status`, updated timestamp, or message count |
| Safety heartbeat | `CronCreate` | `schedule` | host-side cron/timer calling `core.py doorbell ultron-prime "..."` (roles monitored by Prime's Safety Cron) |
| Runtime models | `"inherit"`, `"inherit:<effort>"`, or explicit Claude model ID (`haiku`, `sonnet`, `opus`, or full ID) with optional `:<effort>` (`low`, `medium`, `high`, `xhigh`, `max`, e.g. `claude-opus-5-5:medium` → `--model claude-opus-5-5 --effort medium`) via `--model`, `set-model`, or `model_preferences.json` | `"inherit"` (omits `--model`) or explicit Antigravity model ID (e.g. `gemini-4-hydrogen-medium`, `gemini-4-argon-medium`) via `--model`, `set-model`, or `model_preferences.json` | `"inherit"` (`opencode.json` default) or explicit `provider/model` (e.g. `ollama/qwen3-coder:32b`) via `--model`, `--provider`, `set-model`, or `model_preferences.json` |

## Claude Code requirements

- **The ULTRON folder AND any external `--target-repo` are trusted** in Claude Code. Role folders
  inherit trust from the ULTRON folder, **but external `--target-repo` paths passed via `--add-dir`
  do not** — on a fresh machine, Claude Code blocks/pauses until you run `claude` interactively once
  inside `<target-repo>` (or a shared parent folder like `~/Dev`) and accept the trust prompt.
- **No `CLAUDE.md` or `CLAUDE.local.md`** in any role folder or above it. Either one makes Claude
  Code ignore every `AGENTS.md`. `spawn-team` refuses to launch if one exists.
- **Prime runs with permissions bypassed**, like the roles. Messages between sessions in different
  permission modes are held for approval.
- **Signed in:** every role and every Claude Code shell doorbell is a Claude call. `spawn-team`
  validates login status via `claude auth status` and warns if login expiry is within 48 hours.
  Renew with `claude auth login`, or use `claude setup-token` for unattended hives.
- **Models & effort levels:** Pass `"inherit"`, `"inherit:<effort>"`, or an explicit Claude model ID (`haiku`, `sonnet`, `opus`, or full ID like `claude-opus-5-5`) with an optional `:<effort>` suffix (`low`, `medium`, `high`, `xhigh`, `max`, e.g. `claude-opus-5-5:medium` → `--model claude-opus-5-5 --effort medium`) via `--model`, `set-model`, or `set-model-pref claude-code`.
- **Git worktree isolation (`workspace_mode: branch`):** Supported. Team roles receive
  `--add-dir=<worktree_path>` while keeping `cwd` in their role folder for `AGENTS.md` loading.
- **Heredocs:** Use a long end marker such as `PYEOF` (never a single letter), or write scripts with the Write tool. A Claude Code parser bug can otherwise misread a body line starting with a short marker (e.g. `E_=f(x)` inside `<<'E'`), fail to parse the command, and fall back to substring-matching `claude` (e.g. a `.claude/` path) against ULTRON's `Bash(claude *)` deny rule.

Sessions are named `ultron--<team>--<role>`; that name is the role's doorbell address.

## Antigravity requirements

- **CLI daemon (`agentapi`):** `agentapi` on `PATH` or at `~/.gemini/antigravity/bin/agentapi`, and
  a running Antigravity app (a `~/.gemini/antigravity/daemon/hub_*.json` with a live `pid`).
- **Any-Prime CLI spawning (`launches_from_cli = True`):** `spawn-team` launches each role directly
  via `agentapi new-conversation --title=ultron--<team>--<role> [--model=<model_id>]` and binds the
  returned `conversationId` UUIDs in one step — so an Antigravity, Claude Code, or OpenCode Prime
  can all spawn Antigravity teams from the CLI. Full charters are written to
  `<role_dir>/role_context.generated.md`.
- **Liveness & teardown:** `liveness` probes each active role via
  `agentapi get-conversation-metadata <uuid>`. Because `agentapi` does not expose a `delete`/`abort`
  command, `stop-team` marks the team `disabled` directly (parked idle conversations consume zero
  tokens, though they remain in the Antigravity UI sidebar until manually archived/deleted).
- **Explicit models & `inherit`:** Pass `"inherit"` (omits `--model`) or any explicit
  Antigravity model ID (e.g. `gemini-4-hydrogen-medium`, `gemini-4-argon-high`, `gemini-4-neon-xhigh`)
  via `--model`, `core.py set-model`, or per-harness defaults in `ultron/core/model_preferences.json` (`set-model-pref`).
- **Unattended permissions (`Turbo` / Project Allow rules):** `agentapi new-conversation` accepts
  only `--model`, `--title`, and `--profile` (there is no `--turbo` CLI flag). Setting **Turbo**
  from the Antigravity chat message-box picker only overrides *that single conversation*
  ("This Conversation"); every role spawned via `agentapi new-conversation` inherits the **Project
  or Global default** permission preset instead. If the Project/Global default is `Request Review`,
  spawned roles will stall waiting for approval on external `--target-repo` reads/writes or
  commands even while Prime runs in Turbo. Configure permissions once in the Antigravity UI:
  - **Option A (Full autonomy for the ULTRON project):** `Settings → Projects → <ultron-project> → Permission Preset = Turbo`
    (or globally via `Settings → General → Global Permissions → Permission Preset = Turbo`).
  - **Option B (Scoped allow rules under `Request Review` / `Auto`):** Add `read_file(<repos-root>)`
    and `write_file(<repos-root>)` (e.g. `/home/<user>/Dev`) to Allow rules under
    `Settings → Projects → <ultron-project>`.
- **Git worktree isolation (`workspace_mode: branch`):** Supported. Every role's
  `role_context.generated.md` and boot prompt point to the team's isolated worktree under
  `ultron/core/.runtime/worktrees/<team>/` (inside the active ULTRON workspace).

## OpenCode requirements

- **Connect-only headless server (`opencode serve`):** ULTRON connects to an already-running OpenCode
  HTTP server at `ULTRON_OPENCODE_URL` (default `http://127.0.0.1:4096`) and fails loud if
  unreachable. Start it natively (`opencode serve --port 4096`) or via Docker with **identical
  host/container mount paths** so role directories and `--target-repo` paths match 1:1. Note that
  the stock `ghcr.io/anomalyco/opencode:latest` image is Alpine Linux without `python3` or `git` —
  install both so roles can run `core.py` and git commands via `bash`:
  ```bash
  docker run -d --name ultron-opencode --network host \
    -v /home/$USER/Dev:/home/$USER/Dev \
    -v ~/.config/opencode:/root/.config/opencode \
    --entrypoint sh ghcr.io/anomalyco/opencode:latest \
    -c "apk add --no-cache python3 git >/dev/null && exec opencode serve --hostname 127.0.0.1 --port 4096"
  ```
  *Linux Docker UID note:* The stock container runs as `root` (`uid=0`), so files created by OpenCode
  roles inside bind-mounted host repos may be owned by `root:root` (requiring `sudo` to clean up).
  Prefer native `opencode serve` on Linux when possible.
- **Optional Basic Auth:** If the server sets `OPENCODE_SERVER_PASSWORD`, export the same
  `OPENCODE_SERVER_PASSWORD` (and optional `OPENCODE_SERVER_USERNAME`, default `opencode`) in ULTRON's
  environment.
- **Explicit models (zero silent guessing):** Pass explicit `provider/model` strings (e.g.
  `ollama/qwen3-coder:32b`, `vllm/deepseek-r1:32b`) via `create-team --model`, `add-role --model`,
  `set-model`, or a named GPU provider (`create-team --provider <slug>` / `add-provider`); or pass
  `inherit` to use the default model configured in `opencode.json`.
- **Hard permissions & `opencode.json` requirement:** `spawn-team` attaches a `PermissionRuleset` to
  every session denying `task` (no rogue subagents), `question` (never hang headless), Prime-only
  `core.py` lifecycle commands, and `edit`/`write`/`apply_patch` on `read_only_mode` roles. Because
  OpenCode `1.19.x` strips `"action": "allow"` rules from `POST /session` payloads, **set
  `"permission": {"external_directory": "allow"}` in your `opencode.json`** so roles working in an
  external `--target-repo` can invoke `core.py` in ULTRON HQ without hanging on interactive approval.
- **OpenCode as ULTRON PRIME:** Attach to `opencode serve` (`opencode attach http://127.0.0.1:4096`),
  load `ultron/core/ULTRON_PRIME.md`, discover your session ID (`opencode session list --format json`
  or `GET /session`), and run `core.py register-prime --id <ses_id> --harness opencode`. Pair with a
  host cron/timer calling `core.py doorbell ultron-prime "Safety Cron tick..."` for periodic wakeups.
- **Git worktree isolation (`workspace_mode: branch`):** Supported. Every role's session is
  created with `POST /session?directory=<worktree_path>` rooted directly in the team's isolated worktree.
- **Cloud OpenAI-compatible providers (e.g. Alibaba Cloud Model Studio / DashScope):** Add a
  custom `@ai-sdk/openai-compatible` provider block in `opencode.json` referencing an env var
  (never hardcode API keys in config or Git; store the raw key in a `chmod 600` file outside your
  repo and export `ALIBABA_MODEL_STUDIO_API_KEY`, passing `-e ALIBABA_MODEL_STUDIO_API_KEY` to
  `docker run` if containerized):
  ```json
  {
    "$schema": "https://opencode.ai/config.json",
    "permission": { "external_directory": "allow" },
    "provider": {
      "alibaba-model-studio": {
        "npm": "@ai-sdk/openai-compatible",
        "name": "Alibaba Cloud Model Studio (Intl)",
        "options": {
          "baseURL": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
          "apiKey": "{env:ALIBABA_MODEL_STUDIO_API_KEY}"
        },
        "models": {
          "qwen4-35b-a3b": { "name": "Qwen4 35B-A3B", "limit": { "context": 131072, "output": 8192 } },
          "glm-5.4": { "name": "GLM-5.4", "limit": { "context": 131072, "output": 8192 } }
        }
      }
    }
  }
  ```
  *Endpoint note:* Standard Model Studio Intl API keys (free quota / pay-as-you-go) use
  `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`, whereas Alibaba Token Plan keys use
  `https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1` (mismatched keys return
  HTTP `401 invalid_api_key`). Target them in ULTRON via
  `--harness opencode --model alibaba-model-studio/<model-id>` or persist defaults with
  `core.py set-model-pref opencode --small alibaba-model-studio/qwen4-35b-a3b --medium alibaba-model-studio/glm-5.4`.

## Pi requirements (`pi`)

- **Binary:** `pi` on `PATH` (or `ULTRON_PI_BIN`). Install via `curl -fsSL https://pi.dev/install.sh | sh`
  (recommended; handles Node >= 22.19) or `npm install -g --ignore-scripts @earendil-works/pi-coding-agent`.
- **Auth:** Supports subscriptions via `pi auth login <provider>`, standard provider API keys
  (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, etc.), and local OpenAI-compatible / `llama.cpp` endpoints.
- **Turn-based queue & cross-version session continuity:** Each role gets an isolated
  `--session-dir` under `ultron/core/.runtime/turn_workers/<session_id>/pi_sessions/` and is driven
  by ULTRON's serialized `flock` turn worker (`--continue` on subsequent doorbells, working across
  both Pi `0.74.x` and `1.x`). `stop-team` clears pending doorbells and sends `SIGTERM` to any active turn.
- **System prompt & read-only enforcement:** Appends `role_context.generated.md` via
  `--append-system-prompt`. On `read_only_mode` roles, passes `--tools read,bash,grep,find,ls` to
  strip `edit` and `write` at the harness level while keeping `bash` for `core.py`.
- **Models:** Pass explicit patterns (`anthropic/claude-sonnet-4-5:high`, `sonnet:medium`), `inherit`,
  or configure `set-model-pref pi` / `add-provider` in `ultron/core/model_preferences.json`.

## DeepSeek Harness requirements (`dsh`)

> **Developer Preview Note:** DeepSeek Harness (`@deepseek-ai/dsh` `0.2.2-rc.x` / `deepseek-harness-sdk`)
> is in upstream developer preview and may introduce breaking CLI/config changes.

- **Binary & `DSH_HOME`:** `dsh` on `PATH` (or `ULTRON_DSH_BIN`). Install via `pip install deepseek-harness-sdk`
  (bundles native runtime wheel, Python >= 3.10) or `npm install -g @deepseek-ai/dsh` (requires Node >= 24.9.0).
  ULTRON automatically populates `DSH_HOME` (from `ULTRON_DSH_HOME`, `DSH_HOME`, or `~/.dsh`) because
  the Python-wheel `dsh` binary refuses to run without an explicit `DSH_HOME`.
- **Auth:** `DEEPSEEK_API_KEY` (and optional `DEEPSEEK_BASE_URL` for custom/local endpoints) or credentials
  configured in `$DSH_HOME`.
- **Turn-based queue & session capture:** Boot runs `dsh --profile headless --json --permission-mode workspace-write --approval-policy never`
  and captures `sessionId` from the JSONL stream; subsequent doorbells resume via `--session-id <id>`.
- **Per-role models (`--patch`):** Pass `"inherit"` or an explicit `<model>` / `<provider>/<model>`
  (e.g. `deepseek-reasoner`, `openai/gpt-5`) via `--model`, `set-model`, `set-model-pref dsh`, or `--provider`.
  Non-`inherit` models generate a Cordis `model.patch.yml` targeting
  `agent-default-model` with an explicit `provider` (defaulting to `ULTRON_DSH_PROVIDER` / `deepseek-official`)
  passed via `--patch`. For local OpenAI-compatible servers (e.g. `llama-server`, Ollama, vLLM), configure
  a custom provider under `- id: llm-pi-ai` (not `name:`) with `api: openai-completions`, exact
  camelCase `baseURL:` (not `baseUrl`), and `apiKeyEnv: USER` (any defined env var for keyless local
  endpoints) in `$DSH_HOME/profiles/headless/cordis.patch.yml`, then pass `--model <provider>/<model>`
  (note: `deepseek-official` uses DeepSeek's Messages wire format for tool calls).
- **External repos & read-only roles:** Read-write roles run in `<target_repo>` with `--add-dir <ultron_root>`;
  read-only roles run in `<ultron_root>` without adding `<target_repo>` as writable.

## OpenAI Codex CLI requirements (`codex`)

- **Binary:** `codex` on `PATH` (or `ULTRON_CODEX_BIN`). Install via `npm install -g @openai/codex`.
- **Auth:** ChatGPT subscription via `codex login` (or `codex login --device-auth` for remote/headless hosts,
  after enabling *Device code sign-in for Codex* in ChatGPT Security Settings; stores `~/.codex/auth.json`),
  or `CODEX_API_KEY` / `OPENAI_API_KEY`.
- **Turn-based queue & `thread_id` capture:** Boot runs `codex exec --json -C <cwd> -s workspace-write [--add-dir <ultron_root>] -c approval_policy="never" --skip-git-repo-check`
  and captures `thread_id` from the first `{"type":"thread.started","thread_id":"..."}` event; subsequent
  doorbells pass the same `-C` / `-s workspace-write` / `--add-dir` flags before `resume <thread_id>` so
  resumed turns retain write access instead of falling back to Codex's default `read-only` sandbox.
- **Models & reasoning effort:** Pass `"inherit"` or an explicit Codex model ID (e.g. `gpt-5.6-terra`,
  `gpt-6-luna`) via `--model`, `set-model`, or `set-model-pref codex`. Explicit models
  support an optional `:<effort>` suffix (`low`, `medium`, `high`, `xhigh`, e.g. `gpt-5.6-terra:high` →
  `-m gpt-5.6-terra -c model_reasoning_effort="high"`).
- **External repos & OS sandbox read-only:** Read-write roles run with `-C <target_repo> -s workspace-write --add-dir <ultron_root>`.
  Read-only roles run with `-C <ultron_root> -s workspace-write` (omitting `<target_repo>` from writable dirs)
  so OS-level Landlock/Seatbelt blocks edits to `<target_repo>` while permitting `core.py` board writes.
- **Sandbox network & loopback access (`ULTRON_CODEX_NETWORK_ACCESS`):** Codex's default `-s workspace-write` sandbox disables all network access including `127.0.0.1` loopback binds, which blocks local HTTP/server smoke tests. By default (`ULTRON_CODEX_NETWORK_ACCESS=1`), ULTRON passes `-c sandbox_workspace_write.network_access=true` on boot and resume turns (Codex has no loopback-only toggle; set `ULTRON_CODEX_NETWORK_ACCESS=0` to lock Codex roles offline). Note also that Codex's built-in execpolicy rejects `rm -f` / `rm -rf` commands; avoid destructive `rm -rf` cleanup inside Codex roles.
- **Cross-harness doorbell outbox & post-outbox liveness:** When a role inside `$CODEX_SANDBOX` runs `core.py doorbell` targeting a non-`QueuedTurn` harness (Antigravity, Claude Code, OpenCode), ULTRON queues a JSON relay item under `.runtime/turn_workers/_doorbell_outbox/` and delivers it from the unsandboxed host-side `_watch-queues` dispatcher. Because outbox delivery fires mid-turn (`<1s`) while the role finishes emitting its final message (~1–2s), an immediate `liveness` check upon wakeup can briefly show `working` before the worker exits cleanly to `idle (turn-based)`.

## Mixed hives (per-team & per-role harnesses)

All six harnesses (`antigravity`, `claude-code`, `opencode`, `pi`, `dsh`, `codex`) can coexist in one ULTRON Hive —
**both across teams AND across individual roles inside a single team** — and all six launch
directly from the CLI (`launches_from_cli = True`), completing the full any-Prime × any-Team ×
any-Role matrix:

- **Inheritance:** Roles inherit their team's `harness` and `default_model` automatically unless
  overridden via `add-role --harness ... --model ...`, `set-harness <team> --role <role> <harness>`,
  or `set-model <team> --role <role> <model>` (`--clear` resets a role back to inheriting the team).
- **Single-step mixed spawn/stop:** `spawn-team` preflights all harnesses up front, launches each
  harness group with cross-harness rollback on error, and switches Claude Code roles in mixed teams
  to `core.py doorbell` automatically. `stop-team` (including `--cascade`) stops all involved
  harnesses cleanly.
- Before spawning Claude Code roles from an Antigravity shell, check `ps eww` for a `claude daemon`:
  one started from that shell passes its `ANTIGRAVITY_*` variables to every role.
- **Local LLM per-slot context alignment (`opencode` / `pi` / `dsh`):** Match `limit.context`
  (`opencode.json`) and `contextWindow` (`~/.pi/agent/models.json`,
  `$DSH_HOME/profiles/headless/cordis.patch.yml`) to your local server's **per-slot** context
  (`-c / -np`, e.g. `65536` for `llama-server -c 131072 -np 2`). Setting it higher than the slot size
  causes `400` context-exceeded errors; setting it too low triggers premature compaction while
  leaving VRAM idle.

## Git worktree isolation (`workspace_mode: branch`)

All six harnesses support `workspace_mode: branch` (`create-team --workspace branch`) for isolated per-team feature branches without colliding with `main` or concurrent sibling teams:

- **Provisioning & layout:** `spawn-team` validates Git repo + `HEAD` preflight after harness preflights, then provisions **one isolated worktree per team** at `ultron/core/.runtime/worktrees/<team>/` on branch `ultron/<team>` (preserving monorepo subpaths when `--target-repo` points inside a subdirectory). Every role in the team—including read-only `qa`/reviewers, who remain read-only under harness enforcement—shares that team worktree so implementation and review happen against the exact same working tree.
- **Per-harness routing:**
  - `antigravity`: `role_context.generated.md` and boot prompt point to the team's isolated worktree path.
  - `claude-code`: passes `--add-dir=<worktree_path>` while keeping `cwd` in `role_dir` for `AGENTS.md` loading.
  - `opencode`: creates sessions via `POST /session?directory=<worktree_path>`.
  - `pi`: sets worker `cwd` and `SHELL_START_DIR` to the team's isolated worktree path.
  - `dsh` & `codex`: read-write roles set `cwd` (and `-C` for Codex) to the team's isolated worktree path, pass `--add-dir <ultron_root>`, and for external repos also pass `--add-dir <git_common_dir>` so `git commit` can update `.git/worktrees/` without exposing the main checkout; read-only roles keep their write sandbox pinned to `ultron_root` while auditing the team worktree path.
- **Branch reuse & collision guard:** Re-spawning after a clean teardown re-attaches cleanly to the preserved `ultron/<team>` branch without losing prior commits. Spawning fails loud if the worktree path already exists on disk or the branch is checked out elsewhere.
- **Atomic rollback:** If provisioning or role launch fails partway through (single-harness or mixed-harness), the newly created worktree is removed and a newly created branch is deleted (a pre-existing branch is preserved).
- **Safe teardown (`stop-team [--cascade] [--force-worktree]`):** Clean team worktrees are removed via `git worktree remove` while **keeping the `ultron/<team>` branch**. Dirty worktrees (uncommitted edits or untracked files) are **preserved untouched on disk** and reported in `preserved_dirty_worktrees` + CLI warning (exit `0`). Pass `--force-worktree` to force-remove dirty worktrees while still keeping their branches.

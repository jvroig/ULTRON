# Implementation Plan: DeepSeek Harness (`dsh`)

- **Date:** 2026-11-30
- **Status:** Implemented & Unit-Tested (Phase 3 Complete)
- **Prerequisite Findings:** [2026-11-30_DeepSeekHarness_Findings.md](2026-11-30_DeepSeekHarness_Findings.md)
- **Smoke-Test Verified:** `deepseek-harness-sdk` (`dsh 0.2.2-rc.2`) in isolated Python venv with explicit `DSH_HOME`

---

## 1. Smoke-Test Findings Incorporated

1. **Explicit `DSH_HOME` Requirement (Critical Catch):**
   - `dsh` installed via `deepseek-harness-sdk` exits with code 2 if `DSH_HOME` is unset:
     `dsh: the Python runtime command requires an explicit DSH_HOME; it never uses ~/.dsh implicitly`.
   - **Design:** `DshAdapter` preserves `os.environ["DSH_HOME"]` if set, and otherwise defaults to `os.path.expanduser("~/.dsh")` (or `ULTRON_DSH_HOME`) when invoking `dsh` so both npm and Python-wheel installs work seamlessly.
2. **Per-Role Model Override via `--patch`:**
   - `--dump-default-config` confirmed the model service ID is `agent-default-model`:
     ```yaml
     - id: agent-default-model
       config:
         provider: deepseek-official
         model: deepseek-flash
     ```
   - `apps/cli/src/sdk-source.cordis.patch.yml` confirmed Cordis patch YAML uses `- id: <service-id>` entries.
   - **Design:** When a role specifies an explicit model (or tier mapped via `DSH_MODEL_FOR_TIER`), `DshAdapter` writes `<worker_dir>/model.patch.yml` and passes `--patch <worker_dir>/model.patch.yml` to `dsh --profile headless`. When `model == "inherit"`, `--patch` is omitted so `$DSH_HOME`'s profile default is used.

---

## 2. `DshAdapter` Specification (Built on `QueuedTurnAdapter`)

- **Harness Name:** `"dsh"`
- **Binary Discovery:** `ULTRON_DSH_BIN` env var, falling back to `shutil.which("dsh")`.
- **Tool Mapping (`HARNESS_TOOLS["dsh"]`):**
  `shell="bash"`, `read="read"`, `write="write"`, `edit="edit"`, `grep="grep"`, `find="glob"`, `doorbell="bash"`.
- **Model Resolution (`resolve_dsh_model`):**
  - `"inherit"` → `None` (no `--patch`, follows `$DSH_HOME` profile default).
  - Tier defaults (`DSH_MODEL_FOR_TIER`): `small -> deepseek-flash`, `medium -> inherit`, `large -> deepseek-reasoner` (overridable via `ULTRON_DSH_MODEL_{SMALL,MEDIUM,LARGE}`).
  - Explicit models: supports both `<model>` (e.g. `deepseek-chat`, `deepseek-reasoner`) and `<provider>/<model>` (splits into `provider:` + `model:` in `model.patch.yml`).
- **Permissions & External Repo Sandboxing:**
  - Always passes `--approval-policy never` so headless turns never block on interactive confirmation.
  - Passes `--permission-mode workspace-write`.
  - When `target_repo_abs != ultron_root`:
    - Normal role (`read_only=False`): `cwd = target_repo_abs`, `--add-dir <ultron_root>` (writable in both target repo and ULTRON HQ).
    - Read-only role (`read_only=True`): `cwd = ultron_root` (no `--add-dir <target_repo_abs>`), physically protecting `<target_repo_abs>` under `workspace-write` while allowing `core.py` writes inside `<ultron_root>`.
- **Session Lifecycle (Create-then-Resume):**
  - **Boot turn:** `[dsh_bin, "--profile", "headless", *patch_args, "--json", "--permission-mode", "workspace-write", "--approval-policy", "never", *add_dir_args, "<boot_prompt>"]`.
  - `_drain-turn` parses JSONL lines from stdout and captures the first non-empty `sessionId` / `session_id` into `meta.json["external_session_id"]`.
  - **Resume turn (doorbells):** inserts `["--session-id", external_session_id]` after `--json`.
- **System Prompt Delivery:**
  - Writes `<role_dir>/role_context.generated.md` and instructs the role to read it in the boot prompt (since `dsh headless` has no `--system-prompt` CLI flag).

---

## 3. QA & Verification Plan

1. Unit tests with a fake `dsh` executable (`ULTRON_DSH_BIN`):
   - `render-spawn` spec structure (`--profile headless`, `--json`, `--approval-policy never`, `--add-dir`, `model.patch.yml` generation, `DSH_HOME` injection).
   - `resolve_dsh_model()` tier defaults, `inherit`, `<model>`, and `<provider>/<model>`.
   - Full `spawn-team` → JSONL `sessionId` capture → queued `doorbell` (`--session-id <captured>`) → `probe` → `stop-team` + rollback.
2. Golden fixture: `tests/golden/render_spawn_dsh.json`.
3. `python3 -W error -m unittest discover -s tests` passing 100%.
4. Document `0.2.2-rc.x` developer-preview volatility note in `docs/HARNESSES.md`.

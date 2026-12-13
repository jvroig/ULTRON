# HLD & Technical Specification: Git-Tracked Model Preferences Store & Clean Removal of Legacy Tier Tables

**Status:** Approved (Phase 1 — `lead <-> spec` Signed Off)  
**Target Branch:** `ultron/model-prefs-dev`  
**Worktree:** `/Users/jvroig/Dev/ULTRON/ultron/core/.runtime/worktrees/model-prefs-dev`

---

## 1. Overview & Goals

ULTRON previously hard-coded per-harness model tier translation tables (`CLAUDE_MODEL_FOR_TIER`, `ANTIGRAVITY_MODEL_FOR_TIER`, `DSH_MODEL_FOR_TIER`, `CODEX_MODEL_FOR_TIER`, `*_MODEL_TIER_ENVS`, and `LEGACY_MODEL_ALIASES`) directly inside `ultron/core/core.py`. This coupled runtime role execution to static model names and legacy aliases (`flash_lite`, `flash`, `pro`).

This specification defines:
1. **Clean removal** of all legacy hardcoded tier translation tables, env-var tier fallbacks, and legacy aliases from `ultron/core/core.py`.
2. **Strict runtime model contract:** runtime roles (`role.json`) and adapters accept **only** `"inherit"` or an explicit model ID (`MODEL_ID_RE`), failing loud on symbolic tiers (`small`, `medium`, `large`) and legacy aliases (`flash_lite`, `flash`, `pro`).
3. **Advisory blueprint guidance (`recommended_tier`):** built-in blueprints (`ultron/core/blueprints/*/blueprint.json`) declare advisory `"recommended_tier": "small" | "medium" | "large"` per role instead of `"default_model"`.
4. **Git-tracked lazy Model Preferences Store (`ultron/core/model_preferences.json`):** stores user/PRIME-configured per-harness tier mappings and named self-hosted/external GPU inference providers, resolved at **`create-team` time (Option A)** into explicit model IDs (or `"inherit"`) in `role.json`.
5. **PRIME ask-once workflow & documentation sync** across `README.md`, `docs/ARCHITECTURE.md`, `docs/HARNESSES.md`, `ultron/core/README.md`, `ultron/core/ULTRON_PRIME.md`, and `core.py --skill`.

---

## 2. Project Guidelines & Invariants

Per `AGENTS.md` in the target repository:
- **Frequent Small Commits:** Commit on `ultron/model-prefs-dev` after each logical, verified unit of work:
  1. `docs(spec): add docs/MODEL_PREFERENCES_SPEC.md`
  2. `feat(core): add Git-tracked model preferences store and strip legacy tier tables`
  3. `refactor(blueprints): migrate built-in blueprints to recommended_tier`
  4. `test: update fixtures and add model preferences & provider tests`
  5. `docs: update README, ARCHITECTURE, HARNESSES, ULTRON_PRIME, and core README`
- **HQ Guardrail:** Never create or commit `ultron/hive/`, `ultron/core/threads/`, or `ultron/core/model_preferences.json` inside branch `ultron/model-prefs-dev`. All unit/integration tests must use isolated temporary directories (`tempfile` / `self.root`).
- **Fail-Loud Integrity:** Zero silent fallbacks, zero hardcoded model guesses, zero lazy file creation on read/`verify`/`web.py` paths.

---

## 3. Clean Strip of Legacy Tier Tables & Aliases

### 3.1 Symbols to Remove from `ultron/core/core.py`
Remove completely:
- `LEGACY_MODEL_ALIASES` (`{"flash_lite": "small", "flash": "medium", "pro": "large"}`)
- `MODEL_TIERS` (replaced by `BLUEPRINT_TIERS = ("small", "medium", "large")`)
- `VALID_MODELS`
- `DEFAULT_MODEL_TIER` (replaced by `DEFAULT_MODEL = "inherit"`)
- `CLAUDE_MODEL_FOR_TIER`
- `OPENCODE_MODEL_TIER_ENVS`
- `PI_MODEL_TIER_ENVS`
- `DSH_MODEL_FOR_TIER`
- `DSH_MODEL_TIER_ENVS`
- `CODEX_MODEL_FOR_TIER`
- `CODEX_MODEL_TIER_ENVS`
- `ANTIGRAVITY_MODEL_FOR_TIER`
- `HarnessAdapter.model_for_tier` attribute on the base class and all 6 subclasses (`AntigravityAdapter`, `ClaudeCodeAdapter`, `OpenCodeAdapter`, `PiAdapter`, `DshAdapter`, `CodexAdapter`).
- In `ClaudeCodeAdapter`: replace `self.model_for_tier.get(r["model"], r["model"])` with `r["model"]` (when `r["model"] != "inherit"`).
- All `if cleaned in MODEL_TIERS:` and env-var fallback translation branches inside:
  - `resolve_opencode_model()`
  - `resolve_antigravity_model()`
  - `resolve_pi_model()`
  - `resolve_dsh_model()`
  - `resolve_codex_model()`

### 3.2 Retained Tier Constant
Keep `BLUEPRINT_TIERS = ("small", "medium", "large")` **strictly** for:
1. Blueprint advisory `recommended_tier` validation.
2. Model Preferences Store tier mappings (`small`, `medium`, `large`) for harnesses and providers.

---

## 4. Runtime Model Contract

### 4.1 `DEFAULT_MODEL` and `normalize_model(value, source="")`
- `DEFAULT_MODEL = "inherit"`
- `LEGACY_MODEL_ALIAS_NAMES = frozenset({"flash_lite", "flash", "pro"})`
- `normalize_model(value: str, source: str = "") -> str`:
  1. `cleaned = str(value).strip().lower()`
  2. If `cleaned == "inherit"`: return `"inherit"`.
  3. If `cleaned in BLUEPRINT_TIERS` or `cleaned in LEGACY_MODEL_ALIAS_NAMES`: raise `ValueError` clearly stating that runtime roles require `"inherit"` or an explicit model ID (not symbolic tiers or legacy aliases) and directing the caller to `set-model-pref` / `model-prefs` for blueprint tier mappings.
  4. If `MODEL_ID_RE.match(cleaned)` and `".." not in cleaned` and `"//" not in cleaned` and `not cleaned.endswith("/")`: return `cleaned`.
  5. Otherwise raise `ValueError` with `source` context and `MODEL_ID_RE.pattern`.

> **Implementation note:** Because `"small"`, `"medium"`, `"large"`, `"flash_lite"`, `"flash"`, and `"pro"` all match `MODEL_ID_RE`, step 3 MUST run before step 4.
> **Legacy hive migration:** When repairing an existing old-format hive whose manifests still hold legacy symbolic tier names, `set-model` passes `allow_legacy_models=True` to `_scan_state_unlocked()` so operators can migrate teams/roles forward via CLI while still rejecting legacy values as new writes and keeping `verify`/`spawn-team` fail-loud.

### 4.2 Adapter Passthrough
All 6 adapters pass explicit model IDs natively and omit model flags when `model == "inherit"`:
- `resolve_antigravity_model(model)`: validates via `normalize_model(model)`; returns `None` for `"inherit"`, else `cleaned`.
- `resolve_claude_model` / `ClaudeCodeAdapter`: omits `--model` when `"inherit"`, else passes `r["model"]`.
- `resolve_opencode_model(model)`: validates via `normalize_model(model)`; returns `None` for `"inherit"`, else splits `provider/model` (raising `ValueError` if `"/"` is missing or either side is empty).
- `resolve_pi_model(model)`: validates via `normalize_model(model)`; returns `None` for `"inherit"`, else returns `cleaned` verbatim.
- `resolve_dsh_model(model)`: validates via `normalize_model(model)`; returns `None` for `"inherit"`, else `(provider, model_id)` if `"/"` present or `(None, cleaned)`.
- `resolve_codex_model(model)`: validates via `normalize_model(model)`; returns `None` for `"inherit"`, else splits optional `:<effort>` where `effort in CODEX_REASONING_EFFORTS` (`low`, `medium`, `high`, `xhigh`).

### 4.3 Manifest & Role Fallbacks
- `_scan_state_unlocked()` / role loading: defaults missing `model` to `DEFAULT_MODEL` (`"inherit"`) and validates via `normalize_model`.
- `add_role(..., model: Optional[str] = None, ...)`: if `model` is omitted/`None`, falls back to `team_obj.get("default_model") or DEFAULT_MODEL` and validates via `normalize_model`.
- `set_model(..., model: str = "", clear: bool = False)`: when `clear=False`, validates via `normalize_model(model)`; when `clear=True`, sets `""`.

---

## 5. Advisory Blueprint Guidance (`recommended_tier`)

### 5.1 Built-in Blueprints Migration
Migrate all 6 built-in `ultron/core/blueprints/*/blueprint.json` files from `"default_model": "medium"` to `"recommended_tier"`:

| Blueprint | Role | `recommended_tier` | Rationale |
|---|---|---|---|
| `coding-light` | `lead` | `medium` | Coordination & sign-off |
| `coding-light` | `spec` | `large` | HLD, contracts, Tier-2 compliance audit |
| `coding-light` | `dev` | `medium` | Spec-driven implementation & unit tests |
| `coding-light` | `qa` | `medium` | Acceptance & regression verification |
| `brainstorm` | `lead` | `medium` | Synthesis & facilitation |
| `brainstorm` | `explorer` | `small` | Broad divergent ideation |
| `brainstorm` | `analyst` | `medium` | Tradeoff & feasibility analysis |
| `brainstorm` | `critic` | `large` | Skeptical stress-testing |
| `brainstorm-deep` | `lead` | `medium` | Multi-round orchestration |
| `brainstorm-deep` | `explorer` | `medium` | Deep domain exploration |
| `brainstorm-deep` | `analyst` | `large` | Deep architectural/systems analysis |
| `brainstorm-deep` | `critic` | `large` | Adversarial & edge-case critique |
| `tech-docs` | `lead` | `medium` | Editorial coordination |
| `tech-docs` | `writer` | `medium` | Technical prose & guides |
| `tech-docs` | `visualizer` | `medium` | Diagrams & visual structure |
| `tech-docs` | `auditor` | `large` | Accuracy & consistency audit |
| `thought-leadership` | `lead` | `medium` | Editorial direction |
| `thought-leadership` | `drafter` | `medium` | Long-form drafting |
| `thought-leadership` | `fact-checker` | `medium` | Technical & forensic accuracy audit |
| `thought-leadership` | `voice-style-qa` | `medium` | Tone & voice alignment |
| `thought-leadership` | `anti-slop-qa` | `large` | Rigorous quality & originality gate |
| `ui-studio` | `lead` | `medium` | Design/build coordination |
| `ui-studio` | `ux-architect` | `large` | Information architecture & interaction design |
| `ui-studio` | `visual-crafter` | `medium` | UI implementation & styling |
| `ui-studio` | `ux-critic` | `large` | Tier-1 UX & visual critique |

### 5.2 Blueprint Loading & Saving (`_load_blueprint_dir`, `get_blueprint`, `save_blueprint`)
- `_load_blueprint_dir()`:
  - Reads `recommended_tier = str(r.get("recommended_tier", "medium")).strip().lower()`.
  - Validates `recommended_tier in BLUEPRINT_TIERS`; raises `ValueError` on any invalid value.
  - Role dict includes `"recommended_tier": recommended_tier` (no `"default_model"`).
- `save_blueprint()`:
  - Emits `"recommended_tier"` per role (default `"medium"` when exporting live teams whose `role.json` holds explicit model IDs or `"inherit"`). Never emits `"default_model"`.

---

## 6. Git-Tracked Lazy Model Preferences Store

### 6.1 File Location & Lazy-Creation Invariant
- Default path: `ultron/core/model_preferences.json` (`self.model_preferences_file` on `UltronCore`, overridable via `ULTRON_MODEL_PREFERENCES_FILE` or `model_preferences_file` init parameter for tests).
- **MUST NOT exist** in the virgin repository.
- **Zero lazy creation:** `UltronCore.__init__`, `model-prefs` (read), `create-team`, `verify()`, and `web.py` (`compute_state_etag` / snapshot) MUST NEVER create `model_preferences.json`.
- Only mutating commands (`set-model-pref`, `remove-model-pref`, `add-provider`, `remove-provider`) create or update `model_preferences.json` using `atomic_write_json` under `self._lock(exclusive=True)`.

### 6.2 JSON Schema (v1)
```json
{
  "schema_version": 1,
  "harnesses": {
    "antigravity": {
      "small": "gemini-4-hydrogen-medium",
      "medium": "gemini-4-hydrogen-medium",
      "large": "gemini-4-argon-medium",
      "notes": "Optional notes",
      "updated_at": "2026-12-06T06:00:00Z"
    }
  },
  "providers": {
    "fedora-4070ti-16gb": {
      "slug": "fedora-4070ti-16gb",
      "name": "Fedora RTX 4070 Ti Super 16GB",
      "kind": "local",
      "hardware": "NVIDIA RTX 4070 Ti Super 16GB",
      "endpoint": "http://127.0.0.1:11434/v1",
      "context_window": "64K",
      "harnesses": ["opencode", "pi", "dsh"],
      "models": ["ollama/qwen3-coder:32b", "ollama/deepseek-r1:14b"],
      "tiers": {
        "small": "ollama/qwen3-coder:14b",
        "medium": "ollama/qwen3-coder:32b",
        "large": "ollama/deepseek-r1:14b"
      },
      "notes": "Optional notes",
      "updated_at": "2026-12-06T06:00:00Z"
    }
  }
}
```

#### Validation Rules
- `schema_version`: integer `1`.
- `harnesses`: dict keyed by valid harness slug (`antigravity`, `claude-code`, `opencode`, `pi`, `dsh`, `codex`).
  - Each entry has `small`, `medium`, `large` (validated via `normalize_model`; model IDs may be reused across tiers), optional `notes` (str), `updated_at` (str).
- `providers`: dict keyed by `validate_slug(slug, "provider slug")`.
  - `slug`: matches key.
  - `name`: non-empty string.
  - `kind`: `"local"` or `"remote"` (default `"local"`).
  - `hardware`, `endpoint`, `context_window`, `notes`: optional strings.
  - `harnesses`: list of valid harness slugs (optional, default `[]`).
  - `models`: list of explicit model IDs validated via `normalize_model` (optional, default `[]`).
  - `tiers`: dict with `small`, `medium`, `large`, each validated via `normalize_model`.
  - `updated_at`: ISO-8601 UTC string.
- **Secret-Field Refusal:**
  - Reject any provider object containing secret-like keys (`api_key`, `apikey`, `token`, `secret`, `password`, `auth`, `bearer`, `credentials`, case-insensitive) or an `endpoint` URL containing embedded credentials (`userinfo@host`). Secrets belong in environment variables.

### 6.3 Option A Creation-Time Resolution (`create-team`)
`create-team` resolves every role's model at team creation time and writes explicit model IDs or `"inherit"` into `role.json` (never symbolic tiers).

Signature change:
- `UltronCore.create_team(..., default_model: Optional[str] = None, ..., provider: str = "")`
- CLI `--model` defaults to `None` (so omitting `--model` is distinct from explicitly passing `--model inherit`).
- CLI adds `--provider <slug>` (default `""`).

Resolution precedence:
1. **Explicit `--model <m>` (including explicit `--model inherit`):**
   - `default_model is not None`: normalize via `normalize_model(default_model)` and assign that exact value to **every** role in the team (and `team.json["default_model"]`).
2. **`--provider <slug>` specified (and `--model` omitted):**
   - Load `model_preferences.json`; fail loud with `ValueError` if the store does not exist or `slug` is not in `providers`.
   - Determine effective team harness: `clean_harness or resolve_harness_or_blank(None, self)`.
   - If `provider["harnesses"]` is non-empty and effective harness is non-empty and not in `provider["harnesses"]`, fail loud with `ValueError`.
   - For blueprint teams: each role gets `provider["tiers"][r_spec["recommended_tier"]]`. For non-blueprint teams: `lead` gets `provider["tiers"]["medium"]`. `team.json["default_model"]` is set to `provider["tiers"]["medium"]`.
3. **Effective harness mapped in `model_preferences.json["harnesses"]` (and `--model` & `--provider` omitted):**
   - Determine effective team harness: `clean_harness or resolve_harness_or_blank(None, self)`.
   - If `effective_harness` is in `harnesses`:
     - For blueprint teams: each role gets `harnesses[effective_harness][r_spec["recommended_tier"]]`.
     - For non-blueprint teams: `lead` gets `harnesses[effective_harness]["medium"]`.
     - `team.json["default_model"]` is set to `harnesses[effective_harness]["medium"]`.
4. **Unmapped harness + no `--model` + no `--provider`:**
   - All roles resolve cleanly to `"inherit"` (`team.json["default_model"] = "inherit"`).
   - Emit a clear `sys.stderr` notice reminding PRIME/user that per-harness defaults can be configured via `set-model-pref`.

### 6.4 CLI Commands & Guards
- Add to `PRIME_ONLY_COMMANDS`: `"set-model-pref"`, `"remove-model-pref"`, `"add-provider"`, `"remove-provider"`.
- `model-prefs [--harness <h> | --provider <p>] [--json]`:
  - Read-only; never creates `model_preferences.json`. Returns empty harnesses/providers when absent.
  - `--harness` and `--provider` filter output (fail loud if filtered slug is unknown when requested? Or return empty/error — if `--harness` is invalid harness slug, `harness_adapter` fails loud; if `--provider <p>` not found, fail loud with `ValueError`).
- `set-model-pref <harness> --small <m> --medium <m> --large <m> [--notes <text>]`:
  - Validates `<harness>` via `harness_adapter`, validates `--small/--medium/--large` via `normalize_model` (rejecting symbolic tiers & legacy aliases).
  - Upserts `harnesses[harness]` under `self._lock(exclusive=True)` with `atomic_write_json`.
- `remove-model-pref <harness>`:
  - Validates `<harness>` via `harness_adapter`; removes `harnesses[harness]` if present (fail loud if absent or store missing).
- `add-provider --slug <slug> --name <name> [--kind local|remote] [--hardware <text>] [--endpoint <url>] [--context-window <text>] [--harnesses h1,h2] [--models m1,m2] --small <m> --medium <m> --large <m> [--notes <text>]`:
  - Validates slug, name, kind (`local` | `remote`), endpoint (no embedded userinfo credentials), harnesses, models, and tiers via `normalize_model`.
  - Upserts `providers[slug]` under `self._lock(exclusive=True)` with `atomic_write_json`.
- `remove-provider <slug>`:
  - Validates `slug`; removes `providers[slug]` (fail loud if absent or store missing).
- `core.py verify`:
  - If `self.model_preferences_file.is_file()`, parse and validate schema, harness slugs, provider slugs, secret-field absence, and all tier/model values via `normalize_model`. Fail loud on corrupt JSON or invalid entries. Never create the file if absent.
- `ultron/core/web.py` `compute_state_etag(core)`:
  - Include `core.model_preferences_file` stat metadata (`ultron/core/model_preferences.json:<ino>:<mtime_ns>:<size>`) **only** when `core.model_preferences_file.is_file()` (matching `sessions_file`), with zero lazy file creation.
- `core.py --skill`:
  - Update quick-reference with `model-prefs`, `set-model-pref`, `remove-model-pref`, `add-provider`, `remove-provider`, and `create-team --provider`.

---

## 7. PRIME Ask-Once Workflow

Documented in `ultron/core/ULTRON_PRIME.md`:
1. Before creating a team on a harness, PRIME checks `python3 ultron/core/core.py model-prefs --harness <harness> --json`.
2. If the harness has no saved preference yet, PRIME asks the user **once** for their preferred `small`, `medium`, and `large` model IDs (or `"inherit"`), or whether they want to register a named self-hosted GPU provider (`add-provider`), and records the answer via `set-model-pref` / `add-provider`.
3. Once recorded, PRIME **never prompts again** for that harness unless the user asks to update preferences.
4. Explicit user overrides (`--model`, `--provider`, `set-model`) **always win** over saved preferences.

---

## 8. Numbered Testable Acceptance Criteria

- **AC-1 (Legacy Strip):** `LEGACY_MODEL_ALIASES`, `MODEL_TIERS`, `VALID_MODELS`, `DEFAULT_MODEL_TIER`, `CLAUDE_MODEL_FOR_TIER`, `OPENCODE_MODEL_TIER_ENVS`, `PI_MODEL_TIER_ENVS`, `DSH_MODEL_FOR_TIER`, `DSH_MODEL_TIER_ENVS`, `CODEX_MODEL_FOR_TIER`, `CODEX_MODEL_TIER_ENVS`, `ANTIGRAVITY_MODEL_FOR_TIER`, and `HarnessAdapter.model_for_tier` are completely removed from `ultron/core/core.py`.
- **AC-2 (Strict `normalize_model`):** `DEFAULT_MODEL == "inherit"`. `normalize_model` accepts `"inherit"` and valid `MODEL_ID_RE` IDs, and raises `ValueError` for `"small"`, `"medium"`, `"large"`, `"flash_lite"`, `"flash"`, `"pro"`, and invalid strings.
- **AC-3 (Adapter Passthrough):** All 6 adapters (`AntigravityAdapter`, `ClaudeCodeAdapter`, `OpenCodeAdapter`, `PiAdapter`, `DshAdapter`, `CodexAdapter`) omit model flags on `"inherit"`, pass explicit model IDs natively, and retain harness-specific validation (OpenCode `provider/model`, Codex `:<effort>`).
- **AC-4 (Blueprints `recommended_tier`):** All 6 built-in `ultron/core/blueprints/*/blueprint.json` use `"recommended_tier"` in `BLUEPRINT_TIERS` (no `"default_model"`). `_load_blueprint_dir` and `save_blueprint` validate `recommended_tier in BLUEPRINT_TIERS` and fail loud on invalid values.
- **AC-5 (Lazy Store & No Virgin File):** `ultron/core/model_preferences.json` does not exist in the virgin repo. Calling `UltronCore(...)`, `model-prefs`, `create-team`, `verify()`, or `compute_state_etag()` never creates `model_preferences.json`.
- **AC-6 (Harness Prefs CRUD & Guards):** `set-model-pref`, `remove-model-pref`, `add-provider`, `remove-provider` are in `PRIME_ONLY_COMMANDS`. `set-model-pref` rejects symbolic tiers/aliases, allows reusing a model ID across tiers, and persists schema v1 atomically. `remove-model-pref` removes an existing entry and fails loud if missing.
- **AC-7 (Provider CRUD & Secret Refusal):** `add-provider` persists named local/remote GPU providers with `hardware`, `endpoint`, `context_window`, `harnesses`, `models`, and `tiers`; refuses secret fields (`api_key`, `token`, `secret`, `password`, etc.) and embedded URL credentials (`user:pass@host`). `remove-provider` removes an entry and fails loud if missing.
- **AC-8 (Option A `create-team` Precedence):**
  1. Explicit `--model <m>` (including explicit `--model inherit`) overrides provider & harness prefs for all roles.
  2. `--provider <slug>` resolves blueprint `recommended_tier` via `provider["tiers"]`, failing loud on unknown provider or incompatible harness.
  3. Mapped harness (with `--model` and `--provider` omitted) resolves blueprint `recommended_tier` via `harnesses[harness]` into explicit model IDs in `role.json`.
  4. Unmapped harness (with `--model` and `--provider` omitted) resolves all roles to `"inherit"` and emits a stderr notice mentioning `set-model-pref`.
- **AC-9 (`verify` Validation):** `core.py verify` passes when `model_preferences.json` is absent (without creating it), passes when valid, and raises `ValueError` on corrupt JSON, wrong `schema_version`, unknown harness, secret fields, or invalid tier model IDs.
- **AC-10 (`web.py` ETag):** `compute_state_etag(core)` ignores `model_preferences.json` when absent (no lazy creation) and changes its ETag when `model_preferences.json` is created or modified.
- **AC-11 (CLI `model-prefs` & `--skill`):** `model-prefs [--harness <h> | --provider <p>] [--json]` returns readable text and valid JSON; `core.py --skill` documents the new commands and `--provider` flag.
- **AC-12 (Full Test Suite & Golden Fixtures):** `tests/test_ultron_core.py`, `tests/test_ultron_web.py`, and `tests/golden/` fixtures are updated and pass cleanly with zero skipped/relaxed assertions.
- **AC-13 (Documentation Sync):** `README.md`, `docs/ARCHITECTURE.md`, `docs/HARNESSES.md`, `ultron/core/README.md`, and `ultron/core/ULTRON_PRIME.md` (including ask-once workflow) are updated consistently.
- **AC-14 (Git & HQ Hygiene):** All 5 logical commits land on `ultron/model-prefs-dev` with clean `git status` and no `ultron/hive/`, `ultron/core/threads/`, or `ultron/core/model_preferences.json` committed.

"""Per-harness model tier preferences and provider catalog management."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence
import urllib.parse

from .adapters import HARNESS_ADAPTERS, harness_adapter
from .constants import (
    BLUEPRINT_TIERS,
    LEGACY_MODEL_ALIAS_NAMES,
    MODEL_PREFS_SCHEMA_VERSION,
    SECRET_FIELD_NAMES,
    VALID_PROVIDER_KINDS,
)
from .fs_io import atomic_write_json
from .utils import normalize_model, now_iso, validate_slug


class ModelPrefsMixin:
    """Model preferences and provider configuration methods for UltronCore."""

    @staticmethod
    def _validate_no_secret_fields(obj: Mapping[str, Any], context: str) -> None:
        for key in obj:
            if str(key).strip().lower() in SECRET_FIELD_NAMES:
                raise ValueError(
                    f"Secret-like field '{key}' is forbidden in {context}. "
                    f"Keep credentials in environment variables, never in model_preferences.json."
                )

    @staticmethod
    def _validate_provider_endpoint(endpoint: str, slug: str) -> str:
        cleaned = endpoint.strip()
        if not cleaned:
            return ""
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise ValueError(
                f"Provider '{slug}' endpoint must not contain embedded credentials (userinfo@host). "
                f"Keep credentials in environment variables."
            )
        return cleaned

    def _validate_model_preferences_data(self, raw: Any) -> Dict[str, Any]:
        if not isinstance(raw, dict):
            raise ValueError(
                f"Invalid schema in '{self.model_preferences_file}': expected JSON object."
            )
        self._validate_no_secret_fields(raw, f"'{self.model_preferences_file}'")
        sv = raw.get("schema_version")
        if type(sv) is not int or sv != MODEL_PREFS_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported schema_version '{sv}' in '{self.model_preferences_file}'; "
                f"expected {MODEL_PREFS_SCHEMA_VERSION}."
            )

        raw_harnesses = raw.get("harnesses", {})
        if not isinstance(raw_harnesses, dict):
            raise ValueError(
                f"Invalid 'harnesses' in '{self.model_preferences_file}': expected JSON object."
            )
        clean_harnesses: Dict[str, Dict[str, Any]] = {}
        for h_key, h_val in raw_harnesses.items():
            h_slug = harness_adapter(str(h_key).strip()).name
            if not isinstance(h_val, dict):
                raise ValueError(
                    f"Invalid harness entry '{h_key}' in '{self.model_preferences_file}': expected JSON object."
                )
            self._validate_no_secret_fields(h_val, f"harnesses['{h_slug}']")
            entry: Dict[str, Any] = {}
            for tier in BLUEPRINT_TIERS:
                if tier not in h_val or not str(h_val[tier]).strip():
                    raise ValueError(
                        f"Missing tier '{tier}' in harnesses['{h_slug}'] of '{self.model_preferences_file}'."
                    )
                entry[tier] = normalize_model(
                    str(h_val[tier]), f"harnesses['{h_slug}'].{tier}"
                )
            notes = str(h_val.get("notes", "")).strip()
            if notes:
                entry["notes"] = notes
            updated_at = str(h_val.get("updated_at", "")).strip()
            if updated_at:
                entry["updated_at"] = updated_at
            clean_harnesses[h_slug] = entry

        raw_providers = raw.get("providers", {})
        if not isinstance(raw_providers, dict):
            raise ValueError(
                f"Invalid 'providers' in '{self.model_preferences_file}': expected JSON object."
            )
        clean_providers: Dict[str, Dict[str, Any]] = {}
        for p_key, p_val in raw_providers.items():
            p_slug = validate_slug(str(p_key), "provider slug")
            if not isinstance(p_val, dict):
                raise ValueError(
                    f"Invalid provider entry '{p_key}' in '{self.model_preferences_file}': expected JSON object."
                )
            self._validate_no_secret_fields(p_val, f"providers['{p_slug}']")
            stored_slug = str(p_val.get("slug", p_slug)).strip()
            if stored_slug != p_slug:
                raise ValueError(
                    f"Provider key '{p_slug}' mismatches stored slug '{stored_slug}' in '{self.model_preferences_file}'."
                )
            p_name = str(p_val.get("name", "")).strip()
            if not p_name:
                raise ValueError(
                    f"Provider '{p_slug}' must have a non-empty 'name' in '{self.model_preferences_file}'."
                )
            p_kind = str(p_val.get("kind", "local")).strip().lower()
            if p_kind not in VALID_PROVIDER_KINDS:
                raise ValueError(
                    f"Provider '{p_slug}' has invalid kind '{p_kind}'. Must be one of {sorted(VALID_PROVIDER_KINDS)}."
                )
            p_endpoint = self._validate_provider_endpoint(str(p_val.get("endpoint", "")), p_slug)

            raw_p_harnesses = p_val.get("harnesses", [])
            if not isinstance(raw_p_harnesses, list):
                raise ValueError(f"Provider '{p_slug}' field 'harnesses' must be a list.")
            p_harnesses: List[str] = []
            for h_item in raw_p_harnesses:
                h_norm = harness_adapter(str(h_item).strip()).name
                if h_norm not in p_harnesses:
                    p_harnesses.append(h_norm)

            raw_p_models = p_val.get("models", [])
            if not isinstance(raw_p_models, list):
                raise ValueError(f"Provider '{p_slug}' field 'models' must be a list.")
            p_models = [
                normalize_model(str(m), f"providers['{p_slug}'].models")
                for m in raw_p_models
                if str(m).strip()
            ]

            raw_p_tiers = p_val.get("tiers")
            if not isinstance(raw_p_tiers, dict):
                raise ValueError(
                    f"Provider '{p_slug}' must define a 'tiers' object in '{self.model_preferences_file}'."
                )
            p_tiers: Dict[str, str] = {}
            for tier in BLUEPRINT_TIERS:
                if tier not in raw_p_tiers or not str(raw_p_tiers[tier]).strip():
                    raise ValueError(
                        f"Missing tier '{tier}' in providers['{p_slug}'].tiers of '{self.model_preferences_file}'."
                    )
                p_tiers[tier] = normalize_model(
                    str(raw_p_tiers[tier]), f"providers['{p_slug}'].tiers.{tier}"
                )

            p_entry: Dict[str, Any] = {
                "slug": p_slug,
                "name": p_name,
                "kind": p_kind,
                "hardware": str(p_val.get("hardware", "")).strip(),
                "endpoint": p_endpoint,
                "context_window": str(p_val.get("context_window", "")).strip(),
                "harnesses": p_harnesses,
                "models": p_models,
                "tiers": p_tiers,
                "notes": str(p_val.get("notes", "")).strip(),
                "updated_at": str(p_val.get("updated_at", "")).strip(),
            }
            clean_providers[p_slug] = p_entry

        return {
            "schema_version": MODEL_PREFS_SCHEMA_VERSION,
            "harnesses": clean_harnesses,
            "providers": clean_providers,
        }

    def _read_model_preferences_unlocked(self) -> Dict[str, Any]:
        if not self.model_preferences_file.is_file():
            return {
                "schema_version": MODEL_PREFS_SCHEMA_VERSION,
                "harnesses": {},
                "providers": {},
            }
        try:
            raw = json.loads(self.model_preferences_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Corrupt JSON in '{self.model_preferences_file}': {exc}"
            ) from exc
        return self._validate_model_preferences_data(raw)

    def get_model_preferences(
        self, harness: str = "", provider: str = ""
    ) -> Dict[str, Any]:
        clean_h = harness_adapter(harness.strip()).name if harness.strip() else ""
        clean_p = validate_slug(provider, "provider slug") if provider.strip() else ""
        with self._lock(exclusive=False):
            prefs = self._read_model_preferences_unlocked()
        harnesses = prefs["harnesses"]
        providers = prefs["providers"]
        if clean_h:
            harnesses = {clean_h: harnesses[clean_h]} if clean_h in harnesses else {}
            if not clean_p:
                providers = {
                    k: v
                    for k, v in providers.items()
                    if not v["harnesses"] or clean_h in v["harnesses"]
                }
        if clean_p:
            if clean_p not in providers:
                raise ValueError(
                    f"Provider '{clean_p}' not found in model preferences."
                )
            providers = {clean_p: providers[clean_p]}
            if not clean_h:
                harnesses = {}
        return {
            "schema_version": prefs["schema_version"],
            "file": str(self.model_preferences_file),
            "exists": self.model_preferences_file.is_file(),
            "harnesses": harnesses,
            "providers": providers,
        }

    def set_model_pref(
        self,
        harness: str,
        small: str,
        medium: str,
        large: str,
        notes: str = "",
    ) -> Dict[str, Any]:
        clean_h = harness_adapter(harness.strip()).name
        entry: Dict[str, Any] = {
            "small": normalize_model(small, f"{clean_h} small"),
            "medium": normalize_model(medium, f"{clean_h} medium"),
            "large": normalize_model(large, f"{clean_h} large"),
            "updated_at": now_iso(),
        }
        if notes.strip():
            entry["notes"] = notes.strip()
        with self._lock(exclusive=True):
            prefs = self._read_model_preferences_unlocked()
            prefs["harnesses"][clean_h] = entry
            atomic_write_json(self.model_preferences_file, prefs)
        return {"harness": clean_h, **entry}

    def remove_model_pref(self, harness: str) -> Dict[str, Any]:
        clean_h = harness_adapter(harness.strip()).name
        with self._lock(exclusive=True):
            if not self.model_preferences_file.is_file():
                raise ValueError(
                    f"No model preferences file found at '{self.model_preferences_file}'; "
                    f"harness '{clean_h}' has no saved preference."
                )
            prefs = self._read_model_preferences_unlocked()
            if clean_h not in prefs["harnesses"]:
                raise ValueError(
                    f"Harness '{clean_h}' has no saved model preference."
                )
            removed = prefs["harnesses"].pop(clean_h)
            atomic_write_json(self.model_preferences_file, prefs)
        return {"harness": clean_h, "removed": removed}

    def add_provider(
        self,
        slug: str,
        name: str,
        small: str,
        medium: str,
        large: str,
        kind: str = "local",
        hardware: str = "",
        endpoint: str = "",
        context_window: str = "",
        harnesses: Optional[Sequence[str]] = None,
        models: Optional[Sequence[str]] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        clean_slug = validate_slug(slug, "provider slug")
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Provider name cannot be empty.")
        clean_kind = (kind or "local").strip().lower()
        if clean_kind not in VALID_PROVIDER_KINDS:
            raise ValueError(
                f"Invalid provider kind '{kind}'. Must be one of {sorted(VALID_PROVIDER_KINDS)}."
            )
        clean_endpoint = self._validate_provider_endpoint(endpoint, clean_slug)
        clean_harnesses: List[str] = []
        for h_item in harnesses or []:
            if str(h_item).strip():
                h_norm = harness_adapter(str(h_item).strip()).name
                if h_norm not in clean_harnesses:
                    clean_harnesses.append(h_norm)
        clean_models = [
            normalize_model(str(m), f"provider '{clean_slug}' models")
            for m in (models or [])
            if str(m).strip()
        ]
        tiers = {
            "small": normalize_model(small, f"provider '{clean_slug}' small"),
            "medium": normalize_model(medium, f"provider '{clean_slug}' medium"),
            "large": normalize_model(large, f"provider '{clean_slug}' large"),
        }
        entry: Dict[str, Any] = {
            "slug": clean_slug,
            "name": clean_name,
            "kind": clean_kind,
            "hardware": hardware.strip(),
            "endpoint": clean_endpoint,
            "context_window": context_window.strip(),
            "harnesses": clean_harnesses,
            "models": clean_models,
            "tiers": tiers,
            "notes": notes.strip(),
            "updated_at": now_iso(),
        }
        with self._lock(exclusive=True):
            prefs = self._read_model_preferences_unlocked()
            prefs["providers"][clean_slug] = entry
            atomic_write_json(self.model_preferences_file, prefs)
        return entry

    def remove_provider(self, slug: str) -> Dict[str, Any]:
        clean_slug = validate_slug(slug, "provider slug")
        with self._lock(exclusive=True):
            if not self.model_preferences_file.is_file():
                raise ValueError(
                    f"No model preferences file found at '{self.model_preferences_file}'; "
                    f"provider '{clean_slug}' does not exist."
                )
            prefs = self._read_model_preferences_unlocked()
            if clean_slug not in prefs["providers"]:
                raise ValueError(
                    f"Provider '{clean_slug}' does not exist in model preferences."
                )
            removed = prefs["providers"].pop(clean_slug)
            atomic_write_json(self.model_preferences_file, prefs)
        return {"slug": clean_slug, "removed": removed}

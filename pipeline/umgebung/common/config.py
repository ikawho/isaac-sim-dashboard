"""Standardwerte (umgebung/defaults.json) plus optionale Überschreibungen aus manifest.options."""

from __future__ import annotations

import copy
import json
from importlib import resources
from typing import Any


def load_defaults() -> dict[str, Any]:
    text = resources.files("umgebung").joinpath("defaults.json").read_text(encoding="utf-8")
    return json.loads(text)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def effective_config(manifest: dict[str, Any] | None) -> dict[str, Any]:
    """Wirksame Konfiguration eines Jobs. Unbekannte Schlüssel verhindert schon das JSON-Schema."""
    options = (manifest or {}).get("options") or {}
    return deep_merge(load_defaults(), options)


def load_schema(name: str) -> dict[str, Any]:
    text = resources.files("umgebung").joinpath("schemas", name).read_text(encoding="utf-8")
    return json.loads(text)

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .models import CRITERIA

VALID_THINKING_LEVELS = frozenset({"minimal", "low", "medium", "high"})


@dataclass
class Config:
    lookback_days: int
    top_k: int
    shortlist_size: int
    language: str
    models: dict[str, str]
    weights: dict[str, float]
    topics: dict[str, str]
    keywords: list[str]
    sources: dict[str, dict[str, Any]]
    site: dict[str, str]
    thinking_levels: dict[str, str] = field(default_factory=dict)
    # A GitHub release is analysed with its technical report only when the report is at most this old.
    release_report_max_age_days: int = 60

    def source(self, name: str) -> dict[str, Any] | None:
        """Source settings, or None when disabled."""
        cfg = self.sources.get(name) or {}
        return cfg if cfg.get("enabled", False) else None

    def keyword_regex(self) -> re.Pattern[str]:
        alts = "|".join(re.escape(k) for k in self.keywords)
        return re.compile(rf"(?<![a-z0-9])(?:{alts})(?![a-z0-9])", re.IGNORECASE)


def load_config(path: Path) -> Config:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw.get("thinking_levels") is None:
        raw.pop("thinking_levels", None)
    cfg = Config(**raw)
    cfg.thinking_levels = {
        stage: str(level).strip().lower()
        for stage, level in cfg.thinking_levels.items()
        if level is not None and str(level).strip()
    }
    invalid = {
        stage: level
        for stage, level in cfg.thinking_levels.items()
        if level not in VALID_THINKING_LEVELS
    }
    if invalid:
        raise ValueError(
            f"config.thinking_levels has invalid values {invalid}; "
            f"expected one of {sorted(VALID_THINKING_LEVELS)}"
        )
    missing = set(CRITERIA) - set(cfg.weights)
    if missing:
        raise ValueError(f"config.weights missing criteria: {sorted(missing)}")
    if cfg.top_k > cfg.shortlist_size:
        raise ValueError("top_k must be <= shortlist_size")
    return cfg

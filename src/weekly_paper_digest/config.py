from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .models import CRITERIA

VALID_THINKING_LEVELS = frozenset({"minimal", "low", "medium", "high"})


@dataclass
class PodcastConfig:
    """The `podcast` block of config.yaml. Off unless the block turns it on."""

    enabled: bool = False
    models: dict[str, str] = field(default_factory=lambda: {
        "script": "gemini-4-neon", "check": "gemini-4-neon", "tts": "gemini-3.8-flash-tts",
    })
    voices: dict[str, str] = field(default_factory=lambda: {
        "host": "vi-vn-assistant-3", "expert": "vi-vn-tutor-5",
    })
    thinking_level: str = "medium"
    deep_items: int = 5
    brief_items: int = 5
    max_usd_per_run: float = 2.5
    max_attempts_per_week: int = 3
    # Where else than this repository's releases an episode's audio may be, once files are moved.
    audio_base_urls: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        for name, keys in (("models", {"script", "check", "tts"}), ("voices", {"host", "expert"})):
            if set(getattr(self, name)) != keys:
                raise ValueError(f"config.podcast.{name} needs exactly the keys {sorted(keys)}")
        if self.thinking_level not in VALID_THINKING_LEVELS:
            raise ValueError(f"config.podcast.thinking_level must be one of {sorted(VALID_THINKING_LEVELS)}")
        if self.deep_items < 0 or self.brief_items < 0 or self.deep_items + self.brief_items < 1:
            raise ValueError("config.podcast needs at least one item, and no negative item count")
        if not all(isinstance(url, str) and url.startswith("https://") for url in self.audio_base_urls):
            raise ValueError("config.podcast.audio_base_urls takes https URLs only")
        if self.max_usd_per_run <= 0 or self.max_attempts_per_week < 1:
            raise ValueError("config.podcast ceilings must be positive")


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
    podcast: PodcastConfig = field(default_factory=PodcastConfig)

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
    raw["podcast"] = PodcastConfig(**(raw.get("podcast") or {}))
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

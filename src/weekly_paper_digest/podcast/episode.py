"""The episode record kept in podcasts/<week>.json: link, timestamps and transcript.

The audio itself lives wherever `audio.url` points, so moving the files later only changes data.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path

from ..config import Config

log = logging.getLogger(__name__)

WEEK_PATTERN = re.compile(r"\d{4}-W\d{2}")
SPEAKERS = ("host", "expert")
MAX_SECONDS = 4 * 3600
MAX_BYTES = 2**40


def asset_name(week: str, extension: str) -> str:
    return f"podcast-{week}.{extension}"


def release_tag(week: str) -> str:
    return f"podcast-{week}"


def release_url(repo_url: str, week: str) -> str:
    return f"{repo_url.rstrip('/')}/releases/download/{release_tag(week)}/{asset_name(week, 'mp3')}"


def timestamp(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def transcript_text(episode: dict) -> str:
    names = {"host": "Người dẫn", "expert": "Chuyên gia"}
    blocks = []
    for segment in episode["segments"]:
        lines = [f"== {timestamp(segment['start'])} · {segment['title']} =="]
        lines += [f"{names[turn['speaker']]}: {turn['text']}" for turn in segment["turns"]]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def audio_bases(cfg: Config) -> list[str]:
    """Where an episode's audio may be: this repository's releases, plus the hosts named in config."""
    repo_url = (cfg.site or {}).get("repo_url", "")
    own = [f"{repo_url.rstrip('/')}/releases/download"] if repo_url else []
    return [base.rstrip("/") for base in [*own, *cfg.podcast.audio_base_urls] if base.startswith("https://")]


def _text(value) -> str:
    if not isinstance(value, str):
        raise ValueError(f"expected text, got {type(value).__name__}")
    value.encode("utf-8")  # an unpaired surrogate gets through json.loads and fails here
    return value


def _number(value, low: float, high: float) -> float:
    # The comparison is False for NaN and infinity, and safe for integers of any size.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"expected a number from {low} to {high}")
    return value


def check_episode(episode: dict, week: str, bases: list[str]) -> None:
    """Raise unless every field the site and the feed use has the type and range they rely on.

    The record may come from a release asset or a hand edit, so none of it is taken on trust.
    """
    if not isinstance(episode, dict) or episode["week"] != week:
        raise ValueError(f"not a record of {week}")
    _text(episode["title"])
    _text(episode["description"])
    datetime.fromisoformat(_text(episode["generated_at"]))
    audio = episode["audio"]
    expected = {f"{base}/{release_tag(week)}/{asset_name(week, 'mp3')}" for base in bases}
    if _text(audio["url"]) not in expected:
        raise ValueError("the audio url is not this week's file on an allowed https host")
    if audio["type"] != "audio/mpeg":
        raise ValueError("the audio type must be audio/mpeg")
    if not isinstance(audio["bytes"], int):
        raise ValueError("the audio size must be a whole number of bytes")
    _number(audio["bytes"], 1, MAX_BYTES)
    seconds = _number(audio["seconds"], 1, MAX_SECONDS)
    segments = episode["segments"]
    if not isinstance(segments, list) or not segments:
        raise ValueError("no segments")
    previous = 0.0
    for segment in segments:
        previous = _number(segment["start"], previous, seconds)
        _text(segment["title"])
        if segment.get("item_id") is not None:
            _text(segment["item_id"])
        turns = segment["turns"]
        if not isinstance(turns, list) or not turns:
            raise ValueError("a segment needs spoken turns")
        for turn in turns:
            if turn["speaker"] not in SPEAKERS:
                raise ValueError("unknown speaker")
            _text(turn["text"])


def load_episodes(root: Path, bases: list[str]) -> list[dict]:
    """Published episodes, newest week first.

    A record that cannot be used is skipped with a warning: the site is also the digest's, and a
    bad podcast file must not stop it from building.
    """
    episodes = []
    for path in sorted((root / "podcasts").glob("*.json"), reverse=True):
        if not WEEK_PATTERN.fullmatch(path.stem):
            continue
        try:
            episode = json.loads(path.read_text(encoding="utf-8"))
            check_episode(episode, path.stem, bases)
        except Exception as exc:  # noqa: BLE001 - whatever the file holds, the site still builds
            log.warning("skipping %s: %s: %s", path, type(exc).__name__, exc)
            continue
        episodes.append(episode)
    return episodes

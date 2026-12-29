"""The episode record kept in podcasts/<week>.json: link, timestamps and transcript.

The audio itself lives wherever `audio.url` points, so moving the files later only changes data.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

WEEK_PATTERN = re.compile(r"\d{4}-W\d{2}")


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


def _check(episode: dict, week: str) -> None:
    """Raise when the record lacks something the site needs."""
    audio = episode["audio"]
    if episode["week"] != week or not isinstance(audio["url"], str) or not isinstance(episode["title"], str):
        raise ValueError("wrong week, audio url or title")
    if not (int(audio["bytes"]) > 0 and float(audio["seconds"]) > 0 and audio["type"].startswith("audio/")):
        raise ValueError("audio needs a positive size and length and an audio type")
    previous = 0.0
    for segment in episode["segments"]:
        start = float(segment["start"])
        if not previous <= start < float(audio["seconds"]):
            raise ValueError("segment starts must rise and lie inside the audio")
        previous = start
        if not isinstance(segment["title"], str) or not all(
            turn["speaker"] in ("host", "expert") and isinstance(turn["text"], str) for turn in segment["turns"]
        ):
            raise ValueError("a segment needs a title and spoken turns")
    if not episode["segments"] or not episode["generated_at"]:
        raise ValueError("no segments or no date")


def load_episodes(root: Path) -> list[dict]:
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
            _check(episode, path.stem)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("skipping %s: %s", path, exc)
            continue
        episodes.append(episode)
    return episodes

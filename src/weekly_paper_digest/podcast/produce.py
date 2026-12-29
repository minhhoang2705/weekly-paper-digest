"""Build one episode into a work directory: script, speech, MP3, record and transcript.

Nothing is published here. The script and each finished segment are cached in the work
directory, so running again after a failure does not pay for them twice.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from ..config import Config
from ..llm import LLM
from ..store import load_week
from .audio import assemble, export_mp3
from .checks import script_errors
from .cost import CostLedger
from .episode import asset_name, release_url, transcript_text
from .items import Slot, select_slots
from .script import (
    CHECK_PROMPT, TURNS, forget_replies, length_warning, with_disclosure, write_script, writer_prompt,
)
from .speech import speakable, synthesize

log = logging.getLogger(__name__)

INTRO_TITLE = "Mở đầu"


def _digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def _read_json(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _script(cfg: Config, week: str, slots: list[Slot], out: Path, llm: LLM, ledger: CostLedger) -> dict:
    settings, path = cfg.podcast, out / "script.json"
    key = _digest(writer_prompt(), TURNS, CHECK_PROMPT, settings.models["script"], settings.models["check"], week,
                  [[s.key, s.role, s.item_id, s.kind, s.title, s.summary] for s in slots])
    cached = _read_json(path)
    if cached and cached["key"] == key and not script_errors(slots, cached["segments"], week, final=True):
        log.info("reusing the script in %s", path)
        return cached
    replies, paid = out / "script-steps", {}
    segments, findings = write_script(
        llm, ledger, settings, week, slots,
        keep=lambda name, value: _write_json(out / f"script-{name}.json", value), replies=replies, paid=paid,
    )
    calls = [call for request in paid.values() for call in request]
    script = {"key": key, "segments": segments, "minor_findings": findings, "calls": calls}
    _write_json(path, script)
    forget_replies(replies)
    return script


def _speech(cfg: Config, out: Path, tts, ledger: CostLedger, key: str, turns: list[dict]) -> tuple[bytes, list[dict]]:
    """One segment's PCM and the calls that paid for it."""
    model, voices = cfg.podcast.models["tts"], cfg.podcast.voices
    # Keyed by what is sent, so a change in how the text is spoken is read again.
    sent = [[turn["speaker"], speakable(turn["text"])] for turn in turns]
    path = out / "segments" / f"{key}-{_digest(model, voices, sent)}.pcm"
    record = path.with_suffix(".json")
    earlier = _read_json(record)["calls"] if record.exists() else []
    if path.exists() and record.exists():
        return path.read_bytes(), earlier
    start = len(ledger.calls)
    try:
        pcm = synthesize(tts, ledger, model, voices, turns, key)
    finally:  # a run that stops here has still paid, and the next one must count it
        calls = earlier + ledger.calls[start:]
        if calls:
            _write_json(record, {"calls": calls})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pcm)
    return pcm, calls


def _episode(cfg: Config, week: str, slots: list[Slot], turns: dict, times: list, mp3: Path,
             seconds: float, calls: list[dict], now: datetime) -> dict:
    items = [slot for slot in slots if slot.role != "intro"]
    listing = "; ".join(f"{n}. {slot.title}" for n, slot in enumerate(items, 1))
    return {
        "week": week,
        "title": f"Digest tuần {week}",
        "description": f"Người dẫn và chuyên gia (giọng do AI tạo) bàn về {len(items)} mục: {listing}",
        "generated_at": now.isoformat(),
        "audio": {
            "url": release_url((cfg.site or {}).get("repo_url", ""), week),
            "bytes": mp3.stat().st_size,
            "type": "audio/mpeg",
            "seconds": seconds,
        },
        "voices": dict(cfg.podcast.voices),
        "models": dict(cfg.podcast.models),
        "segments": [{
            "key": slot.key,
            "role": slot.role,
            "item_id": slot.item_id,
            "kind": slot.kind,
            "title": slot.title or INTRO_TITLE,
            "start": start,
            "seconds": length,
            "turns": turns[slot.key],
        } for slot, (start, length) in zip(slots, times)],
        "cost": {"usd": round(sum(call["usd"] for call in calls), 4), "calls": calls},
    }


def produce(*, cfg: Config, root: Path, week: str, out: Path, llm: LLM, tts, ledger: CostLedger,
            ffmpeg: str | None, script_only: bool = False, only_segment: str | None = None,
            deep_ranks: set[int] | None = None, now: datetime | None = None) -> dict | None:
    """The episode record, also written to `out` with the MP3 and the transcript.

    Returns None when `script_only` or `only_segment` stopped it early.
    """
    run = load_week(root / "data" / f"{week}.json")
    if run is None:
        raise RuntimeError(f"{week} has no digest data")
    slots = select_slots(run, cfg.podcast, deep_ranks)
    if only_segment and only_segment not in {slot.key for slot in slots}:
        raise RuntimeError(f"No segment {only_segment!r}; the keys are {[s.key for s in slots]}")

    script = _script(cfg, week, slots, out, llm, ledger)
    if warning := length_warning(slots, script["segments"]):
        log.warning(warning)
    turns = dict(script["segments"])
    turns["intro"] = with_disclosure(turns["intro"])
    titles = {slot.key: slot.title or INTRO_TITLE for slot in slots}
    draft = "\n\n".join(
        f"== {titles[s.key]} ==\n" + "\n".join(f"{t['speaker']}: {t['text']}" for t in turns[s.key]) for s in slots
    )
    (out / "script.txt").write_text(draft + "\n", encoding="utf-8")
    if script_only:
        return None

    calls, segments = list(script["calls"]), []
    for slot in slots:
        if only_segment and slot.key != only_segment:
            continue
        pcm, paid = _speech(cfg, out, tts, ledger, slot.key, turns[slot.key])
        segments.append(pcm)
        calls += paid
    if only_segment:
        export_mp3(segments[0], out / f"{only_segment}.mp3", title=titles[only_segment], ffmpeg=ffmpeg)
        return None

    pcm, times = assemble(segments)
    mp3 = out / asset_name(week, "mp3")
    seconds = export_mp3(pcm, mp3, title=f"Digest tuần {week}", ffmpeg=ffmpeg)
    episode = _episode(cfg, week, slots, turns, times, mp3, seconds, calls, now or datetime.now(timezone.utc))
    _write_json(out / asset_name(week, "json"), episode)
    (out / asset_name(week, "txt")).write_text(transcript_text(episode), encoding="utf-8")
    return episode

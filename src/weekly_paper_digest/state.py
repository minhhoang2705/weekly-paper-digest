from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .models import Item, title_key

ANALYSIS_FIELDS = ("topic", "promise", "scores", "reasons", "summary", "fulltext_source", "fulltext", "analyzed_week")


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def _seen_keys(item: Item) -> list[str]:
    keys: list[str] = [item.id, *(mid for mid in item.merged_ids if mid)]
    if tk := title_key(item.title):
        keys.append(f"title:{tk}")
    for mt in item.merged_titles:
        if mt:
            keys.append(f"title:{mt}")
    return keys


@dataclass
class State:
    """What earlier digests published, missed crawl windows, cached analyses, and the ISCA backlog.

    Committed to the repo by scripts/run-weekly.sh so weekly runs never repeat an item.
    Files live next to `path` (state/seen.json): `analyses/` and `isca_backlog.json`.
    """

    path: Path
    seen: dict[str, str] = field(default_factory=dict)          # item id / title key -> digest week
    isca_volumes: dict[str, str] | None = None                  # volume -> week scanned; None: first run
    scanned_isca: dict[str, str] = field(default_factory=dict)  # this run; persisted on save
    # source -> window it failed to crawl: {"since": iso, "until": iso, "week": digest week}.
    # The next run starts that source at "since" again, then clears the entry once it succeeds.
    source_gaps: dict[str, dict[str, str]] = field(default_factory=dict)
    # item id -> {"item": Item json, "added": week, "fed": week | None}
    backlog: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> State:
        state = cls(path=path)
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            state.seen = raw.get("seen", {})
            state.isca_volumes = raw.get("isca_volumes")
            state.source_gaps = raw.get("source_gaps", {})
        if state.backlog_path.exists():
            state.backlog = json.loads(state.backlog_path.read_text(encoding="utf-8"))
        return state

    @property
    def backlog_path(self) -> Path:
        return self.path.parent / "isca_backlog.json"

    @property
    def analyses_dir(self) -> Path:
        return self.path.parent / "analyses"

    # ------------------------------------------------------------ source gaps

    def gap(self, source: str) -> tuple[datetime, datetime] | None:
        found = self.source_gaps.get(source)
        if not found:
            return None
        return datetime.fromisoformat(found["since"]), datetime.fromisoformat(found["until"])

    def record_gap(self, source: str, since: datetime, until: datetime, week: str) -> None:
        """Remember a failed crawl; a source that keeps failing keeps its earliest missed start."""
        old = self.gap(source)
        if old:
            since, until = min(since, old[0]), max(until, old[1])
        self.source_gaps[source] = {"since": since.isoformat(), "until": until.isoformat(), "week": week}

    def clear_gap(self, source: str) -> None:
        self.source_gaps.pop(source, None)

    # ------------------------------------------------------------ published

    def is_seen(self, item: Item, current_week: str) -> bool:
        """Published in an EARLIER digest (itself or any merged identity); re-running the same week reproduces its picks."""
        return any(self.seen.get(k, current_week) != current_week for k in _seen_keys(item))

    def mark_published(self, items: list[Item], week: str, *, replace: bool = True) -> None:
        """Record `items` (plus their merged ids/titles) as `week`'s digest.

        When `replace=True` (default, normal weekly rerun), clear earlier entries for `week` first.
        When `replace=False` (backfill), only add `items` so entries bumped out of top 10 stay seen.
        """
        if replace:
            self.seen = {k: w for k, w in self.seen.items() if w != week}
        for item in items:
            for key in _seen_keys(item):
                self.seen[key] = week

    # ------------------------------------------------------------ analysis cache

    def _analysis_path(self, item_id: str) -> Path:
        base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:80]
        return self.analyses_dir / f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:8]}.json"

    def store_analysis(self, item: Item) -> None:
        """Persist one paid full-text analysis so later runs do not re-analyze the same item."""
        if not item.scores:
            return
        payload = {"id": item.id, **{k: getattr(item, k) for k in ANALYSIS_FIELDS}}
        _write_json(self._analysis_path(item.id), payload)

    def reuse_analysis(self, item: Item, valid_topics: dict[str, str]) -> bool:
        """Fill `item` from its cached analysis if it exists and its topic is still in the config."""
        path = self._analysis_path(item.id)
        if not path.exists():
            return False
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("topic") not in valid_topics or not cached.get("scores"):
            return False
        for k in ANALYSIS_FIELDS:
            setattr(item, k, cached[k])
        return True

    # ------------------------------------------------------------ ISCA volumes & backlog

    def isca_is_new(self, volume: str, current_week: str) -> bool:
        return (self.isca_volumes or {}).get(volume, current_week) == current_week

    def mark_isca_scanned(self, volume: str, week: str) -> None:
        self.scanned_isca[volume] = week

    def add_backlog(self, items: list[Item], week: str) -> None:
        """Record relevant ISCA papers that missed the shortlist (replacing any earlier run of `week`)."""
        self.backlog = {k: v for k, v in self.backlog.items() if v["added"] != week}
        for item in items:
            if item.id not in self.backlog:
                self.backlog[item.id] = {"item": item.to_json(), "added": week, "fed": None}

    def feed_backlog(self, week: str, limit: int) -> list[Item]:
        """Pop up to `limit` waiting ISCA papers (highest promise first) to compete in `week`."""
        # A rerun of `week` gets the same batch back; entries fed in earlier weeks are spent.
        candidates = [e for e in self.backlog.values() if e["added"] != week and e["fed"] in (None, week)]
        candidates.sort(key=lambda e: (-e["item"]["promise"], e["item"]["id"]))
        picked = candidates[:limit]
        for entry in picked:
            entry["fed"] = week
        return [Item.from_json(e["item"]) for e in picked]

    # ------------------------------------------------------------ persistence

    def save(self, week: str | None = None) -> None:
        volumes = dict(self.isca_volumes or {})
        if week is not None:
            volumes = {v: w for v, w in volumes.items() if w != week}
        volumes.update(self.scanned_isca)
        payload: dict = {"seen": self.seen, "isca_volumes": volumes, "source_gaps": self.source_gaps}
        _write_json(self.path, payload)
        # Drop entries that were already fed in a previous week; keep waiting ones and this week's.
        if week is not None:
            self.backlog = {k: v for k, v in self.backlog.items() if v["fed"] in (None, week)}
        if self.backlog or self.backlog_path.exists():
            _write_json(self.backlog_path, self.backlog)

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .models import Item, title_key

ANALYSIS_FIELDS = ("topic", "promise", "scores", "reasons", "summary", "fulltext_source", "fulltext", "analyzed_week")
# Bump when releases are analysed under different rules, so an earlier week's score is not carried over.
RELEASE_RULES_VERSION = 1


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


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
        """Published in an EARLIER digest; re-running the same week reproduces its picks."""
        keys = {k for k in (item.id, *item.merged_ids) if k}
        keys.update(f"title:{t}" for t in (title_key(item.title), *item.merged_titles) if t)
        return any(self.seen.get(k, current_week) != current_week for k in keys)

    def mark_published(self, items: list[Item], week: str, *, replace: bool = True) -> None:
        """Record `items` as `week`'s digest.

        When `replace=True` (default, normal weekly rerun), clear earlier entries for `week` first.
        When `replace=False` (backfill), only add `items` so entries bumped out of top 10 stay seen.
        """
        if replace:
            self.seen = {k: w for k, w in self.seen.items() if w != week}
        for item in items:
            for mid in (item.id, *item.merged_ids):
                if mid:
                    self.seen[mid] = week
            for mt in (title_key(item.title), *item.merged_titles):
                if mt:
                    self.seen[f"title:{mt}"] = week

    # ------------------------------------------------------------ analysis cache

    def _analysis_path(self, item_id: str) -> Path:
        base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:80]
        return self.analyses_dir / f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:8]}.json"

    def store_analysis(self, item: Item) -> None:
        """Persist a paid-for analysis right away, so a crash later in the run does not waste it."""
        payload = {"id": item.id, **{k: getattr(item, k) for k in ANALYSIS_FIELDS}}
        if item.is_release:
            payload["release_rules"] = RELEASE_RULES_VERSION
        write_json(self._analysis_path(item.id), payload)

    def reuse_analysis(self, item: Item, topics: dict[str, str], week: str) -> bool:
        """Attach the cached analysis of `item.id`; False when there is none or its topic left the config.

        A release analysed under older rules is only reused by a rerun of `week` itself, which has to
        reproduce what that week published.
        """
        path = self._analysis_path(item.id)
        if not path.exists():
            return False
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("id") != item.id or cached.get("topic") not in topics:
            return False
        outdated = item.is_release and cached.get("release_rules") != RELEASE_RULES_VERSION
        if outdated and cached.get("analyzed_week") != week:
            return False
        for key in ANALYSIS_FIELDS:
            setattr(item, key, cached.get(key))
        return True

    # ------------------------------------------------------------ ISCA backlog

    def feed_backlog(self, week: str, n: int) -> list[Item]:
        """Up to `n` backlogged items, highest triage promise first; each is offered in one week only.

        A same-week rerun gets the same items back: entries fed by `week` are offered again, and
        entries `week` itself added are never fed back into it.
        """
        for e in self.backlog.values():
            if e["fed"] == week:
                e["fed"] = None
        waiting = [e for e in self.backlog.values() if e["fed"] is None and e["added"] != week]
        waiting.sort(key=lambda e: (-e["item"]["promise"], e["item"]["id"]))
        for e in waiting[:n]:
            e["fed"] = week
        return [Item.from_json(e["item"]) for e in waiting[:n]]

    def add_backlog(self, items: list[Item], week: str) -> None:
        """Set `week`'s additions to `items`, replacing what an earlier run of that week added."""
        self.backlog = {k: e for k, e in self.backlog.items() if e["added"] != week}
        for item in items:
            self.backlog.setdefault(item.id, {"item": item.to_json(), "added": week, "fed": None})

    def save(self, week: str | None = None) -> None:
        """Persist seen/volumes/gaps; prune offered backlog entries only when `week` is given."""
        volumes = {**(self.isca_volumes or {}), **self.scanned_isca}
        payload = {
            "seen": dict(sorted(self.seen.items())),
            "isca_volumes": dict(sorted(volumes.items())),
            "source_gaps": dict(sorted(self.source_gaps.items())),
        }
        write_json(self.path, payload)
        if week is not None:
            backlog = {k: e for k, e in sorted(self.backlog.items()) if e["fed"] in (None, week)}
            write_json(self.backlog_path, backlog)
        elif self.backlog or self.backlog_path.exists():
            write_json(self.backlog_path, dict(sorted(self.backlog.items())))

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .models import Item, title_key


@dataclass
class State:
    """What earlier digests already published, and which ISCA volumes were scanned.

    Committed to the repo by scripts/run-weekly.sh so weekly runs never repeat an item.
    """

    path: Path
    seen: dict[str, str] = field(default_factory=dict)          # item id / title key -> digest week
    isca_volumes: dict[str, str] | None = None                  # volume -> week scanned; None: first run
    scanned_isca: dict[str, str] = field(default_factory=dict)  # this run; persisted on save
    # source -> window it failed to crawl: {"since": iso, "until": iso, "week": digest week}.
    # The next run starts that source at "since" again, then clears the entry once it succeeds.
    source_gaps: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> State:
        if not path.exists():
            return cls(path=path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            path=path,
            seen=raw.get("seen", {}),
            isca_volumes=raw.get("isca_volumes"),
            source_gaps=raw.get("source_gaps", {}),
        )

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

    def is_seen(self, item: Item, current_week: str) -> bool:
        """Published in an EARLIER digest; re-running the same week reproduces its picks."""
        keys = (item.id, f"title:{title_key(item.title)}")
        return any(self.seen.get(k, current_week) != current_week for k in keys)

    def mark_published(self, items: list[Item], week: str) -> None:
        for item in items:
            self.seen[item.id] = week
            self.seen[f"title:{title_key(item.title)}"] = week

    def republish(self, items: list[Item], week: str) -> None:
        """Make `items` exactly what `week` published (a merged backfill can change its top picks)."""
        self.seen = {k: v for k, v in self.seen.items() if v != week}
        self.mark_published(items, week)

    def save(self) -> None:
        volumes = {**(self.isca_volumes or {}), **self.scanned_isca}
        payload = {
            "seen": dict(sorted(self.seen.items())),
            "isca_volumes": dict(sorted(volumes.items())),
            "source_gaps": dict(sorted(self.source_gaps.items())),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

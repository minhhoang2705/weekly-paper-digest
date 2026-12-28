"""Structured per-week run data (data/YYYY-Www.json): the source of truth for the web UI."""
from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from .config import Config
from .models import Item, title_key


def save_run(
    path: Path,
    cfg: Config,
    week: str,
    since: datetime,
    now: datetime,
    scored: list[Item],
    top: list[Item],
    stats: dict[str, int],
    warnings: list[str],
    kept: dict | None = None,
    unread: list[Item] | None = None,
) -> None:
    """Write a week's run. `kept` is that week's earlier run when merging a backfill into it: its
    rows are retained verbatim (analyses included) and only re-ranked together with `scored`.
    `unread` are the related items of this run that were not analysed."""
    ranks = {item.id: n for n, item in enumerate(top, 1)}
    items = [item.to_json() for item in scored]
    items += [dict(row) for row in (kept or {}).get("items", [])]
    for row in items:
        row["rank"] = ranks.get(row["id"])
    items.sort(key=lambda r: (r["rank"] or 10**6, -r["total"]))
    pending = _newest_unread([*(unread_row(item) for item in unread or []), *(kept or {}).get("unread", [])])
    # A backfill may find that another week has analysed an entry in the meantime.
    analysed = [*items, *(analysed_rows(path.parent, week) if kept else [])]
    unread_rows = sorted(without_analysed(pending, analysed), key=lambda r: (-r["promise"], r["id"]))
    payload = {
        "week": week,
        "generated_at": now.isoformat(),
        "since": since.isoformat(),
        "weights": (kept or {}).get("weights", cfg.weights),
        "models": (kept or {}).get("models", cfg.models),
        "stats": stats,
        "warnings": warnings,
        "items": items,
        "unread": unread_rows,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def unread_row(item: Item) -> dict:
    """What an item that was never analysed needs to be shown, voted on and learned from."""
    row = {k: getattr(item, k) for k in ("id", "kind", "title", "url", "abstract", "topic", "promise")}
    # Kept only when present: they let a later analysis of a duplicate retire this entry.
    row.update({k: list(getattr(item, k)) for k in ("merged_ids", "merged_titles") if getattr(item, k)})
    return row


def _row_keys(rows: list[dict]) -> tuple[set[str], set[str]]:
    """Ids and normalised titles of stored rows, including those of merged duplicates."""
    ids: set[str] = set()
    titles: set[str] = set()
    for row in rows:
        ids.add(row["id"])
        ids.update(mid for mid in row.get("merged_ids") or () if mid)
        if key := title_key(row["title"]):
            titles.add(key)
        titles.update(mt for mt in row.get("merged_titles") or () if mt)
    return ids, titles


def _newest_unread(rows: list[dict]) -> list[dict]:
    """`rows` come newest first; drop each one that an earlier row covers by id, merged id or title."""
    kept: list[dict] = []
    for row in rows:
        if without_analysed([row], kept):
            kept.append(row)
    return kept


def without_analysed(unread: Iterable[dict], analysed: list[dict]) -> list[dict]:
    """Unread entries that no analysed row covers, by id, merged id or title."""
    ids, titles = _row_keys(analysed)
    return [
        row for row in unread
        if not ({row["id"], *row.get("merged_ids", ())} & ids)
        and not ({title_key(row["title"]), *row.get("merged_titles", ())} & titles)
    ]


def analysed_rows(data_dir: Path, other_than: str | None = None) -> list[dict]:
    return [row for run in load_runs(data_dir) if run["week"] != other_than for row in run["items"]]


def load_runs(data_dir: Path) -> list[dict]:
    """All runs, newest week first."""
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in data_dir.glob("*-W*.json")]
    return sorted(runs, key=lambda r: r["week"], reverse=True)


def load_week(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def item_from_row(row: dict) -> Item:
    """Rebuild an Item from a stored row (ranking and the Markdown digest need real Items)."""
    return Item.from_json(row)


def other_weeks_items(data_dir: Path, week: str) -> tuple[set[str], set[str]]:
    """Ids and normalised titles of every item stored in a week other than `week`."""
    return _row_keys(analysed_rows(data_dir, week))


# Work done on new items adds up; crawl counts of a re-crawled source replace the old count; every
# other funnel figure describes the week's original run and stays as it was.
ADDITIVE_STATS = ("LLM triage: liên quan", "phân tích + chấm điểm full-text")


def merge_stats(previous: dict[str, int], new: dict[str, int]) -> dict[str, int]:
    merged = dict(previous)  # keeps the original key order, which is the funnel order
    for key, value in new.items():
        if key.startswith("crawled · "):
            merged[key] = value
        elif key in ADDITIVE_STATS:
            merged[key] = merged.get(key, 0) + value
        else:
            merged.setdefault(key, value)
    return merged

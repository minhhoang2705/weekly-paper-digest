"""Structured per-week run data (data/YYYY-Www.json): the source of truth for the web UI."""
from __future__ import annotations

import json
from dataclasses import asdict, fields
from datetime import datetime
from pathlib import Path

from .config import Config
from .models import Item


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
) -> None:
    """Write a week's run. `kept` is that week's earlier run when merging a backfill into it: its
    rows are retained verbatim (analyses included) and only re-ranked together with `scored`."""
    ranks = {item.id: n for n, item in enumerate(top, 1)}
    items = []
    for item in scored:
        row = asdict(item)
        row["published"] = item.published.isoformat() if item.published else None
        items.append(row)
    items += [dict(row) for row in (kept or {}).get("items", [])]
    for row in items:
        row["rank"] = ranks.get(row["id"])
    items.sort(key=lambda r: (r["rank"] or 10**6, -r["total"]))
    payload = {
        "week": week,
        "generated_at": now.isoformat(),
        "since": since.isoformat(),
        "weights": (kept or {}).get("weights", cfg.weights),
        "models": (kept or {}).get("models", cfg.models),
        "stats": stats,
        "warnings": warnings,
        "items": items,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def load_runs(data_dir: Path) -> list[dict]:
    """All runs, newest week first."""
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in data_dir.glob("*-W*.json")]
    return sorted(runs, key=lambda r: r["week"], reverse=True)


def load_week(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def item_from_row(row: dict) -> Item:
    """Rebuild an Item from a stored row (ranking and the Markdown digest need real Items)."""
    known = {f.name for f in fields(Item)}
    data = {k: v for k, v in row.items() if k in known}
    data["published"] = datetime.fromisoformat(row["published"]) if row.get("published") else None
    return Item(**data)

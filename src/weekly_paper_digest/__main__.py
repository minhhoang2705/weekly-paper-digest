from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

from .config import load_config
from .pipeline import WINDOWED_SOURCES, parse_moment, run, week_window


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weekly-digest", description="Weekly speech paper digest")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (config.yaml, digests/, state/)")
    parser.add_argument("--lookback-days", type=int, help="override config.lookback_days")
    parser.add_argument("--dry-run", action="store_true", help="crawl + filter only; no LLM calls, nothing written")
    parser.add_argument("--week", help="backfill: ISO week, e.g. 2026-W48; crawls the window of that week's cron run (Monday 01:00 UTC, 7 days)")
    parser.add_argument("--since", help="backfill: window start, YYYY-MM-DD or ISO timestamp (UTC unless it has an offset)")
    parser.add_argument("--until", help="backfill: window end, same format; default: now. The digest merges into the ISO week containing it")
    parser.add_argument("--only", help=f"backfill: comma-separated sources to crawl, from {', '.join(sorted(WINDOWED_SOURCES))}")
    args = parser.parse_args(argv)
    backfill = any((args.week, args.since, args.until))
    if args.only is not None and not backfill:
        parser.error("--only needs --week, --since or --until")
    if args.week and (args.since or args.until):
        parser.error("--week cannot be combined with --since/--until")
    try:
        since = parse_moment(args.since) if args.since else None
        until = parse_moment(args.until) if args.until else None
        if args.week:
            week_window(args.week)  # validates the label
    except ValueError as exc:
        parser.error(str(exc))
    only = None
    if args.only is not None:
        only = frozenset(part.strip() for part in args.only.split(","))
        if not only or not only <= WINDOWED_SOURCES:
            parser.error(f"--only accepts: {', '.join(sorted(WINDOWED_SOURCES))}")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv(args.root / ".env")
    cfg = load_config(args.root / "config.yaml")

    try:
        result = run(
            cfg, args.root, lookback_days=args.lookback_days, dry_run=args.dry_run,
            since=since, until=until, week=args.week, only=only,
        )
    except (FileExistsError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for k, v in result.stats.items():
        print(f"{k}: {v}")
    for w in result.warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    if args.dry_run:
        by_kind: dict[str, int] = {}
        for item in result.candidates:
            by_kind[item.kind] = by_kind.get(item.kind, 0) + 1
        print("candidates by kind:", by_kind)
        for item in result.candidates[:15]:
            print(f"  [{item.kind}] {item.title[:100]}  ({', '.join(item.sources)})")
    else:
        print(f"digest: {result.digest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

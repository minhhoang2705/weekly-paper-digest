from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

from .config import load_config
from .pipeline import WINDOWED_SOURCES, parse_day, run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weekly-digest", description="Weekly speech paper digest")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (config.yaml, digests/, state/)")
    parser.add_argument("--lookback-days", type=int, help="override config.lookback_days")
    parser.add_argument("--dry-run", action="store_true", help="crawl + filter only; no LLM calls, nothing written")
    parser.add_argument("--since", help="backfill: window start, YYYY-MM-DD (UTC). Builds the digest of the ISO week of --until")
    parser.add_argument("--until", help="backfill: window end, YYYY-MM-DD (UTC, inclusive); default: now")
    parser.add_argument("--only", help=f"backfill: comma-separated sources to crawl, from {', '.join(sorted(WINDOWED_SOURCES))}")
    parser.add_argument("--overwrite", action="store_true", help="backfill: replace an existing digest for that week")
    args = parser.parse_args(argv)
    if (args.until or args.only or args.overwrite) and not (args.since or args.until):
        parser.error("--only/--overwrite need --since and/or --until")
    try:
        since = parse_day(args.since) if args.since else None
        until = parse_day(args.until, end_of_day=True) if args.until else None
    except ValueError as exc:
        parser.error(str(exc))
    only = frozenset(s.strip() for s in args.only.split(",") if s.strip()) if args.only else None
    if only and not only <= WINDOWED_SOURCES:
        parser.error(f"--only accepts: {', '.join(sorted(WINDOWED_SOURCES))}")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv(args.root / ".env")
    cfg = load_config(args.root / "config.yaml")

    try:
        result = run(
            cfg, args.root, lookback_days=args.lookback_days, dry_run=args.dry_run,
            since=since, until=until, only=only, overwrite=args.overwrite,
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

"""`weekly-podcast`: build an episode locally, or run one step of the publishing job.

    weekly-podcast --week 2026-W53                 build into podcast-out/2026-W53, publish nothing
    weekly-podcast --week 2026-W53 --script-only   stop after the checked script
    weekly-podcast --week 2026-W53 --deep 2,3,4    these ranks in depth and first, the others briefly
    weekly-podcast --week 2026-W53 --step plan     the CI job's steps: plan, claim, build, publish
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from ..config import load_config
from ..llm import LLM
from ..pipeline import iso_week
from .audio import find_ffmpeg
from .cost import CostLedger
from .episode import WEEK_PATTERN, asset_name, audio_bases
from .produce import produce
from .publish import Releases, claim_attempt, plan, publish, record_spend
from .script import REQUEST_TIMEOUT_SECONDS
from .speech import build_tts_client


def _output(name: str, value: str) -> None:
    """Print a result and hand it to the workflow as a step output."""
    print(f"{name}={value}")
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")


def _repository(repo_url: str) -> str:
    match = re.search(r"github\.com[/:]([^/]+/[^/]+?)(?:\.git|/)?$", repo_url or "")
    if not match:
        raise RuntimeError("config.site.repo_url is not a GitHub repository")
    return match.group(1)


def _ranks(text: str) -> set[int]:
    parts = text.split(",")
    if not all(re.fullmatch(r"\s*[1-9]\d*\s*", part) for part in parts):
        raise argparse.ArgumentTypeError("list ranks with commas, e.g. 2,3,4,5,6")
    return {int(part) for part in parts}


def _build(args, cfg, out: Path) -> None:
    ffmpeg = None if args.script_only else find_ffmpeg()  # found before anything is paid for
    # Raises with a clear message when the key is missing.
    llm = LLM(retry=False, timeout_seconds=REQUEST_TIMEOUT_SECONDS)
    tts = build_tts_client(os.environ["GEMINI_API_KEY"])
    ceiling = cfg.podcast.max_usd_per_run if args.max_usd is None else args.max_usd
    ledger = CostLedger(ceiling, path=args.ledger)
    before = ledger.total
    out.mkdir(parents=True, exist_ok=True)
    try:
        episode = produce(
            cfg=cfg, root=args.root, week=args.week, out=out, llm=llm, tts=tts, ledger=ledger, ffmpeg=ffmpeg,
            script_only=args.script_only, only_segment=args.segment, deep_ranks=args.deep,
        )
    finally:
        spent = ledger.total - before
        print(f"spent in this run: {spent:.4f} USD (ledger total {ledger.total:.4f} of {ledger.ceiling_usd})")
        if args.step == "build" and args.record_spend:
            record_spend(args.root, args.week, spent)
    if episode:
        minutes = episode["audio"]["seconds"] / 60
        print(f"episode: {out / asset_name(args.week, 'mp3')} ({minutes:.1f} min)")
        print(f"transcript: {out / asset_name(args.week, 'txt')}")
    else:
        print(f"stopped early; see {out}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weekly-podcast", description="Weekly two-person podcast")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (config.yaml, data/, podcasts/)")
    parser.add_argument("--week", help="ISO week, e.g. 2026-W53 (default: the current one)")
    parser.add_argument("--step", choices=("plan", "claim", "build", "publish"), default="build")
    parser.add_argument("--out", type=Path, help="work directory (default: <root>/podcast-out/<week>)")
    parser.add_argument("--script-only", action="store_true", help="stop after the checked script")
    parser.add_argument("--segment", help="read only this segment (e.g. item_01) and stop")
    parser.add_argument("--deep", type=_ranks, metavar="RANKS",
                        help="ranks to discuss in depth, e.g. 2,3,4,5,6; repeat it on every run of the episode")
    parser.add_argument("--max-usd", type=float, help="ceiling instead of config.podcast.max_usd_per_run")
    parser.add_argument("--ledger", type=Path, help="keep the cost ledger here, so several runs share one ceiling")
    parser.add_argument("--record-spend", action="store_true",
                        help="add this run's cost to state/podcast_attempts.json (the CI job does)")
    args = parser.parse_args(argv)
    args.week = args.week or iso_week(datetime.now(timezone.utc))
    if not WEEK_PATTERN.fullmatch(args.week):
        parser.error("--week must look like 2026-W53")
    # "nan" and "inf" parse as floats, and no spending would ever exceed them.
    if args.max_usd is not None and not (math.isfinite(args.max_usd) and args.max_usd > 0):
        parser.error("--max-usd must be a positive amount")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv(args.root / ".env")
    cfg = load_config(args.root / "config.yaml")
    out = args.out or args.root / "podcast-out" / args.week

    try:
        if args.step == "plan":
            action = plan(args.root, args.week, enabled=cfg.podcast.enabled,
                          limit=cfg.podcast.max_attempts_per_week,
                          releases=Releases(_repository(cfg.site.get("repo_url", ""))), bases=audio_bases(cfg))
            _output("action", action)
        elif args.step == "claim":
            allowed = claim_attempt(args.root, args.week, cfg.podcast.max_attempts_per_week)
            _output("allowed", "true" if allowed else "false")
        elif args.step == "publish":
            publish(args.root, args.week, out, Releases(_repository(cfg.site.get("repo_url", ""))),
                    audio_bases(cfg))
        else:
            _build(args, cfg, out)
    except Exception as exc:  # noqa: BLE001 - one clear line for the job log, then a failed job
        logging.getLogger(__name__).debug("podcast failed", exc_info=True)
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

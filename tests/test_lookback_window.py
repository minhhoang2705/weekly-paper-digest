from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from weekly_paper_digest import pipeline
from weekly_paper_digest.config import load_config

UTC = timezone.utc
# The previous digest's window ended when its run started, a few seconds after Monday 01:00 UTC.
PREVIOUS_RUN_END = datetime(2026, 11, 23, 1, 0, 7, tzinfo=UTC)
NEXT_MONDAY = datetime(2026, 11, 30, 1, 0, tzinfo=UTC)


@pytest.mark.parametrize("delay", [
    timedelta(0), timedelta(minutes=45), timedelta(days=1),
    timedelta(days=2), timedelta(days=2, minutes=15), timedelta(days=2, hours=6),
], ids=["on time", "45 minutes late", "retry next day", "retry two days later",
        "two-day retry, scheduler 15 minutes late", "two-day retry, scheduler 6 hours late"])
def test_normal_run_window_reaches_back_to_the_previous_run(tmp_path: Path, monkeypatch, delay: timedelta):
    """A late or retried run must start no later than where the previous one ended."""
    now = NEXT_MONDAY + delay

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    seen_since: list[datetime] = []

    def fetch(ctx):
        seen_since.append(ctx.since)
        return []

    monkeypatch.setattr(pipeline, "datetime", FrozenDatetime)
    monkeypatch.setattr(pipeline, "registry", lambda: {"arxiv": fetch})
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}}

    pipeline.run(cfg, tmp_path, dry_run=True)

    assert seen_since == [now - timedelta(days=cfg.lookback_days)]
    assert seen_since[0] <= PREVIOUS_RUN_END

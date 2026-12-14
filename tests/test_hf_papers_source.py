import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest.config import load_config
from weekly_paper_digest.sources import PartialFailure, SourceContext, hf
from weekly_paper_digest.state import State

SINCE = datetime(2026, 11, 16, tzinfo=timezone.utc)
NOW = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)


def _day(*ids):
    papers = [{"paper": {"id": i, "title": f"Paper {i}", "publishedAt": "2026-11-16T00:00:00Z", "summary": "speech"}} for i in ids]
    return json.dumps(papers).encode()


class DayClient:
    """One scripted answer list per requested date: a status code, or a 200 body."""

    def __init__(self, script):
        self.script, self.asked = script, []

    def get(self, url, params=None):
        day = params["date"]
        self.asked.append(day)
        outcome = self.script[day].pop(0)
        status, body = (outcome, b"") if isinstance(outcome, int) else (200, outcome)
        return httpx.Response(status, content=body, request=httpx.Request("GET", url))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)


def _ctx(client, tmp_path):
    cfg = load_config(Path("config.yaml"))
    return SourceContext(client=client, cfg=cfg, since=SINCE, now=NOW, week="2026-W47", state=State(path=tmp_path / "s.json"))


def test_a_rate_limited_day_is_retried_instead_of_failing_the_window(tmp_path):
    client = DayClient({"2026-11-16": [_day("2611.1")], "2026-11-17": [429, _day("2611.2")], "2026-11-18": [_day()]})
    items = hf.fetch_papers(_ctx(client, tmp_path))
    assert [i.id for i in items] == ["arxiv:2611.1", "arxiv:2611.2"]
    assert client.asked.count("2026-11-17") == 2


def test_days_already_fetched_survive_a_later_day_that_keeps_failing(tmp_path):
    client = DayClient({"2026-11-16": [_day("2611.1")], "2026-11-17": [_day("2611.2")], "2026-11-18": [503] * 5})
    with pytest.raises(PartialFailure) as caught:
        hf.fetch_papers(_ctx(client, tmp_path))
    assert [i.id for i in caught.value.items] == ["arxiv:2611.1", "arxiv:2611.2"]


def test_failure_on_the_first_day_still_raises_plainly(tmp_path):
    client = DayClient({"2026-11-16": [503] * 5})
    with pytest.raises(httpx.HTTPStatusError):
        hf.fetch_papers(_ctx(client, tmp_path))


def _dated(*pairs):
    return json.dumps([
        {"paper": {"id": i, "title": f"Paper {i}", "publishedAt": at, "summary": "speech"}} for i, at in pairs
    ]).encode()


def test_window_end_cuts_the_last_day_by_time_and_never_fetches_later_days(tmp_path):
    ctx = _ctx(DayClient({}), tmp_path)
    ctx.since, ctx.until = datetime(2026, 11, 16, 1, tzinfo=timezone.utc), datetime(2026, 11, 23, 1, tzinfo=timezone.utc)
    days = {f"2026-11-{d}": [_day()] for d in range(16, 23)}
    days["2026-11-23"] = [_dated(("2611.in", "2026-11-23T00:00:00Z"), ("2611.out", "2026-11-23T09:30:00Z"))]
    client = DayClient(days)
    ctx.client = client
    items = hf.fetch_papers(ctx)
    assert [i.id for i in items] == ["arxiv:2611.in"]
    assert client.asked[-1] == "2026-11-23" and "2026-11-24" not in client.asked


def test_dates_are_taken_in_utc_whatever_the_offset_of_the_window(tmp_path):
    plus7 = timezone(timedelta(hours=7))
    ctx = _ctx(DayClient({}), tmp_path)
    ctx.since, ctx.until = datetime(2026, 11, 22, 6, tzinfo=plus7), datetime(2026, 11, 23, 6, tzinfo=plus7)  # = 2026-11-21T23:00Z .. 2026-11-22T23:00Z
    client = DayClient({"2026-11-21": [_day()], "2026-11-22": [_day()]})
    ctx.client = client
    hf.fetch_papers(ctx)
    assert client.asked == ["2026-11-21", "2026-11-22"]

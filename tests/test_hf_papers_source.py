import json
from datetime import datetime, timezone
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

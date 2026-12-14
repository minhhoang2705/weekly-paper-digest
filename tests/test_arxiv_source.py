from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest.config import load_config
from weekly_paper_digest.sources import PartialFailure, SourceContext, arxiv
from weekly_paper_digest.state import State

NOW = datetime(2026, 11, 23, 1, 0, tzinfo=timezone.utc)
SINCE = datetime(2026, 11, 16, tzinfo=timezone.utc)


def _feed(*ids_and_days):
    entries = "".join(
        f"<entry><id>http://arxiv.org/abs/{i}v1</id><title>Paper {i}</title><summary>speech</summary>"
        f"<published>2026-11-{day:02d}T10:00:00Z</published><author><name>A</name></author></entry>"
        for i, day in ids_and_days
    )
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()


def _resp(status, body=b"", **headers):
    return httpx.Response(status, content=body, headers=headers, request=httpx.Request("GET", arxiv.API))


class ScriptedClient:
    def __init__(self, *responses):
        self.responses, self.queries = list(responses), []

    def get(self, url, params=None):
        self.queries.append(params["search_query"])
        return self.responses.pop(0)


@pytest.fixture
def no_sleep(monkeypatch):
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    return waits


def _ctx(client, tmp_path, **kw):
    cfg = load_config(Path("config.yaml"))
    return SourceContext(client=client, cfg=cfg, since=SINCE, now=NOW, week="2026-W48",
                         state=State(path=tmp_path / "seen.json"), **kw)


def test_429_then_success_returns_papers(tmp_path, no_sleep):
    client = ScriptedClient(_resp(429, **{"Retry-After": "20"}), _resp(200, _feed(("2611.00001", 20))))
    items = arxiv.fetch(_ctx(client, tmp_path))
    assert [i.id for i in items] == ["arxiv:2611.00001"]
    assert len(client.queries) == 2
    assert 20 in no_sleep  # Retry-After honoured


def test_persistent_429_raises_so_the_pipeline_records_a_gap(tmp_path, no_sleep):
    client = ScriptedClient(*[_resp(429)] * 5)
    with pytest.raises(httpx.HTTPStatusError):
        arxiv.fetch(_ctx(client, tmp_path))
    backoffs = [w for w in no_sleep if w]  # the first page needs no politeness pause
    assert len(backoffs) == 4 and min(backoffs) >= arxiv.MIN_INTERVAL


def test_429_after_the_first_page_keeps_what_was_fetched(tmp_path, no_sleep):
    first_page = _feed(*[(f"2611.{n:05d}", 20) for n in range(arxiv.PAGE)])
    client = ScriptedClient(_resp(200, first_page), *[_resp(429)] * 5)
    with pytest.raises(PartialFailure) as caught:
        arxiv.fetch(_ctx(client, tmp_path))
    assert len(caught.value.items) == arxiv.PAGE


def test_backfill_window_is_part_of_the_query_and_upper_bound_filters(tmp_path, no_sleep):
    until = datetime(2026, 11, 23, 23, 59, 59, tzinfo=timezone.utc)
    client = ScriptedClient(_resp(200, _feed(("2611.00002", 22), ("2611.00003", 25))))
    items = arxiv.fetch(_ctx(client, tmp_path, until=until))
    assert "submittedDate:[202611160000 TO 202611232359]" in client.queries[0]
    assert [i.id for i in items] == ["arxiv:2611.00002"]  # the 25th is after the window end


def test_normal_run_query_has_no_date_clause(tmp_path, no_sleep):
    client = ScriptedClient(_resp(200, _feed(("2611.00004", 20))))
    arxiv.fetch(_ctx(client, tmp_path))
    assert "submittedDate" not in client.queries[0]


def test_hc_and_ar_only_match_through_the_abstract_speech_gate():
    cfg = load_config(Path("config.yaml"))
    src = cfg.source("arxiv")
    assert "cs.HC" not in src["categories"] and "cs.AR" not in src["categories"]
    query = arxiv._query(src["categories"], src["keyword_categories"])
    assert "cat:cs.HC" in query and "cat:cs.AR" in query
    assert "((cat:cs.CL OR cat:cs.AI OR cat:cs.LG OR cat:cs.HC OR cat:cs.AR) AND (abs:speech" in query

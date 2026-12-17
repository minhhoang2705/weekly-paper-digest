from datetime import datetime, timedelta, timezone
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


def _ctx(client, tmp_path, since=SINCE, **kw):
    cfg = load_config(Path("config.yaml"))
    return SourceContext(client=client, cfg=cfg, since=since, now=NOW, week="2026-W48",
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
    until = datetime(2026, 11, 23, 1, 0, tzinfo=timezone.utc)
    since = datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc)
    client = ScriptedClient(_resp(200, _feed(("2611.00002", 22), ("2611.00003", 25))))
    items = arxiv.fetch(_ctx(client, tmp_path, until=until, since=since))
    # minute resolution, GMT, end rounded up one minute so the window's last seconds survive
    assert "submittedDate:[202611160100 TO 202611230101]" in client.queries[0]
    assert [i.id for i in items] == ["arxiv:2611.00002"]  # the 25th is after the window end


def test_window_query_is_converted_to_utc():
    plus7 = timezone(timedelta(hours=7))
    lo, hi = datetime(2026, 11, 16, 8, 0, tzinfo=plus7), datetime(2026, 11, 23, 8, 0, tzinfo=plus7)
    assert "submittedDate:[202611160100 TO 202611230101]" in arxiv._query(["eess.AS"], [], (lo, hi))


def test_an_empty_window_is_not_a_failure(tmp_path, no_sleep):
    until = datetime(2026, 11, 22, 23, 59, tzinfo=timezone.utc)  # a weekend: arXiv publishes nothing
    since = datetime(2026, 11, 21, tzinfo=timezone.utc)
    client = ScriptedClient(*[_resp(200, _feed())] * 3)
    assert arxiv.fetch(_ctx(client, tmp_path, until=until, since=since)) == []


def test_a_window_ending_on_a_page_boundary_ends_cleanly(tmp_path, no_sleep):
    until = datetime(2026, 11, 23, tzinfo=timezone.utc)
    full = _feed(*[(f"2611.{n:05d}", 20) for n in range(arxiv.PAGE)])
    client = ScriptedClient(_resp(200, full), *[_resp(200, _feed())] * 3)
    assert len(arxiv.fetch(_ctx(client, tmp_path, until=until))) == arxiv.PAGE


def test_open_ended_empty_feed_is_still_an_api_failure(tmp_path, no_sleep):
    client = ScriptedClient(*[_resp(200, _feed())] * 3)
    with pytest.raises(PartialFailure):
        arxiv.fetch(_ctx(client, tmp_path))


def test_catch_up_cut_off_by_max_results_is_reported_not_silently_complete(tmp_path, no_sleep):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["arxiv"]["max_results"] = 2 * arxiv.PAGE
    full = _feed(*[(f"2611.{n:05d}", 20) for n in range(arxiv.PAGE)])  # all inside the window
    client = ScriptedClient(_resp(200, full), _resp(200, full))
    ctx = _ctx(client, tmp_path)
    ctx.cfg = cfg
    with pytest.raises(PartialFailure, match="max_results"):
        arxiv.fetch(ctx)


def test_reaching_the_window_start_before_the_cap_is_complete(tmp_path, no_sleep):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["arxiv"]["max_results"] = 2 * arxiv.PAGE
    older = _feed(*[(f"2611.{n:05d}", 20 if n < arxiv.PAGE - 1 else 10) for n in range(arxiv.PAGE)])
    client = ScriptedClient(_resp(200, older))
    ctx = _ctx(client, tmp_path)
    ctx.cfg = cfg
    assert len(arxiv.fetch(ctx)) == arxiv.PAGE - 1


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

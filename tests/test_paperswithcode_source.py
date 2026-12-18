from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest.config import load_config
from weekly_paper_digest.sources import PartialFailure, SourceContext, paperswithcode
from weekly_paper_digest.state import State

SINCE = datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc)
UNTIL = datetime(2026, 11, 23, 1, 0, tzinfo=timezone.utc)


def _paper(n: int, published: str) -> dict:
    return {"id": f"p{n}", "arxiv_id": f"2611.{n:05d}", "title": f"Paper {n}", "published": published}


def _ctx(tmp_path: Path, handler) -> SourceContext:
    return SourceContext(
        client=httpx.Client(transport=httpx.MockTransport(handler)), cfg=load_config(Path("config.yaml")),
        since=SINCE, now=UNTIL, week="2026-W48", state=State(path=tmp_path / "seen.json"), until=UNTIL,
    )


def test_papers_published_before_the_window_start_are_dropped(tmp_path: Path):
    """The API filters by calendar day, so the start day brings in papers from before `since`."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [
            _paper(1, "2026-11-16T00:30:00Z"),   # same day as since, but 30 minutes early
            _paper(2, "2026-11-16T01:00:00Z"),   # exactly at since: kept
            _paper(3, "2026-11-20T12:00:00Z"),
            _paper(4, "2026-11-23T01:00:01Z"),   # just after the end
        ], "next_page": None})

    items = paperswithcode.fetch(_ctx(tmp_path, handler))
    assert [i.id for i in items] == ["arxiv:2611.00002", "arxiv:2611.00003"]


def _two_pages(second: httpx.Response):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["page"] == "1":
            return httpx.Response(200, json={"results": [_paper(1, "2026-11-18T00:00:00Z")], "next_page": 2})
        return second
    return handler


@pytest.mark.parametrize("second", [
    httpx.Response(200, content=b"<html>maintenance</html>"),          # not JSON
    httpx.Response(200, json={"detail": "something else"}),            # no "results"
    httpx.Response(200, json={"results": [{"id": "x"}], "next_page": None}),  # record without a title
])
def test_a_bad_later_page_keeps_the_pages_already_fetched(tmp_path: Path, second: httpx.Response):
    with pytest.raises(PartialFailure) as caught:
        paperswithcode.fetch(_ctx(tmp_path, _two_pages(second)))
    assert [i.id for i in caught.value.items] == ["arxiv:2611.00001"]
    assert "trang 2" in str(caught.value)


def test_a_bad_first_page_still_fails_the_source(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json")

    with pytest.raises(ValueError):
        paperswithcode.fetch(_ctx(tmp_path, handler))


def test_paging_that_never_ends_stops_at_the_cap_and_reports_it(tmp_path: Path):
    requested: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        requested.append(page)
        return httpx.Response(200, json={"results": [_paper(page, "2026-11-18T00:00:00Z")], "next_page": page + 1})

    with pytest.raises(PartialFailure) as caught:
        paperswithcode.fetch(_ctx(tmp_path, handler))
    assert requested == list(range(1, paperswithcode.MAX_PAGES + 1))
    assert len(caught.value.items) == paperswithcode.MAX_PAGES


def test_a_next_page_that_points_back_to_page_one_still_keeps_the_pages_fetched(tmp_path: Path):
    """What counts is whether a page succeeded, not which page number the failing request asked for."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"results": [_paper(1, "2026-11-18T00:00:00Z")], "next_page": 1})
        return httpx.Response(200, content=b"<html>maintenance</html>")

    with pytest.raises(PartialFailure) as caught:
        paperswithcode.fetch(_ctx(tmp_path, handler))
    assert [i.id for i in caught.value.items] == ["arxiv:2611.00001"]

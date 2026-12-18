from datetime import datetime, timezone

import httpx
import pytest

from weekly_paper_digest.sources import PartialFailure, SourceContext
from weekly_paper_digest.sources.hf import fetch_papers

NOW = datetime(2026, 10, 5, 1, 0, tzinfo=timezone.utc)


def _client(unpublished: set[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        date = request.url.params["date"]
        if date in unpublished:
            return httpx.Response(400, json={"error": '"date" must be less than or equal to ...'})
        paper = {"id": f"2610.{date[-2:]}000", "title": f"Paper {date}", "upvotes": 1}
        return httpx.Response(200, json=[{"paper": paper}])
    return httpx.Client(transport=httpx.MockTransport(handler))


def _ctx(client: httpx.Client) -> SourceContext:
    since = datetime(2026, 10, 3, 1, 0, tzinfo=timezone.utc)
    return SourceContext(client=client, cfg=None, since=since, now=NOW, week="2026-W41", state=None)


def test_today_not_yet_listed_keeps_earlier_days():
    items = fetch_papers(_ctx(_client({"2026-10-05"})))
    assert [i.title for i in items] == ["Paper 2026-10-03", "Paper 2026-10-04"]


def test_rejected_past_day_still_fails():
    with pytest.raises(PartialFailure) as caught:
        fetch_papers(_ctx(_client({"2026-10-04"})))
    assert [i.title for i in caught.value.items] == ["Paper 2026-10-03"]

    with pytest.raises(httpx.HTTPStatusError):
        fetch_papers(_ctx(_client({"2026-10-03"})))


def test_unparseable_day_keeps_earlier_days():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["date"] == "2026-10-04":
            return httpx.Response(200, content=b"<html>maintenance</html>")
        paper = {"id": "2610.03000", "title": "Paper 2026-10-03", "upvotes": 1}
        return httpx.Response(200, json=[{"paper": paper}])

    with pytest.raises(PartialFailure) as caught:
        fetch_papers(_ctx(httpx.Client(transport=httpx.MockTransport(handler))))
    assert [i.title for i in caught.value.items] == ["Paper 2026-10-03"]

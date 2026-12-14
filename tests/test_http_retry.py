from datetime import datetime, timezone

import httpx
import pytest

from weekly_paper_digest.http import get_with_retry, retry_after_seconds


class FakeClient:
    """Plays back scripted outcomes: an httpx.Response, or an exception to raise."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def get(self, url, params=None):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _resp(status, **headers):
    return httpx.Response(status, headers=headers, request=httpx.Request("GET", "https://x.test"))


def test_429_is_retried_with_exponential_backoff_until_success():
    client, waits = FakeClient(_resp(429), _resp(429), _resp(200)), []
    resp = get_with_retry(client, "https://x.test", base_delay=5, sleep=waits.append)
    assert resp.status_code == 200 and client.calls == 3
    assert waits == [5, 10]


def test_retry_after_header_wins_over_backoff():
    client, waits = FakeClient(_resp(429, **{"Retry-After": "42"}), _resp(200)), []
    get_with_retry(client, "https://x.test", base_delay=5, sleep=waits.append)
    assert waits == [42]


def test_min_delay_floor_and_max_delay_cap():
    client, waits = FakeClient(_resp(503, **{"Retry-After": "1"}), _resp(503, **{"Retry-After": "9999"}), _resp(200)), []
    get_with_retry(client, "https://x.test", min_delay=3, max_delay=60, sleep=waits.append)
    assert waits == [3, 60]


def test_last_response_is_returned_so_caller_reports_the_real_status():
    client, waits = FakeClient(_resp(429), _resp(429), _resp(429)), []
    resp = get_with_retry(client, "https://x.test", attempts=3, base_delay=1, sleep=waits.append)
    assert resp.status_code == 429 and client.calls == 3 and len(waits) == 2
    with pytest.raises(httpx.HTTPStatusError):
        resp.raise_for_status()


def test_client_errors_other_than_429_are_not_retried():
    client = FakeClient(_resp(404))
    assert get_with_retry(client, "https://x.test", sleep=lambda s: None).status_code == 404
    assert client.calls == 1


def test_transport_errors_are_retried_then_reraised():
    client, waits = FakeClient(httpx.ReadTimeout("slow"), _resp(200)), []
    assert get_with_retry(client, "https://x.test", sleep=waits.append).status_code == 200
    client = FakeClient(httpx.ReadTimeout("a"), httpx.ReadTimeout("b"))
    with pytest.raises(httpx.ReadTimeout):
        get_with_retry(client, "https://x.test", attempts=2, sleep=lambda s: None)


def test_retry_after_accepts_seconds_http_dates_and_ignores_junk():
    now = datetime(2026, 11, 23, 1, 0, 0, tzinfo=timezone.utc)
    assert retry_after_seconds(_resp(429, **{"Retry-After": "7"}), now) == 7
    assert retry_after_seconds(_resp(429, **{"Retry-After": "Mon, 23 Nov 2026 01:00:30 GMT"}), now) == 30
    assert retry_after_seconds(_resp(429, **{"Retry-After": "soon"}), now) is None
    assert retry_after_seconds(_resp(429), now) is None


@pytest.mark.parametrize("junk", ["nan", "inf", "-inf", "soon"])
def test_non_finite_retry_after_is_ignored_so_backoff_still_applies(junk):
    assert retry_after_seconds(_resp(429, **{"Retry-After": junk})) is None
    client, waits = FakeClient(_resp(429, **{"Retry-After": junk}), _resp(200)), []
    get_with_retry(client, "https://x.test", base_delay=5, sleep=waits.append)
    assert waits == [5]

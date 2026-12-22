from __future__ import annotations

import math
import os
import time
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

USER_AGENT = "weekly-paper-digest/0.1 (+https://github.com/minhhoang2705/weekly-paper-digest)"


def make_client() -> httpx.Client:
    transport = httpx.HTTPTransport(retries=3)
    return httpx.Client(
        transport=transport,
        follow_redirects=True,
        timeout=httpx.Timeout(60.0, connect=15.0),
        headers={"User-Agent": USER_AGENT},
    )


def github_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


def retry_after_seconds(resp: httpx.Response, now: datetime | None = None) -> float | None:
    """Parse Retry-After (delta-seconds or HTTP date); None when absent or unreadable."""
    value = resp.headers.get("Retry-After")
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        seconds = None
    if seconds is not None:
        return max(0.0, seconds) if math.isfinite(seconds) else None
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())


def get_with_retry(
    client: httpx.Client,
    url: str,
    *,
    params: dict | None = None,
    headers: dict[str, str] | None = None,
    attempts: int = 5,
    base_delay: float = 5.0,
    max_delay: float = 300.0,
    min_delay: float = 0.0,
    sleep: Callable[[float], None] | None = None,
) -> httpx.Response:
    """GET that waits and retries on 429/5xx and transport errors.

    The wait is the server's Retry-After when it sends one, otherwise base_delay * 2**n; it is
    never shorter than min_delay (arXiv asks for one request every 3 seconds) nor longer than
    max_delay. After the last attempt the final response is returned so the caller's
    raise_for_status() reports the real status; a final transport error is re-raised.
    """
    wait = sleep or time.sleep
    for attempt in range(attempts):
        last = attempt == attempts - 1
        try:
            resp = client.get(url, params=params) if headers is None else client.get(url, params=params, headers=headers)
        except httpx.TransportError:
            if last:
                raise
            delay = base_delay * 2**attempt
        else:
            if resp.status_code not in RETRY_STATUSES or last:
                return resp
            hinted = retry_after_seconds(resp)
            delay = hinted if hinted is not None else base_delay * 2**attempt
        wait(max(min_delay, min(delay, max_delay)))
    raise AssertionError("unreachable: attempts must be >= 1")  # pragma: no cover

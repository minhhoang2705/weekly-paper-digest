from __future__ import annotations

import ipaddress
import math
import os
import socket
import time
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from .models import arxiv_id_from_url

USER_AGENT = "weekly-paper-digest/0.1 (+https://github.com/minhhoang2705/weekly-paper-digest)"
TRACKING_QUERY_PARAMS = frozenset({"ref", "fbclid", "gclid"})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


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


def parse_http_url(raw: str | None) -> httpx.URL | None:
    """Strictly validate an http(s) URL using both urllib.parse.urlsplit and httpx.URL."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in s):
        return None
    try:
        split = urlsplit(s)
        _ = split.port  # raises ValueError on non-integer or out-of-range ports
        parsed = httpx.URL(s)
    except (ValueError, httpx.InvalidURL):
        return None
    if split.scheme.lower() not in ("http", "https") or parsed.scheme not in ("http", "https"):
        return None
    if not split.hostname or not parsed.host:
        return None
    return parsed


def normalize_url(url: str | None) -> str | None:
    """Canonical URL for equality comparison: normalize arXiv, strip fragment/trailing slash & tracking params."""
    if not url:
        return None
    if aid := arxiv_id_from_url(url):
        return f"https://arxiv.org/abs/{aid}"
    parsed = parse_http_url(url)
    if parsed is None:
        return None
    split = urlsplit(str(parsed))
    scheme = split.scheme.lower()
    host = (split.hostname or "").lower()
    if not host:
        return None
    port = split.port
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and not default_port:
        netloc = f"{netloc}:{port}"
    path = split.path.rstrip("/").lower()
    if host == "github.com" and path.endswith(".git"):
        path = path[:-4]
    kept_params = [
        (k, v)
        for k, v in parse_qsl(split.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_QUERY_PARAMS
    ]
    kept_params.sort()
    return urlunsplit((scheme, netloc, path, urlencode(kept_params), ""))


def _is_global_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    )


def is_safe_public_url(url: str | None, *, resolve_dns: bool = True) -> bool:
    """Reject malformed, non-http(s), local, private, loopback, or link-local URLs (SSRF guard)."""
    parsed = parse_http_url(url)
    if parsed is None:
        return False
    host = (parsed.host or "").strip("[]").rstrip(".").lower()
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return _is_global_ip(ip)
    if not resolve_dns:
        return True
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for _, _, _, _, sockaddr in infos:
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            return False
        if not _is_global_ip(resolved):
            return False
    return True


def safe_stream_get(
    client: httpx.Client,
    url: str,
    *,
    max_bytes: int,
    max_redirects: int = 5,
    prefix: bytes | None = None,
) -> bytes | None:
    """Stream-download a public http(s) URL, validating every redirect hop and capping bytes in flight."""
    resolve_dns = not isinstance(getattr(client, "_transport", None), httpx.MockTransport)
    current = url
    for _ in range(max_redirects + 1):
        if not is_safe_public_url(current, resolve_dns=resolve_dns):
            return None
        with client.stream("GET", current, follow_redirects=False) as resp:
            if resp.status_code in REDIRECT_STATUSES:
                loc = resp.headers.get("Location")
                if not loc:
                    return None
                current = urljoin(current, loc)
                continue
            if resp.status_code != 200:
                return None
            cl = resp.headers.get("Content-Length")
            if cl:
                try:
                    if int(cl) > max_bytes:
                        return None
                except ValueError:
                    pass
            buf = bytearray()
            prefix_checked = prefix is None
            for chunk in resp.iter_bytes():
                if not chunk:
                    continue
                buf.extend(chunk)
                if not prefix_checked and prefix is not None and len(buf) >= len(prefix):
                    if bytes(buf[: len(prefix)]) != prefix:
                        return None
                    prefix_checked = True
                if len(buf) > max_bytes:
                    return None
            if not prefix_checked:
                return None
            return bytes(buf)
    return None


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

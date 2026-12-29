from __future__ import annotations

import ipaddress
import math
import os
import re
import socket
import time
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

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
            resp = client.get(url, params=params)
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


_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".nip.io", ".sslip.io", ".xip.io")
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_DNS_LABEL_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$", re.I)


def parse_http_url(raw: str | None) -> str | None:
    """Validate an http(s) URL safely; returns None on malformed/IDNA-invalid input instead of raising."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in s):
        return None
    try:
        parsed = urlsplit(s)
        _ = parsed.port
        hx = httpx.URL(s)
        hx_host = hx.host
        _ = hx.port
        scheme = parsed.scheme.lower()
        parsed_host = parsed.hostname
    except Exception:  # noqa: BLE001 - IDNA/Unicode/port/URL errors must never escape
        return None
    if scheme not in ("http", "https") or not parsed_host or not hx_host:
        return None
    host = parsed_host.rstrip(".")
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not all(_DNS_LABEL_RE.fullmatch(lbl) for lbl in host.split(".")):
            return None
    return s


def _is_public_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NET:
        return False
    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_reserved
        and not addr.is_multicast
        and not addr.is_unspecified
    )


def is_safe_public_url(url: str, *, resolve_dns: bool = True) -> bool:
    """Reject non-http(s), local/internal hostnames, non-global IP literals, and private DNS targets."""
    valid = parse_http_url(url)
    if not valid:
        return False
    host = (urlsplit(valid).hostname or "").rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return _is_public_ip(ip)
    try:
        packed = socket.inet_aton(host)
    except OSError:
        packed = None
    if packed is not None:
        return _is_public_ip(ipaddress.IPv4Address(packed))
    if resolve_dns:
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
            if not _is_public_ip(resolved):
                return False
    return True


def safe_stream_get(
    client: httpx.Client,
    url: str,
    *,
    max_bytes: int,
    require_pdf_magic: bool = False,
    max_redirects: int = 5,
    on_response: Callable[[str, int], None] | None = None,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[bytes, str | None] | None:
    """Stream-download a public http(s) URL with per-hop SSRF validation and strict byte caps.

    `on_response` gets the URL and status of every hop, for callers that must tell a 404 from a
    network failure or resolve relative links against the final URL.

    `deadline` (a `clock()` value) bounds the whole download: it is checked before every hop and after
    every network read. A read or connect already blocked still runs until the client's own timeout.
    """
    current = parse_http_url(url)
    if not current:
        return None
    resolve_dns = not isinstance(getattr(client, "_transport", None), httpx.MockTransport)
    # A fixed chunk size makes httpx wait until the chunk is full, so a trickling body would never
    # reach the deadline check. An uncompressed body keeps one chunk per network read.
    headers, chunk_size = (None, 65536) if deadline is None else ({"Accept-Encoding": "identity"}, None)

    def expired() -> bool:
        return deadline is not None and clock() >= deadline

    for _ in range(max_redirects + 1):
        if not is_safe_public_url(current, resolve_dns=resolve_dns) or expired():
            return None
        try:
            with client.stream("GET", current, follow_redirects=False, headers=headers) as resp:
                if on_response:
                    on_response(current, resp.status_code)
                if resp.status_code in _REDIRECT_STATUSES:
                    loc = resp.headers.get("location")
                    if not loc:
                        return None
                    nxt = parse_http_url(urljoin(current, loc))
                    if not nxt:
                        return None
                    current = nxt
                    continue
                if resp.status_code != 200:
                    return None
                cl = resp.headers.get("content-length")
                if cl:
                    try:
                        if int(cl) > max_bytes:
                            return None
                    except ValueError:
                        pass
                buf = bytearray()
                magic_ok = not require_pdf_magic
                for chunk in resp.iter_bytes(chunk_size):
                    if expired():
                        return None
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    if not magic_ok and len(buf) >= 5:
                        if bytes(buf[:5]) != b"%PDF-":
                            return None
                        magic_ok = True
                    if len(buf) > max_bytes:
                        return None
                if require_pdf_magic and bytes(buf[:5]) != b"%PDF-":
                    return None
                return bytes(buf), resp.encoding
        except Exception:  # noqa: BLE001 - untrusted URL fetch must never crash the pipeline
            return None
    return None

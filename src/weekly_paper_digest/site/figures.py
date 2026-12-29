"""Figure previews for arXiv items, read from arXiv's HTML version (offline-safe at build time).

The site only links to the images on arXiv: many papers use a licence that does not allow
redistribution, so no image file is ever downloaded into the repository.

`state/figures.json` maps an arXiv id to {"status", "first_tried", "figures"}. A caption is a list of
["text", ...] and ["math", <TeX>] segments, so templates escape every part and nothing from the page
is ever inserted as HTML.

Status "ok" and, after the retry window, "no_html" are final answers about a paper. A failed download
says nothing about it: it is noted as "failed" or "failed_at" and tried again, after everything else.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx

from ..http import USER_AGENT, parse_http_url, safe_stream_get
from .citations import arxiv_base_id

MAX_FIGURES = 3
# arXiv's robots.txt asks for a 15 second crawl delay on the HTML pages (the API's limit is 3 seconds).
REQUEST_INTERVAL_S = 15.0
# The refresh runs between the paid LLM calls and the commit, so it must not eat the job's timeout.
# Items left over are picked up by the next run.
MAX_REFRESH_S = 20 * 60.0
PAGE_TIMEOUT_S = 60.0   # one page with its redirects and a slow body
# Shorter than the crawler's: one blocked read or connect can overrun the two limits above by this much.
PAGE_HTTP_TIMEOUT = httpx.Timeout(15.0, connect=10.0)
MAX_CONSECUTIVE_FAILURES = 5
RETRY_WINDOW = timedelta(weeks=4)   # arXiv can publish the HTML version some time after the PDF
MAX_PAGE_BYTES = 20 * 1024 * 1024
MAX_CAPTION_CHARS = 1200
# Smaller graphics are inline icons (GitHub, Hugging Face logos), not figures.
MIN_WIDTH, MIN_HEIGHT = 80, 40
# Inside a drawing (TikZ becomes inline <svg>) only a large image is the figure itself, not a decoration.
MIN_WIDTH_IN_DRAWING = 200
# Beyond this width:height (or height:width) a declared size cannot be right for a figure box.
MAX_SIZE_RATIO = 10
MAX_PLAIN_RATIO_TERM = 21   # "16 / 9" is a ratio; LaTeXML's "476/246" is a size in pixels
IMAGE_SUFFIXES = (".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp")
# arXiv's own page for a paper it could not convert.
NO_HTML_MARKER = "HTML is not available for the source"
# A converted paper has one of these; a broken conversion can lack the document block.
PAPER_PAGE_MARKERS = ("ltx_document", "ltx_page_content")

Segment = list[str]   # ["text" | "math", value]
_LINE_CONTINUATION_RE = re.compile(r"(?<!\\)%[ \t]*\n\s*")   # LaTeXML wraps long alttext with "%\n"
_ASPECT_RE = re.compile(r"aspect-ratio\s*:\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)")


def _is_arxiv_host(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host == "arxiv.org" or host.endswith(".arxiv.org")


def safe_image_url(value: Any) -> str | None:
    """Only https URLs on arXiv hosts may reach an <img>: the source page is untrusted."""
    if not isinstance(value, str) or "\\" in value:   # browsers read "\" as "/", urlsplit does not
        return None
    url = parse_http_url(value)
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.port not in (None, 443) or "@" in parts.netloc:
        return None
    return url if _is_arxiv_host(url) else None


def _dimension(value: Any) -> int | None:
    if isinstance(value, bool):   # float(True) is 1.0
        return None
    try:
        number = round(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 < number <= 20000 else None


def _image_size(attrs: dict[str, str]) -> tuple[int | None, int | None, int | None, int | None]:
    """Declared pixels (to tell icons from figures) and the width and height that reserve the box."""
    width, height = _dimension(attrs.get("width")), _dimension(attrs.get("height"))
    found = _ASPECT_RE.search(attrs.get("style", ""))
    across, down = (float(found[1]), float(found[2])) if found else (0.0, 0.0)
    if not (across and down):
        return width, height, width, height
    plain_ratio = max(across, down) <= MAX_PLAIN_RATIO_TERM and (across != down or across == 1)
    if not (width or height or plain_ratio):
        width, height = _dimension(across), _dimension(down)
    box_width = width or _dimension(height * across / down if height else 640)
    box_height = height or _dimension(box_width * down / across if box_width else None)
    return width, height, box_width, box_height


class _FigureParser(HTMLParser):
    """Collects the first graphic and the caption of each LaTeXML <figure class="ltx_figure">."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.base_href: str | None = None
        self.figures: list[dict] = []
        self._frames: list[dict | None] = []   # open <figure> tags; None marks tables and listings
        self._caption: list[Segment] | None = None
        self._drawing_depth = 0   # inside inline <svg>, whose <foreignObject> may hold the real image
        self._skip_tag: str | None = None      # subtree being ignored, e.g. the MathML inside <math>
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attr_list: list[tuple[str, str | None]]) -> None:
        if self._skip_tag:
            if tag == self._skip_tag:
                self._skip_depth += 1
            return
        attrs = {name: value or "" for name, value in attr_list}
        classes = attrs.get("class", "").split()
        if tag == "base" and self.base_href is None:
            self.base_href = attrs.get("href")
        elif tag == "svg" and self._caption is None:
            self._drawing_depth += 1
        elif tag == "figure":
            self._end_caption()   # an unclosed <figcaption> must not swallow this figure
            inside = any(f is not None for f in self._frames)
            wanted = (inside or "ltx_figure" in classes) and "ltx_table" not in classes
            self._frames.append({"image": None, "caption": [], "children": []} if wanted else None)
        elif not any(f is not None for f in self._frames):
            return
        elif tag == "figcaption":
            self._caption = []
        elif tag == "math":
            if self._caption is not None:
                tex = _LINE_CONTINUATION_RE.sub("", attrs.get("alttext", "")).strip()
                if tex:
                    self._caption.append(["math", tex])
            self._skip(tag)
        elif tag == "svg" or (self._caption is not None and "ltx_note" in classes):   # svg: in a caption
            self._skip(tag)
        elif tag == "br" and self._caption is not None:
            self._caption.append(["text", " "])
        elif tag == "img" and self._caption is None:
            self._add_image(attrs.get("src", ""), attrs)
        elif tag == "object" and self._caption is None:
            data, kind = attrs.get("data", ""), attrs.get("type", "").strip().lower()
            # Anything else (a PDF, a video) keeps its fallback <img> available.
            if kind.startswith("image/") or (not kind and data.strip().lower().endswith(IMAGE_SUFFIXES)):
                self._add_image(data, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        # "<math/>" and friends open and close at once.
        if tag == self._skip_tag or tag in ("svg", "figure", "figcaption"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._skip_tag:
            if tag == self._skip_tag:
                self._skip_depth -= 1
                if not self._skip_depth:
                    self._skip_tag = None
            return
        if tag == "svg" and self._drawing_depth:
            self._drawing_depth -= 1
        elif tag == "figcaption":
            self._end_caption()
        elif tag == "figure" and self._frames:
            self._end_caption()
            self._close_figure()

    def handle_data(self, data: str) -> None:
        if self._caption is not None and not self._skip_tag:
            self._caption.append(["text", data])

    def _skip(self, tag: str) -> None:
        self._skip_tag, self._skip_depth = tag, 1

    def _end_caption(self) -> None:
        if self._caption is None:
            return
        frame = self._frames[-1] if self._frames else None
        if frame is not None and not frame["caption"]:
            frame["caption"] = self._caption
        self._caption = None

    def _add_image(self, src: str, attrs: dict[str, str]) -> None:
        frame = self._frames[-1]
        if frame is None or frame["image"] or not src.strip():
            return
        width, height, box_width, box_height = _image_size(attrs)
        if width and height and min(width, height) < 5 and max(width, height) >= MIN_WIDTH:
            # arXiv's converter sometimes declares e.g. 1x189 for a full figure
            width = height = box_width = box_height = None
        if (width and width < MIN_WIDTH) or (height and height < MIN_HEIGHT):
            return
        if self._drawing_depth and (width or 0) < MIN_WIDTH_IN_DRAWING:
            return
        frame["image"] = {"src": src.strip(), "width": box_width, "height": box_height}

    def _close_figure(self) -> None:
        frame = self._frames.pop()
        if frame is None:
            return
        children = frame["children"]
        image = frame["image"] or next((c["image"] for c in children), None)
        if frame["caption"] and image:
            found = [{"image": image, "caption": frame["caption"]}]
        else:   # a wrapper without its own caption holds separately numbered figures side by side
            found = [c for c in children if c["caption"]]
            if not found and image:
                found = [{"image": image, "caption": []}]
        parent = next((f for f in reversed(self._frames) if f is not None), None)
        (parent["children"] if parent else self.figures).extend(found)


def _clean_caption(segments: list[Segment]) -> list[Segment]:
    """Merge neighbouring text, collapse whitespace and cap the length without cutting a formula."""
    merged: list[Segment] = []
    for kind, value in segments:
        if kind == "text" and merged and merged[-1][0] == "text":
            merged[-1][1] += value
        else:
            merged.append([kind, value])
    out: list[Segment] = []
    room = MAX_CAPTION_CHARS
    for kind, value in merged:
        if kind == "text":
            value = re.sub(r"\s+", " ", value)
        if len(value) > room:
            if kind == "text":
                out.append([kind, value[:room].rsplit(" ", 1)[0] + "…"])
            else:
                out.append(["text", "…"])
            break
        room -= len(value)
        out.append([kind, value])
    if out and out[0][0] == "text":
        out[0][1] = out[0][1].lstrip()
    if out and out[-1][0] == "text":
        out[-1][1] = out[-1][1].rstrip()
    return [segment for segment in out if segment[1]]


def parse_figures(html: str, page_url: str) -> list[dict]:
    """First MAX_FIGURES figures of an arXiv HTML page as {"url", "width", "height", "caption"}."""
    parser = _FigureParser()
    parser.feed(html)
    parser.close()
    figures: list[dict] = []
    seen: set[str] = set()
    for figure in parser.figures:
        image = figure["image"]
        try:
            base = urljoin(page_url, parser.base_href or "")
            absolute = urljoin(base, image["src"])
        except ValueError:   # e.g. an unbalanced "[" in the host part
            continue
        url = safe_image_url(quote(absolute, safe=":/?#[]@!$&'()*+,;=%-._~\\"))
        if not url or url in seen:
            continue
        seen.add(url)
        figures.append({
            "url": url,
            "width": image["width"],
            "height": image["height"],
            "caption": _clean_caption(figure["caption"]),
        })
    # A banner or logo without a caption must not push a captioned figure off the list.
    captioned = [figure for figure in figures if figure["caption"]]
    return (captioned or figures)[:MAX_FIGURES]


def _read_cache(cache_path: Path) -> dict[str, dict] | None:
    """{} when there is no cache yet, None when a file exists but cannot be read."""
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_figure_cache(cache_path: Path) -> dict[str, dict]:
    cache = _read_cache(cache_path)
    if cache is None:
        print(f"warning: {cache_path} is unreadable, building without figures")
        return {}
    return cache


def save_figure_cache(cache_path: Path, cache: dict[str, dict]) -> None:
    """Write to a temporary file first, so an interrupted run never leaves half a cache behind."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    partial = cache_path.with_name(cache_path.name + ".tmp")
    partial.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(partial, cache_path)


def figures_for(cache: dict[str, dict], item_id: str) -> list[dict]:
    """Cached figures of one item, checked again because templates trust what this returns.

    "page" is the arXiv paper the image comes from: an item's own link may point to another site.
    """
    arxiv_id = arxiv_base_id(item_id)
    entry = cache.get(arxiv_id or "")
    rows = entry.get("figures") if isinstance(entry, dict) else None
    out: list[dict] = []
    for row in rows if isinstance(rows, list) else []:
        url = safe_image_url(row.get("url")) if isinstance(row, dict) else None
        if not url:
            continue
        raw = row.get("caption")
        caption = [
            [s[0], s[1]] for s in (raw if isinstance(raw, list) else [])
            if isinstance(s, list) and len(s) == 2 and s[0] in ("text", "math") and isinstance(s[1], str)
        ]
        width, height = _dimension(row.get("width")), _dimension(row.get("height"))
        if width and height and max(width, height) > MAX_SIZE_RATIO * min(width, height):
            width = height = None
        out.append({
            "url": url,
            "page": f"https://arxiv.org/abs/{arxiv_id}",
            "width": width,
            "height": height,
            "caption": caption if any(value.strip() for _, value in caption) else [],
        })
    return out[:MAX_FIGURES]


def _is_due(entry: Any, now: datetime) -> bool:
    if not isinstance(entry, dict) or entry.get("status") == "failed":
        return True
    if entry.get("status") != "no_html":
        return False
    try:
        return now - datetime.fromisoformat(entry["first_tried"]) < RETRY_WINDOW
    except (KeyError, TypeError, ValueError):
        return True


def _queue_order(entry: Any) -> tuple[int, str]:
    """Never tried, then "no_html" retries, then past failures with the longest-waiting first."""
    if not isinstance(entry, dict):
        return 0, ""
    if entry.get("status") != "failed" and "failed_at" not in entry:
        return 1, ""
    return 2, str(entry.get("failed_at", ""))


def _fetch_one(
    client: httpx.Client, arxiv_id: str, deadline: float, clock: Callable[[], float]
) -> tuple[str, list[dict]] | str:
    """("ok" | "no_html", figures), or the reason of a failure that says nothing about the paper."""
    hops: list[tuple[str, int]] = []
    result = safe_stream_get(
        client, f"https://arxiv.org/html/{arxiv_id}", max_bytes=MAX_PAGE_BYTES,
        on_response=lambda url, status: hops.append((url, status)), deadline=deadline, clock=clock,
    )
    if not hops:
        return "no response"
    final_url, status = hops[-1]
    if not _is_arxiv_host(final_url):
        return "redirected away from arXiv"
    if urlsplit(final_url).path.startswith("/abs/") or status == 404:
        return "no_html", []
    if result is None:
        return f"HTTP {status}, no complete page"
    body, encoding = result
    html = body.decode(encoding or "utf-8", errors="replace")
    if any(marker in html for marker in PAPER_PAGE_MARKERS):
        # A cut-off body can arrive without any transport error; real pages end with </body></html>.
        if "</html>" not in html[-1024:].lower():
            return "the page is cut off"
        return "ok", parse_figures(html, final_url)
    if NO_HTML_MARKER in html:
        return "no_html", []
    return f"HTTP {status}, but not a paper page"   # maintenance, bot check, ...


def refresh_figure_cache(
    item_ids: list[str],
    cache_path: Path,
    *,
    client: httpx.Client | None = None,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, dict]:
    """Fetch figures for items that are not cached yet, one request at a time, saving after each.

    Never raises for a network or page problem, and a failed fetch keeps the figures and status an
    entry already has.
    """
    cache = _read_cache(cache_path)
    if cache is None:
        print(f"warning: {cache_path} is unreadable; not refreshing, so it is not overwritten")
        return {}
    now = now or datetime.now(timezone.utc)
    ids = dict.fromkeys(filter(None, map(arxiv_base_id, item_ids)))   # unique, newest first
    due = [i for i in ids if _is_due(cache.get(i), now)]
    due.sort(key=lambda i: _queue_order(cache.get(i)))   # papers that keep failing cannot starve others
    owns_client = client is None
    client = client or httpx.Client(timeout=PAGE_HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT})
    deadline = clock() + MAX_REFRESH_S
    failures = done = 0
    try:
        for position, arxiv_id in enumerate(due):
            wait = REQUEST_INTERVAL_S if position else 0.0
            if clock() + wait >= deadline:
                break
            if wait:
                sleep(wait)
            try:
                outcome = _fetch_one(client, arxiv_id, min(clock() + PAGE_TIMEOUT_S, deadline), clock)
            except Exception as error:  # noqa: BLE001 - a broken page must not fail the site build
                outcome = f"{type(error).__name__}: {error}"
            previous = cache.get(arxiv_id)
            previous = previous if isinstance(previous, dict) else None
            if isinstance(outcome, str):
                if clock() >= deadline:   # cut short by the refresh budget, not by the paper
                    break
                print(f"figures {arxiv_id}: failed ({outcome}), will try again", flush=True)
                failed_at = now.isoformat(timespec="seconds")
                cache[arxiv_id] = {**(previous or {"status": "failed", "figures": []}), "failed_at": failed_at}
                save_figure_cache(cache_path, cache)
                failures += 1
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    print(f"figures: {failures} failures in a row, stopping this refresh", flush=True)
                    break
                continue
            failures = 0
            done += 1
            status, figures = outcome
            first_tried = previous.get("first_tried") if previous else None
            cache[arxiv_id] = {
                "status": status,
                "first_tried": first_tried or now.isoformat(timespec="seconds"),
                "figures": figures,
            }
            save_figure_cache(cache_path, cache)
            print(f"figures {arxiv_id}: {status}, {len(figures)} ({position + 1}/{len(due)})", flush=True)
    finally:
        if owns_client:
            client.close()
    save_figure_cache(cache_path, cache)   # the workflow runs `git add` on this path, so it must exist
    print(f"figures: fetched {done}, {len(due) - done} still pending", flush=True)
    return cache

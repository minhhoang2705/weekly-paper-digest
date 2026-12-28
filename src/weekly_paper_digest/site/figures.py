"""Figure previews for arXiv items, read from arXiv's HTML version (offline-safe at build time).

The site only links to the images on arXiv: many papers use a licence that does not allow
redistribution, so no image file is ever downloaded into the repository.

`state/figures.json` maps an arXiv id to {"status", "first_tried", "figures"}. A caption is a list of
["text", ...] and ["math", <TeX>] segments, so templates escape every part and nothing from the page
is ever inserted as HTML.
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

from ..http import make_client, parse_http_url, safe_stream_get
from .citations import arxiv_base_id

MAX_FIGURES = 3
# arXiv's robots.txt asks for a 15 second crawl delay on the HTML pages (the API's limit is 3 seconds).
REQUEST_INTERVAL_S = 15.0
# The refresh runs between the paid LLM calls and the commit, so it must not eat the job's timeout.
# Items left over are picked up by the next run.
MAX_REFRESH_S = 20 * 60.0
MAX_CONSECUTIVE_FAILURES = 5
RETRY_WINDOW = timedelta(weeks=4)   # arXiv can publish the HTML version some time after the PDF
MAX_PAGE_BYTES = 20 * 1024 * 1024
MAX_CAPTION_CHARS = 1200
# Smaller graphics are inline icons (GitHub, Hugging Face logos), not figures.
MIN_WIDTH, MIN_HEIGHT = 80, 40
# Inside a drawing (TikZ becomes inline <svg>) only a large image is the figure itself, not a decoration.
MIN_WIDTH_IN_DRAWING = 200

Segment = list[str]   # ["text" | "math", value]
_LINE_CONTINUATION_RE = re.compile(r"(?<!\\)%[ \t]*\n\s*")   # LaTeXML wraps long alttext with "%\n"
_ASPECT_RE = re.compile(r"aspect-ratio\s*:\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)")


def safe_image_url(value: Any) -> str | None:
    """Only https URLs on arXiv hosts may reach an <img>: the source page is untrusted."""
    if not isinstance(value, str) or "\\" in value:   # browsers read "\" as "/", urlsplit does not
        return None
    url = parse_http_url(value)
    if not url:
        return None
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.port not in (None, 443) or "@" in parts.netloc:
        return None
    if host != "arxiv.org" and not host.endswith(".arxiv.org"):
        return None
    return url


def _dimension(value: Any) -> int | None:
    try:
        number = round(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 < number <= 20000 else None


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
            inside = any(f is not None for f in self._frames)
            wanted = inside or "ltx_figure" in classes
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
        elif tag in ("img", "object") and self._caption is None:
            self._add_image(attrs.get("src" if tag == "img" else "data", ""), attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag == self._skip_tag or tag == "svg":   # "<math/>" opens and closes at once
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
        elif tag == "figcaption" and self._caption is not None:
            frame = self._frames[-1] if self._frames else None
            if frame is not None and not frame["caption"]:
                frame["caption"] = self._caption
            self._caption = None
        elif tag == "figure" and self._frames:
            self._close_figure()

    def handle_data(self, data: str) -> None:
        if self._caption is not None and not self._skip_tag:
            self._caption.append(["text", data])

    def _skip(self, tag: str) -> None:
        self._skip_tag, self._skip_depth = tag, 1

    def _add_image(self, src: str, attrs: dict[str, str]) -> None:
        frame = self._frames[-1]
        if frame is None or frame["image"] or not src.strip():
            return
        width, height = _dimension(attrs.get("width")), _dimension(attrs.get("height"))
        if not (width and height):
            ratio = _ASPECT_RE.search(attrs.get("style", ""))
            width, height = (_dimension(ratio[1]), _dimension(ratio[2])) if ratio else (None, None)
        if width and height:
            if min(width, height) < 5 and max(width, height) >= MIN_WIDTH:
                width = height = None   # arXiv's converter sometimes declares e.g. 1x189 for a full figure
            elif width < MIN_WIDTH or height < MIN_HEIGHT:
                return
        if self._drawing_depth and (width or 0) < MIN_WIDTH_IN_DRAWING:
            return
        frame["image"] = {"src": src.strip(), "width": width, "height": height}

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
        if len(figures) == MAX_FIGURES:
            break
    return figures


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
        caption = row.get("caption")
        out.append({
            "url": url,
            "page": f"https://arxiv.org/abs/{arxiv_id}",
            "width": _dimension(row.get("width")),
            "height": _dimension(row.get("height")),
            "caption": [
                [s[0], s[1]] for s in (caption if isinstance(caption, list) else [])
                if isinstance(s, list) and len(s) == 2 and s[0] in ("text", "math") and isinstance(s[1], str)
            ],
        })
    return out[:MAX_FIGURES]


def _is_due(entry: Any, now: datetime) -> bool:
    if not isinstance(entry, dict):
        return True
    if entry.get("status") != "no_html":
        return False
    try:
        return now - datetime.fromisoformat(entry["first_tried"]) < RETRY_WINDOW
    except (KeyError, TypeError, ValueError):
        return True


def _fetch_one(client: httpx.Client, arxiv_id: str) -> tuple[str, list[dict]] | str:
    """("ok" | "no_html", figures), or the reason of a failure that says nothing about the paper."""
    hops: list[tuple[str, int]] = []
    result = safe_stream_get(
        client, f"https://arxiv.org/html/{arxiv_id}", max_bytes=MAX_PAGE_BYTES,
        on_response=lambda url, status: hops.append((url, status)),
    )
    if result is None:
        if hops and hops[-1][1] == 404:
            return "no_html", []
        return f"HTTP {hops[-1][1]}" if hops else "no response"
    body, encoding = result
    final_url = hops[-1][0]
    html = body.decode(encoding or "utf-8", errors="replace")
    # A redirect to the abstract page, or a 200 page that is not a converted paper.
    if not urlsplit(final_url).path.startswith("/html/") or "ltx_document" not in html:
        return "no_html", []
    return "ok", parse_figures(html, final_url)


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

    Never raises for a network or page problem, and a failed fetch leaves the cache entry as it was.
    """
    cache = _read_cache(cache_path)
    if cache is None:
        print(f"warning: {cache_path} is unreadable; not refreshing, so it is not overwritten")
        return {}
    now = now or datetime.now(timezone.utc)
    ids = dict.fromkeys(filter(None, map(arxiv_base_id, item_ids)))   # unique, newest first
    due = [i for i in ids if _is_due(cache.get(i), now)]
    due.sort(key=lambda i: i in cache)   # never tried before retries
    owns_client = client is None
    client = client or make_client()
    deadline = clock() + MAX_REFRESH_S
    failures = done = 0
    try:
        for position, arxiv_id in enumerate(due):
            if clock() >= deadline:
                break
            if position:
                sleep(REQUEST_INTERVAL_S)
            try:
                outcome = _fetch_one(client, arxiv_id)
            except Exception as error:  # noqa: BLE001 - a broken page must not fail the site build
                outcome = f"{type(error).__name__}: {error}"
            if isinstance(outcome, str):
                print(f"figures {arxiv_id}: failed ({outcome}), will try again", flush=True)
                failures += 1
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    print(f"figures: {failures} failures in a row, stopping this refresh", flush=True)
                    break
                continue
            failures = 0
            done += 1
            status, figures = outcome
            previous = cache.get(arxiv_id)
            first_tried = previous.get("first_tried") if isinstance(previous, dict) else None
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

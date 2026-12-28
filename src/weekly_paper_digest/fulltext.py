from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import quote, urlsplit

import httpx
import trafilatura
from markdown_it import MarkdownIt

from .http import github_headers, parse_http_url, safe_stream_get
from .models import Item, title_key

log = logging.getLogger(__name__)

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_HTML_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 250_000

_MD = MarkdownIt("commonmark").enable("table")

_ARXIV_PATH_RE = re.compile(r"^/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?/?$", re.I)
_HF_PAPER_PATH_RE = re.compile(r"^/papers/(\d{4}\.\d{4,5})(?:v\d+)?/?$", re.I)
_BARE_ARXIV_RE = re.compile(
    r"https?://(?:www\.)?(?:arxiv\.org/(?:abs|pdf|html)|(?:huggingface\.co|hf\.co)/papers)/(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?",
    re.I,
)
_GITHUB_REPO_RE = re.compile(r"^/([\w.-]+)/([\w.-]+)(?:/|$)")

_EXCLUDED_HOSTS = frozenset({
    "discord.gg",
    "discord.com",
    "x.com",
    "twitter.com",
    "t.me",
    "youtube.com",
    "youtu.be",
    "bilibili.com",
    "pypi.org",
    "shields.io",
    "img.shields.io",
    "colab.research.google.com",
    "kaggle.com",
})
_EXCLUDED_CLAUSE = (
    r"(?:acknowledg\w*|references?|citations?|bibtex|related\s+works?|"
    r"baselines?(?:\s+(?:models?|systems?|methods?))?|credits?|special\s+thanks|thanks|licenses?)"
)
_EXCLUDED_SECTION_RE = re.compile(
    rf"^{_EXCLUDED_CLAUSE}(?:\s+(?:and\s+)?{_EXCLUDED_CLAUSE})*$",
    re.I,
)
_DERIVATIVE_RE = re.compile(
    r"\b(?:built\s+(?:on|upon)|based\s+on|adapted\s+from|inspired\s+by|forked\s+from|"
    r"borrowed\s+from|follows?\s+(?:the\s+)?(?:design|architecture|method|approach|setup)\s+of|"
    r"fine[\s-]?tun\w*\s+(?:of|from|on)|trained\s+(?:on|with)|evaluated\s+(?:on|with)|"
    r"compared\s+(?:to|with)|credit\s+to|thanks\s+to)\b",
    re.I,
)
_P1_LABEL_RE = re.compile(
    r"^(?:(?:our|read\s+the|view\s+the|official|full)\s+)?"
    r"(?:technical\s+report|tech\s+report|arxiv(?:\s+(?:paper|preprint|report))?|"
    r"paper|preprint|whitepaper|report)$",
    re.I,
)
_P1_OWN_LABEL_RE = re.compile(
    r"^(.+?)\s+(?:technical\s+report|tech\s+report|arxiv(?:\s+(?:paper|preprint|report))?|"
    r"paper|preprint|whitepaper|report)$",
    re.I,
)
_P1_PREFIX_RE = re.compile(
    r"(?:technical\s+report|tech\s+report|paper|arxiv|report)\s*[:\-–—]\s*$",
    re.I,
)
_P3_LABEL_RE = re.compile(
    r"^(?:(?:our|read\s+the|official)\s+)?"
    r"(?:technical\s+report|tech\s+report|research\s+blog|release\s+blog|blog\s+post|"
    r"blog|project\s+page|announcement|write[\s-]?up)$",
    re.I,
)
_P3_PREFIX_RE = re.compile(
    r"(?:technical\s+report|tech\s+report|blog(?:\s+post)?|project\s+page)\s*[:\-–—]\s*$",
    re.I,
)
_GENERIC_ROOT_SEGMENTS = frozenset({
    "blog", "blogs", "news", "research", "posts", "articles", "publications", "papers", "index.html",
})
_GENERIC_TABLE_LABELS = frozenset({
    "paper", "report", "technical report", "tech report", "arxiv", "link", "links",
    "resource", "resources", "model", "models", "demo", "blog", "code", "project",
    "homepage", "official", "release", "type", "item", "name", "url", "weights",
})
_NON_WRITEUP_NAV_LABELS = frozenset({
    "demo", "weights", "code", "github", "license", "discord", "twitter", "x", "youtube", "home",
})


@dataclass
class FullText:
    label: str                # human-readable origin shown in the digest
    pdf: bytes | None = None
    text: str | None = None
    release_only: bool = False  # no report to judge a release by: only its own notes may be scored


def normalize_arxiv_url(url: str | None) -> str | None:
    """Return canonical https://arxiv.org/abs/<id> for arXiv or HF Papers URLs, else None."""
    valid = parse_http_url(url)
    if not valid:
        return None
    u = urlsplit(valid)
    host = (u.hostname or "").lower().removeprefix("www.")
    if host == "arxiv.org":
        m = _ARXIV_PATH_RE.match(u.path)
        return f"https://arxiv.org/abs/{m.group(1)}" if m else None
    if host in ("huggingface.co", "hf.co"):
        m = _HF_PAPER_PATH_RE.match(u.path)
        return f"https://arxiv.org/abs/{m.group(1)}" if m else None
    return None


def _strip_frontmatter(markdown: str) -> str:
    if markdown.startswith("---\n") or markdown.startswith("---\r\n"):
        end = markdown.find("\n---", 3)
        if end != -1:
            after = end + 4
            if after < len(markdown) and markdown[after] == "\r":
                after += 1
            if after == len(markdown) or markdown[after] == "\n":
                return markdown[after + 1 :] if after < len(markdown) else ""
    return markdown


def _clean_heading(text: str) -> str:
    cleaned = re.sub(r"^[\s\d.#*_:()\-–—]+|[^\w\s]+", " ", text).strip().lower()
    return " ".join(cleaned.split())


def _clean_label(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s-]+", " ", text).split()).lower()


def _matches_own(text: str, own_key: str) -> bool:
    if not own_key:
        return False
    tk = title_key(text)
    if not tk:
        return False
    return tk == own_key or (len(tk) >= 4 and (own_key.startswith(tk) or tk.startswith(own_key)))


def _norm_compare_url(url: str | None) -> str | None:
    valid = parse_http_url(url)
    if not valid:
        return None
    u = urlsplit(valid)
    return f"{u.scheme.lower()}://{(u.hostname or '').lower()}{u.path.rstrip('/')}"


def is_excluded_url(href: str, own_url: str | None) -> bool:
    """Links that are never a report: the document itself, social and badge hosts, demos, datasets, issue pages."""
    own_norm = _norm_compare_url(own_url)
    if own_norm and _norm_compare_url(href) == own_norm:
        return True
    u = urlsplit(href)
    host = (u.hostname or "").lower().removeprefix("www.")
    path_l = u.path.lower()
    if host in _EXCLUDED_HOSTS:
        return True
    if host == "huggingface.co" and (path_l.startswith("/spaces/") or path_l.startswith("/datasets/")):
        return True
    if host == "github.com":
        parts = [p for p in path_l.split("/") if p]
        if len(parts) >= 3 and parts[2] in ("issues", "pulls", "actions", "releases"):
            return True
        if len(parts) >= 3 and parts[2] == "blob" and not path_l.endswith(".pdf"):
            return True
    return False


def _sentence_around(prefix: str, label: str, suffix: str) -> tuple[str, str]:
    line_pre = prefix.rsplit("\n", 1)[-1]
    sent_pre = re.split(r"[.!?]\s+", line_pre)[-1][-120:]
    line_suf = suffix.split("\n", 1)[0]
    sent_suf = re.split(r"[.!?](?:\s|$)", line_suf)[0][:120]
    return sent_pre, f"{sent_pre} {label} {sent_suf}"


def _is_bold_only_paragraph(inline_tok) -> str | None:
    children = inline_tok.children or []
    if not children:
        return None
    strong_depth = 0
    saw_strong = False
    parts: list[str] = []
    for ch in children:
        if ch.type == "link_open":
            return None
        if ch.type == "strong_open":
            strong_depth += 1
            saw_strong = True
        elif ch.type == "strong_close":
            strong_depth = max(0, strong_depth - 1)
        elif ch.type in ("text", "code_inline"):
            if strong_depth > 0:
                parts.append(ch.content)
            elif ch.content.strip():
                return None
    return "".join(parts).strip() if saw_strong and parts else None


class _HtmlLinkScanner(HTMLParser):
    """Linear-time extractor for links, headings, and table depth inside raw HTML blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.events: list[tuple] = []
        self._skip_depth = 0
        self._in_a = False
        self._a_href = ""
        self._a_label: list[str] = []
        self._a_badge = False
        self._a_prefix = ""
        self._in_h = 0
        self._h_text: list[str] = []
        self._text_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in ("code", "pre", "script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "table":
            self.events.append(("table_open",))
        elif t == "tr":
            self.events.append(("tr_open",))
        elif t in ("td", "th"):
            self.events.append(("cell_open",))
        elif len(t) == 2 and t[0] == "h" and t[1] in "123456":
            self._in_h = int(t[1])
            self._h_text = []
        elif t == "a":
            self._in_a = True
            self._a_href = attr_map.get("href", "").strip()
            self._a_label = []
            self._a_badge = False
            self._a_prefix = "".join(self._text_buf)[-200:]
        elif t == "img" and self._in_a:
            alt = attr_map.get("alt", "").strip()
            src = attr_map.get("src", "").strip().lower()
            if alt:
                self._a_label.append(alt)
            if "shields.io" in src and any(w in src for w in ("arxiv", "paper", "report", "tech")):
                self._a_badge = True
        elif t in ("br", "p", "div", "li"):
            self._text_buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("code", "pre", "script", "style"):
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t == "table":
            self.events.append(("table_close",))
        elif t in ("td", "th"):
            self.events.append(("cell_close", "".join(self._text_buf).strip()))
            self._text_buf = []
        elif len(t) == 2 and t[0] == "h" and t[1] in "123456" and self._in_h:
            self.events.append(("heading", self._in_h, "".join(self._h_text)))
            self._in_h = 0
            self._h_text = []
            self._text_buf = []
        elif t == "a" and self._in_a:
            label = " ".join(self._a_label).strip()
            self.events.append(("link", self._a_href, label, self._a_prefix, self._a_badge))
            self._text_buf.append(label)
            self._in_a = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_h:
            self._h_text.append(data)
        if self._in_a:
            self._a_label.append(data)
        else:
            self._text_buf.append(data)


def extract_report_link(
    markdown: str | None,
    *,
    own_url: str | None = None,
    own_title: str | None = None,
) -> str | None:
    """Extract a model/repo's own Technical Report / paper / write-up URL in O(N) time using MarkdownIt."""
    return next(iter(report_links(markdown, own_url=own_url, own_title=own_title)), None)


def report_links(
    markdown: str | None,
    *,
    own_url: str | None = None,
    own_title: str | None = None,
    unlabelled_blogs: bool = True,
) -> list[str]:
    """Every URL that could be the document's report, best first.

    With `unlabelled_blogs=False` a blog counts only when the text calls it a report or blog, not
    merely because a blog-like URL stands near the top.
    """
    if not markdown:
        return []
    body = _strip_frontmatter(markdown)
    tokens = _MD.parse(body)

    own_slug = own_title.split("/")[-1] if own_title else ""
    own_key = title_key(own_slug)

    seen_section_heading = False
    excluded_section = False
    excluded_level = 0
    table_depth = 0
    in_tbody = False
    table_body_rows = 0
    row_plain_cells: list[str] = []
    cur_cell_plain: list[str] = []

    p1: list[str] = []
    p2_ids: dict[str, str] = {}
    bare_intro_ids: set[str] = set()
    p3: list[str] = []

    def cell_has_foreign_name() -> bool:
        if table_depth <= 0:
            return False
        if seen_section_heading:
            return True
        for prev in row_plain_cells:
            c = _clean_label(prev)
            if not c or c in _GENERIC_TABLE_LABELS or _matches_own(c, own_key):
                continue
            if any(ch.isalnum() for ch in c):
                return True
        return False

    def consider_link(href_raw: str, label: str, prefix: str, suffix: str, is_badge: bool) -> None:
        if excluded_section or cell_has_foreign_name():
            return
        href = parse_http_url(href_raw)
        if not href or is_excluded_url(href, own_url):
            return
        sent_pre, _ = _sentence_around(prefix, label, suffix)
        if _DERIVATIVE_RE.search(sent_pre):
            return

        arxiv_abs = normalize_arxiv_url(href)
        u = urlsplit(href)
        host = (u.hostname or "").lower().removeprefix("www.")
        is_pdf = u.path.lower().endswith(".pdf")
        clabel = _clean_label(label)

        # Priority 1: explicitly labeled arXiv or PDF technical report / paper
        if arxiv_abs is not None or is_pdf:
            target = arxiv_abs or href
            own_pref_match = False
            if own_key and (m := _P1_OWN_LABEL_RE.fullmatch(clabel)):
                own_pref_match = _matches_own(m.group(1), own_key)
            if (
                _P1_LABEL_RE.fullmatch(clabel)
                or own_pref_match
                or bool(_P1_PREFIX_RE.search(sent_pre))
                or is_badge
            ):
                p1.append(target)
                return

        # Priority 2: unambiguous arXiv link in the top intro block (before first h2/h3)
        if arxiv_abs is not None and not seen_section_heading and not (table_depth > 0 and table_body_rows > 1):
            aid = arxiv_abs.rsplit("/", 1)[-1]
            foreign_paper_label = bool(
                re.fullmatch(r".+?\s+(?:paper|report|preprint)", clabel)
                and not _P1_LABEL_RE.fullmatch(clabel)
                and not (own_key and _matches_own(clabel.rsplit(" ", 1)[0], own_key))
            )
            if not foreign_paper_label:
                words = clabel.split()
                is_id_or_url = not clabel or aid in label or "arxiv" in clabel
                is_title_like = (own_key and _matches_own(clabel, own_key)) or len(words) >= 3
                if is_id_or_url or is_title_like:
                    p2_ids[aid] = arxiv_abs
                    return

        # Priority 3: explicitly labeled blog / project page / write-up with a specific slug
        if host in ("github.com", "arxiv.org"):
            return
        segments = [seg for seg in u.path.split("/") if seg]
        if not segments:
            return
        if len(segments) == 1 and segments[0].lower() in _GENERIC_ROOT_SEGMENTS:
            return
        if host == "huggingface.co" and segments[0].lower() != "blog":
            return
        is_research_blog_path = len(segments) >= 2 and any(
            s.lower() in ("research", "blog", "blogs", "posts") for s in segments[:-1]
        )
        if (
            _P3_LABEL_RE.fullmatch(clabel)
            or bool(_P3_PREFIX_RE.search(sent_pre))
            or (
                unlabelled_blogs
                and not seen_section_heading
                and is_research_blog_path
                and bool(clabel)
                and clabel not in _NON_WRITEUP_NAV_LABELS
            )
        ):
            p3.append(href)

    def handle_heading(level: int, text: str) -> None:
        nonlocal seen_section_heading, excluded_section, excluded_level
        ch = _clean_heading(text)
        if _EXCLUDED_SECTION_RE.fullmatch(ch):
            excluded_section = True
            excluded_level = level
        elif excluded_section and (excluded_level == 1 or level <= excluded_level):
            excluded_section = False
            excluded_level = 0
        if level >= 2 or excluded_section:
            seen_section_heading = True

    def scan_html(raw_html: str) -> None:
        nonlocal table_depth, row_plain_cells, cur_cell_plain
        scanner = _HtmlLinkScanner()
        scanner.feed(raw_html)
        scanner.close()
        for ev in scanner.events:
            kind = ev[0]
            if kind == "table_open":
                table_depth += 1
            elif kind == "table_close":
                table_depth = max(0, table_depth - 1)
            elif kind == "tr_open":
                row_plain_cells = []
            elif kind == "cell_open":
                cur_cell_plain = []
            elif kind == "cell_close":
                row_plain_cells.append(ev[1])
            elif kind == "heading":
                handle_heading(ev[1], ev[2])
            elif kind == "link":
                _, href_raw, label, prefix, is_badge = ev
                consider_link(href_raw, label, prefix, "", is_badge)

    def _parse_single_tag(raw_tag: str) -> tuple[str, dict[str, str], bool]:
        """Parse one HTML tag snippet into (tag_name, attrs, is_endtag)."""
        found: list[tuple[str, dict[str, str], bool]] = []

        class _OneTag(HTMLParser):
            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                found.append((tag.lower(), {k.lower(): (v or "") for k, v in attrs}, False))

            def handle_endtag(self, tag: str) -> None:
                found.append((tag.lower(), {}, True))

        p = _OneTag(convert_charrefs=True)
        p.feed(raw_tag)
        p.close()
        return found[0] if found else ("", {}, False)

    def scan_inline(inline_tok) -> None:
        children = inline_tok.children or []
        plain_so_far: list[str] = []
        html_a_href: str | None = None
        html_a_prefix = ""
        html_a_labels: list[str] = []
        html_a_badge = False
        idx = 0
        n = len(children)
        while idx < n:
            ch = children[idx]
            if html_a_href is not None:
                if ch.type in ("text", "code_inline"):
                    html_a_labels.append(ch.content)
                elif ch.type == "image":
                    alt = ch.content or ""
                    if not alt and ch.children:
                        alt = "".join(c.content for c in ch.children if c.type in ("text", "code_inline"))
                    if alt:
                        html_a_labels.append(alt)
                    src = dict(ch.attrs or []).get("src", "").lower()
                    if "shields.io" in src and any(w in src for w in ("arxiv", "paper", "report", "tech")):
                        html_a_badge = True
                elif ch.type == "html_inline":
                    tag_name, attrs, is_end = _parse_single_tag(ch.content)
                    if tag_name == "a" and is_end:
                        label = " ".join(html_a_labels).strip()
                        consider_link(html_a_href, label, html_a_prefix, "", html_a_badge)
                        plain_so_far.append(label)
                        html_a_href = None
                        html_a_labels = []
                        html_a_badge = False
                    elif tag_name == "img" and not is_end:
                        if alt := attrs.get("alt", "").strip():
                            html_a_labels.append(alt)
                        src = attrs.get("src", "").lower()
                        if "shields.io" in src and any(w in src for w in ("arxiv", "paper", "report", "tech")):
                            html_a_badge = True
                idx += 1
                continue
            if ch.type == "link_open":
                href_raw = dict(ch.attrs or []).get("href", "").strip()
                prefix = "".join(plain_so_far)
                label_parts: list[str] = []
                is_badge = False
                idx += 1
                while idx < n and children[idx].type != "link_close":
                    inner = children[idx]
                    if inner.type in ("text", "code_inline"):
                        label_parts.append(inner.content)
                    elif inner.type == "image":
                        alt = inner.content or ""
                        if not alt and inner.children:
                            alt = "".join(c.content for c in inner.children if c.type in ("text", "code_inline"))
                        if alt:
                            label_parts.append(alt)
                        src = dict(inner.attrs or []).get("src", "").lower()
                        if "shields.io" in src and any(w in src for w in ("arxiv", "paper", "report", "tech")):
                            is_badge = True
                    idx += 1
                label = " ".join(label_parts).strip()
                # Gather trailing text in the same inline block for context
                suffix_parts: list[str] = []
                for j in range(idx + 1, min(n, idx + 10)):
                    t2 = children[j]
                    if t2.type in ("text", "code_inline"):
                        suffix_parts.append(t2.content)
                    elif t2.type in ("softbreak", "hardbreak"):
                        suffix_parts.append("\n")
                        break
                consider_link(href_raw, label, prefix, "".join(suffix_parts), is_badge)
                plain_so_far.append(label)
            elif ch.type == "text":
                txt = ch.content
                txt_l = txt.lower()
                # Scan bare arXiv / HF Papers URLs in top intro block only
                if (
                    not seen_section_heading
                    and not excluded_section
                    and not cell_has_foreign_name()
                    and not (table_depth > 0 and table_body_rows > 1)
                    and ("arxiv.org/" in txt_l or "huggingface.co/papers/" in txt_l or "hf.co/papers/" in txt_l)
                ):
                    pre_base = "".join(plain_so_far)
                    for m in _BARE_ARXIV_RE.finditer(txt):
                        aid = m.group(1)
                        sent_pre, _ = _sentence_around(pre_base + txt[: m.start()], m.group(0), txt[m.end() :])
                        if not _DERIVATIVE_RE.search(sent_pre):
                            bare_intro_ids.add(aid)
                            p2_ids[aid] = f"https://arxiv.org/abs/{aid}"
                plain_so_far.append(txt)
                if table_depth > 0:
                    cur_cell_plain.append(txt)
            elif ch.type == "code_inline":
                plain_so_far.append(ch.content)
                if table_depth > 0:
                    cur_cell_plain.append(ch.content)
            elif ch.type in ("softbreak", "hardbreak"):
                plain_so_far.append("\n")
            elif ch.type == "html_inline":
                tag_name, attrs, is_end = _parse_single_tag(ch.content)
                if tag_name == "a" and not is_end and "</a>" not in ch.content.lower():
                    if href_attr := attrs.get("href", "").strip():
                        html_a_href = href_attr
                        html_a_prefix = "".join(plain_so_far)
                        html_a_labels = []
                        html_a_badge = False
                else:
                    scan_html(ch.content)
            idx += 1

    i = 0
    total = len(tokens)
    while i < total:
        tok = tokens[i]
        t = tok.type
        if t == "heading_open":
            level = int(tok.tag[1]) if tok.tag and len(tok.tag) == 2 and tok.tag[1].isdigit() else 2
            h_text = ""
            if i + 1 < total and tokens[i + 1].type == "inline":
                h_text = tokens[i + 1].content or ""
            handle_heading(level, h_text)
        elif t == "paragraph_open":
            if i + 2 < total and tokens[i + 1].type == "inline" and tokens[i + 2].type == "paragraph_close":
                bold_heading = _is_bold_only_paragraph(tokens[i + 1])
                if bold_heading:
                    ch = _clean_heading(bold_heading)
                    if _EXCLUDED_SECTION_RE.fullmatch(ch):
                        excluded_section = True
                        excluded_level = 99
                    elif excluded_section and excluded_level == 99:
                        excluded_section = False
                        excluded_level = 0
        elif t == "table_open":
            table_depth += 1
            table_body_rows = 0
        elif t == "table_close":
            table_depth = max(0, table_depth - 1)
            table_body_rows = 0
        elif t == "tbody_open":
            in_tbody = True
        elif t == "tbody_close":
            in_tbody = False
        elif t == "tr_open":
            row_plain_cells = []
            if in_tbody:
                table_body_rows += 1
        elif t in ("td_open", "th_open"):
            cur_cell_plain = []
        elif t in ("td_close", "th_close"):
            row_plain_cells.append("".join(cur_cell_plain).strip())
        elif t == "inline":
            scan_inline(tok)
        elif t == "html_block":
            scan_html(tok.content)
        i += 1

    single_intro = list(p2_ids.values()) if len(p2_ids) == 1 and len(bare_intro_ids) <= 1 else []
    return list(dict.fromkeys([*p1, *single_intro, *p3]))


def _html_text(client: httpx.Client, url: str) -> str | None:
    got = safe_stream_get(client, url, max_bytes=MAX_HTML_BYTES)
    if got is None:
        return None
    raw_bytes, _ = got
    text = trafilatura.extract(raw_bytes, include_tables=True, include_comments=False, url=url)
    return text[:MAX_TEXT_CHARS] if text and len(text) > 500 else None


def _pdf(client: httpx.Client, url: str) -> bytes | None:
    got = safe_stream_get(client, url, max_bytes=MAX_PDF_BYTES, require_pdf_magic=True)
    return got[0] if got is not None else None


def github_readme(client: httpx.Client, repo: str) -> str | None:
    resp = client.get(
        f"https://api.github.com/repos/{repo}/readme",
        headers={**github_headers(), "Accept": "application/vnd.github.raw"},
    )
    return resp.text if resp.status_code == 200 else None


def hf_model_card(client: httpx.Client, model_id: str) -> str | None:
    resp = client.get(f"https://huggingface.co/{model_id}/raw/main/README.md")
    return resp.text if resp.status_code == 200 else None


def _github_repo_slug(url: str | None) -> str | None:
    valid = parse_http_url(url)
    if not valid:
        return None
    u = urlsplit(valid)
    if (u.hostname or "").lower().removeprefix("www.") != "github.com":
        return None
    m = _GITHUB_REPO_RE.match(u.path)
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2).removesuffix('.git')}"


def _fetch_report(client: httpx.Client, url: str) -> FullText | None:
    valid = parse_http_url(url)
    if not valid:
        return None
    arxiv_abs = normalize_arxiv_url(valid)
    if arxiv_abs:
        aid = arxiv_abs.rsplit("/", 1)[-1]
        if pdf := _pdf(client, f"https://arxiv.org/pdf/{aid}"):
            return FullText("PDF", pdf=pdf)
        if text := _html_text(client, f"https://arxiv.org/html/{aid}"):
            return FullText("arXiv HTML", text=text)
        return None
    path_l = urlsplit(valid).path.lower()
    if path_l.endswith(".pdf") or "/pdf/" in path_l or path_l.rstrip("/").endswith("/pdf"):
        if pdf := _pdf(client, valid):
            return FullText("report PDF", pdf=pdf)
    if text := _html_text(client, valid):
        return FullText("report HTML", text=text)
    return None


def excerpt(markdown: str, limit: int = 2000) -> str:
    """README/model card trimmed for triage, scoring and display: prose + table numbers, capped."""
    body = re.sub(r"\A---\n.*?\n---\n", "", markdown, flags=re.S)       # YAML front matter
    body = re.sub(r"```.*?```", " ", body, flags=re.S)                   # code blocks (usage snippets)
    body = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", " ", body)       # linked badges
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", body)                    # images
    body = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", body)                 # links -> text
    body = re.sub(r"^[ \t]*\|?[ \t:|-]+\|[ \t:|-]*$", " ", body, flags=re.M)  # table separator rows
    body = re.sub(r"^\s{0,3}#{1,6}\s+(.*)$", r"\1.", body, flags=re.M)   # headings -> sentences
    body = re.sub(r"(\*\*|__|`)", "", body)                              # emphasis / inline code marks
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return " ".join(body.split())[:limit]


# GitHub caps a release body at 125,000 characters.
MAX_RELEASE_DOC_CHARS = 125_000
_SECTION_TAG_RE = re.compile(r"<(?=\s*/?\s*(?:release_notes|background_readme))", re.I)


def _full_release_notes(client: httpx.Client, repo: str, item: Item) -> str:
    """The release body with its links, tables and code; the excerpt stored at crawl time if it cannot be read."""
    tag = str(item.signals.get("release_tag") or "")
    try:
        resp = client.get(f"https://api.github.com/repos/{repo}/releases/tags/{quote(tag)}", headers=github_headers())
        if resp.status_code == 200 and (body := (resp.json().get("body") or "").strip()):
            return body
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    # sources/github.py puts the excerpt in its own paragraph of the abstract.
    marker = f"Release {tag}: "
    return next((p.removeprefix(marker) for p in item.abstract.split("\n\n") if p.startswith(marker)), "")


def _release_fulltext(client: httpx.Client, repo: str, item: Item) -> FullText:
    """A release with its recent report, or else judged on its notes with the README as background.

    No failed request may turn a release back into "the whole project": the notes section is always
    built, and without the report the text is marked `release_only`.
    """
    notes = _full_release_notes(client, repo, item)[:MAX_RELEASE_DOC_CHARS]
    try:
        readme = github_readme(client, repo)
    except httpx.HTTPError:
        readme = None
    readme = (readme or "")[:MAX_RELEASE_DOC_CHARS]
    label = "release + README" if readme else "release notes"
    rep = None
    if item.report_url:
        try:
            rep = _fetch_report(client, item.report_url)
        except Exception as exc:  # noqa: BLE001 - any failure means the release is judged on its notes
            log.warning("report fetch failed for %s: %s", item.id, exc)
    if rep:
        base = f"# Release Notes ({item.title})\n\n{notes}"
        if readme:
            base += f"\n\n---\n\n# Repository README\n\n{readme}"
        if rep.pdf is not None:
            return FullText(f"{label} + PDF", pdf=rep.pdf, text=base[:MAX_TEXT_CHARS])
        return FullText(f"{label} + report", text=f"{base}\n\n---\n\nTechnical Report:\n{rep.text}"[:MAX_TEXT_CHARS])
    # Both parts are third-party text; a part must not be able to close its own section.
    notes = _SECTION_TAG_RE.sub("&lt;", notes) or "This release published no change notes."
    text = f"<release_notes>\n{notes}\n</release_notes>"
    if readme:
        readme = _SECTION_TAG_RE.sub("&lt;", readme)
        text += f"\n\n<background_readme>\n{readme}\n</background_readme>"
    return FullText(label, text=text, release_only=True)


def fetch_fulltext(client: httpx.Client, item: Item) -> FullText | None:
    """Best available primary content for an item; None means abstract only."""
    if item.kind == "paper":
        if item.pdf_url and (pdf := _pdf(client, item.pdf_url)):
            return FullText("PDF", pdf=pdf)
        if item.arxiv_id and (text := _html_text(client, f"https://arxiv.org/html/{item.arxiv_id}")):
            return FullText("arXiv HTML", text=text)
        if item.report_url and (rep := _fetch_report(client, item.report_url)):
            return rep
        if item.pdf_url and (text := _html_text(client, item.pdf_url)):
            return FullText("HTML", text=text)
        if (
            item.url
            and item.url != item.pdf_url
            and item.url != item.report_url
            and (text := _html_text(client, item.url))
        ):
            return FullText("HTML", text=text)
        if item.code_url and not item.signals.get("pwc_code"):
            if slug := _github_repo_slug(item.code_url):
                if readme := github_readme(client, slug):
                    return FullText("GitHub README", text=readme[:MAX_TEXT_CHARS])
        return None
    if item.kind == "blog":
        text = _html_text(client, item.url)
        return FullText("bài viết gốc", text=text) if text else None
    if item.kind == "repo":
        repo_slug = item.id.split(":", 1)[1].split("@", 1)[0]
        if item.is_release:
            return _release_fulltext(client, repo_slug, item)
        readme = github_readme(client, repo_slug)
        release_text = (item.abstract or "").strip() if item.signals.get("release_tag") else ""
        if release_text and readme:
            base_md = f"# Release Notes ({item.title})\n\n{release_text}\n\n---\n\n# Repository README\n\n{readme}"
            base_label = "release + README"
        elif release_text:
            base_md = f"# Release Notes ({item.title})\n\n{release_text}"
            base_label = "release notes"
        elif readme:
            base_md = readme
            base_label = "README"
        else:
            base_md = None
            base_label = ""
        rep = _fetch_report(client, item.report_url) if item.report_url else None
        if rep and rep.pdf is not None:
            if base_md:
                return FullText(f"{base_label} + PDF", pdf=rep.pdf, text=base_md[:MAX_TEXT_CHARS])
            return FullText("report PDF", pdf=rep.pdf)
        if rep and rep.text:
            if base_md:
                combined = f"{base_md}\n\n---\n\nTechnical Report:\n{rep.text}"[:MAX_TEXT_CHARS]
                return FullText(f"{base_label} + report", text=combined)
            return FullText("report HTML", text=rep.text[:MAX_TEXT_CHARS])
        return FullText(base_label, text=base_md[:MAX_TEXT_CHARS]) if base_md else None
    if item.kind == "model":
        card = hf_model_card(client, item.id.removeprefix("hf-model:"))
        rep = _fetch_report(client, item.report_url) if item.report_url else None
        if rep and rep.pdf is not None:
            if card:
                return FullText("model card + PDF", pdf=rep.pdf, text=card[:MAX_TEXT_CHARS])
            return FullText("report PDF", pdf=rep.pdf)
        if rep and rep.text:
            if card:
                combined = f"{card}\n\n---\n\nTechnical Report:\n{rep.text}"[:MAX_TEXT_CHARS]
                return FullText("model card + report", text=combined)
            return FullText("report HTML", text=rep.text[:MAX_TEXT_CHARS])
        return FullText("model card", text=card[:MAX_TEXT_CHARS]) if card else None
    return None

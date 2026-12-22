from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
import trafilatura

from .http import github_headers
from .models import Item, arxiv_id_from_url

log = logging.getLogger(__name__)

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 250_000

GITHUB_REPO_RE = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)", re.I)
IGNORED_HEADING_RE = re.compile(
    r"^(#{1,4})\s*(?:acknowledg|reference|citation|related\s+work|baseline|credit|license)",
    re.I,
)
ANY_HEADING_RE = re.compile(r"^(#{1,6})\s+")
REPORT_LABEL_RE = re.compile(
    r"\b(?:technical\s+report|tech\s+report|paper|report|arxiv|preprint|whitepaper)\b",
    re.I,
)
ADJACENT_LABEL_RE = re.compile(
    r"\b(?:technical\s+report|tech\s+report|paper|report|arxiv|preprint|whitepaper)\s*[*_`]*\s*[:：\-—]\s*[*_`]*$",
    re.I,
)
BLOG_LABEL_RE = re.compile(
    r"\b(?:technical\s+report|tech\s+report|research\s+blog|release\s+blog|blog\s+post|blog|paper|project\s+page)\b",
    re.I,
)
EXCLUDED_ANCHOR_RE = re.compile(
    r"\b(?:demo|demos|space|spaces|discord|wechat|twitter|colab|dataset|datasets|weights|checkpoint|checkpoints|code|github|license)\b",
    re.I,
)
LINK_TOKEN_RE = re.compile(
    r"\[!\[(?P<badge_alt>[^\]]*)\]\([^)]*\)\]\((?P<badge_url>https?://[^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)"
    r"|(?<!!)\[(?P<md_text>[^\]]+)\]\((?P<md_url>https?://[^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)"
    r"|<a\b[^>]*\bhref=[\"'](?P<html_url>https?://[^\"'\s]+)[\"'][^>]*>(?P<html_inner>.*?)</a>",
    re.I | re.S,
)
BARE_URL_RE = re.compile(r"https?://[^\s<>)\"'\]]+", re.I)
IMG_ALT_RE = re.compile(r"""\balt=["']([^"']*)["']""", re.I)

EXCLUDED_HOSTS = frozenset({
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
NON_BLOG_HOSTS = EXCLUDED_HOSTS | frozenset({"github.com", "raw.githubusercontent.com"})


@dataclass
class FullText:
    label: str                # human-readable origin shown in the digest
    pdf: bytes | None = None
    text: str | None = None


def _norm_url(url: str | None) -> str | None:
    if not url:
        return None
    return url.strip().split("#", 1)[0].split("?", 1)[0].rstrip("/").lower() or None


def _clean_url(url: str) -> str:
    return url.strip().rstrip(".,;:!?")


def _host_matches(host: str, blocked: frozenset[str]) -> bool:
    return any(host == h or host.endswith("." + h) for h in blocked)


def _is_excluded_url(url: str, *, allow_github: bool) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return True
    host = (parsed.hostname or "").lower()
    if not host:
        return True
    if _host_matches(host, EXCLUDED_HOSTS if allow_github else NON_BLOG_HOSTS):
        return True
    if host == "huggingface.co" or host.endswith(".huggingface.co"):
        path = parsed.path.lower()
        if path.startswith(("/spaces/", "/datasets/")):
            return True
        if not allow_github and not path.startswith(("/blog/", "/papers/")):
            return True
    return False


def _strip_ignored_sections(text: str) -> str:
    kept: list[str] = []
    skip_level: int | None = None
    for line in text.splitlines():
        hm = ANY_HEADING_RE.match(line)
        if hm:
            level = len(hm.group(1))
            if skip_level is not None and level <= skip_level:
                skip_level = None
            if skip_level is None and IGNORED_HEADING_RE.match(line):
                skip_level = level
                continue
        if skip_level is None:
            kept.append(line)
    return "\n".join(kept)


def _clean_markdown(markdown: str) -> str:
    body = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n?", "", markdown, flags=re.S)
    body = re.sub(r"```.*?```", " ", body, flags=re.S)
    body = re.sub(r"~~~.*?~~~", " ", body, flags=re.S)
    body = re.sub(r"@\w+\s*\{[\s\S]*?\n\}", " ", body)
    return _strip_ignored_sections(body)


def _html_anchor_label(inner: str) -> str:
    alts = IMG_ALT_RE.findall(inner)
    plain = html.unescape(re.sub(r"<[^>]+>", " ", inner))
    return " ".join([plain, *alts]).strip()


def _line_prefix(text: str, pos: int) -> str:
    start = text.rfind("\n", 0, pos) + 1
    return text[start:pos]


def extract_report_link(markdown: str | None, *, own_url: str | None = None) -> str | None:
    """Extract at most one primary Technical Report URL (arXiv, direct PDF, or labeled blog/project page)."""
    if not markdown:
        return None
    cleaned = _clean_markdown(markdown)
    own_norm = _norm_url(own_url)

    structured: list[tuple[str, str, str]] = []
    covered: list[tuple[int, int]] = []
    for m in LINK_TOKEN_RE.finditer(cleaned):
        covered.append((m.start(), m.end()))
        prefix = _line_prefix(cleaned, m.start())
        if m.group("badge_url"):
            label, url = (m.group("badge_alt") or "").strip(), _clean_url(m.group("badge_url"))
        elif m.group("md_url"):
            label, url = (m.group("md_text") or "").strip(), _clean_url(m.group("md_url"))
        else:
            label, url = _html_anchor_label(m.group("html_inner") or ""), _clean_url(m.group("html_url"))
        structured.append((label, url, prefix))

    # 1. Explicitly labeled arXiv or direct PDF report link (structured links first, then labeled bare URLs).
    for label, url, prefix in structured:
        if _norm_url(url) == own_norm or _is_excluded_url(url, allow_github=True):
            continue
        aid = arxiv_id_from_url(url)
        is_pdf = urlparse(url).path.lower().endswith(".pdf")
        if not (aid or is_pdf):
            continue
        explicit_label = bool(label) and not label.lower().startswith(("http://", "https://")) and bool(REPORT_LABEL_RE.search(label))
        if explicit_label or ADJACENT_LABEL_RE.search(prefix):
            return f"https://arxiv.org/abs/{aid}" if aid else url

    for m in BARE_URL_RE.finditer(cleaned):
        if any(lo <= m.start() < hi for lo, hi in covered):
            continue
        url = _clean_url(m.group(0))
        if _norm_url(url) == own_norm or _is_excluded_url(url, allow_github=True):
            continue
        aid = arxiv_id_from_url(url)
        is_pdf = urlparse(url).path.lower().endswith(".pdf")
        if not (aid or is_pdf):
            continue
        if ADJACENT_LABEL_RE.search(_line_prefix(cleaned, m.start())):
            return f"https://arxiv.org/abs/{aid}" if aid else url

    # 2. Sole arXiv link in the top header/intro block (before the first `## ` heading, capped at 1,500 chars).
    intro = re.split(r"(?m)^##\s+", cleaned, maxsplit=1)[0][:1500]
    intro_aids: list[str] = []
    for m in BARE_URL_RE.finditer(intro):
        url = _clean_url(m.group(0))
        if _norm_url(url) == own_norm:
            continue
        if aid := arxiv_id_from_url(url):
            if aid not in intro_aids:
                intro_aids.append(aid)
    if len(intro_aids) == 1:
        return f"https://arxiv.org/abs/{intro_aids[0]}"

    # 3. Explicitly labeled Blog / Project Page Technical Report link.
    for label, url, _ in structured:
        if not label or _norm_url(url) == own_norm or _is_excluded_url(url, allow_github=False):
            continue
        if BLOG_LABEL_RE.search(label) and not EXCLUDED_ANCHOR_RE.search(label):
            return url

    return None


def _html_text(client: httpx.Client, url: str) -> str | None:
    resp = client.get(url)
    if resp.status_code != 200:
        return None
    text = trafilatura.extract(resp.text, include_tables=True, include_comments=False, url=url)
    return text[:MAX_TEXT_CHARS] if text and len(text) > 500 else None


def _pdf(client: httpx.Client, url: str) -> bytes | None:
    resp = client.get(url)
    ok = resp.status_code == 200 and resp.content[:5] == b"%PDF-"
    return resp.content if ok and len(resp.content) <= MAX_PDF_BYTES else None


def github_readme(client: httpx.Client, repo: str) -> str | None:
    resp = client.get(
        f"https://api.github.com/repos/{repo}/readme",
        headers={**github_headers(), "Accept": "application/vnd.github.raw"},
    )
    return resp.text if resp.status_code == 200 else None


def hf_model_card(client: httpx.Client, model_id: str) -> str | None:
    resp = client.get(f"https://huggingface.co/{model_id}/raw/main/README.md")
    return resp.text if resp.status_code == 200 else None


def _try_pdf(client: httpx.Client, url: str) -> bytes | None:
    try:
        return _pdf(client, url)
    except httpx.HTTPError as exc:
        log.warning("PDF fetch failed for %s: %s", url, exc)
        return None


def _try_html_text(client: httpx.Client, url: str) -> str | None:
    try:
        return _html_text(client, url)
    except httpx.HTTPError as exc:
        log.warning("HTML fetch failed for %s: %s", url, exc)
        return None


def _try_github_readme(client: httpx.Client, repo: str) -> str | None:
    try:
        return github_readme(client, repo)
    except httpx.HTTPError as exc:
        log.warning("README fetch failed for %s: %s", repo, exc)
        return None


def _try_hf_model_card(client: httpx.Client, model_id: str) -> str | None:
    try:
        return hf_model_card(client, model_id)
    except httpx.HTTPError as exc:
        log.warning("model card fetch failed for %s: %s", model_id, exc)
        return None


def _github_repo_slug(url: str | None) -> str | None:
    if not url:
        return None
    m = GITHUB_REPO_RE.match(url.strip())
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2).rstrip('.').removesuffix('.git')}"


def _is_pwc_paper_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return host in ("paperswithcode.co", "www.paperswithcode.co") and parsed.path.startswith("/paper/")


def _combine_with_report(base_md: str | None, report_url: str, report_html: str) -> str:
    if not base_md:
        return report_html[:MAX_TEXT_CHARS]
    base_cap = min(len(base_md), MAX_TEXT_CHARS // 2)
    return f"{base_md[:base_cap]}\n\n---\n\n# Linked Technical Report ({report_url})\n\n{report_html}"[:MAX_TEXT_CHARS]


def excerpt(markdown: str, limit: int = 2000) -> str:
    """README/model card trimmed for triage, scoring and display: prose + table numbers, capped."""
    body = re.sub(r"\A---\n.*?\n---\n", "", markdown, flags=re.S)       # YAML front matter
    body = re.sub(r"```.*?```", " ", body, flags=re.S)                   # code blocks (usage snippets)
    body = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", " ", body)       # linked badges
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", body)                    # images
    body = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", body)                 # links -> text
    body = re.sub(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", " ", body, flags=re.M)  # table separator rows
    body = re.sub(r"^\s{0,3}#{1,6}\s+(.*)$", r"\1.", body, flags=re.M)   # headings -> sentences
    body = re.sub(r"(\*\*|__|`)", "", body)                              # emphasis / inline code marks
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return " ".join(body.split())[:limit]


def _fetch_paper_fulltext(client: httpx.Client, item: Item) -> FullText | None:
    if item.pdf_url and (pdf := _try_pdf(client, item.pdf_url)):
        return FullText("PDF", pdf=pdf)
    if item.arxiv_id and (text := _try_html_text(client, f"https://arxiv.org/html/{item.arxiv_id}")):
        return FullText("arXiv HTML", text=text)
    if item.report_url:
        if aid := arxiv_id_from_url(item.report_url):
            if pdf := _try_pdf(client, f"https://arxiv.org/pdf/{aid}"):
                return FullText("PDF", pdf=pdf)
            if text := _try_html_text(client, f"https://arxiv.org/html/{aid}"):
                return FullText("arXiv HTML", text=text)
        else:
            if urlparse(item.report_url).path.lower().endswith(".pdf") and (pdf := _try_pdf(client, item.report_url)):
                return FullText("PDF", pdf=pdf)
            if text := _try_html_text(client, item.report_url):
                return FullText("bài viết gốc", text=text)
    if item.pdf_url and (text := _try_html_text(client, item.pdf_url)):
        return FullText("bài viết gốc", text=text)
    if item.url and not _is_pwc_paper_url(item.url) and not arxiv_id_from_url(item.url):
        if text := _try_html_text(client, item.url):
            return FullText("bài viết gốc", text=text)
    if repo_slug := _github_repo_slug(item.code_url):
        if readme := _try_github_readme(client, repo_slug):
            return FullText("README", text=readme[:MAX_TEXT_CHARS])
    return None


def _fetch_project_fulltext(client: httpx.Client, item: Item) -> FullText | None:
    if item.kind == "model":
        base_md = _try_hf_model_card(client, item.id.removeprefix("hf-model:"))
        base_label = "model card"
    elif item.id.startswith("gh-release:"):
        repo = item.id.removeprefix("gh-release:").split("@", 1)[0]
        readme = _try_github_readme(client, repo)
        release_notes = item.abstract.split("\n\nREADME:", 1)[0].strip() if item.abstract else ""
        if release_notes and readme:
            base_md = f"{release_notes}\n\n---\n\n# Repository README\n\n{readme}"
            base_label = "release + README"
        elif readme:
            base_md = readme
            base_label = "README"
        elif release_notes:
            base_md = release_notes
            base_label = "release notes"
        else:
            base_md = None
            base_label = "README"
    else:
        base_md = _try_github_readme(client, item.id.removeprefix("gh:"))
        base_label = "README"

    report_url = item.report_url or extract_report_link(base_md, own_url=item.url)
    if report_url:
        if aid := arxiv_id_from_url(report_url):
            if pdf := _try_pdf(client, f"https://arxiv.org/pdf/{aid}"):
                return FullText(
                    f"{base_label} + PDF" if base_md else "PDF",
                    pdf=pdf,
                    text=base_md[:MAX_TEXT_CHARS] if base_md else None,
                )
            if report_html := _try_html_text(client, f"https://arxiv.org/html/{aid}"):
                return FullText(
                    f"{base_label} + arXiv HTML" if base_md else "arXiv HTML",
                    text=_combine_with_report(base_md, report_url, report_html),
                )
        elif urlparse(report_url).path.lower().endswith(".pdf"):
            if pdf := _try_pdf(client, report_url):
                return FullText(
                    f"{base_label} + PDF" if base_md else "PDF",
                    pdf=pdf,
                    text=base_md[:MAX_TEXT_CHARS] if base_md else None,
                )
        else:
            if report_html := _try_html_text(client, report_url):
                return FullText(
                    f"{base_label} + technical report" if base_md else "technical report",
                    text=_combine_with_report(base_md, report_url, report_html),
                )

    return FullText(base_label, text=base_md[:MAX_TEXT_CHARS]) if base_md else None


def fetch_fulltext(client: httpx.Client, item: Item) -> FullText | None:
    """Best available primary content for an item; None means abstract only."""
    if item.kind == "paper":
        return _fetch_paper_fulltext(client, item)
    if item.kind == "blog":
        text = _try_html_text(client, item.url)
        return FullText("bài viết gốc", text=text) if text else None
    if item.kind in ("repo", "model"):
        return _fetch_project_fulltext(client, item)
    return None

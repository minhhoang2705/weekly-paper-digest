from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import httpx
import trafilatura

from .http import github_headers, is_safe_public_url, normalize_url, parse_http_url, safe_stream_get
from .models import Item, arxiv_id_from_url, title_key

log = logging.getLogger(__name__)

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_HTML_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 250_000

GITHUB_REPO_RE = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)", re.I)
ANY_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+")
IGNORED_HEADING_RE = re.compile(
    r"^\s*(#{1,6})\s*[^\w\n]*\b(?:acknowledg\w*|references?|citations?|related\s+works?|baselines?|credits?|licenses?)\b",
    re.I,
)
BOLD_HEADING_RE = re.compile(r"^\s*\*\*[^*\n]+\*\*\s*:?\s*$")
IGNORED_BOLD_HEADING_RE = re.compile(
    r"^\s*\*\*[^\w*\n]*\b(?:acknowledg\w*|references?|citations?|related\s+works?|baselines?|credits?|licenses?)\b[^*\n]*\*\*\s*:?\s*$",
    re.I,
)
DERIVATIVE_PHRASE_RE = re.compile(
    r"\b(?:built\s+(?:on|upon)|based\s+on|adapted\s+from|inspired\s+by|forked\s+from|borrowed\s+from|"
    r"uses?|using|trained\s+with|evaluated\s+with|compared\s+(?:to|with)|thanks\s+to|credit\s+to)\b",
    re.I,
)
BADGE_REPORT_RE = re.compile(
    r"\b(?:arxiv|paper|technical\s+report|tech\s+report|report)\b",
    re.I,
)
STANDALONE_REPORT_ANCHOR_RE = re.compile(
    r"^(?:technical\s+report|tech\s+report|"
    r"arxiv(?:\s*(?:paper|preprint|report|:?\s*(?:\d{4}\.\d{4,5}|[a-z-]+/\d{7})(?:v\d+)?))?|"
    r"paper|preprint|whitepaper|release\s+blog|research\s+blog|project\s+page)$",
    re.I,
)
PROJECT_REPORT_ANCHOR_RE = re.compile(
    r"^(.+?)\s+(?:technical\s+report|tech\s+report|paper|report|blog)$",
    re.I,
)
EXCLUDED_ANCHOR_RE = re.compile(
    r"\b(?:demo|demos|space|spaces|discord|wechat|twitter|colab|dataset|datasets|weights|checkpoint|checkpoints|code|github|license)\b",
    re.I,
)
KV_REPORT_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*{1,2})?\s*[^\w\n]*(?:technical\s+report|tech\s+report|paper|arxiv|project\s+page)\s*(?:\*{1,2})?\s*[:：]\s*",
    re.I,
)

_MD_URL = r"https?://(?:[^()\s]+|\([^()\s]*\))+"
_IMG_URL = r"(?:[^()\s]+|\([^()\s]*\))+"
LINK_TOKEN_RE = re.compile(
    rf"\[!\[(?P<badge_alt>[^\]]*)\]\((?P<badge_img>{_IMG_URL})\)\]\((?P<badge_url>{_MD_URL})(?:\s+[\"'][^\"']*[\"'])?\)"
    rf"|(?<!!)\[(?P<md_text>[^\]]+)\]\((?P<md_url>{_MD_URL})(?:\s+[\"'][^\"']*[\"'])?\)"
    r"|<a\b[^>]*\bhref=[\"'](?P<html_url>https?://[^\"'\s]+)[\"'][^>]*>(?P<html_inner>.*?)</a>",
    re.I | re.S,
)
KV_BARE_URL_RE = re.compile(r"^https?://(?:[^()\s<>\"'\]]+|\([^()\s<>\"'\]]*\))+", re.I)
IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.I)
IMG_ALT_RE = re.compile(r"""\balt=["']([^"']*)["']""", re.I)
IMG_SRC_RE = re.compile(r"""\bsrc=["']([^"']*)["']""", re.I)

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


def _clean_url(url: str) -> str:
    return url.strip().rstrip(".,;:!?")


def _host_matches(host: str, blocked: frozenset[str]) -> bool:
    return any(host == h or host.endswith("." + h) for h in blocked)


def _is_pdf_url(url: str) -> bool:
    parsed = parse_http_url(url)
    if parsed is None:
        return False
    return urlsplit(str(parsed)).path.lower().endswith(".pdf")


def _is_excluded_url(url: str, *, allow_github: bool) -> bool:
    if not is_safe_public_url(url, resolve_dns=False):
        return True
    parsed = parse_http_url(url)
    if parsed is None:
        return True
    split = urlsplit(str(parsed))
    host = (split.hostname or "").lower()
    if not host:
        return True
    if _host_matches(host, EXCLUDED_HOSTS if allow_github else NON_BLOG_HOSTS):
        return True
    if host == "huggingface.co" or host.endswith(".huggingface.co"):
        path = split.path.lower()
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
        elif BOLD_HEADING_RE.match(line):
            if skip_level == 7:
                skip_level = None
            if skip_level is None and IGNORED_BOLD_HEADING_RE.match(line):
                skip_level = 7
                continue
        if skip_level is None:
            kept.append(line)
    return "\n".join(kept)


def _clean_markdown(markdown: str) -> str:
    body = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n?", "", markdown, flags=re.S)
    body = re.sub(r"```.*?```", "\n", body, flags=re.S)
    body = re.sub(r"~~~.*?~~~", "\n", body, flags=re.S)
    body = re.sub(r"@\w+\s*\{[\s\S]*?\n\}", "\n", body)
    return _strip_ignored_sections(body)


def _clean_anchor(text: str) -> str:
    plain = html.unescape(re.sub(r"<[^>]+>", " ", text))
    plain = re.sub(r"[*_`]+", "", plain)
    plain = re.sub(r"^[^a-zA-Z0-9]+|[^a-zA-Z0-9]+$", "", plain)
    return " ".join(plain.split())


def _own_project_keys(own_url: str | None, own_title: str | None) -> set[str]:
    keys: set[str] = set()
    if own_title:
        base = own_title.split(" (", 1)[0].strip()
        for part in (base, base.rsplit("/", 1)[-1]):
            k = title_key(part)
            if len(k) >= 3:
                keys.add(k)
    if own_url and (parsed := parse_http_url(own_url)):
        segs = [s for s in urlsplit(str(parsed)).path.split("/") if s]
        if len(segs) >= 2:
            k = title_key(segs[1].removesuffix(".git"))
            if len(k) >= 3:
                keys.add(k)
        elif segs:
            k = title_key(segs[-1])
            if len(k) >= 3:
                keys.add(k)
    return keys


def _matches_own_project(prefix_text: str, own_keys: set[str]) -> bool:
    if not own_keys:
        return False
    pk = title_key(prefix_text)
    if len(pk) < 3:
        return False
    return any(
        pk == ok or (len(pk) >= 4 and len(ok) >= 4 and (pk.startswith(ok) or ok.startswith(pk)))
        for ok in own_keys
    )


def _badge_is_report(alt: str, img_url: str) -> bool:
    if alt and EXCLUDED_ANCHOR_RE.search(alt):
        return False
    decoded_img = re.sub(r"[_\-/+]+", " ", unquote(img_url))
    if BADGE_REPORT_RE.search(alt):
        return True
    return bool(BADGE_REPORT_RE.search(decoded_img) and not EXCLUDED_ANCHOR_RE.search(decoded_img))


def _line_prefix(text: str, pos: int) -> str:
    start = text.rfind("\n", 0, pos) + 1
    return text[start:pos]


def _classify_url(url: str, own_norm: str | None) -> tuple[bool, str] | None:
    """Validate and canonicalize a candidate report URL; returns `(is_primary_arxiv_or_pdf, url)`."""
    if parse_http_url(url) is None:
        return None
    if normalize_url(url) == own_norm:
        return None
    aid = arxiv_id_from_url(url)
    is_pdf = _is_pdf_url(url)
    is_primary = bool(aid or is_pdf)
    if _is_excluded_url(url, allow_github=is_primary):
        return None
    return is_primary, (f"https://arxiv.org/abs/{aid}" if aid else url)


def extract_report_link(
    markdown: str | None,
    *,
    own_url: str | None = None,
    own_title: str | None = None,
) -> str | None:
    """Extract at most one primary Technical Report URL (arXiv, direct PDF, or explicitly labeled blog/project page)."""
    if not markdown:
        return None
    cleaned = _clean_markdown(markdown)
    own_norm = normalize_url(own_url)
    own_keys = _own_project_keys(own_url, own_title)

    primary_candidates: list[str] = []
    secondary_candidates: list[str] = []

    def record(url: str) -> None:
        classified = _classify_url(url, own_norm)
        if classified is None:
            return
        is_primary, final_url = classified
        bucket = primary_candidates if is_primary else secondary_candidates
        if final_url not in bucket:
            bucket.append(final_url)

    # (a) Badge links and (b) Standalone / own-project labeled anchors.
    for m in LINK_TOKEN_RE.finditer(cleaned):
        prefix = _line_prefix(cleaned, m.start())
        if DERIVATIVE_PHRASE_RE.search(prefix):
            continue
        if m.group("badge_url"):
            alt = (m.group("badge_alt") or "").strip()
            img = (m.group("badge_img") or "").strip()
            url = _clean_url(m.group("badge_url"))
            if _badge_is_report(alt, img):
                record(url)
        elif m.group("md_url"):
            anchor = _clean_anchor(m.group("md_text") or "")
            url = _clean_url(m.group("md_url"))
            if not anchor or EXCLUDED_ANCHOR_RE.search(anchor):
                continue
            if STANDALONE_REPORT_ANCHOR_RE.match(anchor):
                record(url)
            elif (pm := PROJECT_REPORT_ANCHOR_RE.match(anchor)) and _matches_own_project(pm.group(1), own_keys):
                record(url)
        else:
            inner = m.group("html_inner") or ""
            url = _clean_url(m.group("html_url"))
            if IMG_TAG_RE.search(inner):
                alt = " ".join(IMG_ALT_RE.findall(inner)).strip()
                src = " ".join(IMG_SRC_RE.findall(inner)).strip()
                if _badge_is_report(alt, src):
                    record(url)
                continue
            anchor = _clean_anchor(inner)
            if not anchor or EXCLUDED_ANCHOR_RE.search(anchor):
                continue
            if STANDALONE_REPORT_ANCHOR_RE.match(anchor):
                record(url)
            elif (pm := PROJECT_REPORT_ANCHOR_RE.match(anchor)) and _matches_own_project(pm.group(1), own_keys):
                record(url)

    # (c) Explicit key-value metadata lines: e.g. "Technical Report: https://..." or "- **Paper**: [Title](url)".
    for line in cleaned.splitlines():
        km = KV_REPORT_LINE_RE.match(line)
        if not km:
            continue
        if DERIVATIVE_PHRASE_RE.search(line[: km.start()]):
            continue
        rest = line[km.end():].strip()
        if not rest:
            continue
        if lm := LINK_TOKEN_RE.match(rest):
            url = _clean_url(lm.group("badge_url") or lm.group("md_url") or lm.group("html_url"))
            record(url)
        elif bm := KV_BARE_URL_RE.match(rest):
            record(_clean_url(bm.group(0)))

    if primary_candidates:
        return primary_candidates[0]
    if secondary_candidates:
        return secondary_candidates[0]
    return None


def _html_text(client: httpx.Client, url: str) -> str | None:
    raw = safe_stream_get(client, url, max_bytes=MAX_HTML_BYTES)
    if raw is None:
        return None
    html_str = raw.decode("utf-8", errors="replace")
    text = trafilatura.extract(html_str, include_tables=True, include_comments=False, url=url)
    return text[:MAX_TEXT_CHARS] if text and len(text) > 500 else None


def _pdf(client: httpx.Client, url: str) -> bytes | None:
    return safe_stream_get(client, url, max_bytes=MAX_PDF_BYTES, prefix=b"%PDF-")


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
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        log.warning("PDF fetch failed for %s: %s", url, exc)
        return None


def _try_html_text(client: httpx.Client, url: str) -> str | None:
    try:
        return _html_text(client, url)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        log.warning("HTML fetch failed for %s: %s", url, exc)
        return None


def _try_github_readme(client: httpx.Client, repo: str) -> str | None:
    try:
        return github_readme(client, repo)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        log.warning("README fetch failed for %s: %s", repo, exc)
        return None


def _try_hf_model_card(client: httpx.Client, model_id: str) -> str | None:
    try:
        return hf_model_card(client, model_id)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        log.warning("model card fetch failed for %s: %s", model_id, exc)
        return None


def _github_repo_slug(url: str | None) -> str | None:
    if not url or parse_http_url(url) is None:
        return None
    m = GITHUB_REPO_RE.match(url.strip())
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2).rstrip('.').removesuffix('.git')}"


def _is_pwc_paper_url(url: str | None) -> bool:
    parsed = parse_http_url(url)
    if parsed is None:
        return False
    split = urlsplit(str(parsed))
    host = (split.hostname or "").lower()
    return host in ("paperswithcode.co", "www.paperswithcode.co") and split.path.startswith("/paper/")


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
            if _is_pdf_url(item.report_url) and (pdf := _try_pdf(client, item.report_url)):
                return FullText("PDF", pdf=pdf)
            if text := _try_html_text(client, item.report_url):
                return FullText("bài viết gốc", text=text)
    if item.pdf_url and (text := _try_html_text(client, item.pdf_url)):
        return FullText("bài viết gốc", text=text)
    if item.url and not _is_pwc_paper_url(item.url) and not arxiv_id_from_url(item.url):
        if text := _try_html_text(client, item.url):
            return FullText("bài viết gốc", text=text)
    if not item.arxiv_id and item.signals.get("pwc_official_code") and (repo_slug := _github_repo_slug(item.code_url)):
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

    report_url = item.report_url or extract_report_link(base_md, own_url=item.url, own_title=item.title)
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
        elif _is_pdf_url(report_url):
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

"""Build the static web UI (docs/) from data/*.json. Served by GitHub Pages from main:/docs."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markdown_it import MarkdownIt
from markupsafe import Markup, escape
from mdit_py_plugins.dollarmath import dollarmath_plugin

from ..config import Config, load_config
from ..models import CRITERIA
from ..podcast.episode import audio_bases, load_episodes
from ..preferences import document, load_preference
from ..ranking import rank_labels
from ..store import load_runs, without_analysed
from ..votes import load_votes
from .analytics import (
    bibtex_entry,
    build_rss_xml,
    build_trends,
    clean_excerpt,
    enrich_items_and_build_graph,
    markdown_brief,
)
from .citations import fetch_openalex_citations, load_citation_cache
from .figures import figures_for, load_figure_cache, refresh_figure_cache
from .icons import icon
from .podcast import COVER_NAME, build_podcast_xml, episode_view
from .radar import radar_svg
from .voting import blind_card, starter_items, suggestions, weekly_vote_items

HERE = Path(__file__).parent
KIND_LABEL = {"paper": "Paper", "blog": "Blog", "repo": "Repo", "model": "Model"}
EXCERPT_LABEL = {"paper": "abstract", "blog": "feed excerpt", "repo": "README excerpt", "model": "model card excerpt"}
SOURCE_SCOPE_FALLBACK: dict[str, str] = {
    "hf_papers": "All daily Hugging Face papers (filtered by speech keywords)",
    "paperswithcode": "Weekly arXiv & Papers with Code papers with official code links and stars",
    "isca": "INTERSPEECH / ISCA proceedings archive with weekly backlog queue",
}
TELEMETRY_SOURCE_LABELS: dict[str, str] = {
    "arxiv": "arXiv",
    "hf_papers": "Hugging Face Papers",
    "paperswithcode": "Papers with Code",
    "hf_models": "Hugging Face Models",
    "github": "GitHub",
    "rss": "Research Blogs (RSS)",
    "isca": "ISCA / INTERSPEECH",
}
TELEMETRY_FUNNEL_LABELS: dict[str, str] = {
    "sau dedup": "After deduplication",
    "qua keyword filter (chưa từng đăng)": "Keyword prefilter (unseen)",
    "ISCA backlog đưa vào": "ISCA backlog injected",
    "dùng lại phân tích tuần trước": "Reused prior analyses",
    "LLM triage: liên quan": "LLM triage: in scope",
    "phân tích + chấm điểm full-text": "Full-text analyzed & scored",
    "ISCA backlog còn chờ": "ISCA backlog remaining",
    "bỏ qua (đã có ở tuần khác)": "Skipped (already in another week)",
    "chưa có trong tuần đã dựng": "New to this week (backfill)",
}
_INLINE_SUBHEAD_RE = re.compile(r"([.!?])[ \t]+(?=\*\*[^*\n]{2,80}?(?::\*\*|\*\*:))")

NAV = [  # (label, icon, page or None when the feature does not exist yet)
    ("Dashboard", "layout-grid", "index.html"),
    ("Research Feed", "newspaper", "feed.html"),
    ("Trends", "trending-up", "trends.html"),
    ("Research Graph", "network", "graph.html"),
    ("Compare", "git-compare", "compare.html"),
    ("Digest", "file-text", "digest.html"),
    ("Research Agent", "bot", None),
    ("Settings", "settings", "settings.html"),
]

# Auto-analysis sections, in reading order. `primary` ones stay visible when collapsed.
SECTIONS = [
    ("tldr", "Key idea", "lightbulb", True),
    ("problem", "Problem", "circle-help", False),
    ("method", "Methodology", "flask-conical", True),
    ("setup", "Setup", "database", False),
    ("results", "Results", "gauge", True),
    ("limitations", "Limitations", "triangle-alert", False),
    ("takeaways", "Takeaways", "rocket", False),
]

# `$…$` / `$$…$$` become escaped `.math` spans (TeX kept out of emphasis parsing); app.js renders them
# with KaTeX. `allow_digits` stays on to avoid the plugin's `src[-1]` bug at position 0, and our
# `_guard_inline_math` rule rejects currency spans (`$0.8 mỗi giờ ... (~$8`, `$1.50–$5`) while keeping
# digit-starting formulas (`$5\times10^{-5}$`, `$0.1\|S-Y\|$`, `$12\text{ tokens/bước}$`).
_MATH = {"allow_space": False, "allow_digits": True, "double_inline": True}

_VIET_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ"
    r"ÀÁẠẢÃÂẦẤẬẨẪĂẰẮẶẲẴÈÉẸẺẼÊỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕÔỒỐỘỔỖƠỜỚỢỞỠÙÚỤỦŨƯỪỨỰỬỮỲÝỴỶỸĐ]"
)
_TEX_TEXT_CMD_RE = re.compile(r"\\(?:text|mathrm|mathbf|mathcal|mathbb|mathit|operatorname)\{[^{}]*\}")
_PROSE_PAIR_RE = re.compile(r"\b[a-z]{2,}\s+[a-z]{2,}\b")

log = logging.getLogger(__name__)


def _is_valid_inline_math(content: str) -> bool:
    """Reject currency/prose falsely paired across two `$` signs while keeping real math."""
    s = content.strip()
    if not s:
        return False
    stripped = _TEX_TEXT_CMD_RE.sub("", s)
    # Never swallow bare Vietnamese prose outside \text{...}.
    if _VIET_RE.search(stripped):
        return False
    # Never swallow long natural-language sentences across two unrelated `$` signs.
    if len(_PROSE_PAIR_RE.findall(stripped)) >= 2:
        return False
    # Currency like `$0.8 ... (~$8` or `$1.50–$5` starts with a digit and has prose or dangling delimiter.
    if s[0].isdigit():
        # Pure inline numbers like `$0$`, `$0.91$`, `$2048$` are valid math.
        if re.fullmatch(r"\d+(?:\.\d+)?", s):
            return True
        if re.search(r"[~(\[\u2013\u2014\-]\s*$", stripped):
            return False
        if _PROSE_PAIR_RE.search(stripped):
            return False
        # Non-pure number without any math operator or TeX command (e.g. `1.50–` or `100K`).
        if not re.search(r"[\\^_=<>+*|/{}()]", s):
            return False
        # `$0.005/phút ...` — digit/unit prose (multi-letter lowercase word right after `/` or space).
        if re.search(r"^\d[\d.,]*(?:/[a-z]{2,}|\s+[a-z]{2,})", stripped, re.I) and "\\" not in s:
            return False
    return True


def _make_md(preset: str, options: dict | None = None) -> MarkdownIt:
    md = MarkdownIt(preset, options or {}).use(dollarmath_plugin, **_MATH)
    # Wrap dollarmath's `math_inline` rule with currency/prose validation.
    for rule in md.inline.ruler.__rules__:
        if rule.name == "math_inline":
            orig_fn = rule.fn

            def _guarded(state, silent, _orig=orig_fn):
                pos_before = state.pos
                toks_before = len(state.tokens)
                if not _orig(state, silent):
                    return False
                if not silent and len(state.tokens) > toks_before:
                    tok = state.tokens[-1]
                    if tok.markup == "$" and not _is_valid_inline_math(tok.content):
                        state.tokens.pop()
                        state.pos = pos_before
                        return False
                return True

            rule.fn = _guarded
            break

    # Emit valid HTML5 `<span class="math block">` for inline `$$…$$` so `<p>` is never broken.
    def _render_inline_double(self, tokens, idx, opts, env):
        return f'<span class="math block">{escape(str(tokens[idx].content).strip())}</span>'

    md.add_render_rule("math_inline_double", _render_inline_double)
    return md


_md = _make_md("commonmark", {"html": False})
_md_plain = _make_md("zero")  # math only: titles/abstracts are not markdown

# LaTeX backslashes the LLM left unescaped in its JSON decode to control chars: `\text` -> TAB + "ext".
_CONTROL_TEX = {"\b": "\\b", "\t": "\\t", "\f": "\\f", "\r": "\\r"}

# Known KaTeX math commands that LLMs occasionally emit without `$…$` delimiters.
_KNOWN_TEX_CMDS = (
    "alpha|beta|gamma|delta|epsilon|varepsilon|zeta|eta|theta|vartheta|iota|kappa|lambda|mu|nu|xi|pi|rho|"
    "sigma|tau|upsilon|phi|varphi|chi|psi|omega|"
    "Gamma|Delta|Theta|Lambda|Xi|Pi|Sigma|Phi|Psi|Omega|"
    "times|cdot|pm|approx|neq|ne|leq|le|geq|ge|rightarrow|leftarrow|leftrightarrow|to|downarrow|uparrow|"
    "mid|in|subset|infty|ell|sim|sum|prod|frac|sqrt|log|exp|min|max|arg|"
    "text|mathbf|mathcal|mathbb|mathrm|hat|tilde|bar"
)
_BARE_GREEK_OR_ARROW = (
    "alpha|beta|gamma|delta|epsilon|varepsilon|zeta|eta|theta|vartheta|iota|kappa|lambda|mu|nu|xi|pi|rho|"
    "sigma|tau|upsilon|phi|varphi|chi|psi|omega|"
    "Gamma|Delta|Theta|Lambda|Xi|Pi|Sigma|Phi|Psi|Omega|"
    "rightarrow|leftarrow|leftrightarrow|downarrow|uparrow|times|approx|leq|le|geq|ge|neq"
)
_PAREN_TEX_RE = re.compile(
    rf"\(([^()\n$]*?(?:(?<![A-Za-z0-9])\\(?:{_KNOWN_TEX_CMDS})\b|[A-Za-z][A-Za-z0-9]*[_^]\{{[^{{}}]+\}})[^()\n$]*?)\)"
)
_BARE_TOKEN_RE = re.compile(
    rf"(?<![A-Za-z0-9\\$])(\\(?:{_BARE_GREEK_OR_ARROW})\b(?:[_^](?:\{{[^{{}}]+\}}|[A-Za-z0-9]))?)"
)
_HREF_RE = re.compile(r"\$?\\href\{([^{}]+)\}\{([^{}]+)\}\$?")
_SPLIT_CODE_MATH_RE = re.compile(r"(```[\s\S]*?```|`[^`\n]+`|\$\$[\s\S]*?\$\$|\$[^$\n]+?\$)")

_GREEK_PLAIN: dict[str, str] = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "θ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ",
    "sigma": "σ", "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ",
    "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π",
    "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "times": "×", "cdot": "·", "pm": "±", "approx": "≈", "neq": "≠", "ne": "≠",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥",
    "rightarrow": "→", "to": "→", "leftarrow": "←", "leftrightarrow": "↔",
    "downarrow": "↓", "uparrow": "↑", "mid": "|", "in": "∈", "subset": "⊂",
    "infty": "∞", "ell": "ℓ", "sim": "~",
}
_GREEK_PLAIN_RE = re.compile(r"\\(" + "|".join(sorted(_GREEK_PLAIN, key=len, reverse=True)) + r")\b")


def _normalize_math_body(body: str) -> str:
    """Fix common KaTeX issues inside a math span: control chars, unescaped %, en-dash."""
    body = re.sub(r"[\b\t\f\r](?=[A-Za-z])", lambda c: _CONTROL_TEX[c.group()], body)
    body = re.sub(r"(?<!\\)%", r"\\%", body)
    body = body.replace("\u2013", r"\text{--}")
    return body


_LATEX_PAREN_MATH_RE = re.compile(r"\\\(([^\n]+?)\\\)")
_LATEX_BRACKET_MATH_RE = re.compile(r"\\\[([\s\S]+?)\\\]")


def _wrap_bare_tex(segment: str) -> str:
    """Normalize `\(...\)`/`\[...\]` and wrap obvious bare TeX outside existing math/code spans."""
    segment = _LATEX_BRACKET_MATH_RE.sub(lambda m: f"$${_normalize_math_body(m.group(1).strip())}$$", segment)
    segment = _LATEX_PAREN_MATH_RE.sub(lambda m: f"${_normalize_math_body(m.group(1).strip())}$", segment)

    def _paren_sub(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        if not inner or _VIET_RE.search(inner) or _PROSE_PAIR_RE.search(inner):
            return m.group(0)
        # Skip mixed prose lists like `(EVA, \tau-Voice, BFCL)` — let `_BARE_TOKEN_RE` wrap just `\tau`.
        if "," in inner and re.search(r"[A-Za-z]{3,}", _TEX_TEXT_CMD_RE.sub("", inner)) and "=" not in inner:
            return m.group(0)
        if re.search(r"-[A-Za-z]{2,}", inner):
            return m.group(0)
        return f"(${_normalize_math_body(inner)}$)"

    out = _PAREN_TEX_RE.sub(_paren_sub, segment)
    # Now wrap standalone bare Greek/arrow commands like `\tau-Voice` or `(EVA, \tau-Voice)`.
    parts = re.split(r"(\$[^$\n]+?\$)", out)
    for i in range(0, len(parts), 2):
        parts[i] = _BARE_TOKEN_RE.sub(lambda m: f"${m.group(1)}$", parts[i])
    return "".join(parts)


def repair_tex(text: str) -> str:
    """Undo JSON-escaping damage, normalize `%`/en-dash inside math, and wrap bare TeX."""
    if not text:
        return ""
    if re.search(r"\\\\[A-Za-z]", text):  # escaped twice: `\\pi` for `\pi`, literal `\n` for line breaks
        text = re.sub(r"(?<!\\)\\n", "\n", text)
        text = re.sub(r"\\\\(?=[A-Za-z])", r"\\", text)

    parts = _SPLIT_CODE_MATH_RE.split(text)
    for i, part in enumerate(parts):
        if not part:
            continue
        if part.startswith("`"):
            continue
        if part.startswith("$$") and part.endswith("$$") and len(part) > 4:
            parts[i] = "$$" + _normalize_math_body(part[2:-2]) + "$$"
        elif part.startswith("$") and part.endswith("$") and len(part) > 2:
            inner = part[1:-1]
            # Only normalize real math spans; leave currency `$0.8 ... (~$` untouched.
            if _is_valid_inline_math(inner):
                parts[i] = "$" + _normalize_math_body(inner) + "$"
        else:
            parts[i] = _wrap_bare_tex(part)
    return "".join(parts)


def _href_to_markdown(text: str) -> str:
    def _sub(m: re.Match[str]) -> str:
        url, label = m.group(1).strip(), m.group(2).strip()
        return f"[{label}]({url})" if safe_url(url) != "#" else label

    return _HREF_RE.sub(_sub, text)


def markdown(text: str) -> Markup:
    repaired = repair_tex(_href_to_markdown(text or ""))
    return Markup(_md.render(repaired))


def inline_md(text: str) -> Markup:
    """Inline Markdown (bold, italic, inline code, links) + KaTeX math without block `<p>` tags."""
    repaired = repair_tex(_href_to_markdown(text or ""))
    return Markup(_md.renderInline(repaired))


def tex(text: str) -> Markup:
    """Plain text (HTML-escaped) with inline `$…$` math marked up for KaTeX and safe `\href` links."""
    raw = text or ""
    if "\\href{" not in raw:
        return Markup(_md_plain.renderInline(repair_tex(raw)))
    out: list[str] = []
    pos = 0
    for m in _HREF_RE.finditer(raw):
        if m.start() > pos:
            out.append(_md_plain.renderInline(repair_tex(raw[pos:m.start()])))
        url, label = m.group(1).strip(), m.group(2).strip()
        if safe_url(url) != "#":
            out.append(f'<a class="inline-link" href="{escape(url)}" target="_blank" rel="noopener">{escape(label)}</a>')
        else:
            out.append(str(escape(label)))
        pos = m.end()
    if pos < len(raw):
        out.append(_md_plain.renderInline(repair_tex(raw[pos:])))
    return Markup("".join(out))


def _tex_expr_to_plain(expr: str) -> str:
    s = _HREF_RE.sub(lambda m: m.group(2).strip(), expr)
    s = _TEX_TEXT_CMD_RE.sub(lambda m: m.group(0).split("{", 1)[1][:-1], s)
    s = _GREEK_PLAIN_RE.sub(lambda m: _GREEK_PLAIN[m.group(1)], s)
    s = s.replace(r"\%", "%").replace(r"\_", "_").replace(r"\|", "|").replace(r"\,", " ")
    s = s.replace(r"\left", "").replace(r"\right", "").replace("--", "–")
    s = re.sub(r"[{}]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def caption_text(segments: list[list[str]], limit: int = 250) -> str:
    """A figure caption as plain text for `alt`, with formulas made readable."""
    # The "{}" ends a command name before "_" or "^", so `\lambda_S` still reads as λ_S.
    text = "".join(
        _tex_expr_to_plain(re.sub(r"(?<!\\)(?=[_^])", "{}", value)) if kind == "math" else value
        for kind, value in segments
    )
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def plain_tex(text: str) -> str:
    """Convert inline `$…$` / TeX commands to readable Unicode plain text for `<title>`, SVG tooltips, and search."""
    repaired = repair_tex(_HREF_RE.sub(lambda m: m.group(2).strip(), text or ""))
    parts = _SPLIT_CODE_MATH_RE.split(repaired)
    out: list[str] = []
    for part in parts:
        if not part:
            continue
        if part.startswith("$$") and part.endswith("$$") and len(part) > 4:
            out.append(_tex_expr_to_plain(part[2:-2]))
        elif part.startswith("$") and part.endswith("$") and len(part) > 2 and _is_valid_inline_math(part[1:-1]):
            out.append(_tex_expr_to_plain(part[1:-1]))
        else:
            cleaned = re.sub(r"\*\*([^*\n]+?)\*\*", r"\1", part)
            cleaned = re.sub(r"`([^`\n]+?)`", r"\1", cleaned)
            out.append(cleaned)
    return "".join(out)



TOPIC_DISPLAY_ALIASES: dict[str, str] = {
    "Voice Agent": "Voice & Duplex",
}


def topic_label(name: str | None) -> str:
    """UI display label for a topic key; keeps YAML keys, data values, and CSS slugs unchanged."""
    raw = (name or "").strip()
    return TOPIC_DISPLAY_ALIASES.get(raw, raw)


def slug(item_id: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:60]
    return f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:6]}"


def fmt_date(value: str | None) -> str:
    return datetime.fromisoformat(value).strftime("%b %-d, %Y") if value else ""


def safe_url(value: str | None) -> str:
    """Links come from third-party feeds: only http(s) may reach an href."""
    return value if value and re.match(r"https?://", value, re.I) else "#"


def split_inline_subheadings(text: str) -> str:
    """Break dense LLM paragraphs at sentence-boundary bold subheadings without touching math/code."""
    if not text:
        return ""
    out_lines: list[str] = []
    for line in text.split("\n"):
        stripped = line.lstrip()
        if len(stripped) < 220 or stripped.startswith(("- ", "* ", "> ", "#")) or re.match(r"^\d+\.\s", stripped):
            out_lines.append(line)
            continue
        parts = _SPLIT_CODE_MATH_RE.split(line)
        for i, part in enumerate(parts):
            if not part or part.startswith(("`", "$")):
                continue
            parts[i] = _INLINE_SUBHEAD_RE.sub(r"\1\n\n", part)
        out_lines.append("".join(parts))
    return "\n".join(out_lines)


def build_search_text(item: dict, *, include_meta: bool = True, max_summary_chars: int = 1150) -> str:
    """Plain, TeX-cleaned text for client-side search (metadata + Vietnamese summary & benchmarks)."""
    summary = item.get("summary") or {}
    chunks: list[str] = []
    for key in ("tldr", "results", "setup", "takeaways", "method"):
        val = summary.get(key)
        if not val:
            continue
        raw = " ".join(val) if isinstance(val, list) else str(val)
        cleaned = re.sub(r"\s+", " ", plain_tex(raw)).strip()
        if cleaned:
            chunks.append(cleaned)
    summary_blob = " ".join(chunks)[:max_summary_chars].strip()
    if not include_meta:
        return summary_blob
    parts = [
        plain_tex(item.get("title") or ""),
        " ".join(item.get("authors") or []),
        " ".join(item.get("sources") or []),
        item.get("topic") or "",
        topic_label(item.get("topic")),
        KIND_LABEL.get(item.get("kind", ""), item.get("kind", "")),
        item.get("week") or "",
        summary_blob,
    ]
    return re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip().lower()


def split_telemetry(stats: dict[str, int] | None) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Group collector telemetry into readable Raw Sources vs Pipeline Funnel lists."""
    sources: list[tuple[str, int]] = []
    funnel: list[tuple[str, int]] = []
    for k, v in (stats or {}).items():
        if k.startswith("crawled · "):
            raw = k.removeprefix("crawled · ").strip()
            sources.append((TELEMETRY_SOURCE_LABELS.get(raw, raw), v))
        else:
            funnel.append((TELEMETRY_FUNNEL_LABELS.get(k, k), v))
    return sources, funnel


def _sections(summary: dict) -> list[dict]:
    out = []
    for key, title, icon_name, primary in SECTIONS:
        value = summary.get(key)
        if not value:
            continue
        body = "\n".join(f"- {r}" for r in value) if isinstance(value, list) else split_inline_subheadings(value)
        out.append({"key": key, "title": title, "icon": icon_name, "primary": primary, "body": body})
    return out


def ranking_basis(row: dict) -> str:
    """What the scores were computed from. Runs before full-text ranking have no `fulltext` key."""
    if row.get("fulltext"):
        return "full-text analysis"
    if "fulltext" in row:
        return "abstract only (full text unavailable)"
    return "abstract + signals (earlier pipeline)"


def fulltext_note(items: list[dict]) -> str:
    """Feed header: how many items were actually scored on their full text."""
    full = sum(bool(i.get("fulltext")) for i in items)
    return f"{full} of {len(items)} items analyzed and scored on their full text."


def window_days(run: dict) -> int:
    return (datetime.fromisoformat(run["generated_at"]) - datetime.fromisoformat(run["since"])).days


def collect_items(runs: list[dict]) -> list[dict]:
    """Latest occurrence of every item across runs (runs come newest first)."""
    seen: dict[str, dict] = {}
    for run in runs:
        ranked = sorted((r for r in run["items"] if r["rank"]), key=lambda r: r["rank"])
        labels = dict(zip((r["id"] for r in ranked), rank_labels([r["total"] for r in ranked])))
        for row in run["items"]:
            if row["id"] in seen:
                if row.get("featured") and not seen[row["id"]].get("featured"):
                    seen[row["id"]]["featured"] = True
                    if row.get("featured_label"):
                        seen[row["id"]]["featured_label"] = str(row["featured_label"])
                continue
            item = dict(row)
            item["week"] = run["week"]
            item["rank_label"] = labels.get(row["id"])
            # A reused analysis was produced by an earlier week's run.
            item["analyzed_week"] = row.get("analyzed_week") or run["week"]
            item["analyzed_at"] = run["generated_at"] if item["analyzed_week"] == run["week"] else None
            item["slug"] = slug(row["id"])
            item["sections"] = _sections(row["summary"]) if row.get("summary") else []
            item["basis"] = ranking_basis(row)
            item["featured"] = bool(row.get("featured", False))
            item["featured_label"] = str(row.get("featured_label") or "Featured · Deep dive")
            raw_report = row.get("report_url")
            item["report_url"] = raw_report if raw_report and safe_url(raw_report) != "#" else None
            seen_m = {row.get("url")}
            model_links: list[str] = []
            for murl in (row.get("model_url"), *(row.get("extra_model_urls") or ())):
                if murl and murl not in seen_m and safe_url(murl) != "#":
                    model_links.append(murl)
                    seen_m.add(murl)
            item["model_url"] = model_links[0] if model_links else None
            item["extra_model_urls"] = model_links[1:]
            item["model_links"] = model_links
            item["search_text"] = build_search_text(item, include_meta=True, max_summary_chars=1150)
            seen[row["id"]] = item
    return list(seen.values())


def _site_public_url(repo_url: str) -> str:
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git|/)?$", (repo_url or "").strip(), re.I)
    if m:
        return f"https://{m.group(1)}.github.io/{m.group(2)}"
    return ""


class Site:
    def __init__(self, cfg: Config, root: Path, out: Path, *, refresh_citations: bool = False,
                 refresh_figures: bool = False):
        self.cfg, self.root, self.out = cfg, root, out
        self.runs = load_runs(root / "data")
        for run in self.runs:
            run["window_days"] = window_days(run)
        self.items = collect_items(self.runs)
        analysed = [row for run in self.runs for row in run["items"]]
        for run in self.runs:
            # Data files written before unread items were kept have no such key.
            run["unread"] = without_analysed(run.get("unread", []), analysed)
        self.votes = load_votes(root)
        self.episodes = load_episodes(root, audio_bases(cfg))
        self._apply_preference()
        self.public_url = _site_public_url((cfg.site or {}).get("repo_url", ""))

        cache_path = root / "state" / "citations.json"
        if refresh_citations:
            citations_cache = fetch_openalex_citations([i["id"] for i in self.items], cache_path)
        else:
            citations_cache = load_citation_cache(cache_path)

        figure_path = root / "state" / "figures.json"
        if refresh_figures:
            figure_cache = refresh_figure_cache([i["id"] for i in self.items], figure_path)
        else:
            figure_cache = load_figure_cache(figure_path)
        for item in self.items:
            item["figures"] = figures_for(figure_cache, item["id"])
            for figure in item["figures"]:
                figure["alt"] = caption_text(figure["caption"]) or f"Figure from {plain_tex(item['title'])}"

        self.related_by_id, self.graph_payload = enrich_items_and_build_graph(
            self.items, citations_cache, list(cfg.topics), plain_tex, topic_label_fn=topic_label
        )
        self.trends = build_trends(self.runs, self.items, list(cfg.topics), plain_tex)
        for item in self.items:
            item["related"] = self.related_by_id.get(item["id"], [])
            item["bibtex"] = bibtex_entry(item, plain_tex)
            item["brief"] = markdown_brief(item, plain_tex, self.public_url, topic_label_fn=topic_label)
        self.env = Environment(
            loader=FileSystemLoader(HERE / "templates"),
            autoescape=select_autoescape(["html"]),
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.env.filters.update(markdown=markdown, inline_md=inline_md, tex=tex, plain_tex=plain_tex, date=fmt_date, url=safe_url, topic_label=topic_label)
        asset_v = {
            p.name: hashlib.sha1(p.read_bytes()).hexdigest()[:8]
            for p in (HERE / "static").iterdir()
            if p.is_file()
        }
        data_sig = "|".join(f"{r['week']}:{r.get('generated_at', '')}:{len(r.get('items') or [])}" for r in self.runs)
        data_v = hashlib.sha1(f"{data_sig}|{len(self.items)}|{self.graph_payload['meta']['edge_count']}".encode()).hexdigest()[:8]
        self.env.globals.update(
            icon=icon, radar=radar_svg, topic_label=topic_label, cfg=cfg, site=cfg.site, nav=NAV, criteria=CRITERIA,
            kind_label=KIND_LABEL, excerpt_label=EXCERPT_LABEL,
            source_scope_fallback=SOURCE_SCOPE_FALLBACK,
            asset_v=asset_v,
            data_v=data_v,
            latest_week=self.runs[0]["week"] if self.runs else None,
            total_items_count=len(self.items),
            total_weeks_count=len(self.runs),
            fit_active=self.fit_active,
            has_podcast=bool(self.episodes),
            blind=False,
        )

    def _apply_preference(self) -> None:
        """Set `fit` on every item and unread row; None while there are too few votes."""
        model = load_preference(self.root, self.runs)
        rows = [*self.items, *(row for run in self.runs for row in run["unread"])]
        fit = model.score({r["id"]: document(r["title"], r.get("abstract")) for r in rows}) if model else {}
        for row in rows:
            row["fit"] = fit.get(row["id"])
        self.fit_active = model is not None
        for run in self.runs:
            if self.fit_active:  # like every other ranking, fit only orders items of equal promise
                run["unread"] = sorted(run["unread"], key=lambda r: (-r["promise"], -r["fit"], r["id"]))

    def page(self, template: str, dest: str, active: str | None, **ctx) -> None:
        depth = dest.count("/")
        html = self.env.get_template(template).render(base="../" * depth, active=active, **ctx)
        path = self.out / dest
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8")

    def build(self) -> None:
        if self.out.exists():
            shutil.rmtree(self.out)
        (self.out / "assets").mkdir(parents=True)
        for asset in (HERE / "static").iterdir():
            shutil.copy(asset, self.out / "assets" / asset.name)
        (self.out / ".nojekyll").write_text("")

        by_id = {i["id"]: i for i in self.items}
        podcast_band = self._build_podcast(by_id)  # first: a failure there changes what every page shows
        latest = self.runs[0] if self.runs else None
        latest_top = [by_id[r["id"]] for r in latest["items"] if r["rank"]] if latest else []
        def _run_featured(run_obj: dict | None) -> list[dict]:
            if not run_obj:
                return []
            return [
                {
                    **by_id[r["id"]],
                    "featured": True,
                    "featured_label": str(r.get("featured_label") or by_id[r["id"]].get("featured_label") or "Featured · Deep dive"),
                }
                for r in run_obj["items"]
                if r.get("featured")
            ]

        latest_featured = _run_featured(latest)

        def _topic_counts(rows: list[dict]) -> list[tuple[str, int]]:
            counts: dict[str, int] = {}
            for r in rows:
                t = r.get("topic") or "Other"
                counts[t] = counts.get(t, 0) + 1
            order = list(self.cfg.topics)
            return sorted(counts.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else 99, -kv[1]))

        feed = sorted(self.items, key=lambda i: (i["week"], i["total"]), reverse=True)
        feed_topic_pairs = _topic_counts(feed)
        feed_topic_counts = dict(feed_topic_pairs)
        feed_topics = list(self.cfg.topics) + [t for t, _ in feed_topic_pairs if t not in self.cfg.topics]
        feed_weeks = [r["week"] for r in self.runs]

        # Static search index for the Cmd/Ctrl+K command palette.
        search_index = [
            {
                "slug": i["slug"],
                "title": plain_tex(i["title"]),
                "topic": topic_label(i.get("topic")),
                "topic_key": i.get("topic") or "",
                "kind": KIND_LABEL.get(i["kind"], i["kind"]),
                "week": i["week"],
                "total": round(float(i["total"]), 1),
                "rank": i.get("rank_label"),
                "featured": bool(i.get("featured")),
                "authors": ", ".join((i.get("authors") or [])[:4]),
                "search": build_search_text(i, include_meta=False, max_summary_chars=1150),
            }
            for i in feed
        ]
        (self.out / "assets" / "search-index.json").write_text(
            json.dumps(search_index, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

        # Static graph + compare payloads for graph.html and compare.html.
        (self.out / "assets" / "graph.json").write_text(
            json.dumps(self.graph_payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        compare_index = [
            {
                "slug": i["slug"],
                "id": i["id"],
                "title": plain_tex(i["title"]),
                "topic": i.get("topic") or "",
                "topic_label": topic_label(i.get("topic")),
                "kind": KIND_LABEL.get(i["kind"], i["kind"]),
                "week": i["week"],
                "published": fmt_date(i.get("published") or i.get("found")),
                "total": round(float(i["total"]), 1),
                "rank": i.get("rank_label"),
                "scores": i.get("scores") or {},
                "reasons": {k: plain_tex(v) for k, v in (i.get("reasons") or {}).items()},
                "authors": ", ".join((i.get("authors") or [])[:5]) + (f" +{len(i.get('authors') or []) - 5}" if len(i.get("authors") or []) > 5 else ""),
                "url": safe_url(i.get("url")),
                "pdf_url": safe_url(i.get("pdf_url")) if i.get("pdf_url") else "",
                "report_url": safe_url(i.get("report_url")) if (i.get("report_url") and i.get("report_url") != i.get("url") and i.get("report_url") != i.get("pdf_url")) else "",
                "code_url": safe_url(i.get("code_url")) if (i.get("code_url") and i.get("code_url") != i.get("url")) else "",
                "model_url": safe_url(i["model_links"][0]) if i.get("model_links") else "",
                "extra_model_urls": [safe_url(u) for u in (i.get("model_links") or ())[1:]],
                "has_code": bool(i.get("has_code")),
                "tags": i.get("all_tags") or [],
                "tldr": clean_excerpt(plain_tex((i.get("summary") or {}).get("tldr") or ""), 600),
                "method": clean_excerpt(plain_tex(str((i.get("summary") or {}).get("method") or "")), 680),
                "setup": clean_excerpt(plain_tex(str((i.get("summary") or {}).get("setup") or "")), 520),
                "results": [clean_excerpt(plain_tex(str(r)), 420) for r in ((i.get("summary") or {}).get("results") or [])[:4]] if isinstance((i.get("summary") or {}).get("results"), list) else [clean_excerpt(plain_tex(str((i.get("summary") or {}).get("results") or "")), 520)],
                "strengths": [clean_excerpt(plain_tex(str(s)), 260) for s in ((i.get("summary") or {}).get("strengths") or [])[:4]],
                "weaknesses": [clean_excerpt(plain_tex(str(w)), 260) for w in ((i.get("summary") or {}).get("weaknesses") or [])[:4]],
                "limitations": clean_excerpt(plain_tex(str((i.get("summary") or {}).get("limitations") or "")), 420),
                "takeaways": clean_excerpt(plain_tex(str((i.get("summary") or {}).get("takeaways") or "")), 420),
            }
            for i in feed
        ]
        (self.out / "assets" / "compare-index.json").write_text(
            json.dumps(compare_index, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

        # What this build received, as id -> [vote, blind]: the browser counts a vote as sent only once
        # it shows up here.
        (self.out / "assets" / "votes.json").write_text(
            json.dumps(
                {item_id: [record["vote"], int(record.get("blind", False))] for item_id, record in sorted(self.votes.items())},
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )

        # Static RSS 2.0 feed of weekly top ranked papers.
        (self.out / "feed.xml").write_text(
            build_rss_xml((self.cfg.site or {}).get("title", "Research Monitor"), self.public_url, self.runs, by_id, plain_tex, topic_label_fn=topic_label),
            encoding="utf-8",
        )

        lead_by_week: dict[str, dict] = {}
        top3_by_week: dict[str, list[dict]] = {}
        topic_counts_by_week: dict[str, list[tuple[str, int]]] = {}
        for run in self.runs:
            ranked_rows = [by_id[r["id"]] for r in run["items"] if r["rank"]]
            if ranked_rows:
                lead_by_week[run["week"]] = ranked_rows[0]
            top3_by_week[run["week"]] = ranked_rows[:3]
            topic_counts_by_week[run["week"]] = _topic_counts(ranked_rows)

        latest_items = [by_id[r["id"]] for r in latest["items"]] if latest else []
        self.page("dashboard.html", "index.html", "Dashboard", podcast_band=podcast_band,
                  run=latest, top=latest_top,
                  featured=latest_featured, suggested=suggestions(latest_items, self.votes),
                  topic_counts=_topic_counts(latest_top),
                  total_items=len(self.items), total_weeks=len(self.runs))
        tag_counts: dict[str, int] = {}
        for it in feed:
            for tg in it.get("all_tags", []):
                tag_counts[tg] = tag_counts.get(tg, 0) + 1
        feed_tags = sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))

        self.page("feed.html", "feed.html", "Research Feed", items=feed, fulltext_note=fulltext_note(feed),
                  topics=feed_topics, topic_counts=feed_topic_counts,
                  weeks=feed_weeks, kinds=sorted({i["kind"] for i in feed}),
                  feed_tags=feed_tags)

        # Group items per week in reading order (ranked top first, then unranked by score) for Prev/Next pager.
        items_by_week: dict[str, list[dict]] = {}
        for it in self.items:
            items_by_week.setdefault(it["week"], []).append(it)
        neighbors: dict[str, tuple[dict | None, dict | None]] = {}
        for week_items in items_by_week.values():
            week_items.sort(key=lambda i: (0 if i.get("rank") is not None else 1, i.get("rank") or 9999, -float(i["total"]), i["slug"]))
            for idx, it in enumerate(week_items):
                prev_it = week_items[idx - 1] if idx > 0 else None
                next_it = week_items[idx + 1] if idx + 1 < len(week_items) else None
                neighbors[it["id"]] = (prev_it, next_it)

        for item in self.items:
            prev_item, next_item = neighbors.get(item["id"], (None, None))
            self.page("paper.html", f"items/{item['slug']}.html", "Research Feed", item=item,
                      prev_item=prev_item, next_item=next_item)
        self.page("digest_index.html", "digest.html", "Digest", runs=self.runs,
                  lead_by_week=lead_by_week, top3_by_week=top3_by_week,
                  topic_counts_by_week=topic_counts_by_week)
        for idx, run in enumerate(self.runs):
            # Published items are never re-crawled (state/seen.json), so their latest occurrence is this run.
            top = [by_id[r["id"]] for r in run["items"] if r["rank"]]
            featured = _run_featured(run)
            telemetry_sources, telemetry_funnel = split_telemetry(run.get("stats"))
            newer_week = self.runs[idx - 1]["week"] if idx > 0 else None
            older_week = self.runs[idx + 1]["week"] if idx + 1 < len(self.runs) else None
            self.page("digest_week.html", f"digest/{run['week']}.html", "Digest", run=run, top=top,
                      featured=featured,
                      topic_counts=_topic_counts(top), is_latest=(idx == 0),
                      newer_week=newer_week, older_week=older_week,
                      telemetry_sources=telemetry_sources, telemetry_funnel=telemetry_funnel)
        starter = starter_items(self.root, self.items, list(self.cfg.topics))
        weekly = weekly_vote_items(latest["week"], latest_items, latest["unread"]) if latest else []
        self.page("vote.html", "vote.html", "Vote", blind=True,
                  vote_sets=[
                      ("starter", "Bộ khởi đầu", [blind_card(r) for r in starter]),
                      ("week", f"Tuần {latest['week']}" if latest else "Tuần này", [blind_card(r) for r in weekly]),
                  ])
        self.page("trends.html", "trends.html", "Trends", trends=self.trends)
        self.page("graph.html", "graph.html", "Research Graph", graph_meta=self.graph_payload["meta"])
        default_compare = [i["slug"] for i in latest_top[:3]] if latest_top else [i["slug"] for i in feed[:3]]
        self.page("compare.html", "compare.html", "Compare",
                  default_compare=default_compare,
                  latest_top=latest_top[:6],
                  total_items=len(self.items))
        self.page("settings.html", "settings.html", "Settings")

    def _build_podcast(self, by_id: dict[str, dict]) -> Markup | None:
        """Write podcast.html, one page per week and podcast.xml; return the home page's player band.

        All podcast rendering happens here, before any page of the digest. If any of it fails, the
        files written so far are removed and the site is built as if there were no episode.
        """
        if not self.episodes:
            return None
        try:
            episodes = [episode_view(e, by_id) for e in self.episodes]
            others = [{"week": e["week"], "minutes": e["minutes"]} for e in episodes]
            self.page("podcast.html", "podcast.html", "Podcast", episode=episodes[0], others=others[1:])
            for episode in episodes:
                self.page("podcast.html", f"podcast/{episode['week']}.html", "Podcast", episode=episode,
                          others=[o for o in others if o["week"] != episode["week"]])
            (self.out / "podcast.xml").write_text(
                build_podcast_xml((self.cfg.site or {}).get("title", "Research Monitor"), self.public_url,
                                  self.episodes, plain_tex),
                encoding="utf-8",
            )
            # Not under static/: a site without episodes must not carry it.
            shutil.copy(HERE / COVER_NAME, self.out / "assets" / COVER_NAME)
            return Markup(self.env.get_template("_podcast_band.html").render(base="", podcast=episodes[0]))
        except Exception:  # noqa: BLE001 - the digest site never depends on the podcast
            log.warning("leaving the podcast out of this build", exc_info=True)
            self.env.globals["has_podcast"] = False
            shutil.rmtree(self.out / "podcast", ignore_errors=True)
            for name in ("podcast.html", "podcast.xml", f"assets/{COVER_NAME}"):
                (self.out / name).unlink(missing_ok=True)
            return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weekly-site", description="Build the static web UI")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, help="output dir (default: <root>/docs)")
    parser.add_argument("--refresh-citations", action="store_true", help="Refresh OpenAlex citation cache before building")
    parser.add_argument("--refresh-figures", action="store_true",
                        help="Fetch arXiv figure previews into state/figures.json before building")
    args = parser.parse_args(argv)
    cfg = load_config(args.root / "config.yaml")
    site = Site(cfg, args.root, args.out or args.root / "docs", refresh_citations=args.refresh_citations,
                refresh_figures=args.refresh_figures)
    site.build()
    print(f"built {len(site.items)} item pages from {len(site.runs)} runs -> {site.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Build the static web UI (docs/) from data/*.json. Served by GitHub Pages from main:/docs."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markdown_it import MarkdownIt
from markupsafe import Markup
from mdit_py_plugins.dollarmath import dollarmath_plugin

from ..config import Config, load_config
from ..models import CRITERIA
from ..ranking import rank_labels
from ..store import load_runs
from .icons import icon
from .radar import radar_svg

HERE = Path(__file__).parent
KIND_LABEL = {"paper": "Paper", "blog": "Blog", "repo": "Repo", "model": "Model"}
EXCERPT_LABEL = {"paper": "abstract", "blog": "feed excerpt", "repo": "README excerpt", "model": "model card excerpt"}

NAV = [  # (label, icon, page or None when the feature does not exist yet)
    ("Dashboard", "layout-grid", "index.html"),
    ("Research Feed", "newspaper", "feed.html"),
    ("Trends", "trending-up", None),
    ("Research Graph", "network", None),
    ("Compare", "git-compare", None),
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

# `$…$` / `$$…$$` become escaped `.math` spans/divs (TeX kept out of emphasis parsing); app.js renders them
# with KaTeX. No space just inside the delimiters, so "$5 to $10" stays text. `allow_digits` stays on: the
# plugin's digit check reads `src[-1]` at position 0 and drops math opening a paragraph that ends in a digit.
_MATH = {"allow_space": False, "allow_digits": True}
_md = MarkdownIt("commonmark", {"html": False}).use(dollarmath_plugin, **_MATH)
_md_plain = MarkdownIt("zero").use(dollarmath_plugin, **_MATH)  # math only: titles/abstracts are not markdown

# LaTeX backslashes the LLM left unescaped in its JSON decode to control chars: `\text` -> TAB + "ext".
_CONTROL_TEX = {"\b": "\\b", "\t": "\\t", "\f": "\\f", "\r": "\\r"}


def repair_tex(text: str) -> str:
    """Undo JSON-escaping damage to stored LaTeX so KaTeX gets the TeX the model meant."""
    text = re.sub(
        r"\$[^$]+\$",
        lambda m: re.sub(r"[\b\t\f\r](?=[A-Za-z])", lambda c: _CONTROL_TEX[c.group()], m.group()),
        text,
    )
    if re.search(r"\\\\[A-Za-z]", text):  # escaped twice: `\\pi` for `\pi`, literal `\n` for line breaks
        text = re.sub(r"(?<!\\)\\n", "\n", text)
        text = re.sub(r"\\\\(?=[A-Za-z])", r"\\", text)
    return text


def markdown(text: str) -> Markup:
    return Markup(_md.render(repair_tex(text or "")))


def tex(text: str) -> Markup:
    """Plain text (HTML-escaped) with inline `$…$` math marked up for KaTeX."""
    return Markup(_md_plain.renderInline(repair_tex(text or "")))


def slug(item_id: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:60]
    return f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:6]}"


def fmt_date(value: str | None) -> str:
    return datetime.fromisoformat(value).strftime("%b %-d, %Y") if value else ""


def safe_url(value: str | None) -> str:
    """Links come from third-party feeds: only http(s) may reach an href."""
    return value if value and re.match(r"https?://", value, re.I) else "#"


def _sections(summary: dict) -> list[dict]:
    out = []
    for key, title, icon_name, primary in SECTIONS:
        value = summary.get(key)
        if not value:
            continue
        body = "\n".join(f"- {r}" for r in value) if isinstance(value, list) else value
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
            seen[row["id"]] = item
    return list(seen.values())


class Site:
    def __init__(self, cfg: Config, root: Path, out: Path):
        self.cfg, self.root, self.out = cfg, root, out
        self.runs = load_runs(root / "data")
        for run in self.runs:
            run["window_days"] = window_days(run)
        self.items = collect_items(self.runs)
        self.env = Environment(
            loader=FileSystemLoader(HERE / "templates"),
            autoescape=select_autoescape(["html"]),
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.env.filters.update(markdown=markdown, tex=tex, date=fmt_date, url=safe_url)
        self.env.globals.update(
            icon=icon, radar=radar_svg, cfg=cfg, site=cfg.site, nav=NAV, criteria=CRITERIA,
            kind_label=KIND_LABEL, excerpt_label=EXCERPT_LABEL,
            latest_week=self.runs[0]["week"] if self.runs else None,
            total_items_count=len(self.items),
            total_weeks_count=len(self.runs),
        )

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
        latest = self.runs[0] if self.runs else None
        latest_top = [by_id[r["id"]] for r in latest["items"] if r["rank"]] if latest else []

        def _topic_counts(rows: list[dict]) -> list[tuple[str, int]]:
            counts: dict[str, int] = {}
            for r in rows:
                t = r.get("topic") or "Other"
                counts[t] = counts.get(t, 0) + 1
            order = list(self.cfg.topics)
            return sorted(counts.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else 99, -kv[1]))

        feed = sorted(self.items, key=lambda i: (i["week"], i["total"]), reverse=True)
        feed_topic_counts = dict(_topic_counts(feed))
        feed_weeks = [r["week"] for r in self.runs]

        # Static search index for the Cmd/Ctrl+K command palette.
        search_index = [
            {
                "slug": i["slug"],
                "title": i["title"],
                "topic": i.get("topic") or "",
                "kind": KIND_LABEL.get(i["kind"], i["kind"]),
                "week": i["week"],
                "total": round(float(i["total"]), 1),
                "rank": i.get("rank_label"),
                "authors": ", ".join((i.get("authors") or [])[:4]),
            }
            for i in feed
        ]
        (self.out / "assets" / "search-index.json").write_text(
            json.dumps(search_index, ensure_ascii=False, separators=(",", ":")),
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

        self.page("dashboard.html", "index.html", "Dashboard", run=latest, top=latest_top,
                  topic_counts=_topic_counts(latest_top),
                  total_items=len(self.items), total_weeks=len(self.runs))
        self.page("feed.html", "feed.html", "Research Feed", items=feed, fulltext_note=fulltext_note(feed),
                  topics=list(self.cfg.topics), topic_counts=feed_topic_counts,
                  weeks=feed_weeks, kinds=sorted({i["kind"] for i in feed}))
        for item in self.items:
            self.page("paper.html", f"items/{item['slug']}.html", "Research Feed", item=item)
        self.page("digest_index.html", "digest.html", "Digest", runs=self.runs,
                  lead_by_week=lead_by_week, top3_by_week=top3_by_week,
                  topic_counts_by_week=topic_counts_by_week)
        for run in self.runs:
            # Published items are never re-crawled (state/seen.json), so their latest occurrence is this run.
            top = [by_id[r["id"]] for r in run["items"] if r["rank"]]
            self.page("digest_week.html", f"digest/{run['week']}.html", "Digest", run=run, top=top,
                      topic_counts=_topic_counts(top))
        self.page("settings.html", "settings.html", "Settings")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weekly-site", description="Build the static web UI")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, help="output dir (default: <root>/docs)")
    args = parser.parse_args(argv)
    cfg = load_config(args.root / "config.yaml")
    site = Site(cfg, args.root, args.out or args.root / "docs")
    site.build()
    print(f"built {len(site.items)} item pages from {len(site.runs)} runs -> {site.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

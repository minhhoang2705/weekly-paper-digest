from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import Literal

Kind = Literal["paper", "blog", "repo", "model"]
CRITERIA = ("novelty", "credibility", "technical", "impact", "evidence")

ARXIV_URL_RE = re.compile(
    r"https?://(?:(?:www\.)?arxiv\.org/(?:abs|pdf|html)/([a-z-]+/\d{7}|\d{4}\.\d{4,5})"
    r"|huggingface\.co/papers/(\d{4}\.\d{4,5}))(?:v\d+)?(?:\.pdf)?(?:[/?#]|$)",
    re.I,
)


def title_key(title: str) -> str:
    """Normalized title used to merge the same work seen via different sources."""
    return re.sub(r"[^a-z0-9]+", "", title.lower())


def arxiv_id_from_url(url: str | None) -> str | None:
    """Normalized arXiv identifier from an arXiv (or HF Papers) URL, without version or `.pdf`."""
    if not url:
        return None
    m = ARXIV_URL_RE.match(url.strip())
    if not m:
        return None
    return (m.group(1) or m.group(2)).lower()


@dataclass
class Item:
    id: str                      # stable identity, e.g. "arxiv:2509.01234", "gh:owner/repo"
    kind: Kind
    title: str
    url: str
    sources: list[str]
    published: datetime | None = None   # original publication / creation date
    found: datetime | None = None       # when the source listed it inside the crawl window
    authors: list[str] = field(default_factory=list)
    abstract: str = ""
    pdf_url: str | None = None
    code_url: str | None = None
    report_url: str | None = None
    model_url: str | None = None
    merged_ids: list[str] = field(default_factory=list)
    merged_titles: list[str] = field(default_factory=list)
    signals: dict[str, int | str | bool] = field(default_factory=dict)

    # Filled by the LLM stages.
    topic: str | None = None
    promise: int = 0
    scores: dict[str, int] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    total: float = 0.0
    summary: dict | None = None
    fulltext_source: str | None = None
    fulltext: bool = False       # analysis (and thus ranking) read the full document
    analyzed_week: str | None = None   # digest week whose run produced the analysis (reused from cache later)

    @property
    def arxiv_id(self) -> str | None:
        return self.id.removeprefix("arxiv:") if self.id.startswith("arxiv:") else None

    def to_json(self) -> dict:
        row = asdict(self)
        for key in ("published", "found"):
            row[key] = row[key].isoformat() if row[key] else None
        return row

    @classmethod
    def from_json(cls, row: dict) -> Item:
        names = {f.name for f in fields(cls)}
        kw = {k: v for k, v in row.items() if k in names}
        for key in ("published", "found"):
            kw[key] = datetime.fromisoformat(kw[key]) if kw.get(key) else None
        for key in ("merged_ids", "merged_titles"):
            if key in kw and kw[key] is None:
                kw[key] = []
        return cls(**kw)

    def merge(self, other: Item) -> None:
        """Absorb metadata from a duplicate of the same work."""
        prev_hf_likes = self.signals.get("hf_likes")
        prev_likes_val = (
            prev_hf_likes if isinstance(prev_hf_likes, (int, float)) and not isinstance(prev_hf_likes, bool) else 0
        )
        other_hf_likes = other.signals.get("hf_likes")
        other_likes_val = (
            other_hf_likes if isinstance(other_hf_likes, (int, float)) and not isinstance(other_hf_likes, bool) else 0
        )

        for s in other.sources:
            if s not in self.sources:
                self.sources.append(s)
        for k, v in other.signals.items():
            cur = self.signals.get(k)
            if (
                cur is not None
                and isinstance(cur, (int, float))
                and not isinstance(cur, bool)
                and isinstance(v, (int, float))
                and not isinstance(v, bool)
            ):
                self.signals[k] = max(cur, v)
            else:
                self.signals.setdefault(k, v)
        if len(other.abstract) > len(self.abstract):
            self.abstract = other.abstract
        self.authors = self.authors or other.authors
        self.pdf_url = self.pdf_url or other.pdf_url
        self.code_url = (
            self.code_url
            or other.code_url
            or (other.url if other.kind == "repo" and other.id.startswith("gh:") else None)
        )
        self.report_url = self.report_url or other.report_url

        incoming_model_url = other.model_url or (other.url if other.kind == "model" else None)
        if incoming_model_url and incoming_model_url != self.url:
            if self.model_url is None or other_likes_val > prev_likes_val:
                self.model_url = incoming_model_url

        for mid in (other.id, *other.merged_ids):
            if mid and mid != self.id and mid not in self.merged_ids:
                self.merged_ids.append(mid)
        self_tk = title_key(self.title)
        for mt in (title_key(other.title), *other.merged_titles):
            if mt and mt != self_tk and mt not in self.merged_titles:
                self.merged_titles.append(mt)

        self.published = self.published or other.published
        self.found = max(filter(None, (self.found, other.found)), default=None)

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import Literal

Kind = Literal["paper", "blog", "repo", "model"]
CRITERIA = ("novelty", "credibility", "technical", "impact", "evidence")


def title_key(title: str) -> str:
    """Normalized title used to merge the same work seen via different sources."""
    return re.sub(r"[^a-z0-9]+", "", title.lower())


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
    background_url: str | None = None   # older report of a release: linked as context, never read or scored
    model_url: str | None = None
    extra_model_urls: list[str] = field(default_factory=list)
    merged_ids: list[str] = field(default_factory=list)
    merged_titles: list[str] = field(default_factory=list)
    signals: dict[str, int | float | str | bool] = field(default_factory=dict)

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

    @property
    def is_release(self) -> bool:
        return self.id.startswith("gh-release:")

    @property
    def judged_on_notes(self) -> bool:
        """A release without a recent report: only what the release itself adds may be scored."""
        return self.is_release and not self.report_url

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
        for key in ("extra_model_urls", "merged_ids", "merged_titles"):
            if key in kw and kw[key] is None:
                kw[key] = []
        return cls(**kw)

    def merge(self, other: Item) -> None:
        """Absorb metadata from a duplicate of the same work."""
        self_likes = int(self.signals.get("hf_likes") or 0)
        other_likes = int(other.signals.get("hf_likes") or 0)
        self_official = bool(self.code_url) and not self.signals.get("pwc_code")
        other_official = bool(other.code_url) and not other.signals.get("pwc_code")
        for s in other.sources:
            if s not in self.sources:
                self.sources.append(s)
        for k, v in other.signals.items():
            if k in self.signals:
                old = self.signals[k]
                if (
                    isinstance(old, (int, float))
                    and not isinstance(old, bool)
                    and isinstance(v, (int, float))
                    and not isinstance(v, bool)
                ):
                    self.signals[k] = max(old, v)
            else:
                self.signals[k] = v
        if self_official or other_official:
            self.signals.pop("pwc_code", None)
        if len(other.abstract) > len(self.abstract):
            self.abstract = other.abstract
        self.authors = self.authors or other.authors
        self.pdf_url = self.pdf_url or other.pdf_url
        if other_official and not self_official:
            self.code_url = other.code_url
        else:
            self.code_url = self.code_url or other.code_url or (other.url if other.kind == "repo" else None)
        # A paper or post that absorbs a release keeps showing the release's link, even an older one.
        older = other.background_url if self.kind in ("paper", "blog") else None
        self.report_url = self.report_url or other.report_url or older

        for mid in (other.id, *other.merged_ids):
            if mid and mid != self.id and mid not in self.merged_ids:
                self.merged_ids.append(mid)
        own_title = title_key(self.title)
        for mt in (title_key(other.title), *other.merged_titles):
            if mt and mt != own_title and mt not in self.merged_titles:
                self.merged_titles.append(mt)

        self_models = [u for u in (self.url if self.kind == "model" else None, self.model_url, *self.extra_model_urls) if u]
        other_models = [u for u in (other.url if other.kind == "model" else None, other.model_url, *other.extra_model_urls) if u]
        if other_models and (not self_models or other_likes > self_likes):
            raw_models = [*other_models, *self_models]
        else:
            raw_models = [*self_models, *other_models]
        dedup_models: list[str] = []
        for u in raw_models:
            if self.kind != "model" and u == self.url:
                continue
            if u not in dedup_models:
                dedup_models.append(u)
        if dedup_models:
            self.model_url = dedup_models[0]
            self.extra_model_urls = dedup_models[1:]

        self.published = self.published or other.published
        self.found = max(filter(None, (self.found, other.found)), default=None)

from __future__ import annotations

from datetime import datetime

from .config import Config
from .models import CRITERIA, Item
from .ranking import rank_labels

KIND_LABEL = {"paper": "📄 Paper", "blog": "📰 Blog/News", "repo": "💻 Repo", "model": "🤗 Model"}
CRITERION_LABEL = {
    "novelty": "Novelty", "credibility": "Credibility", "technical": "Technical",
    "impact": "Impact", "evidence": "Evidence",
}


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _anchor(rank: int) -> str:
    return f"item-{rank}"


def _dates(item: Item) -> str:
    """Crawl-window date first; the original date only when it differs (it can predate the window)."""
    found = f"{item.found:%Y-%m-%d}" if item.found else None
    published = f"{item.published:%Y-%m-%d}" if item.published else None
    if found and published and found != published:
        return f" · **Thấy ngày:** {found} (đăng gốc {published})"
    return f" · **Ngày:** {found or published}" if found or published else ""


def _item_section(rank: int, label: str, item: Item) -> list[str]:
    out = [f'<a id="{_anchor(rank)}"></a>', f"## {label}. {item.title}", ""]
    meta = [
        f"**Loại:** {KIND_LABEL[item.kind]} · **Topic:** {item.topic} · **Điểm tổng:** {item.total:.1f}/100",
        f"**Nguồn:** {', '.join(item.sources)}{_dates(item)}",
    ]
    if item.authors:
        authors = ", ".join(item.authors[:8]) + (" et al." if len(item.authors) > 8 else "")
        meta.append(f"**Tác giả:** {authors}")
    links = [f"[Link]({item.url})"]
    seen_urls = {item.url}
    if item.pdf_url and item.pdf_url not in seen_urls:
        links.append(f"[PDF]({item.pdf_url})")
        seen_urls.add(item.pdf_url)
    if item.report_url and item.report_url not in seen_urls:
        links.append(f"[Report]({item.report_url})")
        seen_urls.add(item.report_url)
    if item.background_url and item.background_url not in seen_urls:
        links.append(f"[Tài liệu nền, không phải report mới]({item.background_url})")
        seen_urls.add(item.background_url)
    if item.code_url and item.code_url not in seen_urls:
        links.append(f"[Code]({item.code_url})")
        seen_urls.add(item.code_url)
    model_urls = [u for u in (item.model_url, *item.extra_model_urls) if u and u not in seen_urls]
    for idx, murl in enumerate(model_urls, 1):
        links.append(f"[{'Model' if idx == 1 else f'Model {idx}'}]({murl})")
        seen_urls.add(murl)
    meta.append("**Links:** " + " · ".join(links))
    shown = {k: v for k, v in item.signals.items() if k not in ("arxiv_category", "topics", "publisher", "pwc_tasks")}
    if shown:
        meta.append("**Tín hiệu:** " + ", ".join(f"`{k}`={v}" for k, v in shown.items()))
    out += [line + "  " for line in meta] + [""]

    out += ["| Tiêu chí | Điểm | Lý do |", "|---|:-:|---|"]
    out += [f"| {CRITERION_LABEL[c]} | {item.scores[c]}/5 | {_cell(item.reasons.get(c, ''))} |" for c in CRITERIA]
    out.append("")

    s = item.summary
    if s is None:
        out += ["> ⚠️ Không tạo được bản tóm tắt chi tiết cho mục này (lỗi LLM) — xem link gốc.", "", "---", ""]
        return out
    out += [f"> **TL;DR:** {s['tldr']}", ""]
    out += [f"**Điểm mạnh:** {' · '.join(s['strengths'])}  ", f"**Điểm yếu:** {' · '.join(s['weaknesses'])}  ",
            f"**Bối cảnh:** {s['context']}", ""]
    for title, key in (("Vấn đề", "problem"), ("Phương pháp", "method"), ("Thiết lập", "setup")):
        out += [f"### {title}", s[key], ""]
    out += ["### Kết quả chính"] + [f"- {r}" for r in s["results"]] + [""]
    out += ["### Hạn chế", s["limitations"], "", "### Ý nghĩa thực tế", s["takeaways"], ""]
    when = f" · phân tích tuần {item.analyzed_week}" if item.analyzed_week else ""
    out += [f"<sub>Phân tích và chấm điểm dựa trên: {item.fulltext_source}{when}</sub>", "", "---", ""]
    return out


def render(
    cfg: Config,
    week: str,
    since: datetime,
    now: datetime,
    top: list[Item],
    stats: dict[str, int],
    warnings: list[str],
) -> str:
    out = [
        f"# Speech Weekly Digest — {week}",
        "",
        f"Cửa sổ crawl ({(now - since).days} ngày): **{since:%Y-%m-%d} → {now:%Y-%m-%d}** · "
        f"Topic: {', '.join(cfg.topics)}",
        "",
        "| # | Tiêu đề | Loại | Topic | Tổng | N | C | T | I | E |",
        "|:-:|---|---|---|:-:|:-:|:-:|:-:|:-:|:-:|",
    ]
    labels = rank_labels([i.total for i in top])
    for rank, (label, item) in enumerate(zip(labels, top), 1):
        s = item.scores
        out.append(
            f"| {label} | [{_cell(item.title)}](#{_anchor(rank)}) | {KIND_LABEL[item.kind]} | {item.topic} | "
            f"**{item.total:.1f}** | {s['novelty']} | {s['credibility']} | {s['technical']} | "
            f"{s['impact']} | {s['evidence']} |"
        )
    weights = ", ".join(f"{CRITERION_LABEL[c]} {cfg.weights[c]:g}" for c in CRITERIA)
    out += ["", f"<sub>N/C/T/I/E = Novelty/Credibility/Technical/Impact/Evidence (1–5). Trọng số: {weights}.</sub>", "", "---", ""]
    if not top:
        out += ["_Tuần này không có mục nào đạt yêu cầu._", ""]
    for rank, (label, item) in enumerate(zip(labels, top), 1):
        out += _item_section(rank, label, item)

    out += ["## Thống kê lần chạy", ""]
    out += [f"- {k}: {v}" for k, v in stats.items()]
    out.append(f"- Models: {', '.join(f'{k}={v}' for k, v in cfg.models.items())}")
    if warnings:
        out += ["", "### ⚠️ Cảnh báo", ""] + [f"- {w}" for w in warnings]
    return "\n".join(out) + "\n"

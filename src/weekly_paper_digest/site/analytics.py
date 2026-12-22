"""Build-time analytics: domain tags, hybrid + citation related papers, graph layout, trends, BibTeX, RSS."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from email.utils import format_datetime
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from .citations import arxiv_base_id

# Curated Speech AI technical concept extractors: (canonical_label, regex).
TECH_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("Flow Matching", re.compile(r"\b(?:flow[- ]matching|rectified flow|meanflow|cfm)\b", re.I)),
    ("Diffusion", re.compile(r"\b(?:diffusion|dit|maskgit|denoising diffusion)\b", re.I)),
    ("Neural Codec", re.compile(r"\b(?:codec|speech tokeniz\w*|audio tokeniz\w*|rvq|fsq|vq-vae|encodec|mimi|dac)\b", re.I)),
    ("Streaming", re.compile(r"\b(?:streaming|real[- ]time|ttfa|ttft|low[- ]latency|chunk[- ]wise)\b", re.I)),
    ("Full-Duplex", re.compile(r"\b(?:full[- ]duplex|turn[- ]taking|barge[- ]in|backchannel\w*|interruption\w*)\b", re.I)),
    ("Zero-Shot / Cloning", re.compile(r"\b(?:zero[- ]shot|voice cloning|voice conversion|speaker adaptation)\b", re.I)),
    ("Expressive / Emotion", re.compile(r"\b(?:expressive|emotion\w*|prosod\w*|paralinguistic\w*|non[- ]verbal|nvv)\b", re.I)),
    ("Singing / Music", re.compile(r"\b(?:singing|svs|vocal synthesis|music generation|song synthesis)\b", re.I)),
    ("RL / Preference Opt", re.compile(r"\b(?:grpo|dpo|rlhf|reinforcement learning|preference optimization|on[- ]policy distillation)\b", re.I)),
    ("On-Device / Edge", re.compile(r"\b(?:on[- ]device|edge device|gguf|quantiz\w*|qat|qad|mobile|iphone|cpu[- ]only)\b", re.I)),
    ("Multilingual", re.compile(r"\b(?:multilingual|cross[- ]lingual|code[- ]switch\w*|vietnamese)\b", re.I)),
    ("Speaker / Enhancement", re.compile(r"\b(?:target speaker|speaker extraction|speech enhancement|speaker separation|denoising)\b", re.I)),
]

# Curated named Speech AI benchmarks / datasets.
BENCHMARK_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("Seed-TTS-eval", re.compile(r"\bseed[- ]tts(?:[- ]eval)?\b", re.I)),
    ("FLEURS", re.compile(r"\bfleurs\b", re.I)),
    ("VoiceBench", re.compile(r"\bvoicebench\b", re.I)),
    ("UTMOS / UTMOSv2", re.compile(r"\butmos(?:v2)?\b", re.I)),
    ("LibriSpeech", re.compile(r"\blibrispeech\b", re.I)),
    ("LibriTTS", re.compile(r"\blibritts(?:[- ]r)?\b", re.I)),
    ("VCTK", re.compile(r"\bvctk\b", re.I)),
    ("Common Voice", re.compile(r"\bcommon ?voice\b", re.I)),
    ("MMAU / MMAR", re.compile(r"\b(?:mmau(?:[- ]pro)?|mmar|mmsu)\b", re.I)),
    ("OmniBench / Daily-Omni", re.compile(r"\b(?:omnibench|daily[- ]omni|worldsense)\b", re.I)),
    ("BEAT2 / Seamless", re.compile(r"\b(?:beat2|seamless interaction)\b", re.I)),
    ("Emilia", re.compile(r"\bemilia2?\b", re.I)),
    ("NISQA / DNSMOS", re.compile(r"\b(?:nisqa|dnsmos)\b", re.I)),
]

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "have", "has", "had",
    "not", "but", "can", "our", "their", "its", "via", "using", "based", "model", "models", "speech",
    "audio", "voice", "paper", "method", "approach", "framework", "system", "systems", "results",
    "performance", "training", "data", "task", "tasks", "proposed", "propose", "show", "achieve",
    "achieves", "better", "more", "than", "into", "over", "between", "across", "both", "while",
    "which", "such", "also", "only", "new", "high", "large", "end", "two", "one", "all", "per",
    "cho", "cua", "cac", "mot", "voi", "trong", "tren", "nhu", "khi", "nhung", "duoc", "nhieu",
    "nhom", "bai", "bao", "nghien", "cuu", "mo", "hinh", "he", "thong", "phuong", "phap", "dat",
    "ket", "qua", "dung", "khong", "hay", "theo", "tu", "den", "bang", "lam", "hon", "tai", "vao",
})

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]{2,}")


def clean_excerpt(text: str, limit: int = 240) -> str:
    s = re.sub(r"\*\*+", "", text or "")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-(")
    return (cut or s[:limit]).rstrip() + "…"


def fold_ascii(text: str) -> str:
    s = unicodedata.normalize("NFD", (text or "").lower())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return s.replace("đ", "d")


def has_code_or_weights(item: dict[str, Any]) -> bool:
    return bool(
        item.get("code_url")
        or item.get("model_url")
        or item.get("extra_model_urls")
        or item.get("kind") in ("repo", "model")
    )


def _item_analysis_blob(item: dict[str, Any]) -> str:
    summary = item.get("summary") or {}
    parts = [item.get("title") or "", item.get("abstract") or ""]
    for key in ("tldr", "method", "setup", "results", "takeaways"):
        val = summary.get(key)
        if isinstance(val, list):
            parts.append(" ".join(str(x) for x in val))
        elif val:
            parts.append(str(val))
    return " ".join(parts)


def extract_tags(item: dict[str, Any]) -> tuple[list[str], list[str]]:
    blob = _item_analysis_blob(item)
    tech = [name for name, rx in TECH_RULES if rx.search(blob)]
    bench = [name for name, rx in BENCHMARK_RULES if rx.search(blob)]
    return tech, bench


def _tokenize_tfidf(item: dict[str, Any]) -> list[str]:
    summary = item.get("summary") or {}
    title = fold_ascii(item.get("title") or "")
    abstract = fold_ascii(item.get("abstract") or "")
    tldr = fold_ascii(str(summary.get("tldr") or ""))
    method = fold_ascii(str(summary.get("method") or ""))
    # Weight title tokens higher.
    raw = f"{title} {title} {abstract} {tldr} {method[:900]}"
    toks = [t for t in _TOKEN_RE.findall(raw) if t not in _STOPWORDS and not t.isdigit()]
    return toks


def _norm_author(name: str) -> str:
    return re.sub(r"\s+", " ", fold_ascii(name)).strip()


def _deterministic_cluster_layout(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    topic_order: list[str],
) -> None:
    """Compute a clean, fast, deterministic 2D cluster layout (in [-1, 1] space) at build time."""
    n = len(nodes)
    if n == 0:
        return
    idx_by_id = {nd["id"]: i for i, nd in enumerate(nodes)}
    # Place topic anchors neatly around a ring so topics form legible constellations.
    topics = topic_order + [t for t in sorted({nd["topic"] for nd in nodes}) if t not in topic_order]
    anchor: dict[str, tuple[float, float]] = {}
    for ti, t in enumerate(topics):
        ang = (2.0 * math.pi * ti / max(1, len(topics))) - math.pi / 2.0
        anchor[t] = (0.58 * math.cos(ang), 0.58 * math.sin(ang))

    # Deterministic initial coordinates using golden-angle spiral around topic anchor.
    xs = [0.0] * n
    ys = [0.0] * n
    by_topic_rank: dict[str, int] = defaultdict(int)
    golden = 2.399963229728653
    for i, nd in enumerate(nodes):
        ax, ay = anchor.get(nd["topic"], (0.0, 0.0))
        k = by_topic_rank[nd["topic"]]
        by_topic_rank[nd["topic"]] += 1
        r = 0.06 + 0.34 * math.sqrt((k + 0.5) / max(8, n / max(1, len(topics))))
        ang = k * golden
        xs[i] = ax + r * math.cos(ang)
        ys[i] = ay + r * math.sin(ang)

    # Lightweight spring relaxation (28 iterations) pulling connected nodes closer and resolving overlaps.
    adj: list[list[tuple[int, float]]] = [[] for _ in range(n)]
    for e in edges:
        a = idx_by_id.get(e["source"])
        b = idx_by_id.get(e["target"])
        if a is not None and b is not None and a != b:
            w = float(e["weight"])
            adj[a].append((b, w))
            adj[b].append((a, w))

    for it in range(28):
        step = 0.08 * (1.0 - it / 32.0)
        fx = [0.0] * n
        fy = [0.0] * n
        # Weak gravity toward topic anchor.
        for i, nd in enumerate(nodes):
            ax, ay = anchor.get(nd["topic"], (0.0, 0.0))
            fx[i] += (ax - xs[i]) * 0.28
            fy[i] += (ay - ys[i]) * 0.28
        # Edge attraction.
        for i in range(n):
            for j, w in adj[i]:
                dx = xs[j] - xs[i]
                dy = ys[j] - ys[i]
                dist = math.hypot(dx, dy) + 1e-4
                target = max(0.06, 0.24 - 0.14 * w)
                pull = (dist - target) * (0.24 + 0.45 * w)
                fx[i] += (dx / dist) * pull
                fy[i] += (dy / dist) * pull
        # Short-range pairwise repulsion so nodes don't stack on top of each other.
        min_d = 0.075
        min_d2 = min_d * min_d
        for i in range(n):
            xi, yi = xs[i], ys[i]
            for j in range(i + 1, n):
                dx = xi - xs[j]
                dy = yi - ys[j]
                d2 = dx * dx + dy * dy
                if d2 < min_d2:
                    d = math.sqrt(d2) + 1e-4
                    push = (min_d - d) * 0.55
                    ux, uy = dx / d, dy / d
                    fx[i] += ux * push
                    fy[i] += uy * push
                    fx[j] -= ux * push
                    fy[j] -= uy * push
        for i in range(n):
            xs[i] += max(-0.08, min(0.08, fx[i] * step))
            ys[i] += max(-0.08, min(0.08, fy[i] * step))

    # Normalize into [-0.92, 0.92]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(1e-4, max_x - min_x)
    span_y = max(1e-4, max_y - min_y)
    for i, nd in enumerate(nodes):
        nd["x"] = round(((xs[i] - min_x) / span_x) * 1.84 - 0.92, 4)
        nd["y"] = round(((ys[i] - min_y) / span_y) * 1.84 - 0.92, 4)


def enrich_items_and_build_graph(
    items: list[dict[str, Any]],
    citations_cache: dict[str, dict[str, Any]],
    topic_order: list[str],
    plain_tex_fn,
    topic_label_fn=None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Enrich every item with tags, citation metadata, and return (related_by_id, graph_payload)."""
    n = len(items)
    # 1. Extract tags, code flag, citation data, and TF-IDF tokens.
    doc_freq: Counter[str] = Counter()
    tf_list: list[Counter[str]] = []
    authors_by_idx: list[dict[str, str]] = []
    openalex_to_idx: dict[str, int] = {}
    refs_by_idx: list[set[str]] = []

    for idx, it in enumerate(items):
        tech, bench = extract_tags(it)
        it["tech_tags"] = tech
        it["benchmark_tags"] = bench
        it["all_tags"] = tech + bench
        it["has_code"] = has_code_or_weights(it)

        aid = arxiv_base_id(it["id"])
        cinfo = citations_cache.get(aid, {}) if aid else {}
        oa_id = str(cinfo.get("openalex_id") or "")
        refs = set(cinfo.get("referenced_works") or [])
        it["cited_by_count"] = int(cinfo.get("cited_by_count") or 0)
        it["ref_count"] = len(refs)
        if oa_id:
            openalex_to_idx[oa_id] = idx
        refs_by_idx.append(refs)

        # Keep first 12 authors for overlap matching (skip huge 60-author consortium boilerplate tails).
        amap: dict[str, str] = {}
        for a in (it.get("authors") or [])[:12]:
            na = _norm_author(a)
            if len(na) >= 4 and " " in na:
                amap[na] = a
        authors_by_idx.append(amap)

        toks = _tokenize_tfidf(it)
        counts = Counter(toks)
        tf_list.append(counts)
        for tok in counts:
            doc_freq[tok] += 1

    # 2. Compute L2-normalized TF-IDF vectors (ignoring tokens appearing in >45% of docs).
    max_df = max(2, int(n * 0.45))
    vecs: list[dict[str, float]] = []
    for counts in tf_list:
        vec: dict[str, float] = {}
        norm2 = 0.0
        for tok, c in counts.items():
            df = doc_freq[tok]
            if df > max_df:
                continue
            w = (1.0 + math.log(c)) * math.log((n + 1.0) / (df + 1.0) + 1.0)
            vec[tok] = w
            norm2 += w * w
        norm = math.sqrt(norm2) or 1.0
        vecs.append({k: v / norm for k, v in vec.items()})

    # 3. Direct citation edges among items inside the archive.
    direct_cites: set[tuple[int, int]] = set()
    for i, refs in enumerate(refs_by_idx):
        for rid in refs:
            j = openalex_to_idx.get(rid)
            if j is not None and j != i:
                direct_cites.add((i, j))

    # 4. Pairwise hybrid similarity + bibliographic coupling + explainable reasons.
    related_candidates: list[list[tuple[float, int, str, list[str]]]] = [[] for _ in range(n)]
    pair_edges: list[dict[str, Any]] = []

    for i in range(n):
        vi = vecs[i]
        tech_i = set(items[i]["tech_tags"])
        bench_i = set(items[i]["benchmark_tags"])
        auth_i = authors_by_idx[i]
        refs_i = refs_by_idx[i]
        topic_i = items[i].get("topic") or ""

        for j in range(i + 1, n):
            # Fast cosine via smaller dict.
            vj = vecs[j]
            small, big = (vi, vj) if len(vi) <= len(vj) else (vj, vi)
            cos = sum(w * big[k] for k, w in small.items() if k in big)

            shared_tech = sorted(tech_i & set(items[j]["tech_tags"]))
            shared_bench = sorted(bench_i & set(items[j]["benchmark_tags"]))
            shared_auth_keys = [k for k in auth_i if k in authors_by_idx[j]]
            shared_refs = len(refs_i & refs_by_idx[j]) if (refs_i and refs_by_idx[j]) else 0
            i_cites_j = (i, j) in direct_cites
            j_cites_i = (j, i) in direct_cites

            # Skip pairs with negligible overlap unless directly citing or sharing >=2 refs/authors.
            if not (i_cites_j or j_cites_i or shared_refs >= 2 or shared_auth_keys) and cos < 0.08 and len(shared_bench) == 0:
                continue

            tech_jacc = len(shared_tech) / max(1, len(tech_i | set(items[j]["tech_tags"]))) if shared_tech else 0.0
            bench_boost = min(0.24, 0.14 * len(shared_bench))
            auth_boost = min(0.26, 0.18 * len(shared_auth_keys))
            ref_boost = min(0.28, 0.07 * shared_refs) if shared_refs >= 2 else 0.0
            cite_boost = 0.45 if (i_cites_j or j_cites_i) else 0.0
            topic_boost = 0.04 if (topic_i and topic_i == items[j].get("topic")) else 0.0

            score = min(
                1.0,
                0.55 * cos + 0.18 * tech_jacc + bench_boost + auth_boost + ref_boost + cite_boost + topic_boost,
            )

            if score < 0.16 and not (i_cites_j or j_cites_i):
                continue

            reasons_ij: list[str] = []
            reasons_ji: list[str] = []
            if i_cites_j:
                reasons_ij.append("Cites")
                reasons_ji.append("Cited by")
            if j_cites_i:
                reasons_ij.append("Cited by")
                reasons_ji.append("Cites")
            if shared_refs >= 2:
                label = f"{shared_refs} shared refs"
                reasons_ij.append(label)
                reasons_ji.append(label)
            if shared_auth_keys:
                first_auth = auth_i[shared_auth_keys[0]]
                lbl = f"Author: {first_auth}" + (f" +{len(shared_auth_keys) - 1}" if len(shared_auth_keys) > 1 else "")
                reasons_ij.append(lbl)
                reasons_ji.append(lbl)
            for b in shared_bench[:2]:
                reasons_ij.append(b)
                reasons_ji.append(b)
            for t in shared_tech[:2]:
                if len(reasons_ij) < 4:
                    reasons_ij.append(t)
                    reasons_ji.append(t)
            if not reasons_ij:
                reasons_ij.append(f"{int(round(cos * 100))}% lexical match")
                reasons_ji.append(f"{int(round(cos * 100))}% lexical match")

            edge_kind = "citation" if (i_cites_j or j_cites_i) else ("bib_coupling" if shared_refs >= 3 else "similarity")
            related_candidates[i].append((score, j, edge_kind, reasons_ij[:3]))
            related_candidates[j].append((score, i, edge_kind, reasons_ji[:3]))

            if i_cites_j or j_cites_i or score >= 0.24:
                pair_edges.append({
                    "source": items[i]["id"] if not j_cites_i else items[j]["id"],
                    "target": items[j]["id"] if not j_cites_i else items[i]["id"],
                    "weight": round(score, 3),
                    "kind": edge_kind,
                    "reasons": (reasons_ji if j_cites_i else reasons_ij)[:3],
                })

    # 5. Select top 5 related items per paper for paper.html and prune graph edges to keep visual clarity.
    related_by_id: dict[str, list[dict[str, Any]]] = {}
    keep_edge_keys: set[tuple[str, str]] = set()
    for i, cands in enumerate(related_candidates):
        cands.sort(key=lambda x: (-x[0], -float(items[x[1]]["total"]), items[x[1]]["slug"]))
        top_rel = cands[:5]
        related_by_id[items[i]["id"]] = [
            {
                "id": items[j]["id"],
                "slug": items[j]["slug"],
                "title": items[j]["title"],
                "topic": items[j].get("topic") or "",
                "week": items[j]["week"],
                "total": items[j]["total"],
                "rank_label": items[j].get("rank_label"),
                "has_code": items[j]["has_code"],
                "kind": edge_kind,
                "score_pct": int(round(sc * 100)),
                "reasons": reasons,
            }
            for sc, j, edge_kind, reasons in top_rel
        ]
        # Keep top 3 strongest edges per node (+ all direct citations) in the global graph so it never turns into hairball.
        for sc, j, edge_kind, _ in cands[:3]:
            if edge_kind == "citation" or sc >= 0.24:
                a, b = items[i]["id"], items[j]["id"]
                keep_edge_keys.add((a, b))
                keep_edge_keys.add((b, a))

    pruned_edges = [
        e for e in pair_edges
        if e["kind"] == "citation" or (e["source"], e["target"]) in keep_edge_keys
    ]
    # Sort edges strongest first.
    pruned_edges.sort(key=lambda e: (0 if e["kind"] == "citation" else 1, -e["weight"]))

    # 6. Build graph nodes + precomputed cluster layout.
    graph_nodes = [
        {
            "id": it["id"],
            "slug": it["slug"],
            "title": plain_tex_fn(it["title"]),
            "topic": it.get("topic") or "Other",
            "kind": it["kind"],
            "week": it["week"],
            "total": round(float(it["total"]), 1),
            "rank": it.get("rank_label"),
            "has_code": bool(it["has_code"]),
            "tech": it["tech_tags"][:4],
            "bench": it["benchmark_tags"][:3],
            "cited_by": it["cited_by_count"],
            "refs": it["ref_count"],
            "tldr": clean_excerpt(plain_tex_fn((it.get("summary") or {}).get("tldr") or ""), 240),
        }
        for it in items
    ]
    _deterministic_cluster_layout(graph_nodes, pruned_edges, topic_order)

    citation_edge_count = sum(1 for e in pruned_edges if e["kind"] == "citation")
    coupling_edge_count = sum(1 for e in pruned_edges if e["kind"] == "bib_coupling")
    graph_payload = {
        "nodes": graph_nodes,
        "edges": pruned_edges,
        "meta": {
            "node_count": len(graph_nodes),
            "edge_count": len(pruned_edges),
            "citation_edges": citation_edge_count,
            "coupling_edges": coupling_edge_count,
            "weeks": sorted({nd["week"] for nd in graph_nodes}),
            "topics": (all_graph_topics := topic_order + [t for t in sorted({nd["topic"] for nd in graph_nodes}) if t not in topic_order]),
            "topic_labels": {t: (topic_label_fn(t) if topic_label_fn else t) for t in all_graph_topics},
        },
    }
    return related_by_id, graph_payload


def build_trends(
    runs: list[dict[str, Any]],
    items: list[dict[str, Any]],
    topic_order: list[str],
    plain_tex_fn,
) -> dict[str, Any]:
    """Compute chronological weekly trends, rising techniques/benchmarks, and recurring authors."""
    # runs arrive newest-first; reverse for chronological charts (oldest -> newest).
    chrono_runs = list(reversed(runs))
    by_id = {it["id"]: it for it in items}
    all_topics = topic_order + [t for t in sorted({it.get("topic") or "Other" for it in items}) if t not in topic_order]

    weekly: list[dict[str, Any]] = []
    tech_by_week: dict[str, list[int]] = {name: [] for name, _ in TECH_RULES}
    bench_by_week: dict[str, list[int]] = {name: [] for name, _ in BENCHMARK_RULES}

    for run in chrono_runs:
        row_items = [by_id[r["id"]] for r in run["items"] if r["id"] in by_id]
        ranked = [r for r in run["items"] if r.get("rank")]
        totals = [float(r["total"]) for r in run["items"] if r.get("total") is not None]
        ranked_totals = [float(r["total"]) for r in ranked]
        t_counts = Counter((it.get("topic") or "Other") for it in row_items)
        code_n = sum(1 for it in row_items if it.get("has_code"))

        stats = run.get("stats") or {}
        weekly.append({
            "week": run["week"],
            "short": run["week"].split("-")[-1],
            "total": len(row_items),
            "topic_counts": {t: t_counts.get(t, 0) for t in all_topics},
            "top1": round(max(ranked_totals), 1) if ranked_totals else 0.0,
            "top10_avg": round(sum(ranked_totals) / len(ranked_totals), 1) if ranked_totals else 0.0,
            "avg_score": round(sum(totals) / len(totals), 1) if totals else 0.0,
            "code_count": code_n,
            "code_pct": round(100.0 * code_n / max(1, len(row_items)), 1),
            "collected": int(stats.get("sau dedup") or 0),
            "in_scope": int(stats.get("LLM triage: liên quan") or 0),
        })

        tech_c = Counter(tag for it in row_items for tag in it.get("tech_tags", []))
        bench_c = Counter(tag for it in row_items for tag in it.get("benchmark_tags", []))
        for name, _ in TECH_RULES:
            tech_by_week[name].append(tech_c.get(name, 0))
        for name, _ in BENCHMARK_RULES:
            bench_by_week[name].append(bench_c.get(name, 0))

    def _summarize_series(series_map: dict[str, list[int]], items_field: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        w_len = len(chrono_runs)
        recent_k = min(3, max(1, w_len // 3))
        for name, counts in series_map.items():
            total = sum(counts)
            if total == 0:
                continue
            recent_avg = sum(counts[-recent_k:]) / recent_k
            earlier = counts[:-recent_k]
            earlier_avg = (sum(earlier) / len(earlier)) if earlier else recent_avg
            delta = round(recent_avg - earlier_avg, 2)
            # Average score of papers carrying this tag.
            tagged = [it for it in items if name in it.get(items_field, [])]
            avg_sc = round(sum(float(it["total"]) for it in tagged) / max(1, len(tagged)), 1)
            rows.append({
                "name": name,
                "total": total,
                "counts": counts,
                "max_week": max(counts) if counts else 1,
                "recent_avg": round(recent_avg, 1),
                "delta": delta,
                "momentum": "rising" if delta >= 0.7 else ("cooling" if delta <= -0.7 else "steady"),
                "avg_score": avg_sc,
            })
        rows.sort(key=lambda r: (-r["total"], -r["delta"], r["name"]))
        return rows

    techniques = _summarize_series(tech_by_week, "tech_tags")
    benchmarks = _summarize_series(bench_by_week, "benchmark_tags")

    # Recurring authors leaderboard (appearing in >= 2 unique items).
    author_items: dict[str, list[dict[str, Any]]] = defaultdict(list)
    author_display: dict[str, str] = {}
    for it in items:
        seen_in_item: set[str] = set()
        for a in (it.get("authors") or [])[:15]:
            na = _norm_author(a)
            if len(na) < 4 or " " not in na or na in seen_in_item:
                continue
            seen_in_item.add(na)
            author_display.setdefault(na, a)
            author_items[na].append(it)

    top_authors = []
    for na, its in author_items.items():
        if len(its) < 2:
            continue
        its_sorted = sorted(its, key=lambda x: (-float(x["total"]), x["week"]))
        topics_c = Counter(it.get("topic") or "Other" for it in its)
        top_authors.append({
            "name": author_display[na],
            "count": len(its),
            "avg_score": round(sum(float(x["total"]) for x in its) / len(its), 1),
            "best_score": round(float(its_sorted[0]["total"]), 1),
            "best_title": plain_tex_fn(its_sorted[0]["title"]),
            "best_slug": its_sorted[0]["slug"],
            "primary_topic": topics_c.most_common(1)[0][0],
        })
    top_authors.sort(key=lambda a: (-a["count"], -a["avg_score"], a["name"]))

    max_weekly_total = max((w["total"] for w in weekly), default=1)
    overall_code_pct = round(100.0 * sum(1 for it in items if it.get("has_code")) / max(1, len(items)), 1)
    overall_avg_score = round(sum(float(it["total"]) for it in items) / max(1, len(items)), 1)

    return {
        "topics": all_topics,
        "weekly": weekly,
        "max_weekly_total": max_weekly_total,
        "techniques": techniques,
        "benchmarks": benchmarks,
        "top_authors": top_authors[:18],
        "summary": {
            "total_items": len(items),
            "total_weeks": len(chrono_runs),
            "code_pct": overall_code_pct,
            "avg_score": overall_avg_score,
            "first_week": chrono_runs[0]["week"] if chrono_runs else "",
            "last_week": chrono_runs[-1]["week"] if chrono_runs else "",
        },
    }


def bibtex_entry(item: dict[str, Any], plain_tex_fn) -> str:
    """Build a clean, valid BibTeX entry for one-click citation copying."""
    authors = item.get("authors") or ["Unknown"]
    first_surname = re.sub(r"[^a-z]", "", fold_ascii(authors[0]).split()[-1]) or "paper"
    date_str = item.get("published") or item.get("found") or ""
    year = date_str[:4] if len(date_str) >= 4 and date_str[:4].isdigit() else (item.get("week") or "2026")[:4]
    title_clean = plain_tex_fn(item.get("title") or "").replace("{", "").replace("}", "")
    first_word = next((w for w in re.findall(r"[a-z0-9]+", fold_ascii(title_clean)) if len(w) >= 3 and w not in _STOPWORDS), "work")
    key = f"{first_surname}{year}{first_word}"
    author_line = " and ".join(authors[:12]) + (" and others" if len(authors) > 12 else "")
    aid = arxiv_base_id(item.get("id") or "")
    url = item.get("url") or ""

    if aid:
        return (
            f"@article{{{key},\n"
            f"  title={{{{{title_clean}}}}},\n"
            f"  author={{{author_line}}},\n"
            f"  year={{{year}}},\n"
            f"  eprint={{{aid}}},\n"
            f"  archivePrefix={{arXiv}},\n"
            f"  url={{{url}}}\n"
            f"}}"
        )
    return (
        f"@misc{{{key},\n"
        f"  title={{{{{title_clean}}}}},\n"
        f"  author={{{author_line}}},\n"
        f"  year={{{year}}},\n"
        f"  howpublished={{\\url{{{url}}}}}\n"
        f"}}"
    )


def markdown_brief(item: dict[str, Any], plain_tex_fn, site_base_url: str = "", topic_label_fn=None) -> str:
    """Build a concise Slack/Confluence-ready Markdown summary for one-click copying."""
    title = plain_tex_fn(item.get("title") or "")
    summary = item.get("summary") or {}
    tldr = plain_tex_fn(str(summary.get("tldr") or "")).strip()
    strengths = [plain_tex_fn(str(s)).strip() for s in (summary.get("strengths") or [])[:3]]
    lines = [
        f"**{title}** (`{(topic_label_fn(item.get('topic')) if (topic_label_fn and item.get('topic')) else (item.get('topic') or item.get('kind')))}`, {float(item.get('total') or 0):.1f}/100, {item.get('week')})",
    ]
    if tldr:
        lines.append(f"> {tldr}")
    for s in strengths:
        lines.append(f"- {s}")
    links = []
    seen_urls: set[str] = set()
    if item.get("url"):
        links.append(f"[Source]({item['url']})")
        seen_urls.add(item["url"])
    if item.get("pdf_url") and item["pdf_url"] not in seen_urls:
        links.append(f"[PDF]({item['pdf_url']})")
        seen_urls.add(item["pdf_url"])
    if item.get("report_url") and item["report_url"] not in seen_urls:
        links.append(f"[Report]({item['report_url']})")
        seen_urls.add(item["report_url"])
    if item.get("code_url") and item["code_url"] not in seen_urls:
        links.append(f"[Code]({item['code_url']})")
        seen_urls.add(item["code_url"])
    model_urls = [
        u for u in (item.get("model_url"), *(item.get("extra_model_urls") or ()))
        if u and u not in seen_urls
    ]
    for idx, murl in enumerate(model_urls, 1):
        links.append(f"[{'Model' if idx == 1 else f'Model {idx}'}]({murl})")
        seen_urls.add(murl)
    if site_base_url:
        links.append(f"[Full analysis]({site_base_url.rstrip('/')}/items/{item['slug']}.html)")
    if links:
        lines.append(" · ".join(links))
    return "\n".join(lines)


def build_rss_xml(
    site_title: str,
    site_url: str,
    runs: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    plain_tex_fn,
    topic_label_fn=None,
) -> str:
    """Build a static RSS 2.0 feed of weekly Top-10 ranked items."""
    base_url = site_url.rstrip("/")
    now_rfc = format_datetime(datetime.now(timezone.utc))
    items_xml: list[str] = []

    for run in runs[:4]:  # Latest 4 weeks (~40 top items)
        pub_dt_str = run.get("generated_at") or ""
        try:
            pub_dt = datetime.fromisoformat(pub_dt_str)
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=timezone.utc)
            pub_rfc = format_datetime(pub_dt)
        except Exception:
            pub_rfc = now_rfc

        ranked = sorted((r for r in run["items"] if r.get("rank")), key=lambda r: r["rank"])
        for row in ranked:
            it = by_id.get(row["id"])
            if not it:
                continue
            title = plain_tex_fn(it["title"])
            tldr = plain_tex_fn((it.get("summary") or {}).get("tldr") or it.get("abstract") or "")
            link = f"{base_url}/items/{it['slug']}.html" if base_url else f"items/{it['slug']}.html"
            raw_cat = it.get("topic") or it.get("kind") or "Speech AI"
            cat = topic_label_fn(raw_cat) if (topic_label_fn and it.get("topic")) else raw_cat
            desc = f"[{run['week']} · #{it.get('rank_label') or row['rank']} · {float(it['total']):.1f}/100] {tldr}"
            items_xml.append(
                "    <item>\n"
                f"      <title>{xml_escape(title)}</title>\n"
                f"      <link>{xml_escape(link)}</link>\n"
                f"      <guid isPermaLink=\"true\">{xml_escape(link)}</guid>\n"
                f"      <category>{xml_escape(cat)}</category>\n"
                f"      <pubDate>{xml_escape(pub_rfc)}</pubDate>\n"
                f"      <description>{xml_escape(desc)}</description>\n"
                "    </item>"
            )

    channel_link = f"{base_url}/index.html" if base_url else "index.html"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "  <channel>\n"
        f"    <title>{xml_escape(site_title)}</title>\n"
        f"    <link>{xml_escape(channel_link)}</link>\n"
        "    <description>Automated weekly full-text Speech AI &amp; TTS research digest.</description>\n"
        "    <language>vi</language>\n"
        f"    <lastBuildDate>{xml_escape(now_rfc)}</lastBuildDate>\n"
        + "\n".join(items_xml)
        + "\n  </channel>\n"
        "</rss>\n"
    )

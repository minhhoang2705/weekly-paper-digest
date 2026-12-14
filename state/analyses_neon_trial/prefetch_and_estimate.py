from __future__ import annotations

import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv
from weekly_paper_digest.config import load_config
from weekly_paper_digest.fulltext import fetch_fulltext
from weekly_paper_digest.http import make_client
from weekly_paper_digest.models import Item
from weekly_paper_digest.stages import _analysis_system

load_dotenv(".env")

ROOT = Path.cwd()
TRIAL_DIR = ROOT / "state" / "analyses_neon_trial"
CACHE_DIR = TRIAL_DIR / "_ft_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def slug_for(item_id: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:80]
    return f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:8]}"


def count_pdf_pages_approx(pdf_bytes: bytes) -> int:
    # Fast heuristic: count /Type /Page occurrences (not /Pages)
    hits = len(re.findall(rb"/Type\s*/Page\b", pdf_bytes))
    return max(1, hits)


def main() -> None:
    cfg = load_config(ROOT / "config.yaml")
    sys_chars = len(_analysis_system(cfg))
    raw_run = json.loads((ROOT / "data" / "2026-W50.json").read_text(encoding="utf-8"))
    raw_items = raw_run["items"]
    print(f"Loaded {len(raw_items)} items from data/2026-W50.json")

    def fetch_one(raw: dict) -> dict:
        item = Item.from_json(raw)
        slug = slug_for(item.id)
        meta_path = CACHE_DIR / f"{slug}.meta.json"
        if meta_path.exists():
            return json.loads(meta_path.read_text(encoding="utf-8"))

        t0 = time.perf_counter()
        err = None
        ft = None
        try:
            with make_client() as client:
                ft = fetch_fulltext(client, item)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        dt = round(time.perf_counter() - t0, 2)

        info: dict = {
            "id": item.id,
            "slug": slug,
            "kind": item.kind,
            "topic": item.topic,
            "old_total": raw.get("total"),
            "old_rank": raw.get("rank"),
            "analyzed_week": raw.get("analyzed_week"),
            "old_fulltext_source": raw.get("fulltext_source"),
            "fetch_s": dt,
            "fetch_error": err,
        }
        if ft is None:
            info["ft_mode"] = "abstract"
            info["ft_label"] = "abstract/mô tả (không lấy được full-text)"
            info["bytes"] = len((item.abstract or "").encode("utf-8"))
            info["chars"] = len(item.abstract or "")
            # ~4 chars/token + system prompt
            info["est_prompt_tokens"] = int((sys_chars + info["chars"] + 600) / 3.8)
        elif ft.pdf is not None:
            pdf_path = CACHE_DIR / f"{slug}.pdf"
            pdf_path.write_bytes(ft.pdf)
            pages = count_pdf_pages_approx(ft.pdf)
            info["ft_mode"] = "pdf"
            info["ft_label"] = ft.label
            info["bytes"] = len(ft.pdf)
            info["pdf_pages_est"] = pages
            # Gemini PDF tokenization: ~258 tokens/page + text/layout overhead (~700-1100 tok/page)
            info["est_prompt_tokens"] = int(sys_chars / 3.8) + pages * 900
        else:
            txt = ft.text or ""
            txt_path = CACHE_DIR / f"{slug}.txt"
            txt_path.write_text(txt, encoding="utf-8")
            info["ft_mode"] = "text"
            info["ft_label"] = ft.label
            info["bytes"] = len(txt.encode("utf-8"))
            info["chars"] = len(txt)
            info["est_prompt_tokens"] = int((sys_chars + len(txt) + 600) / 3.8)

        meta_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        return info

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(fetch_one, raw_items))

    manifest_path = TRIAL_DIR / "prefetch_manifest.json"
    manifest_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    est_prompt = sum(r["est_prompt_tokens"] for r in results)
    # From 1-item smoke test: ~1836 thoughts + ~1826 candidates = ~3662 output/thought tokens;
    # for full PDFs output+thoughts typically ~4000-5500/item
    est_thoughts_out = len(results) * 4500
    est_total = est_prompt + est_thoughts_out
    modes = {}
    for r in results:
        modes[r["ft_mode"]] = modes.get(r["ft_mode"], 0) + 1
    errs = [r for r in results if r["fetch_error"] or r["ft_mode"] == "abstract"]
    print(f"Prefetched {len(results)} items -> modes={modes}, abstract_or_err={len(errs)}")
    for e in errs:
        print("  fallback:", e["id"], e["ft_mode"], e["fetch_error"])
    print(f"Estimated prompt tokens:          ~{est_prompt:,}")
    print(f"Estimated thoughts+output tokens: ~{est_thoughts_out:,} (~4,500/item)")
    print(f"Estimated total tokens (45 items):~{est_total:,}")
    total_pdf_pages = sum(r.get("pdf_pages_est", 0) for r in results)
    total_pdf_mb = sum(r["bytes"] for r in results if r["ft_mode"] == "pdf") / (1024 * 1024)
    print(f"Total PDFs: {modes.get('pdf', 0)} ({total_pdf_pages} est pages, {total_pdf_mb:.1f} MB)")


if __name__ == "__main__":
    main()

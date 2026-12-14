from __future__ import annotations

import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

from weekly_paper_digest.config import load_config
from weekly_paper_digest.fulltext import fetch_fulltext
from weekly_paper_digest.http import make_client
from weekly_paper_digest.llm import _thinking_config, pdf_part
from weekly_paper_digest.models import CRITERIA, Item
from weekly_paper_digest.ranking import weighted_total
from weekly_paper_digest.stages import Analysis, Criterion, _analysis_system, _signals

load_dotenv(".env")

ROOT = Path.cwd()
OUT_DIR = ROOT / "state" / "analyses_neon_trial" / "caesura_deep_dive"
OUT_DIR.mkdir(parents=True, exist_ok=True)
TARGET_ID = "arxiv:2612.05410"

DEEP_DIVE_ADDENDUM = """

Deep-dive override for THIS paper ONLY (keep `tldr` ~350-450 characters / 2-3 tight sentences, keep the JSON schema identical, and follow the exact Scoring RUBRIC above — note that an Apache-2.0 release of code and weights counts as code evidence):
Go substantially deeper than a standard brief in `method`, `setup`, `results`, `limitations`, and `takeaways` (preserve concrete numbers, formulas, and ablations rather than compressing them away: `method` ~2,400-3,500 chars, `setup` ~1,200-1,800 chars, `results` 6-9 rich bullets with exact numbers and baselines, `limitations` ~800-1,200 chars, `takeaways` ~900-1,400 chars):
1. `method`: Explain the complete two-stage recipe concretely — Stage 1 audio-only conversational speech pretraining (exact architecture, looped/temporal+depth transformer details, parameter count e.g. 515M, Mimi codec tokens/codebooks/frame rate, masking/objectives) and Stage 2 text-aligned TTS fine-tuning (exact parameter count e.g. 621M, sequence layout of script + voice prompt + optional other-speaker turn, zero-initialization of new modules/inputs so fine-tuning starts cleanly from Stage 1, manner-level conditioning & inference guidance/CFG, text normalisation vs phonemes). Verify every number strictly against the attached PDF; never invent numbers not present in the PDF.
2. `setup`: Detail datasets and hours (Stage 1 ~96k h conversational data breakdown, Stage 2 ~7,053 h transcribed speech breakdown), compute/GPUs/training time/optimizer/schedule, inference latency/TTFA/RTF, evaluation sets & baselines, and the exact Apache-2.0 release scope (code, checkpoints, PyPI/demo).
3. `results`: Explicitly cover (a) controlled pretraining vs from-scratch ablations (codebook-1 and acoustic codebook validation loss gaps, and **exactly what UTMOS +0.9 is measured against** — exact baseline, equal reading budget, evaluation set, and single-take vs best-of-5 WER), (b) reading-error/text-normalisation/phoneme/manner-level/voice-prompt/other-speaker-turn ablations, (c) comparisons against commercial TTS systems (WER, speaking rate, single-take vs best-of-5, separate selector vs scoring ASR), and (d) runtime latency/RTF.
4. `limitations`: Detail every concrete limitation and negative finding reported in the PDF (no human MOS/listening eval, small 30-text comparison set, single training seed, other-speaker turn largely ignored, repetition/proper-noun/cloning weaknesses, codec/bandwidth limits, English-only, etc.).
5. `takeaways`: Alongside general speech-engineering lessons, include a dedicated paragraph analyzing direct relevance to **LoopCALM-TTS** (our flagship TTS line exploring audio-only conversational pretraining before text alignment): what transfers directly (zero-init transition from audio-only speech LM to text-aligned TTS, prosody/tempo/filler emergence from unlabelled conversation, text normalisation vs phoneme/model changes, manner CFG) and what caveats/risks to guard against (pretraining improves naturalness/acoustic loss without automatically improving single-take reading accuracy/WER, cross-turn conditioning failure, need for human listening evaluation beyond UTMOS).
"""


def main() -> None:
    cfg = load_config(ROOT / "config.yaml")
    # Verify config.yaml default was NOT changed
    assert cfg.models["analyze"] == "gemini-4-neon"
    assert cfg.thinking_levels.get("analyze") == "medium"

    raw_run = json.loads((ROOT / "data" / "2026-W50.json").read_text(encoding="utf-8"))
    raw_item = next(it for it in raw_run["items"] if it["id"] == TARGET_ID)
    item = Item.from_json(raw_item)

    cached_pdf = ROOT / "state" / "analyses_neon_trial" / "_ft_cache" / "arxiv-2612-05410-558cc8f5.pdf"
    if cached_pdf.exists():
        pdf_bytes = cached_pdf.read_bytes()
        ft_label = "PDF"
        print(f"Using cached full PDF: {cached_pdf} ({len(pdf_bytes):,} bytes)", flush=True)
    else:
        with make_client() as http_client:
            ft = fetch_fulltext(http_client, item)
        assert ft is not None and ft.pdf is not None, "Failed to fetch Caesura full PDF"
        pdf_bytes = ft.pdf
        ft_label = ft.label
        print(f"Fetched fresh full PDF ({len(pdf_bytes):,} bytes)", flush=True)

    authors_str = ", ".join(item.authors[:15]) or "unknown"
    sources_str = ", ".join(item.sources)
    code_str = item.code_url or "none listed"
    header = (
        f"Kind: {item.kind}\nTopic: {item.topic}\nTitle: {item.title}\nURL: {item.url}\n"
        f"Authors/owner: {authors_str}\n"
        f"Sources: {sources_str}\nSignals: {_signals(item)}\n"
        f"Code: {code_str}\n"
    )
    contents = [pdf_part(pdf_bytes), header + "The attached PDF is the full document."]
    system = _analysis_system(cfg) + DEEP_DIVE_ADDENDUM

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set")
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=300_000,
            retry_options=types.HttpRetryOptions(
                attempts=2, initial_delay=5, max_delay=20,
                http_status_codes=[408, 500, 502, 503, 504],
            ),
        ),
    )

    print("Calling gemini-4-neon with thinking_level=HIGH on full 18-page PDF...", flush=True)
    t0 = time.perf_counter()
    resp = client.models.generate_content(
        model="gemini-4-neon",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=Analysis,
            thinking_config=_thinking_config("high"),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        ),
    )
    dt = round(time.perf_counter() - t0, 2)

    parsed = resp.parsed if isinstance(resp.parsed, Analysis) else Analysis.model_validate_json(resp.text)
    scores = {}
    reasons = {}
    for c in CRITERIA:
        crit: Criterion = getattr(parsed.scores, c)
        scores[c] = max(1, min(5, crit.score))
        reasons[c] = crit.reason
    total = weighted_total(scores, cfg.weights)

    um = resp.usage_metadata.model_dump(exclude_none=True) if resp.usage_metadata is not None else {}
    finish = str(resp.candidates[0].finish_reason) if resp.candidates else "unknown"
    out = {
        "id": item.id,
        "title": item.title,
        "model": "gemini-4-neon",
        "model_version": getattr(resp, "model_version", None),
        "thinking_level": "high",
        "fulltext_source": ft_label,
        "fulltext": True,
        "latency_s": dt,
        "finish_reason": finish,
        "usage_metadata": um,
        "old_scores": raw_item["scores"],
        "old_total": raw_item["total"],
        "scores": scores,
        "reasons": reasons,
        "total": total,
        "summary": parsed.summary.model_dump(),
    }
    out_path = OUT_DIR / "caesura_high_result.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"DONE in {dt:.2f}s | finish={finish} | old={raw_item['total']} -> new={total}")
    print("OLD scores:", raw_item["scores"])
    print("NEW scores:", scores)
    print("Usage:", json.dumps(um, ensure_ascii=False))
    print("TLDR len:", len(out["summary"]["tldr"]), "chars:", out["summary"]["tldr"])
    for k in ("problem", "method", "setup", "limitations", "takeaways"):
        print(f"  {k}: {len(out['summary'][k])} chars")
    print(f"  results: {len(out['summary']['results'])} bullets, {sum(len(r) for r in out['summary']['results'])} chars")


if __name__ == "__main__":
    main()

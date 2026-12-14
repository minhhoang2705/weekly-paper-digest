from __future__ import annotations

import json
from pathlib import Path

ROOT = Path.cwd()
OUT_DIR = ROOT / "state" / "analyses_neon_trial" / "caesura_deep_dive"
old_run = json.loads((ROOT / "state" / "_backup-2026-12-08-caesura" / "2026-W50.json").read_text(encoding="utf-8"))
old_it = next(i for i in old_run["items"] if i["id"] == "arxiv:2612.05410")
new_it = json.loads((OUT_DIR / "caesura_high_result.json").read_text(encoding="utf-8"))

# Also grab original gemini-3.8-flash baseline from 2026-12-07 backup for completeness
orig38_path = ROOT / "state" / "_backup-2026-12-07" / "2026-W50.json"
orig38_it = None
if orig38_path.exists():
    d38 = json.loads(orig38_path.read_text(encoding="utf-8"))
    orig38_it = next((i for i in d38["items"] if i["id"] == "arxiv:2612.05410"), None)


def slen(s: dict) -> dict[str, int]:
    res = s.get("results") or []
    out = {
        "tldr": len(s.get("tldr") or ""),
        "problem": len(s.get("problem") or ""),
        "method": len(s.get("method") or ""),
        "setup": len(s.get("setup") or ""),
        "results_bullets": len(res),
        "results_chars": sum(len(x) for x in res),
        "limitations": len(s.get("limitations") or ""),
        "takeaways": len(s.get("takeaways") or ""),
    }
    out["total_chars"] = (
        out["tldr"] + out["problem"] + out["method"] + out["setup"]
        + out["results_chars"] + out["limitations"] + out["takeaways"]
        + sum(len(x) for x in (s.get("strengths") or []))
        + sum(len(x) for x in (s.get("weaknesses") or []))
        + len(s.get("context") or "")
    )
    return out


ol = slen(old_it["summary"])
nl = slen(new_it["summary"])
um = new_it.get("usage_metadata") or {}

lines = [
    "# Caesura Deep Re-analysis Comparison (`arxiv:2612.05410`)",
    "",
    "- **Paper:** *Learning to Speak Before Learning to Read: Conversational Speech Pretraining for Text-to-Speech* (Bagzhan Karl / Manifestro, 18-page PDF)",
    "- **Old live run:** `gemini-4-neon` (`thinking_level=medium`, W50 live merge `c679f1c`)",
    "- **New deep-dive run:** `gemini-4-neon` (`thinking_level=high`, full 18-page PDF, deep-dive prompt override; `config.yaml` default kept at `medium`)",
    f"- **Run telemetry (HIGH):** latency `{new_it['latency_s']}s`, finish `{new_it['finish_reason']}`, tokens: prompt `{um.get('prompt_token_count', 0):,}` + thoughts `{um.get('thoughts_token_count', 0):,}` + output `{um.get('candidates_token_count', 0):,}` = **`{um.get('total_token_count', 0):,}`**",
    "",
    "## 1. Scores & Rank (Unchanged by hand — scored strictly by RUBRIC)",
    "",
    "| Dimension | `3.8-flash` (W50 orig) | `4-neon` `medium` (old live) | `4-neon` `high` (new deep dive) | Delta (new vs old live) |",
    "|---|---:|---:|---:|---:|",
]
for c in ("novelty", "credibility", "technical", "impact", "evidence"):
    s38 = orig38_it["scores"][c] if orig38_it else "—"
    so = old_it["scores"][c]
    sn = new_it["scores"][c]
    lines.append(f"| {c.capitalize()} | {s38} | {so} | **{sn}** | {sn - so:+d} |")
t38 = f"{orig38_it['total']:.1f}" if orig38_it else "—"
lines += [
    f"| **Weighted Total (0–100)** | {t38} | {old_it['total']:.1f} | **{new_it['total']:.1f}** | {new_it['total'] - old_it['total']:+.1f} |",
    "| **W50 Rank** | Unranked (#15/45) | Unranked (#14/45) | **Unranked (#14/45, outside Top 10)** | 0 |",
    "",
    "- **Impact rubric check (`4/5`):** Justified under tightened rubric because the paper releases full Apache-2.0 code (`Manifestro/caesura` v0.1.0, PyPI `caesura-tts 0.1.0`), both checkpoints (`caesura-0.5B-pretrain` 515M and `caesura-0.6B` 621M), a public listening demo, and real-time inference (`102 ms` median TTFA, `RTF 0.35`). Still capped below 5 due to modest early adoption (8 GitHub stars, 2 HF upvotes) and missing full-band / voice cloning.",
    "- **Why score stayed `66.2` (outside Top 10):** `Evidence` stays `3/5` and `Credibility` stays `3/5` because there is zero human listening evaluation (MOS/ABX), a single training seed, a small 30-text commercial comparison set (comparing Caesura Best-of-5 against single-take commercial APIs), and the 5k-step scratch baseline was still converging.",
    "",
    "## 2. Summary Depth & Length",
    "",
    "| Field | Old (`medium`) | New (`high` deep dive) | Change |",
    "|---|---:|---:|---:|",
]
for k in ("tldr", "problem", "method", "setup", "results_bullets", "results_chars", "limitations", "takeaways", "total_chars"):
    ov, nv = ol[k], nl[k]
    pct = (nv / ov - 1) * 100 if ov else 0.0
    lines.append(f"| `{k}` | {ov:,} | {nv:,} | {pct:+.1f}% |")

lines += [
    "",
    "- `tldr` tightened from `552` → **`417` chars** (right on the `~400` char target).",
    "- Technical depth expanded ~`2.1×` overall (`7,114 → 14,918` chars), concentrated in `method` (`+75%`), `setup` (`+137%`), `results` (`+104%`, `5 → 8` bullets), `limitations` (`+101%`), and `takeaways` (`+242%`).",
    "",
    "## 3. Concrete Claims & Additions in New Deep Dive",
    "",
    "1. **Exact two-stage architecture & zero-init mechanics:** Adds exact Looped Temporal Transformer layout (`2 prelude + 4×4 core with adapter + 2 coda` = 8 unique layers / 20 layer applications, width 2,048, GQA 16/4 heads, SwiGLU 5,632, RoPE $10^4$), Depth Transformer (6L/1,024/16h), exact loss ($\\text{CE}_0 + 0.15\\sum_{k=1}^7 \\text{CE}_k + 10^{-4}\\text{ z-loss}$), zero-init prefix LM sequence `[S_c] context [S_p] prompt [S_t] text [S_y] speech [END]`, 6× higher LR for new parameters ($3\\cdot 10^{-4}$ vs $5\\cdot 10^{-5}$), 2-layer phoneme encoder (`CMUdict + g2pE`), and 91-code silent-frame masking rule (`0.56 s`).",
    "2. **Full data & single-GPU compute breakdown:** Documents ~96k h Stage 1 (94.6k h train, 86% below 8 kHz, 1 epoch = 14.3k steps ≈ 44 h on 1× RTX PRO 6000 Blackwell 96 GB), 7,053 h Stage 2 (3.88M clips, 16 kHz resampled to 24 kHz; only 135k of 555k context turns are true preceding turns), plus all 5 short post-training continuations (Table 1) and verbatim Whisper manner-level labeling (82.9% / 8.9% / 8.2%).",
    "3. **What `UTMOS +0.9` is actually measured against (Tables 2–3):** Explicitly pins down the controlled 5,000-step equal-reading-budget ablation (batch 96, BPE-only, normalized text, house voice, no manner level, 0.56 s pause limit) comparing **Pretrained A (from step 14,248)** vs **From-scratch B**: `+0.92` (`3.76` vs `2.84`) on the 30-text Comparison set and `+0.75` (`3.21` vs `2.46`) on Held-out (`3.21` vs `2.46`), alongside `-0.19` nats on codebook-0 and `-0.86` nats on codebooks 1–7 — while warning that the 5k-step scratch model had not yet converged and A actually had worse single-take Comparison WER (`0.154` vs `0.084`) due to `5/30` frame-limit hits.",
    "4. **Negative results from v0.1 (Table 10) & fine-grained limits:** Captures the failed earlier text-free 306M conditioning (`WER 0.66`), phoneme-cursor regression (`55%` vs `62%` hard-word recall), custom low-bitrate codec losing laughter/fillers (`42%/74%` vs Mimi `80%/91%`), and Best-of-5 WER reranking suppressing natural fillers (`2.44 → 1.90/100 words`).",
    "5. **LoopCALM-TTS flagship relevance (new dedicated analysis in `takeaways`):** Maps directly transferable practices (zero-init transition without freezing Stage 1 + 6× LR on new params, unlabelled conversational pretraining for tempo/fillers, text normalisation before architectural complexity, batched manner CFG at +4% latency) and 4 concrete risks to guard against (pretraining gains in UTMOS/loss do not guarantee single-take WER; false context pairs kill cross-turn conditioning; 16 kHz narrow-band data bottlenecks 24 kHz codecs; mandatory multi-seed human MOS/ABX).",
]

out_path = OUT_DIR / "comparison.md"
out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"Wrote {out_path} ({out_path.stat().st_size} bytes)")

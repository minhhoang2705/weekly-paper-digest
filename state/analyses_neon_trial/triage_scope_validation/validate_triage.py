from __future__ import annotations

import copy
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from weekly_paper_digest.config import Config, load_config
from weekly_paper_digest.http import make_client
from weekly_paper_digest.llm import LLM
from weekly_paper_digest.models import Item
from weekly_paper_digest.ranking import dedupe
from weekly_paper_digest.sources import PartialFailure, SourceContext, registry
from weekly_paper_digest.stages import TRIAGE_BATCH, TriageBatch, _signals, _topics
from weekly_paper_digest.state import State

load_dotenv(".env")

ROOT = Path.cwd()
BACKUP_DIR = ROOT / "state" / "_backup-2026-12-08-topic-scope"
OUT_DIR = ROOT / "state" / "analyses_neon_trial" / "triage_scope_validation"
OUT_DIR.mkdir(parents=True, exist_ok=True)
POOL_CACHE = OUT_DIR / "crawled_pool_cache.json"


class OldTriageRow(BaseModel):
    id: str
    speech_evidence: str = Field(description=(
        "Short phrase: the speech/voice input, output, model or evaluation that the item ITSELF builds or measures. "
        "'none' if speech/voice only appears as motivation, an example application, or one of many modalities in "
        "generic multimodal/agent/video work"
    ))
    relevant: bool = Field(description="false whenever speech_evidence is 'none'")
    topic: str = Field(description="One of the topic names, or 'Other'")
    promise: int = Field(description="1-5: how likely this is among the most important items of the week")


class OldTriageBatch(BaseModel):
    items: list[OldTriageRow]


def old_triage_system(cfg: Config) -> str:
    return (
        "You screen candidates for a weekly speech-technology digest.\n"
        f"In-scope topics:\n{_topics(cfg)}\n"
        "Mark relevant=true only when the item's MAIN contribution falls in one of these topics. "
        "Pure music/general audio, speaker verification alone, or incidental mentions of speech are not relevant. "
        "Speech recognition (ASR, speech-to-text, transcription, diarization) is out of scope unless it is only a "
        "component of an in-scope contribution. "
        "LLM papers are relevant only when they change how speech/voice systems are built or perform, shown by speech "
        "or audio input/output or by evaluation on speech/voice tasks. Generic LLM work (text reasoning, RL, agents, "
        "efficiency, safety) is NOT relevant, even if it names voice assistants as a possible application. "
        "promise: 1 = routine/incremental, 3 = solid, 5 = likely a standout of the week. "
        "Return exactly one row per input id."
    )


def new_triage_system(cfg: Config) -> str:
    allowed = ", ".join(cfg.topics)
    return (
        "You screen candidates for a weekly TTS and Voice AI digest.\n"
        f"In-scope topics (use ONLY these exact top-level keys for the `topic` field: {allowed}, or 'Other'; NEVER use sub-topic phrases as `topic`):\n{_topics(cfg)}\n"
        "Accepted item types (when substantive and in scope): research papers, model releases, benchmarks, datasets, "
        "open-source repos, speech/voice APIs, and engineering write-ups.\n"
        "Mark relevant=true ONLY when the item's MAIN contribution directly advances TTS or Voice AI in one of the "
        "in-scope topics (neural/expressive/emotional/conversational/on-device/multilingual/Vietnamese/code-switching/"
        "singing TTS, voice cloning/conversion, NVV/backchannels, prosody/style/voice direction, IPA/phoneme/pronunciation "
        "control, speech tokenizers/codecs, streaming/low-latency synthesis, full-duplex spoken dialogue, speech-language "
        "models, multimodal audio reasoning for voice, voice-agent speech-pipeline design, TTS evaluation/benchmarks, "
        "or production voice deployment).\n"
        "STRICT EXCLUSIONS (must set relevant=false, topic='Other', and a clear 'dropped: ...' reason):\n"
        "- AI agents & agent frameworks: EXCLUDE AI agents as a topic entirely — drop agent frameworks, orchestration, "
        "tool-use/coding/browser/enterprise/home-automation agents, roleplay chatbots, Claude/Codex skill wrappers, and "
        "general AI agent news, even if they mention a voice interface or assistant.\n"
        "- Generic AI / generic LLM news & releases: drop generic LLM launches, text reasoning/coding/RL/safety/efficiency "
        "work, generic multimodal/VLM work, and general corporate/product announcements (especially from broad RSS feeds "
        "such as OpenAI, Google, DeepMind, Microsoft, NVIDIA, AWS, Apple, Hugging Face Blog) UNLESS the item directly "
        "affects speech generation, spoken dialogue, speech-language models, multimodal audio reasoning, realtime voice "
        "systems, voice cloning, expressive speech, or voice-agent speech-pipeline design.\n"
        "- Low-signal repetition & spam: drop thin API/GUI wrappers, repackaged GGUF/quantization re-uploads with no novel speech "
        "engineering, cracked/portable commercial software repackages or generic desktop voice-changer apps (e.g. Voicemod/Voice.ai "
        "'Pro/Portable' repos without novel models or research), and PR/marketing fluff.\n"
        "- ASR-only & non-speech audio: drop standalone ASR, speech-to-text, transcription, diarization, speaker "
        "verification alone, and pure music/environmental audio (singing voice synthesis IS in scope under TTS).\n"
        "- Speech Understanding is LOW PRIORITY: only keep items directly tied to emotion/paralinguistics, prosody, "
        "speech evaluation, or multimodal audio reasoning relevant to voice AI; score promise conservatively (<=3 unless "
        "exceptional).\n"
        "promise: 1 = routine/incremental, 3 = solid, 5 = likely a standout of the week for TTS/Voice AI engineers. "
        "Return exactly one row per input id."
    )


def run_triage_detailed(
    llm: LLM,
    cfg: Config,
    items: list[Item],
    *,
    system: str,
    schema: type[BaseModel],
) -> dict[str, dict]:
    batches = [items[n:n + TRIAGE_BATCH] for n in range(0, len(items), TRIAGE_BATCH)]

    def run_batch(batch: list[Item]) -> dict[str, dict]:
        rows: dict[str, dict] = {}
        pending = batch
        for _ in range(2):
            payload = [
                {"id": i.id, "kind": i.kind, "title": i.title, "text": i.abstract[:900], "signals": _signals(i)}
                for i in pending
            ]
            res = llm.structured(cfg.models["triage"], system, [json.dumps(payload, ensure_ascii=False)], schema)
            wanted = {i.id for i in pending}
            for row in res.items:  # type: ignore[attr-defined]
                if row.id not in wanted:
                    continue
                d = row.model_dump()
                has_ev = d["speech_evidence"].strip().lower().strip(".") not in ("", "none")
                d["kept"] = bool(d["relevant"] and has_ev and d["topic"] in cfg.topics)
                d["unknown_topic_mismatch"] = bool(d["relevant"] and has_ev and d["topic"] not in cfg.topics)
                rows[row.id] = d
            pending = [i for i in batch if i.id not in rows]
            if not pending:
                break
        return rows

    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for part in pool.map(run_batch, batches):
            out.update(part)
    return out


def crawl_readonly(cfg: Config, since: datetime, now: datetime, state: State) -> list[Item]:
    raw: list[Item] = []
    with make_client() as client:
        ctx = SourceContext(client=client, cfg=cfg, since=since, now=now, week="2026-W50", state=state)
        for name, fetch in registry().items():
            if name == "isca":
                continue
            if not cfg.source(name):
                continue
            try:
                got = fetch(ctx)
            except PartialFailure as exc:
                got = exc.items
            except Exception as exc:  # noqa: BLE001
                print(f"  WARN source {name} failed: {exc}", flush=True)
                got = []
            print(f"  crawled {name}: {len(got)}", flush=True)
            raw.extend(got)
    return dedupe(raw)


def main() -> None:
    old_cfg = load_config(BACKUP_DIR / "config.yaml")
    new_cfg = load_config(ROOT / "config.yaml")
    w50_data = json.loads((ROOT / "data" / "2026-W50.json").read_text(encoding="utf-8"))
    w50_items = [Item.from_json(r) for r in w50_data["items"]]
    w50_ids = {i.id for i in w50_items}
    since = datetime.fromisoformat(w50_data["since"])
    now = datetime.now(timezone.utc)
    state = State.load(ROOT / "state" / "seen.json")

    if POOL_CACHE.exists():
        cached = json.loads(POOL_CACHE.read_text(encoding="utf-8"))
        unseen_pool = [Item.from_json(r) for r in cached["unseen_pool"]]
        new_gh_ids = set(cached["new_gh_ids"])
        old_gh_ids = set(cached["old_gh_ids"])
        print(f"Loaded cached pool: {len(unseen_pool)} unseen items", flush=True)
    else:
        print("=== Read-only crawl for W50 window ===", flush=True)
        crawled_new = crawl_readonly(new_cfg, since, now, state)
        all_raw = dedupe(crawled_new + w50_items)
        unseen_pool = [i for i in all_raw if (i.id in w50_ids) or (not state.is_seen(i, "2026-W50"))]
        new_gh_ids = {i.id for i in crawled_new if i.kind == "repo"}
        # Determine old_gh_ids from repo topics matching old_cfg github topics OR existing W50 repos
        old_gh_topic_set = set(old_cfg.sources["github"]["topics"])
        old_gh_ids = {i.id for i in w50_items if i.kind == "repo"} | {
            i.id for i in crawled_new
            if i.kind == "repo" and (set((i.signals.get("topics") or "").split(", ")) & old_gh_topic_set)
        }
        POOL_CACHE.write_text(json.dumps({
            "unseen_pool": [i.to_json() for i in unseen_pool],
            "new_gh_ids": sorted(new_gh_ids),
            "old_gh_ids": sorted(old_gh_ids),
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    old_kw = old_cfg.keyword_regex()
    new_kw = new_cfg.keyword_regex()

    def passes_prefilter(item: Item, kw_re, gh_ids: set[str]) -> bool:
        if item.kind == "repo":
            return item.id in gh_ids
        if item.kind == "model":
            return True
        return bool(kw_re.search(f"{item.title} {item.abstract}"))

    old_cands = [i for i in unseen_pool if passes_prefilter(i, old_kw, old_gh_ids)]
    new_cands = [i for i in unseen_pool if passes_prefilter(i, new_kw, new_gh_ids)]
    old_cand_ids = {i.id for i in old_cands}
    new_cand_ids = {i.id for i in new_cands}
    union_cands = [i for i in unseen_pool if (i.id in old_cand_ids or i.id in new_cand_ids)]

    # Also sample 10 raw RSS items from OpenAI/Google/Microsoft/AWS/etc. to explicitly test RSS generic-news dropping
    rss_vendor_samples = [
        i for i in unseen_pool
        if i.kind == "blog" and any(v in " ".join(i.sources) for v in ("OpenAI", "Google", "Microsoft", "AWS", "NVIDIA", "Apple", "Hugging Face"))
    ][:12]

    print(f"Pool: unseen={len(unseen_pool)}, old_pf={len(old_cands)}, new_pf={len(new_cands)}, union={len(union_cands)}, rss_vendor_sample={len(rss_vendor_samples)}", flush=True)

    llm = LLM()
    t0 = time.perf_counter()
    old_res = run_triage_detailed(llm, old_cfg, old_cands, system=old_triage_system(old_cfg), schema=OldTriageBatch)
    t1 = time.perf_counter()
    new_res = run_triage_detailed(llm, new_cfg, new_cands, system=new_triage_system(new_cfg), schema=TriageBatch)
    t2 = time.perf_counter()

    # Check any W50 items filtered out by GitHub topic narrowing via NEW prompt too
    extra_check = [i for i in w50_items if i.id not in new_res] + [i for i in rss_vendor_samples if i.id not in new_res]
    extra_check = dedupe(extra_check)
    extra_new = run_triage_detailed(llm, new_cfg, extra_check, system=new_triage_system(new_cfg), schema=TriageBatch) if extra_check else {}
    new_res_all = {**new_res, **extra_new}

    unknown_topic_mismatches = [iid for iid, row in new_res.items() if row.get("unknown_topic_mismatch")]
    print("Unknown topic mismatches in NEW triage:", len(unknown_topic_mismatches), unknown_topic_mismatches, flush=True)

    by_id = {i.id: i for i in dedupe(union_cands + rss_vendor_samples)}
    e2e_old_kept = {iid for iid in old_cand_ids if old_res.get(iid, {}).get("kept")}
    e2e_new_kept = {iid for iid in new_cand_ids if new_res.get(iid, {}).get("kept")}
    e2e_dropped = sorted(e2e_old_kept - e2e_new_kept)
    e2e_newly_kept = sorted(e2e_new_kept - e2e_old_kept)
    e2e_both_kept = sorted(e2e_old_kept & e2e_new_kept)

    w50_old_kept = [i.id for i in w50_items if old_res.get(i.id, {}).get("kept")]
    w50_new_kept_e2e = [i.id for i in w50_items if i.id in e2e_new_kept]
    w50_new_kept_prompt = [i.id for i in w50_items if new_res_all.get(i.id, {}).get("kept")]
    w50_dropped_e2e = [i.id for i in w50_items if i.id in e2e_old_kept and i.id not in e2e_new_kept]

    def fmt(iid: str) -> dict:
        it = by_id[iid]
        orow = old_res.get(iid)
        nrow = new_res.get(iid) or new_res_all.get(iid)
        return {
            "id": iid,
            "kind": it.kind,
            "sources": it.sources,
            "title": it.title,
            "in_w50_data": iid in w50_ids,
            "in_old_prefilter": iid in old_cand_ids,
            "in_new_prefilter": iid in new_cand_ids,
            "old_kept": bool(orow and orow.get("kept") and iid in old_cand_ids),
            "old_topic": orow.get("topic") if orow else None,
            "old_promise": orow.get("promise") if orow else None,
            "new_kept_e2e": bool(nrow and nrow.get("kept") and iid in new_cand_ids),
            "new_kept_prompt": bool(nrow and nrow.get("kept")),
            "new_topic": nrow.get("topic") if nrow else None,
            "new_promise": nrow.get("promise") if nrow else None,
            "new_reason": nrow.get("reason") if nrow else ("dropped: prefilter/github-topic" if iid not in new_cand_ids else None),
            "new_evidence": nrow.get("speech_evidence") if nrow else None,
        }

    report = {
        "timing_s": {"old_triage": round(t1 - t0, 2), "new_triage": round(t2 - t1, 2)},
        "unknown_topic_mismatches": unknown_topic_mismatches,
        "counts": {
            "union_candidates": len(union_cands),
            "old_prefilter": len(old_cands),
            "new_prefilter": len(new_cands),
            "only_in_old_prefilter": len(old_cand_ids - new_cand_ids),
            "only_in_new_prefilter": len(new_cand_ids - old_cand_ids),
            "e2e_old_kept": len(e2e_old_kept),
            "e2e_new_kept": len(e2e_new_kept),
            "e2e_both_kept": len(e2e_both_kept),
            "e2e_dropped": len(e2e_dropped),
            "e2e_newly_kept": len(e2e_newly_kept),
            "w50_45_old_kept": len(w50_old_kept),
            "w50_45_new_kept_e2e": len(w50_new_kept_e2e),
            "w50_45_new_kept_prompt_only": len(w50_new_kept_prompt),
            "w50_45_dropped_e2e": len(w50_dropped_e2e),
            "rss_vendor_samples_tested": len(rss_vendor_samples),
            "rss_vendor_samples_dropped": sum(1 for i in rss_vendor_samples if not new_res_all.get(i.id, {}).get("kept")),
        },
        "dropped": [fmt(iid) for iid in e2e_dropped],
        "newly_kept": [fmt(iid) for iid in e2e_newly_kept],
        "w50_45_dropped": [fmt(iid) for iid in w50_dropped_e2e],
        "rss_vendor_checks": [fmt(i.id) for i in rss_vendor_samples],
        "topic_changes_both_kept": [
            {
                "id": iid,
                "title": by_id[iid].title,
                "old_topic": old_res[iid]["topic"],
                "new_topic": new_res[iid]["topic"],
                "old_promise": old_res[iid]["promise"],
                "new_promise": new_res[iid]["promise"],
            }
            for iid in e2e_both_kept
            if old_res[iid]["topic"] != new_res[iid]["topic"]
        ],
    }
    (OUT_DIR / "triage_comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== COUNTS ===")
    print(json.dumps(report["counts"], ensure_ascii=False, indent=2))
    print("\n=== DROPPED (all) ===")
    for x in report["dropped"]:
        print(f"  - [{x['kind']}] {x['id']} | old={x['old_topic']}(p={x['old_promise']}) | reason={x['new_reason']} | {x['title'][:75]}")
    print("\n=== NEWLY KEPT (all) ===")
    for x in report["newly_kept"]:
        src = "new-kw/gh" if not x["in_old_prefilter"] else "prompt-flip"
        print(f"  + [{x['kind']}] {x['id']} ({src}) -> {x['new_topic']}(p={x['new_promise']}) | reason={x['new_reason']} | {x['title'][:75]}")
    print("\n=== RSS VENDOR SAMPLES ===")
    for x in report["rss_vendor_checks"]:
        print(f"  RSS {x['sources']} kept={x['new_kept_prompt']} | {x['new_reason']} | {x['title'][:75]}")


if __name__ == "__main__":
    main()

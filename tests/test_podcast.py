"""The podcast without network: fake Gemini clients, a fake `gh`, and real files."""
import json
import math
import os
import shutil
import subprocess
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from weekly_paper_digest.config import PodcastConfig, load_config
from weekly_paper_digest.podcast import produce as produce_module
from weekly_paper_digest.podcast.audio import PAUSE_SECONDS, assemble
from weekly_paper_digest.podcast.checks import LENGTHS, count_syllables, script_errors, segment_errors
from weekly_paper_digest.podcast.cost import BudgetExceeded, CostLedger, price
from weekly_paper_digest.podcast.episode import audio_bases, load_episodes
from weekly_paper_digest.podcast.items import Slot, select_slots
from weekly_paper_digest.podcast.publish import Releases, claim_attempt, plan, publish, read_attempts
from weekly_paper_digest.podcast.script import (
    AI_DISCLOSURE, TURNS, ScriptRejected, fact_check, script_schema, write_script,
)
from weekly_paper_digest.podcast.speech import (
    BYTES_PER_SECOND, SpeechFailed, duration_problem, speakable, synthesize,
)

WEEK = "2026-W52"
SETTINGS = PodcastConfig(enabled=True, deep_items=1, brief_items=1)


BASES = audio_bases(load_config(Path("config.yaml")))


def filler(syllables: int) -> str:
    return " ".join(["âm"] * syllables)


def turns(*texts: str) -> list[dict]:
    return [{"speaker": "host" if n % 2 == 0 else "expert", "text": text} for n, text in enumerate(texts)]


def run_data() -> dict:
    return {"week": WEEK, "items": [
        {"rank": 2, "id": "gh:org/tool", "kind": "repo", "title": "org/tool-kit",
         "summary": {"tldr": "Repo hỗ trợ 30 ngôn ngữ.", "weaknesses": ["không dùng tới"]}},
        {"rank": 1, "id": "arxiv:1", "kind": "paper", "title": "Fast-Speech3",
         "summary": {"tldr": "WER 4,5 phần trăm ở chế độ offline, 7,2 phần trăm khi streaming."}},
        {"rank": None, "id": "arxiv:9", "kind": "paper", "title": "Unranked", "summary": {"tldr": "x"}},
    ]}


@pytest.fixture
def slots():
    return select_slots(run_data(), SETTINGS)


def deep(sentence: str) -> list[dict]:
    """A deep segment of the expected six turns, about 420 syllables, saying `sentence`."""
    return turns(filler(60), f"{sentence} {filler(45)}", *[filler(79)] * 4)


def good_segments() -> dict:
    return {
        "intro": turns(filler(45), filler(45)),
        "item_01": deep("WER 4,5 phần trăm khi offline."),
        "item_02": turns(filler(75), "Repo này hỗ trợ 30 ngôn ngữ. " + filler(70)),
    }


class FakeLLM:
    """Answers LLM.structured from a list: segments for a writer call, findings for a check."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def structured(self, model, system, contents, schema, *, thinking_level=None, max_output_tokens=None,
                   on_usage=None):
        self.calls.append(json.loads(contents[0]))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        on_usage(SimpleNamespace(prompt_token_count=1000, candidates_token_count=500, thoughts_token_count=100))
        if schema.__name__ == "Verdict":
            return schema.model_validate({"findings": reply})
        wanted = [s["key"] for s in self.calls[-1]["segments"]]
        ids = {s["key"]: s["item_id"] for s in self.calls[-1]["segments"]}
        return schema.model_validate({key: {"item_id": ids[key], "turns": reply[key]} for key in wanted})


# ---------------------------------------------------------------------------- items and schema

def test_slots_are_the_intro_then_the_ranked_items_in_rank_order(slots):
    assert [(s.key, s.role, s.item_id, s.kind) for s in slots] == [
        ("intro", "intro", None, None),
        ("item_01", "deep", "arxiv:1", "paper"),
        ("item_02", "brief", "gh:org/tool", "repo"),
    ]
    assert "weaknesses" not in slots[2].summary


def test_a_github_release_is_handed_to_the_writer_as_a_release():
    run = run_data()
    run["items"][0]["id"] = "gh-release:org/tool@v2"
    assert [s.kind for s in select_slots(run, SETTINGS)] == [None, "paper", "release"]


def test_chosen_ranks_are_discussed_in_depth_and_heard_first():
    slots = select_slots(run_data(), SETTINGS, deep_ranks={2})
    assert [(s.key, s.role, s.item_id) for s in slots] == [
        ("intro", "intro", None),
        ("item_01", "deep", "gh:org/tool"),
        ("item_02", "brief", "arxiv:1"),
    ]


@pytest.mark.parametrize("ranks", [{3}, {1, 9}, set()])
def test_a_rank_the_episode_does_not_cover_is_refused(ranks):
    with pytest.raises(ValueError, match="ranks 1, 2"):
        select_slots(run_data(), SETTINGS, deep_ranks=ranks)


def test_schema_requires_every_segment_in_order_with_its_own_item_id(slots):
    schema = script_schema(slots)
    assert list(schema.model_fields) == ["intro", "item_01", "item_02"]
    assert schema.model_json_schema()["required"] == ["intro", "item_01", "item_02"]
    full = {s.key: {"item_id": s.item_id or s.key, "turns": turns(*["a"] * TURNS[s.role][0])} for s in slots}
    schema.model_validate(full)
    with pytest.raises(ValidationError):  # only the intro came back
        schema.model_validate({"intro": full["intro"]})
    with pytest.raises(ValidationError):  # another item's content in this slot
        schema.model_validate({**full, "item_01": {**full["item_01"], "item_id": "gh:org/tool"}})


# ---------------------------------------------------------------------------- code checks

def test_a_good_script_passes(slots):
    assert script_errors(slots, good_segments(), WEEK) == {}


@pytest.mark.parametrize("sentence, message", [
    ("Đạt 9,9 phần trăm.", "number '9,9' is not in the source"),
    ("Hỗ trợ 30 ngôn ngữ.", "number '30' is not in the source"),       # true of the other item
    ("Đạt 4.5 phần trăm.", "not in Vietnamese format"),
    ("So với Qwen3 thì hơn.", "name 'Qwen3' is not in the source"),
    ("Xem <laugh> nhé.", "markup"),
    ("Nói |ừ| nhé.", "markup"),
    ("Xem https://evil.example nhé.", "markup"),
])
def test_number_name_and_markup_errors_are_found(slots, sentence, message):
    segments = good_segments()
    segments["item_01"] = deep(sentence)
    for final in (False, True):  # the lenient last pass is lenient about length only
        assert any(message in error for error in script_errors(slots, segments, WEEK, final=final)["item_01"])


def test_one_speaker_alone_is_an_error(slots):
    segments = good_segments()
    segments["item_02"] = [{"speaker": "host", "text": filler(150)}]
    assert "both host and expert must speak" in script_errors(slots, segments, WEEK, final=True)["item_02"]


def test_syllable_range_per_segment_and_for_the_episode(slots):
    segments = good_segments()
    segments["item_02"] = turns(filler(20), filler(20))
    assert ("too short: make this segment about 250% longer (it has 40 syllables)"
            in script_errors(slots, segments, WEEK)["item_02"])

    # Each segment inside its own range, the episode still too short.
    short = {"intro": turns(filler(35), filler(35)), "item_01": turns(filler(170), filler(170)),
             "item_02": turns(filler(55), filler(55))}
    errors = script_errors(slots, short, WEEK)
    # 85 syllables are missing: the two segments furthest from their target cover that, the intro stays.
    assert set(errors) == {"item_01", "item_02"}
    assert all("the episode is too short" in e for found in errors.values() for e in found)


@pytest.mark.parametrize("syllables, accepted", [(50, False), (60, True), (270, True), (290, False)])
def test_the_last_pass_rejects_a_segment_only_when_nearly_empty_or_running_away(slots, syllables, accepted):
    segments = good_segments()
    segments["item_02"] = turns(filler(syllables // 2), filler(syllables - syllables // 2))
    assert "item_02" in script_errors(slots, segments, WEEK)  # the first draft is held to 100 to 200
    errors = script_errors(slots, segments, WEEK, final=True)
    assert (errors == {}) is accepted
    if not accepted:
        assert any(f"(it has {syllables} syllables)" in e for e in errors["item_02"])


# Speech of the chosen voices, measured on a whole episode.
SYLLABLES_PER_MINUTE = 241


@pytest.mark.parametrize("minutes, first_pass, last_pass", [
    (9.8, False, False), (10.1, False, True), (11.0, False, True), (11.4, True, True), (12.0, True, True),
    (12.6, True, True), (13.1, False, True), (14.8, False, True), (15.2, False, False),
])
def test_a_full_episode_is_about_twelve_minutes_long(minutes, first_pass, last_pass):
    """Five deep and five brief items, pauses and the fixed AI notice included."""
    roles = ["intro"] + ["deep"] * 5 + ["brief"] * 5
    full = [Slot(key=f"s{n}", role=role) for n, role in enumerate(roles)]
    speech_minutes = minutes - len(roles[1:]) * PAUSE_SECONDS / 60
    syllables = speech_minutes * SYLLABLES_PER_MINUTE - count_syllables(AI_DISCLOSURE)
    factor = syllables / sum(LENGTHS[role][0] for role in roles)
    script = {}
    for slot in full:
        length = round(LENGTHS[slot.role][0] * factor)
        script[slot.key] = turns(filler(length // 2), filler(length - length // 2))
    assert (script_errors(full, script, WEEK) == {}) is first_pass
    assert (script_errors(full, script, WEEK, final=True) == {}) is last_pass


# Syllables per turn (host, expert) in a first draft and in its rewrite, both written by the model:
# it answers at greater length than it is asked to.
@pytest.mark.parametrize("host, expert", [(30, 115), (21, 102)])
def test_the_fewest_turns_at_the_measured_length_make_an_episode(host, expert):
    roles = ["intro"] + ["deep"] * 5 + ["brief"] * 5
    full = [Slot(key=f"s{n}", role=role) for n, role in enumerate(roles)]
    script = {}
    for slot in full:
        lengths = [56, 56] if slot.role == "intro" else [host, expert] * (TURNS[slot.role][0] // 2)
        script[slot.key] = turns(*[filler(length) for length in lengths])
    assert script_errors(full, script, WEEK, final=True) == {}


def says(slots, source: str, sentence: str) -> list[str]:
    """Figure errors for `sentence` when the deep item's summary says `source`."""
    slot = replace(slots[1], summary={"tldr": source})
    errors = segment_errors(slot, turns(sentence, "Vâng."), slots, WEEK)
    return [e for e in errors if "number" in e or "dash" in e]


@pytest.mark.parametrize("source, sentence", [
    ("Mô hình 581.4 M tham số.", "Mô hình 581,4 triệu tham số."),
    ("Kho 20.8 K ngữ cảnh.", "Kho 20,8 nghìn ngữ cảnh."),
    ("Front-end W2V-BERT (0.58 B).", "Front-end 0,58 tỷ."),
    ("Chạy bản 0.8 trước đó.", "Chạy bản 0.8 trước đó."),
    ("Repo Python 3.10+ chạy được.", "Cần Python 3.10 để chạy."),
    ("So với MiniCPM-o 4.5 thì hơn.", "Hơn MiniCPM-o 4.5 rõ rệt."),
    ("Nâng cấp lên v 1.10 rồi.", "Đã lên v 1.10 rồi."),
    ("Dùng Kokoro 0.8 để đọc.", "Giọng Kokoro 0.8 đọc."),
    ("Chọn E trong [0,1024] lượt.", "Từ 0 đến 1.024 lượt."),
    (r"Các lớp {3,7,\dots,63} được chọn.", "Lớp 3, lớp 7, đến lớp 63."),
    ("Cần 5,212 B trong SRAM.", "Cần 5.212 byte SRAM."),  # here B is bytes, not billions
    ("Hợp nhất 2 kênh và 8000 ký tự.", "Gộp 2 kênh, 8.000 ký tự."),  # "kênh" is not "nghìn"
    ("Repo vLLM 0.19 đã ra.", "Trên vLLM 0.19 nhé."),
    ("Ra mắt release 0.8 hôm nay.", "Đây là bản 0.8 đó."),
    ("Chạy **30.000** frames.", "Chạy 30.000 frame."),  # a count, so the dot marks thousands
    ("Độ dài ~1.200 từ.", "Khoảng 1.200 từ."),
    ("Tập đánh giá (N=3.599).", "Gồm 3.599 mẫu."),
    ("Dùng batch size 2.048.", "Batch 2.048 nhé."),
    ("Tổng 15.883 chunk.", "Tổng 15.883 chunk."),
    ("Không nhãn 12.183–20.135 giờ.", "Từ 12.183 giờ."),
    ("Chạy 4.096 môi trường song song.", "Chạy 4.096 môi trường."),
    ("Đạt MOS 4.212/5.", "Đạt MOS 4,212 trên 5."),
    ("Nền có base 4.0 B.", "Nền 4 tỷ tham số."),
    ("Cấu hình v1 M=8.", "M bằng 8."),
    ("Đo ở SNR $[-8,15]$ dB.", "SNR từ âm 8 đến 15 dB."),
    ("Trễ trong [0,5) giây.", "Từ 0 đến 5 giây."),
    ("Cặp $(0,1)$ được xét.", "Giá trị 0 và 1."),
    ("Điểm (0,95) là cao.", "Đạt 0,95."),  # round brackets outside a formula: a decimal
    ("Chạy trên LineageOS 18.1.", "Trên LineageOS 18.1 nhé."),
    # Releases numbered past twenty, and a name with an underscore, are still versions.
    ("Gồm 11 lớp (chiều ẩn 1.024).", "Chiều ẩn 1.024 nhé."),
    ("Đầu ra chỉ tốn 2.048 FLOPs.", "Chỉ tốn 2.048 FLOPs."),
    ("Chạy 1.000 full-label permutations.", "Hoán vị 1.000 lần."),
    ("Dùng Common Voice 23.0 để học.", "Dùng Common Voice 23.0 nhé."),
    ("Học trên Common Voice Irish 27.0.", "Common Voice Irish 27.0 đó."),
    ("Cài trên Ubuntu 22.04.", "Trên Ubuntu 22.04 nhé."),
    ("ASR parakeet-tdt_ctc-0.6b-ja đó.", "Đó là bản 0.6."),
    ("Giọng Kokoro-82M 1.1 đọc.", "Kokoro-82M 1.1 đọc."),
    ("Giảm WER 14.4 điểm.", "WER giảm 14,4."),
    ("Nhanh hơn 1.6x-3.1x.", "Nhanh 1,6x-3,1x."),
    ("Từ ngày 12-14 tháng này.", "Ngày 12-14 tháng này."),
    # Counts before words that no list of counted things had.
    ("Hơn 10.000 giờ tương tác.", "Hơn 10.000 giờ."),
    ("Gồm 229.388 giờ trên 41 ngôn ngữ.", "Gồm 229.388 giờ."),
    ("Bootstrap theo nhóm 1.000 lần.", "Bootstrap 1.000 lần."),
    ("Chứa 132.018 thẻ instruction.", "Có 132.018 thẻ."),
    ("Tổng 1.800 lượt gọi.", "Có 1.800 lượt."),
    ("Xử lý hơn 7.000 RTFx.", "Hơn 7.000 lần thời gian thực."),
    ("Total Latency đạt 1.101–1.192 ms.", "Trễ 1.101 mili giây."),
])
def test_a_figure_said_the_vietnamese_way_matches_the_summary(slots, source, sentence):
    assert says(slots, source, sentence) == []


@pytest.mark.parametrize("source, sentence", [
    ("Mô hình 581.4 M tham số.", "Mô hình 581,4 tham số."),  # a million times too small
    ("Đạt RTF 0.15 trên CPU.", "Đạt RTF 0.15 trên CPU."),  # a score takes the comma
    ("Đạt RTF 0.8 trên CPU.", "Đạt RTF 0.8 trên CPU."),
    ("Điểm UTMOS 2.58 khá cao.", "Điểm UTMOS 2.58 khá cao."),
    ("So với Parler-TTS 0.19 thì hơn.", "So với Parler-TTS 0.19 thì hơn."),
    # "X.YYY" that is a decimal can not be said as thousands.
    ("Đạt MOS 4.212/5.", "Đạt MOS 4.212 trên 5."),
    ("Đạt MOS 4.212/5.", "Đạt 4212 mẫu."),
    ("WER 2.850 trên tập.", "WER 2.850."),
    ("SIM đạt 1.000 on seen.", "Đạt 1.000 điểm."),
    ("Ngữ cảnh 1.500 K.", "Đạt 1.500 nghìn."),
    # A measurement with three decimals, whatever stands after it.
    ("CA2D đạt 4.154 ViSQOL-A.", "Đạt 4.154 điểm."),
    ("DNSMOS đạt $3.701\\pm0.256$.", "Đạt 3.701 điểm."),
    ("WER 2.385 lên 2.754 EduCS-sub.", "Lên 2.754."),
    ("Mô hình đạt WER 10.950%.", "WER 10.950 phần trăm."),
    ("SIM đạt 69.137, vượt trội.", "SIM đạt 69.137."),
    ("Sinh 12.678 s âm thanh.", "Sinh 12.678 giây."),
    # "5,212 B" is bytes, "4.0 B" is billions, and a letter in a formula is neither.
    ("Vòng đệm 5,212 B trong SRAM.", "Tốn 5.212 tỷ byte."),
    ("Bộ nhớ 150,528 B/fr.", "Tốn 150.528 tỷ byte."),
    ("Nền có base 4.0 B.", "Chỉ có 4 tham số."),
    (r"Tỷ lệ $\log_2 M$ bit.", "Là 2 triệu."),
    (r"Điểm Brier ($10^4 B$).", "Là 4 tỷ."),
    ("Cấu hình 1 M=8.", "Có 1 triệu."),
    # Past a second a latency is written with a thousands dot, so this one is not one and a bit.
    ("Total Latency đạt 1.101–1.192 ms.", "Trễ 1,101 mili giây."),
    # A score is not a version.
    ("Giảm WER 14.4 điểm.", "Đạt WER 14.4."),
    ("Đạt OIS 51.8.", "Đạt OIS 51.8."),
    ("Moshi 29.5 là mốc so sánh.", "Moshi 29.5 đó."),
    ("Đạt Recall 0.8.", "Đạt Recall 0.8."),
    ("Đạt MOS 4.5.", "Đạt MOS 4.5."),
    ("Omni-7B 10.7 trên tập.", "Omni-7B 10.7 đó."),
    ("Đạt điểm MMSU 90.6.", "Đây là bản 90.6."),
    ("Đạt OIS 51.8.", "Chạy bản 51.8."),
    ("Đạt Recall 0.8.", "Đạt bản 0.8."),
    # Members of a list are never one decimal.
    ("Đo ở SNR $[-8,15]$ dB.", "Đạt 8,15 dB."),
    ("Cặp $(0,1)$ được xét.", "Đạt 0,1."),
    ("Trễ trong [0,5) giây.", "Trễ 0,5 giây."),
    # A dash between a larger and a smaller figure is a date or a change, not a range.
    ("Ra ngày 14-12.", "Ra ngày 14-12."),
    ("Bản 2026-12.", "Bản 2026-12."),
    ("Ngày 2026-01-15.", "Ngày 2026-01-15."),
    ("WER 14,4 và 12,1.", "WER 14,4-12,1."),
])
def test_a_figure_in_english_form_is_still_an_error(slots, source, sentence):
    assert says(slots, source, sentence)


def test_a_version_number_copied_from_the_source_is_allowed(slots):
    first = slots[1]
    slots[1] = replace(first, summary={"tldr": first.summary["tldr"] + " So với CosyVoice 2.5."})
    segments = good_segments()
    segments["item_01"] = deep("Hơn CosyVoice 2.5.")
    assert script_errors(slots, segments, WEEK) == {}
    segments["item_01"] = deep("Hơn CosyVoice 3.5.")
    assert any("3.5" in e for e in script_errors(slots, segments, WEEK)["item_01"])


# Written like the stored summaries: decimal points, units, sets and version labels.
REAL_SUMMARY = (
    "VStyle từ 3.43 lên **4.57** (EN). TTFA **1.448 s** (hạng 29/41), trễ 0.589 s p50, WER 4.5% và RTF 0.15. "
    "Trên 1× B200 và FDB v1.5, so với Qwen 2.5, GPT-4.1-mini và Gemini 3.1 Live 0.77; bản 1.2.1. "
    "Cửa sổ $\\omega\\in\\{0,1,2\\}$, điểm 4,61 trên 1.020 câu, đạt 90.5%. Cosine 0,733; chờ [0.3,3] s; bước $(1,0.5,0)$; ảnh 224x448."
)


def number_errors(slots, sentence: str) -> list[str]:
    slot = replace(slots[1], summary={"tldr": REAL_SUMMARY})
    found = segment_errors(slot, turns(sentence, "Vâng."), slots, WEEK)
    return [e for e in found if e.startswith("turn")]


@pytest.mark.parametrize("sentence", [
    "Điểm lên 4,57.", "Mất 1,448 giây.", "Trễ 0,589 giây.", "Gồm 1.020 câu.", "Chạy trên B200 và v1.5.",
    "So với Qwen 2.5 và GPT-4.1-mini.", "Hơn Gemini 3.1 Live ở mức 0,77.", "Đây là bản 1.2.1.",
    "Cửa sổ 0, 1 hoặc 2.", "Đạt 90,5 phần trăm.", "Được 4,61 điểm.", "Cosine 0,733.",
    "Chờ từ 0,3 đến 3 giây.", "Bước 0,5.", "Ảnh 224x448.",
])
def test_correct_figures_from_an_english_style_summary_pass(slots, sentence):
    assert number_errors(slots, sentence) == []


@pytest.mark.parametrize("sentence", [
    "Điểm lên 4.57.", "Mất 1.448 giây.", "Trễ 0.589 giây.", "WER 4.5 phần trăm.", "RTF 0.15.",
    "Đạt 90.5 phần trăm.", "Điểm 3.43.",
])
def test_an_english_decimal_point_is_an_error_to_rewrite(slots, sentence):
    assert any("Vietnamese format" in e for e in number_errors(slots, sentence))


@pytest.mark.parametrize("sentence", [
    "Mất 1448 mili giây.", "Trễ 589 mili giây.", "Được 61 điểm.", "Chạy trên B2.", "Bản v1.",
    "So với Qwen 3.5.", "Đây là bản 1.2.3.", "Được 733 điểm.",
])
def test_misread_split_or_partial_figures_and_names_are_not_in_the_source(slots, sentence):
    assert number_errors(slots, sentence) != []


def test_the_schema_limits_turns_per_segment(slots):
    # Eight turns are more than a deep item may have.
    full = {s.key: {"item_id": s.item_id or s.key, "turns": turns(*["a"] * 8)} for s in slots}
    with pytest.raises(ValidationError):
        script_schema(slots).model_validate(full)


def test_syllables_count_vietnamese_words_numbers_and_acronyms():
    assert count_syllables("mô hình nói") == 3
    assert count_syllables("TTS") == 3
    assert count_syllables("4,5") == 3  # bốn phẩy năm


# ---------------------------------------------------------------------------- writing and fact check

def planted_wrong_condition() -> dict:
    """4,5 percent is in the summary, but for offline, not for streaming."""
    segments = good_segments()
    segments["item_01"] = deep("WER 4,5 phần trăm khi streaming.")
    return segments


SERIOUS = [{"segment": "item_01", "quote": "4,5 phần trăm khi streaming", "problem": "4,5 is the offline figure",
            "severity": "serious"}]


def test_a_right_number_on_the_wrong_condition_passes_the_code_check(slots):
    assert script_errors(slots, planted_wrong_condition(), WEEK) == {}


def test_a_serious_finding_rewrites_only_that_segment(slots):
    llm = FakeLLM(planted_wrong_condition(), SERIOUS, {"item_01": good_segments()["item_01"]}, [])
    segments, findings = write_script(llm, CostLedger(1.5), SETTINGS, WEEK, slots)
    assert segments == good_segments() and findings == []
    check, rewrite = llm.calls[1], llm.calls[2]
    checked = next(s for s in check["segments"] if s["segment"] == "item_01")
    assert "offline" in checked["source"]["summary"]["tldr"] and "streaming" in checked["turns"][1]["text"]
    assert [s["key"] for s in rewrite["segments"]] == ["item_01"]
    assert "4,5 is the offline figure" in rewrite["segments"][0]["fix_these_problems"][0]
    assert [s["segment"] for s in llm.calls[3]["segments"]] == ["item_01"]


def test_a_serious_finding_left_after_the_rewrite_means_no_episode(slots):
    llm = FakeLLM(planted_wrong_condition(), SERIOUS, {"item_01": planted_wrong_condition()["item_01"]}, SERIOUS)
    with pytest.raises(ScriptRejected, match="4,5 is the offline figure"):
        write_script(llm, CostLedger(1.5), SETTINGS, WEEK, slots)


def long_segments() -> dict:
    """About 710 syllables where 604 to 679 are aimed at: too long, and nothing else wrong."""
    segments = good_segments()
    segments["item_02"] = turns(filler(95), "Repo này hỗ trợ 30 ngôn ngữ. " + filler(95))
    return segments


def test_a_script_still_too_long_after_the_rewrite_is_kept(slots):
    llm = FakeLLM(long_segments(), [], {"item_02": long_segments()["item_02"]}, [])
    segments, _ = write_script(llm, CostLedger(1.5), SETTINGS, WEEK, slots)
    assert segments == long_segments() and len(llm.calls) == 4  # the length did cost a rewrite


def test_a_segment_still_nearly_empty_after_the_rewrite_means_no_episode(slots):
    segments = good_segments()
    segments["item_02"] = turns(filler(20), filler(20))
    llm = FakeLLM(segments, [], {"item_02": segments["item_02"]}, [])
    with pytest.raises(ScriptRejected, match=r"make this segment about 250% longer \(it has 40 syllables\)"):
        write_script(llm, CostLedger(1.5), SETTINGS, WEEK, slots)


def test_a_rewrite_is_never_given_a_length_that_differs_from_the_one_asked_for(slots):
    segments = good_segments()
    segments["item_01"] = turns(*[filler(100)] * 5, "WER 4,5 phần trăm khi offline. " + filler(100))
    llm = FakeLLM(segments, [], {"item_01": good_segments()["item_01"]}, [])
    write_script(llm, CostLedger(1.5), SETTINGS, WEEK, slots)
    problems = " ".join(p for s in llm.calls[2]["segments"] for p in s["fix_these_problems"])
    assert "cut about" in problems
    # The instructions ask for 315 syllables; no other target may appear beside them.
    assert not any(number in problems for number in ("420", "340", "500", "2688", "3020", "604", "679"))


def test_minor_findings_alone_do_not_cost_a_rewrite(slots):
    minor = [{**SERIOUS[0], "severity": "minor"}]
    llm = FakeLLM(good_segments(), minor)
    assert write_script(llm, CostLedger(1.5), SETTINGS, WEEK, slots)[1] == minor
    assert len(llm.calls) == 2


def test_fact_check_returns_findings_for_known_segments_only(slots):
    llm = FakeLLM([{**SERIOUS[0], "segment": "item_07"}])
    with pytest.raises(ScriptRejected):
        fact_check(llm, CostLedger(1.5), SETTINGS, slots, slots, good_segments())


# ---------------------------------------------------------------------------- hyphens and timestamps

def test_hyphens_between_words_are_not_sent_to_the_voices():
    assert speakable("Qwen3-TTS và speech-to-speech, CosyVoice-3") == "Qwen3 TTS và speech to speech, CosyVoice 3"
    assert speakable("độ lệch -0,5 và khoảng 1-2") == "độ lệch âm không phẩy năm và khoảng một đến hai"


@pytest.mark.parametrize("written, spoken", [
    ("Qwen3.5-4B", "Qwen3.5 4B"),
    ("Qwen3.5-35B-A3B", "Qwen3.5 35B A3B"),
    ("mô hình Llama-3.1-8B đó", "mô hình Llama 3.1 8B đó"),
    ("CosyVoice3-0.5B-2512", "CosyVoice3 0.5B 2512"),
    ("nhanh hơn 8-10x, từ 2.5-3 giây", "nhanh hơn tám đến mười lần, từ 2.5-3 giây"),
    ("nhanh — và nhỏ—gọn", "nhanh, và nhỏ, gọn"),
    ("âm thanh – văn bản", "âm thanh, văn bản"),
    ("mô hình 3D-aware, 8-channel", "mô hình 3D aware, tám channel"),
])
def test_dashes_in_names_and_between_clauses_are_not_read_out(written, spoken):
    assert speakable(written) == spoken


def loudness(pcm: bytes) -> float:
    """dB of full scale over the parts that are not silent."""
    samples = [s for s in memoryview(pcm).cast("h") if abs(s) > 100]
    return 10 * math.log10(sum(s * s for s in samples) / len(samples) / 32768 ** 2)


def parts(joined: bytes, times) -> list[bytes]:
    half = BYTES_PER_SECOND // 2  # samples per second; a 16-bit sample is two bytes
    return [joined[round(start * half) * 2:round((start + length) * half) * 2] for start, length in times]


def test_segments_are_brought_to_the_same_speech_loudness():
    quiet, loud = sound(4, level=1500), sound(4, level=6000)
    with_pauses = sound(1, level=3000) + sound(3, level=0) + sound(1, level=3000)
    first, second, third = parts(*assemble([quiet, loud, with_pauses]))
    assert loudness(second) == pytest.approx(loudness(first), abs=0.1)
    # Silence is left out of the measurement, so a segment with pauses is not made louder.
    assert loudness(third) == pytest.approx(loudness(first), abs=0.1)


def test_levelling_never_clips():
    spike = (32000).to_bytes(2, "little", signed=True)
    peaky, plain = spike + sound(4, level=800), sound(4, level=8000)
    first, second = parts(*assemble([peaky, plain]))
    assert max(abs(s) for s in memoryview(first).cast("h")) < 32767
    # The peaky segment cannot go up, so the other comes down to it.
    assert loudness(second) == pytest.approx(loudness(first), abs=0.3)


def test_timestamps_follow_the_audio_and_the_pauses():
    joined, times = assemble([b"\0" * BYTES_PER_SECOND * 10, b"\0" * BYTES_PER_SECOND * 20])
    assert times == [(0.0, 10.0), (10 + PAUSE_SECONDS, 20.0)]
    assert len(joined) == int(BYTES_PER_SECOND * (30 + PAUSE_SECONDS))


# ---------------------------------------------------------------------------- speech

def sound(seconds: float, level: int = 4000) -> bytes:
    """A square wave as headerless 16-bit PCM; level 4000 is about as loud as the real voices."""
    pair = level.to_bytes(2, "little", signed=True) + (-level).to_bytes(2, "little", signed=True)
    return pair * int(seconds * BYTES_PER_SECOND / 4)


def audio_for(syllables: int, factor: float = 1.0) -> bytes:
    return sound(syllables / (243 / 60) * factor)


@pytest.mark.parametrize("pcm, problem", [
    (sound(10), None),
    (sound(4) + sound(2, level=0) + sound(4), None),  # an ordinary pause
    (sound(10, level=0), "silent"),
    (sound(10, level=30), "silent"),  # a hiss at -60 dB is not a voice
    (sound(2) + sound(6, level=0) + sound(2), "quiet for 6"),
], ids=["speech", "ordinary pause", "all silent", "only hiss", "long hole"])
def test_audio_of_the_right_length_still_has_to_hold_a_voice(pcm, problem):
    found = duration_problem(pcm, turns(filler(20), filler(21)))  # about 10 seconds of text
    assert found is None if problem is None else problem in found


def interaction(pcm: bytes, status="completed"):
    import base64
    content = SimpleNamespace(type="audio", data=base64.b64encode(pcm).decode())
    return SimpleNamespace(
        status=status, steps=[SimpleNamespace(type="model_output", content=[content])],
        usage=SimpleNamespace(total_input_tokens=100, total_output_tokens=2000, total_thought_tokens=None),
    )


class FakeTTS:
    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []
        self.interactions = self

    def create(self, **request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


VOICES = {"host": "vi-vn-assistant-3", "expert": "vi-vn-tutor-5"}


def read(tts, ledger=None, text=None):
    return synthesize(tts, ledger or CostLedger(1.5), "gemini-3.8-flash-tts", VOICES,
                      text or turns(filler(20), "full-duplex " + filler(19)), "item_01", sleep=lambda _: None)


def test_the_audio_length_is_judged_on_the_spoken_form():
    said = turns("năm 2026 " * 20, "năm 2026 " * 20)  # 8 spoken syllables each time, not 5
    spoken = sum(count_syllables(speakable(t["text"])) for t in said)
    assert duration_problem(audio_for(spoken), said) is None


def test_a_request_names_both_voices_and_sends_speakable_text():
    tts = FakeTTS(interaction(audio_for(41)))
    read(tts)
    request = tts.requests[0]
    assert request["response_format"]["mime_type"] == "audio/l16"
    assert request["generation_config"]["speech_config"]["speakers"] == [
        {"speaker": "Host", "voice": "vi-vn-assistant-3"}, {"speaker": "Expert", "voice": "vi-vn-tutor-5"},
    ]
    content = request["input"][0]["content"]
    assert content[1]["text"].startswith("full duplex ") and content[1]["annotations"][0]["speaker"] == "Expert"


@pytest.mark.parametrize("factor", [0.4, 2.0])
def test_cut_off_or_looping_audio_is_read_again(factor):
    tts, ledger = FakeTTS(interaction(audio_for(41, factor)), interaction(audio_for(41))), CostLedger(1.5)
    assert read(tts, ledger) == audio_for(41)
    assert len(tts.requests) == 2 and len(ledger.calls) == 2  # both readings are paid for


def test_a_segment_that_keeps_failing_ends_the_episode():
    tts = FakeTTS(interaction(audio_for(41, 0.3)), interaction(b"", "failed"), interaction(audio_for(41, 0.3)))
    with pytest.raises(SpeechFailed, match="failed 3 times"):
        read(tts)


def test_a_refused_request_is_not_repeated_and_not_billed():
    error = RuntimeError("bad request")
    error.status_code = 400
    tts, ledger = FakeTTS(error), CostLedger(1.5)
    with pytest.raises(SpeechFailed, match="refused"):
        read(tts, ledger)
    assert len(tts.requests) == 1 and ledger.total == 0


def test_a_request_without_an_answer_counts_at_its_worst_case():
    tts, ledger = FakeTTS(TimeoutError("read timed out"), interaction(audio_for(41))), CostLedger(1.5)
    read(tts, ledger)
    assert ledger.calls[0]["usd"] > 0.14 and "no usage returned" in ledger.calls[0]["step"]


# ---------------------------------------------------------------------------- cost

def test_nothing_is_called_when_the_worst_case_does_not_fit_the_ceiling(slots):
    llm, tts = FakeLLM(), FakeTTS()
    with pytest.raises(BudgetExceeded):
        write_script(llm, CostLedger(0.05), SETTINGS, WEEK, slots)
    with pytest.raises(BudgetExceeded):
        read(tts, CostLedger(0.05))
    assert llm.calls == [] and tts.requests == []


def test_tts_prices_double_in_2027_and_unknown_models_are_refused():
    assert price("gemini-3.8-flash-tts", date(2026, 12, 31)) == (0.50, 9.00)
    assert price("gemini-3.8-flash-tts", date(2027, 1, 1)) == (1.00, 18.00)
    with pytest.raises(ValueError, match="No price"):
        price("gemini-9", date(2027, 1, 1))


def test_a_ledger_file_shares_one_ceiling_between_runs(tmp_path):
    path = tmp_path / "ledger.json"
    CostLedger(1.0, path=path, today=date(2026, 12, 29)).record("a", "gemini-4-neon", 0, 40_000)
    again = CostLedger(1.0, path=path, today=date(2026, 12, 29))
    assert again.total == pytest.approx(0.6)
    with pytest.raises(BudgetExceeded):
        again.reserve("b", "gemini-4-neon", 0, 30_000)


# ---------------------------------------------------------------------------- produce

def repo(tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir()
    (tmp_path / "digests").mkdir()
    (tmp_path / "data" / f"{WEEK}.json").write_text(json.dumps(run_data()), encoding="utf-8")
    (tmp_path / "digests" / f"{WEEK}.md").write_text("# digest\n", encoding="utf-8")
    return tmp_path


def config():
    cfg = load_config(Path("config.yaml"))
    cfg.podcast = SETTINGS
    return cfg


def build(root, monkeypatch, llm, tts, out=None, week=WEEK, ledger=None, **options):
    def fake_export(pcm, path, *, title, ffmpeg):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"ID3" + pcm[:1000])
        return round(len(pcm) / BYTES_PER_SECOND, 2)

    monkeypatch.setattr(produce_module, "export_mp3", fake_export)
    return produce_module.produce(
        cfg=config(), root=root, week=week, out=out or root / "out", llm=llm, tts=tts,
        ledger=ledger or CostLedger(1.5), ffmpeg="ffmpeg", **options,
    )


def test_audio_is_read_again_when_the_text_sent_for_it_changes(tmp_path, monkeypatch):
    root = repo(tmp_path)
    build(root, monkeypatch, FakeLLM(good_segments(), []), FakeTTS(*readings()))
    build(root, monkeypatch, FakeLLM(), FakeTTS())  # same text: every segment comes from the cache
    monkeypatch.setattr(produce_module, "speakable", lambda text: text + " ạ")
    again = FakeTTS(*readings())
    build(root, monkeypatch, FakeLLM(), again)
    assert again.replies == []


def test_an_episode_that_misses_its_length_target_is_reported(tmp_path, monkeypatch, caplog):
    root = repo(tmp_path)
    llm = FakeLLM(long_segments(), [], {"item_02": long_segments()["item_02"]}, [])
    build(root, monkeypatch, llm, None, script_only=True)
    assert "misses its length target: about 3." in caplog.text
    caplog.clear()
    build(root, monkeypatch, FakeLLM(), None, script_only=True)  # the saved script is reused, not paid for
    assert "misses its length target" in caplog.text


def test_an_episode_of_the_aimed_length_is_not_reported(tmp_path, monkeypatch, caplog):
    build(repo(tmp_path), monkeypatch, FakeLLM(good_segments(), []), None, script_only=True)
    assert "length target" not in caplog.text


def test_a_break_in_the_fact_check_does_not_pay_for_the_draft_again(tmp_path, monkeypatch):
    root = repo(tmp_path)
    with pytest.raises(TimeoutError):
        build(root, monkeypatch, FakeLLM(good_segments(), TimeoutError()), None, script_only=True)
    again = FakeLLM([])  # only the fact check is left to ask for
    build(root, monkeypatch, again, None, script_only=True)
    assert len(again.calls) == 1
    saved = json.loads((root / "out" / "script.json").read_text(encoding="utf-8"))
    assert saved["segments"] == good_segments()


def test_a_break_in_the_rewrite_keeps_the_draft_and_its_findings(tmp_path, monkeypatch):
    root = repo(tmp_path)
    finding = {"segment": "item_01", "quote": "q", "problem": "p", "severity": "serious"}
    with pytest.raises(TimeoutError):
        build(root, monkeypatch, FakeLLM(good_segments(), [finding], TimeoutError()), None, script_only=True)
    again = FakeLLM({"item_01": good_segments()["item_01"]}, [])  # the rewrite and its check
    build(root, monkeypatch, again, None, script_only=True)
    assert len(again.calls) == 2


def test_saved_replies_are_not_replayed_once_the_script_is_finished(tmp_path, monkeypatch):
    root = repo(tmp_path)
    finding = {"segment": "item_01", "quote": "q", "problem": "p", "severity": "serious"}
    rewrite = {"item_01": good_segments()["item_01"]}
    with pytest.raises(ScriptRejected):
        build(root, monkeypatch, FakeLLM(good_segments(), [finding], rewrite, [finding]), None, script_only=True)
    fresh = FakeLLM(good_segments(), [])  # a rejected script is written anew, not rejected again for free
    build(root, monkeypatch, fresh, None, script_only=True)
    assert len(fresh.calls) == 2
    assert not list((root / "out").glob("script-steps/*"))


def another_week(root):
    (root / "data" / "2026-W53.json").write_text(json.dumps({**run_data(), "week": "2026-W53"}), encoding="utf-8")
    return {"week": "2026-W53"}


def another_deep_item(root):
    return {"deep_ranks": {2}}


def another_summary(root):
    data = run_data()
    data["items"][1]["summary"]["tldr"] += " Đã sửa."
    (root / "data" / f"{WEEK}.json").write_text(json.dumps(data), encoding="utf-8")
    return {}


@pytest.mark.parametrize("change", [another_week, another_deep_item, another_summary])
def test_a_kept_draft_is_not_used_for_another_week_choice_of_items_or_summary(tmp_path, monkeypatch, change):
    root = repo(tmp_path)
    with pytest.raises(TimeoutError):
        build(root, monkeypatch, FakeLLM(good_segments(), TimeoutError()), None, script_only=True)
    again = FakeLLM(TimeoutError())
    with pytest.raises(TimeoutError):
        build(root, monkeypatch, again, None, script_only=True, **change(root))
    assert "digest_week" in again.calls[0]  # the draft is asked for again, not only the check


def saved_calls(root) -> list[str]:
    script = json.loads((root / "out" / "script.json").read_text(encoding="utf-8"))
    return [call["step"] for call in script["calls"]]


def test_the_script_cost_counts_every_paid_step_once_across_broken_runs(tmp_path, monkeypatch):
    root = repo(tmp_path)
    finding = {"segment": "item_01", "quote": "q", "problem": "p", "severity": "serious"}
    with pytest.raises(TimeoutError):
        build(root, monkeypatch, FakeLLM(good_segments(), TimeoutError()), None, script_only=True)
    with pytest.raises(TimeoutError):
        build(root, monkeypatch, FakeLLM([finding], TimeoutError()), None, script_only=True)
    ledger = CostLedger(1.5)
    rewrite = {"item_01": good_segments()["item_01"]}
    build(root, monkeypatch, FakeLLM(rewrite, []), None, script_only=True, ledger=ledger)
    lost = " (no usage returned, worst case)"
    assert saved_calls(root) == [
        "script", "fact check" + lost, "fact check", "rewrite" + lost, "rewrite", "fact check",
    ]
    assert [call["step"] for call in ledger.calls] == ["rewrite", "fact check"]  # reused steps are not paid again


def test_a_reply_kept_without_its_cost_is_reused_and_marked(tmp_path, monkeypatch, caplog):
    root = repo(tmp_path)
    with pytest.raises(TimeoutError):
        build(root, monkeypatch, FakeLLM(good_segments(), TimeoutError()), None, script_only=True)
    kept = next((root / "out" / "script-steps").glob("script-*.json"))
    kept.write_text(json.dumps(json.loads(kept.read_text(encoding="utf-8"))["reply"]), encoding="utf-8")
    again = FakeLLM([])
    build(root, monkeypatch, again, None, script_only=True)
    assert len(again.calls) == 1
    assert saved_calls(root)[0] == "script (reused, cost not kept)"
    assert "cost was not kept" in caplog.text


def test_a_reading_lost_before_the_run_stopped_stays_in_the_episode_cost(tmp_path, monkeypatch):
    root = repo(tmp_path)
    monkeypatch.setattr("weekly_paper_digest.podcast.speech.time.sleep", lambda seconds: None)
    refused = RuntimeError("bad request")
    refused.status_code = 400
    with pytest.raises(SpeechFailed):
        build(root, monkeypatch, FakeLLM(good_segments(), []), FakeTTS(TimeoutError(), refused))
    episode = build(root, monkeypatch, FakeLLM(), FakeTTS(*readings()))
    cached = build(root, monkeypatch, FakeLLM(), FakeTTS())
    steps = [call["step"] for call in episode["cost"]["calls"]]
    assert steps.count("tts intro (no usage returned, worst case)") == 1
    assert steps.count("tts intro") == 1
    assert cached["cost"] == episode["cost"]


def readings():
    segments = good_segments()
    segments["intro"] = [segments["intro"][0], {"speaker": "host", "text": AI_DISCLOSURE}, segments["intro"][1]]
    return [interaction(audio_for(sum(count_syllables(t["text"]) for t in segments[key])))
            for key in ("intro", "item_01", "item_02")]


def test_an_episode_has_the_ai_notice_timestamps_link_and_cost(tmp_path, monkeypatch):
    root = repo(tmp_path)
    tts = FakeTTS(*readings())
    episode = build(root, monkeypatch, FakeLLM(good_segments(), []), tts)
    assert len(tts.requests) == 3  # one per item and the intro
    assert episode["segments"][0]["turns"][1] == {"speaker": "host", "text": AI_DISCLOSURE}
    starts = [s["start"] for s in episode["segments"]]
    lengths = [s["seconds"] for s in episode["segments"]]
    assert starts[0] == 0
    assert starts[1] == pytest.approx(lengths[0] + PAUSE_SECONDS, abs=0.02)
    assert starts[2] == pytest.approx(starts[1] + lengths[1] + PAUSE_SECONDS, abs=0.02)
    assert episode["audio"]["url"] == (
        f"https://github.com/minhhoang2705/weekly-paper-digest/releases/download/podcast-{WEEK}/podcast-{WEEK}.mp3"
    )
    assert episode["audio"]["bytes"] == (root / "out" / f"podcast-{WEEK}.mp3").stat().st_size
    assert [c["step"] for c in episode["cost"]["calls"]] == [
        "script", "fact check", "tts intro", "tts item_01", "tts item_02",
    ]
    assert episode["cost"]["usd"] > 0
    assert "Người dẫn:" in (root / "out" / f"podcast-{WEEK}.txt").read_text(encoding="utf-8")


def test_a_chosen_order_reaches_the_record_the_listing_and_the_transcript(tmp_path, monkeypatch):
    segments = good_segments()
    segments["item_01"] = deep("Repo này hỗ trợ 30 ngôn ngữ.")
    segments["item_02"] = turns(filler(75), "WER 4,5 phần trăm khi offline. " + filler(70))
    spoken = [segments["intro"][0], {"speaker": "host", "text": AI_DISCLOSURE}, segments["intro"][1]]
    tts = FakeTTS(*[interaction(audio_for(sum(count_syllables(t["text"]) for t in turns_)))
                    for turns_ in (spoken, segments["item_01"], segments["item_02"])])

    root = repo(tmp_path)
    episode = build(root, monkeypatch, FakeLLM(segments, []), tts, deep_ranks={2})

    assert [(s["role"], s["item_id"]) for s in episode["segments"][1:]] == [
        ("deep", "gh:org/tool"), ("brief", "arxiv:1"),
    ]
    assert episode["description"].endswith("1. org/tool-kit; 2. Fast-Speech3")
    text = (root / "out" / f"podcast-{WEEK}.txt").read_text(encoding="utf-8")
    assert text.index("org/tool-kit") < text.index("Fast-Speech3 ==")


def test_a_rerun_reads_only_the_segment_that_failed(tmp_path, monkeypatch):
    root = repo(tmp_path)
    first, second, third = readings()
    cut = interaction(audio_for(10))
    with pytest.raises(SpeechFailed):
        monkeypatch.setattr("time.sleep", lambda _: None)
        build(root, monkeypatch, FakeLLM(good_segments(), []), FakeTTS(first, cut, cut, cut))
    tts = FakeTTS(second, third)
    episode = build(root, monkeypatch, FakeLLM(), tts)  # no writer call, no second intro
    assert len(tts.requests) == 2
    assert [call["step"] for call in episode["cost"]["calls"]] == [
        "script", "fact check", "tts intro",
        "tts item_01", "tts item_01 (attempt 2)", "tts item_01 (attempt 3)",  # paid for, though never usable
        "tts item_01", "tts item_02",
    ]


# ---------------------------------------------------------------------------- publishing

class FakeGH:
    """`gh release` against an in-memory release store, with a switch to interrupt one step."""

    def __init__(self):
        self.releases, self.commands = {}, []
        self.interrupt = None  # "upload", "half upload", "short upload" or "edit"

    def __call__(self, command, **_):
        verb, tag, *rest = command[2:]
        self.commands.append(verb)
        rest = rest[: rest.index("--repo")]
        release = self.releases.get(tag)
        done = subprocess.CompletedProcess(command, 0, "", "")
        if verb == "view":
            if release is None:
                return subprocess.CompletedProcess(command, 1, "", "release not found\n")
            unfinished = release.get("unfinished", set())
            assets = [{"name": n, "size": len(b), "state": "starter" if n in unfinished else "uploaded"}
                      for n, b in release["assets"].items()]
            done.stdout = json.dumps({"isDraft": release["draft"], "assets": assets})
        elif verb in ("create", "upload"):
            files = [Path(a) for a in rest if a.startswith("/")]
            target = self.releases.setdefault(tag, {"draft": "--draft" in rest, "assets": {}})
            if files and self.interrupt == "upload":
                return subprocess.CompletedProcess(command, 1, "", "HTTP 502")
            target["assets"].update({f.name: f.read_bytes() for f in files})
            target["unfinished"] = set()
            if files and self.interrupt == "half upload":  # the second file never finished
                target["assets"][files[-1].name] = b""
                target["unfinished"] = {files[-1].name}
                return subprocess.CompletedProcess(command, 1, "", "HTTP 502")
            if files and self.interrupt == "short upload":  # gh reports success, GitHub holds less
                target["assets"][files[0].name] = target["assets"][files[0].name][:-1]
        elif verb == "download":
            name, directory = rest[1], Path(rest[3])
            (directory / name).write_bytes(release["assets"][name])
        elif verb == "edit":
            if self.interrupt == "edit":
                return subprocess.CompletedProcess(command, 1, "", "HTTP 502")
            release["draft"] = False
        return done


def built(tmp_path, monkeypatch) -> Path:
    root = repo(tmp_path)
    build(root, monkeypatch, FakeLLM(good_segments(), []), FakeTTS(*readings()))
    return root


def decide(root, gh, gone=lambda url: False, enabled=True):
    return plan(root, WEEK, enabled=enabled, limit=3, releases=Releases("o/r", run=gh), bases=BASES, gone=gone)


def test_publishing_uploads_before_the_record_reaches_the_repo(tmp_path, monkeypatch):
    root, gh = built(tmp_path, monkeypatch), FakeGH()
    assert decide(root, gh) == "build"
    publish(root, WEEK, root / "out", Releases("o/r", run=gh), BASES)
    assert set(gh.releases[f"podcast-{WEEK}"]["assets"]) == {f"podcast-{WEEK}.mp3", f"podcast-{WEEK}.json"}
    assert load_episodes(root, BASES)[0]["week"] == WEEK
    assert decide(root, gh) == "skip"


def test_a_failed_upload_leaves_no_record(tmp_path, monkeypatch):
    root = built(tmp_path, monkeypatch)

    def broken(command, **_):
        if command[2] == "view":
            return subprocess.CompletedProcess(command, 1, "", "release not found")
        return subprocess.CompletedProcess(command, 1, "", "HTTP 502")

    with pytest.raises(RuntimeError, match="HTTP 502"):
        publish(root, WEEK, root / "out", Releases("o/r", run=broken), BASES)
    assert not (root / "podcasts").exists()


def test_release_without_record_is_restored_without_paying_again(tmp_path, monkeypatch):
    root, gh = built(tmp_path, monkeypatch), FakeGH()
    publish(root, WEEK, root / "out", Releases("o/r", run=gh), BASES)
    shutil.rmtree(root / "podcasts")  # the run died before its commit
    gh.releases[f"podcast-{WEEK}"]["draft"] = True
    assert decide(root, gh) == "restored"
    assert load_episodes(root, BASES)[0]["week"] == WEEK
    assert gh.releases[f"podcast-{WEEK}"]["draft"] is False
    assert read_attempts(root) == {}


def test_a_release_record_with_a_foreign_audio_url_is_not_restored(tmp_path, monkeypatch):
    root, gh = built(tmp_path, monkeypatch), FakeGH()
    publish(root, WEEK, root / "out", Releases("o/r", run=gh), BASES)
    shutil.rmtree(root / "podcasts")
    assets, name = gh.releases[f"podcast-{WEEK}"]["assets"], f"podcast-{WEEK}.json"
    record = json.loads(assets[name])
    record["audio"]["url"] = "https://evil.example/a.mp3"
    assets[name] = json.dumps(record).encode()
    assert decide(root, gh) == "build"
    assert not (root / "podcasts" / f"{WEEK}.json").exists()


def test_half_uploaded_release_is_built_again_and_overwritten(tmp_path, monkeypatch):
    root, gh = built(tmp_path, monkeypatch), FakeGH()
    gh.releases[f"podcast-{WEEK}"] = {"draft": True, "assets": {f"podcast-{WEEK}.mp3": b"cut"}}
    assert decide(root, gh) == "build"
    publish(root, WEEK, root / "out", Releases("o/r", run=gh), BASES)
    assert gh.commands[-3:] == ["upload", "view", "edit"] and not gh.releases[f"podcast-{WEEK}"]["draft"]


def test_record_without_audio_is_built_again(tmp_path, monkeypatch):
    root, gh = built(tmp_path, monkeypatch), FakeGH()
    publish(root, WEEK, root / "out", Releases("o/r", run=gh), BASES)
    del gh.releases[f"podcast-{WEEK}"]
    assert decide(root, gh, gone=lambda url: True) == "build"
    assert decide(root, gh, gone=lambda url: False) == "skip"


@pytest.mark.parametrize("step", ["upload", "half upload", "short upload", "edit"])
def test_an_interrupted_publish_stays_a_draft_and_the_next_run_recovers(tmp_path, monkeypatch, step):
    root, gh = built(tmp_path, monkeypatch), FakeGH()
    tag = f"podcast-{WEEK}"
    gh.interrupt = step
    with pytest.raises(RuntimeError):
        publish(root, WEEK, root / "out", Releases("o/r", run=gh), BASES)
    assert gh.releases[tag]["draft"], "nothing is public until every file is verified"
    assert not (root / "podcasts").exists()

    gh.interrupt = None
    action = decide(root, gh)
    assert action == ("restored" if step == "edit" else "build")
    if action == "build":
        publish(root, WEEK, root / "out", Releases("o/r", run=gh), BASES)
    assert gh.releases[tag]["draft"] is False
    assert {n: len(b) for n, b in gh.releases[tag]["assets"].items()} == {
        f"{tag}.{kind}": (root / "out" / f"{tag}.{kind}").stat().st_size for kind in ("mp3", "json")}
    assert load_episodes(root, BASES)[0]["week"] == WEEK


@pytest.mark.parametrize("asset", [{"size": 9}, {"size": 9, "state": "starter"}, {"size": 0, "state": "uploaded"}])
def test_an_asset_that_is_not_confirmed_uploaded_does_not_count(asset):
    def answer(command, **_):
        body = {"isDraft": True, "assets": [{"name": "a.mp3"} | asset]}
        return subprocess.CompletedProcess(command, 0, json.dumps(body), "")

    assert Releases("o/r", run=answer).view("podcast-2026-W52")["assets"] == {}


def test_a_gh_error_is_not_mistaken_for_a_missing_release(tmp_path):
    def unauthorized(command, **_):
        return subprocess.CompletedProcess(command, 1, "", "HTTP 401: Bad credentials")

    with pytest.raises(RuntimeError, match="401"):
        Releases("o/r", run=unauthorized).view("podcast-2026-W52")


def test_a_week_that_keeps_failing_stops_costing_money(tmp_path):
    root, gh = repo(tmp_path), FakeGH()
    for _ in range(3):
        assert decide(root, gh) == "build" and claim_attempt(root, WEEK, 3)
    assert decide(root, gh) == "skip"
    assert claim_attempt(root, WEEK, 3) is False
    assert read_attempts(root)[WEEK]["attempts"] == 3  # kept in a committed file


def test_no_digest_or_turned_off_means_nothing_to_do(tmp_path):
    assert decide(tmp_path, FakeGH()) == "skip"
    assert decide(repo(tmp_path), FakeGH(), enabled=False) == "skip"


# ---------------------------------------------------------------------------- the push race

def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def test_a_lost_push_race_is_replayed_on_the_newest_main(tmp_path):
    script = Path("scripts/podcast-push.sh").resolve()
    origin, job, other = tmp_path / "origin.git", tmp_path / "job", tmp_path / "other"
    git(tmp_path, "init", "--bare", "--initial-branch=main", str(origin))
    for clone in (job, other):
        git(tmp_path, "clone", str(origin), str(clone))
        git(clone, "config", "user.email", "t@example.com")
        git(clone, "config", "user.name", "t")
    (job / "docs").mkdir()
    (job / "docs" / "index.html").write_text("old\n")
    git(job, "add", "-A")
    git(job, "commit", "-m", "start")
    git(job, "push", "origin", "HEAD:main")
    git(other, "pull", "origin", "main")

    # A stand-in for `uv run weekly-site`: the first time, someone else pushes a new docs/ page while
    # the job is building, which is what a merge or another workflow would do.
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "uv").write_text(f"""#!/usr/bin/env bash
if [[ ! -f {tmp_path}/raced ]]; then
  touch {tmp_path}/raced
  cd {other} && echo theirs > docs/index.html && git commit -qam theirs && git push -q origin HEAD:main
  cd {job}
fi
cat docs/index.html podcasts/{WEEK}.json > docs/podcast.html
""")
    (tools / "uv").chmod(0o755)
    (job / "podcasts").mkdir()
    (job / "podcasts" / f"{WEEK}.json").write_text("episode\n")
    output = tmp_path / "output"
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "GITHUB_ACTIONS": "true",
           "PODCAST_REBUILD": "1", "GITHUB_OUTPUT": str(output)}
    subprocess.run([str(script), "podcast: test", f"podcasts/{WEEK}.json", "state/none.json"],
                   cwd=job, env=env, check=True, capture_output=True, timeout=60)

    assert git(origin, "log", "--format=%s", "main").split("\n")[:2] == ["podcast: test", "theirs"]
    assert git(origin, "show", "main:docs/podcast.html") == "theirs\nepisode\n"  # rebuilt on top of theirs
    assert git(origin, "show", f"main:podcasts/{WEEK}.json") == "episode\n"
    assert output.read_text() == "pushed=true\n"


def test_attempt_records_changed_on_main_are_kept_and_no_temporary_files_stay(tmp_path):
    origin, job, other = tmp_path / "origin.git", tmp_path / "job", tmp_path / "other"
    git(tmp_path, "init", "--bare", "--initial-branch=main", str(origin))
    for clone in (job, other):
        git(tmp_path, "clone", str(origin), str(clone))
        git(clone, "config", "user.email", "t@example.com")
        git(clone, "config", "user.name", "t")
    record = "state/podcast_attempts.json"
    (job / "state").mkdir()
    (job / record).write_text(json.dumps({"2026-W50": {"attempts": 3, "usd": []}}))
    git(job, "add", "-A")
    git(job, "commit", "-m", "start")
    git(job, "push", "origin", "HEAD:main")
    git(other, "pull", "origin", "main")
    # Meanwhile the owner resets week 50 and main gains a record of week 51.
    (other / record).write_text(json.dumps({"2026-W51": {"attempts": 1, "usd": [0.5]}}))
    git(other, "commit", "-am", "theirs")
    git(other, "push", "origin", "HEAD:main")
    # This run adds its own week to the file it checked out.
    (job / record).write_text(json.dumps(
        {"2026-W50": {"attempts": 3, "usd": []}, WEEK: {"attempts": 1, "usd": [0.7]}}))

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    env = {**os.environ, "GITHUB_ACTIONS": "true", "TMPDIR": str(scratch)}
    subprocess.run([str(Path("scripts/podcast-push.sh").resolve()), "podcast: test", record],
                   cwd=job, env=env, check=True, capture_output=True, timeout=60)

    merged = json.loads(git(origin, "show", f"main:{record}"))
    assert merged == {"2026-W51": {"attempts": 1, "usd": [0.5]}, WEEK: {"attempts": 1, "usd": [0.7]}}
    assert list(scratch.iterdir()) == []


def test_the_push_script_refuses_to_run_outside_ci(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
    result = subprocess.run([str(Path("scripts/podcast-push.sh").resolve()), "m", "x"], cwd=tmp_path, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 1 and "CI only" in result.stderr

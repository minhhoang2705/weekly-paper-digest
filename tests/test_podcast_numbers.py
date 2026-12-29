"""Figures spelled out for the voice. The expected words are written by hand."""
import pytest

from weekly_paper_digest.podcast.speech import speakable
from weekly_paper_digest.podcast.spoken_numbers import integer_words, numbers_in_words

# Every figure written on its own in the two scripts of 2026-W52.
W52 = """
52 năm mươi hai
2026 hai nghìn không trăm hai mươi sáu
10 mười
3,43 ba phẩy bốn ba
4,57 bốn phẩy năm bảy
3,28 ba phẩy hai tám
4,44 bốn phẩy bốn bốn
94 chín mươi bốn
18 mười tám
3,83 ba phẩy tám ba
0,9 không phẩy chín
5 năm
1 một
9,56 chín phẩy năm sáu
7,10 bảy phẩy một không
6,58 sáu phẩy năm tám
3,60 ba phẩy sáu không
200 hai trăm
400 bốn trăm
90,5 chín mươi phẩy năm
89,0 tám mươi chín phẩy không
0,589 không phẩy năm tám chín
26,5 hai mươi sáu phẩy năm
81,23 tám mươi mốt phẩy hai ba
35 ba mươi lăm
3 ba
20 hai mươi
40 bốn mươi
8 tám
84,9 tám mươi bốn phẩy chín
99,7 chín mươi chín phẩy bảy
77 bảy mươi bảy
85 tám mươi lăm
0,6 không phẩy sáu
320 ba trăm hai mươi
7,5 bảy phẩy năm
53,3 năm mươi ba phẩy ba
640 sáu trăm bốn mươi
13,7 mười ba phẩy bảy
92,5 chín mươi hai phẩy năm
0,95 không phẩy chín năm
21 hai mươi mốt
1,448 một phẩy bốn bốn tám
13 mười ba
51,8 năm mươi mốt phẩy tám
3,82 ba phẩy tám hai
4,14 bốn phẩy một bốn
76 bảy mươi sáu
68 sáu mươi tám
22,74 hai mươi hai phẩy bảy bốn
94,27 chín mươi bốn phẩy hai bảy
9 chín
7 bảy
4 bốn
96,4 chín mươi sáu phẩy bốn
82,6 tám mươi hai phẩy sáu
500.000 năm trăm nghìn
0,81 không phẩy tám một
352 ba trăm năm mươi hai
845 tám trăm bốn mươi lăm
14,2 mười bốn phẩy hai
66,3 sáu mươi sáu phẩy ba
24 hai mươi bốn
6,4 sáu phẩy bốn
48,02 bốn mươi tám phẩy không hai
"""


@pytest.mark.parametrize("figure, words", [line.split(" ", 1) for line in W52.strip().splitlines()])
def test_every_figure_of_the_w52_scripts(figure, words):
    assert speakable(f"đạt {figure}.") == f"đạt {words}."


@pytest.mark.parametrize("number, words", [
    (0, "không"), (11, "mười một"), (15, "mười lăm"), (25, "hai mươi lăm"), (44, "bốn mươi bốn"),
    (101, "một trăm linh một"), (105, "một trăm linh năm"), (115, "một trăm mười lăm"),
    (1005, "một nghìn không trăm linh năm"), (1020, "một nghìn không trăm hai mươi"),
    (1448, "một nghìn bốn trăm bốn mươi tám"), (10_000, "mười nghìn"), (21_000, "hai mươi mốt nghìn"),
    (1_000_000, "một triệu"), (2_500_000, "hai triệu năm trăm nghìn"),
    (4_500_000_000, "bốn tỷ năm trăm triệu"),
])
def test_whole_numbers_read_the_vietnamese_way(number, words):
    assert integer_words(number) == words


@pytest.mark.parametrize("written, spoken", [
    ("35 tỷ tham số", "ba mươi lăm tỷ tham số"),
    ("0,589 giây", "không phẩy năm tám chín giây"),
    ("90,5 phần trăm", "chín mươi phẩy năm phần trăm"),
    ("dài 5 đến 10 phút", "dài năm đến mười phút"),
    ("chunk 320 mili giây", "chunk ba trăm hai mươi mili giây"),
    ("(2025)", "(hai nghìn không trăm hai mươi lăm)"),
    ("tăng 90% so với trước", "tăng chín mươi phần trăm so với trước"),
    ("lệch -7,79 dB", "lệch âm bảy phẩy bảy chín dB"),
    ("khoảng 1-2 giây", "khoảng một đến hai giây"),
    ("MTP nháp 3-token", "MTP nháp ba token"),
    ("nhanh hơn 7,4x", "nhanh hơn bảy phẩy bốn lần"),
    ("SRAM 64 KiB", "SRAM sáu mươi bốn KiB"),
    # A unit or "x" on both sides of the dash.
    ("nhanh 1,6x-3,1x so với gốc", "nhanh một phẩy sáu đến ba phẩy một lần so với gốc"),
    ("trễ 10ms-20ms trên CPU", "trễ mười đến hai mươi mili giây trên CPU"),
    ("mất 3,4s–18,6s", "mất ba phẩy bốn đến mười tám phẩy sáu giây"),
    ("từ 500ms-1s", "từ năm trăm mili giây đến một giây"),
    # After a measurement abbreviation the figure is a figure, not part of a name.
    ("Cần VRAM 76 gigabyte.", "Cần VRAM bảy mươi sáu gigabyte."),
    ("Ở SNR 10 đề xi ben.", "Ở SNR mười đề xi ben."),
    ("Đạt OIS 52 nhé.", "Đạt OIS năm mươi hai nhé."),
    # A plus sign is dropped after a word that already says it goes up.
    ("Tăng +18% so với gốc.", "Tăng mười tám phần trăm so với gốc."),
    ("Điểm đạt +0,26 nhé.", "Điểm đạt cộng không phẩy hai sáu nhé."),
    ("Nhanh x2.", "Nhanh hai lần."),
    ("Nhanh 4,13× hơn.", "Nhanh bốn phẩy một ba lần hơn."),
])
def test_figures_inside_a_sentence(written, spoken):
    assert speakable(written) == spoken


@pytest.mark.parametrize("name", [
    "Qwen3.5", "v1.5", "B200", "H200", "VoxCPM2", "LoCoMo10", "S2S v2.1", "ACI 2", "p99", "11K",
    "M33 QEMU", "BK7258", "Gemini 4 Live", "bản 3.1", "Gemini 3.8", "phiên bản 1.2.1", "GPT 4o",
    "x86", "x64", "LSTM 2", "ngày 14-12",
])
def test_digits_inside_a_name_or_a_version_are_left(name):
    assert numbers_in_words(f"Dùng {name} nhé.") == f"Dùng {name} nhé."


def test_a_hyphenated_name_keeps_its_digits():
    assert speakable("Qwen3.5-35B-A3B và GPT-Live-1") == "Qwen3.5 35B A3B và GPT Live 1"

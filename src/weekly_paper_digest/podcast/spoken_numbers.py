"""Figures written out in Vietnamese words for the voice. The transcript keeps the digits.

The voices misread some figures given as digits ("35 tỷ" as 3,5 tỷ, "1,448" as 1,48). Only a
whole word that is a figure written the Vietnamese way is spelled, so digits inside a name or a
version (Qwen3.5-4B, v1.5, B200, "bản 3.1") are never touched.
"""
from __future__ import annotations

import re

_DIGITS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")
_GROUPS = ((10**9, "tỷ"), (10**6, "triệu"), (10**3, "nghìn"))

# Thousands take a dot and decimals a comma, the form the script checks require.
_FIGURE = r"(?:[1-9]\d{0,2}(?:\.\d{3})+|\d+)(?:,\d+)?"
_UNITS = r"ms|s|h|dB|kHz|Hz|KiB|MiB|GiB|TiB|KB|MB|GB|TB"
_SUFFIX = rf"%|x|×|(?:{_UNITS})"
_SUFFIX_WORDS = {"%": "phần trăm", "x": "lần", "×": "lần", "ms": "mili giây", "s": "giây", "h": "giờ"}
_PLAIN = re.compile(rf"(?P<sign>[-−+])?(?P<value>{_FIGURE})(?P<percent>%)?")
_RANGE = re.compile(rf"(?P<low>{_FIGURE})(?P<low_unit>{_SUFFIX})?[-‐‑–](?P<high>{_FIGURE})(?P<high_unit>{_SUFFIX})?")
_WITH_SUFFIX = re.compile(rf"(?P<value>{_FIGURE})(?P<unit>x|×|{_UNITS})")  # "7,4x", "200ms"
_TIMES_AHEAD = re.compile(rf"x(?!64\b|86\b)(?P<value>{_FIGURE})")  # "x2", but x86 is a processor
_COMPOUND = re.compile(rf"(?P<value>{_FIGURE})(?P<rest>[-‐‑][^\W\d_]+)")  # "3-token", "8-bit"
# Figures joined by dashes, not part of a longer name such as "LLaMA-2-7B".
_DASHED = re.compile(rf"(?<![\w.,-])(?:{_FIGURE}(?:{_SUFFIX})?[-‐‑–])+{_FIGURE}(?:{_SUFFIX})?(?![\w-])")
# After these words "+" says nothing the sentence has not said.
_SAYS_IT_GOES_UP = frozenset(("tăng", "thêm", "cộng", "hơn"))

# Names of scores: the figure after one is a measurement, never a version or part of a model name.
METRIC_NAMES = frozenset(
    "wer cer eer mer mos smos cmos nmos dnsmos utmos utmosv2 wvmos bleu comet xcomet sim sim-o f1 fid fvd "
    "auc rtf rtfx ttft sdr snr pesq stoi lpips psnr ssim nisqa visqol mcd lsd prd pcp autopcp ece mae mse "
    "elo ois mmsu mmar mushra voicebench score overall accuracy acc precision recall sensitivity "
    "specificity similarity naturalness intelligibility handling taking drop factor ci int nat chd arena "
    "sync-c sync-d lse-c lse-d".split()
)
# A figure after one of these is a quantity of it, not part of its name: "VRAM 76 gigabyte".
_MEASURED_THINGS = frozenset("vram ram sram psram dram asr cpu gpu".split())


def is_metric(name: str) -> bool:
    """A score by itself or as the last part of a longer name: "ASR-BLEU", "Macro-F1", "P-MOS"."""
    name = name.lower()
    return name in METRIC_NAMES or name.rsplit("-", 1)[-1] in METRIC_NAMES

# Punctuation around a word. A leading "-" stays with the figure: it is a minus sign.
_WORD = re.compile(r"(?P<before>[(\[\"'“‘«]*)(?P<core>.*?)(?P<after>[.,;:!?)\]\"'”’»…]*)")

# A short bare integer can belong to the name before it: "ACI 2", "Gemini 4 Live".
_SHORT_INTEGER = re.compile(r"\d{1,2}")
_ACRONYM_NAME = re.compile(r"[A-Za-z]+[A-Z][A-Za-z]*(?: [A-Za-z]+)?")  # ACI, LoCoMo, GPT
_TITLE_WORD = re.compile(r"[A-Z][a-z]+")
_COUNTS_SOMETHING = frozenset(
    "phần giây mili phút giờ ngày tuần tháng năm nghìn ngàn triệu tỷ tỉ token đến lần lớp bước điểm "
    "mục bài giọng ngôn kilo GPU kHz Hz dB KiB MiB GiB KB MB GB".split()
)


def _below_thousand(n: int, after_higher_group: bool) -> str:
    hundreds, rest = divmod(n, 100)
    words = []
    if hundreds or after_higher_group:
        words += [_DIGITS[hundreds], "trăm"]
    if not rest:
        return " ".join(words) if words else _DIGITS[0]
    tens, unit = divmod(rest, 10)
    if not tens:
        words += (["linh"] if words else []) + [_DIGITS[unit]]
        return " ".join(words)
    words += ["mười"] if tens == 1 else [_DIGITS[tens], "mươi"]
    if unit == 1 and tens > 1:
        words.append("mốt")
    elif unit == 5:
        words.append("lăm")
    elif unit:
        words.append(_DIGITS[unit])
    return " ".join(words)


def integer_words(n: int, after_higher_group: bool = False) -> str:
    """A whole number as it is said: 1005 is "một nghìn không trăm linh năm"."""
    for size, name in _GROUPS:
        if n >= size:
            head, rest = divmod(n, size)
            words = f"{integer_words(head, after_higher_group)} {name}"
            return f"{words} {integer_words(rest, True)}" if rest else words
    return _below_thousand(n, after_higher_group)


def _figure_words(figure: str) -> str:
    """Decimals are read digit by digit: 1,448 is "một phẩy bốn bốn tám"."""
    whole, comma, decimals = figure.replace(".", "").partition(",")
    words = integer_words(int(whole))
    if comma:
        words += " phẩy " + " ".join(_DIGITS[int(digit)] for digit in decimals)
    return words


def _belongs_to_a_name(figure: str, previous: str, following: str) -> bool:
    if not _SHORT_INTEGER.fullmatch(figure) or following in _COUNTS_SOMETHING:
        return False
    if is_metric(previous) or previous.lower() in _MEASURED_THINGS:
        return False
    if _ACRONYM_NAME.fullmatch(previous):
        return True
    return bool(_TITLE_WORD.fullmatch(previous) and _TITLE_WORD.fullmatch(following))


def _with_unit(figure: str, unit: str | None) -> str:
    words = _figure_words(figure)
    return f"{words} {_SUFFIX_WORDS.get(unit, unit)}" if unit else words


def _value(figure: str) -> float:
    return float(figure.replace(".", "").replace(",", "."))


def _is_range(found: re.Match) -> bool:
    """From a smaller figure to a larger one: "14-12" is a date and "14,4-12,1" a change."""
    if found["low_unit"] not in (None, found["high_unit"]):
        return True  # "500ms-1s": the figures are not on one scale
    return _value(found["low"]) <= _value(found["high"])


def dashes_that_are_not_ranges(text: str) -> list[str]:
    """Figures joined by a dash that the voice could not say as "from ... to ..."."""
    bad = []
    for dashed in _DASHED.finditer(text):
        pair = _RANGE.fullmatch(dashed.group())
        if not pair or not _is_range(pair):
            bad.append(dashed.group())
    return bad


def _core_words(core: str, previous: str, following: str) -> str:
    """The word without its punctuation, spelled if it is a figure and left as it is if not."""
    if found := _PLAIN.fullmatch(core):
        sign, value, percent = found.group("sign", "value", "percent")
        if not sign and not percent and _belongs_to_a_name(value, previous, following):
            return core
        if sign == "+":
            sign_words = "" if previous.lower() in _SAYS_IT_GOES_UP else "cộng "
        else:
            sign_words = "âm " if sign else ""
        return sign_words + _figure_words(value) + (" phần trăm" if percent else "")
    if found := _RANGE.fullmatch(core):
        if not _is_range(found):
            return core
        low_unit = found["low_unit"] if found["low_unit"] != found["high_unit"] else None
        return f"{_with_unit(found['low'], low_unit)} đến {_with_unit(found['high'], found['high_unit'])}"
    if found := _WITH_SUFFIX.fullmatch(core):
        return _with_unit(found["value"], found["unit"])
    if found := _TIMES_AHEAD.fullmatch(core):
        return f"{_figure_words(found['value'])} lần"
    if (found := _COMPOUND.fullmatch(core)) and found["rest"].islower():
        return _figure_words(found["value"]) + found["rest"]
    return core


def numbers_in_words(text: str) -> str:
    """The text with every figure spelled out; spacing and punctuation stay."""
    pieces = re.split(r"(\s+)", text)  # words at even positions, the space between at odd ones
    words = [_WORD.fullmatch(piece) for piece in pieces[::2]]
    spelled = []
    for index, word in enumerate(words):
        before = words[index - 1] if index else None
        # Punctuation between two words ends the name: in "ACI, 2" the figure stands alone.
        previous = before["core"] if before and not before["after"] else ""
        following = words[index + 1]["core"] if index + 1 < len(words) else ""
        spelled.append(word["before"] + _core_words(word["core"], previous, following) + word["after"])
    pieces[::2] = spelled
    return "".join(pieces)

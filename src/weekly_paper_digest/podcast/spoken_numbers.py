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
_PLAIN = re.compile(rf"(?P<minus>[-−])?(?P<value>{_FIGURE})(?P<percent>%)?")
_RANGE = re.compile(rf"(?P<low>{_FIGURE})[-‐‑–](?P<high>{_FIGURE})(?P<suffix>%|x)?")
_TIMES = re.compile(rf"(?P<value>{_FIGURE})x")  # "7,4x"
_ATTACHED_UNIT = re.compile(rf"(?P<value>{_FIGURE})(?P<unit>{_UNITS})")
_COMPOUND = re.compile(rf"(?P<value>{_FIGURE})(?P<rest>[-‐‑][^\W\d_]+)")  # "3-token", "8-bit"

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
    if _ACRONYM_NAME.fullmatch(previous):
        return True
    return bool(_TITLE_WORD.fullmatch(previous) and _TITLE_WORD.fullmatch(following))


def _core_words(core: str, previous: str, following: str) -> str:
    """The word without its punctuation, spelled if it is a figure and left as it is if not."""
    if found := _PLAIN.fullmatch(core):
        minus, value, percent = found.group("minus", "value", "percent")
        if not minus and not percent and _belongs_to_a_name(value, previous, following):
            return core
        return ("âm " if minus else "") + _figure_words(value) + (" phần trăm" if percent else "")
    if found := _RANGE.fullmatch(core):
        suffix = {"%": " phần trăm", "x": " lần", None: ""}[found["suffix"]]
        return f"{_figure_words(found['low'])} đến {_figure_words(found['high'])}{suffix}"
    if found := _TIMES.fullmatch(core):
        return f"{_figure_words(found['value'])} lần"
    if found := _ATTACHED_UNIT.fullmatch(core):
        return f"{_figure_words(found['value'])} {found['unit']}"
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

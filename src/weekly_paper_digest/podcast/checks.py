"""Checks on a script that code can do exactly: numbers, names, markup, speakers and length.

They cannot tell whether a correct number is attached to the right condition; the LLM fact
check in script.py does that.

A turn is a dict {"speaker": "host" | "expert", "text": str}.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from decimal import Decimal

from .items import Slot
from .spoken_numbers import dashes_that_are_not_ranges, is_metric

# (target, lowest, highest) spoken syllables per segment. The chosen voices speak about 241
# syllables a minute, measured over a whole episode. The targets of 5 deep and 5 brief items sit a
# little above 12 minutes. What the writer is asked for is set apart from them, in script.py.
LENGTHS = {"intro": (90, 60, 150), "deep": (420, 340, 500), "brief": (140, 100, 200)}
SYLLABLES_PER_MINUTE = 241
# The whole episode, relative to the sum of its targets: 11.3 to 12.7 minutes of audio for 5 + 5,
# pauses and the fixed AI notice included. A first draft outside it is rewritten.
TOTAL_RANGE = (0.93, 1.045)
# After that one rewrite the script is paid for, and a long or uneven episode is better than none:
# length rejects it only outside these, as shares of the target. Facts get no such margin.
FINAL_TOTAL_RANGE = (0.82, 1.23)  # 10 to 15 minutes for 5 + 5
FINAL_SEGMENT_RANGE = (0.4, 2.0)  # nearly empty, or running away

NUMBER = re.compile(
    r"(?<![\d.,])(\d+(?:[.,]\d+)*)(?:\s*(nghìn|ngàn|triệu|tỷ|tỉ)\b|([kKMB])(?![A-Za-z]))?"
)
# Qwen3, IndexTTS2, v1.5, from the start of a word: "224x448" holds two numbers, not a name "x448".
NAME_WITH_DIGITS = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]+\d+(?:\.\d+)*[A-Za-z0-9]*")
SIZE_LABEL = re.compile(r"(?<![\d.,])\d+\.\d+B(?![A-Za-z])")  # "TTS 1.7B" is a name, not a figure
# "581.4 M": summaries also put a space before the letter. Vietnamese words start with these letters
# too ("2 kênh"), so no letter or digit may follow it. "M=8" names a setting.
SPACED_MAGNITUDE = re.compile(r" ([kKMB])(?![\w-])(?!\s*=)")
FORMULA_INDEX = re.compile(r"[_^]\{?$")  # the 2 of "\log_2 M" and the 4 of "10^4 B" count nothing
# "X.YYY" is thousands ("1.020 câu") or three decimals ("MOS 4.212/5"), never offered as both, because
# the wrong reading is a figure a thousand times too large or too small. What stands next to it tells
# which. tests/dotted-figures.txt holds the hand-read cases this rule was fitted to.
DOTTED = re.compile(r"[1-9]\d{0,2}\.\d{3}")
_MARKS = r"[*`$_\\{}~+]*\s?[*`$_\\{}~]*"  # Markdown and LaTeX between a figure and what follows it
RANGE_END = re.compile(_MARKS + r"[–-]\s?\d+(?:[.,]\d+)*")  # "1.101–1.192 ms": look past the other end
MEASURE_AHEAD = re.compile(
    _MARKS + r"(?:%|phần trăm|±|pm(?![A-Za-z])|×|times(?![A-Za-z])|x(?![a-z0-9])|/\s?\d|→|to(?![A-Za-z])|"
    r"(?:s|m|giây|Hz|kHz|[kMG]bps|dB|GB|[kKMB]|GFLOPs|TFLOPs|nats|triệu|tỷ)(?![^\W\d_]))"
)
HOURS_AHEAD = re.compile(_MARKS + r"h(?![^\W\d_])")  # "2.767 h" is decimal, "25.053h" is not
MILLISECONDS_AHEAD = re.compile(_MARKS + r"(?:ms(?![^\W\d_])|mili)")  # latencies past a second: "1.222 ms"
PLUS_MINUS_BEFORE = re.compile(r"(?:±|\\pm)\s?$")
# "N=3.599", "batch size 2.048", "hơn 7.000": the words before already say this is a count.
COUNT_BEFORE = re.compile(
    r"(?:(?<![A-Za-z])[Nn]\s?=|batch size|vocab(?:ulary)?(?: size)?|chiều (?:ẩn|rộng)|hidden size|"
    r"(?:bước|update)(?:\s\d[\d.]*/)?|(?<!cao )(?<!thấp )(?<!tốt )(?<!nhanh )\bhơn)\s*[*`$~≈]*$"
)
METRIC_BEFORE = re.compile(r"([A-Za-z][A-Za-z0-9-]*)[*`$_{}^]*\s?(?:đạt|là|từ|vs\.?|=|:|≈)?[\s*`$~]*$")
# A counted thing is a word in lower case after the figure ("mẫu", "giờ", "steps"), unless it is one of
# these, which carry a comparison on. A label such as "Female" or "TALCS" names what was measured.
WORD_AHEAD = re.compile(_MARKS + r"([^\W\d_]+(?:-[^\W\d_]+)*)")
NOT_COUNTED = frozenset(
    "và vs so với xuống lên trên của ở trong tại khi không mà vượt tới tương đồng toàn cao nghiêng điểm "
    "còn nhưng thấp ms mili".split()
)
COUNTED_POINTS = re.compile(_MARKS + r"điểm (?:đo|quyết định)(?![^\W\d_])")  # otherwise "điểm" is a score


def marks_thousands(text: str, start: int, end: int) -> bool:
    """Whether the dot of the "X.YYY" at text[start:end] marks thousands."""
    whole = int(text[start:end].split(".")[0])
    across = RANGE_END.match(text, end)
    ahead = across.end() if across else end
    if MEASURE_AHEAD.match(text, ahead) or (whole < 10 and HOURS_AHEAD.match(text, ahead)):
        return False
    before = text[max(0, start - 40):start]
    if PLUS_MINUS_BEFORE.search(before):
        return False
    if COUNT_BEFORE.search(before):
        return True
    named = METRIC_BEFORE.search(before)
    if named and is_metric(named[1]):
        return False
    word = WORD_AHEAD.match(text, ahead)
    if word and (word[1] == "FLOPs" or word[1][0].islower()) and word[1] not in NOT_COUNTED and not is_metric(word[1]):
        return True
    if COUNTED_POINTS.match(text, ahead) or MILLISECONDS_AHEAD.match(text, ahead):
        return True
    return whole >= 10  # ten thousand and more, with no sign of a measurement


# A version ("Gemini 3.1", "bản 0.8") keeps its point when spoken. It has no unit after it, and a
# name or a word saying "version" before it.
VERSION = re.compile(r"\d{1,3}\.\d{1,3}")
MAX_MAJOR_VERSION = 20  # after a name alone; "MMSU 90.6" and "CER 27.7" are scores
SIZE_PART = re.compile(r"(?:^|-)\d+(?:\.\d+)?b$")  # "Omni-7B 10.7": what follows a size is a score
BEFORE_VERSION = re.compile(
    r"(?:(?<!\w)Common Voice(?: [A-Z][a-z]+)? |(?<!\w)(?=[A-Za-z0-9-]*[A-Z])[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*[ -]|(?<![\w-])[A-Za-z0-9_-]*[a-z]-"
    r"|(?<!\w)(?:[Bb]ản |[Vv]ersion |[Rr]elease |v ?))$"
)
SAYS_VERSION = ("bản", "version", "release", "v")
TWO_DIGIT_VERSIONS = ("python", "pytorch", "cuda", "vllm", "ubuntu")  # they count 3.9, 3.10, 22.04
HIGH_VERSIONS = "common voice"  # a dataset whose releases are past MAX_MAJOR_VERSION
# A figure with one of these after it is a measurement, and "1.448 s" is not one thousand and more.
UNIT_AHEAD = re.compile(r"\s?(?:%|×|x\b|ms\b|s\b|h\b|dB\b|k?Hz\b|giây|mili|phút|giờ|phần trăm)")
# A set or an interval, "{3,6}", "[-8,15]" or "[0,5)": its members are numbers of their own, not a
# decimal. A pair in round brackets is one only inside a formula: "(0,95)" is a decimal.
_MEMBER = r"(?:[-+−]?\d+(?:\.\d+)?|\\[lc]?dots)"
_MEMBERS = rf"\s*{_MEMBER}(?:\s*,\s*{_MEMBER})+\s*"
NUMBER_LIST_IN_BRACKETS = re.compile(rf"[\{{\[]{_MEMBERS}\\?[\}}\]\)]|\({_MEMBERS}\]")
ROUND_PAIR = re.compile(rf"\({_MEMBERS}\)")
FORMULA = re.compile(r"\$[^$]*\$")
# Besides Markdown and URLs: the TTS model reads <...> as a stage direction and |...| as overlapping
# speech, so none of these may reach it from text that started in a third-party paper.
MARKUP = re.compile(r"[$\\*_`#\[\]{}<>|^~=→←↔≤≥×≈±÷]|https?://|www\.")
MAGNITUDE = {
    "k": 10**3, "K": 10**3, "nghìn": 10**3, "ngàn": 10**3,
    "M": 10**6, "triệu": 10**6, "B": 10**9, "tỷ": 10**9, "tỉ": 10**9,
}


def spoken_value(token: str) -> Decimal | None:
    """Value of a number written the Vietnamese way (1.020 and 4,57); None if it is not."""
    if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?", token):  # never "0.589"
        return Decimal(token.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d+(?:,\d+)?", token):
        return Decimal(token.replace(",", "."))
    return None


def _source_values(token: str, thousands: bool) -> set[Decimal]:
    """The readings of a number found in a stored summary, which writes decimals with a point."""
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?", token):  # English thousands, not "0,733"
        return {Decimal(token.replace(",", ""))}
    if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3}){2,}", token):  # 1.000.000
        return {Decimal(token.replace(".", ""))}
    if re.fullmatch(r"\d+(?:[.,]\d+)?", token):
        if thousands and DOTTED.fullmatch(token):  # "1.020 câu"
            return {Decimal(token.replace(".", ""))}
        return {Decimal(token.replace(",", "."))}
    if "," in token:  # a list or a range written without spaces: 0,1,2 or 0.3,3
        return {Decimal(part) for part in token.split(",") if re.fullmatch(r"\d+(?:\.\d+)?", part)}
    return set()  # a version such as 1.2.1 is a label, not a figure


def flatten_text(value) -> str:
    if isinstance(value, dict):
        return " ".join(flatten_text(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(flatten_text(v) for v in value)
    return str(value)


def _separate_lists(text: str) -> str:
    def separate(found: re.Match) -> str:
        return found.group().replace(",", " ")

    text = FORMULA.sub(lambda formula: ROUND_PAIR.sub(separate, formula.group()), text)
    return NUMBER_LIST_IN_BRACKETS.sub(separate, text)


def read_figures(text: str) -> Iterator[tuple[str, set[Decimal]]]:
    """Each figure of a stored summary, as written, with the values it may be said as."""
    text = re.sub(r"(?<![\w.])\.(?=\d)", "0.", text)  # ".015" -> "0.015"
    text = _separate_lists(text)
    text = NAME_WITH_DIGITS.sub(" ", text)
    for match in NUMBER.finditer(text):
        token, word, letter = match.groups()
        multiplier = MAGNITUDE.get(word or letter, 1)
        spaced = None if word or letter else SPACED_MAGNITUDE.match(text, match.end())
        if spaced and FORMULA_INDEX.search(text, 0, match.start()):
            spaced = None
        thousands = bool(
            not (word or letter or spaced) and DOTTED.fullmatch(token)
            and marks_thousands(text, match.start(1), match.end(1))
        )
        values = {v * multiplier for v in _source_values(token, thousands)}
        if spaced:
            scaled = {v * MAGNITUDE[spaced[1]] for v in values}
            if spaced[1] != "B":
                values = scaled
            elif "," not in token and not text.startswith("/", spaced.end()):  # "5,212 B", "0 B/fr": bytes
                values = scaled if "." in token else values | scaled  # "4.0 B" is billions, "8 B" either
        yield token, values


def numbers_in_source(text: str) -> set[Decimal]:
    return set().union(*(values for _, values in read_figures(text)))


def source_text(slot: Slot, slots: list[Slot]) -> str:
    """The text a segment's facts must come from: its own item, or all titles for the intro."""
    if slot.role == "intro":
        return " ".join(s.title for s in slots)
    return f"{slot.title} {flatten_text(slot.summary)}"


def _allowed_numbers(slot: Slot, slots: list[Slot], week: str) -> set[Decimal]:
    allowed = numbers_in_source(source_text(slot, slots))
    if slot.role == "intro":  # "10 mục", "5 bài kỹ", "tuần 52 năm 2026"
        year, number = week.split("-W")
        allowed |= {Decimal(n) for n in range(1, len(slots))} | {Decimal(int(year)), Decimal(int(number))}
    return allowed


def _can_be_a_version(prefix: str, token: str) -> bool:
    """Whether the figure after this name or word may be a version and not a score."""
    name = prefix.strip(" -").lower()
    if name in SAYS_VERSION or name in TWO_DIGIT_VERSIONS or name.startswith(HIGH_VERSIONS):
        return True
    major, minor = token.split(".")
    if len(minor) > 1 or int(major) > MAX_MAJOR_VERSION:  # "UTMOS 2.58" is a score
        return False
    if is_metric(name) or SIZE_PART.search(name):
        return False
    return major != "0" or any(c.islower() for c in prefix)  # "Kokoro 0.8", but not "RTF 0.8"


def _is_version_label(match: re.Match, text: str, source: str) -> bool:
    """A version written exactly as the source writes it: "Qwen 2.5", "GPT-4.1", "bản 1.2.1"."""
    token = match.group(1)
    several_points = token.count(".") > 1  # 1.2.1 cannot be a measurement
    prefix = BEFORE_VERSION.search(text, 0, match.start(1))
    if not several_points and not (
        prefix and VERSION.fullmatch(token) and _can_be_a_version(prefix.group(), token)
        and not UNIT_AHEAD.match(text, match.end(1))
    ):
        return False
    for found in re.finditer(rf"(?<![\d.,]){re.escape(token)}(?![\d]|[.,]\d)", source):
        if several_points:
            return True
        if UNIT_AHEAD.match(source, found.end()):
            continue
        if prefix.group().strip().lower() in SAYS_VERSION:  # the source may name it instead
            named = BEFORE_VERSION.search(source, 0, found.start())
            if named and _can_be_a_version(named.group(), token):
                return True
        elif source.endswith(prefix.group(), 0, found.start()):
            return True
    return False


def _mentions(source: str, name: str) -> bool:
    """The name as a whole word: "B2" is not in "B200", nor "v1" in "v1.5"."""
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9]|\.\d)", source, re.IGNORECASE) is not None


def _turn_errors(text: str, source: str, allowed: set[Decimal]) -> list[str]:
    errors = []
    if markup := MARKUP.search(text):
        errors.append(f"contains markup, a symbol or a URL: {markup.group(0)!r}")
    for name in NAME_WITH_DIGITS.findall(text) + SIZE_LABEL.findall(text):
        if not _mentions(source, name):
            errors.append(f"name {name!r} is not in the source")
    figures = SIZE_LABEL.sub(" ", NAME_WITH_DIGITS.sub(" ", text))
    for dashed in dashes_that_are_not_ranges(figures):
        errors.append(f"{dashed!r} has a dash but is not a range: write the date or the change in words")
    for match in NUMBER.finditer(figures):
        token, word, letter = match.groups()
        value = spoken_value(token)
        if value is None:
            if not _is_version_label(match, figures, source):
                hint = f": write {token.replace('.', ',')}" if token.count(".") == 1 else ""
                errors.append(f"number {token!r} is not in Vietnamese format (4,57 and 1.020){hint}")
        elif value * MAGNITUDE.get(word or letter, 1) not in allowed:
            spoken = f"{token} {word or letter or ''}".strip()
            if token.count(".") == 1 and "," not in token and Decimal(token) in allowed:  # read as thousands
                errors.append(f"number {token!r} is not in Vietnamese format: write {token.replace('.', ',')}")
            else:
                errors.append(f"number {spoken!r} is not in the source")
    return errors


def _resize(syllables: int, target: int) -> str:
    """What to do to a segment's text, as a share of it.

    No syllable target is named: the writer writes more than it is asked for, so its instructions
    ask for less than the checks expect, and a second figure here would contradict them.
    """
    share = max(1, round(abs(target - syllables) / max(syllables, 1) * 100))
    change = f"make this segment about {share}% longer" if syllables < target else f"cut about {share}% of this segment"
    return f"{change} (it has {syllables} syllables)"


def segment_errors(slot: Slot, turns: list[dict], slots: list[Slot], week: str, final: bool = False) -> list[str]:
    source, allowed = source_text(slot, slots), _allowed_numbers(slot, slots, week)
    errors = []
    for number, turn in enumerate(turns, 1):
        errors += [f"turn {number}: {e}" for e in _turn_errors(turn["text"], source, allowed)]
    if {turn["speaker"] for turn in turns} != {"host", "expert"}:
        errors.append("both host and expert must speak")
    syllables = turns_syllables(turns)
    target, low, high = LENGTHS[slot.role]
    if final:
        low, high = (round(target * share) for share in FINAL_SEGMENT_RANGE)
    if not low <= syllables <= high:
        errors.append(f"too {'short' if syllables < target else 'long'}: {_resize(syllables, target)}")
    return errors


def script_errors(slots: list[Slot], segments: dict[str, list[dict]], week: str,
                  final: bool = False) -> dict[str, list[str]]:
    """Errors per segment key; empty when the whole script passes. `final` widens the lengths."""
    errors = {}
    for slot in slots:
        if found := segment_errors(slot, segments[slot.key], slots, week, final):
            errors[slot.key] = found

    _add_total_errors(errors, slots, segments, final)
    return errors


def total_bounds(slots: list[Slot], shares: tuple[float, float]) -> tuple[int, int]:
    """Fewest and most syllables of a whole script, as shares of the sum of its targets."""
    target = sum(LENGTHS[slot.role][0] for slot in slots)
    return round(target * shares[0]), round(target * shares[1])


def _add_total_errors(errors: dict[str, list[str]], slots: list[Slot], segments: dict[str, list[dict]],
                      final: bool) -> None:
    """Every segment can be inside its own range and the episode still be far too short or long.

    Only as many segments as it takes to close the gap are named, those furthest from their target
    first: a rewrite costs money and can break a segment that was right.
    """
    lengths = {slot.key: turns_syllables(segments[slot.key]) for slot in slots}
    total = sum(lengths.values())
    low, high = total_bounds(slots, FINAL_TOTAL_RANGE if final else TOTAL_RANGE)
    if low <= total <= high:
        return
    short = total < low
    gap = low - total if short else total - high
    targets = {slot.key: LENGTHS[slot.role][0] for slot in slots}
    off = {key: (target - lengths[key]) * (1 if short else -1) for key, target in targets.items()}
    for key in sorted(off, key=off.get, reverse=True):
        if gap <= 0 or off[key] <= 0:
            break
        errors.setdefault(key, []).append(
            f"the episode is too {'short' if short else 'long'}: {_resize(lengths[key], targets[key])}"
        )
        gap -= off[key]


# ---------------------------------------------------------------------------- syllable estimate

_VOWEL_GROUP = re.compile(
    "[aàáảãạăằắẳẵặâầấẩẫậeèéẻẽẹêềếểễệiìíỉĩịoòóỏõọôồốổỗộơờớởỡợuùúủũụưừứửữựyỳýỷỹỵ]+"
)
_WORD_OR_NUMBER = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+")


def _integer_syllables(n: int) -> int:
    """How many syllables Vietnamese needs to say n (close enough for a speaking rate)."""
    if n < 10:
        return 1
    if n < 20:
        return 1 if n == 10 else 2
    if n < 100:
        return 2 if n % 10 == 0 else 3
    if n < 1000:
        rest = n % 100
        return 2 + (_integer_syllables(rest) + (rest < 10) if rest else 0)
    for unit in (10**9, 10**6, 10**3):
        if n >= unit:
            head, rest = divmod(n, unit)
            return _integer_syllables(head) + 1 + (_integer_syllables(rest) if rest else 0)
    return 1


def count_syllables(text: str) -> int:
    """Estimate spoken syllables: a Vietnamese word is one, English terms and numbers more."""
    total = 0
    for token in _WORD_OR_NUMBER.findall(unicodedata.normalize("NFC", text)):
        if token[0].isdigit():
            value = spoken_value(token)
            whole, _, fraction = str(value if value is not None else 0).partition(".")
            total += _integer_syllables(int(whole)) + (1 + len(fraction) if fraction else 0)
        elif token.isascii() and token.isupper() and len(token) <= 4:
            total += len(token)  # acronyms are spelled out: T-T-S
        else:
            word = token.lower()
            groups = len(_VOWEL_GROUP.findall(word))
            if groups > 1 and word.isascii() and re.search(r"[^aeiouy]e$", word):
                groups -= 1  # silent final e: "voice", "large"
            total += max(groups, 1)
    return total


def turns_syllables(turns: list[dict]) -> int:
    return sum(count_syllables(turn["text"]) for turn in turns)

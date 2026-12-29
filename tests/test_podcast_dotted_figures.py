"""Whether the dot of "X.YYY" in a stored summary marks thousands, against cases read by hand."""
from pathlib import Path

from weekly_paper_digest.podcast.checks import read_figures

CASES = Path(__file__).with_name("dotted-figures.txt")


def read_as(context: str) -> str:
    """"T" if the figure between ⟦⟧ may be said as thousands, else "D"."""
    before, rest = context.split("⟦")
    token, after = rest.split("⟧")
    nth = sum(1 for found, _ in read_figures(before) if found == token)
    values = [values for found, values in read_figures(before + token + after) if found == token][nth]
    # "2.143k" is 2143 by its letter, not by its dot.
    return "T" if not after.startswith("k") and int(token.replace(".", "")) in values else "D"


def test_the_rule_reads_each_hand_labelled_figure_as_recorded():
    wrong = []
    for line in CASES.read_text(encoding="utf-8").splitlines():
        if line.startswith(("#", "D0\t")):
            continue
        label, context, _ = line.split("\t")
        expected = label[0]
        if label.endswith("!"):  # a known miss, so that a change either way shows up here
            expected = "D" if expected == "T" else "T"
        got = read_as(context)
        if got != expected:
            wrong.append(f"{label} read as {got}: {context}")
    assert wrong == []

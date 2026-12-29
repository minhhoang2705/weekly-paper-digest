"""Which items an episode discusses, and in which order."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..config import PodcastConfig

# The summary fields a script may draw on. The editorial ones (strengths, weaknesses, context) are
# left out; writer, code checks and fact check all see exactly these.
SUMMARY_FIELDS = ("tldr", "problem", "method", "setup", "results", "limitations", "takeaways")


@dataclass(frozen=True)
class Slot:
    """One segment of an episode. The program assigns these; the model only fills them in."""

    key: str                  # "intro", "item_01", ...
    role: str                 # "intro", "deep" or "brief"
    item_id: str | None = None
    kind: str | None = None   # paper, model, repo, release or blog
    title: str = ""
    summary: dict = field(default_factory=dict)


def select_slots(run: dict, settings: PodcastConfig) -> list[Slot]:
    """The intro, then the week's top items in rank order: the first ones in depth, the rest briefly."""
    ranked = sorted((row for row in run["items"] if row.get("rank") and row.get("summary")), key=lambda r: r["rank"])
    chosen = ranked[: settings.deep_items + settings.brief_items]
    if not chosen:
        raise ValueError(f"{run['week']} has no ranked item with a summary")
    slots = [Slot(key="intro", role="intro")]
    for position, row in enumerate(chosen, 1):
        slots.append(Slot(
            key=f"item_{position:02d}",
            role="deep" if position <= settings.deep_items else "brief",
            item_id=row["id"],
            # A release is stored as kind "repo" and told apart by its id (Item.is_release).
            kind="release" if row["id"].startswith("gh-release:") else row["kind"],
            title=row["title"],
            summary={name: row["summary"][name] for name in SUMMARY_FIELDS if row["summary"].get(name)},
        ))
    return slots

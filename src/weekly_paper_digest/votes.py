"""Reader votes: the stored file (state/votes.json) and the `reader-votes` issues that carry new ones.

The site cannot write to the repository, so it prefills an issue with one vote per line
(`+id` up, `-id` down, `~id` withdrawn) and a workflow ingests it. The repository is public: an
issue is untrusted input. Only issues the owner opened are read, only lines matching VOTE_LINE whose
id the repository already holds are accepted, and no text from a body is ever printed or executed.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path

from .state import write_json
from .store import load_runs

ISSUE_TITLE = "reader-votes"
VOTE_LINE = re.compile(r"([+\-~])(\S+)")
VOTE_VALUES = {"+": 1, "-": -1, "~": 0}


def votes_path(root: Path) -> Path:
    return root / "state" / "votes.json"


def load_votes(root: Path) -> dict[str, dict]:
    """item id -> {"vote": 1 | -1 | 0, "issue": number, "at": iso}. 0 records a withdrawn vote."""
    path = votes_path(root)
    return json.loads(path.read_text(encoding="utf-8"))["votes"] if path.exists() else {}


def save_votes(root: Path, votes: dict[str, dict]) -> None:
    write_json(votes_path(root), {"votes": dict(sorted(votes.items()))})


def known_ids(runs: list[dict]) -> set[str]:
    """Every id a vote may name: analysed items, their merged ids, and unread items."""
    ids: set[str] = set()
    for run in runs:
        for row in (*run["items"], *run.get("unread", [])):
            ids.add(row["id"])
            ids.update(row.get("merged_ids") or ())
    return ids


def is_vote_issue(issue: dict, owner: str) -> bool:
    """The issues API also lists pull requests; GitHub expressions compare case-insensitively.

    So the workflow's `if` is not enough: author and title are checked again, exactly.
    """
    return (
        "pull_request" not in issue
        and (issue.get("user") or {}).get("login") == owner
        and issue.get("title") == ISSUE_TITLE
    )


def apply_issue(votes: dict[str, dict], issue: dict, known: set[str]) -> tuple[int, int]:
    """Fold one issue into `votes`; returns (accepted lines, rejected lines).

    The issue number orders votes: a higher one is a newer decision. That keeps a second ingestion
    harmless even when an older issue is read again after a newer one was already applied.
    """
    number = issue["number"]
    accepted = rejected = 0
    for line in (issue.get("body") or "").splitlines():
        if not line:
            continue
        match = VOTE_LINE.fullmatch(line)
        if not match or match.group(2) not in known:
            rejected += 1
            continue
        sign, item_id = match.groups()
        accepted += 1
        if item_id in votes and votes[item_id]["issue"] > number:
            continue
        votes[item_id] = {"vote": VOTE_VALUES[sign], "issue": number, "at": issue.get("created_at")}
    return accepted, rejected


def ingest(root: Path, issues: Iterable[dict], owner: str) -> list[int]:
    """Apply every open vote issue of `owner`; returns the numbers of the issues that may be closed.

    An issue without a single accepted line stays open, so its author notices it was not counted.
    """
    votes = load_votes(root)
    known = known_ids(load_runs(root / "data"))
    processed: list[int] = []
    for issue in sorted((i for i in issues if is_vote_issue(i, owner)), key=lambda i: i["number"]):
        accepted, rejected = apply_issue(votes, issue, known)
        number = int(issue["number"])
        print(f"issue #{number}: {accepted} vote(s) accepted, {rejected} line(s) rejected")
        if accepted:
            processed.append(number)
        else:
            print(f"::warning::issue #{number} holds no valid vote; left open")
    save_votes(root, votes)
    return processed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weekly-votes", description="Ingest reader-votes issues into state/votes.json")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--issues", type=Path, required=True, help="JSON from `gh api --paginate --slurp .../issues`")
    parser.add_argument("--owner", required=True, help="only issues opened by this login are read")
    parser.add_argument("--processed-out", type=Path, required=True, help="write the numbers of issues to close, one per line")
    args = parser.parse_args(argv)
    try:
        pages = json.loads(args.issues.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"ERROR: cannot read {args.issues}: {type(exc).__name__}", file=sys.stderr)
        return 2
    issues = [issue for page in pages for issue in page]
    processed = ingest(args.root, issues, args.owner)
    args.processed_out.write_text("".join(f"{n}\n" for n in processed), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

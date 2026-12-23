"""Ingesting vote issues: the body is untrusted text from a public repository."""
import json
from pathlib import Path

import pytest

from weekly_paper_digest.votes import ingest, load_votes, main, votes_path

OWNER = "owner"
KNOWN = ["arxiv:2612.21454", "gh:a/b", "gh-release:o/n@v1.0", "url:https://b.test/p?x=1"]


@pytest.fixture
def root(tmp_path):
    (tmp_path / "data").mkdir()
    run = {
        "week": "2026-W52",
        "items": [{"id": KNOWN[0]}, {"id": KNOWN[1], "merged_ids": ["hf-model:a/b"]}, {"id": KNOWN[2]}],
        "unread": [{"id": KNOWN[3]}],
    }
    (tmp_path / "data" / "2026-W52.json").write_text(json.dumps(run), encoding="utf-8")
    return tmp_path


def _issue(number, body, *, login=OWNER, title="reader-votes", **extra):
    return {
        "number": number, "title": title, "body": body, "user": {"login": login},
        "created_at": f"2026-12-{number:02}T03:00:00Z", **extra,
    }


def _result(root):
    return {item_id: record["vote"] for item_id, record in load_votes(root).items()}


def test_accepts_every_known_kind_of_id_including_merged_and_unread(root):
    body = "\r\n".join([f"+{KNOWN[0]}", "-hf-model:a/b", f"+{KNOWN[2]}", f"-{KNOWN[3]}"])
    assert ingest(root, [_issue(1, body)], OWNER) == [1]
    assert _result(root) == {KNOWN[0]: 1, "hf-model:a/b": -1, KNOWN[2]: 1, KNOWN[3]: -1}


@pytest.mark.parametrize("issue", [
    _issue(1, f"+{KNOWN[0]}", login="stranger"),
    _issue(1, f"+{KNOWN[0]}", login="Owner"),
    _issue(1, f"+{KNOWN[0]}", title="Reader-Votes"),
    _issue(1, f"+{KNOWN[0]}", title="reader-votes "),
    _issue(1, f"+{KNOWN[0]}", title="a bug"),
    _issue(1, f"+{KNOWN[0]}", pull_request={"url": "x"}),
    _issue(1, f"+{KNOWN[0]}", user=None),
])
def test_ignores_issues_that_are_not_the_owners_vote_issues(root, issue):
    assert ingest(root, [issue], OWNER) == []
    assert _result(root) == {}


def test_ignores_unknown_ids_and_malformed_lines_without_echoing_them(root, capsys):
    body = "\n".join([
        "+arxiv:0000.00000", f"+ {KNOWN[0]}", f" +{KNOWN[0]}", f"+{KNOWN[0]} ", KNOWN[0], f"*{KNOWN[0]}",
        f"+{KNOWN[0]} extra", "::add-mask::secret", "$(touch /tmp/pwned)", f"-{KNOWN[1]}",
    ])
    assert ingest(root, [_issue(1, body)], OWNER) == [1]
    assert _result(root) == {KNOWN[1]: -1}
    out = capsys.readouterr().out
    assert "1 vote(s) accepted, 9 line(s) rejected" in out
    assert "add-mask" not in out and "pwned" not in out


def test_an_issue_without_a_valid_vote_stays_open(root, capsys):
    assert ingest(root, [_issue(1, "hello"), _issue(2, None)], OWNER) == []
    assert "::warning::issue #1" in capsys.readouterr().out


def test_latest_vote_wins_and_a_withdrawn_one_is_recorded(root):
    issues = [_issue(3, f"~{KNOWN[0]}"), _issue(2, f"+{KNOWN[0]}\n+{KNOWN[1]}\n-{KNOWN[1]}")]
    assert ingest(root, issues, OWNER) == [2, 3]
    assert _result(root) == {KNOWN[0]: 0, KNOWN[1]: -1}


def test_ingesting_again_changes_nothing_even_after_a_newer_issue(root):
    old, new = _issue(4, f"+{KNOWN[0]}"), _issue(5, f"-{KNOWN[0]}")
    ingest(root, [old], OWNER)
    ingest(root, [old], OWNER)
    ingest(root, [new], OWNER)
    first = votes_path(root).read_bytes()
    # The old issue could not be closed and is read again, on its own.
    assert ingest(root, [old], OWNER) == [4]
    assert votes_path(root).read_bytes() == first
    assert load_votes(root)[KNOWN[0]] == {"vote": -1, "issue": 5, "at": "2026-12-05T03:00:00Z"}


def test_command_reads_slurped_pages_and_lists_the_issues_to_close(root, tmp_path):
    pages = [[_issue(7, f"+{KNOWN[0]}")], [_issue(6, f"-{KNOWN[1]}"), _issue(8, "nothing")]]
    source, processed = tmp_path / "issues.json", tmp_path / "processed.txt"
    source.write_text(json.dumps(pages), encoding="utf-8")
    args = ["--root", str(root), "--issues", str(source), "--owner", OWNER, "--processed-out", str(processed)]
    assert main(args) == 0
    assert processed.read_text(encoding="utf-8") == "6\n7\n"
    assert _result(root) == {KNOWN[0]: 1, KNOWN[1]: -1}


def test_command_fails_without_writing_when_the_listing_is_unreadable(root, tmp_path):
    source = tmp_path / "issues.json"
    source.write_text("gh: Not Found", encoding="utf-8")
    args = ["--root", str(root), "--issues", str(source), "--owner", OWNER, "--processed-out", str(tmp_path / "p")]
    assert main(args) == 2
    assert not votes_path(root).exists() and not (tmp_path / "p").exists()


def test_the_committed_votes_file_loads():
    assert isinstance(load_votes(Path(".")), dict)

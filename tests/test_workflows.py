"""Invariants the two workflows share: they push to the same branch and write the same files."""
import os
import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = {p.name: p.read_text(encoding="utf-8") for p in Path(".github/workflows").glob("*.yml")}
DIGEST, VOTES = "weekly-digest.yml", "reader-votes.yml"


def _parsed(name):
    return yaml.safe_load(WORKFLOWS[name])


@pytest.mark.parametrize("concurrency", [
    _parsed(DIGEST)["concurrency"],
    _parsed(VOTES)["jobs"]["votes"]["concurrency"],
])
def test_both_workflows_queue_in_one_group_without_cancelling(concurrency):
    assert concurrency == {"group": "weekly-digest", "cancel-in-progress": False, "queue": "max"}


def test_votes_workflow_joins_the_group_only_for_the_owners_vote_issues():
    workflow = _parsed(VOTES)
    assert "concurrency" not in workflow   # a workflow-level group is joined before `if` is read
    condition = workflow["jobs"]["votes"]["if"]
    assert "github.event.issue.user.login == github.repository_owner" in condition
    assert "github.event.issue.title == 'reader-votes'" in condition


def test_issue_text_never_reaches_a_workflow_expression():
    assert not re.search(r"github\.event\.issue\.body", WORKFLOWS[VOTES])
    for step in _parsed(VOTES)["jobs"]["votes"]["steps"]:
        assert "${{" not in step.get("run", "")


@pytest.mark.parametrize("name", [DIGEST, VOTES])
def test_actions_are_pinned_by_commit(name):
    uses = re.findall(r"uses:\s*(\S+)", WORKFLOWS[name])
    assert uses and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action) for action in uses)


@pytest.mark.parametrize("name", [DIGEST, VOTES])
def test_checkout_takes_the_branch_head_not_the_commit_that_was_queued(name):
    steps = next(iter(_parsed(name)["jobs"].values()))["steps"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] in ("main", "${{ github.ref }}")


@pytest.mark.parametrize("path", [".github/workflows/weekly-digest.yml", ".github/workflows/reader-votes.yml", "scripts/run-weekly.sh"])
def test_every_committed_path_exists_and_includes_the_votes(path):
    """`git add` fails on a missing path, which in the digest run would come after the paid calls."""
    line = next(line for line in Path(path).read_text(encoding="utf-8").splitlines() if "git add -- " in line)
    paths = line.split("git add -- ")[1].split()
    assert "state/votes.json" in paths
    assert not [p for p in paths if not Path(p).exists()]
    assert not [p for p in paths if "_backup" in p or p.rstrip("/") == "state"]


def test_issues_are_closed_only_after_the_push_step():
    names = [s.get("name") for s in _parsed(VOTES)["jobs"]["votes"]["steps"]]
    assert names.index("Commit and push") < names.index("Ask GitHub Pages to rebuild") < names.index("Close the ingested issues")
    close = _parsed(VOTES)["jobs"]["votes"]["steps"][-1]
    assert "always()" not in close["if"] and "failure()" not in close["if"]


def test_only_the_digest_run_refreshes_figures_and_it_commits_them():
    """reader-votes.yml rebuilds from the committed cache, so it stays offline and keeps the figures."""
    assert "weekly-site --refresh-figures" in WORKFLOWS[DIGEST]
    assert "state/figures.json" in next(line for line in WORKFLOWS[DIGEST].splitlines() if "git add -- " in line)
    assert "--refresh-figures" not in WORKFLOWS[VOTES]


def test_a_hung_figure_refresh_cannot_cost_the_digest_run():
    build = next(s for s in _parsed(DIGEST)["jobs"]["digest"]["steps"] if s.get("name") == "Build the site")["run"]
    assert "timeout --kill-after=30s 25m uv run --frozen weekly-site --refresh-figures ||" in build
    assert "uv run --frozen weekly-site\n" in build   # the offline fallback


def test_the_local_run_script_publishes_figures_like_the_workflow():
    script = Path("scripts/run-weekly.sh").read_text(encoding="utf-8")
    assert "weekly-site --refresh-figures" in script
    assert "state/figures.json" in next(line for line in script.splitlines() if "git add -- " in line)


def _podcast_job():
    return _parsed(DIGEST)["jobs"]["podcast"]


def _podcast_step(name):
    return next(s for s in _podcast_job()["steps"] if s.get("name") == name)


def test_the_podcast_is_its_own_job_after_the_digest_and_not_for_dry_runs_or_backfill():
    job = _podcast_job()
    assert job["needs"] == "digest"
    condition = job["if"]
    assert "!cancelled()" in condition and "inputs.dry_run != true" in condition
    assert "inputs.week == ''" in condition and "github.ref == 'refs/heads/main'" in condition
    assert job["permissions"] == {"contents": "write", "pages": "write"}
    assert 0 < job["timeout-minutes"] <= 60
    # The workflow's group already covers every job; joining it again from the job would deadlock.
    assert "concurrency" not in job
    assert job["steps"][0]["with"]["ref"] == "main"
    assert _parsed(DIGEST)["jobs"]["digest"]["outputs"]["week"] == "${{ steps.plan.outputs.week }}"


def test_the_attempt_is_pushed_before_anything_is_paid_and_only_the_build_gets_the_key():
    names = [s.get("name") for s in _podcast_job()["steps"]]
    order = ["Decide what is left to do", "Count the attempt", "Build the episode",
             "Put the episode on its release", "Commit the episode and rebuild the site",
             "Ask GitHub Pages to rebuild"]
    assert [n for n in names if n in order] == order
    assert "scripts/podcast-push.sh" in _podcast_step("Count the attempt")["run"]
    with_key = [s["name"] for s in _podcast_job()["steps"] if "GEMINI_API_KEY" in s.get("env", {})]
    assert with_key == ["Build the episode"]
    assert "steps.claim.outputs.allowed == 'true'" in _podcast_step("Build the episode")["if"]
    for step in _podcast_job()["steps"]:
        assert "${{" not in step.get("run", "")


def test_the_episode_commit_rebuilds_the_site_and_pages():
    commit = _podcast_step("Commit the episode and rebuild the site")
    assert commit["env"]["PODCAST_REBUILD"] == "1" and "podcast-push.sh" in commit["run"]
    assert "steps.push.outputs.pushed == 'true'" in _podcast_step("Ask GitHub Pages to rebuild")["if"]
    assert os.access("scripts/podcast-push.sh", os.X_OK)


def test_reader_votes_rebuild_keeps_the_podcast_pages():
    """It runs weekly-site on a full checkout of main, which holds podcasts/, and commits docs/."""
    steps = _parsed(VOTES)["jobs"]["votes"]["steps"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"] == {"ref": "main"}
    assert any("weekly-site" in s.get("run", "") for s in steps)
    assert "docs" in next(line for line in WORKFLOWS[VOTES].splitlines() if "git add -- " in line)

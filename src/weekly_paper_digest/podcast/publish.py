"""Decide what a run has to do, count paid attempts, and put an episode on a GitHub Release.

Order of publishing: a draft release receives the MP3 and its record, both are checked, the
release is published, and only then is the record committed. A run that died in between finds
what is on the release: both files complete and it only has to publish and commit, anything
less and they are built and uploaded again.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import httpx

from ..http import USER_AGENT
from .episode import asset_name, check_episode, load_episodes, release_tag

log = logging.getLogger(__name__)

ATTEMPTS_FILE = Path("state") / "podcast_attempts.json"


class Releases:
    """The few `gh release` commands needed, against one repository."""

    def __init__(self, repo: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> None:
        self.repo, self._run = repo, run

    def _gh(self, *args: str) -> subprocess.CompletedProcess:
        return self._run(["gh", "release", *args, "--repo", self.repo], capture_output=True, text=True,
                         check=False, timeout=900)

    def _checked(self, *args: str) -> str:
        result = self._gh(*args)
        if result.returncode:
            raise RuntimeError(f"gh release {args[0]} {args[1]} failed: {result.stderr.strip()}")
        return result.stdout

    def view(self, tag: str) -> dict | None:
        """{"draft": bool, "assets": {name: size}}; None when there is no release.

        An asset is listed only when GitHub says it is uploaded and it is not empty.
        """
        result = self._gh("view", tag, "--json", "isDraft,assets")
        if result.returncode:
            if "release not found" in result.stderr.lower():
                return None
            # Anything else (network, token) must not look like "no release": that would pay again.
            raise RuntimeError(f"gh release view {tag} failed: {result.stderr.strip()}")
        data = json.loads(result.stdout)
        assets = {a["name"]: a["size"] for a in data["assets"]
                  if a.get("state") == "uploaded" and a.get("size", 0) > 0}
        return {"draft": data["isDraft"], "assets": assets}

    def create_draft(self, tag: str, title: str, notes: str) -> None:
        # --latest=false: a weekly episode must not become the repository's "latest release".
        self._checked("create", tag, "--title", title, "--notes", notes, "--draft", "--latest=false")

    def upload(self, tag: str, files: list[Path]) -> None:
        self._checked("upload", tag, *map(str, files), "--clobber")

    def publish_draft(self, tag: str) -> None:
        self._checked("edit", tag, "--draft=false", "--latest=false")

    def download(self, tag: str, name: str, directory: Path) -> Path:
        self._checked("download", tag, "--pattern", name, "--dir", str(directory), "--clobber")
        return directory / name


def audio_gone(url: str, client: httpx.Client | None = None) -> bool:
    """True only when the server says the file is not there. A network problem is not a reason to pay again."""
    try:
        with client or httpx.Client(follow_redirects=True, timeout=30, headers={"User-Agent": USER_AGENT}) as http:
            return http.head(url, follow_redirects=True).status_code in (404, 410)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        log.warning("could not check %s: %s", url, exc)
        return False


def read_attempts(root: Path) -> dict:
    path = root / ATTEMPTS_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write_attempts(root: Path, attempts: dict) -> None:
    path = root / ATTEMPTS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(attempts, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def claim_attempt(root: Path, week: str, limit: int) -> bool:
    """Count one paid attempt for the week, unless the limit is used up.

    The caller commits and pushes the file before spending, so an attempt that crashes or
    times out still counts.
    """
    attempts = read_attempts(root)
    entry = attempts.setdefault(week, {"attempts": 0, "usd": []})
    if entry["attempts"] >= limit:
        return False
    entry["attempts"] += 1
    _write_attempts(root, attempts)
    return True


def record_spend(root: Path, week: str, usd: float) -> None:
    attempts = read_attempts(root)
    attempts.setdefault(week, {"attempts": 0, "usd": []})["usd"].append(round(usd, 4))
    _write_attempts(root, attempts)


def _restore(root: Path, week: str, releases: Releases, release: dict, bases: list[str]) -> bool:
    """Put the record of a fully uploaded episode back into podcasts/, at no cost."""
    mp3, record = asset_name(week, "mp3"), asset_name(week, "json")
    if not {mp3, record} <= set(release["assets"]):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        downloaded = releases.download(release_tag(week), record, Path(tmp))
        staged = Path(tmp) / "root" / "podcasts" / f"{week}.json"
        staged.parent.mkdir(parents=True)
        shutil.copy(downloaded, staged)
        episodes = load_episodes(Path(tmp) / "root", bases)
        if not episodes or episodes[0]["audio"]["bytes"] != release["assets"][mp3]:
            log.warning("the release of %s does not match its record", week)
            return False
        if release["draft"]:
            releases.publish_draft(release_tag(week))
        target = root / "podcasts" / f"{week}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(staged, target)
    return True


def plan(root: Path, week: str, *, enabled: bool, limit: int, releases: Releases, bases: list[str],
         gone: Callable[[str], bool] = audio_gone) -> str:
    """"skip", "restored" (the record is back in podcasts/) or "build"."""
    if not enabled:
        log.info("the podcast is turned off in config.yaml")
        return "skip"
    if not (root / "digests" / f"{week}.md").exists() or not (root / "data" / f"{week}.json").exists():
        log.info("%s has no digest yet", week)
        return "skip"
    published = next((e for e in load_episodes(root, bases) if e["week"] == week), None)
    if published and not gone(published["audio"]["url"]):
        log.info("%s already has an episode", week)
        return "skip"
    release = releases.view(release_tag(week))
    if release and _restore(root, week, releases, release, bases):
        log.info("%s: the release was complete, restored its record", week)
        return "restored"
    used = read_attempts(root).get(week, {}).get("attempts", 0)
    if used >= limit:
        log.warning("%s: %d of %d attempts used, giving up on this week", week, used, limit)
        return "skip"
    return "build"


def publish(root: Path, week: str, out: Path, releases: Releases, bases: list[str]) -> None:
    """Upload the built episode, then place its record in podcasts/ for the commit."""
    mp3, record = out / asset_name(week, "mp3"), out / asset_name(week, "json")
    episode = json.loads(record.read_text(encoding="utf-8"))
    check_episode(episode, week, bases)  # never upload a record the site would refuse to show
    if mp3.stat().st_size != episode["audio"]["bytes"]:
        raise RuntimeError(f"{out} does not hold a finished episode of {week}")
    tag = release_tag(week)
    if releases.view(tag) is None:  # otherwise a run that failed half way left one to reuse
        releases.create_draft(tag, f"Podcast {week}",
                              f"Vietnamese podcast of the {week} digest. Both voices are AI-generated.")
    releases.upload(tag, [mp3, record])
    release = releases.view(tag)
    if release is None or any(release["assets"].get(f.name) != f.stat().st_size for f in (mp3, record)):
        raise RuntimeError(f"the upload to {tag} is incomplete, so it is not published; a rerun uploads again")
    if release["draft"]:
        releases.publish_draft(tag)
    target = root / "podcasts" / f"{week}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(record, target)

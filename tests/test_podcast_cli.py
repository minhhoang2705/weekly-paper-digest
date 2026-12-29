"""The `weekly-podcast` command: the workflow steps, the spending ceiling, and the MP3 export."""
import shutil
import subprocess
from pathlib import Path

import pytest

from weekly_paper_digest.podcast import cli
from weekly_paper_digest.podcast.audio import PAUSE_SECONDS, assemble, export_mp3, find_ffmpeg
from weekly_paper_digest.podcast.publish import read_attempts
from weekly_paper_digest.podcast.speech import BYTES_PER_SECOND

WEEK = "2026-W52"


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copy("config.yaml", tmp_path / "config.yaml")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-key")
    return tmp_path


def run(root: Path, *args: str) -> int:
    return cli.main(["--root", str(root), "--week", WEEK, *args])


class Built:
    """Stands in for everything a build would pay for, and notes what the command handed over."""

    def __init__(self, monkeypatch, spend: float = 0.0):
        self.seen = {}

        def produce(*, ledger, **_):
            self.seen["ceiling"] = ledger.ceiling_usd
            if spend:
                ledger.record_unconfirmed("script", "gemini-4-neon", spend)

        monkeypatch.setattr(cli, "LLM", lambda **options: self.seen.update(llm=options))
        monkeypatch.setattr(cli, "build_tts_client", lambda key: None)
        monkeypatch.setattr(cli, "find_ffmpeg", lambda: "ffmpeg")
        monkeypatch.setattr(cli, "produce", produce)


@pytest.mark.parametrize("ceiling", ["0", "-1", "nan", "inf"])
def test_a_ceiling_that_is_not_a_positive_amount_is_refused(root, monkeypatch, ceiling):
    built = Built(monkeypatch)
    with pytest.raises(SystemExit) as stopped:
        run(root, "--max-usd", ceiling)
    assert stopped.value.code == 2 and built.seen == {}


def test_the_build_takes_its_ceiling_from_the_option_or_the_config(root, monkeypatch):
    built = Built(monkeypatch)
    assert run(root, "--max-usd", "0.25") == 0 and built.seen["ceiling"] == 0.25
    assert run(root) == 0 and built.seen["ceiling"] == 2.5
    assert built.seen["llm"] == {"retry": False, "timeout_seconds": 600}


def test_the_cost_of_a_build_is_added_to_the_weeks_record_when_asked(root, monkeypatch):
    Built(monkeypatch, spend=0.4)
    assert run(root, "--record-spend") == 0
    assert read_attempts(root)[WEEK]["usd"] == [0.4]


def test_a_lost_answer_uses_one_attempt_and_records_what_it_may_have_cost(root, monkeypatch):
    Built(monkeypatch)

    def times_out(*, ledger, **_):
        ledger.record_unconfirmed("script", "gemini-4-neon", 0.63)
        raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(cli, "produce", times_out)
    assert run(root, "--step", "claim") == 0
    assert run(root, "--record-spend") == 1
    assert read_attempts(root)[WEEK] == {"attempts": 1, "usd": [0.63]}


def test_the_workflow_steps_hand_their_result_to_the_job(root, monkeypatch):
    output = root / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert run(root, "--step", "plan") == 0  # no digest of that week here
    for _ in range(4):
        assert run(root, "--step", "claim") == 0
    assert output.read_text().split() == ["action=skip", *["allowed=true"] * 3, "allowed=false"]


def test_a_failure_is_one_line_and_a_failed_exit(root, capsys):
    assert run(root, "--step", "publish", "--out", str(root / "nothing")) == 1
    assert capsys.readouterr().err.startswith("ERROR: FileNotFoundError: ")


def test_the_export_is_a_mono_mp3_as_long_as_its_segments_and_pauses(tmp_path):
    try:
        ffmpeg = find_ffmpeg()
    except RuntimeError:
        pytest.skip("no ffmpeg here: run with `uv run --group podcast pytest`")
    half_second_of_wave = (b"\xa0\x0f" * 12 + b"\x60\xf0" * 12) * 500  # a 1 kHz square wave
    pcm, _ = assemble([half_second_of_wave * 4, half_second_of_wave * 6])
    mp3 = tmp_path / "episode.mp3"
    seconds = export_mp3(pcm, mp3, title="Digest", ffmpeg=ffmpeg)
    assert len(half_second_of_wave) == BYTES_PER_SECOND // 2
    assert seconds == pytest.approx(2 + 3 + PAUSE_SECONDS, abs=0.2)
    described = subprocess.run([ffmpeg, "-hide_banner", "-i", str(mp3)], capture_output=True, text=True).stderr
    assert "Audio: mp3" in described and "mono" in described and "title           : Digest" in described

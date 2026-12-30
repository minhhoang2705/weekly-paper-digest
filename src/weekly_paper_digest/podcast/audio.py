"""Join the segments, place their timestamps and export a loudness-matched MP3 with ffmpeg."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from array import array
from pathlib import Path

from .speech import BYTES_PER_SECOND, SAMPLE_RATE, SILENT_RMS, WINDOW_SAMPLES

PAUSE_SECONDS = 0.6
FULL_SCALE = 32768
# Every segment is its own reading, and they came out up to 3.6 dB apart. Each is brought to one
# speech level before they are joined: this one, about what the voices average, or a lower one if
# some segment has a peak that would not fit under the ceiling.
SEGMENT_RMS = FULL_SCALE * 10 ** (-20 / 20)
PEAK_CEILING = FULL_SCALE * 10 ** (-1 / 20)
RELATIVE_GATE = 0.1  # -10 dB of the mean energy, so that pauses and breaths do not count
MP3_BITRATE = "64k"
# The usual level for a mono podcast, with a true peak of at most -1.5 dBTP in the published file.
# loudnorm is asked for -2 because the MP3 encoder raises the peaks by up to 0.7 dB afterwards.
LOUDNESS = "I=-19:TP=-2:LRA=11"


def find_ffmpeg() -> str:
    """The pinned binary of the `podcast` dependency group, else one already on PATH."""
    try:
        import imageio_ffmpeg
    except ImportError:
        if found := shutil.which("ffmpeg"):
            return found
        raise RuntimeError("No ffmpeg: run with `uv run --group podcast weekly-podcast`") from None
    return imageio_ffmpeg.get_ffmpeg_exe()


def speech_rms(samples: array) -> float:
    """Root mean square of the windows that hold speech; 0 if none does."""
    windows = []
    for start in range(0, len(samples), WINDOW_SAMPLES):
        window = samples[start:start + WINDOW_SAMPLES]
        energy = sum(sample * sample for sample in window)
        if energy >= SILENT_RMS ** 2 * len(window):
            windows.append((energy, len(window)))
    if not windows:
        return 0.0
    gate = RELATIVE_GATE * sum(e for e, _ in windows) / sum(n for _, n in windows)
    loud = [(e, n) for e, n in windows if e >= gate * n]
    return math.sqrt(sum(e for e, _ in loud) / sum(n for _, n in loud))


def level(segments: list[bytes]) -> list[bytes]:
    """The segments at one speech loudness, none of them clipped."""
    read = [array("h", pcm) for pcm in segments]  # native byte order, little-endian where this runs
    loudness = [speech_rms(samples) for samples in read]
    reachable = [PEAK_CEILING * rms / max(map(abs, samples)) for samples, rms in zip(read, loudness) if rms]
    target = min([SEGMENT_RMS, *reachable])
    return [
        array("h", [round(sample * target / rms) for sample in samples]).tobytes() if rms else samples.tobytes()
        for samples, rms in zip(read, loudness)
    ]


def assemble(segments: list[bytes]) -> tuple[bytes, list[tuple[float, float]]]:
    """The joined PCM and (start, length) in seconds for every segment, levelled to one loudness."""
    segments = level(segments)
    pause = b"\x00" * (int(PAUSE_SECONDS * SAMPLE_RATE) * 2)
    times, offset = [], 0
    for pcm in segments:
        times.append((round(offset / BYTES_PER_SECOND, 2), round(len(pcm) / BYTES_PER_SECOND, 2)))
        offset += len(pcm) + len(pause)
    return pause.join(segments), times


def _run(ffmpeg: str, args: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess:
    result = subprocess.run([ffmpeg, "-hide_banner", "-y", *args], input=stdin, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"ffmpeg failed: {result.stderr.decode(errors='replace')[-1500:]}")
    return result


def export_mp3(pcm: bytes, path: Path, *, title: str, ffmpeg: str) -> float:
    """Two-pass loudness normalization into a mono MP3. Returns its decoded length in seconds."""
    raw = ["-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0"]
    log = _run(ffmpeg, [*raw, "-af", f"loudnorm={LOUDNESS}:print_format=json", "-f", "null", "-"], pcm)
    text = log.stderr.decode(errors="replace")
    measured = json.loads(text[text.rindex("{"): text.rindex("}") + 1])
    second_pass = (
        f"loudnorm={LOUDNESS}:measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
        f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
        f":offset={measured['target_offset']}:linear=true"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    _run(ffmpeg, [*raw, "-af", second_pass, "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "libmp3lame",
                  "-b:a", MP3_BITRATE, "-metadata", f"title={title}", str(path)], pcm)

    decoded = _run(ffmpeg, ["-i", str(path), "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "pipe:1"]).stdout
    seconds, expected = len(decoded) / BYTES_PER_SECOND, len(pcm) / BYTES_PER_SECOND
    if abs(seconds - expected) > 1.0:  # the timestamps come from the PCM, so they must still fit
        raise RuntimeError(f"{path.name} lasts {seconds:.1f} s but the segments add up to {expected:.1f} s")
    return round(seconds, 2)

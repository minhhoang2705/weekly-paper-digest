"""Text to speech: one two-speaker request per segment, with a length check on what comes back.

API notes (https://ai.google.dev/gemini-api/docs/speech-generation): TTS needs v1beta, the text
is read verbatim, and a unary request returns WAV unless headerless PCM is asked for.
"""
from __future__ import annotations

import base64
import logging
import re
import time
from collections.abc import Callable

from google import genai
from google.genai import types

from .checks import count_syllables
from .cost import CostLedger, may_be_billed
from .spoken_numbers import numbers_in_words

log = logging.getLogger(__name__)

SAMPLE_RATE = 24_000
BYTES_PER_SECOND = SAMPLE_RATE * 2  # 16-bit mono
SPEAKER_LABELS = {"host": "Host", "expert": "Expert"}
MAX_OUTPUT_TOKENS = 16_384  # serving limit of one request, about 11 minutes of audio
SYLLABLES_PER_SECOND = 243 / 60  # measured on the chosen voice pair
# Segments of the listening sample read at 0.96 to 1.09 times that rate. Outside this wider band
# the audio is cut off (too short) or repeats itself (too long).
DURATION_RATIO = (0.75, 1.35)
# Loudness limits for 16-bit samples. Real segments of the chosen voices average -23 to -20 dB of
# full scale and their longest pause is about 1 s.
WINDOW_SAMPLES = SAMPLE_RATE // 10  # 100 ms
SILENT_RMS = 104  # -50 dB: a window below it holds no voice
MIN_SEGMENT_RMS = 328  # -40 dB: a whole segment below it is not a usable reading
MAX_SILENCE_SECONDS = 4.0
MAX_ATTEMPTS = 3

# Voices read a hyphen between words aloud ("gạch nối"): "full-duplex", "Qwen3-TTS".
# A minus sign or a range between two numbers is left alone.
_HYPHEN_BETWEEN_WORDS = re.compile(r"(?<=[^\W\d_])[-‐‑–](?=\w)|(?<=\d)[-‐‑](?=[^\W\d_])")
# A name that starts with a letter loses all its hyphens: "Qwen3.5-4B". "8-10x" starts with a digit.
_HYPHENATED_NAME = re.compile(r"(?<![\w.])[^\W\d_][\w.]*(?:[-‐‑–][\w.]+)+")
# A dash between clauses becomes a pause.
_CLAUSE_DASH = re.compile(r"\s*—\s*|(?<=\D)\s+–\s+(?=\D)")


class SpeechFailed(RuntimeError):
    """A segment could not be read correctly: there is no episode this time."""


def speakable(text: str) -> str:
    """The text as sent to TTS; the transcript keeps the readable form."""
    text = _CLAUSE_DASH.sub(", ", text)
    text = numbers_in_words(text)  # while a hyphenated name is still one word with its digits
    text = _HYPHENATED_NAME.sub(lambda name: re.sub(r"[-‐‑–]", " ", name.group()), text)
    return _HYPHEN_BETWEEN_WORDS.sub(" ", text)


def build_tts_client(api_key: str) -> genai.Client:
    """A client that sends each request once: `synthesize` does the counted retries itself."""
    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta", timeout=600_000))
    # No public option gives a single request here: the SDK raises `retry_options.attempts=0` to 1
    # while building the client, and reads that 1 as "retry once" for interactions. The request
    # count tests fail if an SDK upgrade changes this.
    client.interactions.sdk_configuration.retry_config.max_retries = 0
    return client


def _silence_problem(pcm: bytes) -> str | None:
    """Why this audio holds no voice, or too long a hole, or None."""
    samples = memoryview(pcm).cast("h")  # little-endian, like every machine this runs on
    total = longest = run = 0
    for start in range(0, len(samples), WINDOW_SAMPLES):
        window = samples[start:start + WINDOW_SAMPLES]
        energy = sum(sample * sample for sample in window)
        total += energy
        run = run + 1 if energy < SILENT_RMS ** 2 * len(window) else 0
        longest = max(longest, run)
    if total < MIN_SEGMENT_RMS ** 2 * len(samples):
        return "the audio is silent or nearly so"
    seconds = longest * WINDOW_SAMPLES / SAMPLE_RATE
    if seconds > MAX_SILENCE_SECONDS:
        return f"the audio is quiet for {seconds:.0f} s in a row"
    return None


def duration_problem(pcm: bytes, turns: list[dict]) -> str | None:
    """Why this audio cannot be the whole of these turns read once, or None."""
    seconds = len(pcm) / BYTES_PER_SECOND
    spoken = sum(count_syllables(speakable(turn["text"])) for turn in turns)
    expected = spoken / SYLLABLES_PER_SECOND
    low, high = DURATION_RATIO
    if not expected * low <= seconds <= expected * high:
        return f"{seconds:.1f} s of audio for text that takes about {expected:.1f} s"
    return _silence_problem(pcm)


def _audio_bytes(interaction) -> bytes:
    """All audio blocks of the answer, in order."""
    return b"".join(
        base64.b64decode(content.data)
        for step in interaction.steps or []
        if step.type == "model_output"
        for content in step.content or []
        if content.type == "audio"
    )


def _request(client, model: str, voices: dict[str, str], turns: list[dict]):
    return client.interactions.create(
        model=model,
        input=[{
            "type": "user_input",
            "content": [{
                "type": "text",
                "text": speakable(turn["text"]),
                "annotations": [{"type": "speech_metadata", "speaker": SPEAKER_LABELS[turn["speaker"]]}],
            } for turn in turns],
        }],
        response_format={"type": "audio", "mime_type": "audio/l16", "sample_rate": SAMPLE_RATE},
        generation_config={"speech_config": {"speakers": [
            {"speaker": label, "voice": voices[role]} for role, label in SPEAKER_LABELS.items()
        ]}},
    )


def synthesize(client, ledger: CostLedger, model: str, voices: dict[str, str], turns: list[dict],
               label: str, sleep: Callable[[float], None] | None = None) -> bytes:
    """Headerless PCM for one segment. A failed, empty, cut or looping reading is read again."""
    input_tokens = sum(len(speakable(turn["text"])) for turn in turns)  # well above the real count
    problem = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        step = f"tts {label}" + (f" (attempt {attempt})" if attempt > 1 else "")
        worst = ledger.reserve(step, model, input_tokens, MAX_OUTPUT_TOKENS)
        try:
            interaction = _request(client, model, voices, turns)
        except Exception as exc:  # noqa: BLE001 - any failure of this one request is retried
            status = getattr(exc, "status_code", None)
            if may_be_billed(status):
                ledger.record_unconfirmed(step, model, worst)
            if status is not None and status < 500 and status not in (408, 429):
                raise SpeechFailed(f"{label}: the API refused the request: {exc}") from exc
            problem = f"request failed: {exc}"
        else:
            usage = interaction.usage
            if usage is None:
                ledger.record_unconfirmed(step, model, worst)
            else:
                output = (usage.total_output_tokens or 0) + (usage.total_thought_tokens or 0)
                ledger.record(step, model, usage.total_input_tokens or 0, output)
            pcm = _audio_bytes(interaction)
            if interaction.status != "completed" or not pcm:
                problem = f"status {interaction.status}, {len(pcm)} bytes of audio"
            elif pcm[:4] == b"RIFF" or len(pcm) % 2:
                raise SpeechFailed(f"{label}: expected headerless 16-bit PCM")
            elif problem_found := duration_problem(pcm, turns):
                problem = problem_found
            else:
                return pcm
        log.warning("tts %s, attempt %d of %d: %s", label, attempt, MAX_ATTEMPTS, problem)
        if attempt < MAX_ATTEMPTS:
            (sleep or time.sleep)(10 * attempt)
    raise SpeechFailed(f"{label} failed {MAX_ATTEMPTS} times; last problem: {problem}")

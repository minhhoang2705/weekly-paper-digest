"""How many HTTP requests a paid podcast call sends, counted on a mock transport with the real SDK.

The cost ledger counts one attempt per call it makes, so the SDK must not repeat a call by itself.
"""
import time

import httpx
import pytest
from google import genai
from pydantic import BaseModel

from weekly_paper_digest import llm as llm_module
from weekly_paper_digest.podcast import speech as speech_module
from weekly_paper_digest.podcast.cost import CostLedger
from weekly_paper_digest.podcast.items import Slot
from weekly_paper_digest.podcast.script import fact_check
from weekly_paper_digest.podcast.speech import MAX_ATTEMPTS, SpeechFailed, synthesize

VOICES = {"host": "vi-vn-assistant-3", "expert": "vi-vn-tutor-5"}
TURNS = [{"speaker": "host", "text": "Xin chào."}, {"speaker": "expert", "text": "Chào bạn."}]
# Answers after which the model may already have produced, and billed, its output.
MAY_HAVE_BEEN_PAID = [408, 504, "timeout"]


class Reply(BaseModel):
    text: str


@pytest.fixture
def server(monkeypatch):
    """Every genai.Client built during the test talks to a handler that always gives one outcome."""
    seen: list[str] = []
    outcome: dict = {}
    real = genai.Client

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if outcome["value"] == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        status = outcome["value"]
        return httpx.Response(status, json={"error": {"code": status, "message": "x", "status": "X"}})

    def client(**kwargs):
        kwargs["http_options"].httpx_client = httpx.Client(transport=httpx.MockTransport(handler))
        return real(**kwargs)

    monkeypatch.setattr(llm_module.genai, "Client", client)
    monkeypatch.setattr(speech_module.genai, "Client", client)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")

    def answer(value):
        outcome["value"] = value
        return seen

    return answer


def ledger() -> CostLedger:
    return CostLedger(100.0)


@pytest.mark.parametrize("outcome", [503, 429, *MAY_HAVE_BEEN_PAID])
def test_a_podcast_text_call_is_one_request(server, outcome):
    seen = server(outcome)
    book = ledger()
    slot = Slot(key="item_01", role="deep", item_id="arxiv:1", kind="paper", title="T", summary={"tldr": "x"})
    with pytest.raises(Exception):
        fact_check(llm_module.LLM(retry=False), book, SimpleSettings(), [slot], [slot], {"item_01": TURNS})
    assert len(seen) == 1
    assert [call["usd"] > 0 for call in book.calls] == ([True] if outcome in MAY_HAVE_BEEN_PAID else [])


@pytest.mark.parametrize("outcome", [503, 429, *MAY_HAVE_BEEN_PAID])
def test_each_counted_tts_attempt_is_one_request(server, outcome):
    seen = server(outcome)
    book = ledger()
    client = speech_module.build_tts_client("not-a-real-key")
    with pytest.raises(SpeechFailed):
        synthesize(client, book, "gemini-3.8-flash-tts", VOICES, TURNS, "intro", sleep=lambda s: None)
    assert len(seen) == MAX_ATTEMPTS
    assert len(book.calls) == (MAX_ATTEMPTS if outcome in MAY_HAVE_BEEN_PAID else 0)


def test_the_digest_keeps_its_own_retries(server):
    seen = server(503)
    with pytest.raises(Exception):
        llm_module.LLM().structured("gemini-4-neon", "s", ["c"], Reply)
    assert len(seen) == 6


class SimpleSettings:
    models = {"check": "gemini-4-neon"}
    thinking_level = "medium"

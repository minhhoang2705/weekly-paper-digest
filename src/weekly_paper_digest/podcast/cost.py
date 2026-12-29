"""Gemini prices and the spending ledger of one run. Prices live here and nowhere else.

Source: https://ai.google.dev/gemini-api/docs/pricing (read 2026-12-29), paid tier, USD.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

# model -> [(valid from, USD per 1M input tokens, USD per 1M output tokens)], oldest first.
# Output includes thinking tokens. From 2027-01-12 a Gemini 4 cache write costs 1.25x the input
# rate; input is priced at that rate from then on, so the estimate errs on the high side.
PRICES: dict[str, list[tuple[date, float, float]]] = {
    "gemini-4-neon": [(date.min, 3.00, 15.00), (date(2027, 1, 12), 3.75, 15.00)],
    "gemini-3.8-flash": [(date.min, 0.75, 3.75), (date(2027, 1, 1), 1.50, 7.50)],
    "gemini-3.8-flash-tts": [(date.min, 0.50, 9.00), (date(2027, 1, 1), 1.00, 18.00)],
}


def may_be_billed(status: int | None) -> bool:
    """A call that failed without token counts: could the model have produced, and billed, its output?

    Yes without any answer (a timeout, a broken connection) and on the two timeout answers.
    """
    return status is None or status in (408, 504)


class BudgetExceeded(RuntimeError):
    """The next call could take the run past its ceiling, so it is not made."""


def price(model: str, day: date) -> tuple[float, float]:
    if model not in PRICES:
        raise ValueError(f"No price for {model!r}: add it to podcast/cost.py before using it")
    _, input_price, output_price = next(row for row in reversed(PRICES[model]) if row[0] <= day)
    return input_price, output_price


class CostLedger:
    """Every paid call with its tokens and estimated cost.

    With a `path` the calls are kept in that file, so repeated local runs share one ceiling.
    """

    def __init__(self, ceiling_usd: float, path: Path | None = None, today: date | None = None) -> None:
        self.ceiling_usd = ceiling_usd
        self.path = path
        self.today = today or datetime.now(timezone.utc).date()
        self.calls: list[dict] = json.loads(path.read_text()) if path and path.exists() else []

    @property
    def total(self) -> float:
        return sum(call["usd"] for call in self.calls)

    def _cost(self, model: str, input_tokens: int, output_tokens: int) -> float:
        input_price, output_price = price(model, self.today)
        return (input_tokens * input_price + output_tokens * output_price) / 1_000_000

    def reserve(self, step: str, model: str, input_tokens: int, max_output_tokens: int) -> float:
        """Call before paying: raises unless even the most expensive outcome fits under the ceiling."""
        worst = self._cost(model, input_tokens, max_output_tokens)
        if self.total + worst > self.ceiling_usd:
            raise BudgetExceeded(
                f"{step}: {self.total:.3f} USD spent and this call could cost {worst:.3f} USD, "
                f"over the ceiling of {self.ceiling_usd} USD"
            )
        return worst

    def record(self, step: str, model: str, input_tokens: int, output_tokens: int) -> dict:
        usd = self._cost(model, input_tokens, output_tokens)
        return self._add(step, model, input_tokens, output_tokens, usd)

    def record_unconfirmed(self, step: str, model: str, usd: float) -> dict:
        """A call that ended without token counts (a timeout) may still be billed: count its worst case."""
        return self._add(f"{step} (no usage returned, worst case)", model, 0, 0, usd)

    def _add(self, step: str, model: str, input_tokens: int, output_tokens: int, usd: float) -> dict:
        call = {"step": step, "model": model, "input_tokens": input_tokens,
                "output_tokens": output_tokens, "usd": round(usd, 6)}
        self.calls.append(call)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.calls, indent=2))
        return call

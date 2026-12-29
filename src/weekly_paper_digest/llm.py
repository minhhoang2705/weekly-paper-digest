from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


def _thinking_config(thinking_level: str | None) -> types.ThinkingConfig | None:
    if not thinking_level:
        return None
    key = thinking_level.strip().upper()
    try:
        level = types.ThinkingLevel[key]
    except KeyError as exc:
        valid = ", ".join(
            m.name.lower()
            for m in types.ThinkingLevel
            if m != types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED
        )
        raise ValueError(f"Unsupported thinking_level {thinking_level!r}; expected one of: {valid}") from exc
    if level == types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED:
        raise ValueError(f"Unsupported thinking_level {thinking_level!r}")
    return types.ThinkingConfig(thinking_level=level)


class LLM:
    def __init__(self, *, retry: bool = True, timeout_seconds: int = 300) -> None:
        """`retry=False` makes one request per call, for a caller that counts what each request costs."""
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set (paste it into .env).")
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=timeout_seconds * 1000,
                # None means the SDK sends the request once.
                retry_options=types.HttpRetryOptions(
                    attempts=6, initial_delay=5, max_delay=90,
                    http_status_codes=[408, 429, 500, 502, 503, 504],
                ) if retry else None,
            ),
        )

    def structured(
        self,
        model: str,
        system: str,
        contents: list,
        schema: type[T],
        *,
        thinking_level: str | None = None,
        max_output_tokens: int | None = None,
        on_usage: Callable[[types.GenerateContentResponseUsageMetadata | None], None] | None = None,
    ) -> T:
        """One structured reply. `on_usage` receives the token counts before the reply is parsed,
        so a caller can account for a reply it was billed for but cannot use."""
        config_kwargs: dict[str, Any] = {
            "system_instruction": system,
            "response_mime_type": "application/json",
            "response_schema": schema,
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        if max_output_tokens is not None:
            config_kwargs["max_output_tokens"] = max_output_tokens
        thinking_cfg = _thinking_config(thinking_level)
        if thinking_cfg is not None:
            config_kwargs["thinking_config"] = thinking_cfg
        resp = self.client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(**config_kwargs),
        )
        if on_usage is not None:
            on_usage(resp.usage_metadata)
        if isinstance(resp.parsed, schema):
            return resp.parsed
        if not resp.text:
            raise RuntimeError(f"{model} returned no content (finish: {_finish_reason(resp)})")
        return schema.model_validate_json(resp.text)


def _finish_reason(resp) -> str:
    try:
        return str(resp.candidates[0].finish_reason)
    except (AttributeError, IndexError, TypeError):
        return "unknown"


def pdf_part(data: bytes) -> types.Part:
    return types.Part.from_bytes(data=data, mime_type="application/pdf")

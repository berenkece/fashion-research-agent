"""Structured-output LLM access (D3: OpenAI SDK directly, no LangChain).

Agents depend on the `StructuredLLM` protocol so tests can swap in a fake.
"""

from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from src.config import openai_api_key

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """The LLM call failed or returned no usable structured output."""


class StructuredLLM(Protocol):
    def parse(
        self,
        *,
        model: str,
        instructions: str,
        user_input: str,
        schema: type[T],
        temperature: float | None,
    ) -> T: ...


class OpenAIStructuredLLM:
    """Parses responses straight into Pydantic models via `responses.parse`."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(api_key=openai_api_key())
        return self._client

    def parse(
        self,
        *,
        model: str,
        instructions: str,
        user_input: str,
        schema: type[T],
        temperature: float | None,
    ) -> T:
        from openai import OpenAIError

        kwargs: dict[str, Any] = {
            "model": model,
            "instructions": instructions,
            "input": user_input,
            "text_format": schema,
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        try:
            response = self._get_client().responses.parse(**kwargs)
        except OpenAIError as exc:
            raise LLMError(f"{type(exc).__name__}: {exc}") from exc
        parsed = response.output_parsed
        if parsed is None:
            raise LLMError("model returned no structured output (refusal or empty response)")
        return parsed

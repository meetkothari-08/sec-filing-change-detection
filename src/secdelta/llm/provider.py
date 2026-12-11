"""Provider-agnostic LLM wrapper: the rest of the code only sees `LLMProvider`.

`complete_json(system, user, schema)` returns the model's JSON text plus token usage.
Swapping vendors means adding one class here; the classifier, cache and tests don't change.

`AnthropicProvider` uses structured outputs (`output_config.format`), so the reply is
guaranteed to be valid JSON for the schema. Pydantic still validates it afterwards,
because the schema can't express everything (e.g. max summary length).
"""

import json
from dataclasses import dataclass
from typing import Protocol

from secdelta.config import LLMSettings


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    model: str


class LLMRefusalError(RuntimeError):
    """The model declined the request (stop_reason == 'refusal')."""


class LLMProvider(Protocol):
    model: str

    def complete_json(self, system: str, user: str, schema: dict) -> LLMResponse: ...


class AnthropicProvider:
    def __init__(self, settings: LLMSettings, api_key: str | None = None) -> None:
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - optional extra
            raise RuntimeError('LLM classification needs: pip install -e ".[llm]"') from exc
        # With api_key=None the SDK resolves credentials itself (ANTHROPIC_API_KEY or an
        # `ant auth login` profile).
        self._client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.model = settings.model
        self._settings = settings

    def complete_json(
        self, system: str, user: str, schema: dict
    ) -> LLMResponse:  # pragma: no cover
        response = self._client.beta.messages.create(
            model=self.model,
            max_tokens=self._settings.max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={
                "effort": self._settings.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            # If a safety classifier declines, the API retries on a fallback model
            # chosen by refusal category, inside the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            raise LLMRefusalError(f"model declined: {response.stop_details}")
        text = next(b.text for b in response.content if b.type == "text")
        return LLMResponse(
            text=text,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            model=response.model,
        )


class FakeProvider:
    """Deterministic provider for tests and offline runs: returns canned JSON."""

    def __init__(self, responses: list[dict] | None = None, model: str = "fake-model") -> None:
        self.model = model
        self.calls: list[tuple[str, str]] = []
        self._responses = list(responses or [])

    def complete_json(self, system: str, user: str, schema: dict) -> LLMResponse:
        self.calls.append((system, user))
        payload = self._responses.pop(0) if self._responses else _default_label(user)
        return LLMResponse(
            json.dumps(payload), input_tokens=100, output_tokens=50, model=self.model
        )


def _default_label(user: str) -> dict:
    data = json.loads(user)
    return {
        "change_type": data["change_type"],
        "category": "other",
        "summary": "Placeholder label from FakeProvider.",
        "materiality": "low",
        "evidence_old": None,
        "evidence_new": None,
    }

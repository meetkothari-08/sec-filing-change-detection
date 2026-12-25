"""Offline stand-in for the LLM provider, used by the classifier tests."""

import json

from secdelta.llm.provider import LLMResponse


class FakeProvider:
    """Deterministic stand-in for the LLM: returns canned JSON."""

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
        "summary": "Canned label.",
        "materiality": "low",
        "evidence_old": None,
        "evidence_new": None,
    }

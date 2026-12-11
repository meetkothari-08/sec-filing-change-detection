"""Label a changed risk unit with category, materiality, summary and evidence.

Reliability measures (see docs/decisions/0006):
- Only non-unchanged units are sent (the caller filters); most units never reach the LLM.
- Structured output + Pydantic validation; one retry on an invalid reply, then a
  recorded failure (never a guessed label).
- The alignment step owns `change_type`: if the model returns a different one, ours wins
  and a warning is logged.
- Evidence quotes are checked to be verbatim substrings of the source text. Mismatches
  are kept but flagged `evidence_verified = False`, so they can be filtered or measured.
- Responses are cached by prompt version + model + input.
"""

import json
import logging
import re
from dataclasses import dataclass

from pydantic import ValidationError

from secdelta.config import LLMSettings
from secdelta.llm.cache import LLMCache, cache_key
from secdelta.llm.prompts import load_prompt
from secdelta.llm.provider import LLMProvider
from secdelta.llm.schemas import CHANGE_LABEL_SCHEMA, ChangeLabel

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2
_WS = re.compile(r"\s+")


class ClassificationError(RuntimeError):
    """The model did not return a valid label after retrying."""


@dataclass(frozen=True)
class Classification:
    label: ChangeLabel
    evidence_verified: bool
    from_cache: bool
    input_tokens: int
    output_tokens: int
    model: str


class ChangeClassifier:
    def __init__(self, provider: LLMProvider, cache: LLMCache, settings: LLMSettings) -> None:
        self.provider = provider
        self.cache = cache
        self.settings = settings
        self.system_prompt = load_prompt(settings.prompt_version)

    def classify(
        self, change_type: str, prior_text: str | None, current_text: str | None
    ) -> Classification:
        user = json.dumps(
            {"change_type": change_type, "prior_text": prior_text, "current_text": current_text},
            ensure_ascii=False,
        )
        key = cache_key(self.settings.prompt_version, self.provider.model, user)

        cached = self.cache.get(key)
        if cached is not None:
            label = ChangeLabel.model_validate_json(cached.response_json)
            return self._finish(
                label,
                change_type,
                prior_text,
                current_text,
                True,
                cached.input_tokens or 0,
                cached.output_tokens or 0,
            )

        last_error: Exception | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            response = self.provider.complete_json(self.system_prompt, user, CHANGE_LABEL_SCHEMA)
            try:
                label = ChangeLabel.model_validate_json(response.text)
            except ValidationError as exc:
                last_error = exc
                logger.warning("invalid_llm_output attempt=%d error=%s", attempt, exc)
                continue
            self.cache.put(
                key,
                self.settings.prompt_version,
                self.provider.model,
                label.model_dump_json(),
                response.input_tokens,
                response.output_tokens,
            )
            return self._finish(
                label,
                change_type,
                prior_text,
                current_text,
                False,
                response.input_tokens,
                response.output_tokens,
            )
        raise ClassificationError(f"no valid label after {MAX_ATTEMPTS} attempts: {last_error}")

    def _finish(
        self,
        label: ChangeLabel,
        change_type: str,
        prior_text: str | None,
        current_text: str | None,
        from_cache: bool,
        input_tokens: int,
        output_tokens: int,
    ) -> Classification:
        if label.change_type != change_type:
            logger.warning(
                "llm_change_type_override llm=%s aligner=%s", label.change_type, change_type
            )
            label = label.model_copy(update={"change_type": change_type})
        verified = evidence_is_verbatim(label.evidence_old, prior_text) and evidence_is_verbatim(
            label.evidence_new, current_text
        )
        if not verified:
            logger.warning("evidence_not_verbatim summary=%r", label.summary[:80])
        return Classification(
            label, verified, from_cache, input_tokens, output_tokens, self.provider.model
        )


def evidence_is_verbatim(quote: str | None, source: str | None) -> bool:
    """A quote is valid if it is null, or appears in the source text.

    Whitespace is normalized on both sides first: the HTML-to-text step already collapsed
    runs of spaces, so a quote differing only in spacing is still the same text.
    Everything else (words, punctuation, numbers) must match exactly.
    """
    if quote is None:
        return True
    if not quote.strip() or source is None:
        return False
    return _WS.sub(" ", quote).strip() in _WS.sub(" ", source)


def estimate_cost_usd(input_tokens: int, output_tokens: int, settings: LLMSettings) -> float:
    """Cost from *measured* token counts and the configured prices."""
    return (
        input_tokens * settings.price_input_per_mtok
        + output_tokens * settings.price_output_per_mtok
    ) / 1_000_000

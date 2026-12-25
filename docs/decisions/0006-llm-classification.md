# 0006: Reliable, affordable LLM labels

**Status:** accepted

## Problem
Changed units need a category, a materiality rating and a one-line summary. LLMs can
return malformed output, invent quotes, or claim changes that aren't there, and labeling
every unit of every filing would be expensive.

## Choice
- **Filter first:** only `added`, `removed` and `modified` units are sent; the share
  filtered out is reported by the eval (`pct_filtered_before_llm`). A per-filing cap
  guards against a parsing failure sending a whole document.
- **Structured output** (`output_config.format` with a JSON schema), then Pydantic
  validation; one retry on an invalid reply, then a recorded failure, never a guess.
- **The aligner owns `change_type`.** The model is told to copy it; if it doesn't, ours wins.
- **Evidence check:** quotes must be substrings of the source text (whitespace-normalized
  only). Mismatches are stored with `evidence_verified = false` and flagged in the UI.
- **Cache** keyed by sha256(prompt version + model + input); a new prompt version is a new
  file (`classify_change_v2.md`), never an edit, so labels are reproducible.
- Provider-agnostic `LLMProvider` protocol; `AnthropicProvider` uses `claude-opus-5-5` at
  low effort with server-side refusal fallback. Without an API key the stage logs a
  warning and skips the labels, so the rest of the pipeline still runs; `FakeProvider` for tests.
- Cost is computed from measured token counts × configured prices.

## Result
- Tests cover validation retry, change-type override, evidence verification, cache hits
  (no second call) and the per-filing cap, all with `FakeProvider`.
- Real cost per filing and materiality agreement: **not measured yet** (needs live data
  and labels).

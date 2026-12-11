"""DuckDB-backed cache of validated LLM responses.

Key = sha256(prompt version + model + the exact user input). The same unit with the
same prompt and model is never sent twice, so re-running a day costs nothing, and a new
prompt version naturally gets fresh labels. Only responses that passed validation are
stored, so a bad reply can't be served from the cache forever.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

import duckdb


@dataclass(frozen=True)
class CachedResponse:
    response_json: str
    input_tokens: int | None
    output_tokens: int | None


def cache_key(prompt_version: str, model: str, user_input: str) -> str:
    raw = json.dumps({"p": prompt_version, "m": model, "u": user_input}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


class LLMCache:
    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self.con = con

    def get(self, key: str) -> CachedResponse | None:
        row = self.con.execute(
            "SELECT response_json, input_tokens, output_tokens FROM llm_cache WHERE cache_key = ?",
            [key],
        ).fetchone()
        return CachedResponse(*row) if row else None

    def put(
        self,
        key: str,
        prompt_version: str,
        model: str,
        response_json: str,
        input_tokens: int | None,
        output_tokens: int | None,
    ) -> None:
        self.con.execute(
            "INSERT OR REPLACE INTO llm_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                key,
                prompt_version,
                model,
                response_json,
                input_tokens,
                output_tokens,
                datetime.now(UTC),
            ],
        )

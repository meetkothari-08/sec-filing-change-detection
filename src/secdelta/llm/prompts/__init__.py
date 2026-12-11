"""Versioned prompts. A prompt file is never edited once used: copy it to a new version
(classify_change_v2.md), point `llm.prompt_version` at it, and the cache key changes so
old and new labels are never mixed."""

from pathlib import Path

PROMPT_DIR = Path(__file__).parent


def load_prompt(version: str) -> str:
    path = PROMPT_DIR / f"{version}.md"
    if not path.exists():
        raise FileNotFoundError(f"Unknown prompt version {version!r}: {path} not found")
    return path.read_text(encoding="utf-8")

"""8-K event rules (Engine C).

8-K item codes come straight from the submissions API (`items` field, e.g. "2.02,9.01"),
so no document parsing is needed: silver_events holds one row per filing and item, and
the dbt model fact_events joins it to these rules to get event type and severity.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

Severity = Literal["high", "elevated", "normal", "info"]


class EventRule(BaseModel):
    event_type: str
    severity: Severity
    description: str = ""


def load_event_rules(path: Path) -> dict[str, EventRule]:
    with path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return {str(code): EventRule.model_validate(rule) for code, rule in raw["items"].items()}

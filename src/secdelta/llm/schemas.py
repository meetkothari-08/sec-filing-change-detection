"""The structured output the classifier must return, as a Pydantic model and JSON schema."""

from typing import Literal

from pydantic import BaseModel, Field

Category = Literal[
    "cybersecurity",
    "ai_technology",
    "supply_chain",
    "regulatory",
    "litigation",
    "macro_rates",
    "geopolitical",
    "climate_esg",
    "liquidity_debt",
    "competition",
    "customer_concentration",
    "accounting_controls",
    "labor",
    "other",
]
CATEGORIES: tuple[str, ...] = Category.__args__  # type: ignore[attr-defined]
Materiality = Literal["high", "medium", "low"]


class ChangeLabel(BaseModel):
    change_type: Literal["added", "removed", "modified"]
    category: Category
    summary: str = Field(min_length=1, max_length=400)
    materiality: Materiality
    evidence_old: str | None = None
    evidence_new: str | None = None


# Written out by hand (rather than ChangeLabel.model_json_schema()) so the schema sent to
# the API is easy to read and meets structured-output rules: every field required, no
# extra fields.
CHANGE_LABEL_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "change_type": {"type": "string", "enum": ["added", "removed", "modified"]},
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "summary": {"type": "string"},
        "materiality": {"type": "string", "enum": ["high", "medium", "low"]},
        "evidence_old": {"type": ["string", "null"]},
        "evidence_new": {"type": ["string", "null"]},
    },
    "required": [
        "change_type",
        "category",
        "summary",
        "materiality",
        "evidence_old",
        "evidence_new",
    ],
    "additionalProperties": False,
}

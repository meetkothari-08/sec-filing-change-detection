"""Hand-labeled evaluation data: file format, loading, and sampling pairs to label.

One JSON object per line in `eval/labels/*.jsonl`, one line per filing pair + section:

    {"accession": "...", "prior_accession": "...", "section": "1A", "labeler": "MK",
     "units": [
        {"current_index": 0, "prior_index": 0, "change_type": "unchanged"},
        {"current_index": 4, "prior_index": null, "change_type": "added", "materiality": "high"},
        {"current_index": null, "prior_index": 7, "change_type": "removed"}
     ]}

Indexes refer to `silver_risk_units.unit_index` for the current / prior filing. Every
current unit gets a row; prior units appear only when removed. `materiality` is
optional (labeled on a subset).
"""

import json
import random
from pathlib import Path
from typing import Literal

import duckdb
from pydantic import BaseModel, model_validator

GoldType = Literal["unchanged", "modified", "added", "removed"]


class UnitLabel(BaseModel):
    current_index: int | None
    prior_index: int | None
    change_type: GoldType
    materiality: Literal["high", "medium", "low"] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "UnitLabel":
        if self.change_type == "added" and (
            self.current_index is None or self.prior_index is not None
        ):
            raise ValueError("added needs current_index and no prior_index")
        if self.change_type == "removed" and (
            self.prior_index is None or self.current_index is not None
        ):
            raise ValueError("removed needs prior_index and no current_index")
        if self.change_type in ("unchanged", "modified") and (
            self.current_index is None or self.prior_index is None
        ):
            raise ValueError(f"{self.change_type} needs both indexes")
        return self


class PairLabel(BaseModel):
    accession: str
    prior_accession: str
    section: str = "1A"
    labeler: str = ""
    units: list[UnitLabel]


def load_labels(folder: Path) -> list[PairLabel]:
    labels: list[PairLabel] = []
    for path in sorted(folder.glob("*.jsonl")):
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                try:
                    labels.append(PairLabel.model_validate_json(line))
                except ValueError as exc:
                    raise ValueError(f"{path.name}:{line_no}: {exc}") from exc
    return labels


def append_label(path: Path, label: PairLabel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(label.model_dump_json() + "\n")


def sample_pairs(
    con: duckdb.DuckDBPyConnection, n: int = 100, seed: int = 7, section: str = "1A"
) -> list[tuple[str, str, str, str]]:
    """Random pairs to label, balanced across sectors. Returns (accession, prior, ticker, sector).

    Sampling from pairs the aligner has scored keeps it unbiased toward any change type:
    we don't pick only pairs with many detected changes.
    """
    rows = con.execute(
        """
        SELECT s.accession, s.prior_accession, f.ticker, c.sector
        FROM silver_section_scores s
        JOIN filing_index f USING (accession)
        JOIN silver_companies c ON c.ticker = f.ticker
        WHERE s.section = ?
        ORDER BY s.accession
        """,
        [section],
    ).fetchall()
    by_sector: dict[str, list] = {}
    for row in rows:
        by_sector.setdefault(row[3], []).append(row)
    rng = random.Random(seed)
    for group in by_sector.values():
        rng.shuffle(group)
    picked = []
    while len(picked) < n and any(by_sector.values()):
        for sector in sorted(by_sector):
            if by_sector[sector] and len(picked) < n:
                picked.append(by_sector[sector].pop())
    return picked


def labels_to_jsonl(labels: list[PairLabel]) -> str:
    return "\n".join(json.dumps(label.model_dump()) for label in labels)

"""Silver -> change tables: align each 10-K with the company's previous 10-K, score
sections, and (optionally) label the changed units with the LLM.

Incremental: a filing pair is re-aligned only when its alignment version (embedder,
thresholds, parser) changed; a change is sent to the LLM only if it has no label yet, and the
LLM cache makes even that free when the same text was seen before.

Only sections with extraction status 'ok' are compared: comparing a badly extracted
section would produce changes that are really parsing noise.
"""

import hashlib
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from secdelta.config import AppSettings
from secdelta.detect.alignment import (
    UnitChange,
    align_units,
    alignment_version,
    apply_aliases,
)
from secdelta.detect.classifier import ChangeClassifier, ClassificationError, estimate_cost_usd
from secdelta.detect.embeddings import CachingEmbedder, Embedder
from secdelta.detect.scoring import score_section
from secdelta.llm.provider import LLMRefusalError
from secdelta.storage.silver import record_run, replace_rows
from secdelta.storage.warehouse import Warehouse

logger = logging.getLogger(__name__)

# LAG runs over every filing, including failed extractions: if last year's section failed,
# the pair is skipped rather than silently compared with the year before that.
PAIRS_SQL = """
WITH ordered AS (
    SELECT s.accession, s.section, s.status,
           LAG(s.accession) OVER w AS prior_accession,
           LAG(s.status) OVER w AS prior_status
    FROM silver_sections s
    JOIN filing_index f USING (accession)
    WHERE NOT f.is_amendment
    WINDOW w AS (PARTITION BY f.cik, s.section ORDER BY f.filing_date)
)
SELECT accession, prior_accession, section
FROM ordered
WHERE status = 'ok' AND prior_status = 'ok'
ORDER BY accession, section
"""


@dataclass
class DetectSummary:
    pairs_aligned: int = 0
    pairs_skipped: int = 0
    change_types: Counter = field(default_factory=Counter)
    units_total: int = 0
    units_sent_to_llm: int = 0
    llm_cache_hits: int = 0
    llm_failures: int = 0
    llm_skipped_cap: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class ChangeDetector:
    def __init__(
        self,
        warehouse: Warehouse,
        settings: AppSettings,
        embedder: Embedder,
        classifier: ChangeClassifier | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.con = warehouse.con
        self.settings = settings
        self.embedder = CachingEmbedder(embedder)
        self.classifier = classifier
        self.now = now
        # Re-parsing can change the units, so the parser version is part of the key.
        self.version = (
            f"{alignment_version(settings.alignment, embedder.name)}"
            f"-p{settings.parse.parser_version}"
        )
        self.summary = DetectSummary()

    def run(self) -> DetectSummary:
        started = self.now()
        for accession, prior_accession, section in self.con.execute(PAIRS_SQL).fetchall():
            self.align_pair(accession, prior_accession, section)
        if self.classifier is not None and self.settings.llm.enabled:
            self.label_changes()
        record_run(
            self.con,
            "detect",
            started,
            self.now(),
            self.summary.pairs_aligned,
            self.summary.__dict__,
        )
        return self.summary

    # ---- alignment -----------------------------------------------------------------

    def align_pair(self, accession: str, prior_accession: str, section: str) -> None:
        existing = self.con.execute(
            "SELECT alignment_version, prior_accession FROM silver_section_scores "
            "WHERE accession = ? AND section = ?",
            [accession, section],
        ).fetchone()
        if existing == (self.version, prior_accession):
            self.summary.pairs_skipped += 1
            return

        prior = self._unit_texts(prior_accession, section)
        current = self._unit_texts(accession, section)
        changes = align_units(prior, current, self.embedder, self.settings.alignment)
        aliases = self.settings.alignment.name_aliases
        score = score_section(
            [apply_aliases(t, aliases) for t in prior],
            [apply_aliases(t, aliases) for t in current],
            changes,
        )

        replace_rows(
            self.con,
            "silver_unit_changes",
            {"accession": accession, "section": section},
            [
                "accession",
                "prior_accession",
                "section",
                "change_id",
                "change_type",
                "current_index",
                "prior_index",
                "similarity",
                "fuzzy_ratio",
                "current_text",
                "prior_text",
                "alignment_version",
            ],
            [
                self._change_row(accession, prior_accession, section, c, prior, current)
                for c in changes
            ],
        )
        replace_rows(
            self.con,
            "silver_section_scores",
            {"accession": accession, "section": section},
            [
                "accession",
                "prior_accession",
                "section",
                "similarity",
                "pct_changed",
                "n_unchanged",
                "n_modified",
                "n_added",
                "n_removed",
                "alignment_version",
            ],
            [
                (
                    accession,
                    prior_accession,
                    section,
                    score.similarity,
                    score.pct_changed,
                    score.n_unchanged,
                    score.n_modified,
                    score.n_added,
                    score.n_removed,
                    self.version,
                )
            ],
        )
        self.summary.pairs_aligned += 1
        self.summary.units_total += len(changes)
        self.summary.change_types.update(c.change_type for c in changes)
        logger.info(
            "pair_aligned accession=%s prior=%s section=%s similarity=%.3f pct_changed=%.3f "
            "unchanged=%d modified=%d added=%d removed=%d",
            accession,
            prior_accession,
            section,
            score.similarity,
            score.pct_changed,
            score.n_unchanged,
            score.n_modified,
            score.n_added,
            score.n_removed,
        )

    def _unit_texts(self, accession: str, section: str) -> list[str]:
        rows = self.con.execute(
            "SELECT unit_text FROM silver_risk_units WHERE accession = ? AND section = ? "
            "ORDER BY unit_index",
            [accession, section],
        ).fetchall()
        return [r[0] for r in rows]

    def _change_row(self, accession, prior_accession, section, c: UnitChange, prior, current):
        return (
            accession,
            prior_accession,
            section,
            change_id(accession, section, c.current_index, c.prior_index),
            c.change_type,
            c.current_index,
            c.prior_index,
            c.similarity,
            c.fuzzy_ratio,
            current[c.current_index] if c.current_index is not None else None,
            prior[c.prior_index] if c.prior_index is not None else None,
            self.version,
        )

    # ---- LLM labels ----------------------------------------------------------------

    def label_changes(self) -> None:
        assert self.classifier is not None
        pending = self.con.execute(
            """
            SELECT c.change_id, c.accession, c.change_type, c.prior_text, c.current_text
            FROM silver_unit_changes c
            LEFT JOIN silver_change_labels l
              ON l.change_id = c.change_id AND l.prompt_version = ?
            WHERE c.change_type <> 'unchanged' AND l.change_id IS NULL
            ORDER BY c.accession, c.current_index NULLS LAST, c.prior_index
            """,
            [self.settings.llm.prompt_version],
        ).fetchall()

        per_filing: Counter = Counter()
        for cid, accession, change_type, prior_text, current_text in pending:
            if per_filing[accession] >= self.settings.llm.max_units_per_filing:
                self.summary.llm_skipped_cap += 1
                continue
            per_filing[accession] += 1
            try:
                result = self.classifier.classify(change_type, prior_text, current_text)
            except (ClassificationError, LLMRefusalError) as exc:
                logger.error("classification_failed change_id=%s error=%s", cid, exc)
                self.summary.llm_failures += 1
                continue

            label = result.label
            replace_rows(
                self.con,
                "silver_change_labels",
                {"change_id": cid},
                [
                    "change_id",
                    "accession",
                    "change_type",
                    "category",
                    "materiality",
                    "summary",
                    "evidence_old",
                    "evidence_new",
                    "evidence_verified",
                    "prompt_version",
                    "model",
                    "from_cache",
                    "input_tokens",
                    "output_tokens",
                    "labeled_at",
                ],
                [
                    (
                        cid,
                        accession,
                        label.change_type,
                        label.category,
                        label.materiality,
                        label.summary,
                        label.evidence_old,
                        label.evidence_new,
                        result.evidence_verified,
                        self.settings.llm.prompt_version,
                        result.model,
                        result.from_cache,
                        result.input_tokens,
                        result.output_tokens,
                        self.now(),
                    )
                ],
            )
            if result.from_cache:
                self.summary.llm_cache_hits += 1
            else:
                self.summary.units_sent_to_llm += 1
                self.summary.input_tokens += result.input_tokens
                self.summary.output_tokens += result.output_tokens
        self.summary.cost_usd = estimate_cost_usd(
            self.summary.input_tokens, self.summary.output_tokens, self.settings.llm
        )
        if self.summary.llm_skipped_cap:
            logger.warning("llm_cap_reached skipped=%d", self.summary.llm_skipped_cap)


def change_id(
    accession: str, section: str, current_index: int | None, prior_index: int | None
) -> str:
    raw = f"{accession}|{section}|{current_index}|{prior_index}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]

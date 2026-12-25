"""Bronze -> silver: parse downloaded filings, XBRL facts and 8-K events.

Incremental: a filing is (re)parsed only if it has no silver row for the current
`parser_version`. Bumping the version in config/settings.yaml re-parses everything,
which is how parser improvements get applied to old filings (bronze is never touched).
"""

import csv
import json
import logging
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from secdelta.config import AppSettings, ParseSettings
from secdelta.detect.events import load_event_rules
from secdelta.ingest.discovery import parse_filings_block
from secdelta.parse.html import html_to_blocks
from secdelta.parse.sections import SectionResult, extract_section
from secdelta.parse.units import RiskUnit, split_units
from secdelta.parse.xbrl import load_tag_map, normalize_company_facts
from secdelta.storage.bronze import BronzeStore, cik10
from secdelta.storage.silver import record_run, replace_rows
from secdelta.storage.warehouse import Warehouse

logger = logging.getLogger(__name__)

EVENT_FORMS = {"8-K", "8-K/A"}
TAG_MAP_PATH = Path("config/xbrl_tag_map.csv")


@dataclass
class ParseSummary:
    filings_parsed: int = 0
    filings_skipped: int = 0
    section_status: Counter = field(default_factory=Counter)
    xbrl_facts: int = 0
    events: int = 0
    failures: dict[str, str] = field(default_factory=dict)


def extract_filing(
    paths: list[str], sections: list[str], cfg: ParseSettings
) -> list[tuple[SectionResult, list[RiskUnit]]]:
    """Extract sections and units from a filing's documents: the 10-K, then Exhibit 13.

    The exhibit is only read for sections that the 10-K itself does not contain.
    """
    results: dict[str, SectionResult] = {}
    for n, path in enumerate(paths):
        missing = [s for s in sections if s not in results or results[s].status != "ok"]
        if not missing:
            break
        blocks = html_to_blocks(Path(path).read_bytes())
        for section in missing:
            result = extract_section(blocks, section, cfg.min_section_chars)
            if n > 0:
                result.method = f"exhibit13_{result.method}"
            if section not in results or result.status == "ok":
                results[section] = result
    return [
        (
            result,
            split_units(
                result.blocks,
                cfg.max_heading_chars,
                cfg.min_headings_for_unit_split,
                cfg.min_paragraph_chars,
            ),
        )
        for result in results.values()
    ]


class Parser:
    def __init__(
        self,
        warehouse: Warehouse,
        store: BronzeStore,
        settings: AppSettings,
        tag_map_path: Path = TAG_MAP_PATH,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.con = warehouse.con
        self.store = store
        self.settings = settings
        self.tag_map = load_tag_map(tag_map_path)
        self.now = now
        self.summary = ParseSummary()

    def run(self) -> ParseSummary:
        started = self.now()
        self.load_companies()
        self.parse_filings()
        self.parse_xbrl()
        self.parse_events()
        self._record_run(started)
        return self.summary

    # ---- companies -----------------------------------------------------------------

    def load_companies(self) -> None:
        ciks = dict(self.con.execute("SELECT DISTINCT ticker, cik FROM filing_index").fetchall())
        with self.settings.ingest.universe_file.open(newline="", encoding="utf-8") as f:
            rows = [
                (r["ticker"], ciks.get(r["ticker"]), r["name"], r["sector"], r.get("industry"))
                for r in csv.DictReader(f)
            ]
        replace_rows(
            self.con,
            "silver_companies",
            None,
            ["ticker", "cik", "name", "sector", "industry"],
            rows,
        )
        rules = load_event_rules(self.settings.events.rules_file)
        replace_rows(
            self.con,
            "ref_event_rules",
            None,
            ["item_code", "event_type", "severity", "description"],
            [(code, r.event_type, r.severity, r.description) for code, r in rules.items()],
        )

    # ---- 10-K text -----------------------------------------------------------------

    def parse_filings(self) -> None:
        version = self.settings.parse.parser_version
        filings = self.con.execute(
            """
            SELECT f.accession, m.path, x.path
            FROM filing_index f
            JOIN bronze_manifest m
              ON m.accession = f.accession AND m.kind = 'filing_doc' AND m.status = 'downloaded'
            LEFT JOIN bronze_manifest x
              ON x.accession = f.accession AND x.kind = 'exhibit13' AND x.status = 'downloaded'
            WHERE NOT f.is_amendment
            ORDER BY f.cik, f.filing_date
            """
        ).fetchall()
        done = {
            (a, s)
            for a, s in self.con.execute(
                "SELECT accession, section FROM silver_sections WHERE parser_version = ?",
                [version],
            ).fetchall()
        }
        jobs: dict[str, tuple[list[str], list[str]]] = {}
        for accession, path, exhibit in filings:
            todo = [s for s in self.settings.parse.sections if (accession, s) not in done]
            if not todo:
                self.summary.filings_skipped += 1
                continue
            jobs[accession] = ([p for p in (path, exhibit) if p], todo)

        # Parsing HTML is the slow, CPU-bound part, so it runs in worker processes. Only
        # this process writes to DuckDB.
        cfg = self.settings.parse
        if cfg.workers == 1 or len(jobs) <= 1:
            for accession, (paths, todo) in jobs.items():
                self._store(accession, partial(extract_filing, paths, todo, cfg))
            return
        with ProcessPoolExecutor(cfg.workers) as pool:
            futures = {
                pool.submit(extract_filing, paths, todo, cfg): accession
                for accession, (paths, todo) in jobs.items()
            }
            for future in as_completed(futures):
                self._store(futures[future], future.result)

    def _store(
        self, accession: str, get_result: Callable[[], list[tuple[SectionResult, list[RiskUnit]]]]
    ) -> None:
        try:
            for result, units in get_result():
                self._store_section(accession, result, units)
            self.summary.filings_parsed += 1
        except Exception as exc:
            logger.exception("parse_failed accession=%s", accession)
            self.summary.failures[accession] = f"{type(exc).__name__}: {exc}"

    def _store_section(self, accession: str, result: SectionResult, units: list[RiskUnit]) -> None:
        cfg = self.settings.parse
        section = result.section
        split_method = units[0].method if units else None
        replace_rows(
            self.con,
            "silver_sections",
            {"accession": accession, "section": section},
            [
                "accession",
                "section",
                "parser_version",
                "status",
                "method",
                "confidence",
                "n_chars",
                "n_units",
                "split_method",
                "section_text",
                "warnings",
                "parsed_at",
            ],
            [
                (
                    accession,
                    section,
                    cfg.parser_version,
                    result.status,
                    result.method,
                    result.confidence,
                    result.n_chars,
                    len(units),
                    split_method,
                    result.text,
                    json.dumps(result.warnings),
                    self.now(),
                )
            ],
        )
        replace_rows(
            self.con,
            "silver_risk_units",
            {"accession": accession, "section": section},
            [
                "accession",
                "section",
                "unit_index",
                "heading",
                "group_heading",
                "body",
                "unit_text",
                "text_hash",
                "n_chars",
                "split_method",
            ],
            [
                (
                    accession,
                    section,
                    u.index,
                    u.heading,
                    u.group,
                    u.body,
                    u.text,
                    u.text_hash,
                    len(u.text),
                    u.method,
                )
                for u in units
            ],
        )
        self.summary.section_status[result.status] += 1
        logger.info(
            "section_parsed accession=%s section=%s status=%s method=%s confidence=%.2f "
            "chars=%d units=%d split=%s",
            accession,
            section,
            result.status,
            result.method,
            result.confidence,
            result.n_chars,
            len(units),
            split_method,
        )

    # ---- XBRL ----------------------------------------------------------------------

    def parse_xbrl(self) -> None:
        for (cik,) in self.con.execute("SELECT DISTINCT cik FROM filing_index").fetchall():
            path = self.store.latest_companyfacts(cik)
            if path is None:
                logger.warning("no_companyfacts cik=%s", cik)
                continue
            try:
                facts = normalize_company_facts(_read_json(path), self.tag_map)
            except Exception as exc:
                logger.exception("xbrl_failed cik=%s", cik)
                self.summary.failures[f"xbrl:{cik}"] = f"{type(exc).__name__}: {exc}"
                continue
            replace_rows(
                self.con,
                "silver_xbrl_facts",
                {"cik": cik},
                [
                    "cik",
                    "metric",
                    "fiscal_year",
                    "period_start",
                    "period_end",
                    "value",
                    "unit",
                    "tag",
                    "accession",
                    "form",
                    "filed",
                    "n_candidates",
                    "restated",
                ],
                [
                    (
                        cik10(f.cik),
                        f.metric,
                        f.fiscal_year,
                        f.period_start,
                        f.period_end,
                        f.value,
                        f.unit,
                        f.tag,
                        f.accession,
                        f.form,
                        f.filed,
                        f.n_candidates,
                        f.restated,
                    )
                    for f in facts
                ],
            )
            self.summary.xbrl_facts += len(facts)

    # ---- 8-K events ----------------------------------------------------------------

    def parse_events(self) -> None:
        for (cik,) in self.con.execute("SELECT DISTINCT cik FROM filing_index").fetchall():
            folder = self.store.latest_submissions_dir(cik)
            if folder is None:
                continue
            rows = {}
            for page in sorted(folder.glob("*.json")):
                payload = _read_json(page)
                block = payload["filings"]["recent"] if "filings" in payload else payload
                for rec in parse_filings_block(block, int(cik)):
                    if rec.form in EVENT_FORMS:
                        for item in rec.items:
                            rows[(rec.accession, item)] = (
                                rec.accession,
                                cik,
                                rec.filing_date,
                                item,
                            )
            replace_rows(
                self.con,
                "silver_events",
                {"cik": cik},
                ["accession", "cik", "filing_date", "item_code"],
                list(rows.values()),
            )
            self.summary.events += len(rows)

    def _record_run(self, started: datetime) -> None:
        details = {
            "section_status": dict(self.summary.section_status),
            "filings_skipped": self.summary.filings_skipped,
            "failures": len(self.summary.failures),
        }
        record_run(self.con, "parse", started, self.now(), self.summary.filings_parsed, details)


def extraction_success_rate(con) -> tuple[int, int]:
    """(sections with status 'ok', all parsed sections). Measured, never estimated."""
    ok, total = con.execute(
        "SELECT COUNT(*) FILTER (WHERE status = 'ok'), COUNT(*) FROM silver_sections"
    ).fetchone()
    return int(ok), int(total)


def _read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)

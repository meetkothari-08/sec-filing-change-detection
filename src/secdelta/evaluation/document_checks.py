"""Check pipeline output against the filing documents themselves, without hand labels.

1. **Section boundaries.** Many 10-Ks link each table-of-contents entry to an anchor in the
   document. The text between the "Risk Factors" anchor and the next item's anchor is the
   company's own definition of the section. The parser never looks at these links.
2. **Printed financials.** Stored values come from the SEC's XBRL API, picked by tag. Here
   the printed tables are searched by row label ("Net income", "Total assets"), so a wrong
   tag, year or scale shows up as a mismatch.
"""

import re
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import lxml.html

BOUNDARY_OK = 0.95  # share of words that must agree in both directions
PRINT_TOLERANCE = 0.001

_ITEM_1A = re.compile(r"(item\s*1a\.?)?\s*(risk factors\.?)?", re.I)
_LATER_ITEM = re.compile(
    r"(item\s*(1b|1c|2|3|4|5|7)\.?\s*)?"
    r"(unresolved staff comments|cybersecurity|properties|legal proceedings|"
    r"mine safety disclosures|management.s discussion and analysis.*)?\.?",
    re.I,
)
_WORD = re.compile(r"[a-z]{2,}")
_YEAR = re.compile(r"\b20[0-3]\d\b")
_NUMBER = re.compile(r"\(?\d[\d,]*(?:\.\d+)?")

# Row labels per metric, best first. Two metrics are defined as the parent company's share,
# so "attributable to <company>" beats a plain label that includes minority interests.
ROW_LABELS = {
    "revenue": [
        r"total (net )?(revenues?|sales)(,? net of interest expense)?",
        r"(net )?(revenues?|sales)(,? net of interest expense)?",
    ],
    "gross_profit": [r"gross (profit|margin)"],
    "operating_income": [r"(total )?(operating income|income from operations)( \(loss\))?"],
    "net_income": [
        r"net (income|earnings)( \(loss\))? (attributable|applicable) to (?!.*(noncontrolling|"
        r"common)).*",
        r"net (income|earnings)( \(loss\))?",
    ],
    "total_assets": [r"total assets"],
    "total_liabilities": [r"total liabilities"],
    "stockholders_equity": [
        r"total (?!liabilities).+ (stock|share)(holders|owners)'? equity",
        r"total (stock|share)(holders|owners)'? equity",
    ],
    "operating_cash_flow": [r"(net )?cash .*operating activities|net cash from operations"],
    "rnd_expense": [r"research(,| and) development(,? and engineering)?"],
    "inventory": [r"(total )?inventor(y|ies)(, net)?"],
}
_LABELS = {m: [re.compile(p, re.I) for p in ps] for m, ps in ROW_LABELS.items()}


def _rows(*patterns: str) -> list[re.Pattern[str]]:
    return [re.compile(p, re.I) for p in patterns]


# (rows a table must contain to be that statement, metrics read from it)
STATEMENTS = [
    (
        _rows(r"^net (income|earnings|\(loss\))", r"diluted"),
        ["revenue", "gross_profit", "operating_income", "net_income", "rnd_expense"],
    ),
    (
        _rows(r"^total assets$", r"^total liabilities", r"^(retained|reinvested) earnings"),
        ["total_assets", "total_liabilities", "stockholders_equity", "inventory"],
    ),
    (
        _rows(r"operating activities", r"investing activities", r"financing activities"),
        ["operating_cash_flow"],
    ),
]


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'")).strip()


# ---- 1. section boundaries -------------------------------------------------------------


def linked_section_text(html: str, root) -> str | None:
    """Text between the linked Risk Factors anchor and the next linked item, if linked."""
    starts, ends = [], set()
    for a in root.iterfind(".//a[@href]"):
        href, label = a.get("href"), _clean(a.text_content())
        if not href.startswith("#") or len(href) < 2 or not label:
            continue
        if _ITEM_1A.fullmatch(label):
            starts.append(href[1:])
        elif _LATER_ITEM.fullmatch(label):
            ends.add(href[1:])
    if not starts or not ends:
        return None
    start = _anchor_position(html, starts[0])
    after = [p for e in ends if (p := _anchor_position(html, e)) and start and p > start]
    if start is None or not after:
        return None
    return lxml.html.fromstring(f"<div>{html[start : min(after)]}</div>").text_content()


def _anchor_position(html: str, anchor: str) -> int | None:
    m = re.search(rf'<[^<>]*\b(?:id|name)="{re.escape(anchor)}"', html)
    return m.start() if m else None


def word_overlap(extracted: str, reference: str) -> tuple[float, float]:
    """(precision, recall) of the extracted words against the reference words."""
    a, b = (Counter(_WORD.findall(t.lower())) for t in (extracted, reference))
    shared = sum((a & b).values())
    return shared / max(1, a.total()), shared / max(1, b.total())


# ---- 2. printed financials -------------------------------------------------------------


def printed_values(root, fiscal_year: int) -> dict[str, float]:
    """Read each metric from the first table that looks like the right primary statement.

    The primary statements come before the notes, so the first match skips look-alikes
    such as parent-company-only statements. Average-balance and segment tables lack the
    required rows (see STATEMENTS).
    """
    found: dict[str, float] = {}
    for table in root.iter("table"):
        rows = [
            cells
            for tr in table.iter("tr")
            if (cells := [t for td in tr if (t := _clean(td.text_content())) and t not in "$%)"])
        ]
        labels = [_label(r[0]) for r in rows]
        for required, metrics in STATEMENTS:
            if all(any(p.search(label) for label in labels) for p in required):
                values = _read_statement(rows, labels, metrics, fiscal_year)
                found = values | found
    return found


def _read_statement(
    rows: list[list[str]], labels: list[str], metrics: list[str], fiscal_year: int
) -> dict[str, float]:
    years: list[int] = []
    best: dict[str, tuple[int, float]] = {}
    for cells, label in zip(rows, labels, strict=True):
        if not years:
            years = [int(y) for c in cells for y in _YEAR.findall(c)]
            if years:
                continue
        if fiscal_year not in years:
            continue
        for metric in metrics:
            rank = next((k for k, p in enumerate(_LABELS[metric]) if p.fullmatch(label)), None)
            numbers = [n for c in cells[1:] if (n := _to_number(c)) is not None]
            column = years.index(fiscal_year)
            if rank is None or column >= len(numbers):
                continue
            if metric not in best or rank < best[metric][0]:
                best[metric] = (rank, numbers[column])
    return {m: value for m, (_, value) in best.items()}


def _label(text: str) -> str:
    return re.sub(r"\s*(\([a-z0-9]\)|:)$", "", text)


def _to_number(cell: str) -> float | None:
    text = cell.replace("$", "").replace("—", "").strip()
    if "%" in text or not _NUMBER.match(text):
        return None
    value = float(_NUMBER.match(text)[0].strip("(").replace(",", ""))
    if value < 100:  # note references and per-share amounts
        return None
    return -value if text.startswith("(") else value


def matches_print(stored: float, printed: float) -> bool:
    return any(
        abs(stored - printed * scale) <= PRINT_TOLERANCE * abs(stored) for scale in (1e6, 1e3, 1)
    )


# ---- run over all filings --------------------------------------------------------------


def _check_filing(job: tuple[str, str, list[str], int, str | None]) -> dict:
    ticker, accession, paths, fiscal_year, extracted = job
    result: dict = {"ticker": ticker, "accession": accession, "fiscal_year": fiscal_year}
    printed: dict[str, float] = {}
    for n, path in enumerate(paths):
        html = Path(path).read_bytes().decode("utf-8", "replace")
        root = lxml.html.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", html))
        if n == 0 and extracted:
            reference = linked_section_text(html, root)
            if reference:
                result["overlap"] = word_overlap(extracted, reference)
        printed = printed_values(root, fiscal_year) | printed
    result["printed"] = printed
    return result


def check_documents(con, workers: int = 4) -> dict | None:
    rows = con.execute(
        """
        SELECT f.ticker, f.cik, f.accession, m.path, x.path, YEAR(f.report_date),
               CASE WHEN s.status = 'ok' AND s.method NOT LIKE 'exhibit13%'
                    THEN s.section_text END
        FROM filing_index f
        JOIN bronze_manifest m
          ON m.accession = f.accession AND m.kind = 'filing_doc' AND m.status = 'downloaded'
        LEFT JOIN bronze_manifest x
          ON x.accession = f.accession AND x.kind = 'exhibit13' AND x.status = 'downloaded'
        LEFT JOIN silver_sections s ON s.accession = f.accession AND s.section = '1A'
        WHERE NOT f.is_amendment ORDER BY f.ticker, f.filing_date
        """
    ).fetchall()
    rows = [r for r in rows if Path(r[3]).exists()]
    if not rows:
        return None
    jobs = [(t, acc, [p for p in (doc, ex) if p], y, text) for t, _, acc, doc, ex, y, text in rows]
    with ProcessPoolExecutor(workers) as pool:
        checked = list(pool.map(_check_filing, jobs, chunksize=4))
    ciks = {r[0]: r[1] for r in rows}
    return {
        "boundaries": summarize_boundaries(checked, len(rows)),
        "printed_financials": summarize_printed(con, checked, ciks),
    }


def summarize_boundaries(checked: list[dict], n_filings: int) -> dict:
    scored = [c for c in checked if "overlap" in c]
    good = [c for c in scored if min(c["overlap"]) >= BOUNDARY_OK]
    return {
        "n_filings": n_filings,
        "n_with_links": len(scored),
        "n_ok": len(good),
        "rate": len(good) / len(scored) if scored else None,
        "mean_precision": sum(c["overlap"][0] for c in scored) / len(scored) if scored else None,
        "mean_recall": sum(c["overlap"][1] for c in scored) / len(scored) if scored else None,
        "misses": [
            {"ticker": c["ticker"], "fiscal_year": c["fiscal_year"], "overlap": c["overlap"]}
            for c in scored
            if c not in good
        ],
    }


def summarize_printed(con, checked: list[dict], ciks: dict[str, str]) -> dict:
    """Restated values are left out: a later filing changed them on purpose."""
    facts = {
        (cik, year, metric): (value, tag)
        for cik, year, metric, value, tag in con.execute(
            "SELECT cik, fiscal_year, metric, value, tag FROM silver_xbrl_facts WHERE NOT restated"
        ).fetchall()
    }
    by_metric: dict[str, list[int]] = {}
    misses = []
    for c in checked:
        for metric, printed in c["printed"].items():
            fact = facts.get((ciks[c["ticker"]], c["fiscal_year"], metric))
            if fact is None:
                continue
            ok = matches_print(fact[0], printed)
            counts = by_metric.setdefault(metric, [0, 0])
            counts[0] += int(ok)
            counts[1] += 1
            if not ok:
                misses.append(
                    {"ticker": c["ticker"], "fiscal_year": c["fiscal_year"], "metric": metric}
                    | {"stored": fact[0], "printed": printed, "tag": fact[1]}
                )
    total = sum(n for _, n in by_metric.values())
    matched = sum(ok for ok, _ in by_metric.values())
    return {
        "n_checks": total,
        "n_match": matched,
        "rate": matched / total if total else None,
        "by_metric": {m: {"match": ok, "n": n} for m, (ok, n) in sorted(by_metric.items())},
        "misses": misses,
    }

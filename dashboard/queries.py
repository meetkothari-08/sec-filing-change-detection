"""SQL behind each dashboard page, kept apart from Streamlit so it can be unit-tested.

All queries read the gold tables built by dbt (dim_*, fact_*), never silver directly.
"""

import duckdb
import pandas as pd

MATERIALITY_ORDER = (
    "CASE materiality WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 ELSE 3 END"
)


def has_labels(con: duckdb.DuckDBPyConnection) -> bool:
    """True once the LLM step has labeled at least one change."""
    return con.execute(
        "SELECT COUNT(*) > 0 FROM fact_text_change WHERE materiality IS NOT NULL"
    ).fetchone()[0]


def daily_feed(con: duckdb.DuckDBPyConnection, since) -> pd.DataFrame:
    """New filings ranked by how material their changes are."""
    return con.execute(
        """
        SELECT c.ticker, c.sector, f.filed_at, f.accession,
               s.pct_changed, s.similarity, s.n_added, s.n_modified, s.n_removed,
               COUNT(t.change_id) FILTER (WHERE t.materiality = 'high') AS n_high,
               COUNT(t.change_id) FILTER (WHERE t.materiality = 'medium') AS n_medium
        FROM fact_section_change s
        JOIN dim_filing f USING (accession)
        JOIN dim_company c ON c.cik = f.cik
        LEFT JOIN fact_text_change t ON t.accession = s.accession AND t.section = s.section
        WHERE f.filed_at >= ? AND s.section = '1A'
        GROUP BY ALL
        ORDER BY n_high DESC, n_medium DESC, pct_changed DESC
        """,
        [since],
    ).df()


def companies(con) -> pd.DataFrame:
    return con.execute("SELECT ticker, name, sector, cik FROM dim_company ORDER BY ticker").df()


def company_filings(con, cik: str) -> pd.DataFrame:
    return con.execute(
        """
        SELECT f.accession, f.filed_at, f.fiscal_year, s.pct_changed, s.similarity
        FROM dim_filing f
        LEFT JOIN fact_section_change s ON s.accession = f.accession AND s.section = '1A'
        WHERE f.cik = ? AND f.form_type = '10-K' ORDER BY f.filed_at DESC
        """,
        [cik],
    ).df()


def filing_changes(con, accession: str) -> pd.DataFrame:
    return con.execute(
        f"""
        SELECT change_type, category, materiality, summary, evidence_verified,
               similarity, prior_text, current_text
        FROM fact_text_change WHERE accession = ? AND section = '1A'
        ORDER BY {MATERIALITY_ORDER}, change_type
        """,
        [accession],
    ).df()


def financial_trend(con, cik: str, metric: str) -> pd.DataFrame:
    return con.execute(
        """
        SELECT fiscal_year, value, yoy_pct, anomaly_flag FROM fact_financials
        WHERE cik = ? AND metric = ? ORDER BY fiscal_year
        """,
        [cik, metric],
    ).df()


def available_metrics(con, cik: str) -> list[str]:
    return [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT metric FROM fact_financials WHERE cik = ? ORDER BY metric", [cik]
        ).fetchall()
    ]


def sector_category_trend(con, sector: str) -> pd.DataFrame:
    """Count of added or modified medium/high risks per category and fiscal year."""
    return con.execute(
        """
        SELECT f.fiscal_year, t.category, COUNT(*) AS n_changes
        FROM fact_text_change t
        JOIN dim_filing f USING (accession)
        JOIN dim_company c ON c.cik = f.cik
        WHERE c.sector = ? AND t.change_type IN ('added', 'modified')
          AND t.materiality IN ('high', 'medium')
        GROUP BY ALL ORDER BY f.fiscal_year, n_changes DESC
        """,
        [sector],
    ).df()


def rising_categories(trend: pd.DataFrame) -> pd.DataFrame:
    """Latest year vs the year before, per category, sorted by increase."""
    if trend.empty:
        return trend
    years = sorted(trend["fiscal_year"].unique())
    latest = years[-1]
    previous = years[-2] if len(years) > 1 else None
    pivot = trend.pivot_table(
        index="category", columns="fiscal_year", values="n_changes", aggfunc="sum", fill_value=0
    )
    out = pd.DataFrame({"category": pivot.index, "latest": pivot[latest].values})
    out["previous"] = pivot[previous].values if previous is not None else 0
    out["change"] = out["latest"] - out["previous"]
    out.attrs["years"] = (previous, latest)
    return out.sort_values(["change", "latest"], ascending=False).reset_index(drop=True)


def rewrite_leaderboard(con, fiscal_year: int | None = None) -> pd.DataFrame:
    """Companies with the largest Risk Factors rewrites ("Lazy Prices" ranking)."""
    where = "AND f.fiscal_year = ?" if fiscal_year else ""
    params = [fiscal_year] if fiscal_year else []
    return con.execute(
        f"""
        SELECT c.ticker, c.name, c.sector, f.fiscal_year, f.filed_at,
               s.pct_changed, s.similarity, s.n_added, s.n_removed, s.n_modified
        FROM fact_section_change s
        JOIN dim_filing f USING (accession)
        JOIN dim_company c ON c.cik = f.cik
        WHERE s.section = '1A' {where}
        ORDER BY s.pct_changed DESC
        """,
        params,
    ).df()


def fiscal_years(con) -> list[int]:
    return [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT f.fiscal_year FROM fact_section_change s "
            "JOIN dim_filing f USING (accession) "
            "ORDER BY 1 DESC"
        ).fetchall()
    ]

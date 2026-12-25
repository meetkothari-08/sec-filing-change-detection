"""Streamlit dashboard:  streamlit run dashboard/app.py

Four pages, all reading the gold tables (read-only connection):
  1. Daily feed    new filings ranked by materiality of their changes
  2. Company view  side-by-side risk-factor diff + financial trend
  3. Leaderboard   companies with the largest 10-K rewrites
  4. Sector view   risk categories rising year over year (only once LLM labels exist)
"""

import difflib
import html
import sys
from datetime import date, timedelta
from pathlib import Path

import altair as alt
import duckdb
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).parent))
import queries as q  # noqa: E402

from secdelta.config import load_settings  # noqa: E402

# Categorical slots 1-2 of the validated reference palette (fixed order: tech, banks).
SECTOR_COLORS = {"tech": "#257de0", "banks": "#f47230"}
SINGLE_SERIES = "#257de0"
COMPACT_NUMBER = "replace(format(datum.value, '~s'), 'G', 'B')"  # 400G -> 400B
CHANGE_LABELS = {"added": "Added", "removed": "Removed", "modified": "Modified"}

st.set_page_config(page_title="SEC filing changes", layout="wide")


def connection() -> duckdb.DuckDBPyConnection:
    """Open the warehouse for one page load. DuckDB allows a single writer, so keeping this
    open between page loads would block the pipeline."""
    path = load_settings().paths.warehouse
    if not Path(path).exists():
        st.error(f"Warehouse {path} not found. Run the pipeline first (secdelta run-daily).")
        st.stop()
    try:
        return duckdb.connect(str(path), read_only=True)
    except duckdb.IOException:
        st.info("The pipeline is updating the warehouse. Reload this page in a minute.")
        st.stop()


con = connection()


def _text(value) -> str:
    """pandas turns SQL NULL into NaN (a float), so `value or ""` is not enough."""
    return "" if pd.isna(value) else str(value)


def _risk_title(change) -> str:
    """First line of the risk factor (its heading), for changes the LLM has not labeled."""
    title = (_text(change["current_text"]) or _text(change["prior_text"])).split("\n")[0]
    title = title if len(title) <= 140 else title[:140].rstrip() + "…"
    return title.replace("$", r"\$")  # Streamlit reads $...$ as LaTeX


def word_diff_html(old: str, new: str) -> tuple[str, str]:
    """Highlight removed words in the old text and inserted words in the new text."""
    a, b = old.split(), new.split()
    left, right = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        old_part = html.escape(" ".join(a[i1:i2]))
        new_part = html.escape(" ".join(b[j1:j2]))
        if op == "equal":
            left.append(old_part)
            right.append(new_part)
        else:
            if old_part:
                left.append(f"<del style='background:#fde2e2'>{old_part}</del>")
            if new_part:
                right.append(
                    f"<ins style='background:#dff3e4;text-decoration:none'>{new_part}</ins>"
                )
    return " ".join(left), " ".join(right)


def page_feed() -> None:
    st.title("Daily feed")
    days = st.select_slider(
        "Filed in the last",
        options=[7, 30, 90, 365, 730],
        value=365,
        format_func=lambda d: f"{d} days",
    )
    feed = q.daily_feed(con, date.today() - timedelta(days=days))
    if feed.empty:
        st.info("No compared 10-K filings in this window.")
        return
    if q.has_labels(con):
        hidden = ["accession"]
        st.caption(
            "Ranked by number of high, then medium materiality changes, then share of "
            "Risk Factors text that changed."
        )
    else:
        hidden = ["accession", "n_high", "n_medium"]
        st.caption("Ranked by share of Risk Factors text that changed.")
    st.dataframe(
        feed.drop(columns=hidden),
        hide_index=True,
        width="stretch",
        column_config={
            "pct_changed": st.column_config.ProgressColumn(
                "Text changed", format="percent", min_value=0, max_value=1
            ),
            "similarity": st.column_config.NumberColumn("Similarity", format="%.3f"),
            "n_high": "High",
            "n_medium": "Medium",
            "n_added": "Added",
            "n_modified": "Modified",
            "n_removed": "Removed",
            "filed_at": st.column_config.DateColumn("Filed"),
        },
    )


def page_company() -> None:
    st.title("Company view")
    comps = q.companies(con)
    if comps.empty:
        st.info("No companies in the warehouse yet.")
        return
    ticker = st.selectbox(
        "Company",
        comps["ticker"],
        format_func=lambda t: f"{t} · " + comps.set_index("ticker").loc[t, "name"],
    )
    cik = comps.set_index("ticker").loc[ticker, "cik"]
    filings = q.company_filings(con, cik)
    compared = filings.dropna(subset=["pct_changed"])

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Risk factor changes")
        if compared.empty:
            st.info("No filing pair compared yet for this company.")
        else:
            accession = st.selectbox(
                "10-K",
                compared["accession"],
                format_func=lambda a: (
                    f"FY{compared.set_index('accession').loc[a, 'fiscal_year']} "
                    f"(filed {compared.set_index('accession').loc[a, 'filed_at']:%Y-%m-%d})"
                ),
            )
            row = compared.set_index("accession").loc[accession]
            st.metric(
                "Risk Factors text changed",
                f"{row['pct_changed']:.0%}",
                help="Estimated share of the text that is new or rewritten.",
            )
            changes = q.filing_changes(con, accession)
            types = st.multiselect(
                "Show",
                list(CHANGE_LABELS),
                default=list(CHANGE_LABELS),
                format_func=CHANGE_LABELS.get,
            )
            for _, ch in changes[changes["change_type"].isin(types)].iterrows():
                parts = (
                    CHANGE_LABELS[ch["change_type"]],
                    _text(ch["category"]),
                    _text(ch["materiality"]),
                )
                label = " · ".join(p for p in parts if p)
                with st.expander(f"{label} — {_text(ch['summary']) or _risk_title(ch)}"):
                    if pd.notna(ch["evidence_verified"]) and not ch["evidence_verified"]:
                        st.warning("Evidence quote could not be found verbatim in the filing.")
                    old, new = word_diff_html(_text(ch["prior_text"]), _text(ch["current_text"]))
                    c1, c2 = st.columns(2)
                    c1.markdown("**Prior filing**")
                    c1.html(old or "<em>(none)</em>")
                    c2.markdown("**Current filing**")
                    c2.html(new or "<em>(none)</em>")
    with right:
        st.subheader("Financial trend")
        metrics = q.available_metrics(con, cik)
        if not metrics:
            st.info("No XBRL facts for this company.")
            return
        metric = st.selectbox(
            "Metric", metrics, index=metrics.index("revenue") if "revenue" in metrics else 0
        )
        trend = q.financial_trend(con, cik, metric)
        base = alt.Chart(trend).encode(x=alt.X("fiscal_year:O", title="Fiscal year"))
        line = base.mark_line(color=SINGLE_SERIES, strokeWidth=2).encode(
            y=alt.Y("value:Q", title=None, axis=alt.Axis(labelExpr=COMPACT_NUMBER))
        )
        points = base.mark_point(filled=True, size=80, strokeWidth=2, stroke="white").encode(
            y="value:Q",
            color=alt.condition(
                "datum.anomaly_flag", alt.value("#ec4647"), alt.value(SINGLE_SERIES)
            ),
            shape=alt.condition(
                "datum.anomaly_flag", alt.value("triangle-up"), alt.value("circle")
            ),
            tooltip=[
                alt.Tooltip("fiscal_year:O", title="Year"),
                alt.Tooltip("value:Q", format=",.3~s"),
                alt.Tooltip("yoy_pct:Q", title="YoY", format="+.1%"),
                alt.Tooltip("anomaly_flag:N", title="Anomaly"),
            ],
        )
        st.altair_chart(
            (line + points).properties(height=320, title=f"{ticker} {metric}"),
            width="stretch",
        )
        st.caption(
            "Red triangles: YoY change more than the configured z-score from the "
            "company's own history or its sector peers."
        )
        st.dataframe(trend, hide_index=True, width="stretch")


def page_sector() -> None:
    st.title("Sector view")
    sector = st.radio("Sector", list(SECTOR_COLORS), horizontal=True)
    trend = q.sector_category_trend(con, sector)
    if trend.empty:
        st.info(
            "No labeled medium/high changes for this sector yet (the LLM step labels categories)."
        )
        return
    rising = q.rising_categories(trend)
    previous, latest = rising.attrs["years"]
    st.subheader(
        f"Added or modified material risks by category, FY{latest}"
        + (f" vs FY{previous}" if previous else "")
    )
    chart = (
        alt.Chart(rising)
        .mark_bar(color=SECTOR_COLORS[sector], cornerRadiusEnd=4)
        .encode(
            x=alt.X("latest:Q", title=f"Changes in FY{latest}"),
            y=alt.Y("category:N", sort="-x", title=None),
            tooltip=[
                "category",
                alt.Tooltip("latest:Q", title=f"FY{latest}"),
                alt.Tooltip("previous:Q", title=f"FY{previous}"),
                alt.Tooltip("change:Q", format="+d"),
            ],
        )
        .properties(height=alt.Step(32))
    )
    st.altair_chart(chart, width="stretch")
    st.dataframe(
        rising,
        hide_index=True,
        width="stretch",
        column_config={
            "latest": f"FY{latest}",
            "previous": f"FY{previous}",
            "change": st.column_config.NumberColumn("Change", format="%+d"),
        },
    )


def page_leaderboard() -> None:
    st.title("Largest 10-K rewrites")
    years = q.fiscal_years(con)
    if not years:
        st.info("No compared filings yet.")
        return
    # Early in the year only a few companies have filed: open on the fullest year instead.
    fullest = max(years, key=lambda y: (len(q.rewrite_leaderboard(con, y)), y))
    year = st.selectbox("Fiscal year", years, index=years.index(fullest))
    board = q.rewrite_leaderboard(con, year)
    top = board.head(15)
    chart = (
        alt.Chart(top)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            x=alt.X(
                "pct_changed:Q",
                title="Share of Risk Factors text changed",
                axis=alt.Axis(format="%"),
            ),
            y=alt.Y("ticker:N", sort="-x", title=None),
            color=alt.Color(
                "sector:N",
                scale=alt.Scale(domain=list(SECTOR_COLORS), range=list(SECTOR_COLORS.values())),
                legend=alt.Legend(title="Sector", orient="top"),
            ),
            tooltip=[
                "ticker",
                "name",
                alt.Tooltip("pct_changed:Q", format=".1%"),
                alt.Tooltip("similarity:Q", format=".3f"),
                "n_added",
                "n_removed",
                "n_modified",
            ],
        )
        .properties(
            height=alt.Step(32),
            title=f"Risk Factors text changed by company, FY{year}",
        )
    )
    st.altair_chart(chart, width="stretch")
    st.caption(
        "Lazy Prices (Cohen, Malloy & Nguyen, 2020) found that firms which change "
        "their 10-K language a lot tend to underperform afterwards."
    )
    st.dataframe(
        board,
        hide_index=True,
        width="stretch",
        column_config={
            "filed_at": st.column_config.DateColumn("Filed"),
            "pct_changed": st.column_config.NumberColumn("Text changed", format="percent"),
            "similarity": st.column_config.NumberColumn("Similarity", format="%.3f"),
        },
    )


pages = [
    st.Page(page_feed, title="Daily feed", url_path="feed", default=True),
    st.Page(page_company, title="Company view", url_path="company"),
    st.Page(page_leaderboard, title="Leaderboard", url_path="leaderboard"),
]
try:
    if q.has_labels(con):
        pages.append(st.Page(page_sector, title="Sector view", url_path="sector"))
    st.navigation(pages).run()
finally:
    con.close()

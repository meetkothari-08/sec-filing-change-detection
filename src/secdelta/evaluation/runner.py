"""Compute every evaluation metric from measured data and write eval/results/.

Rule: a metric is either computed from real inputs or reported as
{"status": "not_measured", "reason": ...}. Nothing is estimated or filled in.

Sections of the report:
  extraction   section extraction success rate (silver_sections)
  alignment    change-type accuracy, per-class P/R/F1, pairing accuracy (needs labels)
  sweep        threshold grid search on the labeled set (ablation)
  materiality  LLM vs labels, and a no-LLM heuristic baseline (ablation)
  financials   XBRL values vs hand-entered spot checks (needs eval/labels/financial_spot_checks.csv)
  cost         LLM tokens and $ per filing, share of units filtered before the LLM
  benchmark    change detection on known edits to real risk factors (no labels needed)
  documents    section boundaries and printed financials checked against the filings
  throughput   filings/hour per stage (largest run), filing-to-alert latency
"""

import csv
import json
import statistics
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from secdelta.config import AlignmentSettings, AppSettings
from secdelta.detect.alignment import align_units
from secdelta.detect.classifier import estimate_cost_usd
from secdelta.detect.embeddings import CachingEmbedder, Embedder, HashingEmbedder
from secdelta.evaluation.benchmark import run_benchmark
from secdelta.evaluation.document_checks import check_documents
from secdelta.evaluation.labels import PairLabel, load_labels
from secdelta.evaluation.metrics import accuracy, cohen_kappa, confusion, macro_f1, per_class_prf

CHANGE_TYPES = ["unchanged", "modified", "added", "removed"]
MATERIALITY = ["high", "medium", "low"]
SWEEP_MODIFIED = [0.60, 0.65, 0.70, 0.75, 0.80, 0.85]
SWEEP_UNCHANGED = [0.93, 0.95, 0.97, 0.98, 0.99]
SPOT_CHECK_TOLERANCE = 0.005  # 0.5%


def not_measured(reason: str) -> dict:
    return {"status": "not_measured", "reason": reason}


def run_evaluation(
    con: duckdb.DuckDBPyConnection,
    settings: AppSettings,
    embedder: Embedder,
    labels_dir: Path,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    labels = load_labels(labels_dir) if labels_dir.exists() else []
    cached = CachingEmbedder(embedder)
    return {
        "generated_at": now().isoformat(timespec="seconds"),
        "config": {
            "embedder": embedder.name,
            "alignment": settings.alignment.model_dump(),
            "prompt_version": settings.llm.prompt_version,
            "llm_model": settings.llm.model,
            "n_labeled_pairs": len(labels),
            "n_labeled_units": sum(len(p.units) for p in labels),
        },
        "extraction": extraction_metrics(con),
        "alignment": alignment_metrics(con, labels, cached, settings.alignment),
        "sweep": threshold_sweep(con, labels, cached, settings.alignment),
        "materiality": materiality_metrics(con, labels, settings.llm.prompt_version),
        "financials": financial_spot_checks(con, labels_dir / "financial_spot_checks.csv"),
        "benchmark": run_benchmark(con, cached, HashingEmbedder(), settings.alignment)
        or not_measured("needs parsed filings from at least two companies per sector"),
        "documents": check_documents(con, settings.parse.workers)
        or not_measured("no downloaded filings"),
        "cost": cost_metrics(con, settings),
        "throughput": throughput_metrics(con),
    }


# ---- extraction ------------------------------------------------------------------------


def extraction_metrics(con) -> dict:
    total = con.execute("SELECT COUNT(*) FROM silver_sections").fetchone()[0]
    if total == 0:
        return not_measured("no parsed sections yet (run ingest + parse)")
    by_status = dict(
        con.execute("SELECT status, COUNT(*) FROM silver_sections GROUP BY 1").fetchall()
    )
    by_method = dict(
        con.execute(
            "SELECT method, COUNT(*) FROM silver_sections WHERE status = 'ok' GROUP BY 1"
        ).fetchall()
    )
    by_sector = {
        sector: {"ok": ok, "total": n, "rate": ok / n}
        for sector, ok, n in con.execute(
            """
            SELECT c.sector, COUNT(*) FILTER (WHERE s.status = 'ok'), COUNT(*)
            FROM silver_sections s JOIN filing_index f USING (accession)
            JOIN silver_companies c ON c.ticker = f.ticker GROUP BY 1 ORDER BY 1
            """
        ).fetchall()
    }
    split = dict(
        con.execute(
            "SELECT split_method, COUNT(*) FROM silver_sections WHERE status = 'ok' GROUP BY 1"
        ).fetchall()
    )
    return {
        "sections_total": total,
        "success_rate": by_status.get("ok", 0) / total,
        "by_status": by_status,
        "ok_by_method": by_method,
        "by_sector": by_sector,
        "unit_split_method": {str(k): v for k, v in split.items()},
    }


# ---- alignment -------------------------------------------------------------------------


def _units(con, accession: str, section: str) -> list[str]:
    return [
        r[0]
        for r in con.execute(
            "SELECT unit_text FROM silver_risk_units WHERE accession = ? AND section = ? "
            "ORDER BY unit_index",
            [accession, section],
        ).fetchall()
    ]


def _predict(con, label: PairLabel, embedder, cfg: AlignmentSettings):
    prior = _units(con, label.prior_accession, label.section)
    current = _units(con, label.accession, label.section)
    if not prior or not current:
        return None
    changes = align_units(prior, current, embedder, cfg)
    by_current = {c.current_index: c for c in changes if c.current_index is not None}
    removed = {c.prior_index for c in changes if c.change_type == "removed"}
    return by_current, removed


def _gold_vs_pred(con, labels: list[PairLabel], embedder, cfg) -> tuple[list, list, int, int, int]:
    gold, pred = [], []
    pair_ok = pair_total = skipped = 0
    for label in labels:
        prediction = _predict(con, label, embedder, cfg)
        if prediction is None:
            skipped += 1
            continue
        by_current, removed = prediction
        for unit in label.units:
            gold.append(unit.change_type)
            if unit.change_type == "removed":
                pred.append("removed" if unit.prior_index in removed else "matched")
                continue
            p = by_current.get(unit.current_index)
            pred.append(p.change_type if p else "missing")
            if unit.change_type in ("unchanged", "modified") and p and p.prior_index is not None:
                pair_total += 1
                pair_ok += int(p.prior_index == unit.prior_index)
    return gold, pred, pair_ok, pair_total, skipped


def alignment_metrics(con, labels, embedder, cfg: AlignmentSettings) -> dict:
    if not labels:
        return not_measured("no labeled pairs in eval/labels/ (use the labeling app)")
    gold, pred, pair_ok, pair_total, skipped = _gold_vs_pred(con, labels, embedder, cfg)
    if not gold:
        return not_measured("labeled pairs have no matching units in silver_risk_units")
    prf = per_class_prf(gold, pred, CHANGE_TYPES)
    return {
        "n_units": len(gold),
        "pairs_skipped_missing_units": skipped,
        "accuracy": accuracy(gold, pred),
        "macro_f1": macro_f1(prf),
        "per_class": prf,
        "confusion": confusion(gold, pred, CHANGE_TYPES + ["matched", "missing"]),
        "pairing_accuracy": pair_ok / pair_total if pair_total else None,
    }


def threshold_sweep(con, labels, embedder, base: AlignmentSettings) -> dict:
    if not labels:
        return not_measured("no labeled pairs")
    rows = []
    for modified in SWEEP_MODIFIED:
        for unchanged in SWEEP_UNCHANGED:
            if modified >= unchanged:
                continue
            cfg = base.model_copy(
                update={"modified_threshold": modified, "unchanged_threshold": unchanged}
            )
            gold, pred, *_ = _gold_vs_pred(con, labels, embedder, cfg)
            prf = per_class_prf(gold, pred, CHANGE_TYPES)
            rows.append(
                {
                    "modified_threshold": modified,
                    "unchanged_threshold": unchanged,
                    "accuracy": accuracy(gold, pred),
                    "macro_f1": macro_f1(prf),
                }
            )
    scored = [r for r in rows if r["macro_f1"] is not None]
    best = max(scored, key=lambda r: r["macro_f1"]) if scored else None
    return {
        "grid": rows,
        "best": best,
        "note": "Tuned on the same labeled set: report as in-sample, or split labels first.",
    }


# ---- materiality -----------------------------------------------------------------------


def heuristic_materiality(change_type: str, similarity: float | None) -> str:
    """No-LLM baseline for the ablation: new or deleted risks matter more than edits."""
    if change_type in ("added", "removed"):
        return "medium"
    return "medium" if similarity is not None and similarity < 0.85 else "low"


def materiality_metrics(con, labels: list[PairLabel], prompt_version: str) -> dict:
    gold_rows = [
        (p.accession, p.section, u)
        for p in labels
        for u in p.units
        if u.materiality and u.change_type != "unchanged"
    ]
    if not gold_rows:
        return not_measured("no units with materiality labels")
    gold, llm, heur = [], [], []
    for accession, section, unit in gold_rows:
        key_col, key_val = (
            ("prior_index", unit.prior_index)
            if unit.change_type == "removed"
            else ("current_index", unit.current_index)
        )
        row = con.execute(
            f"""
            SELECT c.change_type, c.similarity, l.materiality
            FROM silver_unit_changes c
            LEFT JOIN silver_change_labels l ON l.change_id = c.change_id AND l.prompt_version = ?
            WHERE c.accession = ? AND c.section = ? AND c.{key_col} = ?
            """,
            [prompt_version, accession, section, key_val],
        ).fetchone()
        if row is None:
            continue
        change_type, similarity, llm_label = row
        gold.append(unit.materiality)
        heur.append(heuristic_materiality(change_type, similarity))
        llm.append(llm_label or "unlabeled")
    if not gold:
        return not_measured("materiality-labeled units not found in silver_unit_changes")
    labeled = [(g, p) for g, p in zip(gold, llm, strict=True) if p != "unlabeled"]
    llm_result = (
        {
            "n": len(labeled),
            "accuracy": accuracy([g for g, _ in labeled], [p for _, p in labeled]),
            "cohen_kappa": cohen_kappa([g for g, _ in labeled], [p for _, p in labeled]),
            "per_class": per_class_prf(
                [g for g, _ in labeled], [p for _, p in labeled], MATERIALITY
            ),
        }
        if labeled
        else not_measured("no LLM labels for these units (LLM disabled or not run)")
    )
    return {
        "embeddings_plus_llm": llm_result,
        "embeddings_only_heuristic": {
            "n": len(gold),
            "accuracy": accuracy(gold, heur),
            "cohen_kappa": cohen_kappa(gold, heur),
            "per_class": per_class_prf(gold, heur, MATERIALITY),
        },
    }


# ---- financials ------------------------------------------------------------------------


def financial_spot_checks(con, path: Path) -> dict:
    """CSV columns: ticker, fiscal_year, metric, reported_value, source (page/table you read)."""
    if not path.exists():
        return not_measured(f"{path.name} not found (hand-copy values from filed statements)")
    with path.open(newline="", encoding="utf-8") as f:
        checks = list(csv.DictReader(f))
    results, matched = [], 0
    for check in checks:
        row = con.execute(
            """
            SELECT x.value FROM silver_xbrl_facts x
            JOIN silver_companies c ON c.cik = x.cik
            WHERE c.ticker = ? AND x.fiscal_year = ? AND x.metric = ?
            """,
            [check["ticker"], int(check["fiscal_year"]), check["metric"]],
        ).fetchone()
        expected = float(check["reported_value"])
        ok = row is not None and abs(row[0] - expected) <= SPOT_CHECK_TOLERANCE * abs(expected)
        matched += int(ok)
        results.append({**check, "extracted_value": row[0] if row else None, "match": ok})
    return {
        "n_checks": len(checks),
        "accuracy": matched / len(checks) if checks else None,
        "tolerance": SPOT_CHECK_TOLERANCE,
        "checks": results,
    }


# ---- cost & throughput -----------------------------------------------------------------


def cost_metrics(con, settings: AppSettings) -> dict:
    total_units, unchanged = con.execute(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE change_type = 'unchanged') "
        "FROM silver_unit_changes"
    ).fetchone()
    if total_units == 0:
        return not_measured("no aligned filing pairs yet")
    result: dict[str, Any] = {
        "units_total": total_units,
        "units_unchanged": unchanged,
        "pct_filtered_before_llm": unchanged / total_units,
    }
    tokens = con.execute(
        """
        SELECT COUNT(*), COUNT(DISTINCT accession),
               SUM(input_tokens) FILTER (WHERE NOT from_cache),
               SUM(output_tokens) FILTER (WHERE NOT from_cache)
        FROM silver_change_labels WHERE prompt_version = ?
        """,
        [settings.llm.prompt_version],
    ).fetchone()
    n_labels, n_filings, tokens_in, tokens_out = tokens
    if not n_labels:
        result["llm"] = not_measured("no LLM labels yet")
        return result
    cost = estimate_cost_usd(tokens_in or 0, tokens_out or 0, settings.llm)
    result["llm"] = {
        "labels": n_labels,
        "filings": n_filings,
        "input_tokens": tokens_in or 0,
        "output_tokens": tokens_out or 0,
        "cost_usd": cost,
        "cost_per_filing_usd": cost / n_filings if n_filings else None,
        "prices_used": {
            "input_per_mtok": settings.llm.price_input_per_mtok,
            "output_per_mtok": settings.llm.price_output_per_mtok,
        },
        "note": "Token counts are measured from API usage; $ uses the configured prices.",
    }
    return result


def throughput_metrics(con) -> dict:
    rows = con.execute(
        """
        SELECT stage, n_items, epoch(finished_at) - epoch(started_at)
        FROM pipeline_runs
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY stage ORDER BY n_items DESC, started_at DESC
        ) = 1
        ORDER BY stage
        """
    ).fetchall()
    if not rows:
        return not_measured("no pipeline runs recorded yet")
    stages = {
        stage: {
            "items": int(items or 0),
            "seconds": float(seconds or 0),
            "items_per_hour": (items / seconds * 3600) if seconds and items else None,
        }
        for stage, items, seconds in rows
    }
    latencies = [
        r[0]
        for r in con.execute(
            """
            SELECT epoch(a.created_at) - epoch(f.discovered_at)
            FROM fact_alerts a
            JOIN filing_index f
              ON f.accession = json_extract_string(a.signals, '$.anchor_accession')
            """
        ).fetchall()
        if r[0] is not None
    ]
    return {
        "stages": stages,
        "filing_to_alert_hours_median": statistics.median(latencies) / 3600 if latencies else None,
        "filing_to_alert_note": "measured from filing discovery to alert creation"
        if latencies
        else "no alerts linked to filings yet",
    }


# ---- report ----------------------------------------------------------------------------


def write_results(results: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "results.json"
    md_path = out_dir / "results.md"
    json_path.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    md_path.write_text(render_markdown(results), encoding="utf-8")
    return json_path, md_path


def _fmt(value: Any, pct: bool = False) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.1%}" if pct else f"{value:.3f}"
    return str(value)


def _status_or(section: dict) -> str | None:
    if section.get("status") == "not_measured":
        return f"_Not measured: {section['reason']}._"
    return None


def render_markdown(r: dict) -> str:
    cfg = r["config"]
    lines = [
        "# Evaluation results",
        "",
        f"Generated {r['generated_at']} by `eval/run_eval.py`. Embedder `{cfg['embedder']}`, "
        f"configured prompt `{cfg['prompt_version']}` and model `{cfg['llm_model']}`. "
        f"Labeled pairs: {cfg['n_labeled_pairs']} ({cfg['n_labeled_units']} units).",
        "",
        "## Section extraction",
    ]
    ex = r["extraction"]
    lines.append(
        _status_or(ex)
        or (
            f"Success rate: **{_fmt(ex['success_rate'], True)}** "
            f"of {ex['sections_total']} sections. "
            f"By status: {ex['by_status']}. By sector: "
            + ", ".join(
                f"{s} {_fmt(v['rate'], True)} ({v['ok']}/{v['total']})"
                for s, v in ex["by_sector"].items()
            )
        )
    )

    lines += _render_benchmark(r["benchmark"]) + _render_documents(r["documents"])

    lines += ["", "## Change-type detection on hand labels"]
    al = r["alignment"]
    if _status_or(al):
        lines.append(_status_or(al))
    else:
        lines += [
            f"Units: {al['n_units']}. Accuracy **{_fmt(al['accuracy'], True)}**, "
            f"macro F1 **{_fmt(al['macro_f1'])}**, "
            f"pairing accuracy {_fmt(al['pairing_accuracy'], True)}.",
            "",
            "| class | precision | recall | F1 | support |",
            "|---|---|---|---|---|",
        ]
        for cls, m in al["per_class"].items():
            lines.append(
                f"| {cls} | {_fmt(m['precision'])} | {_fmt(m['recall'])} "
                f"| {_fmt(m['f1'])} | {m['support']} |"
            )

    lines += ["", "## Threshold sweep (ablation)"]
    sw = r["sweep"]
    if _status_or(sw):
        lines.append(_status_or(sw))
    else:
        best = sw["best"]
        if best:
            lines.append(
                f"Best macro F1 {_fmt(best['macro_f1'])} at modified={best['modified_threshold']}, "
                f"unchanged={best['unchanged_threshold']}. {sw['note']}"
            )
        lines += ["", "| modified | unchanged | accuracy | macro F1 |", "|---|---|---|---|"]
        for row in sw["grid"]:
            lines.append(
                f"| {row['modified_threshold']} | {row['unchanged_threshold']} | "
                f"{_fmt(row['accuracy'], True)} | {_fmt(row['macro_f1'])} |"
            )

    lines += ["", "## Materiality (embeddings-only vs embeddings + LLM)"]
    mat = r["materiality"]
    if _status_or(mat):
        lines.append(_status_or(mat))
    else:
        lines += ["| method | n | accuracy | Cohen's kappa |", "|---|---|---|---|"]
        for name, key in (
            ("Embeddings + LLM", "embeddings_plus_llm"),
            ("Embeddings-only heuristic", "embeddings_only_heuristic"),
        ):
            m = mat[key]
            if m.get("status") == "not_measured":
                lines.append(f"| {name} | - | not measured | - |")
            else:
                lines.append(
                    f"| {name} | {m['n']} | {_fmt(m['accuracy'], True)} "
                    f"| {_fmt(m['cohen_kappa'])} |"
                )

    lines += ["", "## Financial extraction (spot checks)"]
    fin = r["financials"]
    lines.append(
        _status_or(fin)
        or f"{_fmt(fin['accuracy'], True)} of {fin['n_checks']} hand-checked values match "
        f"within {fin['tolerance']:.1%}."
    )

    lines += ["", "## Cost"]
    cost = r["cost"]
    if _status_or(cost):
        lines.append(_status_or(cost))
    else:
        lines.append(
            "Units filtered before the LLM (unchanged): "
            f"**{_fmt(cost['pct_filtered_before_llm'], True)}** "
            f"of {cost['units_total']}."
        )
        llm = cost["llm"]
        lines.append(
            _status_or(llm)
            or f"LLM: {llm['labels']} labels over {llm['filings']} filings, "
            f"{llm['input_tokens']:,} input / {llm['output_tokens']:,} output tokens, "
            f"${llm['cost_usd']:.2f} total, ${llm['cost_per_filing_usd']:.3f} per filing."
        )

    lines += ["", "## Throughput"]
    tp = r["throughput"]
    if _status_or(tp):
        lines.append(_status_or(tp))
    else:
        for stage, m in tp["stages"].items():
            lines.append(
                f"- {stage}: {m['items']} items in {m['seconds']:.0f}s "
                f"({m['items_per_hour'] or 0:,.0f} per hour, largest run)"
            )
        lines.append(
            f"- filing-to-alert median: {_fmt(tp['filing_to_alert_hours_median'])} hours "
            f"({tp['filing_to_alert_note']})"
        )
    return "\n".join(lines) + "\n"


def _render_benchmark(b: dict) -> list[str]:
    lines = ["", "## Change detection on controlled edits"]
    if _status_or(b):
        return [*lines, _status_or(b)]
    full = b["test"]["full method"]
    lines += [
        "Real risk factors with known edits, so the right answers are known without labels. "
        "Artificial edits are not the same as real year-over-year pairs. Scores are for the "
        f"{len(b['test_companies'])} test companies; the threshold sweep used the other "
        f"{len(b['dev_companies'])}.",
        "",
        "| method | accuracy | macro F1 | right prior unit |",
        "|---|---|---|---|",
    ]
    for name, m in b["test"].items():
        lines.append(
            f"| {name} | {_fmt(m['accuracy'], True)} | {_fmt(m['macro_f1'])} "
            f"| {_fmt(m['pairing_accuracy'], True)} |"
        )
    lines += [
        "",
        f"Full method, {full['n_units']} units:",
        "",
        "| class | precision | recall | F1 | support |",
        "|---|---|---|---|---|",
    ]
    for cls, m in full["per_class"].items():
        lines.append(
            f"| {cls} | {_fmt(m['precision'])} | {_fmt(m['recall'])} | {_fmt(m['f1'])} "
            f"| {m['support']} |"
        )
    lines += ["", "| edit | n | detected |", "|---|---|---|"]
    lines += [
        f"| {edit} | {m['n']} | {_fmt(m['recall'], True)} |"
        for edit, m in sorted(full["recall_by_edit"].items())
    ]
    sweep = ", ".join(
        f"{x['modified_threshold']:.2f}: {_fmt(x['macro_f1'])}" for x in b["dev_sweep"]
    )
    lines += ["", f"Matching threshold sweep, macro F1 on dev companies: {sweep}. "]
    lines[-1] += f"Configured: {b['configured_threshold']:.2f}."
    return lines


def _render_documents(d: dict) -> list[str]:
    lines = ["", "## Section boundaries and financials checked against the filings"]
    if _status_or(d):
        return [*lines, _status_or(d)]
    b, f = d["boundaries"], d["printed_financials"]
    lines.append(
        f"- **Boundaries:** {b['n_with_links']} of {b['n_filings']} filings link their table of "
        f"contents to the section. The extracted text agrees with the linked text (at least 95% "
        f"of words both ways) in **{b['n_ok']} ({_fmt(b['rate'], True)})**. Mean precision "
        f"{_fmt(b['mean_precision'], True)}, mean recall {_fmt(b['mean_recall'], True)}."
    )
    metrics = ", ".join(f"{m} {v['match']}/{v['n']}" for m, v in f["by_metric"].items())
    lines.append(
        f"- **Financials:** **{f['n_match']} of {f['n_checks']} ({_fmt(f['rate'], True)})** stored "
        "values equal the number printed in the filing, found by row label. A miss can also mean "
        f"the check read the wrong table. {metrics}."
    )
    return lines

# 0003: Section extraction from messy 10-K HTML

**Status:** accepted (Week 2)

## Problem
Item 1A has to be found in HTML that differs a lot between companies: inline XBRL,
layout tables, headings that are only bold CSS, running page headers, and a table of
contents that repeats every item heading. Some banks use a cross-reference index where
"Item 1A" only points at pages of an annual report included later.

## Options
1. A library (`edgartools`, `sec-parsers`): quick, but the core logic would be a black box.
2. One big regex over the whole text: breaks on the TOC and on cross-reference formats.
3. **Own pipeline:** HTML -> flat list of text blocks -> heading rules with fallbacks,
   with a confidence score and status on every result.

## Choice
- `html_to_blocks` keeps one block per leaf block element. It records whether the block
  is fully emphasized (bold/italic/underline via tags or inline CSS) and any emphasized
  lead-in run. It drops scripts, hidden XBRL headers, page numbers and lines repeated 5+
  times (running headers/footers).
- **TOC skipping by body size:** every "Item 1A" heading is a candidate; the section
  runs to the next "Item 1B/1C/2" heading; the candidate with the largest body wins. A
  TOC entry has almost nothing before the next heading, so it loses automatically.
- **Title fallback** for cross-reference filers: a block that is exactly "Risk Factors",
  read until the next item heading or known major heading.
- Status `ok` / `low_confidence` / `cross_reference` / `not_found` plus a confidence
  score. Only `ok` sections go on to change detection; nothing is silently empty.

## Result
- Unit tests cover the TOC, split title blocks, the cross-reference fallback and
  not-found cases on synthetic HTML.
- The extraction success rate on real filings is computed by `secdelta parse` and
  `eval/run_eval.py` (per sector and method). **Not measured yet: needs the first live
  ingest.**

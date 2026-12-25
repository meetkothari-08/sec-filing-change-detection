# 0003: Section extraction from messy 10-K HTML

**Status:** accepted (Week 2), revised after the first full run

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

## Revised after the first full run (30 companies, 150 10-Ks)
The first version extracted 134 of 150 sections (89.3%). What the failures taught:

- **The risk factors are not always in the 10-K.** BNY, U.S. Bancorp and Wells Fargo file a
  short 10-K that points to their annual report, attached as Exhibit 13. For the tickers in
  `ingest.exhibit13_tickers`, ingestion now also downloads the exhibit, found as the largest
  other HTML file in the filing's `index.json`. The parser reads it only when the 10-K
  itself has no usable section.
- **Bold is inherited, but can be switched off.** Microsoft and Oracle put a
  `font-weight:normal` span inside a bold paragraph. Checking for *any* bold ancestor made
  the whole paragraph a heading, so the closest element that sets the property now wins.
- **Some headings are only larger.** Intel uses size and color, not bold. Short text at
  least 1.2x the body font size now counts as emphasized.
- **A page header can be the only title.** Intel FY2025 prints "Risk Factors" only as a
  running header, which the repeated-line filter removed. The first one in a run of pages
  is now kept.
- **The title fallback ran too far.** Citi has no "Item 1B" heading after its risk factors,
  so the section swallowed the chapters behind it. The list of end titles was extended by
  checking where each fallback section stopped.

## Result
- 149 of 150 sections extracted (99.3%). The remaining one is U.S. Bancorp FY2022, where
  the title and first paragraph share one text block. It is stored as `low_confidence` and
  left out of change detection.
- This measures whether a section was found and is long enough, not whether its boundaries
  are exact. The parser was also tuned on these same filings, so expect a lower rate on
  companies it has not seen.

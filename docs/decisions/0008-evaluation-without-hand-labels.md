# 0008: Evaluation without hand labels

**Status:** accepted

## Problem
Precision and recall need known answers. Hand-labeling ~100 filing pairs takes many hours,
and having a language model label them would compare one model's opinion with another's.

## Options
1. Hand labels: best evidence, but slow. Still supported (`eval/label_app.py`).
2. LLM as judge: fast, but its mistakes are unknown and may match the pipeline's.
3. **Checks where the answer is known some other way.**

## Choice
- **Change detection: controlled edits.** Real risk factors from each company's latest
  filing are edited in known ways (number changed, "not" added, sentence added or deleted,
  half rewritten), some are removed, and risk factors from sector peers are added. Peers
  write about the same topics, which makes "added" hard. Order is shuffled.
  Half the companies tune the matching threshold, the other half give the reported score.
- **Section boundaries: the filing's own links.** Where the table of contents links to the
  risk factors and to the next item, the text in between is the company's own definition
  of the section. The parser does not use these links.
- **Financials: the printed statements.** Values picked from the XBRL API by tag are
  compared with the number printed in the statement, found by row label.

## What it changed
- A whole sentence added to or deleted from a long risk factor was often called
  "unchanged", because one sentence barely moves the similarity or the word ratio. A run of
  more than `unchanged_max_edit_words` changed words now makes a unit `modified`.
- The matching threshold moved from 0.75 to 0.70, the best value on the dev companies.
- State Street's revenue left out securities gains and losses. A total the bank tags itself
  now beats net interest income + noninterest income.
- The first test scores had been seen when the sentence rule was added, so the edits were
  redrawn with a new random seed before the scores were reported. The source risk factors
  are the same, so this is a fresh draw, not a fully unseen test set.

## Limits
- Artificial edits are cleaner than real ones. These scores test the matching logic; they
  are not the accuracy on real year-over-year pairs.
- Boundaries can only be checked where links exist, and those filings may be the tidier ones.
- A financial mismatch can be the checker reading the wrong table, so the match rate is
  closer to a lower bound.
- Materiality and the LLM step are not covered. They still need labels and an API key.

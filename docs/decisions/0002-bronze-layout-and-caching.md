# 0002 — Bronze layout, caching and idempotency

**Status:** accepted (Week 1)

## Problem
Bronze must be immutable ("exactly as received"), nothing should be downloaded twice,
and re-running a day must not duplicate data. But not all SEC data behaves the same:
a filed 10-K never changes, while the submissions list and XBRL facts grow over time.

## Options
1. One cache keyed by URL, overwrite on refresh: breaks immutability and loses history.
2. HTTP caching (ETag / If-Modified-Since): depends on server behaviour, harder to reason about.
3. **Two rules by data type**, with the file system as the cache and a DuckDB manifest
   as the record.

## Choice
- **Immutable documents** (`filings/{cik10}/{accession}/{primary_doc}`): if the file
  exists, it is never fetched again. The path is the cache key.
- **Changing feeds** are stored as **dated snapshots**:
  `submissions/{cik10}/{date}/…`, `companyfacts/{cik10}/{date}.json`,
  `reference/company_tickers/{date}.json`. Same-day reruns reuse the snapshot; the next
  day takes a new one, and old snapshots are kept (useful for debugging and reprocessing).
- **Company facts are only refetched when needed**: if no snapshot exists or a new 10-K
  was downloaded in this run. Facts only change when the company files, so a daily
  refetch of multi-MB files would be waste.
- `write_once` writes to a temp file and renames it into place (atomic), and refuses to
  overwrite. A crash can't leave a half-written file that looks like a valid cache hit.
- `bronze_manifest` (DuckDB, keyed by path) records URL, kind, CIK, accession, status,
  HTTP code, sha256, bytes and time. Failures (404, gave up) are rows too: no silent
  failures. A later successful fetch replaces the failure row.
- `filing_index` (keyed by accession) lists in-scope filings; Week 2 parses from it.
  10-K/A amendments are indexed but not downloaded in the MVP.
- File names coming from SEC JSON are validated before being used in paths.

## Result
- Tests: a same-day rerun makes zero HTTP requests for documents and adds zero manifest
  or index rows. A next-day run refreshes submissions only. A 404 is recorded with status
  `not_found`. One company failing doesn't stop the others.

## Known trade-offs / later
- Submissions are refetched daily even when nothing changed (small, and it's how new
  filings are discovered). Could compare against the previous snapshot hash and skip
  storing identical ones.
- Windows has a 260-char path limit by default; keep the repo at a short path or enable
  long paths.

# Test fixtures

Small **synthetic** files that follow the exact shape of SEC EDGAR responses
(submissions API, company_tickers.json). Values are made up and trimmed to a few
filings, so tests stay fast and never hit the network. Replace or extend with real
snapshots from `data/bronze/` when a parser needs realistic content (Week 2).

- `company_tickers.json`: two companies (AAPL, JPM).
- `submissions_CIK0000320193.json`: tech company, everything in `recent`, no extra pages.
  Includes a 10-K outside the 5-year window, a 10-K/A, and non-10-K forms.
- `submissions_CIK0000019617.json`: bank whose `recent` block is full of 424B2s, so older
  10-Ks are only in extra page `-001` (overlaps the window). Page `-002` is older than the
  window and must not be fetched.
- `CIK0000019617-submissions-001.json`: that extra page.

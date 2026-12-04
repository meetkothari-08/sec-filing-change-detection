# 0001 — Rate limiting and a synchronous HTTP client

**Status:** accepted (Week 1)

## Problem
SEC allows at most 10 requests/second per client and blocks clients that exceed it
(403 / 429). Every part of the pipeline that talks to SEC must respect one global limit,
and transient failures (429, 5xx, timeouts) must not crash a run.

## Options
1. `time.sleep(1/8)` after each request: simple, but not safe once anything runs in
   parallel, and it wastes time already spent on the request itself.
2. A rate-limiting library (e.g. `pyrate-limiter`): works, but hides the logic I need to
   explain.
3. **Own token bucket** (~30 lines), one shared instance, thread-safe.

And for the client:
- Async (`httpx.AsyncClient`) with many concurrent requests, or
- **Sync** `httpx.Client`.

## Choice
- Token bucket, `rate = 8/s`, `capacity = 1`. A token bucket allows at most
  `capacity + rate × T` requests in any window of T seconds. With capacity 1 that is
  ≤ 9 in any one-second window, under the limit of 10. A bigger bucket (e.g. 8) would
  allow a burst of 8 then 8 more within the same second = 16, which breaks the rule.
- The limiter is called **per attempt**, so retries count against the limit too.
- Synchronous client. The bottleneck is SEC's policy, not our I/O: async could not go
  faster than 8 req/s, it would only add complexity.
- Retries with tenacity: exponential backoff with jitter on 429/5xx/network errors,
  honour `Retry-After` (capped at `backoff_max_seconds`), at most `max_attempts`.
  404 and other 4xx errors are not retried; a 404 is recorded in the manifest as data.

## Result
- Tests prove spacing is exactly 1/8 s, never more than 9 requests in any 1 s window,
  and that 4 threads sharing the limiter still total 8 req/s (fake clock, runs instantly).
- At 8 req/s, the MVP universe needs roughly 30 companies × (1 submissions + a few
  pages + 5 docs + 1 facts) ≈ 250–300 requests, under a minute of pure request budget.
  (Estimate from the request count, not a measurement; measure in Week 5.)

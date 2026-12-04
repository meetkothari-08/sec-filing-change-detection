"""A thread-safe token-bucket rate limiter shared by every SEC request.

How it works: the bucket refills at `rate` tokens per second, up to `capacity`.
Each request takes one token; if none is available, the caller sleeps until one is.

Why capacity defaults to 1: in any window of T seconds a token bucket allows at most
`capacity + rate * T` requests. With rate=8 and capacity=1 that is at most 9 requests
in any one-second window, safely under SEC's limit of 10. A larger bucket would allow
bursts that briefly exceed the limit. See docs/decisions/0001.

The clock and sleep functions are injectable so tests can use a fake clock and run
instantly and deterministically.
"""

import threading
import time
from collections.abc import Callable


class TokenBucketRateLimiter:
    def __init__(
        self,
        rate: float,
        capacity: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self.rate = rate
        self.capacity = capacity
        self._clock = clock
        self._sleep = sleep
        self._tokens = capacity
        self._last_refill = clock()
        self._lock = threading.Lock()

    def acquire(self) -> float:
        """Block until a request is allowed. Returns the seconds spent waiting.

        The lock is held while sleeping on purpose: it makes waiting callers queue up
        one after another, which is exactly the behaviour a rate limiter needs.
        """
        with self._lock:
            self._refill()
            waited = 0.0
            if self._tokens < 1:
                waited = (1 - self._tokens) / self.rate
                self._sleep(waited)
                self._refill()
            self._tokens -= 1
            return waited

    def _refill(self) -> None:
        now = self._clock()
        elapsed = now - self._last_refill
        self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
        self._last_refill = now

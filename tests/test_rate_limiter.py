import threading

import pytest

from secdelta.ingest.rate_limiter import TokenBucketRateLimiter


class FakeClock:
    """Time only moves when the limiter 'sleeps', so tests are instant and exact."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def make_limiter(rate: float = 8, capacity: float = 1) -> tuple[TokenBucketRateLimiter, FakeClock]:
    clock = FakeClock()
    return TokenBucketRateLimiter(rate, capacity, clock=clock, sleep=clock.sleep), clock


def test_first_request_does_not_wait():
    limiter, _ = make_limiter()
    assert limiter.acquire() == 0.0


def test_requests_are_spaced_at_the_configured_rate():
    limiter, clock = make_limiter(rate=8)
    times = []
    for _ in range(17):
        limiter.acquire()
        times.append(clock.now)
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert all(g == pytest.approx(1 / 8) for g in gaps)
    # 17 requests: the first is free, the next 16 take 2 seconds -> 8 per second.
    assert clock.now == pytest.approx(2.0)


def test_never_more_than_ten_requests_in_any_one_second_window():
    limiter, clock = make_limiter(rate=8, capacity=1)
    times = []
    for _ in range(100):
        limiter.acquire()
        times.append(clock.now)
    for i, start in enumerate(times):
        in_window = sum(1 for t in times[i:] if t < start + 1.0)
        assert in_window <= 9  # capacity + rate * 1s = 1 + 8


def test_idle_time_refills_but_only_up_to_capacity():
    limiter, clock = make_limiter(rate=8, capacity=2)
    limiter.acquire()
    limiter.acquire()
    clock.now += 60  # a long pause must not bank 480 tokens
    assert limiter.acquire() == 0.0
    assert limiter.acquire() == 0.0
    assert limiter.acquire() > 0.0


def test_thread_safety_total_rate_is_respected():
    limiter, clock = make_limiter(rate=8)
    lock = threading.Lock()  # FakeClock is not thread-safe on its own
    original_sleep = clock.sleep

    def locked_sleep(s: float) -> None:
        with lock:
            original_sleep(s)

    limiter._sleep = locked_sleep
    threads = [
        threading.Thread(target=lambda: [limiter.acquire() for _ in range(10)]) for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # 40 requests at 8/s: the first is free, 39 more need 39/8 seconds.
    assert clock.now == pytest.approx(39 / 8)


@pytest.mark.parametrize("rate,capacity", [(0, 1), (-1, 1), (8, 0.5)])
def test_invalid_arguments_rejected(rate, capacity):
    with pytest.raises(ValueError):
        TokenBucketRateLimiter(rate, capacity)

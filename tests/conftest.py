import json
from pathlib import Path

import pytest

from secdelta.config import AppSettings, RetrySettings
from secdelta.ingest.client import EdgarClient

FIXTURES = Path(__file__).parent / "fixtures"
TEST_USER_AGENT = "Test Runner tests@university.edu"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class CountingLimiter:
    """Stands in for the rate limiter in client tests: never waits, counts calls."""

    def __init__(self) -> None:
        self.calls = 0

    def acquire(self) -> float:
        self.calls += 1
        return 0.0


@pytest.fixture
def limiter() -> CountingLimiter:
    return CountingLimiter()


@pytest.fixture
def sleeps() -> list[float]:
    """Collects backoff waits instead of actually sleeping."""
    return []


@pytest.fixture
def client(limiter: CountingLimiter, sleeps: list[float]):
    retry = RetrySettings(max_attempts=3, backoff_initial_seconds=1, backoff_max_seconds=10)
    c = EdgarClient(TEST_USER_AGENT, limiter, retry, sleep=sleeps.append)  # type: ignore[arg-type]
    yield c
    c.close()


@pytest.fixture
def settings() -> AppSettings:
    return AppSettings()

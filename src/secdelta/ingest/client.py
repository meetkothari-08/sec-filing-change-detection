"""HTTP client for SEC EDGAR that enforces the fair-access rules in one place.

Every request made through `EdgarClient.get`:
  1. carries the descriptive User-Agent from SEC_USER_AGENT,
  2. waits for a token from the shared rate limiter (retries included),
  3. is retried with exponential backoff + jitter on 429, 5xx and network errors,
     honouring the server's Retry-After header when present,
  4. is NOT retried on other 4xx responses (404 means "not there", not "try again").

Caching is deliberately not done here: the bronze layer decides whether a file already
exists before calling the client. That keeps this class small and easy to test.
"""

import logging
from collections.abc import Callable
from types import TracebackType

import httpx
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from secdelta.config import RetrySettings, validate_user_agent
from secdelta.ingest.rate_limiter import TokenBucketRateLimiter

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class EdgarError(Exception):
    """Base class for SEC request failures."""

    def __init__(self, message: str, url: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.url = url
        self.status_code = status_code


class EdgarNotFoundError(EdgarError):
    """404: the document does not exist. Recorded, never retried."""


class EdgarHTTPError(EdgarError):
    """A non-retryable HTTP error (e.g. 403), or a retryable one after the last attempt."""


class _RetryableHTTPError(EdgarError):
    """Internal: a 429/5xx response that tenacity should retry."""

    def __init__(self, url: str, status_code: int, retry_after: float | None) -> None:
        super().__init__(f"HTTP {status_code} from {url}", url, status_code)
        self.retry_after = retry_after


def _is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, _RetryableHTTPError | httpx.TransportError)


def _parse_retry_after(value: str | None) -> float | None:
    """Retry-After may be seconds or an HTTP date; we only use the seconds form."""
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


class EdgarClient:
    def __init__(
        self,
        user_agent: str,
        rate_limiter: TokenBucketRateLimiter,
        retry: RetrySettings | None = None,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._rate_limiter = rate_limiter
        self._retry = retry or RetrySettings()
        self._backoff = wait_exponential_jitter(
            multiplier=self._retry.backoff_initial_seconds,  # wait ≈ m * 2^(n-1) + jitter
            max=self._retry.backoff_max_seconds,
        )
        self._sleep = sleep  # injectable so tests don't actually wait
        self._http = httpx.Client(
            headers={
                "User-Agent": validate_user_agent(user_agent),
                "Accept-Encoding": "gzip, deflate",
            },
            timeout=timeout_seconds,
            follow_redirects=True,
            transport=transport,
        )

    def get(self, url: str) -> httpx.Response:
        """GET a URL under SEC access rules. Raises EdgarNotFoundError / EdgarHTTPError."""
        retrying_kwargs: dict = {
            "retry": retry_if_exception(_is_retryable),
            "stop": stop_after_attempt(self._retry.max_attempts),
            "wait": self._wait,
            "before_sleep": self._log_retry,
            "reraise": True,
        }
        if self._sleep is not None:
            retrying_kwargs["sleep"] = self._sleep
        try:
            for attempt in Retrying(**retrying_kwargs):
                with attempt:
                    return self._get_once(url)
        except _RetryableHTTPError as exc:
            raise EdgarHTTPError(
                f"Gave up after {self._retry.max_attempts} attempts: {exc}", url, exc.status_code
            ) from exc
        except httpx.TransportError as exc:
            raise EdgarHTTPError(
                f"Gave up after {self._retry.max_attempts} attempts: {exc!r}", url
            ) from exc
        raise AssertionError("unreachable")  # pragma: no cover

    def _get_once(self, url: str) -> httpx.Response:
        self._rate_limiter.acquire()
        response = self._http.get(url)
        status = response.status_code
        if status < 400:
            return response
        if status in RETRYABLE_STATUS:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            raise _RetryableHTTPError(url, status, retry_after)
        if status == 404:
            raise EdgarNotFoundError(f"404 Not Found: {url}", url, status)
        if status == 403:
            logger.error(
                "403 from SEC for %s. SEC returns 403 for missing/undeclared User-Agent "
                "or when the rate limit was exceeded; check SEC_USER_AGENT.",
                url,
            )
        raise EdgarHTTPError(f"HTTP {status} from {url}", url, status)

    def _wait(self, retry_state: RetryCallState) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, _RetryableHTTPError) and exc.retry_after is not None:
            return min(exc.retry_after, self._retry.backoff_max_seconds)
        return self._backoff(retry_state)

    @staticmethod
    def _log_retry(retry_state: RetryCallState) -> None:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        wait = retry_state.next_action.sleep if retry_state.next_action else 0.0
        logger.warning(
            "retrying attempt=%d wait_s=%.2f error=%s",
            retry_state.attempt_number,
            wait,
            exc,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "EdgarClient":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

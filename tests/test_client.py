import httpx
import pytest
import respx

from secdelta.ingest.client import EdgarClient, EdgarHTTPError, EdgarNotFoundError
from tests.conftest import TEST_USER_AGENT, CountingLimiter

URL = "https://data.sec.gov/submissions/CIK0000320193.json"


@respx.mock
def test_every_request_sends_the_user_agent(client):
    route = respx.get(URL).respond(200, json={"ok": True})
    client.get(URL)
    assert route.calls.last.request.headers["User-Agent"] == TEST_USER_AGENT


@pytest.mark.parametrize("bad", ["", "   ", "no email here", "Your Name your.email@example.com"])
def test_missing_or_placeholder_user_agent_is_rejected(bad):
    with pytest.raises(ValueError, match="SEC_USER_AGENT"):
        EdgarClient(bad, CountingLimiter())  # type: ignore[arg-type]


@respx.mock
def test_each_attempt_goes_through_the_rate_limiter(client, limiter):
    respx.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200)])
    client.get(URL)
    assert limiter.calls == 2  # retries count against the limit too


@respx.mock
def test_429_is_retried_then_succeeds(client, sleeps):
    route = respx.get(URL).mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json={"ok": True})]
    )
    response = client.get(URL)
    assert response.json() == {"ok": True}
    assert route.call_count == 2
    assert len(sleeps) == 1


@respx.mock
def test_retry_after_header_is_honoured(client, sleeps):
    respx.get(URL).mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)]
    )
    client.get(URL)
    assert sleeps == [7.0]


@respx.mock
def test_retry_after_is_capped_at_backoff_max(client, sleeps):
    respx.get(URL).mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "3600"}), httpx.Response(200)]
    )
    client.get(URL)
    assert sleeps == [10.0]  # backoff_max_seconds in the test client


@respx.mock
def test_backoff_grows_between_attempts(client, sleeps):
    respx.get(URL).mock(side_effect=[httpx.Response(500), httpx.Response(502), httpx.Response(200)])
    client.get(URL)
    # Exponential with up to 1s of jitter: first wait in [1, 2), second in [2, 3).
    assert 1 <= sleeps[0] < 2
    assert 2 <= sleeps[1] < 3


@respx.mock
def test_404_is_not_retried(client, sleeps):
    route = respx.get(URL).respond(404)
    with pytest.raises(EdgarNotFoundError):
        client.get(URL)
    assert route.call_count == 1
    assert sleeps == []


@respx.mock
def test_403_is_not_retried(client):
    route = respx.get(URL).respond(403)
    with pytest.raises(EdgarHTTPError) as info:
        client.get(URL)
    assert info.value.status_code == 403
    assert route.call_count == 1


@respx.mock
def test_gives_up_after_max_attempts(client):
    route = respx.get(URL).respond(503)
    with pytest.raises(EdgarHTTPError, match="Gave up after 3 attempts") as info:
        client.get(URL)
    assert info.value.status_code == 503
    assert route.call_count == 3


@respx.mock
def test_network_errors_are_retried(client):
    route = respx.get(URL).mock(side_effect=[httpx.ConnectTimeout("timeout"), httpx.Response(200)])
    client.get(URL)
    assert route.call_count == 2


@respx.mock
def test_persistent_network_errors_raise_edgar_error(client):
    respx.get(URL).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(EdgarHTTPError, match="Gave up"):
        client.get(URL)

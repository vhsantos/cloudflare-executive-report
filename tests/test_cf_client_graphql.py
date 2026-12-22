"""GraphQL retry and response handling in CloudflareClient."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from unittest.mock import patch

import httpx
import pytest

from cloudflare_executive_report.cf_client import (
    MAX_RETRY_AFTER_SECONDS,
    CloudflareAPIError,
    CloudflareAuthError,
    CloudflareClient,
    CloudflareRateLimitError,
    _retry_after_seconds,
)

Step = httpx.Response | Exception


def _client(steps: list[Step]) -> tuple[CloudflareClient, list[int]]:
    """Client whose GraphQL calls replay ``steps`` in order; returns it plus a call counter."""
    calls: list[int] = []
    it: Iterator[Step] = iter(steps)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        step = next(it)
        if isinstance(step, Exception):
            raise step
        return step

    client = CloudflareClient("cfat_test")
    client._http = httpx.Client(transport=httpx.MockTransport(handler))
    return client, calls


def _ok(data: dict | None = None) -> httpx.Response:
    return httpx.Response(200, json={"data": data if data is not None else {"viewer": {}}})


@pytest.fixture
def sleeps() -> Iterator[list[float]]:
    recorded: list[float] = []
    with patch("cloudflare_executive_report.cf_client.time.sleep", recorded.append):
        yield recorded


def _run(steps: list[Step]) -> Callable[[], dict]:
    client, _ = _client(steps)
    return lambda: client.graphql_query("query {}", {})


def test_success_returns_data(sleeps: list[float]) -> None:
    assert _run([_ok({"viewer": {"x": 1}})])() == {"viewer": {"x": 1}}
    assert sleeps == []


def test_429_then_503_then_success_recovers(sleeps: list[float]) -> None:
    out = _run([httpx.Response(429), httpx.Response(503, text="too many queries"), _ok()])()
    assert out == {"viewer": {}}
    assert len(sleeps) == 2


def test_429_then_network_error_then_success_recovers(sleeps: list[float]) -> None:
    out = _run([httpx.Response(429), httpx.ConnectError("boom"), _ok()])()
    assert out == {"viewer": {}}


def test_429_honours_retry_after(sleeps: list[float]) -> None:
    _run([httpx.Response(429, headers={"retry-after": "7"}), _ok()])()
    assert sleeps == [7.0]


def test_429_retry_after_is_capped(sleeps: list[float]) -> None:
    _run([httpx.Response(429, headers={"retry-after": "3600"}), _ok()])()
    assert sleeps == [MAX_RETRY_AFTER_SECONDS]


def test_429_exhausted_raises_rate_limit(sleeps: list[float]) -> None:
    client, calls = _client([httpx.Response(429, headers={"retry-after": "1"})] * 4)
    with pytest.raises(CloudflareRateLimitError) as exc:
        client.graphql_query("query {}", {})
    assert exc.value.retry_after == "1"
    assert len(calls) == 4


def test_5xx_exhausted_raises_api_error_not_httpx(sleeps: list[float]) -> None:
    with pytest.raises(CloudflareAPIError, match="HTTP 503"):
        _run([httpx.Response(429)] + [httpx.Response(503)] * 4)()


def test_server_disconnect_is_retried(sleeps: list[float]) -> None:
    out = _run([httpx.RemoteProtocolError("Server disconnected"), _ok()])()
    assert out == {"viewer": {}}


def test_network_errors_exhausted_raise_api_error(sleeps: list[float]) -> None:
    with pytest.raises(CloudflareAPIError, match="Network error"):
        _run([httpx.ReadTimeout("slow")] * 4)()


def test_403_after_429_raises_auth_error(sleeps: list[float]) -> None:
    with pytest.raises(CloudflareAuthError):
        _run([httpx.Response(429), httpx.Response(403)])()


def test_graphql_permission_error_maps_to_auth(sleeps: list[float]) -> None:
    resp = httpx.Response(200, json={"data": None, "errors": [{"message": "not authorized"}]})
    with pytest.raises(CloudflareAuthError, match="Permission denied"):
        _run([resp])()


def test_null_data_raises_api_error(sleeps: list[float]) -> None:
    with pytest.raises(CloudflareAPIError, match="no data"):
        _run([httpx.Response(200, json={"data": None})])()


def test_invalid_json_raises_api_error(sleeps: list[float]) -> None:
    with pytest.raises(CloudflareAPIError, match="Invalid JSON"):
        _run([httpx.Response(200, text="<html>oops</html>")])()


def test_retry_after_parsing() -> None:
    assert _retry_after_seconds(None) is None
    assert _retry_after_seconds("nonsense") is None
    assert _retry_after_seconds("-5") == 0.0
    assert _retry_after_seconds("nan") is None
    assert _retry_after_seconds("inf") == MAX_RETRY_AFTER_SECONDS
    assert _retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT") == 0.0

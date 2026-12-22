"""Cloudflare: official SDK for REST, httpx only for Analytics GraphQL."""

from __future__ import annotations

import copy
import logging
import math
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from cloudflare import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    Cloudflare,
    CloudflareError,
    PermissionDeniedError,
)
from cloudflare import RateLimitError as SDKRateLimitError

log = logging.getLogger(__name__)

GRAPHQL_URL = "https://api.cloudflare.com/client/v4/graphql"

BACKOFF_429 = (1, 2, 4, 8, 16, 32)
MAX_429_RETRIES = 3
NETWORK_RETRIES = 3
NETWORK_BACKOFF = (1.0, 2.0, 4.0)
RETRYABLE_STATUS = frozenset({500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 60.0

AUTH_MESSAGE = "Invalid or missing permissions. Required: Zone:Read, Analytics:Read"


class CloudflareAuthError(Exception):
    pass


class CloudflareRateLimitError(Exception):
    def __init__(self, message: str, retry_after: str | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class CloudflareAPIError(Exception):
    pass


def _truncate(s: str, max_len: int = 500) -> str:
    s = s.replace("\n", " ").strip()
    if len(s) <= max_len:
        return s
    return s[:max_len] + "…"


def _map_sdk_exception(exc: Exception) -> None:
    if isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        raise CloudflareAuthError(AUTH_MESSAGE) from exc
    if isinstance(exc, SDKRateLimitError):
        ra = None
        if getattr(exc, "response", None) is not None:
            ra = exc.response.headers.get("retry-after")
        raise CloudflareRateLimitError(str(exc), retry_after=ra) from exc
    if isinstance(exc, (APIConnectionError, APITimeoutError, APIStatusError, CloudflareError)):
        raise CloudflareAPIError(str(exc)) from exc
    raise exc


class CloudflareClient:
    """
    REST via official Cloudflare Python SDK (pagination, retries, rate limits).
    GraphQL Analytics via direct httpx POST (SDK has no GraphQL support).
    """

    def __init__(
        self,
        api_token: str,
        *,
        timeout: float = 60.0,
        verbose: bool = False,
    ) -> None:
        self._token = api_token
        self._timeout = timeout
        self._verbose = verbose
        self._sdk = Cloudflare(api_token=api_token, timeout=timeout)
        self._http = httpx.Client(
            timeout=httpx.Timeout(timeout),
            headers={"Authorization": f"Bearer {api_token}"},
        )
        # Current-state lists are the same for every day synced in one run, so fetch them once
        self._list_cache: dict[tuple[str, ...], list[dict[str, Any]]] = {}

    def close(self) -> None:
        self._sdk.close()
        self._http.close()

    def __enter__(self) -> CloudflareClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @property
    def sdk(self) -> Cloudflare:
        """Official SDK client (REST). GraphQL remains on `graphql` / `graphql_query`."""
        return self._sdk

    def _log_graphql_response(self, resp: httpx.Response, label: str, elapsed: float) -> None:
        if not self._verbose:
            return
        ray = resp.headers.get("cf-ray") or resp.headers.get("CF-Ray")
        rid = resp.headers.get("cf-request-id") or resp.headers.get("CF-Request-ID")
        parts = [f"{label} {resp.status_code} in {elapsed * 1000:.0f}ms"]
        if ray:
            parts.append(f"cf-ray={ray}")
        if rid:
            parts.append(f"cf-request-id={rid}")
        log.debug(" ".join(parts))
        if resp.status_code >= 400:
            log.debug("body: %s", _truncate(resp.text))

    def list_zones(self) -> list[dict[str, Any]]:
        """All zones visible to the token (SDK auto-pagination)."""
        if self._verbose:
            log.debug("SDK zones.list()")
        try:
            return [z.model_dump() for z in self._sdk.zones.list()]
        except Exception as e:
            _map_sdk_exception(e)
            raise

    def list_accounts(self) -> list[dict[str, Any]]:
        """All accounts accessible to the token (SDK auto-pagination)."""
        if self._verbose:
            log.debug("SDK accounts.list()")
        try:
            return [a.model_dump() for a in self._sdk.accounts.list()]
        except Exception as e:
            _map_sdk_exception(e)
            raise

    def get_first_account_id(self) -> str | None:
        """Return the first accessible account ID using a single API request.

        Breaks out of the SDK iterator after the first item so that auto-pagination
        never fetches page 2. Use this instead of list_accounts() when only an
        account ID is needed as a probe target.
        """
        if self._verbose:
            log.debug("SDK accounts.list() - first item only")
        try:
            for account in self._sdk.accounts.list():
                account_id = str(account.id or "").strip()
                return account_id or None
        except Exception as e:
            _map_sdk_exception(e)
            raise
        return None

    def get_zone(self, zone_id: str) -> dict[str, Any]:
        if self._verbose:
            log.debug("SDK zones.get zone_id=%s", zone_id)
        try:
            z = self._sdk.zones.get(zone_id=zone_id)
        except Exception as e:
            _map_sdk_exception(e)
            raise
        if z is None:
            raise CloudflareAPIError(f"Zone not found: {zone_id}")
        return z.model_dump()

    def find_zone_by_name(self, name: str) -> dict[str, Any] | None:
        if self._verbose:
            log.debug("SDK zones.list name=%s", name.strip())
        try:
            for z in self._sdk.zones.list(name=name.strip()):
                return z.model_dump()
        except Exception as e:
            _map_sdk_exception(e)
            raise
        return None

    def list_account_audit_logs(
        self, account_id: str, *, since: str, before: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        """List account audit logs via SDK."""
        if self._verbose:
            log.debug(
                "SDK audit_logs.list account_id=%s since=%s before=%s limit=%s",
                account_id,
                since,
                before,
                limit,
            )
        try:
            page = self._sdk.audit_logs.list(
                account_id=account_id,
                since=since,
                before=before,
                per_page=limit,
            )
            return [item.model_dump() for item in page]
        except Exception as e:
            _map_sdk_exception(e)
            raise

    def list_dns_records(
        self, zone_id: str, *, per_page: int = 100, record_type: str | None = None
    ) -> list[dict[str, Any]]:
        """List all DNS records for a zone via SDK pagination."""
        key = ("dns_records", zone_id, str(per_page), record_type or "")
        if key not in self._list_cache:
            if self._verbose:
                log.debug(
                    "SDK dns.records.list zone_id=%s per_page=%s type=%s",
                    zone_id,
                    per_page,
                    record_type,
                )
            try:
                kwargs: dict[str, Any] = {"zone_id": zone_id, "per_page": per_page}
                if record_type:
                    kwargs["type"] = record_type
                page = self._sdk.dns.records.list(**kwargs)
                self._list_cache[key] = [item.model_dump() for item in page]
            except Exception as e:
                _map_sdk_exception(e)
                raise
        return copy.deepcopy(self._list_cache[key])

    def list_zone_certificate_packs(self, zone_id: str) -> list[dict[str, Any]]:
        """List zone certificate packs via SDK (v5+).

        Requires cloudflare>=5.2. Items are Pydantic models serialized via
        model_dump() to ensure downstream code always receives plain dicts.
        """
        key = ("certificate_packs", zone_id)
        if key not in self._list_cache:
            if self._verbose:
                log.debug("SDK ssl.certificate_packs.list zone_id=%s", zone_id)
            try:
                page = self._sdk.ssl.certificate_packs.list(zone_id=zone_id, status="all")
                self._list_cache[key] = [item.model_dump() for item in page]
            except Exception as e:
                _map_sdk_exception(e)
                raise
        return copy.deepcopy(self._list_cache[key])

    def get_email_routing_settings(self, zone_id: str) -> dict[str, Any]:
        """Get Email Routing settings for a zone via SDK."""
        if self._verbose:
            log.debug("SDK email_routing.get zone_id=%s", zone_id)
        try:
            settings = self._sdk.email_routing.get(zone_id=zone_id)
            return settings.model_dump() if settings else {}
        except Exception as e:
            _map_sdk_exception(e)
            raise

    def list_email_routing_rules(self, zone_id: str) -> list[dict[str, Any]]:
        """List all Email Routing rules for a zone via SDK."""
        if self._verbose:
            log.debug("SDK email_routing.rules.list zone_id=%s", zone_id)
        try:
            page = self._sdk.email_routing.rules.list(zone_id=zone_id)
            return [item.model_dump() for item in page]
        except Exception as e:
            _map_sdk_exception(e)
            raise

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        """POST Analytics GraphQL only (manual HTTP; not available on SDK)."""
        return self.graphql_query(query, variables)

    def graphql_query(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        """
        Execute a GraphQL query against the Cloudflare Analytics API.

        429s, 5xx and network errors share one retry loop, each with its own retry budget.
        """
        payload = {"query": query, "variables": variables}
        rate_limit_retries = 0
        transient_retries = 0
        label = "GraphQL"
        while True:
            t0 = time.perf_counter()
            try:
                resp = self._http.post(GRAPHQL_URL, json=payload)
            # RemoteProtocolError is a dropped connection, not a NetworkError subclass in httpx
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                if transient_retries < NETWORK_RETRIES:
                    time.sleep(_backoff(NETWORK_BACKOFF, transient_retries))
                    transient_retries += 1
                    label = "GraphQL retry"
                    continue
                raise CloudflareAPIError(f"Network error after retries: {e}") from e
            self._log_graphql_response(resp, label, time.perf_counter() - t0)
            label = "GraphQL retry"

            status = resp.status_code
            if status in (401, 403):
                raise CloudflareAuthError(AUTH_MESSAGE)
            if status == 429:
                retry_after = resp.headers.get("retry-after")
                if rate_limit_retries >= MAX_429_RETRIES:
                    raise CloudflareRateLimitError(
                        "Rate limit exceeded after retries", retry_after=retry_after
                    )
                wait = _retry_after_seconds(retry_after)
                if wait is None:
                    wait = _backoff(BACKOFF_429, rate_limit_retries)
                rate_limit_retries += 1
                log.debug(
                    "429 GraphQL; sleeping %ss (retry %s/%s)",
                    wait,
                    rate_limit_retries,
                    MAX_429_RETRIES,
                )
                time.sleep(wait)
                continue
            # Covers 503 "too many queries", which often shows up while rate limited
            if status in RETRYABLE_STATUS and transient_retries < NETWORK_RETRIES:
                time.sleep(_backoff(NETWORK_BACKOFF, transient_retries))
                transient_retries += 1
                continue
            if not resp.is_success:
                ray_id = resp.headers.get("cf-ray", "unknown")
                raise CloudflareAPIError(
                    f"HTTP {status}: {_truncate(resp.text)} (cf-ray: {ray_id})"
                )
            return _parse_graphql_body(resp)


def _backoff(schedule: tuple[float, ...], attempt: int) -> float:
    return float(schedule[min(attempt, len(schedule) - 1)])


def _retry_after_seconds(value: str | None) -> float | None:
    """Parse Retry-After (seconds or HTTP date), capped so one header can't stall a run."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    # float() accepts "nan", which would survive the clamp and make time.sleep raise
    if not math.isfinite(seconds):
        return None if math.isnan(seconds) else MAX_RETRY_AFTER_SECONDS
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_SECONDS)


def _parse_graphql_body(resp: httpx.Response) -> dict[str, Any]:
    """Return ``data`` from a 2xx GraphQL response, mapping ``errors`` to client exceptions."""
    ray_id = resp.headers.get("cf-ray", "unknown")
    try:
        body = resp.json()
    except ValueError as e:
        raise CloudflareAPIError(f"Invalid JSON from GraphQL API (cf-ray: {ray_id})") from e
    if not isinstance(body, dict):
        raise CloudflareAPIError(f"Unexpected GraphQL response shape (cf-ray: {ray_id})")

    errs = body.get("errors")
    if errs:
        first = errs[0] if isinstance(errs, list) else errs
        msg = str(first.get("message") or errs) if isinstance(first, dict) else str(errs)
        low = msg.lower()
        if "iso8601" in low or "datetime" in low:
            raise CloudflareAPIError(f"Date format error (use YYYY-MM-DD for filters): {msg}")
        if (
            "not authorized" in low
            or "unauthorized" in low
            or "permission" in low
            or "does not have access" in low
        ):
            raise CloudflareAuthError(f"Permission denied: {msg}")
        raise CloudflareAPIError(msg)

    data = body.get("data")
    if not isinstance(data, dict):
        raise CloudflareAPIError(f"GraphQL response has no data (cf-ray: {ray_id})")
    return data

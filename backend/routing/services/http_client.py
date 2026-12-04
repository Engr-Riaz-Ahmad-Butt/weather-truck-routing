"""One place for every outbound HTTP concern: timeouts, retries, caching.

This app leans on three free public services. All of them can and will
rate-limit or briefly fail, so the retry and cache policy is not incidental --
it is what keeps the demo working. Centralising it means no call site can
forget a timeout (a request without one hangs a gunicorn worker forever) and
every response is cached under one consistent key scheme.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Any, Mapping

import requests
from django.conf import settings
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from routing.exceptions import UpstreamUnavailable

logger = logging.getLogger(__name__)

_session_lock = threading.Lock()
_session: requests.Session | None = None


def get_session() -> requests.Session:
    """A process-wide session with connection pooling and bounded retries.

    Retries cover only idempotent reads and only transient statuses. A 400 from
    a geocoder means the query was bad and retrying is pointless noise, so the
    status list is deliberately narrow.
    """
    global _session
    with _session_lock:
        if _session is None:
            session = requests.Session()
            retry = Retry(
                total=2,
                connect=2,
                read=2,
                backoff_factor=0.6,
                # 429 is deliberately NOT retried here. A free weather tier
                # answers a quota breach with Retry-After measured in minutes,
                # and urllib3 honours it by sleeping inside the request -- which
                # blocked a real plan for 134 seconds before failing anyway.
                # A user-facing request must fail fast and say when to retry,
                # not hold a worker thread hostage.
                status_forcelist=(500, 502, 503, 504),
                allowed_methods=frozenset({"GET", "POST"}),
                raise_on_status=False,
                respect_retry_after_header=False,
            )
            adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=20)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            session.headers.update({"Accept": "application/json"})
            _session = session
        return _session


class RateLimiter:
    """Minimum interval between calls, enforced per process.

    Nominatim's usage policy asks for at most one request per second. Caching
    absorbs most repeat traffic; this covers the rest. In a multi-worker
    deployment the limit applies per worker, which is noted in the README --
    the correct fix at that scale is a shared Redis token bucket, which would
    be over-engineering for a single free-tier instance.
    """

    def __init__(self, min_interval_seconds: float):
        self.min_interval = min_interval_seconds
        self._lock = threading.Lock()
        self._last_call = 0.0

    def wait(self) -> None:
        with self._lock:
            elapsed = time.monotonic() - self._last_call
            remaining = self.min_interval - elapsed
            if remaining > 0:
                time.sleep(remaining)
            self._last_call = time.monotonic()


def _retry_after_seconds(header: str | None) -> int | None:
    """Parse a Retry-After header expressed in seconds."""
    if not header:
        return None
    try:
        value = int(float(header.strip()))
    except (TypeError, ValueError):
        return None  # HTTP-date form; not worth parsing for a hint
    return value if value > 0 else None


def cache_key(namespace: str, payload: Any) -> str:
    """Stable cache key for an arbitrary JSON-serialisable request payload."""
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]
    return f"wtr:{namespace}:{digest}"


def request_json(
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    json_body: Any | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float | None = None,
    service: str = "upstream service",
) -> Any:
    """Perform a request and return parsed JSON, or raise `UpstreamUnavailable`.

    Every failure mode a third-party API can present -- timeout, DNS failure,
    rate limit, HTML error page where JSON was promised -- collapses into one
    exception type the API layer already knows how to render.
    """
    session = get_session()
    timeout = timeout or settings.HTTP_TIMEOUT_SECONDS
    started = time.monotonic()

    try:
        response = session.request(
            method.upper(),
            url,
            params=params,
            json=json_body,
            headers=dict(headers or {}),
            timeout=timeout,
        )
    except requests.Timeout as exc:
        raise UpstreamUnavailable(
            f"The {service} did not respond within {timeout:.0f}s.",
            detail={"service": service, "reason": "timeout"},
        ) from exc
    except requests.RequestException as exc:
        raise UpstreamUnavailable(
            f"Could not reach the {service}.",
            detail={"service": service, "reason": "connection_error"},
        ) from exc

    elapsed_ms = (time.monotonic() - started) * 1000
    logger.debug("%s %s -> %s in %.0fms", method.upper(), url, response.status_code, elapsed_ms)

    if response.status_code == 429:
        # Free weather and routing tiers answer a quota breach with a concrete
        # Retry-After. Passing the number through lets the UI say "try again in
        # 6 minutes" instead of "please wait a moment", which is the difference
        # between a user waiting and a user assuming the app is broken.
        retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
        wait = (
            f" Try again in about {max(1, round(retry_after / 60))} minute(s)."
            if retry_after
            else " Please wait a moment and retry."
        )
        raise UpstreamUnavailable(
            f"The {service} has hit its request limit.{wait}",
            detail={
                "service": service,
                "reason": "rate_limited",
                "retry_after_seconds": retry_after,
            },
        )
    if response.status_code >= 500:
        raise UpstreamUnavailable(
            f"The {service} reported a server error ({response.status_code}).",
            detail={"service": service, "reason": "server_error", "status": response.status_code},
        )

    try:
        return response.json()
    except ValueError as exc:
        # A 4xx body is often HTML; surface the status rather than a parse error.
        raise UpstreamUnavailable(
            f"The {service} returned an unreadable response ({response.status_code}).",
            detail={"service": service, "reason": "bad_payload", "status": response.status_code},
        ) from exc

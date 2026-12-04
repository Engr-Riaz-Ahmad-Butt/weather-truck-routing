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
                status_forcelist=(429, 500, 502, 503, 504),
                allowed_methods=frozenset({"GET", "POST"}),
                raise_on_status=False,
                respect_retry_after_header=True,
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
        raise UpstreamUnavailable(
            f"The {service} is rate limiting this app. Please wait a moment and retry.",
            detail={"service": service, "reason": "rate_limited"},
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

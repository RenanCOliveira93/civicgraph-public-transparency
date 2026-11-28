"""Polite HTTP client: rate limit, retries with exponential backoff, ``Retry-After`` support."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import Any

import httpx

from civicgraph.config import HttpSettings

log = logging.getLogger(__name__)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class FetchError(RuntimeError):
    pass


class PoliteClient:
    def __init__(
        self,
        settings: HttpSettings,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._sleep = sleep
        self._clock = clock
        self._last_request = -float("inf")
        self._client = httpx.Client(
            timeout=settings.timeout_s,
            headers={"User-Agent": settings.user_agent, "Accept": "application/json"},
            transport=transport,
            follow_redirects=True,
        )
        self.requests_made = 0

    def _throttle(self) -> None:
        interval = 1.0 / self.settings.max_requests_per_s
        wait = self._last_request + interval - self._clock()
        if wait > 0:
            self._sleep(wait)
        self._last_request = self._clock()

    def _backoff(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None and (retry_after := response.headers.get("Retry-After")):
            try:
                return min(float(retry_after), 300.0)
            except ValueError:
                pass
        base: float = self.settings.backoff_base_s * (2**attempt)
        return base + random.uniform(0, base / 2)  # noqa: S311 - jitter, not security

    def get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        last_error: str = ""
        for attempt in range(self.settings.max_retries + 1):
            self._throttle()
            self.requests_made += 1
            response: httpx.Response | None = None
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code < 400:
                    return response
                if response.status_code not in RETRYABLE_STATUS:
                    raise FetchError(f"GET {url} -> HTTP {response.status_code} (not retryable)")
                last_error = f"HTTP {response.status_code}"
            if attempt < self.settings.max_retries:
                delay = self._backoff(attempt, response)
                log.warning("retrying %s after %s (attempt %d, sleeping %.1fs)", url, last_error, attempt + 1, delay)
                self._sleep(delay)
        raise FetchError(f"GET {url} failed after {self.settings.max_retries + 1} attempts: {last_error}")

    def close(self) -> None:
        self._client.close()

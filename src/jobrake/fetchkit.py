"""The ``Fetcher`` protocol, its ``FetchResult``, and the fetchers that implement it."""

import asyncio
import logging
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, Self

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

# Seconds between requests once a site has rate limited one, and before a retry when its answer
# names no wait. AcademicTransfer and Cornerstone ask for this crawl delay in robots.txt, and it
# cleared a refusal by Workday (measured 2026-12-23).
RATE_LIMIT_WAIT = 10
# A site that asks for a longer wait, in seconds, is not retried.
MAX_WAIT = 60
RETRIES = 3

# Chrome sends only its major version, and "10_15_7" on every macOS.
CHROME_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/160.0.0.0 Safari/537.36"
)
_HEADERS = {"Accept": "text/html,application/json,*/*", "User-Agent": CHROME_USER_AGENT}


@dataclass
class FetchResult:
    """
    One response, or the failure that took its place.

    Header names are lowercased. A status of 400 or more sets ``error`` to ``"HTTP <status>"``
    unless the fetcher supplied a message, so a 429 from any fetcher reads as ``status == 429`` and
    carries an ``error``.

    Attributes:
        url: Final response URL, or the requested URL when no response arrived.
        status: HTTP status, or ``None`` when no response arrived.
        text: Response body, kept for HTTP error responses too.
        headers: Response headers with lowercased names.
        error: Failure message, or ``None`` after a successful request.
    """

    url: str
    status: int | None = None
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    error: str | None = None

    def __post_init__(self) -> None:
        self.headers = {name.lower(): value for name, value in self.headers.items()}
        if self.error is None and self.status is not None and self.status >= 400:
            self.error = f"HTTP {self.status}"


class Fetcher(Protocol):
    """An async HTTP transport that returns each failure in ``FetchResult.error``."""

    async def fetch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        follow_redirects: bool = True,
    ) -> FetchResult:
        """
        GET ``url``, or POST ``json`` to it when given. Cancellation propagates.

        With ``follow_redirects=False``, return the first response, including its Location header.
        """
        ...


class HttpxFetcher:
    """
    A pooled httpx ``Fetcher``, which reports a request's exception in ``FetchResult.error``.

    It sends each request once, without pacing or retries.
    """

    def __init__(
        self,
        timeout: float = 30.0,
        *,
        headers: dict[str, str] | None = None,
        transport: "httpx.AsyncBaseTransport | None" = None,
    ) -> None:
        """
        Apply ``timeout``, in seconds, to each network operation.

        ``headers`` override the browser-like defaults. ``transport`` replaces the network,
        as ``httpx.MockTransport`` does in tests.

        Raises:
            ValueError: ``timeout`` is not finite and positive.
        """
        import httpx  # noqa: PLC0415  deferred for CLI startup

        timeout = float(timeout)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        self._client = httpx.AsyncClient(timeout=timeout, headers=_HEADERS, transport=transport)
        # httpx.Headers matches names case-insensitively (RFC 9110 §5.1), so a caller's
        # "user-agent" replaces the default "User-Agent".
        self._client.headers.update(headers or {})

    async def fetch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        follow_redirects: bool = True,
    ) -> FetchResult:
        try:
            response = await self._client.request(
                "GET" if json is None else "POST",
                url,
                json=json,
                headers=headers,
                follow_redirects=follow_redirects,
            )
            return FetchResult(
                str(response.url), response.status_code, response.text, dict(response.headers)
            )
        except Exception as error:  # noqa: BLE001  the Fetcher contract reports failures in the result
            logger.debug("fetch error for %s: %r", url, error)
            return FetchResult(url, error=f"{type(error).__name__}: {error}")

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()


def retry_after(result: FetchResult) -> int | None:
    """Return the seconds a response asks to wait, or None if it names no number of seconds."""
    # https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3
    value = result.headers.get("retry-after", "").strip()
    return int(value) if value.isascii() and value.isdecimal() else None


class RetryingFetcher:
    """
    A ``Fetcher`` that slows another one down once a site rate limits it with HTTP 429.

    Requests go out without a wait until then. A refused request is sent again up to ``RETRIES``
    times, each after the wait its ``Retry-After`` header asks for, or ``RATE_LIMIT_WAIT`` seconds.
    Every later request waits ``RATE_LIMIT_WAIT`` seconds first. Overlapping requests take
    their waits one after another. A 429 that persists, or that asks for more than ``MAX_WAIT``
    seconds, is returned.
    """

    def __init__(self, fetcher: Fetcher, site: str) -> None:
        """Send through ``fetcher``, and call the site ``site`` in the warning."""
        self.fetcher = fetcher
        self._site = site
        self._slowed = False
        self._turn = asyncio.Lock()  # held through each wait

    async def _wait(self, seconds: int) -> None:
        async with self._turn:
            await asyncio.sleep(seconds)

    async def fetch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        follow_redirects: bool = True,
    ) -> FetchResult:
        async def send() -> FetchResult:
            return await self.fetcher.fetch(
                url, headers=headers, json=json, follow_redirects=follow_redirects
            )

        if self._slowed:
            await self._wait(RATE_LIMIT_WAIT)
        result = await send()
        for _ in range(RETRIES):
            if result.status != 429:
                break
            if not self._slowed:
                self._slowed = True
                logger.warning(
                    "%s is rate limiting requests (HTTP 429). Any later request waits %d seconds",
                    self._site,
                    RATE_LIMIT_WAIT,
                )
            asked = retry_after(result)
            wait = RATE_LIMIT_WAIT if asked is None else asked
            if wait > MAX_WAIT:
                break
            await self._wait(wait)
            result = await send()
        return result

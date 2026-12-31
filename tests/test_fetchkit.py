"""Transport result and HTTP adapter contracts."""

import asyncio
import json
import math

import httpx
import pytest
from fakes import PagedFetcher, ok, rate_limited

from jobrake import fetchkit
from jobrake.fetchkit import FetchResult, HttpxFetcher, RetryingFetcher


def run_with(respond, url, **kwargs):
    async def run():
        async with HttpxFetcher(
            headers={"x-test": "yes"}, transport=httpx.MockTransport(respond)
        ) as fetcher:
            return await fetcher.fetch(url, **kwargs)

    return asyncio.run(run())


def test_an_http_error_status_fails_the_result_and_keeps_the_body():
    result = FetchResult("https://example.test", 429, "body", {"Retry-After": "3"})
    assert (result.error, result.text) == ("HTTP 429", "body")
    assert result.headers == {"retry-after": "3"}
    statuses = (200, 399, 400)
    assert [FetchResult("https://example.test", status).error for status in statuses] == [
        None,
        None,
        "HTTP 400",
    ]


def test_a_response_that_cannot_be_decoded_is_a_failed_fetch():
    def respond(request):
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json; charset=utf-16"},
            content=b'{"jobs":[]}',
        )

    result = run_with(respond, "https://example.test")
    assert result.error and "Unicode" in result.error


def test_httpx_fetcher_gets_and_posts_json():
    def respond(request):
        assert request.headers["x-test"] == "yes"
        if request.method == "GET":
            return httpx.Response(200, text="got")
        return httpx.Response(503, text=json.loads(request.content)["q"])

    get = run_with(respond, "https://example.test/get")
    post = run_with(respond, "https://example.test/post", json={"q": "posted"})
    assert (get.error, get.status, get.text) == (None, 200, "got")
    assert (post.error, post.status, post.text) == ("HTTP 503", 503, "posted")


def test_a_request_looks_like_a_browsers_and_times_out_after_30_seconds():
    def respond(request):
        sent = [request.headers["user-agent"], request.extensions["timeout"]["read"]]
        return httpx.Response(200, text=json.dumps(sent))

    agent, timeout = json.loads(run_with(respond, "https://example.test").text)
    assert "Chrome/" in agent
    assert timeout == 30


def test_a_callers_header_replaces_the_default_whatever_its_case():
    def respond(request):
        return httpx.Response(200, text=json.dumps(request.headers.get_list("user-agent")))

    async def run():
        transport = httpx.MockTransport(respond)
        async with HttpxFetcher(headers={"user-agent": "probe"}, transport=transport) as fetcher:
            return await fetcher.fetch("https://example.test/")

    assert json.loads(asyncio.run(run()).text) == ["probe"]


@pytest.mark.parametrize(("payload", "method"), [(None, "GET"), ({"q": "x"}, "POST")])
def test_redirect_following_can_be_disabled_for_one_request(payload, method):
    requests = []

    def respond(request):
        requests.append((request.url.path, request.method))
        if request.url.path == "/start":
            return httpx.Response(307, headers={"location": "/final"}, text="redirect")
        return httpx.Response(200, text="arrived")

    async def run():
        async with HttpxFetcher(transport=httpx.MockTransport(respond)) as fetcher:
            followed = await fetcher.fetch("https://example.test/start", json=payload)
            first = await fetcher.fetch(
                "https://example.test/start", json=payload, follow_redirects=False
            )
        return followed, first

    followed, first = asyncio.run(run())
    assert (followed.url, followed.text) == ("https://example.test/final", "arrived")
    assert (first.url, first.status, first.text, first.error) == (
        "https://example.test/start",
        307,
        "redirect",
        None,
    )
    assert first.headers["location"] == "/final"
    assert requests == [(path, method) for path in ("/start", "/final", "/start")]


def test_httpx_fetcher_returns_a_transport_exception_as_the_error():
    def explode(request):
        raise httpx.ConnectError("offline")

    result = run_with(explode, "https://example.test")
    assert (result.status, result.error) == (None, "ConnectError: offline")


def test_httpx_fetcher_lets_cancellation_propagate():
    def cancel(request):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        run_with(cancel, "https://example.test")


@pytest.mark.parametrize("timeout", [0, -1.0, math.nan, math.inf, -math.inf])
def test_httpx_fetcher_rejects_a_timeout_not_positive_or_not_finite(timeout):
    with pytest.raises(ValueError, match="timeout must be finite"):
        HttpxFetcher(timeout=timeout)


def refused(retry_after):
    return FetchResult("stub", 429, headers={"Retry-After": retry_after})


def fetch_each(pages):
    """Request each of three URLs through a RetryingFetcher, and return the requests and results."""
    fetcher = PagedFetcher(pages)

    async def run():
        retrying = RetryingFetcher(fetcher, "Acme")
        return [await retrying.fetch(f"https://acme.test/{n}") for n in range(3)]

    results = asyncio.run(run())
    return [url[-1] for url in fetcher.requests], [result.status for result in results]


def test_requests_wait_only_once_the_site_rate_limits_one(waits, caplog):
    requests, statuses = fetch_each([ok(""), rate_limited(), ok(""), ok("")])
    assert (requests, statuses) == (["0", "1", "1", "2"], [200, 200, 200])
    assert waits == [10, 10]  # before the retry, and before the next request
    assert (
        "Acme is rate limiting requests (HTTP 429). Any later request waits 10 seconds"
        in caplog.text
    )


def test_a_request_that_stays_rate_limited_is_returned_after_three_retries(waits):
    requests, statuses = fetch_each([*[rate_limited()] * 4, ok(""), ok("")])
    assert (requests, statuses) == (["0"] * 4 + ["1", "2"], [429, 200, 200])
    assert waits == [10] * 5


@pytest.mark.parametrize(
    ("retry_after", "wait"),
    [
        ("0", 0),
        ("60", 60),
        ("Wed, 23 Dec 2026 22:02:11 GMT", 10),  # a date is not read
    ],
)
def test_a_retry_waits_as_long_as_the_site_asks(waits, retry_after, wait):
    requests, _ = fetch_each([refused(retry_after), ok(""), ok(""), ok("")])
    assert requests == ["0", "0", "1", "2"]
    assert waits == [wait, 10, 10]


def test_a_wait_of_more_than_a_minute_is_not_retried_and_slows_the_next_requests(waits, caplog):
    requests, statuses = fetch_each([refused("61"), ok(""), ok("")])
    assert (requests, statuses) == (["0", "1", "2"], [429, 200, 200])
    assert waits == [10, 10]
    assert "Acme is rate limiting requests" in caplog.text


def test_overlapping_requests_wait_one_after_another(monkeypatch):
    log = []
    sleep = asyncio.sleep

    async def record(seconds):
        log.append("wait")
        await sleep(0)  # lets the other requests run
        log.append("waited")

    monkeypatch.setattr(fetchkit.asyncio, "sleep", record)
    fetcher = PagedFetcher([*[rate_limited()] * 3, *[ok("")] * 3])

    async def run():
        retrying = RetryingFetcher(fetcher, "Acme")
        await asyncio.gather(*(retrying.fetch(f"https://acme.test/{n}") for n in range(3)))

    asyncio.run(run())
    # Each of the six requests but the first waits, and no two waits overlap.
    assert log == ["wait", "waited"] * 5

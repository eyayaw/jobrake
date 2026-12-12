"""Transport result and HTTP adapter contracts."""

import asyncio
import json
import math

import httpx
import pytest

from jobrake.fetchkit import FetchResult, HttpxFetcher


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
            again = await fetcher.fetch("https://example.test/start", json=payload)
        return followed, first, again

    followed, first, again = asyncio.run(run())
    assert (followed.url, followed.text) == ("https://example.test/final", "arrived")
    assert (again.url, again.text) == ("https://example.test/final", "arrived")
    assert (first.url, first.status, first.text, first.error) == (
        "https://example.test/start",
        307,
        "redirect",
        None,
    )
    assert first.headers["location"] == "/final"
    assert requests == [
        (path, method) for path in ("/start", "/final", "/start", "/start", "/final")
    ]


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

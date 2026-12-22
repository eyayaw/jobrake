"""The posting loop the sites share: reading postings, caching them, and filling search cards."""

import asyncio
import logging
import re
from typing import Any

import pytest
from fakes import StubFetcher

from jobrake.models import JobDict, Stopped, make_job
from jobrake.sites.postings import fill_details, postings_of, readable_url
from jobrake.sites.responses import RateLimited

FETCHER = StubFetcher({})  # the readers below answer from memory, so it never sees a request
DELFT = {"name": "Delft", "country_code": "NL"}
UTRECHT = {"name": "Utrecht", "country_code": "NL"}


def url(n: int) -> str:
    return f"https://acme.test/jobs/{n}"


URL = url(1)
RENAMED = "https://acme.test/jobs/senior-economist-1"


def card(reference: str) -> JobDict:
    """Read an acme posting URL, whose path ends in the posting's ID after an optional title slug."""
    address = reference.partition("?")[0]
    named = re.fullmatch(r"https://acme\.test/jobs/(?:[a-z-]+-)?(\d+)", address)
    if not named:
        raise ValueError(f"{reference!r} is not an acme posting URL")
    return make_job(site="acme", id=named[1], url=address)


def listed(n: int = 1, **fields: Any) -> JobDict:
    """Return the search card of posting ``n``, with the fields a search gave it."""
    return make_job(site="acme", id=str(n), url=url(n), **fields)


def record(n: int = 1, **fields: Any) -> JobDict:
    """Return the record ``postings`` builds for posting ``n`` from the fields its reader gave."""
    return make_job(**{"site": "acme", "id": str(n), "url": url(n)} | fields)


class Reader:
    """
    Answer each posting URL with its entry in ``pages``, recording the URLs read.

    An entry is the posting's fields, None for a posting the site reports gone, or an exception
    the read raises. A URL without an entry fails the test with a KeyError.
    """

    def __init__(self, pages: dict[str, dict[str, Any] | Exception | None]):
        self.pages = pages
        self.urls: list[str] = []

    async def __call__(self, fetcher, url):
        self.urls.append(url)
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page


def progress(caplog):
    return [entry.progress for entry in caplog.records if hasattr(entry, "progress")]


def test_a_filled_card_keeps_its_own_url():
    # A posting can name another address for itself, such as its page under a new title slug.
    read = Reader({URL: {"url": RENAMED, "description": "Text"}})
    [job] = asyncio.run(fill_details(FETCHER, [listed()], read))
    assert (job["url"], job["description"]) == (URL, "Text")


TEXT = {"description": "Text"}


@pytest.mark.parametrize(
    ("on_card", "on_posting", "filled"),
    [
        ({"title": "Economist"}, {"title": "Senior Economist"}, {"title": "Senior Economist"}),
        # The card keeps its value where the posting has none.
        ({"title": "Economist"}, {"title": None, **TEXT}, TEXT),
        ({"title": "Economist"}, {"title": " ", **TEXT}, TEXT),
        ({"locations": [DELFT]}, {"locations": [], **TEXT}, TEXT),
        ({"locations": [DELFT]}, {"locations": [UTRECHT]}, {"locations": [UTRECHT]}),
        # Zero is a value.
        ({"experience_months": 25}, {"experience_months": 0}, {"experience_months": 0}),
        # The posting's site_data keys join the card's.
        (
            {"site_data": {"team": "Risk", "level": 2}},
            {"site_data": {"level": 3, "closed": True}},
            {"site_data": {"team": "Risk", "level": 3, "closed": True}},
        ),
        ({}, {"site_data": {"closed": True}}, {"site_data": {"closed": True}}),
    ],
)
def test_a_posting_fills_a_card_wherever_it_has_a_value(on_card, on_posting, filled):
    found = listed(**on_card)
    [job] = asyncio.run(fill_details(FETCHER, [found], Reader({URL: on_posting})))
    assert job == {**found, **filled}


def test_a_posting_without_any_value_is_a_failed_read_and_is_not_cached():
    # A site that renames its fields sends postings the parser finds nothing in.
    empty = {"title": None, "locations": [], "description": " "}
    read = Reader({URL: empty})
    with pytest.raises(Stopped) as stop:
        asyncio.run(fill_details(FETCHER, [listed(title="Economist")], read))
    assert stop.value.partial == [listed(title="Economist")]
    assert stop.value.failed == [URL]

    read.pages[URL] = {"description": "Text"}
    [job] = asyncio.run(fill_details(FETCHER, [listed()], read))
    assert job["description"] == "Text"


def test_a_search_without_cards_fills_nothing():
    assert asyncio.run(fill_details(FETCHER, [], Reader({}))) == []


@pytest.mark.parametrize(
    ("unread", "retryable", "action", "failed"),
    [
        ([2], True, "Pass its URL to 'postings' to retry", [url(2)]),
        ([2, 3], True, "Pass their URLs to 'postings' to retry", [url(2), url(3)]),
        ([2], False, r"Rerun the search to retry \(cached postings will not be refetched\)", []),
    ],
)
def test_an_unread_posting_stops_the_fill_with_every_card_and_how_to_retry(
    unread, retryable, action, failed
):
    # The site reports posting 1 gone, which keeps its card and leaves nothing to retry.
    pages = {url(n): {"description": "Text"} for n in range(4)} | {url(1): None}
    pages |= {url(n): Stopped("acme request failed: connection reset") for n in unread}
    message = rf"^acme could not fetch details for {len(unread)} of 4 postings\. {action}$"
    with pytest.raises(Stopped, match=message) as stop:
        asyncio.run(
            fill_details(FETCHER, [listed(n) for n in range(4)], Reader(pages), retryable=retryable)
        )
    assert [job["id"] for job in stop.value.partial] == ["0", "1", "2", "3"]
    filled = [n for n, job in enumerate(stop.value.partial) if "description" in job]
    assert filled == [n for n in (0, 2, 3) if n not in unread]
    assert stop.value.failed == failed


def test_the_cached_posting_excludes_card_fields(isolated_cache):
    # Every later card of the posting is filled from the cached record, so the title and place
    # this search gave the card must not reach it.
    read = Reader({URL: {"url": RENAMED, "description": "Text"}})
    asyncio.run(fill_details(FETCHER, [listed(title="Economist", locations=[DELFT])], read))
    assert isolated_cache.get("acme", ["1"]) == {"1": record(url=RENAMED, description="Text")}


def test_a_cached_posting_fills_a_card_as_a_fresh_read_does(clear_cache):
    found = listed(title="Economist", locations=[DELFT], site_data={"team": "Risk"})
    fields = {"url": RENAMED, "description": "Text", "locations": [], "site_data": {"level": 3}}
    read = Reader({URL: fields})
    # postings reads the posting first, so the search card is filled from the cache.
    asyncio.run(postings_of(card, read)(FETCHER, [URL]))
    cached = asyncio.run(fill_details(FETCHER, [found], read))
    assert read.urls == [URL]
    assert cached == [{**found, "description": "Text", "site_data": {"team": "Risk", "level": 3}}]
    clear_cache()
    assert asyncio.run(fill_details(FETCHER, [found], read)) == cached
    assert read.urls == [URL, URL]


def test_postings_key_each_record_by_its_reference_and_read_aliases_once():
    slugged, copied = "https://acme.test/jobs/economist-1", f"{URL}?ref=mail"
    references = [url(2), slugged, URL, copied]
    read = Reader({url(2): {"title": "Analyst"}, slugged: {"title": "Economist"}})
    got = asyncio.run(postings_of(card, read)(FETCHER, references))
    # Without a URL from the reader, the record uses the first reference's URL.
    economist = record(url=slugged, title="Economist")
    assert got == {
        url(2): record(2, title="Analyst"),
        slugged: economist,
        URL: economist,
        copied: economist,
    }
    assert list(got) == references
    assert read.urls == [url(2), slugged]


def test_postings_refuse_every_reference_before_the_first_read():
    read = Reader({URL: {"title": "Economist"}})
    with pytest.raises(ValueError, match=r"'https://example\.com/jobs/2' is not an acme posting"):
        asyncio.run(postings_of(card, read)(FETCHER, [URL, "https://example.com/jobs/2"]))
    assert read.urls == []


def test_postings_map_a_gone_posting_to_none_and_leave_out_an_unread_one(caplog):
    read = Reader(
        {
            url(1): {"title": "Economist"},
            url(2): None,
            url(3): Stopped("acme request failed: connection reset"),
            url(4): RateLimited("acme answered HTTP 429 through 5 retries"),
        }
    )
    postings = postings_of(card, read)
    references = [url(n) for n in range(1, 5)]
    got = asyncio.run(postings(FETCHER, references))
    assert got == {url(1): record(title="Economist"), url(2): None}
    warnings = [(r.name, r.getMessage()) for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [
        ("jobrake.sites.acme", f"skipping posting {url(3)}: acme request failed: connection reset"),
        (
            "jobrake.sites.acme",
            f"skipping posting {url(4)}: acme answered HTTP 429 through 5 retries",
        ),
    ]
    # Only a posting that was read is cached, so a rerun asks again about the other three.
    assert asyncio.run(postings(FETCHER, references)) == got
    assert read.urls == references + references[1:]


def test_a_posting_whose_fields_make_job_refuses_is_left_out_and_not_cached(caplog, isolated_cache):
    read = Reader({URL: {"experience_months": "many"}})
    assert asyncio.run(postings_of(card, read)(FETCHER, [URL])) == {}
    assert f"skipping posting {URL}: the posting's fields are malformed: TypeError" in caplog.text
    assert isolated_cache.get("acme", ["1"]) == {}


def test_cached_postings_skip_reads_and_count_toward_progress(caplog):
    caplog.set_level(logging.INFO, logger="jobrake.sites.acme")
    references = [url(n) for n in range(4)]
    read = Reader({reference: {"title": "Economist"} for reference in references})
    postings = postings_of(card, read)
    first = asyncio.run(postings(FETCHER, references[:3]))
    assert progress(caplog) == [(0, 3), (1, 3), (2, 3), (3, 3)]
    caplog.clear()
    again = asyncio.run(postings(FETCHER, references))
    assert read.urls == references
    assert progress(caplog) == [(3, 4), (4, 4)]
    assert [again[reference] for reference in first] == list(first.values())


def test_an_interrupted_run_keeps_the_postings_it_read_in_the_cache():
    read = Reader({url(1): {"title": "Economist"}, url(2): RuntimeError("interrupted")})
    with pytest.raises(RuntimeError, match="interrupted"):
        asyncio.run(postings_of(card, read)(FETCHER, [url(1), url(2), url(3)]))
    assert read.urls == [url(1), url(2)]
    got = asyncio.run(postings_of(card, Reader({}))(FETCHER, [url(1)]))
    assert got == {url(1): record(title="Economist")}


def test_workers_overlap_their_reads_and_the_result_keeps_the_reference_order():
    references = [url(n) for n in range(5)]
    reading, finished = set(), []
    peak = 0
    all_busy, others_done = asyncio.Event(), asyncio.Event()

    async def read(fetcher, url):
        nonlocal peak
        reading.add(url)
        peak = max(peak, len(reading))
        if len(reading) == 3:
            all_busy.set()
        # No read finishes until three are in flight, and the first posting's finishes last.
        await all_busy.wait()
        if url == references[0]:
            await others_done.wait()
        reading.discard(url)
        finished.append(url)
        if len(finished) == 4:
            others_done.set()
        return {"title": "Economist"}

    postings = postings_of(card, read, workers=3)
    # Reads that never overlap would wait forever, so the timeout fails the test instead.
    got = asyncio.run(asyncio.wait_for(postings(FETCHER, references), timeout=5))
    assert peak == 3
    assert finished[-1] == references[0]
    assert list(got) == references


@pytest.mark.parametrize("workers", [1, 4])
def test_only_three_rate_limited_postings_in_a_row_end_the_reads(workers, caplog):
    # r is rate limited, s fails another way, and o is read. Any other outcome breaks a run.
    # This reader never waits, so with four workers the first reads every posting up to the stop,
    # and the other three start after it and must find nothing left to take.
    outcomes = "rrorsrrorrroo"
    cards = [listed(n) for n in range(len(outcomes))]
    read_urls = []

    async def read(fetcher, url):
        read_urls.append(url)
        outcome = outcomes[int(url.rsplit("/", 1)[-1])]
        if outcome == "r":
            raise RateLimited("rate limited")
        if outcome == "s":
            raise Stopped("unreadable")
        return {"description": "Text"}

    with (
        caplog.at_level(logging.INFO, logger="jobrake.sites.acme"),
        pytest.raises(Stopped, match="details for 11 of 13 postings") as stop,
    ):
        asyncio.run(fill_details(FETCHER, cards, read, workers=workers))
    # The run of three ends at the eleventh posting, so no worker reads the last two.
    assert read_urls == [card["url"] for card in cards[:11]]
    assert progress(caplog) == [(n, 13) for n in range(12)]
    assert [n for n, job in enumerate(stop.value.partial) if "description" in job] == [2, 7]
    assert len(stop.value.failed) == 11


def test_three_rate_limits_cancel_in_flight_reads_and_keep_completed(caplog, isolated_cache):
    # Four workers share eight postings. The first is read at once. The next three are rate
    # limited, but only once a later read is in flight, and every later read waits until it
    # is cancelled.
    references = [url(n) for n in range(8)]
    in_flight = asyncio.Event()
    started, cancelled = [], []

    async def read(fetcher, url):
        started.append(url)
        if url == references[0]:
            return {"title": "Economist"}
        if url in references[1:4]:
            await in_flight.wait()
            raise RateLimited("acme answered HTTP 429")
        in_flight.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.append(url)
            raise

    async def run():
        got = await postings_of(card, read, workers=4)(FETCHER, references)
        # Copied before run() returns, because asyncio.run then cancels any read still in
        # flight, which would hide a stop that left one running.
        return got, sorted(cancelled)

    got, cancelled_by_the_stop = asyncio.run(asyncio.wait_for(run(), timeout=5))
    assert got == {references[0]: record(0, title="Economist")}
    # The first two rate-limited workers each started another posting before the third rate
    # limit, and no worker started the last one.
    assert sorted(started) == references[:7]
    assert cancelled_by_the_stop == references[4:7]
    assert "stopped at 1 of 8: 3 in a row were rate limited" in caplog.text
    cached = isolated_cache.get("acme", [str(n) for n in range(8)])
    assert cached == {"0": record(0, title="Economist")}


def test_an_error_raised_while_rate_limits_end_the_reads_is_not_hidden():
    cards = [listed(n) for n in range(4)]

    async def read(fetcher, url):
        if url != cards[0]["url"]:
            raise RateLimited("rate limited")
        try:
            # In flight until the run of rate limits cancels it. A read nothing cancels ends by
            # itself, and the test then fails on the Stopped for the three unread postings.
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            raise RuntimeError("fetcher failed") from None
        return {}

    with pytest.raises(RuntimeError, match="fetcher failed"):
        asyncio.run(fill_details(FETCHER, cards, read, workers=2))


def test_a_reader_error_cancels_the_reads_in_flight_before_it_reaches_the_caller():
    in_flight = asyncio.Event()
    cancelled = []

    async def read(fetcher, url):
        if url == URL:
            await in_flight.wait()
            raise RuntimeError("fetcher failed")
        in_flight.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.append(url)
            raise

    async def run():
        with pytest.raises(RuntimeError, match="fetcher failed"):
            await postings_of(card, read, workers=2)(FETCHER, [URL, url(2)])
        # The caller may close its transport as soon as the error arrives.
        return list(cancelled)

    assert asyncio.run(asyncio.wait_for(run(), timeout=5)) == [url(2)]


def test_a_search_card_url_that_card_reads_back_unchanged_is_readable():
    assert readable_url(card, "1", URL) == URL


@pytest.mark.parametrize(
    ("posting_id", "address"),
    [
        ("2", URL),  # postings would key the posting under the ID card reads, not the card's own
        ("1", f"{URL}?ref=mail"),  # card reads another address than the record would keep
        ("1", "https://example.com/jobs/1"),  # card refuses it
    ],
)
def test_a_search_card_url_that_card_reads_differently_is_refused(posting_id, address):
    with pytest.raises(TypeError, match=f"does not read back as posting '{posting_id}'"):
        readable_url(card, posting_id, address)

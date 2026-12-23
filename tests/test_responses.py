"""The response reading and paging the sites share, and how a board site names an unknown board."""

import asyncio
import json
import logging
from typing import Any
from urllib.parse import urlsplit

import pytest
from fakes import StubFetcher, network_down, not_found, ok

from jobrake import Stopped
from jobrake.fetchkit import FetchResult
from jobrake.models import JobDict, make_job
from jobrake.sites import SITES
from jobrake.sites.responses import (
    RateLimited,
    collect,
    json_ld,
    json_list,
    offset_pages,
    parse_postings,
    read_json,
)
from jobrake.utils import parse_html, site_name

UNKNOWN = "acme has no board 'x'"
UNREADABLE = r"^acme sent a response this version cannot read \("


def posting(card: str) -> JobDict:
    """Parse a search card, which here is the posting's ID alone."""
    return make_job(site="acme", id=card, url=f"https://acme.test/{card}")


class Search:
    """
    Serve a search's pages of cards in turn with its total, recording each offset asked for.

    A request past the last page fails the test with an IndexError.
    """

    def __init__(self, total: int, *pages: list[Any]):
        self.total = total
        self.pages = pages
        self.offsets: list[int] = []

    async def __call__(self, offset: int) -> tuple[list[Any], int]:
        self.offsets.append(offset)
        return self.pages[len(self.offsets) - 1], self.total

    def run(self, results: int, where: str | None = None) -> list[JobDict]:
        pages = offset_pages(self, posting, site="acme", where=where)
        return asyncio.run(collect("acme", pages, results))


def progress(caplog):
    return [record.progress for record in caplog.records if hasattr(record, "progress")]


@pytest.mark.parametrize(
    ("response", "options", "message"),
    [
        (not_found(), {"board": "x", "unknown": UNKNOWN}, f"^{UNKNOWN}$"),
        (not_found(), {"board": "x"}, r"^acme request for board 'x' failed: HTTP 404$"),
        (network_down(), {}, "^acme request failed: connection reset$"),
        # A body that would read as an empty list, sent without the 200 the data comes with.
        (FetchResult("stub", 204, '{"jobs": []}'), {}, "^acme request failed: HTTP 204$"),
        # A caller's fetcher that sets no status.
        (
            FetchResult("stub", text='{"jobs": []}'),
            {},
            "^acme request failed: the fetcher reported no HTTP status$",
        ),
        (ok("not JSON"), {}, UNREADABLE + "JSONDecodeError"),
        (ok("\n<!DOCTYPE html><title>Maintenance</title>"), {}, "^acme sent a web page where"),
        (ok("[]"), {}, UNREADABLE + "TypeError"),
        (ok("{}"), {}, UNREADABLE + r"KeyError\('jobs'\)"),
        (ok('{"jobs": {}}'), {}, UNREADABLE + r"TypeError\('jobs is a dict, not a list'\)"),
    ],
)
def test_a_failed_or_unreadable_response_stops_with_nothing(response, options, message):
    with pytest.raises(Stopped, match=message) as stop:
        read_json(response, lambda page: json_list(page, "jobs"), site="acme", **options)
    assert stop.value.partial == []


@pytest.mark.parametrize(
    ("headers", "wait"), [({}, "a while"), ({"Retry-After": "300"}, "300 seconds")]
)
def test_a_rate_limited_response_says_how_long_to_wait(headers, wait):
    with pytest.raises(RateLimited, match=rf"\(HTTP 429\)\. Wait {wait}, then try again$"):
        read_json(FetchResult("stub", 429, headers=headers), json_list, site="acme")


def test_a_failed_page_keeps_and_counts_the_postings_before_it():
    collected = [make_job(site="acme", id="1", url="https://acme.test/1")]

    async def pages():
        yield collected, 5
        read_json(network_down(), json_list, site="acme")

    with pytest.raises(Stopped, match=r"reset\. Kept the 1 posting collected$") as stop:
        asyncio.run(collect("acme", pages(), results=5))
    assert stop.value.partial == collected


def test_a_malformed_posting_is_skipped_with_a_warning(caplog):
    def parse(posting):
        url = urlsplit(posting.get("url", "")).geturl()  # ValueError for a link it cannot read
        return make_job(site="acme", id=posting.get("id"), url=url)

    items = [
        {"id": None},
        "not a posting",
        {"id": "2", "url": "https://[broken/2"},
        {"id": "1", "url": "https://acme.test/1"},
    ]
    assert [job["id"] for job in parse_postings(items, parse, site="acme")] == ["1"]
    skipped = [r.name for r in caplog.records if "malformed acme posting" in r.getMessage()]
    assert skipped == ["jobrake.sites.acme"] * 3


def test_a_search_pages_by_the_cards_sent_and_ends_at_the_reported_total(caplog):
    caplog.set_level(logging.INFO, logger="jobrake.sites.acme")
    # None is a malformed card, and the second page repeats a card, as when a posting closes
    # between the two requests. Both count toward the offset, and neither toward the postings.
    search = Search(5, ["1", None, "2"], ["2", "3"])
    assert [job["id"] for job in search.run(results=10)] == ["1", "2", "3"]
    assert search.offsets == [0, 3]
    assert progress(caplog) == [(2, 5), (3, 5)]


def test_a_search_asks_for_no_page_past_its_results(caplog):
    caplog.set_level(logging.INFO, logger="jobrake.sites.acme")
    search = Search(9, ["1", "2", "3"])
    assert [job["id"] for job in search.run(results=2)] == ["1", "2"]
    assert search.offsets == [0]
    assert progress(caplog) == [(2, 2)]


def test_a_search_with_no_matches_is_complete():
    assert Search(0, []).run(results=10) == []


@pytest.mark.parametrize(
    ("pages", "where", "message", "kept", "offsets"),
    [
        (
            [["1", "2"], []],
            None,
            r"^acme reported 5 postings but sent an empty page after 2, so the result may be "
            r"incomplete\. .* try running it again\. Kept the 2 postings collected$",
            ["1", "2"],
            [0, 2],
        ),
        (
            [[]],
            "acme board 'x'",
            r"^acme board 'x' reported 5 postings but sent an empty page after 0, .* again$",
            [],
            [0],
        ),
    ],
)
def test_an_empty_page_before_the_reported_total_stops_with_the_postings_so_far(
    pages, where, message, kept, offsets
):
    search = Search(5, *pages)
    with pytest.raises(Stopped, match=message) as stop:
        search.run(results=10, where=where)
    assert [job["id"] for job in stop.value.partial] == kept
    assert search.offsets == offsets


def test_collect_closes_the_pages_it_stops_asking_for():
    closed = []

    async def pages():
        try:
            yield [posting("1"), posting("2")], 9
        finally:
            closed.append(True)

    async def run():
        await collect("acme", pages(), results=2)
        return list(closed)  # read here, before asyncio.run closes a generator left open

    assert asyncio.run(run()) == [True]


POSTING = {"@type": "JobPosting", "title": "Economist"}
EMPLOYER = {"@type": "Organization", "name": "Acme"}
TWO_TYPES = {"@type": ["Thing", "JobPosting"], "title": "Economist"}


def ld_script(node: object) -> str:
    return f'<script type="application/ld+json">{json.dumps(node)}</script>'


@pytest.mark.parametrize(
    ("block", "found"),
    [
        (POSTING, POSTING),
        ([EMPLOYER, POSTING], POSTING),
        ({"@context": "https://schema.org", "@graph": [EMPLOYER, POSTING]}, POSTING),
        (TWO_TYPES, TWO_TYPES),
    ],
)
def test_json_ld_finds_matching_nodes_across_block_shapes(block, found):
    assert json_ld(parse_html(ld_script(block)), {"JobPosting"}) == [found]


def test_json_ld_skips_a_script_that_does_not_parse_and_reads_the_others_in_page_order():
    cut_short = '<script type="application/ld+json">{"@type": "JobPosting", </script>'
    page = ld_script(EMPLOYER) + cut_short + "<script>var x = 1</script>" + ld_script(POSTING)
    assert json_ld(parse_html(page), {"JobPosting", "Organization"}) == [EMPLOYER, POSTING]
    assert json_ld(parse_html(page), {"Article"}) == []


@pytest.mark.parametrize("site", ["ashby", "greenhouse", "lever", "workable"])
def test_a_board_site_names_an_unknown_board(site):
    fetcher = StubFetcher({"": not_found()})
    with pytest.raises(
        Stopped, match=rf"^{site_name(site)} has no board 'acme/x'.*\. Pass the token"
    ) as stop:
        asyncio.run(SITES[site].search(fetcher, board="acme/x"))
    assert stop.value.partial == []
    assert fetcher.requests
    assert all("/acme%2Fx" in url for url in fetcher.requests)

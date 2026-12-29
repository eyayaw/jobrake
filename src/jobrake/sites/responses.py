"""Shared response readers for JSON, XML, and HTML, and pagination helpers for a search."""

import json
import logging
import xml.etree.ElementTree as ET
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Set
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from jobrake.fetchkit import FetchResult, retry_after
from jobrake.models import JobDict, Stopped
from jobrake.utils import finite, parse_html, report_progress, site_name

if TYPE_CHECKING:
    from bs4 import BeautifulSoup

# What a parser raises for site data it cannot read: a missing key or index (LookupError), a value
# of the wrong type (TypeError, or AttributeError from .get on a non-dict), or text that does not
# parse (ValueError), such as JSON, a number, a date, or a URL.
UNREADABLE = (TypeError, ValueError, LookupError, AttributeError)
# Decoded JSON of unchecked shape. Code that takes it reads the keys the site's format promises
# and raises one of UNREADABLE for a body that lacks them.
type Json = Any


class RateLimited(Stopped):
    """A request that the site's rate limit refused, as with a persistent HTTP 429."""


def failure(result: FetchResult) -> str | None:
    """Return why a response carries no data, or None for HTTP 200."""
    # A site serves its data with HTTP 200. Another 2xx or a redirect the fetcher did not follow
    # carries no data, and reading its body could pass for an empty result.
    if result.error:
        return result.error
    if result.status is None:
        return "the fetcher reported no HTTP status"
    return None if result.status == 200 else f"HTTP {result.status}"


def _stop_if_failed(result: FetchResult, site: str, board: str | None, unknown: str | None) -> None:
    if result.status == 404 and unknown:
        raise Stopped(unknown)
    where = f" for board {board!r}" if board else ""
    if result.status == 429:
        asked = retry_after(result)
        wait = f"{asked} seconds" if asked else "a while"
        raise RateLimited(
            f"{site_name(site)} request{where} failed: the site is rate limiting requests "
            f"(HTTP 429). Wait {wait}, then try again"
        )
    if reason := failure(result):
        raise Stopped(f"{site_name(site)} request{where} failed: {reason}")


def _unreadable(site: str, error: Exception) -> Stopped:
    return Stopped(
        f"{site_name(site)} sent a response this version cannot read ({error!r}), "
        "likely an API change"
    )


def read_json[T](
    result: FetchResult,
    unpack: Callable[[Json], T],
    *,
    site: str,
    board: str | None = None,
    unknown: str | None = None,
) -> T:
    """
    Return what ``unpack`` extracts from the JSON body of a site's response.

    ``unpack`` raises one of ``UNREADABLE`` when the body lacks what it expects.
    ``board`` names the board in the message for a failed request.
    ``unknown`` is the message for a 404; without it, a 404 counts as a failed request.

    Raises:
        Stopped: The site answered 404 and ``unknown`` is given, the request failed,
            or the body is unreadable.
    """
    _stop_if_failed(result, site, board, unknown)
    try:
        return unpack(json.loads(result.text))
    except UNREADABLE as error:
        # Workday answers 200 with its maintenance page while a data center is down (measured
        # 2026-11-14).
        if result.text.lstrip().startswith("<"):
            raise Stopped(
                f"{site_name(site)} sent a web page where its API sends JSON, so the site may be "
                "under maintenance. Try again later"
            ) from error
        raise _unreadable(site, error) from error


def read_xml[T](
    result: FetchResult,
    unpack: Callable[[ET.Element], T],
    *,
    site: str,
    board: str | None = None,
    unknown: str | None = None,
) -> T:
    """
    Return what ``unpack`` extracts from the root element of a site's XML response.

    ``unpack`` raises one of ``UNREADABLE`` when the document lacks what it expects.
    ``board`` and ``unknown`` work as in ``read_json``.

    Raises:
        Stopped: The site answered 404 and ``unknown`` is given, the request failed,
            or the body is unreadable.
    """
    _stop_if_failed(result, site, board, unknown)
    # Expat does not open external entities, and Expat 2.7.2+ limits entity expansion
    # (https://docs.python.org/3/library/xml.html).
    try:
        return unpack(ET.fromstring(result.text))
    except (ET.ParseError, *UNREADABLE) as error:
        raise _unreadable(site, error) from error


def read_html[T](
    result: FetchResult,
    unpack: Callable[["BeautifulSoup"], T],
    *,
    site: str,
    board: str | None = None,
    unknown: str | None = None,
) -> T:
    """
    Return what ``unpack`` extracts from the HTML page of a site's response.

    ``unpack`` raises one of ``UNREADABLE`` when the page lacks what it expects.
    ``board`` and ``unknown`` work as in ``read_json``.

    Raises:
        Stopped: The site answered 404 and ``unknown`` is given, the request failed,
            or the page is unreadable.
    """
    _stop_if_failed(result, site, board, unknown)
    try:
        return unpack(parse_html(result.text))
    except UNREADABLE as error:
        raise _unreadable(site, error) from error


def _typed(node: object, types: Set[str]) -> Iterator[dict[str, Any]]:
    """Yield the JSON-LD nodes at or below ``node`` whose ``@type`` names one of ``types``."""
    if isinstance(node, list):
        for item in node:
            yield from _typed(item, types)
    elif isinstance(node, dict):
        kind = node.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if not types.isdisjoint(k for k in kinds if isinstance(k, str)):
            yield node
        yield from _typed(node.get("@graph"), types)


def json_ld(page: "BeautifulSoup", types: Set[str]) -> list[dict[str, Any]]:
    """
    Return the page's JSON-LD nodes whose ``@type`` names one of ``types``, in page order.

    A node may head a script, sit in a top-level array, or sit in an ``@graph``, and its ``@type``
    may be a list (JSON-LD 1.1, sections 3.5, 4.9, and 9). A script that does not parse is skipped,
    so the page's other nodes stay readable.
    """
    nodes: list[dict[str, Any]] = []
    for script in page.find_all("script", type="application/ld+json"):
        with suppress(ValueError):
            nodes.extend(_typed(json.loads(script.get_text()), types))
    return nodes


def json_list(payload: Json, key: str | None = None) -> list[Any]:
    """
    Return ``payload[key]``, or ``payload`` itself if ``key`` is None, checking that it is a list.

    Raises:
        KeyError: ``payload`` lacks ``key``.
        TypeError: The value is not a list, or ``payload`` is not a dict.
    """
    value = payload if key is None else payload[key]
    if not isinstance(value, list):
        raise TypeError(f"{key or 'the response'} is a {type(value).__name__}, not a list")
    return value


def json_page(payload: Json, key: str, total: str) -> tuple[list[Any], int]:
    """
    Return a page's ``payload[key]`` list and the count of all matches in ``payload[total]``.

    Raises:
        KeyError: ``payload`` lacks ``key`` or ``total``.
        TypeError: ``payload[key]`` is not a list, ``payload[total]`` is not a number,
            or ``payload`` is not a dict.
    """
    count = finite(payload[total])
    if count is None:
        raise TypeError(f"{total} {payload[total]!r} is not a number")
    return json_list(payload, key), int(count)


def parse_postings(
    items: list[Any], parse: Callable[[Any], JobDict], *, site: str
) -> list[JobDict]:
    """
    Parse each item of a site's posting list, skipping one that ``parse`` rejects.

    ``parse`` raises one of ``UNREADABLE`` for a malformed item, which is left out of the result
    and logged as a warning.
    """
    # The site's own logger, so a handler set on one site still sees its warnings.
    logger = logging.getLogger(f"jobrake.sites.{site}")
    jobs = []
    for item in items:
        try:
            jobs.append(parse(item))
        except UNREADABLE as error:
            logger.warning("skipping malformed %s posting: %r", site_name(site), error)
    return jobs


def nothing_read(where: str, reported: str) -> Stopped:
    """Return the error for a search whose site reports matches but sends none jobrake can read."""
    return Stopped(
        f"{where} reported {reported} but sent none jobrake can read, likely a change to the site. "
        "Run the search again, and update jobrake if that does not help"
    )


async def offset_pages[T](
    read: Callable[[int], Awaitable[tuple[list[T], int]]],
    parse: Callable[[T], JobDict],
    *,
    site: str,
    where: str | None = None,
) -> AsyncGenerator[tuple[list[JobDict], int]]:
    """
    Yield each page of a search paged by offset, with the site's count of matches, for ``collect``.

    ``read`` returns the cards at an offset and the count of all matches, and ``parse`` builds a
    record from a card. The pages end at the count or at an empty page, and an empty page before
    the count logs a warning, because a site's count can include postings it does not send.
    ``where`` names the site and board in messages, and defaults to the site's name.

    Raises:
        Stopped: ``read`` raised it, or the site reported matches and sent none jobrake can read.
    """
    offset = 0  # cards the site has sent, malformed ones included
    found = False
    while True:
        cards, total = await read(offset)
        if not cards:
            break
        offset += len(cards)
        jobs = parse_postings(cards, parse, site=site)
        found = found or bool(jobs)
        # A posting released between two requests shifts the cards, so a page can repeat one.
        yield jobs, total
        if offset >= total:
            break
    where = where or site_name(site)
    if total > 0 and not found:
        raise nothing_read(where, f"{total} postings")
    if offset < total:
        logging.getLogger(f"jobrake.sites.{site}").warning(
            "%s reported %d postings but sent %d", where, total, offset
        )


async def collect(
    site: str, pages: AsyncGenerator[tuple[list[JobDict], int]], results: int
) -> list[JobDict]:
    """
    Gather a search's pages into at most ``results`` postings, in the site's order.

    ``pages`` yields each page's postings with the count the site can serve for the search, and
    ends when the site has no more. ``collect`` stops asking for pages once it has ``results``
    postings, so code after the generator's last ``yield`` runs only when the site ran out first.
    A posting repeated on a later page is kept once, and each page logs a progress record.

    Raises:
        Stopped: ``pages`` raised it. ``partial`` holds the postings collected before that, and
            the message counts them.
    """
    logger = logging.getLogger(f"jobrake.sites.{site}")
    jobs: dict[str, JobDict] = {}
    try:
        async for page, total in pages:
            for job in page:
                jobs.setdefault(job["id"], job)
            report_progress(logger, f"{site} search", len(jobs), min(results, total))
            if len(jobs) >= results:
                break
    except Stopped as stopped:
        count = f"{len(jobs)} {'posting' if len(jobs) == 1 else 'postings'}"
        kept = f". Kept the {count} collected" if jobs else ""
        raise Stopped(f"{stopped}{kept}", partial=list(jobs.values())) from stopped
    finally:
        await pages.aclose()
    return list(jobs.values())[:results]

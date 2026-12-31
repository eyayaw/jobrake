"""Shared detail-fetching loop and ``postings_of`` factory for sites with per-posting endpoints."""

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from jobrake import cache
from jobrake.fetchkit import Fetcher
from jobrake.models import IDENTITY_FIELDS, JobDict, Stopped, make_job
from jobrake.sites.responses import UNREADABLE, RateLimited
from jobrake.utils import Checked, bare_host, checked, report_progress, site_name, split_url

# A site's reader of the posting at a card's URL: the posting's fields, or None when the site
# reports the posting gone. It raises Stopped for a posting it could not read, as RateLimited
# when the site's rate limit refused it. It sees only the URL, so its fields are the same for every
# card of the posting and can be cached. If the fields include a url, it is the posting's own
# address, and a field set to None is one the posting lacks.
type Reader = Callable[[Fetcher, str], Awaitable[dict[str, Any] | None]]

# A site can refuse one posting and serve the next, so a rate-limited posting is skipped and the
# reads go on. This many in a row, in the order the reads finish, end the reads: by then the site
# is likely refusing the caller, and each further posting would spend its retries for nothing.
RATE_LIMITED_RUN = 3


class _Halt(Exception):
    """Raised by a worker to end the reads: its task group then cancels the other workers."""


def _values(record: JobDict) -> dict[str, Any]:
    """Return the fields a posting has a value for, without its identity."""
    # make_job set a field the posting lacks to None or [], or left it out of the record.
    return {
        name: value
        for name, value in record.items()
        if name not in IDENTITY_FIELDS and value not in (None, [])
    }


def _merge(card: JobDict, record: JobDict) -> JobDict:
    # The card keeps its identity, and the posting's record wins wherever it has a value.
    kept = _values(record)
    if "site_data" in kept:
        # site_data holds separate fields, so the record's keys join the card's.
        kept["site_data"] = card.get("site_data", {}) | kept["site_data"]
    return make_job(**(card | kept))


async def _posting(fetcher: Fetcher, card: JobDict, read: Reader) -> JobDict | None:
    """
    Read a card's posting as a record of its own and cache it, or return None for a gone posting.

    The card gives the record its ``site`` and ``id``, and its ``url`` when the reader gives none.
    Every other field is the posting's, so a cached record and a fresh one are the same.

    Raises:
        Stopped: The posting could not be read, or none of its fields has a value.
    """
    fields = await read(fetcher, card["url"])
    if fields is None:
        return None
    given = {name: value for name, value in fields.items() if value is not None}
    identity = {"site": card["site"], "id": card["id"]}
    try:
        record = make_job(**({"url": card["url"]} | given | identity))
    except UNREADABLE as error:
        raise Stopped(f"the posting's fields are malformed: {error!r}") from None
    if not _values(record):
        raise Stopped("the site sent a posting with no fields jobrake reads, likely an API change")
    cache.CACHE.put([record])
    return record


async def _read_each(
    fetcher: Fetcher, cards: list[JobDict], read: Reader, workers: int
) -> dict[str, JobDict | None]:
    """
    Map each card's ID to its posting's record, or to None for a gone posting.

    The cards are one site's. Cards of one posting share the read of the first, and a cached
    posting costs no request. A failed read is logged and left out, and ``RATE_LIMITED_RUN``
    rate-limited reads in a row end the reads with a warning.
    ``workers`` postings are read at a time, in the cards' order.
    """
    if not cards:
        return {}
    site = cards[0]["site"]
    logger = logging.getLogger(f"jobrake.sites.{site}")
    unique: dict[str, JobDict] = {}
    for card in cards:
        unique.setdefault(card["id"], card)
    found: dict[str, JobDict | None] = dict(cache.CACHE.get(site, unique))
    done = len(found)
    report_progress(logger, f"{site} details", done, len(unique))
    # Every worker takes from one queue, so each posting is read once.
    pending = deque(card for posting, card in unique.items() if posting not in found)
    limited = 0  # rate-limited reads in a row

    async def work() -> None:
        nonlocal done, limited
        while pending:
            card = pending.popleft()
            try:
                found[card["id"]] = await _posting(fetcher, card, read)
                limited = 0
            except Stopped as error:
                logger.warning("skipping posting %s: %s", card["url"], error)
                limited = limited + 1 if isinstance(error, RateLimited) else 0
            done += 1
            report_progress(logger, f"{site} details", done, len(unique))
            if limited >= RATE_LIMITED_RUN:
                # No worker takes another posting, and the group cancels the reads in flight.
                pending.clear()
                raise _Halt

    try:
        # The group cancels the other workers on the first error and awaits them all,
        # through a repeated cancellation, so none outlives the caller's transport.
        async with asyncio.TaskGroup() as group:
            for _ in range(workers):
                group.create_task(work())
    except ExceptionGroup as errors:
        # Only a run of rate limits ends the reads quietly. An exception from the caller's
        # fetcher propagates as itself.
        _, others = errors.split(_Halt)
        if others:
            raise others.exceptions[0] from None
        logger.warning(
            "reading %s postings stopped at %d of %d: %d in a row were rate limited, so the site "
            "is likely refusing this IP for now. Wait a while, then rerun to fill in the rest",
            site_name(site),
            len(found),
            len(unique),
            RATE_LIMITED_RUN,
        )
    return found


async def fill_details(
    fetcher: Fetcher,
    cards: list[JobDict],
    read: Reader,
    *,
    workers: int = 1,
    retryable: bool = True,
) -> list[JobDict]:
    """
    Fill each card with its posting's record, reading ``workers`` postings at a time.

    The record wins wherever it has a value, and the card keeps its ``site``, ``id``, and ``url``.
    A posting the site reports gone keeps its card, and a cached posting costs no request.
    ``retryable`` says whether the site exports ``postings``, which can retry an unread posting
    on its own.

    Raises:
        Stopped: A posting could not be read. ``partial`` holds every card, filled where its read
            succeeded, and ``failed`` the URLs of the cards whose read failed when ``retryable``.
    """
    found = await _read_each(fetcher, cards, read, workers)
    filled = [_merge(card, record) if (record := found.get(card["id"])) else card for card in cards]
    if failed := [card["url"] for card in cards if card["id"] not in found]:
        if retryable:
            urls = "its URL" if len(failed) == 1 else "their URLs"
            action = f"Pass {urls} to 'postings' to retry"
        else:
            action = "Rerun the search to retry (cached postings will not be refetched)"
        raise Stopped(
            f"{site_name(cards[0]['site'])} could not fetch details for {len(failed)} of "
            f"{len(cards)} postings. {action}",
            partial=filled,
            failed=failed if retryable else [],
        )
    return filled


def posting_path(reference: str, domain: str) -> str:
    """Return the path for HTTP(S) on the bare domain or its www host, else an empty string."""
    parts = split_url(reference)
    if bare_host(parts) in (domain, f"www.{domain}"):
        return parts.path
    return ""


def readable_url(card: Callable[[str], JobDict], posting_id: object, url: str) -> str:
    """
    Return a search card's URL when the site's ``card`` reads it back unchanged, as that posting.

    ``postings`` and a details search fetch a posting from its URL, so a URL that ``card`` refuses
    or reads as another posting would leave the card unfillable. The URL must also come back
    unchanged, as ``urlsplit`` drops a tab or newline the record would keep.

    Raises:
        TypeError: ``card`` refuses the URL, or reads another posting ID or URL from it.
    """
    try:
        named = card(url)
    except ValueError:
        same = False
    else:
        same = named["id"] == posting_id and named["url"] == url
    if not same:
        raise TypeError(f"{url!r} does not read back as posting {posting_id!r}")
    return url


def postings_of(
    card: Callable[[str], JobDict],
    read: Reader,
    *,
    workers: int = 1,
    help_text: str = "posting URLs",
) -> Checked[[Fetcher, list[str]], dict[str, JobDict | None]]:
    """
    Build a site's ``postings`` from its ``card`` and its reader.

    ``workers`` postings are read at a time, and ``help_text`` names the references in the CLI
    help.
    """

    async def postings(
        fetcher: Fetcher, references: Annotated[list[str], help_text]
    ) -> dict[str, JobDict | None]:
        """
        Fetch known postings, reusing any that are cached.

        The result is keyed by the references given, and references naming one posting share one
        record, read from the first of them. The site's ``card`` reads each reference as the card
        it names, before the first request. A reference maps to ``None`` when the site reports its
        posting gone. A posting that was not read has no key, and a warning says why.

        Raises:
            ValueError: ``card`` refused a reference. Nothing is fetched in that case.
        """
        cards = {reference: card(reference) for reference in references}
        found = await _read_each(fetcher, list(cards.values()), read, workers)
        return {
            reference: found[named["id"]]
            for reference, named in cards.items()
            if named["id"] in found
        }

    def _readable(*, references: list[str]) -> None:
        # So postings.check refuses every reference the call would.
        for reference in references:
            card(reference)

    # Checked names a function's site after its module.
    postings.__module__ = card.__module__
    return checked(validator=_readable)(postings)

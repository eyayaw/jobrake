"""Search an employer's iCIMS career portal."""

import functools
import logging
import re
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlencode, urljoin

from jobrake.fetchkit import Fetcher
from jobrake.models import JobDict, Stopped, employment_type, make_job
from jobrake.sites.postings import fill_details, postings_of
from jobrake.sites.responses import collect, failure, json_ld, parse_postings, read_html
from jobrake.utils import (
    HOST_LABEL,
    as_dict,
    as_str,
    checked,
    html_text,
    parse_html,
    split_url,
)

if TYPE_CHECKING:
    from bs4 import BeautifulSoup, Tag

logger = logging.getLogger(__name__)

EXAMPLE_BOARD = "https://main-princeton.icims.com"
EXAMPLE_POSTING = f"{EXAMPLE_BOARD}/jobs/23591/sr.-business-intelligence-analyst/job"

# A portal lives at https://<portal>.icims.com, such as main-princeton. A page includes its content
# only with in_iframe=1. Without it the page is the employer's wrapper, whose iframe loads the
# same address with in_iframe=1 (measured 2026-11-23 on four portals).
_HOST = re.compile(rf"({HOST_LABEL})\.icims\.com")
_IN_IFRAME = {"in_iframe": 1}
# A posting's page is /jobs/<id>/<title slug>/job. The portal ignores the slug: /jobs/10927/job
# and /jobs/10927/wrong-slug/job served the same posting (measured 2026-11-23 on USU's portal).
# A slug of dots is refused, because a client resolves /jobs/10927/../job to another address.
_POSTING_PATH = re.compile(r"/jobs/([0-9]+)(/(?!\.\.?/)[^/]+)?/job/?")
_PAGE_OF = re.compile(r"Page\s+([0-9]+)\s+of\s+([0-9]+)")
# Each employer chooses and labels its own card fields. The four portals read on 2026-11-23 all
# kept iCIMS's label for a posting's places, in the singular on one of them. Princeton's cards
# had no field for places on 2026-12-03.
_PLACES_LABEL = re.compile(r"Job Locations?")
# iCIMS fills a JSON-LD value the employer left empty with this text, as in
# hiringOrganization.name on USU's portal and streetAddress on BrightSpring's (2026-11-23).
_UNAVAILABLE = "UNAVAILABLE"


def _portal(url: str) -> tuple[str, str, str]:
    """
    Split a URL on an iCIMS portal into the portal's name, its origin, and the URL's path.

    Raises:
        ValueError: ``url`` is not on a host of ``icims.com``, or names a port or credentials.
    """
    parts = split_url(url)
    host = (parts.hostname or "").lower()
    # The requests go to the host alone, so an authority with more, such as a port, is refused.
    bare = parts.scheme in {"http", "https"} and parts.netloc.lower() == host
    if not (bare and (portal := _HOST.fullmatch(host))):
        raise ValueError(f"{url!r} is not on an iCIMS portal")
    return portal[1], f"https://{host}", parts.path


def _text(tag: "Tag") -> str:
    return " ".join(tag.get_text().split())


def _card_places(item: "Tag") -> list[dict[str, str]]:
    """
    Name a search card's places from its field labeled ``Job Locations`` or ``Job Location``.

    The field sits in the card's header or among its other fields, and joins several places
    with `` | ``. A card without that field has no places.
    """
    fields = [(label, label.find_next_sibling("dd")) for label in item.select("dt")]
    fields += [
        (label, label.find_next_sibling("span")) for label in item.select(".header .field-label")
    ]
    for label, value in fields:
        if value is not None and _PLACES_LABEL.fullmatch(_text(label)):
            return [{"name": name} for name in _text(value).split(" | ")]
    return []


def _parse_card(item: "Tag", origin: str) -> JobDict:
    """
    Build a record from one ``li.iCIMS_JobCardItem`` of a search page on the portal at ``origin``.

    Raises:
        TypeError: The card has no link.
        ValueError: The card's link is not a posting URL on a portal.
    """
    link = item.select_one("a.iCIMS_Anchor[href]")
    if link is None:
        raise TypeError("the card has no posting link")
    title = link.select_one("h3")
    fields = {"title": _text(title) if title else None, "locations": _card_places(item)}
    return make_job(**card(urljoin(origin, str(link["href"]))) | fields)


def _parse_page(page: "BeautifulSoup") -> tuple[list["Tag"], int, int]:
    """
    Return a search page's cards, its page number, and the search's page count.

    The portal reports no count of postings, only ``Search Results Page 1 of 10``. A page without
    that header and without cards is page 0 of 0: a search that matched nothing, or a page past
    the last one.

    Raises:
        TypeError: The page is not a portal's search page, or its cards come without the page
            count.
    """
    if page.select_one(".iCIMS_ListingsPage") is None:
        raise TypeError("the page is not an iCIMS search page")
    cards = page.select("li.iCIMS_JobCardItem")
    header = page.select_one(".iCIMS_SearchResultsHeader")
    if header and (count := _PAGE_OF.search(_text(header))):
        return cards, int(count[1]), int(count[2])
    if cards:
        raise TypeError("the search page does not say which page of how many it is")
    return [], 0, 0


async def _pages(
    fetcher: Fetcher, board: str, query: str
) -> AsyncGenerator[tuple[list[JobDict], int]]:
    """
    Yield each page's cards with the search's count of postings, estimated until the last page.

    The portal reports pages, not postings, and the employer sets the page size. The count is
    the page count times the first page's size until the last page, where it is the cards sent.

    Raises:
        Stopped: The portal does not exist, a request failed, a page is unreadable, or a page
            came back empty or out of order before the last one.
    """
    _, origin, _ = _portal(board)
    params = {"ss": 1, **_IN_IFRAME} | ({"searchKeyword": query} if query else {})
    # A page had 20 cards on USU's portal and 50 on two others (measured 2026-11-23).
    parse = functools.partial(_parse_card, origin=origin)
    read, size, pages, sent = 0, 0, 0, 0
    while True:
        # The pager's own links drop the keyword, but a URL with both pages a keyword search
        # without a session (measured 2026-11-23 on USU's portal).
        result = await fetcher.fetch(f"{origin}/jobs/search?{urlencode(params | {'pr': read})}")
        # A portal that served a page exists, so a later 404 is a failed request.
        if result.status == 404 and not read:
            raise Stopped(
                f"iCIMS has no portal at {board!r}. Copy the URL of the employer's job search "
                f"page, such as {EXAMPLE_BOARD}/jobs/search"
            )
        cards, number, count = read_html(result, _parse_page, site="icims")
        if not (cards or count or read):
            return
        if not cards or number != read + 1:
            got = f"page {number}" if cards else "an empty page"
            raise Stopped(
                f"iCIMS portal {origin} reported {pages or count} pages but sent {got} for page "
                f"{read + 1}, so the result may be incomplete. Postings may have closed during "
                "the search; try running it again"
            )
        read, pages, size, sent = number, count, size or len(cards), sent + len(cards)
        last = read >= pages
        yield parse_postings(cards, parse, site="icims"), sent if last else pages * size
        if last:
            return


def _given(value: object) -> str | None:
    """Return a JSON-LD string, or None for the text iCIMS puts in place of a missing value."""
    text = as_str(value)
    return None if text is None or text.strip() == _UNAVAILABLE else text


def _parse_posting(posting: dict[str, Any]) -> dict[str, Any]:
    """
    Extract a posting's fields from its page's schema.org ``JobPosting``.

    ``company`` is the page's ``hiringOrganization``, which names the employer on some portals
    and one of its business units on others. ``validThrough`` is left out.
    """
    # validThrough was datePosted plus one year on the five postings read on 2026-11-23, on four
    # portals, so it says nothing about when a posting closes.
    organization = as_dict(posting.get("hiringOrganization"))
    # One address per place, in the order of the search card's places. A JSON-LD property with
    # one value may hold it without a list.
    places = posting.get("jobLocation")
    addresses = [
        as_dict(as_dict(place).get("address"))
        for place in (places if isinstance(places, list) else [places])
    ]
    return {
        "title": _given(posting.get("title")),
        "company": _given(organization.get("name")),
        "company_url": _given(organization.get("sameAs")),
        "locations": [
            {
                "city": _given(address.get("addressLocality")),
                "region": _given(address.get("addressRegion")),
                "country_code": _given(address.get("addressCountry")),
            }
            for address in addresses
        ],
        "description": html_text(_given(posting.get("description")) or ""),
        "employment_type": employment_type(_given(posting.get("employmentType"))),
        "posted_at": _given(posting.get("datePosted")),
        "site_data": {"category": _given(posting.get("occupationalCategory"))},
    }


async def _posting_fields(fetcher: Fetcher, url: str) -> dict[str, Any] | None:
    """
    Fetch the posting at a URL and read its page, or None when the portal reports it gone.

    A closed or unknown posting ID answers 410 with a search page of other postings.
    """
    result = await fetcher.fetch(f"{url}?{urlencode(_IN_IFRAME)}")
    if result.status == 410:
        return None
    if reason := failure(result):
        raise Stopped(f"iCIMS request for {url} failed: {reason}")
    posting = next(iter(json_ld(parse_html(result.text), {"JobPosting"})), None)
    if posting is None:
        raise Stopped(
            f"iCIMS served {url} without its posting data, so the portal may be under "
            "maintenance or its markup changed. Try again later"
        )
    return _parse_posting(posting)


def _validate(*, board: str, **_: object) -> None:
    try:
        _portal(board)
    except ValueError:
        raise ValueError(
            f"board {board!r} is not an iCIMS portal URL. Pass the address a visitor sees, "
            f"https://<portal>.icims.com, such as {EXAMPLE_BOARD}"
        ) from None


@checked(validator=_validate)
async def search(
    fetcher: Fetcher,
    *,
    board: Annotated[str, f"employer's portal URL, e.g., {EXAMPLE_BOARD}"],
    query: Annotated[str, "job title or keywords"] = "",
    results: Annotated[int, "maximum number of postings"] = 100,
    details: Annotated[bool, "fetch each posting for its description and other details"] = False,
) -> list[JobDict]:
    """
    Search one employer's iCIMS portal.

    ``board`` is the address of the portal or of any page on it, such as
    ``https://main-princeton.icims.com``. ``query=""`` lists every posting. A card has only a
    title and, where the employer keeps the label ``Job Locations``, its places, so ``details``
    hydrates each posting with one more request.

    Raises:
        ValueError: ``board`` is not an iCIMS portal URL.
    """
    logger.info("searching iCIMS portal %s for %r", _portal(board)[1], query)
    jobs = await collect("icims", _pages(fetcher, board, query.strip()), results)
    return await fill_details(fetcher, jobs, _posting_fields) if details else jobs


def card(reference: str) -> JobDict:
    """
    Read an iCIMS posting URL as the card it names, for ``postings`` and ``identify``.

    The ID joins the portal's name and the posting's number, as in ``main-princeton:23591``, because
    a number is unique only within a portal. The URL keeps its title slug and drops its query.

    Raises:
        ValueError: The reference is not a posting URL on an iCIMS portal.
    """
    try:
        portal, origin, path = _portal(reference)
    except ValueError:
        match = None
    else:
        match = _POSTING_PATH.fullmatch(path)
    if match is None:
        raise ValueError(
            f"{reference!r} is not an iCIMS posting URL. Pass a record's url, such as "
            f"{EXAMPLE_POSTING}"
        )
    posting_id, slug = match.groups(default="")
    return make_job(
        site="icims", id=f"{portal}:{posting_id}", url=f"{origin}/jobs/{posting_id}{slug}/job"
    )


postings = postings_of(card, _posting_fields)


__all__ = ["postings", "search"]

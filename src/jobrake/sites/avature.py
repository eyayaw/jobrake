"""Search an employer's Avature career portal."""

import functools
import logging
import re
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Annotated, Any, NamedTuple
from urllib.parse import parse_qs, quote, urljoin

from jobrake.fetchkit import Fetcher
from jobrake.models import JobDict, Stopped, employment_type, make_job
from jobrake.sites.postings import fill_details, postings_of
from jobrake.sites.responses import collect, failure, json_ld, offset_pages, read_html
from jobrake.utils import (
    HOST_LABEL,
    as_dict,
    as_str,
    checked,
    has_dot_segment,
    html_text,
    split_url,
)

if TYPE_CHECKING:
    from bs4 import BeautifulSoup, Tag

logger = logging.getLogger(__name__)

EXAMPLE_BOARD = "https://bloomberg.avature.net/careers"
EXAMPLE_POSTING = f"{EXAMPLE_BOARD}/JobDetail/Senior-Quant-Analyst-Trading-Decision-Tools/46409"

# A portal lives at https://<tenant>.avature.net/<portal>, with a locale before the portal's name
# on some tenants, as in /en_US/careers (measured 2026-11-23 on six portals). An employer's own
# domain is an alias of its tenant's host, which answers 301 to that domain: ecb.avature.net to
# talent.ecb.europa.eu, and likewise for Macquarie and Siemens (measured 2026-12-03).
_HOST = re.compile(rf"({HOST_LABEL})\.avature\.net")
_PORTAL_PATH = re.compile(r"((?:/[a-z]{2}_[A-Z]{2})?/[A-Za-z0-9_-]+)(/.*)?")
# A posting's page is /JobDetail/<title slug>/<id>, and search pages also link /JobDetail/<id>
# (Siemens) and /JobDetail?jobId=<id> (Macquarie). All three served one Bloomberg posting. Maximus
# names the page Job-Description, and its /JobDetail/<id> answers 404 (measured 2026-11-23).
_POSTING_PATH = re.compile(r"(/(?:JobDetail|Job-Description)(?:/[^/]+)?)/([0-9]+)/?")
_POSTING_PAGES = {"JobDetail", "Job-Description"}
# A search page counts its results as "1-12 of 317 results", "Showing 1-10 of 12 results", or
# "2 results" when one page holds them all. A large portal stops counting at "999+".
_COUNT = re.compile(r"\D*(?:[0-9]+\s*-\s*[0-9]+\D+)?([0-9]+)(\+?)\D+")
# A portal pages its search by jobOffset or by folderOffset, and its page size is fixed: no
# portal honored a RecordsPerPage of 50 or 100 (measured 2026-11-23 on five portals). The page's
# feed link names the kind, as in SearchJobs/feed/?folderRecordsPerPage=6& on Siemens' portal.
_OFFSET_KIND = re.compile(r"[?&](job|folder)RecordsPerPage=")


class _Address(NamedTuple):
    tenant: str
    origin: str  # https://<tenant>.avature.net
    portal: str  # the portal's path, such as /careers or /en_US/careers
    page: str  # the path after the portal's
    query: str


def _address(url: str) -> _Address:
    """
    Split a URL on an Avature portal.

    Raises:
        ValueError: ``url`` is not on a host of ``avature.net``, names a port or credentials,
            has no portal in its path, or has a dot-segment there.
    """
    parts = split_url(url)
    host = (parts.hostname or "").lower()
    # The requests go to the host alone, so an authority with more, such as a port, is refused.
    bare = parts.scheme in {"http", "https"} and parts.netloc.lower() == host
    # A client resolves /careers/../jobs to /jobs, another portal than the path's first segment.
    dotted = has_dot_segment(parts.path)
    path = _PORTAL_PATH.fullmatch(parts.path)
    if not (bare and path and not dotted and (tenant := _HOST.fullmatch(host))):
        raise ValueError(f"{url!r} is not on an Avature portal")
    return _Address(tenant[1], f"https://{host}", path[1], path[2] or "", parts.query)


def _text(tag: "Tag") -> str:
    return " ".join(tag.get_text().split())


def _parse_card(found: tuple["Tag", str], origin: str) -> JobDict:
    """
    Build a record from a search page's card and the address that served the page.

    A portal behind an employer's domain links its postings on that domain. The record's URL is
    the same path on the tenant's host at ``origin``, which redirects there.

    Raises:
        TypeError: The card has no title link.
        ValueError: The card's link is on another host than its page, or is not a posting URL.
    """
    item, served = found
    link = item.select_one("h3 a[href]")
    if link is None:
        raise TypeError("the card has no posting link")
    href = split_url(urljoin(served, str(link["href"])))
    if href.hostname != split_url(served).hostname:
        raise ValueError(f"the card links to {href.hostname}, not to its portal")
    place = item.select_one(".list-item-location")
    # Siemens' portal splits a place into parts with separators of their own, which read as
    # "Phoenix , Arizona , United States of America".
    places = [{"name": _text(place).replace(" ,", ",")}] if place else []
    query = f"?{href.query}" if href.query else ""
    named = card(f"{origin}{href.path}{query}")
    return make_job(**named | {"title": _text(link), "locations": places})


def _parse_page(page: "BeautifulSoup") -> tuple[list["Tag"], int, bool, str]:
    """
    Return a search page's cards, its count of results, whether more exist, and its offset kind.

    A search that matched nothing, and a page past the last one, hold a card that says
    ``No jobs found`` in place of a posting, and may show no count.

    Raises:
        TypeError: The page is not a portal's search page, does not name its offset parameter, or
            its cards come without a count.
    """
    if page.select_one('meta[name="avature.portal.page"][content="SearchJobs"]') is None:
        raise TypeError("the page is not an Avature search page")
    feed = page.select_one('link[type="application/rss+xml"][href]')
    kind = _OFFSET_KIND.search(str(feed["href"])) if feed else None
    if kind is None:
        raise TypeError("the search page does not name its offset parameter")
    # Avature's own portal marks its cards article--jobs.
    cards = [
        item
        for item in page.select("article.article--result, article.article--jobs")
        if item.select_one("h3 a[href]")
    ]
    legend = page.select_one(".list-controls__legend, .list-controls__text__legend")
    if legend and (count := _COUNT.fullmatch(_text(legend))):
        return cards, int(count[1]), bool(count[2]), kind[1]
    if cards:
        raise TypeError("the search page does not count its results")
    return [], 0, False, kind[1]


def _pages(
    fetcher: Fetcher, portal: _Address, query: str
) -> AsyncGenerator[tuple[list[JobDict], int]]:
    """
    Yield each page of a portal's search with its count of results, for ``collect``.

    Raises:
        Stopped: The portal does not exist, a request failed, a page is unreadable, or an empty
            page came before the count.
    """
    home = f"{portal.origin}{portal.portal}"
    # The keyword is a path segment: SearchJobs/analyst cut Bloomberg's 317 postings to 49
    # (measured 2026-11-23 on five portals).
    search, kind = f"{home}/SearchJobs/{quote(query, safe='')}", ""
    total, capped = 0, False

    async def read(offset: int) -> tuple[list[tuple["Tag", str]], int]:
        nonlocal search, kind, total, capped
        result = await fetcher.fetch(f"{search}?{kind}Offset={offset}" if offset else search)
        # A portal that served a page exists, so a later 404 is a failed request.
        if result.status == 404 and not offset:
            raise Stopped(
                f"Avature has no portal at {home!r}. Copy the URL of the employer's job search "
                f"page, such as {EXAMPLE_BOARD}/SearchJobs"
            )
        cards, count, more, kind = read_html(result, _parse_page, site="avature")
        # Later pages go to the address that served this one, so a tenant's host that redirects
        # to the employer's domain is asked once.
        search = result.url.partition("?")[0]
        # An empty page may show no count, and the last one shown still stands.
        if count:
            total, capped = count, more
        # "999+" is a lower bound: Siemens' portal sent cards at offset 1,200 (measured
        # 2026-11-23). The search then ends at the first empty page past that bound.
        reach = offset + len(cards) + bool(cards)
        return [(item, result.url) for item in cards], max(total, reach) if capped else total

    parse = functools.partial(_parse_card, origin=portal.origin)
    return offset_pages(read, parse, site="avature", where=f"Avature portal {home}")


def _description(page: "BeautifulSoup") -> str:
    """
    Join the text of a posting page's detail sections, without Avature's labeled fields.

    Each employer names those fields itself, such as ``Location`` or ``Posted since``, and the
    text a section leaves for screen readers is dropped with them. Facts an employer lays out its
    own way, as the ECB's ``General Information`` block does, stay in the text.
    """
    sections = page.select("article.article--details")
    for section in sections:
        extras = section.select(
            ".article__content__view__field:has(.article__content__view__field__label), "
            ".visibility--hidden--visually"
        )
        for extra in extras:
            if not extra.decomposed:  # inside a field removed earlier in this loop
                extra.decompose()
    return "\n".join(filter(None, (html_text(str(section)) for section in sections)))


def _parse_posting(page: "BeautifulSoup") -> dict[str, Any]:
    """
    Extract a posting's fields from its page.

    The title and the employer's name come from the page's Open Graph tags and the description
    from its detail sections. A page with a schema.org ``JobPosting`` fills what those lack, and
    gives the date, the employment type, and the place.

    Raises:
        TypeError: The page is not a portal's posting page.
        Stopped: The page has no description.
    """
    kind = page.select_one('meta[name="avature.portal.page"]')
    if kind is None or kind.get("content") not in _POSTING_PAGES:
        raise TypeError("the page is not an Avature posting page")

    def meta(name: str) -> str | None:
        tag = page.select_one(f'meta[property="og:{name}"]')
        return (str(tag.get("content", "")).strip() or None) if tag else None

    # Of the six portals read on 2026-11-23, only Maximus' page had a JobPosting, and it had
    # neither the Open Graph tags nor the detail sections.
    posting = next(iter(json_ld(page, {"JobPosting"})), {})
    description = _description(page) or html_text(as_str(posting.get("description")) or "")
    if not description:
        # Bloomberg's portal answered a posting its search no longer listed with the page's
        # frame: the title and the apply button, without a detail section (measured 2026-12-07 on
        # one posting). A renamed section would look the same, so the read fails either way.
        raise Stopped(
            "its page has no description, which can happen when the posting has closed. "
            "Open the URL in a browser to check"
        )
    address = as_dict(as_dict(posting.get("jobLocation")).get("address"))
    organization = as_dict(posting.get("hiringOrganization"))
    return {
        "title": meta("title") or as_str(posting.get("title")),
        "company": meta("site_name") or as_str(organization.get("name")),
        "locations": [
            {
                "city": as_str(address.get("addressLocality")),
                "region": as_str(address.get("addressRegion")),
                "country_code": as_str(address.get("addressCountry")),
            }
        ],
        "description": description,
        "employment_type": employment_type(as_str(posting.get("employmentType"))),
        "posted_at": as_str(posting.get("datePosted")),
    }


async def _posting_fields(fetcher: Fetcher, url: str) -> dict[str, Any] | None:
    """
    Fetch the posting at a URL and read its page, or None when the portal reports it gone.

    A closed or unknown posting ID redirects to the portal's ``Error`` page, which answers 403.
    """
    result = await fetcher.fetch(url)
    # Measured 2026-11-23 on Bloomberg's and Macquarie's portals: a closed ID and one that never
    # existed both answered 302 to {portal}/Error, and that page 403.
    if result.status == 403 and split_url(result.url).path.endswith("/Error"):
        return None
    if reason := failure(result):
        raise Stopped(f"Avature request for {url} failed: {reason}")
    return read_html(result, _parse_posting, site="avature")


def _validate(*, board: str, query: str, **_: object) -> None:
    try:
        _address(board)
    except ValueError:
        raise ValueError(
            f"board {board!r} is not an Avature portal URL. Pass the portal's address on "
            f"avature.net, https://<tenant>.avature.net/<portal>, such as {EXAMPLE_BOARD}. A "
            "career site on the employer's own domain names its avature.net host in the Sitemap "
            "lines of its robots.txt"
        ) from None
    if query.strip() in {".", ".."}:
        raise ValueError(
            f"query {query!r} cannot be searched on Avature, whose search address holds the "
            "query as a path segment. Search for a word instead"
        )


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
    Search one employer's Avature portal.

    ``board`` is the address of the portal or of any page on it, such as
    ``https://bloomberg.avature.net/careers``. ``query=""`` lists every posting. A card has only
    a title and, on some portals, a place, so ``details`` hydrates each posting with one more
    request.

    Raises:
        ValueError: ``board`` is not an Avature portal URL, or ``query`` is ``.`` or ``..``.
    """
    portal = _address(board)
    logger.info("searching Avature portal %s%s for %r", portal.origin, portal.portal, query)
    jobs = await collect("avature", _pages(fetcher, portal, query.strip()), results)
    return await fill_details(fetcher, jobs, _posting_fields) if details else jobs


def card(reference: str) -> JobDict:
    """
    Read an Avature posting URL as the card it names, for ``postings`` and ``identify``.

    The ID joins the tenant and the posting's number, as in ``bloomberg:46409``, because a number
    is unique only within a tenant. The URL keeps its form and drops any other query.

    Raises:
        ValueError: The reference is not a posting URL on an Avature portal.
    """
    refused = ValueError(
        f"{reference!r} is not an Avature posting URL. Pass a record's url, such as "
        f"{EXAMPLE_POSTING}"
    )
    try:
        at = _address(reference)
    except ValueError:
        raise refused from None
    if match := _POSTING_PATH.fullmatch(at.page):
        page, posting_id = f"{match[1]}/{match[2]}", match[2]
    else:
        posting_id = parse_qs(at.query).get("jobId", [""])[0]
        page = f"/JobDetail?jobId={posting_id}"
        if at.page.rstrip("/") != "/JobDetail" or not re.fullmatch("[0-9]+", posting_id):
            raise refused
    url = f"{at.origin}{at.portal}{page}"
    return make_job(site="avature", id=f"{at.tenant}:{posting_id}", url=url)


postings = postings_of(card, _posting_fields)


__all__ = ["postings", "search"]

"""Search an employer's SAP SuccessFactors career site."""

import functools
import logging
import re
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlencode, urljoin

from jobrake.fetchkit import Fetcher
from jobrake.models import JobDict, Stopped, make_job
from jobrake.sites.postings import fill_details
from jobrake.sites.responses import collect, offset_pages, read_html
from jobrake.utils import HOST_LABEL, checked, html_text, split_url

if TYPE_CHECKING:
    from bs4 import BeautifulSoup, Tag

logger = logging.getLogger(__name__)

EXAMPLE_BOARD = "https://careers.ey.com"

# SuccessFactors' Career Site Builder serves a career site on the employer's own domain, such as
# careers.ey.com. The domain is a DNS alias of <tenant>.jobs2web.com, but that host serves no
# pages: ey.jobs2web.com, carlsberg.jobs2web.com, and zf.jobs2web.com answered 302 to
# /deactivated-site/ (measured 2026-12-03). So no host name tells a career site from any other
# website, and only a page does: each one calls j2w.init, which Nestlé's and BAT's career sites,
# built another way, do not (measured 2026-11-23 on six SuccessFactors sites).
# No top-level domain starts with a digit, so a host whose last label does is an IP address in one
# of its number forms, such as 127.0.0.1 or 0x7f.0x1, and is refused.
_HOST = re.compile(rf"(?:{HOST_LABEL}\.)+[a-z](?:[a-z0-9-]{{0,61}}[a-z0-9])?")
_CAREER_SITE = re.compile(r"\bj2w\.init\(")
# A posting's page is /job/<title slug>/<id>/, behind a brand's name on a site with several
# brands: EY's site links /ey/, /sgv/, and /eylaw_at/ (measured 2026-11-23). A segment of dots
# is refused, because a client resolves /job/../1/ to another address.
_SEGMENT = r"(?!\.\.?/)[^/]+"
_POSTING_PATH = re.compile(rf"(?:/{_SEGMENT})?/job/{_SEGMENT}/([0-9]+)/?")
# A search page counts its results in a label of three numbers, the first and last result shown
# and the count, as in "Showing 1 to 10 of 87 Jobs" over tiles. A table writes a dash for "to",
# and the words follow the language of the visitor's session: EY's German page ended in
# "von 1165" (measured 2026-12-03).
_COUNT = re.compile(r"\D*[0-9]+\D+[0-9]+\D+([0-9]+)\D*")
# Java's Date.toString(), as in "Mon Nov 23 02:00:00 UTC 2026":
# https://docs.oracle.com/javase/8/docs/api/java/util/Date.html#toString--
_JAVA_DATE = re.compile(
    r"[A-Z][a-z]{2} ([A-Z][a-z]{2}) ([0-9]{2}) ([0-9]{2}:[0-9]{2}:[0-9]{2}) UTC ([0-9]{4})"
)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _origin(board: str) -> str:
    """
    Return the origin of the career site a URL is on, as ``https://<host>``.

    Raises:
        ValueError: ``board`` is not an HTTP or HTTPS URL, or names a port or credentials.
    """
    parts = split_url(board)
    host = (parts.hostname or "").lower()
    # The requests go to the host alone, so an authority with more, such as a port, is refused.
    bare = parts.scheme in {"http", "https"} and parts.netloc.lower() == host
    if not (bare and _HOST.fullmatch(host)):
        raise ValueError(
            f"board {board!r} is not a career site URL. Pass the address of the employer's "
            f"SuccessFactors career site, such as {EXAMPLE_BOARD}"
        )
    return f"https://{host}"


def _text(tag: "Tag") -> str:
    return " ".join(tag.get_text().split())


def _parse_card(item: "Tag", origin: str) -> JobDict:
    """
    Build a record from one table row or tile of a search page on the career site at ``origin``.

    The ID joins the site's host and the posting's number, as in ``careers.ey.com:1398273233``,
    because a number is unique only within a career site.

    Raises:
        TypeError: The card has no title link.
        ValueError: The card's link is not a posting URL on the career site.
    """
    # A card repeats its title link for each screen size.
    link = item.select_one("a.jobTitle-link[href]")
    if link is None:
        raise TypeError("the card has no posting link")
    url = urljoin(f"{origin}/", str(link["href"]))
    parts = split_url(url)
    posting = _POSTING_PATH.fullmatch(parts.path)
    if posting is None or f"{parts.scheme}://{parts.netloc}" != origin:
        raise ValueError(f"{url!r} is not a posting URL on {origin}")
    place = item.select_one("td.colLocation .jobLocation, .section-field.location > div")
    # A row names one place and counts the others in an element of its own, as in
    # "Berlin, BE, DE, 10117 <small>+1 more…</small>" on EY's and ZF's sites (2026-11-23).
    name = " ".join("".join(place.find_all(string=True, recursive=False)).split()) if place else ""
    return make_job(
        site="successfactors",
        id=f"{parts.hostname}:{posting[1]}",
        url=url,
        title=_text(link),
        locations=[{"name": name}],
    )


def _unknown(origin: str) -> str:
    return (
        f"{origin} has no SuccessFactors job search. Copy the address of the employer's career "
        f"site, whose job search is at /search/, as in {EXAMPLE_BOARD}/search/"
    )


def _parse_page(page: "BeautifulSoup", origin: str) -> tuple[list["Tag"], int]:
    """
    Return a search page's cards and its count of results.

    A search that matched nothing has no results, whatever its page lists: Carlsberg's site
    shows its ten most recent postings under the notice that nothing matched.

    Raises:
        Stopped: The page is not a career site's, or the site uses the newer search, which
            loads its cards from an address robots.txt disallows.
        TypeError: The page shows no count of its results.
    """
    if page.find("script", string=_CAREER_SITE) is None:
        raise Stopped(_unknown(origin))
    # Bombardier's site loads its cards from /services/recruiting/v1/jobs, and robots.txt
    # disallows /services/ on all six career sites read (measured 2026-11-23).
    if page.select_one("body.unify"):
        raise Stopped(
            f"{origin} uses SuccessFactors' newer job search, which jobrake does not read "
            "because the site's robots.txt disallows the address its postings load from"
        )
    # A page that says nothing matched has a #noresults element: EY's and Carlsberg's for a
    # query without matches (measured 2026-12-03), and EY's and JTI's past the last page
    # (2026-11-23).
    if page.select_one("#noresults"):
        return [], 0
    label = page.select_one(".paginationLabel, #tile-search-results-label")
    count = _COUNT.fullmatch(_text(label)) if label else None
    if count is None:
        raise TypeError("the search page does not count its results")
    return page.select("tr.data-row, li.job-tile"), int(count[1])


def _pages(
    fetcher: Fetcher, origin: str, query: str, location: str
) -> AsyncGenerator[tuple[list[JobDict], int]]:
    """
    Yield each page of a career site's search with its count of results, for ``collect``.

    Raises:
        Stopped: The address is not a career site's, a request failed, a page is unreadable, or
            a page without results came before the count.
    """
    params = {"q": query} | ({"locationsearch": location} if location else {})
    parse_page = functools.partial(_parse_page, origin=origin)
    total = 0

    async def read(offset: int) -> tuple[list["Tag"], int]:
        nonlocal total
        # The employer sets the page size: 25 rows on four sites and 10 tiles on Carlsberg's,
        # where num=100 changed nothing (measured 2026-11-23).
        result = await fetcher.fetch(f"{origin}/search/?{urlencode(params | {'startrow': offset})}")
        # A site that served a page exists, so a later 404 is a failed request.
        if result.status == 404 and not offset:
            raise Stopped(_unknown(origin))
        cards, count = read_html(result, parse_page, site="successfactors")
        # Past the last page a site says nothing matched, and the last count shown still stands.
        total = count or total
        return cards, total

    parse = functools.partial(_parse_card, origin=origin)
    return offset_pages(read, parse, site="successfactors", where=f"SuccessFactors site {origin}")


def _timestamp(text: str | None) -> str | None:
    """
    Convert a date in Java's ``Date.toString()`` format to ISO 8601.

    Any other text passes through for ``make_job`` to check.
    """
    date = _JAVA_DATE.fullmatch(text or "")
    if date is None or date[1] not in _MONTHS:
        return text
    return f"{date[4]}-{_MONTHS.index(date[1]) + 1:02}-{date[2]}T{date[3]}+00:00"


def _parse_posting(page: "BeautifulSoup") -> dict[str, Any] | None:
    """
    Extract a posting's fields from its page's schema.org ``JobPosting`` microdata.

    A closed posting's page says the job is no longer available and has no microdata, which
    gives None.

    Raises:
        TypeError: The page is not a career site's posting page, or holds no description.
    """
    shell = page.select_one(".jobDisplayShell")
    if shell is None:
        raise TypeError("the page is not a SuccessFactors posting page")
    # Three postings that had left EY's sitemap answered 200 this way (measured 2026-12-03).
    if not shell.has_attr("itemtype"):
        return None

    def meta(scope: "Tag", name: str) -> str | None:
        tag = scope.select_one(f'meta[itemprop="{name}"]')
        return str(tag.get("content", "")) if tag else None

    title = shell.select_one('[itemprop="title"]')
    description = "\n".join(
        filter(None, (html_text(str(part)) for part in shell.select('[itemprop="description"]')))
    )
    if not description:
        raise TypeError("the posting page holds no description")
    return {
        "title": _text(title) if title else None,
        "company": meta(shell, "hiringOrganization"),
        # One address per place. A place with a region comes as parts, and one without as a
        # label in streetAddress alone, such as "Diegem, BE, 1831" on EY's site and "Valby, DK"
        # on Carlsberg's (measured 2026-12-03 on 42 postings).
        "locations": [
            {
                "name": meta(address, "streetAddress"),
                "city": meta(address, "addressLocality"),
                "region": meta(address, "addressRegion"),
                "country_code": meta(address, "addressCountry"),
            }
            for address in shell.select('[itemprop="address"]')
        ],
        "description": description,
        "posted_at": _timestamp(meta(shell, "datePosted")),
        "expires_at": _timestamp(meta(shell, "validThrough")),
    }


async def _posting_fields(fetcher: Fetcher, url: str) -> dict[str, Any] | None:
    """Fetch the posting at a URL and read its page, or None when the site reports it closed."""
    # A card's URL answers 200 on the five sites read. A redirect is not followed: an unknown
    # posting ID answers 302 to /errorpage/, which robots.txt disallows (measured 2026-12-03 on
    # EY's site).
    result = await fetcher.fetch(url, follow_redirects=False)
    return read_html(result, _parse_posting, site="successfactors")


def _validate(*, board: str, **_: object) -> None:
    _origin(board)


@checked(validator=_validate)
async def search(
    fetcher: Fetcher,
    *,
    board: Annotated[str, f"employer's career site URL, e.g., {EXAMPLE_BOARD}"],
    query: Annotated[str, "job title or keywords"] = "",
    location: Annotated[str | None, "city or other place name"] = None,
    results: Annotated[int, "maximum number of postings"] = 100,
    details: Annotated[bool, "fetch each posting for its description and other details"] = False,
) -> list[JobDict]:
    """
    Search one employer's SuccessFactors career site.

    ``board`` is the address of the career site or of any page on it, such as
    ``https://careers.ey.com``. ``query=""`` lists every posting. A card has only a title and a
    place, so ``details`` hydrates each posting with one more request.

    Raises:
        ValueError: ``board`` is not a career site URL.
    """
    origin = _origin(board)
    logger.info("searching SuccessFactors site %s for %r", origin, query)
    pages = _pages(fetcher, origin, query.strip(), (location or "").strip())
    jobs = await collect("successfactors", pages, results)
    if not details:
        return jobs
    return await fill_details(fetcher, jobs, _posting_fields, retryable=False)


__all__ = ["search"]

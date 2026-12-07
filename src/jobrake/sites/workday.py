"""Search an employer's Workday career site."""

import functools
import json
import logging
import re
from collections.abc import AsyncGenerator
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from jobrake.fetchkit import Fetcher
from jobrake.models import JobDict, Stopped, employment_type, make_job
from jobrake.sites.postings import RateLimited, fill_details, postings_of, readable_url
from jobrake.sites.responses import collect, json_page, offset_pages, read_json
from jobrake.utils import (
    as_dict,
    as_list,
    as_str,
    checked,
    has_dot_segment,
    html_text,
    split_url,
)

logger = logging.getLogger(__name__)

# Workday answers a limit above 20 with HTTP 400 (measured 2026-11-14 on two career sites in
# different Workday data centers).
PAGE_SIZE = 20
# Workday reports at most this many postings for one search, however many the site lists.
MAX_TOTAL = 2000

EXAMPLE_BOARD = "https://zillow.wd5.myworkdayjobs.com/Zillow_Group_External"
# A career site has a host of its own, <tenant>.wd<n>.myworkdayjobs.com/<site>,
# or a path on a shared one, wd<n>.myworkdaysite.com/recruiting/<tenant>/<site>.
# Both serve the API at /wday/cxs/<tenant>/<site> on the same host, and a posting's path below the
# site is the same on both (measured 2026-11-14 on one career site of each kind).
# The shared host of a data center serves the API of a site with a host of its own too, and names
# each posting by the address the site's own host names it by, which is on the own host for all
# but one (measured 2026-12-07 on 63 career sites in 14 data centers). Every request goes there,
# because Cloudflare answered 30 of those sites' own hosts with its challenge page under HTTP 429,
# some on their first request, while the shared host read 100 postings back to back on two of
# them.
_OWN_HOST = re.compile(r"([a-z0-9-]+)\.(wd[0-9]+)\.myworkdayjobs\.com")
_SHARED_HOST = re.compile(r"wd[0-9]+\.myworkdaysite\.com")
_LOCALE = re.compile(r"[a-z]{2}-[A-Z]{2}")
_POSTED = re.compile(r"Posted (?:Today|(Yesterday)|(\d{1,4}) Days Ago)")
# The requisition ID follows the first underscore of the path's last segment,
# because title slugs join words with hyphens, so an ID such as JR_2024_00123 stays whole.
# An ID holds a digit, and a title word such as Scientist in /job/Remote/Data_Scientist does not.
_REQUISITION = re.compile(r"/(?:[^/]+/)*[^/_]*_([^/]*[0-9][^/]*)")
_LOCATION_COUNT = re.compile(r"\d+ Locations")
# Cloudflare fronts both kinds of host and answers with its challenge page under HTTP 429, without
# a Retry-After. On a site's own host, a details search of 20 postings lost 11 or 12 of them this
# way, and the next search was refused on its first request (measured 2026-12-07 on three career
# sites in one data center).
_CHALLENGED = (
    "Workday's bot check refused the request (HTTP 429), as it does after a burst of requests "
    "from one IP. Wait a while, then try again"
)


def _career_site(board: str) -> tuple[str, str, str, str]:
    """
    Split a career site URL into its tenant, site URL, API URL, and the path after the site name.

    A leading locale segment such as ``en-US`` is skipped. The API serves a site and its postings
    under their public paths, and its URL is on the shared host of the site's data center.

    Raises:
        ValueError: ``board`` is not a Workday career site URL, names a port, has a dot-segment
            in its path, or is an API address under ``/wday/``.
    """
    parts = split_url(board)
    host = parts.hostname or ""
    names = [name for name in parts.path.split("/") if name]
    if names and _LOCALE.fullmatch(names[0]):
        names = names[1:]
    tenant, prefix, api_host = "", "", host
    if own := _OWN_HOST.fullmatch(host):
        tenant, api_host = own[1], f"{own[2]}.myworkdaysite.com"
    elif _SHARED_HOST.fullmatch(host) and names[:1] == ["recruiting"] and len(names) > 1:
        # The API answers a tenant in lowercase only (measured 2026-11-14).
        tenant = names[1].lower()
        prefix, names = f"/recruiting/{tenant}", names[2:]
    # The requests go to the host alone, so an authority with more, such as a port, is refused,
    # and so is a path a client would resolve to another site.
    bare = parts.netloc.lower() == host and tenant and not has_dot_segment(parts.path)
    if parts.scheme not in {"http", "https"} or not bare or not names or names[0] == "wday":
        raise ValueError(
            f"board {board!r} is not a Workday career site URL. Pass the address a visitor "
            f"sees, https://<tenant>.wd<n>.myworkdayjobs.com/<site> or "
            f"https://wd<n>.myworkdaysite.com/recruiting/<tenant>/<site>, such as {EXAMPLE_BOARD}"
        )
    career_site, rest = names[0], "/".join(names[1:])
    return (
        tenant,
        f"https://{host}{prefix}/{career_site}",
        f"https://{api_host}/wday/cxs/{tenant}/{career_site}",
        f"/{rest}" if rest else "",
    )


def _today() -> date:
    return datetime.now(UTC).date()


def _posted_date(posted_on: object) -> str | None:
    """Date a card's ``postedOn``, such as ``Posted 3 Days Ago``, counted back from today in UTC."""
    match = _POSTED.fullmatch(posted_on) if isinstance(posted_on, str) else None
    if match is None:
        return None
    yesterday, days = match.groups()
    age = int(days) if days else 1 if yesterday else 0
    return (_today() - timedelta(days=age)).isoformat()


def _parse_card(listing: dict[str, Any], site_url: str, tenant: str) -> JobDict:
    """
    Build a record from one entry of a search page's ``jobPostings`` list.

    The ID joins the tenant and the requisition ID that ends ``externalPath``,
    as in ``zillow:P751978-1``, because requisition IDs are unique only within a tenant.

    Raises:
        TypeError: The card lacks an ``externalPath`` ending in a requisition ID, or its URL does
            not read back as the posting, as for a path outside ``/job/`` or with a query.
    """
    path = listing.get("externalPath")
    if not isinstance(path, str) or not (match := _REQUISITION.fullmatch(path)):
        raise TypeError(f"externalPath {path!r} does not end in a requisition ID")
    posting_id = f"{tenant}:{match.group(1)}"
    url = readable_url(card, posting_id, site_url + path)
    location = listing.get("locationsText")
    # A posting with several locations shows only their count.
    if isinstance(location, str) and _LOCATION_COUNT.fullmatch(location):
        location = None
    return make_job(
        site="workday",
        id=posting_id,
        url=url,
        title=listing.get("title"),
        locations=[{"name": location}],
        date=_posted_date(listing.get("postedOn")),
    )


async def _pages(
    fetcher: Fetcher, board: str, query: str, limit: int
) -> AsyncGenerator[tuple[list[JobDict], int]]:
    """
    Yield each page's cards with the first page's total until the pages reach it.

    Reading every page of a total of ``MAX_TOTAL`` logs a warning, because Workday reports no more
    than that for one search.
    """
    tenant, site_url, api_url, _ = _career_site(board)
    unknown = (
        f"Workday has no career site at {board!r}. Copy the URL of the employer's "
        f"job search page, such as {EXAMPLE_BOARD}"
    )
    total = 0

    async def read(offset: int) -> tuple[list[Any], int]:
        nonlocal total
        body = {"appliedFacets": {}, "limit": limit, "offset": offset, "searchText": query}
        result = await fetcher.fetch(f"{api_url}/jobs", json=body)
        if result.status == 429:
            raise Stopped(_CHALLENGED)
        # A data center answers a tenant it does not have with HTTP 422, and an unknown site of
        # one it has with 404 (measured 2026-12-07 on two data centers).
        if result.status == 422 and offset == 0:
            raise Stopped(unknown)
        cards, page_total = read_json(
            result,
            lambda page: json_page(page, "jobPostings", "total"),
            site="workday",
            board=site_url,
            # A site that served a page exists, so a later 404 is a failed request.
            unknown=unknown if offset == 0 else None,
        )
        # A career site can report total 0 on later pages (measured 2026-11-14),
        # so the first page's total stands.
        if offset == 0:
            total = page_total
        return cards, total

    parse = functools.partial(_parse_card, site_url=site_url, tenant=tenant)
    where = f"Workday site {site_url}"
    async for page in offset_pages(read, parse, site="workday", where=where):
        yield page
    if total >= MAX_TOTAL:
        logger.warning(
            "Workday reports at most %d postings per search, fewer than requested. "
            "Narrow the search with a query to reach the rest",
            MAX_TOTAL,
        )


def _withdrawn(text: str) -> bool:
    # A posting taken off its career site can answer 403 with errorCode S22 in the body (measured
    # 2026-11-14 on two career sites); career-ops reads that answer the same way
    # (liveness-api.mjs in https://github.com/career-ops-hq/career-ops). Any other 403 is treated
    # as a temporary block.
    try:
        return as_dict(json.loads(text)).get("errorCode") == "S22"
    except ValueError:
        return False


def _parse_details(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Return the detail fields of a posting from its ``jobPostingInfo``.

    A posting with a start date takes its ``date`` from it, because the card's date counts from
    today in UTC and can be off by a day from Workday's own.
    """
    info = payload["jobPostingInfo"]
    country = as_dict(as_dict(info.get("jobRequisitionLocation")).get("country"))
    primary = (as_str(info.get("location")) or "").strip()
    # The requisition's country is the primary location's.
    locations = [
        *([{"name": primary, "country_code": country.get("alpha2Code")}] if primary else []),
        *({"name": name} for name in as_list(info.get("additionalLocations"))),
    ]
    start = as_str(info.get("startDate"))
    return {
        "url": as_str(info.get("externalUrl")),
        "title": as_str(info.get("title")),
        "description": html_text(as_str(info.get("jobDescription")) or ""),
        "date": start,
        "posted_at": start,
        "employment_type": employment_type(as_str(info.get("timeType"))),
        "locations": locations,
    }


async def _detail_fields(fetcher: Fetcher, url: str) -> dict[str, Any] | None:
    """Fetch a posting's detail fields by URL, or None when Workday reports it gone or withdrawn."""
    _, _, api_url, path = _career_site(url)
    result = await fetcher.fetch(api_url + path)
    if result.status == 429:
        raise RateLimited(_CHALLENGED)
    if result.status == 404 or (result.status == 403 and _withdrawn(result.text)):
        return None
    return read_json(result, _parse_details, site="workday")


def _validate(*, board: str, **_: object) -> None:
    _career_site(board)


@checked(validator=_validate)
async def search(
    fetcher: Fetcher,
    *,
    board: Annotated[str, f"employer's career site URL, e.g., {EXAMPLE_BOARD}"],
    query: Annotated[str, "job title or keywords"] = "",
    results: Annotated[int, "maximum number of postings"] = 20,
    details: Annotated[bool, "fetch each posting for its description and other details"] = False,
) -> list[JobDict]:
    """
    Search one employer's Workday career site.

    ``board`` is the address of the site's job search page as a visitor copies it,
    such as ``https://zillow.wd5.myworkdayjobs.com/Zillow_Group_External``.
    ``query=""`` lists every posting. Workday reports at most ``MAX_TOTAL`` postings per search,
    and a search that reaches that cap short of ``results`` warns. A card carries no description,
    so ``details`` hydrates each posting with one more request.

    Raises:
        ValueError: ``board`` is not a Workday career site URL.
    """
    logger.info("searching Workday site %s for %r", _career_site(board)[1], query)
    pages = _pages(fetcher, board, query, min(PAGE_SIZE, results))
    jobs = await collect("workday", pages, results)
    return await fill_details(fetcher, jobs, _detail_fields) if details else jobs


def card(reference: str) -> JobDict:
    """
    Read a Workday posting URL as the card it names, for ``postings`` and ``identify``.

    Raises:
        ValueError: The reference is not a posting URL on a Workday career site.
    """
    try:
        tenant, site_url, _, path = _career_site(reference)
    except ValueError:
        match = None
    else:
        path = path.rstrip("/")
        # A browser shows a posting opened from the site's list at /details/<slug>, and the API
        # serves that slug at /job/<slug>, naming the posting's own address (measured 2026-12-07 on
        # one career site).
        if path.startswith("/details/"):
            path = "/job/" + path.removeprefix("/details/")
        match = _REQUISITION.fullmatch(path) if path.startswith("/job/") else None
    if match is None:
        raise ValueError(
            f"{reference!r} is not a Workday posting URL. Pass a record's url, such as "
            f"{EXAMPLE_BOARD}/job/Remote-USA/Paralegal--People-Legal_P751978-1"
        )
    return make_job(site="workday", id=f"{tenant}:{match.group(1)}", url=site_url + path)


postings = postings_of(card, _detail_fields)


__all__ = ["postings", "search"]

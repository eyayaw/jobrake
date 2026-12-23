"""Startup and tech postings on Wellfound."""

import json
import logging
import re
from collections.abc import AsyncGenerator
from operator import itemgetter
from typing import TYPE_CHECKING, Annotated, Any

from jobrake.fetchkit import Fetcher
from jobrake.models import JobDict, Stopped, employment_type, make_job, workplace_type
from jobrake.sites.postings import fill_details, postings_of, readable_url
from jobrake.sites.responses import (
    Json,
    RateLimited,
    collect,
    json_ld,
    json_list,
    json_page,
    parse_postings,
    read_html,
)
from jobrake.utils import (
    as_dict,
    as_int,
    as_list,
    as_str,
    checked,
    epoch_ms_to_iso,
    finite,
    html_text,
    split_url,
)

if TYPE_CHECKING:
    from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

BASE = "https://wellfound.com"
_HOSTS = {"wellfound.com", "www.wellfound.com"}
_POSTING = re.compile(r"/jobs/([0-9]+)-[a-z0-9-]+/?")
# Cloudflare answers requests from data center IPs with a challenge under HTTP 403
# (observed on a Hetzner VPS on 2026-12-20).
_CHALLENGED = (
    "Wellfound's bot check refused the request (HTTP 403), as it can from a data center IP. "
    "Try from a home connection or wait and try again"
)


def _validate(*, role: str | None, location: str | None, remote: bool, **_: object) -> None:
    if not (role or location or remote):
        raise ValueError("Choose a role, a location, or remote work for a Wellfound search")
    if location and remote:
        raise ValueError("Wellfound cannot combine location and remote. Choose one")
    for name, slug in (("role", role), ("location", location)):
        # The role directory includes .net-developer and information_security_analysts_infosec.
        if slug is not None and (slug in {".", ".."} or not re.fullmatch(r"[a-z0-9._-]+", slug)):
            raise ValueError(f"Pass the {name} slug from Wellfound's URL, got {slug!r}")


def _path(role: str | None, location: str | None, *, remote: bool) -> str:
    if remote:
        return f"/role/r/{role}" if role else "/remote"
    if location:
        return f"/role/l/{role}/{location}" if role else f"/location/{location}"
    return f"/role/{role}"


def card(reference: str) -> JobDict:
    """Read the posting ID and URL, keeping the title slug that Wellfound requires."""
    parts = split_url(reference)
    hosted = parts.scheme in ("http", "https") and parts.netloc.lower() in _HOSTS
    if not (hosted and (match := _POSTING.fullmatch(parts.path))):
        raise ValueError(
            f"{reference!r} is not a Wellfound posting URL. Pass one such as "
            "https://wellfound.com/jobs/5276420-data-scientist"
        )
    return make_job(site="wellfound", id=match[1], url=BASE + parts.path.rstrip("/"))


def _parse_card(item: tuple[Json, Json]) -> JobDict:
    company, posting = item
    posting_id = posting["id"]
    url = readable_url(card, posting_id, f"{BASE}/jobs/{posting_id}-{posting['slug']}")
    company_slug = as_str(company.get("slug"))
    seconds = as_int(posting.get("liveStartAt"))
    years = as_int(posting.get("yearsExperienceMin"))
    # The visible label follows kind even when the remote flag disagrees (Berlin, 2026-12-19).
    kind = as_dict(posting.get("remoteConfig")).get("kind")
    if kind == "ONSITE_OR_REMOTE" or (kind is None and posting.get("remote") is True):
        kind = "REMOTE"
    return make_job(
        site="wellfound",
        id=posting_id,
        url=url,
        title=posting["title"],
        company=company["name"],
        company_url=f"{BASE}/company/{company_slug}" if company_slug else None,
        company_logo=as_str(company.get("logoUrl")),
        locations=[{"name": name} for name in as_list(posting.get("locationNames"))],
        posted_at=epoch_ms_to_iso(
            seconds * 1000 if seconds is not None else None, name="liveStartAt", url=url
        ),
        employment_type=employment_type(as_str(posting.get("jobType"))),
        workplace_type=workplace_type(as_str(kind)),
        experience_months=years * 12 if years is not None else None,
        site_data={
            key: posting.get(key)
            for key in ("acceptedRemoteLocationNames", "compensation", "yearsExperienceMax")
        },
    )


def _page(page: "BeautifulSoup") -> tuple[list[JobDict], int, int]:
    """Read the embedded search results in Wellfound's display order."""
    script = page.find("script", id="__NEXT_DATA__")
    if script is None:
        raise ValueError("missing __NEXT_DATA__")
    data = json.loads(script.get_text())["props"]["pageProps"]["apolloState"]["data"]
    talent = data["ROOT_QUERY"]["talent"]
    (search,) = (
        value for key, value in talent.items() if key.startswith("seoLandingPageJobSearchResults(")
    )
    startups, total = json_page(search, "startups", "totalJobCount")
    cards = []
    for ref in startups:
        company = data[ref["__ref"]]
        listings = [data[job["__ref"]] for job in json_list(company, "highlightedJobListings")]
        # Wellfound's frontend keeps employer order and shows each employer's newest first
        # (490-8e4ed21f2ff1a6c2.js, confirmed against 619 links on 2026-12-20).
        listings.sort(key=itemgetter("liveStartAt"), reverse=True)
        cards.extend((company, posting) for posting in listings)
    if not cards and total:
        raise Stopped(f"Wellfound reported {total} postings but sent an empty page. Try again")
    return parse_postings(cards, _parse_card, site="wellfound"), total, int(search["pageCount"])


async def _pages(fetcher: Fetcher, path: str) -> AsyncGenerator[tuple[list[JobDict], int]]:
    number = 1
    shown = 0
    while True:
        url = BASE + path + (f"?page={number}" if number > 1 else "")
        # An unknown location redirected to the role alone on 2026-12-19. Following that
        # redirect would silently broaden the search.
        result = await fetcher.fetch(url, follow_redirects=False)
        if result.status == 403:
            raise Stopped(_CHALLENGED)
        if number == 1 and result.status in (303, 404):
            raise Stopped(f"Wellfound has no search at {url}. Check the role and location slugs")
        jobs, total, pages = read_html(result, _page, site="wellfound")
        yield jobs, total
        shown += len(jobs)
        if number >= pages:
            break
        number += 1
    # The two data-scientist/new-york pages showed 37 of 43 matches on 2026-12-19.
    if shown < total:
        logger.warning(
            "Wellfound highlights only some postings per employer. Its search pages showed "
            "%d of %d matches. Check the employers' pages for more",
            shown,
            total,
        )


def _place(place: Json) -> dict[str, Any]:
    address = place["address"]
    city = as_str(address.get("addressLocality"))
    region = as_str(address.get("addressRegion"))
    country = as_str(address.get("addressCountry"))
    return {
        "name": ", ".join(filter(None, (city, region, country))),
        "city": city,
        "region": region,
        "country_code": country,
        "latitude": place.get("latitude"),
        "longitude": place.get("longitude"),
    }


def _posting(page: "BeautifulSoup") -> dict[str, Any]:
    posting = json_ld(page, {"JobPosting"})[0]
    employer = posting["hiringOrganization"]
    profile = page.select_one('a[href^="/company/"]')
    pay = as_dict(posting.get("baseSalary"))
    amount = as_dict(pay.get("value"))
    experience = as_dict(posting.get("experienceRequirements"))
    return {
        "title": posting["title"],
        "company": employer["name"],
        "company_url": f"{BASE}{profile['href']}" if profile else None,
        "company_logo": as_str(employer.get("logo")),
        "locations": [_place(place) for place in as_list(posting.get("jobLocation"))],
        "posted_at": as_str(posting.get("datePosted")),
        "description": html_text(posting["description"]),
        "employment_type": employment_type(as_str(posting.get("employmentType"))),
        "workplace_type": "remote" if posting.get("jobLocationType") == "TELECOMMUTE" else None,
        "experience_months": as_int(experience.get("monthsOfExperience")),
        "salary_min": finite(amount.get("minValue")),
        "salary_max": finite(amount.get("maxValue")),
        "salary_currency": as_str(pay.get("currency")),
        "salary_period": as_str(amount.get("unitText")),
    }


async def _posting_fields(fetcher: Fetcher, url: str) -> dict[str, Any] | None:
    result = await fetcher.fetch(url)
    if result.status == 403:
        raise RateLimited(_CHALLENGED)
    if result.status in (404, 410):
        return None
    return read_html(result, _posting, site="wellfound")


@checked(validator=_validate)
async def search(
    fetcher: Fetcher,
    *,
    role: Annotated[str | None, "role slug, such as data-scientist"] = None,
    location: Annotated[str | None, "location slug, such as new-york"] = None,
    remote: Annotated[bool, "search Wellfound's remote listings"] = False,
    results: Annotated[int, "maximum number of postings"] = 100,
    details: Annotated[bool, "fetch each posting for its description and salary"] = False,
) -> list[JobDict]:
    """
    Find postings by role, location, or remote work.

    A role can narrow either a location or the remote listings. Wellfound highlights a subset
    of each employer's matches, so its pages can run out before the reported total.
    """
    path = _path(role, location, remote=remote)
    jobs = await collect("wellfound", _pages(fetcher, path), results)
    return await fill_details(fetcher, jobs, _posting_fields) if details else jobs


postings = postings_of(card, _posting_fields)

__all__ = ["postings", "search"]

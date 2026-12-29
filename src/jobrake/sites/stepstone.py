"""Postings on StepStone's German job board."""

import json
import logging
import re
import uuid
from collections.abc import AsyncGenerator
from html import unescape
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlencode, urljoin

from jobrake.fetchkit import Fetcher
from jobrake.models import JobDict, Stopped, employment_type, make_job
from jobrake.sites.postings import fill_details, postings_of, readable_url
from jobrake.sites.responses import (
    collect,
    json_ld,
    json_page,
    offset_pages,
    read_html,
    read_json,
)
from jobrake.utils import (
    as_dict,
    as_int,
    as_str,
    checked,
    cutoff,
    epoch_ms_to_iso,
    finite,
    html_text,
    split_url,
    unrake,
)

if TYPE_CHECKING:
    from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

SEARCH_URL = "https://www.stepstone.de/naps-facade/v4/listings/search"
# The list card's url is a placeholder, so a record points at the posting's own page, /job/<id>,
# whose schema.org JobPosting block carries the description.
POSTING_URL = "https://www.stepstone.de/job/{id}"
# The public key StepStone's mobile apps send in the ApiKey header (checked 2026-11-15).
# Without it the API answers HTTP 500.
APP_KEY = unrake("AQlK$5@}Xt8x<!kZ!JMyK1>rdQvoV8RZJ5mTqX")
API_HEADERS = {"ApiKey": APP_KEY, "accept": "application/json"}
PAGE_SIZE = 50  # the page size the app requests

# A record's url, /job/<id>, and the slug URL that StepStone's web search or an old link may carry.
# StepStone resets a plain client's request for a slug URL, so card() maps it to /job/<id>.
_JOB_PATH = re.compile(r"/job/([0-9]+)/?")
_SLUG_PATH = re.compile(r"/(?:stellenangebote|jobs)--.*--([0-9]+)-inline\.html")
_HOSTS = {"stepstone.de", "www.stepstone.de"}


def _place(card: dict[str, Any]) -> dict[str, Any]:
    """Read the card's one place: its location label, country, and any coordinates it gives."""
    name = as_str(card.get("location"))
    if not name:
        return {}
    place = {"name": name, "country_code": as_str(card.get("country"))}
    latitude, longitude = finite(card.get("latitude")), finite(card.get("longitude"))
    # StepStone sends 0, 0 for a posting without a point, single-city ones included. A single zero
    # is a real coordinate, as for a city on the prime meridian or the equator.
    if latitude is not None and longitude is not None and (latitude, longitude) != (0, 0):
        place["latitude"], place["longitude"] = latitude, longitude
    return place


def _parse_card(listing: dict[str, Any]) -> JobDict:
    """
    Build a record from one card of a search response's ``items`` list.

    Raises:
        TypeError: The card's ``id`` is not a posting number, as a string or an integer.
    """
    raw = listing.get("id")
    posting_id = str(number) if (number := as_int(raw)) is not None else raw
    url = readable_url(card, posting_id, POSTING_URL.format(id=posting_id))
    return make_job(
        site="stepstone",
        id=posting_id,
        url=url,
        # The search API escapes some titles, as in "GenAI &amp; NLP".
        title=unescape(as_str(listing.get("title")) or ""),
        company=listing.get("companyName"),
        locations=[_place(listing)],
        date=epoch_ms_to_iso(listing.get("datePosted"), name="date", url=url),
        company_logo=as_str(listing.get("companyLogoURL")),
        language=as_str(listing.get("language")),
        posted_at=epoch_ms_to_iso(
            listing.get("dateOriginal") or listing.get("datePosted"), name="posted_at", url=url
        ),
        expires_at=epoch_ms_to_iso(listing.get("dateExpire"), name="expires_at", url=url),
        site_data={
            "section": listing.get("section"),
            "labels": listing.get("listingLabels") or None,
        },
    )


# JobAdContent, a JS literal elsewhere on the page, carries what the schema.org block omits: the
# posting's own language, and in its first metaData object the location label of the posting's
# search card and its working times (checked 2026-11-15).
_OFFER_LANGUAGE = re.compile(r'"offerLanguage":"(\w+)"')
_META_DATA = '"metaData":'
_WORKING_TIMES = {"Full Time", "Part time"}


def _meta_data(html: str) -> dict[str, Any]:
    """Return the posting's ``metaData`` object, or ``{}`` when the page lacks it."""
    start = html.find(_META_DATA)
    if start < 0:
        return {}
    try:
        meta, _ = json.JSONDecoder().raw_decode(html, start + len(_META_DATA))
    except ValueError:
        return {}
    return as_dict(meta)


def _working_time(meta: dict[str, Any]) -> str | None:
    """
    Return the one working time ``workType`` lists, or None when it lists both or neither.

    ``workType`` is a list such as "Full Time, Home office possible, Part time". The schema.org
    block's ``employmentType`` is no substitute: it also says FULL_TIME when ``workType`` lists
    both, neither, or "Home office possible, Part time".
    """
    labels = (as_str(meta.get("workType")) or "").split(", ")
    times = [label for label in labels if label in _WORKING_TIMES]
    return times[0] if len(times) == 1 else None


def _block_place(posting: dict[str, Any], label: str | None) -> dict[str, Any]:
    """Read the schema.org ``jobLocation`` as a place named by the card's ``label``."""
    location = posting.get("jobLocation")
    location = as_dict(location[0] if isinstance(location, list) and location else location)
    address, geo = as_dict(location.get("address")), as_dict(location.get("geo"))
    city = as_str(address.get("addressLocality"))
    name = label or city
    if not name:
        return {}
    # For a posting open in several cities, the label lists them all and the address is usually the
    # first one's.
    return {
        "name": name,
        "city": city,
        "region": as_str(address.get("addressRegion")),
        "country_code": as_str(address.get("addressCountry")),
        "latitude": finite(geo.get("latitude")),
        "longitude": finite(geo.get("longitude")),
    }


def _parse_posting(posting: dict[str, Any], html: str) -> dict[str, Any]:
    """
    Read a posting page's schema.org block and JobAdContent into a whole record's fields.

    A search card lacks the description, the employment type, and the company URL. The page
    carries the rest too, so ``postings`` can build a record from a URL alone, where there is no
    card, and a search card's fields give way to the page's.
    """
    organization = as_dict(posting.get("hiringOrganization"))
    meta = _meta_data(html)
    language = _OFFER_LANGUAGE.search(html)
    # The block names the employer's page by its path, such as /cmp/en/TUEV-SUED-AG-54474/work.html.
    company_path = (as_str(organization.get("url")) or "").strip()
    return {
        "title": as_str(posting.get("title")),
        "company": as_str(organization.get("name")),
        "company_url": urljoin("https://www.stepstone.de", company_path) if company_path else None,
        "company_logo": as_str(organization.get("logo")),
        "locations": [_block_place(posting, as_str(meta.get("location")))],
        "description": html_text(as_str(posting.get("description")) or ""),
        "employment_type": employment_type(_working_time(meta)),
        "language": language[1] if language else None,
        "posted_at": as_str(posting.get("datePosted")),
        "expires_at": as_str(posting.get("validThrough")),
    }


async def _posting_fields(fetcher: Fetcher, url: str) -> dict[str, Any] | None:
    """
    Fetch the posting at a URL and read its page, or None when StepStone reports it gone.

    A closed posting answers 410 and an unknown ID 404. The page carries a whole record, so a search
    result gains the fields its card lacks and a ``postings`` call needs only the URL.
    """
    result = await fetcher.fetch(url)
    if result.status in (404, 410):
        return None

    def parse(page: "BeautifulSoup") -> dict[str, Any]:
        posting = next(iter(json_ld(page, {"JobPosting"})), None)
        if posting is None:
            raise Stopped(
                f"StepStone served {url} without its posting data, so the site may be under "
                "maintenance or its markup changed. Try again later"
            )
        return _parse_posting(posting, result.text)

    return read_html(result, parse, site="stepstone")


def _params(
    query: str,
    location: str | None,
    radius: int,
    max_age_hours: int | None,
    install_id: str,
    *,
    remote: bool,
) -> dict[str, Any]:
    """Return the query parameters every page of a search shares, all but its offset and limit."""
    params: dict[str, Any] = {
        "itemsSection": "main",
        "radius": radius,
        "appname": "STST",
        "client": "ANDROID",
        "installId": install_id,
        "country": "de",
        "language": "de",
    }
    if query:
        params["what"] = query
    if location:
        params["where"] = location
    if since := cutoff(max_age_hours):
        params["sinceDate"] = int(since.timestamp() * 1000)
    if remote:
        # The web search's "Nur Home-Office" filter, applied by the API too (measured 2026-11-15).
        params["workFromHome"] = 1
    return params


def _pages(
    fetcher: Fetcher, shared: dict[str, Any], limit: int
) -> AsyncGenerator[tuple[list[JobDict], int]]:
    """Yield each page's cards with the count of matches StepStone reports, until its last match."""

    async def read(offset: int) -> tuple[list[Any], int]:
        page = urlencode(shared | {"offset": offset, "limit": limit})
        result = await fetcher.fetch(f"{SEARCH_URL}?{page}", headers=API_HEADERS)
        return read_json(
            result, lambda body: json_page(body["data"], "items", "totalItems"), site="stepstone"
        )

    return offset_pages(read, _parse_card, site="stepstone")


@checked
async def search(
    fetcher: Fetcher,
    *,
    query: Annotated[str, "job title or keywords"] = "",
    location: Annotated[str | None, "city or postal code in Germany"] = None,
    radius: Annotated[int, "search radius in kilometers"] = 30,
    results: Annotated[int, "maximum number of postings"] = 100,
    max_age_hours: Annotated[int | None, "maximum posting age in hours"] = None,
    remote: Annotated[bool, "only postings StepStone lists as fully remote"] = False,
    details: Annotated[bool, "fetch each posting for its description"] = False,
) -> list[JobDict]:
    """
    Find postings in Germany.

    ``query`` searches titles and keywords, ``location`` is a German city or postal code, and
    ``radius`` widens the search around it. ``max_age_hours`` keeps postings posted within that
    many hours, and ``remote`` those StepStone lists as fully remote. StepStone mixes postings
    outside the radius into the results, each card naming its ``section`` in ``site_data``.
    A card lacks the description, the employment type, and the company URL, so ``details`` fetches
    each posting's page with one more request.
    """
    query, where = query.strip(), location.strip() if location else None
    logger.info("searching StepStone for %r in %r", query, where or "Germany")
    shared = _params(query, where, radius, max_age_hours, str(uuid.uuid4()), remote=remote)
    jobs = await collect("stepstone", _pages(fetcher, shared, min(PAGE_SIZE, results)), results)
    return await fill_details(fetcher, jobs, _posting_fields) if details else jobs


def card(reference: str) -> JobDict:
    """
    Read a StepStone posting URL as the card it names, for ``postings`` and ``identify``.

    Raises:
        ValueError: The reference is not a StepStone posting URL on stepstone.de.
    """
    parts = split_url(reference)
    hosted = parts.scheme in ("http", "https") and parts.netloc.lower() in _HOSTS
    path = parts.path
    if not (hosted and (match := _JOB_PATH.fullmatch(path) or _SLUG_PATH.fullmatch(path))):
        raise ValueError(
            f"{reference!r} is not a StepStone posting URL. Pass one such as "
            "https://www.stepstone.de/job/14816324"
        )
    posting_id = match.group(1)
    return make_job(site="stepstone", id=posting_id, url=POSTING_URL.format(id=posting_id))


postings = postings_of(card, _posting_fields)


__all__ = ["postings", "search"]

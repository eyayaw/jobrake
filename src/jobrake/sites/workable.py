"""An employer's Workable job board."""

import functools
import logging
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import quote

from jobrake.fetchkit import Fetcher
from jobrake.models import JobDict, employment_type, make_job, make_places
from jobrake.sites.responses import json_list, parse_postings, read_json
from jobrake.utils import as_dict, as_list, as_str, checked, html_text

logger = logging.getLogger(__name__)

# Workable documents www.workable.com/api/accounts/<board>, which answers with a 302 to this URL.
# Requesting it directly costs one request on any fetcher.
API_URL = "https://apply.workable.com/api/v1/widget/accounts"


def _texts(source: dict[str, Any], keys: tuple[str, ...]) -> tuple[str, ...]:
    """Return the stripped text under each key, using an empty string where a key holds none."""
    return tuple((as_str(source.get(key)) or "").strip() for key in keys)


def _parse_posting(
    posting: dict[str, Any], company: str | None, describe: Callable[[str], str]
) -> JobDict:
    """
    Build a record from one entry of a board's ``jobs`` list.

    Raises:
        TypeError: The posting lacks a ``shortcode`` or a ``url``.
    """
    listed = [as_dict(place) for place in as_list(posting.get("locations"))]
    # Each place is named with Workable's own text, whose country is a name such as France,
    # so a place with a country name but no code is still kept.
    locations = [
        {
            "name": ", ".join(filter(None, _texts(place, ("city", "region", "country")))),
            "city": place.get("city"),
            "region": place.get("region"),
            "country_code": place.get("countryCode"),
        }
        for place in listed
    ]
    top = _texts(posting, ("city", "state", "country"))
    # On the board we measured, the top-level fields repeated the first place and added none.
    if all(_texts(place, ("city", "region", "country")) != top for place in listed):
        city, state, _ = top
        name = ", ".join(filter(None, top))
        locations = [*locations, {"name": name, "city": city, "region": state}]
    education = as_str(posting.get("education"))
    return make_job(
        site="workable",
        # The shortcode alone resolves at apply.workable.com/j/<shortcode>,
        # so it is unique across all boards, not just this one.
        id=posting.get("shortcode"),
        url=posting.get("url"),
        title=posting.get("title"),
        company=company,
        locations=locations,
        description=describe(as_str(posting.get("description")) or ""),
        employment_type=employment_type(as_str(posting.get("employment_type"))),
        department=as_str(posting.get("department")),
        # The widget flags remote alone, so a posting without the flag has no workplace type.
        workplace_type="remote" if posting.get("telecommuting") is True else None,
        posted_at=as_str(posting.get("published_on")),
        apply_url=as_str(posting.get("application_url")),
        # Workable's education menu offers "Unspecified" for no requirement.
        education=None if education == "Unspecified" else education,
    )


def _one_per_shortcode(jobs: list[JobDict]) -> list[JobDict]:
    """Merge the entries of one posting, which Workable repeats once per place, into its first."""
    first: dict[str, JobDict] = {}
    repeated: set[str] = set()
    for job in jobs:
        kept = first.setdefault(job["id"], job)
        if job is not kept:
            kept["locations"].extend(job["locations"])
            repeated.add(job["id"])
    for shortcode in repeated:
        kept = first[shortcode]
        kept["locations"] = make_places(kept["locations"])
    return list(first.values())


@checked
async def search(
    fetcher: Fetcher,
    *,
    board: Annotated[str, "board token from the employer's board URL, e.g., huggingface"],
) -> list[JobDict]:
    """
    List every published posting on one employer's board.

    ``board`` is the token that follows the host in the careers page address,
    as in ``apply.workable.com/huggingface``. One request returns the whole board,
    descriptions included, in Workable's order. A posting open in several places comes back once,
    with each place in ``locations``.
    """
    token = board.strip()
    logger.info("reading Workable board %r", token)
    result = await fetcher.fetch(f"{API_URL}/{quote(token, safe='')}?details=true")
    postings, company = read_json(
        result,
        # json_list runs first and rejects an account that is not an object.
        lambda account: (json_list(account, "jobs"), as_str(account.get("name"))),
        site="workable",
        board=token,
        unknown=f"Workable has no board {token!r}. Pass the token that follows the host in the "
        "employer's board URL, apply.workable.com/<token>",
    )
    # Workable repeats the same HTML for every location. Keep it only for this search.
    describe = functools.cache(html_text)
    parse = functools.partial(_parse_posting, company=company, describe=describe)
    return _one_per_shortcode(parse_postings(postings, parse, site="workable"))


__all__ = ["search"]

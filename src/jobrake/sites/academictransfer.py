"""Academic and research vacancies in the Netherlands on AcademicTransfer."""

import logging
from collections.abc import AsyncGenerator
from contextlib import suppress
from functools import partial
from itertools import batched
from typing import Annotated, Any, NamedTuple
from urllib.parse import urlencode

from jobrake.fetchkit import Fetcher
from jobrake.models import JobDict, Stopped, employment_type, make_job
from jobrake.sites.postings import Reader, fill_details
from jobrake.sites.responses import (
    Json,
    RateLimited,
    collect,
    json_list,
    json_page,
    offset_pages,
    read_json,
)
from jobrake.utils import as_int, as_str, checked, finite, html_text, menu_codes

logger = logging.getLogger(__name__)

# The API the jobs page reads (2026-12-23). Both lists answer at most 50 entries a page, whatever
# limit asks, and {VACANCIES_URL}{id}/ answers one vacancy in full.
VACANCIES_URL = "https://api.academictransfer.com/api/v1/vacancies/"
EMPLOYERS_URL = "https://api.academictransfer.com/api/v1/organisations/"
PAGE_SIZE = 50
# The jobs page's tabs: academic, non-academic, and all vacancies.
VACANCY_TYPES = ("scientific", "non_scientific", "all")
# The labels the site's script gives the API's codes (2026-11-17).
FUNCTION_TYPES = {
    "9": "PhD",
    "22": "PhD scholarship",
    "6": "Postdoc",
    "121": "Lecturer",
    "122": "Assistant professor",
    "123": "Associate professor",
    "124": "Professor",
    "18": "Research, development, innovation",
    "19": "Education",
    "2": "Technical and laboratory",
    "16": "IT",
    "4": "Policy and staff",
    "20": "Management",
    "8": "HRM",
    "10": "Marketing and communications",
    "11": "Finance",
    "21": "Legal staff",
    "3": "Support staff (clerical, administrative, facility)",
    "7": "Medical staff (resident, specialist, consultant)",
    "1": "Nursing and care",
    "13": "Paramedical care",
    "5": "Patient care: other",
}
_CONTRACT_TYPES = {1: "Permanent", 2: "Temporary"}
_EDUCATION_LEVELS = {
    1: "Doctorate",
    2: "University graduate",
    3: "Higher professional education +",
    4: "Higher professional education",
    5: "Secondary vocational higher level +",
    6: "Secondary vocational higher level",
    7: "Secondary vocational lower level +",
    8: "Secondary vocational lower level",
}
# The text fields about the position, in the order the API sends them. extra_info holds how to
# apply. The organization's and the department's descriptions are about the employer.
_SECTIONS = ("description", "requirements", "contract_terms", "additional_info", "extra_info")
_codes = partial(menu_codes, "AcademicTransfer")


def _validate(
    *,
    vacancy_type: str,
    function_type: list[str] | None,
    company_ids: list[str] | None,
    **_: object,
) -> None:
    _codes("vacancy type", VACANCY_TYPES, [vacancy_type])
    _codes("function type", FUNCTION_TYPES, function_type)
    for company in company_ids or []:
        if not (company.isascii() and company.isdigit()):
            raise ValueError(
                f"company ID {company!r} must use digits 0-9, such as '710'. "
                "Find IDs with 'jobrake academictransfer companies NAME'"
            )


def _given(value: object) -> float | None:
    # The API sends 0 for a salary or weekly hours a vacancy leaves out.
    return finite(value) or None


class _CardMeta(NamedTuple):
    """The address of a vacancy's details, and its employer's number in the API."""

    api_url: str
    employer: int | None


def _shared_fields(vacancy: dict[str, Any]) -> dict[str, Any]:
    """Read the fields both answers give. Only a vacancy's own answer has the country."""
    return {
        "title": vacancy.get("title"),
        "locations": [{"city": vacancy.get("city"), "country_code": vacancy.get("country_code")}],
        "language": as_str(vacancy.get("language_code")),
        # The day the vacancy was published, which the site's "Published" order sorts by.
        "posted_at": as_str(vacancy.get("start_date")),
        "expires_at": as_str(vacancy.get("end_date")),
    }


def _parse_card(vacancy: dict[str, Any]) -> JobDict:
    """
    Build a record from one vacancy of a search answer's ``results`` list.

    Raises:
        TypeError: The vacancy lacks an integer ``external_id``.
    """
    # The public number, which the vacancy's page URL carries.
    if (number := as_int(vacancy.get("external_id"))) is None:
        raise TypeError(f"external_id {vacancy.get('external_id')!r} is not an integer")
    return make_job(
        site="academictransfer",
        id=str(number),
        url=vacancy.get("absolute_url"),
        **_shared_fields(vacancy),
    )


def _parse_details(vacancy: dict[str, Any]) -> dict[str, Any]:
    """Read the fields of a vacancy's own answer."""
    sections = (as_str(vacancy.get(name)) for name in _SECTIONS)
    return _shared_fields(vacancy) | {
        "company": vacancy.get("organisation_name"),
        "department": as_str(vacancy.get("department_name")),
        "description": "\n\n".join(filter(None, (html_text(text) for text in sections if text))),
        "employment_type": employment_type(
            _CONTRACT_TYPES.get(as_int(vacancy.get("contract_type")))
        ),
        "education": _EDUCATION_LEVELS.get(as_int(vacancy.get("education_level"))),
        "salary_min": _given(vacancy.get("min_salary")),
        "salary_max": _given(vacancy.get("max_salary")),
        "apply_url": as_str(vacancy.get("application_url")),
        "keywords": vacancy.get("keywords"),
        "site_data": {
            "min_weekly_hours": _given(vacancy.get("min_weekly_hours")),
            "max_weekly_hours": _given(vacancy.get("max_weekly_hours")),
        },
    }


def _pages(
    fetcher: Fetcher, params: dict[str, Any], limit: int, meta: dict[str, _CardMeta]
) -> AsyncGenerator[tuple[list[JobDict], int]]:
    """
    Yield each page's vacancies with the count AcademicTransfer reports, until its last match.

    ``meta`` gains each vacancy's API address and employer number under its page URL.
    """

    async def read(offset: int) -> tuple[list[Any], int]:
        page = urlencode(params | {"offset": offset, "limit": limit}, doseq=True)
        result = await fetcher.fetch(f"{VACANCIES_URL}?{page}")
        return read_json(
            result, lambda body: json_page(body, "results", "count"), site="academictransfer"
        )

    def parse(vacancy: dict[str, Any]) -> JobDict:
        job = _parse_card(vacancy)
        api_url = f"{VACANCIES_URL}{vacancy['id']}/"
        meta[job["url"]] = _CardMeta(api_url, as_int(vacancy.get("organisation")))
        return job

    return offset_pages(read, parse, site="academictransfer")


def _employer_name(employer: dict[str, Any]) -> str | None:
    """Return an employer's English name, or its first one, as the English jobs page does."""
    names = {entry["language_code"]: entry["name"] for entry in employer["translations"]}
    # The employer's own name field can be a code, such as LEI for Leiden University.
    ranked = (names.get("en"), *names.values(), employer["name"])
    texts = (name.strip() for name in ranked if isinstance(name, str))
    return next(filter(None, texts), None)


def _employer_names(body: Json) -> dict[int, str | None]:
    """Map each employer number of a lookup's answer to its name."""
    return {employer["id"]: _employer_name(employer) for employer in json_list(body, "results")}


async def _name_employers(
    fetcher: Fetcher, jobs: list[JobDict], meta: dict[str, _CardMeta]
) -> None:
    """
    Set each job's ``company``, with one request for every ``PAGE_SIZE`` employers.

    Raises:
        Stopped: An answer could not be read. ``partial`` holds the jobs, named as far as it got.
    """
    numbers = dict.fromkeys(meta[job["url"]].employer for job in jobs)
    numbers.pop(None, None)
    for batch in batched(numbers, PAGE_SIZE):
        page = urlencode({"id": batch, "limit": PAGE_SIZE}, doseq=True)
        result = await fetcher.fetch(f"{EMPLOYERS_URL}?{page}")
        try:
            names = read_json(result, _employer_names, site="academictransfer")
        except Stopped as stopped:
            raise Stopped(f"{stopped}. Employer names may be missing", partial=jobs) from stopped
        for job in jobs:
            if (number := meta[job["url"]].employer) in names:
                job["company"] = names[number]


def _detail_reader(meta: dict[str, _CardMeta]) -> Reader:
    """Build the per-posting reader for ``fill_details`` from the addresses a search found."""

    async def read(fetcher: Fetcher, url: str) -> dict[str, Any] | None:
        result = await fetcher.fetch(meta[url].api_url)
        if result.status == 404:
            return None
        return read_json(result, _parse_details, site="academictransfer")

    return read


@checked(validator=_validate)
async def search(
    fetcher: Fetcher,
    *,
    query: Annotated[str, "job title or keywords"] = "",
    vacancy_type: Annotated[str, "vacancy category: scientific, non_scientific, or all"] = "all",
    function_type: Annotated[list[str] | None, "job type, e.g., 9 or PhD"] = None,
    company_ids: Annotated[list[str] | None, "AcademicTransfer employer numbers"] = None,
    results: Annotated[int, "maximum number of postings"] = 100,
    details: Annotated[bool, "fetch each posting for its description and other details"] = False,
) -> list[JobDict]:
    """
    List active vacancies, newest first.

    ``vacancy_type`` takes the jobs page's tab: ``scientific`` for academic vacancies,
    ``non_scientific`` for the others, or ``all``. ``function_type`` takes the API's job types by
    code or label, and ``company_ids`` takes employer numbers from :func:`companies`. Each keeps the
    vacancies that match any of its values, and different options all apply.

    ``details`` fetches each posting for its country, description, salary, and other fields with one
    more request. The API reads a posting by an ID only a search gives, so ``Stopped.failed`` stays
    empty, and a rerun of the search retries the unread postings.

    Raises:
        ValueError: ``vacancy_type`` is not one of the tabs, ``function_type`` names no job type, or
            a company ID uses characters other than digits 0-9.
    """
    [kind] = _codes("vacancy type", VACANCY_TYPES, [vacancy_type])
    params: dict[str, Any] = {"vacancy_type": kind, "is_active": "true", "ordering": "-start_date"}
    if keyword := query.strip():
        params["search"] = keyword
    params["function_types"] = _codes("function type", FUNCTION_TYPES, function_type)
    params["organisation"] = company_ids or []
    logger.info("searching AcademicTransfer for %r", query)
    meta: dict[str, _CardMeta] = {}
    pages = _pages(fetcher, params, min(PAGE_SIZE, results), meta)
    try:
        jobs = await collect("academictransfer", pages, results)
    except Stopped as stopped:
        # A search page names no employers, so the postings kept still need the lookup. A site that
        # is refusing requests is not sent another one.
        if not isinstance(stopped.__cause__, RateLimited):
            with suppress(Stopped):
                await _name_employers(fetcher, stopped.partial, meta)
        if any(job["company"] is None for job in stopped.partial):
            raise Stopped(
                f"{stopped}. Employer names may be missing", partial=stopped.partial
            ) from stopped
        raise
    await _name_employers(fetcher, jobs, meta)
    if details:
        return await fill_details(fetcher, jobs, _detail_reader(meta), retryable=False)
    return jobs


@checked
async def companies(
    fetcher: Fetcher, name: Annotated[str, "employer name, e.g., 'Leiden University'"]
) -> list[dict[str, str]]:
    """
    Find employers by name.

    Each is an ``{"id", "name"}`` dict, and ``id`` is an employer number that ``search`` takes in
    ``company_ids``. An empty list means AcademicTransfer knows no such employer. A name that
    matches more than ``PAGE_SIZE`` employers returns the first ``PAGE_SIZE``, with a warning.
    """
    query = urlencode({"search": name.strip(), "limit": PAGE_SIZE})
    result = await fetcher.fetch(f"{EMPLOYERS_URL}?{query}")
    names, total = read_json(
        result,
        lambda body: (_employer_names(body), json_page(body, "results", "count")[1]),
        site="academictransfer",
    )
    if total > PAGE_SIZE:
        logger.warning(
            "AcademicTransfer knows %d employers matching %r, and only the first %d are shown. "
            "Use a longer name to narrow them down",
            total,
            name,
            PAGE_SIZE,
        )
    return [{"id": str(number), "name": text} for number, text in names.items() if text]


__all__ = ["companies", "search"]

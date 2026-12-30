"""AcademicTransfer search paging and vacancy parsing tests."""

import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import PagedFetcher, not_found

from jobrake import Stopped
from jobrake.fetchkit import FetchResult
from jobrake.sites import academictransfer

API = "https://api.academictransfer.com/api/v1/vacancies/"
EMPLOYERS = "https://api.academictransfer.com/api/v1/organisations/"
JOBS = "https://www.academictransfer.com/en/jobs/"

# Three vacancies as a search served them on 2026-12-23, without their excerpts and flags.
VU = {
    "id": 98459,
    "external_id": 366787,
    "absolute_url": JOBS
    + "366787/researcher-valorisation-routes-for-equitable-medtech-innovation/",
    "title": "Researcher Valorisation routes for equitable MedTech innovation",
    "city": "Amsterdam",
    "start_date": "2026-12-23T13:18:09.243329+01:00",
    "end_date": "2027-01-10T23:59:59+01:00",
    "language_code": "en",
    "organisation": 710,
}
WUR = {
    "id": 98409,
    "external_id": 366737,
    "absolute_url": JOBS + "366737/senior-communicatieadviseur/",
    "title": "Senior communicatieadviseur",
    "city": "Wageningen",
    "start_date": "2026-12-22T07:20:24.744268+01:00",
    "end_date": "2027-01-18T23:59:59+01:00",
    "language_code": "nl",
    "organisation": 713,
}
UVA = {
    "id": 98397,
    "external_id": 366725,
    "absolute_url": JOBS + "366725/associate-professor-international-criminal-law-02-fte/",
    "title": "Associate Professor International Criminal Law (0.2 fte)",
    "city": "Amsterdam",
    "start_date": "2026-12-22T07:04:17.641822+01:00",
    "end_date": "2027-01-24T23:59:59+01:00",
    "language_code": "en",
    "organisation": 676,
}
# The first vacancy's own answer, fetched the same day, with its texts cut short. It had no
# keywords or department, so those are from vacancies 366743 and 40257. Its last two texts were
# empty, so those are from vacancy 366831, fetched 2026-12-29.
VU_DETAILS = VU | {
    "country_code": "NL",
    "organisation_name": "Vrije Universiteit Amsterdam",
    "department_name": "KVI-Center for Advanced Radiation Technology",
    "description": "The Athena Institute of Vrije Universiteit Amsterdam is looking for a "
    "researcher for one year, starting 1 February 2027.<br><br>",
    "requirements": "<ul> <li>a completed PhD</li> </ul>",
    "contract_terms": "A challenging position in a socially engaged organisation.",
    "additional_info": "<strong>Procedure</strong><br>",
    "organisation_description": "Erasmus University Rotterdam (EUR) is an internationally oriented "
    "university with a strong social orientation in its education and research.",
    "extra_info": "Please submit your application no later than <strong>Friday, January 15, 2027 "
    "before 23:59 CET</strong>.<br><br>",
    "contract_type": 2,
    "education_level": 2,
    "min_salary": 3706,
    "max_salary": 5760,
    "min_weekly_hours": 30.4,
    "max_weekly_hours": 38.0,
    "keywords": ["systemic climate risks", "climate risk assessment"],
    "application_url": "https://mmimir.nu/t-aR1ROScYQiCUuZr4wrtzQQ",
}
# Two of their employers from the lookup, fetched the same day, without logos and addresses.
EMPLOYERS_ANSWER = json.dumps(
    {
        "results": [
            {
                "id": 676,
                "name": "UVA",
                "translations": [
                    {"language_code": "nl", "name": "Universiteit van Amsterdam (UvA)"},
                    {"language_code": "en", "name": "University of Amsterdam (UvA)"},
                ],
            },
            {
                "id": 710,
                "name": "VU",
                "translations": [
                    {"language_code": "nl", "name": "Vrije Universiteit Amsterdam (VU)"},
                    {"language_code": "en", "name": "Vrije Universiteit Amsterdam (VU)"},
                ],
            },
        ],
    }
)
# Two of the employers a lookup of "leiden university" found on 2026-12-29, trimmed the same way.
LEIDEN = [
    {
        "id": 359,
        "name": "LEI",
        "translations": [
            {"language_code": "en", "name": "Leiden University"},
            {"language_code": "nl", "name": "Universiteit Leiden"},
        ],
    },
    {
        "id": 376,
        "name": "LUMC",
        "translations": [
            {"language_code": "en", "name": "Leiden University Medical Center (LUMC)"},
            {"language_code": "nl", "name": "Leids Universitair Medisch Centrum (LUMC)"},
        ],
    },
]
VU_CARD = {
    "site": "academictransfer",
    "id": "366787",
    "url": VU["absolute_url"],
    "title": "Researcher Valorisation routes for equitable MedTech innovation",
    "company": "Vrije Universiteit Amsterdam (VU)",
    "locations": [{"name": "Amsterdam", "city": "Amsterdam"}],
    "date": "2026-12-23",
    "language": "en",
    "posted_at": "2026-12-23T13:18:09.243329+01:00",
    "expires_at": "2027-01-10T23:59:59+01:00",
}


def _answer(*vacancies: object, count: int) -> str:
    return json.dumps({"count": count, "next": None, "previous": None, "results": list(vacancies)})


def test_a_search_reads_each_page_and_names_the_employers():
    fetcher = PagedFetcher([_answer(VU, WUR, count=3), _answer(UVA, count=3), EMPLOYERS_ANSWER])
    jobs = asyncio.run(
        academictransfer.search(fetcher, query=" economics ", vacancy_type="Scientific", results=3)
    )
    assert jobs[0] == VU_CARD
    assert [job["id"] for job in jobs] == ["366787", "366737", "366725"]
    # The lookup left the second employer out.
    assert [job["company"] for job in jobs[1:]] == [None, "University of Amsterdam (UvA)"]
    *pages, lookup = fetcher.requests
    assert lookup == f"{EMPLOYERS}?id=710&id=713&id=676&limit=50"
    assert all(url.startswith(f"{API}?") for url in pages)
    assert [parse_qs(urlsplit(url).query) for url in pages] == [
        {
            "vacancy_type": ["scientific"],
            "is_active": ["true"],
            "ordering": ["-start_date"],
            "search": ["economics"],
            "offset": [str(offset)],
            "limit": ["3"],
        }
        for offset in (0, 2)
    ]


def test_a_search_without_options_asks_for_every_vacancy():
    fetcher = PagedFetcher([_answer(VU, count=1), EMPLOYERS_ANSWER])
    assert asyncio.run(academictransfer.search(fetcher)) == [VU_CARD]
    query = parse_qs(urlsplit(fetcher.requests[0]).query, keep_blank_values=True)
    assert "search" not in query
    assert query["limit"] == ["50"]


def test_filters_send_each_value_as_its_own_parameter():
    fetcher = PagedFetcher([_answer(VU, count=2), _answer(UVA, count=2), EMPLOYERS_ANSWER])
    asyncio.run(
        academictransfer.search(
            fetcher, function_type=["phd", " 22 ", "Postdoc"], company_ids=["710", "676"]
        )
    )
    queries = [parse_qs(urlsplit(url).query) for url in fetcher.requests[:2]]
    # Both pages are filtered.
    assert [query["offset"] for query in queries] == [["0"], ["1"]]
    for query in queries:
        assert query["function_types"] == ["9", "22", "6"]
        assert query["organisation"] == ["710", "676"]


@pytest.mark.parametrize(
    ("options", "match"),
    [
        ({"function_type": ["Dean"]}, "unknown AcademicTransfer function type 'Dean'"),
        ({"company_ids": ["UvA"]}, "academictransfer companies NAME"),
    ],
)
def test_a_filter_value_the_api_would_match_to_nothing_is_refused(options, match):
    with pytest.raises(ValueError, match=match):
        academictransfer.search.check(**options)


def test_a_company_lookup_gives_each_employer_number_and_english_name():
    fetcher = PagedFetcher([json.dumps({"count": 2, "results": LEIDEN})])
    assert asyncio.run(academictransfer.companies(fetcher, " Leiden University ")) == [
        {"id": "359", "name": "Leiden University"},
        {"id": "376", "name": "Leiden University Medical Center (LUMC)"},
    ]
    assert fetcher.requests == [f"{EMPLOYERS}?search=Leiden+University&limit=50"]


def test_a_company_lookup_with_more_matches_than_it_shows_warns(caplog):
    # A search for "university" counted 112 employers on 2026-12-29.
    fetcher = PagedFetcher([json.dumps({"count": 112, "results": LEIDEN})])
    assert len(asyncio.run(academictransfer.companies(fetcher, "university"))) == 2
    assert "Use a longer name" in caplog.text


def test_a_vacancy_without_an_integer_id_is_skipped():
    malformed = [VU | {"external_id": value} for value in (True, None)]
    fetcher = PagedFetcher([_answer(*malformed, WUR, count=3), EMPLOYERS_ANSWER])
    [job] = asyncio.run(academictransfer.search(fetcher))
    assert job["id"] == "366737"


def test_details_fill_each_card_and_keep_a_gone_one():
    fetcher = PagedFetcher(
        [_answer(VU, WUR, count=2), EMPLOYERS_ANSWER, json.dumps(VU_DETAILS), not_found()]
    )
    filled, gone = asyncio.run(academictransfer.search(fetcher, details=True))
    assert filled == VU_CARD | {
        "company": "Vrije Universiteit Amsterdam",
        "locations": [{"name": "Amsterdam, NL", "city": "Amsterdam", "country_code": "NL"}],
        "description": "The Athena Institute of Vrije Universiteit Amsterdam is looking for a "
        "researcher for one year, starting 1 February 2027.\n\n"
        "a completed PhD\n\n"
        "A challenging position in a socially engaged organisation.\n\nProcedure\n\n"
        "Please submit your application no later than Friday, January 15, 2027 before 23:59 CET.",
        "department": "KVI-Center for Advanced Radiation Technology",
        "employment_type": "temporary",
        "education": "University graduate",
        "salary_min": 3706.0,
        "salary_max": 5760.0,
        "apply_url": "https://mmimir.nu/t-aR1ROScYQiCUuZr4wrtzQQ",
        "keywords": ["systemic climate risks", "climate risk assessment"],
        "site_data": {"min_weekly_hours": 30.4, "max_weekly_hours": 38.0},
    }
    assert (gone["id"], "description" in gone) == ("366737", False)
    # The API takes its own ID, not the one in the posting's address.
    assert fetcher.requests[2:] == [f"{API}98459/", f"{API}98409/"]


def test_details_replace_the_fields_an_employer_changed_since_the_search():
    changed = {
        "title": "Researcher MedTech",
        "city": "Utrecht",
        "language_code": "nl",
        "start_date": "2026-12-24T09:00:00+01:00",
        "end_date": "2027-01-24T23:59:59+01:00",
    }
    fetcher = PagedFetcher(
        [_answer(VU, count=1), EMPLOYERS_ANSWER, json.dumps(VU_DETAILS | changed)]
    )
    [job] = asyncio.run(academictransfer.search(fetcher, details=True))
    assert job["title"] == "Researcher MedTech"
    assert job["locations"] == [{"name": "Utrecht, NL", "city": "Utrecht", "country_code": "NL"}]
    assert job["language"] == "nl"
    assert (job["date"], job["posted_at"]) == ("2026-12-24", "2026-12-24T09:00:00+01:00")
    assert job["expires_at"] == "2027-01-24T23:59:59+01:00"


def test_details_leave_out_a_zero_salary_zero_hours_and_boolean_codes():
    zeros = dict.fromkeys(("min_salary", "max_salary", "min_weekly_hours", "max_weekly_hours"), 0)
    codes = {"contract_type": True, "education_level": True}
    fetcher = PagedFetcher(
        [_answer(VU, count=1), EMPLOYERS_ANSWER, json.dumps(VU_DETAILS | zeros | codes)]
    )
    [job] = asyncio.run(academictransfer.search(fetcher, details=True))
    assert job["company"] == "Vrije Universiteit Amsterdam"
    left_out = {"salary_min", "salary_max", "site_data", "employment_type", "education"}
    assert not job.keys() & left_out


def test_an_unread_posting_stops_the_search_and_asks_for_a_rerun():
    failed = FetchResult("stub", status=500)
    fetcher = PagedFetcher([_answer(VU, count=1), EMPLOYERS_ANSWER, failed])
    with pytest.raises(Stopped, match="Rerun the search") as stop:
        asyncio.run(academictransfer.search(fetcher, details=True))
    assert stop.value.partial == [VU_CARD]
    assert stop.value.failed == []


def test_a_failed_later_page_still_names_the_collected_employers():
    fetcher = PagedFetcher(
        [_answer(VU, count=2), FetchResult("stub", status=500), EMPLOYERS_ANSWER]
    )
    with pytest.raises(Stopped, match="HTTP 500") as stop:
        asyncio.run(academictransfer.search(fetcher))
    assert stop.value.partial == [VU_CARD]
    assert "Employer names" not in str(stop.value)
    assert fetcher.requests[2] == f"{EMPLOYERS}?id=710&limit=50"


@pytest.mark.parametrize(
    ("failures", "reason"),
    [
        ([FetchResult("stub", status=500), FetchResult("stub", status=503)], "HTTP 500"),
        # The site refuses requests, so the lookup is not sent.
        ([FetchResult("stub", status=429, headers={"Retry-After": "120"})], "HTTP 429"),
    ],
    ids=["lookup-fails-too", "rate-limited"],
)
def test_a_failed_later_page_without_a_lookup_says_names_are_missing(failures, reason):
    fetcher = PagedFetcher([_answer(VU, count=2), *failures])
    with pytest.raises(Stopped, match=f"{reason}.*Employer names may be missing") as stop:
        asyncio.run(academictransfer.search(fetcher))
    assert stop.value.partial == [VU_CARD | {"company": None}]
    assert len(fetcher.requests) == 1 + len(failures)


def test_a_failed_second_lookup_keeps_the_names_of_the_first():
    # A lookup names at most 50 employers, so the 51st needs a second one.
    vacancies = [
        VU | {"external_id": n, "absolute_url": f"{JOBS}{n}/", "organisation": n}
        for n in range(1, 52)
    ]
    employers = [{"id": n, "name": f"Employer {n}", "translations": []} for n in range(1, 51)]
    fetcher = PagedFetcher(
        [
            _answer(*vacancies, count=51),
            json.dumps({"count": 50, "results": employers}),
            FetchResult("stub", status=500),
        ]
    )
    with pytest.raises(Stopped, match="Employer names may be missing") as stop:
        asyncio.run(academictransfer.search(fetcher))
    names = [job["company"] for job in stop.value.partial]
    assert names == [f"Employer {n}" for n in range(1, 51)] + [None]


@pytest.mark.parametrize(
    ("translations", "company"),
    [
        ([{"language_code": "nl", "name": "Radboudumc"}], "Radboudumc"),
        (
            [{"language_code": "en", "name": " "}, {"language_code": "nl", "name": " Radboudumc "}],
            "Radboudumc",
        ),
        ([], "UMCR"),
    ],
    ids=["no-english-name", "blank-english-name", "no-names"],
)
def test_an_employer_without_an_english_name_goes_by_the_next_best(translations, company):
    employer = {"id": 710, "name": "UMCR", "translations": translations}
    fetcher = PagedFetcher([_answer(VU, count=1), json.dumps({"count": 1, "results": [employer]})])
    [job] = asyncio.run(academictransfer.search(fetcher))
    assert job["company"] == company


def test_a_search_without_matches_looks_up_no_employers():
    fetcher = PagedFetcher([_answer(count=0)])
    assert asyncio.run(academictransfer.search(fetcher)) == []
    assert len(fetcher.requests) == 1

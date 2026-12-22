"""Indeed GraphQL parsing and pagination tests."""

import asyncio
import copy
import json
import logging
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from fakes import PagedFetcher, StubFetcher, ok, rate_limited

from jobrake import Stopped
from jobrake.sites import indeed
from jobrake.utils import site_options


def indeed_payload(keys, cursor=None):
    return {
        "data": {
            "jobSearch": {
                "pageInfo": {"nextCursor": cursor},
                "results": [
                    {
                        "job": {
                            "key": k,
                            "title": f"Job {k}",
                            "datePublished": 1717200000000,
                            "description": {"html": "<p>Economist &amp; analyst</p>"},
                            "location": {"city": "NYC", "admin1Code": "NY", "countryCode": "US"},
                            "employer": {"name": "Acme"},
                        }
                    }
                    for k in keys
                ],
            }
        }
    }


def test_query_escapes_graphql_strings_as_json():
    tricky = 'key\\"quoted'
    first = indeed_payload(["a"], cursor='next\\"')
    fetcher = PagedFetcher([json.dumps(first), json.dumps(indeed_payload([]))])
    asyncio.run(
        indeed.search(
            fetcher,
            query='C:\\jobs "quoted"',
            country="us",
            location='Brussels "center"',
            radius=0,
            company_ids=[tricky],
            attributes=[tricky],
        )
    )
    query, next_query = (body["query"] for body in fetcher.bodies)
    assert 'what: "C:\\\\jobs \\"quoted\\""' in query
    assert 'where: "Brussels \\"center\\"", radius: 0' in query
    assert 'field: "indeedEmployerKey", keys: ["key\\\\\\"quoted"]' in query
    assert 'field: "attributes", keys: ["key\\\\\\"quoted"]' in query
    assert 'cursor: "next\\\\\\""' in next_query
    assert "dateOnIndeed" not in query  # no age limit by default


def test_company_lookup_keeps_usable_keys_in_indeed_order():
    hits = [
        {"employerKey": " fe219df7f711aa73 ", "suggestion": " ABN AMRO "},
        {},
        {"employerKey": 123, "suggestion": "Invalid key"},
        {"employerKey": " ", "suggestion": "Blank key"},
        {"employerKey": "6495c5a19835b81b", "suggestion": None},
        {"employerKey": "6495c5a19835b81b", "suggestion": "Abn amro, bouwfonds"},
    ]
    fetcher = StubFetcher({"suggestions/company": ok(json.dumps(hits))})
    assert asyncio.run(indeed.companies(fetcher, " ABN & AMRO ", country="nl")) == [
        {"id": "fe219df7f711aa73", "name": "ABN AMRO"},
        {"id": "6495c5a19835b81b", "name": "Abn amro, bouwfonds"},
    ]
    params = parse_qs(urlparse(fetcher.requests[0]).query)
    assert params["query"] == ["ABN & AMRO"]
    assert params["country"] == ["NL"]


def test_company_lookup_without_matches_is_empty():
    fetcher = StubFetcher({"suggestions/company": ok("[]")})
    assert asyncio.run(indeed.companies(fetcher, "ABN", country="nl")) == []


@pytest.mark.parametrize("response", [ok("[{}]"), ok("{}"), ok("not JSON"), rate_limited()])
def test_company_lookup_stops_on_a_failed_or_unreadable_answer(response):
    fetcher = StubFetcher({"suggestions/company": response})
    with pytest.raises(Stopped, match="Indeed "):
        asyncio.run(indeed.companies(fetcher, "ABN", country="nl"))


def test_places_lists_edition_suggestions():
    hits = [
        {"suggestion": "Boston, MA", "payload": {"locationType": "CITY", "population": 589141}},
        {},  # a malformed candidate is omitted, keeping its siblings
        {"suggestion": "   ", "payload": {"locationType": "CITY"}},
        {"suggestion": "Boston Common, MA", "payload": {"locationType": {"bad": 1}}},
        {"suggestion": "Boston Massacre Marker, MA", "payload": {"locationType": "MISC"}},
    ]
    fetcher = StubFetcher({"suggestions/location": ok(json.dumps(hits))})
    assert asyncio.run(indeed.places(fetcher, "boston", country="us")) == [
        {"id": "Boston, MA", "name": "Boston, MA"},
        {"id": "Boston Common, MA", "name": "Boston Common, MA"},
        {"id": "Boston Massacre Marker, MA", "name": "Boston Massacre Marker, MA"},
    ]
    assert "country=US" in fetcher.requests[0]


def test_a_lookup_refuses_blank_text_before_any_request():
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="is blank"):
        asyncio.run(indeed.companies(fetcher, " ", country="us"))
    assert fetcher.requests == []


@pytest.mark.parametrize("lookup", [indeed.places, indeed.companies, indeed.attributes])
def test_a_lookup_check_rejects_an_unknown_edition(lookup):
    text = dict.fromkeys(site_options(lookup), "x")  # the lookup's text and its country
    with pytest.raises(ValueError, match="Indeed has no edition for 'SI'"):
        lookup.check(**text | {"country": "si"})


@pytest.mark.parametrize("key", ["1a2b3c4d5e6f7a8b", "A&B", "a=b c"])
def test_a_posting_url_reads_back_as_its_key(key):
    url = indeed.card(f"https://nl.indeed.com/viewjob?{urlencode({'jk': key})}")["url"]
    assert url.startswith("https://nl.indeed.com/viewjob?jk=")
    assert indeed.card(url)["id"] == key


@pytest.mark.parametrize(
    ("country", "code", "host"),
    [
        ("us", "US", "www"),
        ("GB", "GB", "uk"),
        ("my", "MY", "malaysia"),
        (" nl ", "NL", "nl"),
        # checked hands Indeed the alpha-2 code of an alpha-3 code and of UK.
        ("deu", "DE", "de"),
        ("uk", "GB", "uk"),
    ],
)
def test_an_iso_code_selects_its_edition(country, code, host):
    fetcher = StubFetcher({"apis.indeed.com": ok(json.dumps(indeed_payload(["a"])))})
    (job,) = asyncio.run(indeed.search(fetcher, query="x", country=country))
    assert fetcher.headers[0]["indeed-co"] == code
    assert job["url"] == f"https://{host}.indeed.com/viewjob?jk=a"


def test_indeed_parses_and_paginates():
    pages = [indeed_payload(["a", "b"], cursor="next"), indeed_payload(["b", "c"])]

    fetcher = PagedFetcher([json.dumps(page) for page in pages])
    jobs = asyncio.run(indeed.search(fetcher, query="economist", country="us", results=10))
    assert [j["title"] for j in jobs] == ["Job a", "Job b", "Job c"]
    assert jobs[0]["id"] == "a"
    assert jobs[0]["url"] == "https://www.indeed.com/viewjob?jk=a"
    assert jobs[0]["locations"] == [
        {"name": "NYC, NY, US", "city": "NYC", "region": "NY", "country_code": "US"}
    ]
    assert jobs[0]["description"] == "Economist & analyst"
    assert jobs[0]["date"] == "2024-06-01"
    assert "language" not in jobs[0]
    assert len(fetcher.requests) == 2  # stopped when cursor ran out


def test_indeed_stops_a_repeated_cursor_keeping_the_jobs_it_read():
    # The second page repeats the first one's cursor, and its own job is kept.
    fetcher = PagedFetcher([json.dumps(indeed_payload([key], cursor="same")) for key in "ab"])

    with pytest.raises(Stopped, match="cursor of an earlier page") as stop:
        asyncio.run(indeed.search(fetcher, query="x", country="us", results=10))

    assert [job["id"] for job in stop.value.partial] == ["a", "b"]
    assert len(fetcher.requests) == 2


@pytest.mark.parametrize(("served", "warned"), [(1000, True), (999, False)])
def test_indeed_warns_when_its_result_cap_cuts_a_search_short(caplog, served, warned):
    # Indeed serves at most 1000 results per search.
    keys = [f"k{n}" for n in range(served)]
    pages = [keys[start : start + 100] for start in range(0, served, 100)]
    last = len(pages) - 1
    fetcher = PagedFetcher(
        [
            json.dumps(indeed_payload(page, cursor=None if n == last else f"c{n}"))
            for n, page in enumerate(pages)
        ]
    )
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.indeed"):
        jobs = asyncio.run(indeed.search(fetcher, query="x", country="us", results=5000))
    assert len(jobs) == served
    assert ("at most 1000 results" in caplog.text) is warned


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (
            {
                "company_ids": [" fe219df7f711aa73\n"],
                "max_age_hours": 168,
                "remote": True,
                "language": "EN",
                "attributes": ["CF3CP", "\t6QC5F\n", " CF3CP ", " DSQF7 "],
            },
            [
                'filters: [{ date: { field: "dateOnIndeed", start: "168h" } }, '
                '{ keyword: { field: "indeedEmployerKey", keys: ["fe219df7f711aa73"] } }, '
                '{ keyword: { field: "attributes", keys: ["CF3CP", "6QC5F", "DSQF7"] } }, '
                '{ keyword: { field: "language", keys: ["en"] } }]'
            ],
        ),
        ({"remote": True}, ['filters: [{ keyword: { field: "attributes", keys: ["DSQF7"] } }]']),
        ({}, []),
    ],
    ids=["every-filter", "remote", "none"],
)
def test_indeed_requests_full_pages_throughout_a_cursor_chain(filters, expected):
    # Indeed binds the page size to its cursor and rejects a changed limit with BAD_USER_INPUT,
    # so every request in a chain asks for a full page.
    pages = [indeed_payload(["a", "b"], cursor="next"), indeed_payload(["b", "c", "d"])]
    fetcher = PagedFetcher([json.dumps(page) for page in pages])
    given = copy.deepcopy(filters)
    jobs = asyncio.run(
        indeed.search(fetcher, query="x", country="us", results=3, location="Seattle", **filters)
    )
    # The second page overlaps the first, and the final slice returns three unique jobs.
    assert [job["id"] for job in jobs] == ["a", "b", "c"]
    first, second = (body["query"] for body in fetcher.bodies)
    assert [line.strip() for line in first.splitlines() if "filters:" in line] == expected
    assert 'what: "x"' in first
    assert 'where: "Seattle"' in first
    assert "limit: 100" in first
    assert "language" in first.split()
    assert second.replace('cursor: "next"', "") == first
    assert filters == given  # the caller's lists stay as passed


def test_indeed_graphql_error_reports_the_indeed_message():
    rejected = {
        "data": None,
        "errors": [{"message": "BAD_USER_INPUT: Requested limit modified during pagination"}],
    }
    pages = [indeed_payload(["a"], cursor="next"), rejected]
    fetcher = PagedFetcher([json.dumps(page) for page in pages])
    with pytest.raises(Stopped, match=r"BAD_USER_INPUT.*Kept the 1 posting collected") as stop:
        asyncio.run(indeed.search(fetcher, query="x", country="us", results=10))
    assert [job["id"] for job in stop.value.partial] == ["a"]  # earlier pages survive


@pytest.mark.parametrize("language", ["", "e", "eng", "12", "e1", "éé"])
def test_indeed_rejects_a_language_before_any_request(language):
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="two ASCII letters"):
        asyncio.run(indeed.search(fetcher, query="x", country="us", language=language))
    assert fetcher.requests == []


def test_indeed_skips_malformed_results_and_keeps_valid_siblings():
    payload = indeed_payload(["a", "b"])
    results = payload["data"]["jobSearch"]["results"]
    results[1:1] = [
        {"job": None},  # Indeed sent a null job
        {"job": {"key": None, "title": "Job null-key"}},  # would become id "" and jk=None
        {"job": {"key": "", "title": "Job empty-key"}},
        {"job": {"key": "   ", "title": "Job blank-key"}},
        {"no-job-key": True},
    ]
    fetcher = StubFetcher({"apis.indeed.com": ok(json.dumps(payload))})
    jobs = asyncio.run(indeed.search(fetcher, query="x", country="us"))
    assert [job["id"] for job in jobs] == ["a", "b"]


def test_indeed_all_malformed_page_keeps_paginating():
    bad = indeed_payload(["a"], cursor="next")
    bad["data"]["jobSearch"]["results"] = [{"job": None}]
    pages = [bad, indeed_payload(["b"])]

    fetcher = PagedFetcher([json.dumps(page) for page in pages])
    jobs = asyncio.run(indeed.search(fetcher, query="x", country="us", results=10))
    assert [job["id"] for job in jobs] == ["b"]  # the cursor survives the bad page


def test_indeed_malformed_later_page_keeps_collected_jobs():
    pages = [indeed_payload(["a"], cursor="next"), {"data": {"jobSearch": None}}]
    fetcher = PagedFetcher([json.dumps(page) for page in pages])
    # The message names the caught error.
    with pytest.raises(Stopped, match="TypeError") as stop:
        asyncio.run(indeed.search(fetcher, query="x", country="us", results=10))
    assert [job["id"] for job in stop.value.partial] == ["a"]


# A posting of Indeed's search API, fetched 2026-12-22, with its description cut to the first
# sentence and its attributes to those jobrake reads plus two it leaves out.
POSTING = {
    "key": "7d5b43132c74afc5",
    "title": "International Trade Analyst",
    "language": "en",
    "datePublished": 1796796000000,
    "expirationDate": 1797919200000,
    "description": {
        "html": '<div><h2 class="jobSectionHeader"><b>Summary</b></h2>\n<p>The U.S. International '
        "Trade Commission is an independent Federal agency.</p></div>"
    },
    "location": {
        "city": "Washington",
        "admin1Code": "DC",
        "countryCode": "US",
        "latitude": 38.89632,
        "longitude": -76.999306,
    },
    "employer": {
        "name": "United States International Trade Commission",
        "relativeCompanyPageUrl": "/cmp/United-States-International-Trade-Commission",
        "dossier": {
            "images": {
                "squareLogoUrl": "https://d2q79iu7y748jz.cloudfront.net/s/_squarelogo/256x256/"
                "efc260348edead01cfec80462e466323"
            }
        },
    },
    "recruit": {"viewJobUrl": "https://www.usajobs.gov:443/job/895886200"},
    "compensation": {
        "baseSalary": {"unitOfWork": "YEAR", "range": {"min": 169279.0, "max": 197200.0}},
        "currencyCode": "USD",
    },
    "attributes": [
        {"label": "Statistics"},
        {"label": "Full-time"},
        {"label": "Hybrid work"},
        {"label": "In-person"},
    ],
}


def rich_job(**overrides):
    return POSTING | overrides


def parse_one(job):
    payload = {"data": {"jobSearch": {"pageInfo": {}, "results": [{"job": job}]}}}
    fetcher = StubFetcher({"apis.indeed.com": ok(json.dumps(payload))})
    (parsed,) = asyncio.run(indeed.search(fetcher, query="x", country="us"))
    return parsed


def test_a_posting_parses_into_a_whole_record():
    assert parse_one(POSTING) == {
        "site": "indeed",
        "id": "7d5b43132c74afc5",
        "url": "https://www.indeed.com/viewjob?jk=7d5b43132c74afc5",
        "title": "International Trade Analyst",
        "company": "United States International Trade Commission",
        "locations": [
            {
                "name": "Washington, DC, US",
                "city": "Washington",
                "region": "DC",
                "country_code": "US",
                "latitude": 38.89632,
                "longitude": -76.999306,
            }
        ],
        "date": "2026-12-09",
        "description": "Summary\nThe U.S. International Trade Commission is an independent Federal "
        "agency.",
        "language": "en",
        "company_url": "https://www.indeed.com/cmp/United-States-International-Trade-Commission",
        "company_logo": "https://d2q79iu7y748jz.cloudfront.net/s/_squarelogo/256x256/"
        "efc260348edead01cfec80462e466323",
        "employment_type": "full_time",
        "workplace_type": "hybrid",
        "salary_min": 169279.0,
        "salary_max": 197200.0,
        "salary_currency": "USD",
        "salary_period": "YEAR",
        "posted_at": "2026-12-09T06:00:00+00:00",
        "expires_at": "2026-12-22T06:00:00+00:00",
        "apply_url": "https://www.usajobs.gov:443/job/895886200",
    }


def test_a_padded_posting_key_is_stripped():
    job = parse_one(rich_job(key=" padded "))
    assert (job["id"], job["url"]) == ("padded", "https://www.indeed.com/viewjob?jk=padded")


def test_indeed_omits_the_detail_a_posting_lacks():
    job = parse_one(
        rich_job(compensation=None, recruit=None, attributes=[], employer=None, language="   ")
    )
    # untagged is not evidence of on-site
    assert {"salary_min", "apply_url", "employment_type", "workplace_type", "language"}.isdisjoint(
        job
    )


@pytest.mark.parametrize(
    ("period", "salary_range", "salary"),
    [
        # AtLeast has no upper bound.
        ("HOUR", {"min": 38.2}, {"salary_min": 38.2, "salary_period": "HOUR"}),
        (
            "YEAR",
            {"value": 120000.0},
            {"salary_min": 120000.0, "salary_max": 120000.0, "salary_period": "YEAR"},
        ),
    ],
)
def test_indeed_single_bound_salaries(period, salary_range, salary):
    compensation = {"baseSalary": {"unitOfWork": period, "range": salary_range}}
    job = parse_one(rich_job(compensation=compensation))
    assert {key: value for key, value in job.items() if key.startswith("salary_")} == salary


def test_a_description_keeps_requirements_written_in_braces():
    text = "Required {python: 3 years; sql: 2 years}"
    assert parse_one(rich_job(description={"html": f"<p>{text}</p>"}))["description"] == text


def test_indeed_reads_the_workplace_from_its_exact_tags():
    def workplace(*labels):
        job = parse_one(rich_job(attributes=[{"label": label} for label in labels]))
        return job.get("workplace_type")

    assert workplace("Remote") == "remote"
    assert workplace("Remote sensing observations") is None  # a skill, not a workplace
    # Tags from postings that Indeed's hybrid filter returned on 2026-10-28.
    assert workplace("Hybrid work", "Office") == "hybrid"
    assert workplace("Remote", "Hybrid work") is None  # tags that disagree state neither


def test_attribute_lookup_preserves_distinct_codes_and_skips_malformed_entries():
    entries = [
        {"key": " 4N39D ", "label": " Economics "},
        {"key": "5DH8C", "label": "Economics"},
        {"key": "4N39D", "label": "Economics"},
        {"key": "", "label": "Missing code"},
        {"key": "INVALID", "label": None},
        None,
    ]
    payload = {
        "data": {
            "jobSearch": {
                "results": [
                    {"job": {"attributes": entries}},
                    None,
                    {"job": {"attributes": []}},
                ]
            }
        }
    }

    fetcher = StubFetcher({"apis.indeed.com": ok(json.dumps(payload))})
    assert asyncio.run(indeed.attributes(fetcher, 'data "scientist"', country="nl")) == [
        {"id": "4N39D", "name": "Economics"},
        {"id": "5DH8C", "name": "Economics"},
    ]
    assert fetcher.headers[0]["indeed-co"] == "NL"
    graphql = fetcher.bodies[0]["query"]
    assert "attributes { key label }" in graphql
    assert "limit: 100" in graphql
    assert json.dumps('data "scientist"') in graphql
    assert "filters:" not in graphql
    assert len(fetcher.requests) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"data": {"jobSearch": {"results": []}}},
        {"data": {"jobSearch": {"results": [{"job": {"attributes": []}}]}}},
    ],
)
def test_attribute_lookup_without_codes_is_empty(payload):
    fetcher = StubFetcher({"apis.indeed.com": ok(json.dumps(payload))})
    assert asyncio.run(indeed.attributes(fetcher, "data", country="us")) == []


@pytest.mark.parametrize(
    ("response", "message"),
    [
        # Indeed's own message, as a search reports the same answer.
        (
            ok(json.dumps({"data": None, "errors": [{"message": "unavailable"}]})),
            "Indeed reported 'unavailable'",
        ),
        (ok(json.dumps({"data": {"jobSearch": {"results": {}}}})), "cannot read"),
        (
            ok(json.dumps({"data": {"jobSearch": {"results": [{"job": {"attributes": [None]}}]}}})),
            "cannot read",
        ),
        (ok("null"), "cannot read"),
        (ok("not json"), "cannot read"),
        (rate_limited(), "HTTP 429"),
    ],
)
def test_attribute_lookup_stops_on_a_failed_or_unreadable_answer(response, message):
    fetcher = StubFetcher({"apis.indeed.com": response})
    with pytest.raises(Stopped, match=message):
        asyncio.run(indeed.attributes(fetcher, "data", country="us"))

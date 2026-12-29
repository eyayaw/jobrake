"""Adzuna mobile app API signing, paging, parsing, and details tests."""

import asyncio
import json
from collections.abc import Sequence
from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import PagedFetcher, StubFetcher, ok

from jobrake import Stopped, identify
from jobrake.fetchkit import FetchResult
from jobrake.models import JobDict
from jobrake.sites import adzuna

SESSION_BODY = json.dumps({"sid": "224409-test-sid", "domain": {}})
SESSION_OK = FetchResult(
    url="stub",
    status=200,
    text=SESSION_BODY,
    headers={
        "Set-Cookie": "session=jwt-session-token; domain=.adzuna.com; path=/; secure, "
        "dcid2=abc; domain=.adzuna.co.uk; path=/"
    },
)

# Three cards trimmed from app.adzuna.com/app/jobs/search (fetched 2026-11-23 / 2026-11-24):
# 1. tracker_hash + predicted salary
# 2. direct_link details page (no tracker_hash) + advertised monthly salary
# 3. tracker_hash + advertised monthly salary, which get_ad annualizes
CARDS: list[dict[str, object]] = [
    {
        "id": "5575618204",
        "title": "Commodities Macro Analyst",
        "company": "DRW",
        "location_raw": "London",
        "modified": "2026-10-07T09:22:56Z",
        "salary_raw": "48218.167969",
        "salary_is_predicted": True,
        "tracker_hash": "34A96E34FD9080B4AABE2D69D455929946AE75F2",
        "source_logo": "images/logo/jobs/partners/partner.png",
    },
    {
        "id": "5960371925",
        "title": "Economist",
        "company": "Cameron Clarke Associates",
        "location_raw": "London, UK, WC1X 8HB",
        "modified": "2026-11-23T14:36:40Z",
        "salary_raw": "£3,500-£4,000 Gross per Month",
        "salary_is_predicted": False,
        "contract_time": "full_time",
        "contract_type": "permanent",
        "direct_link": "/jobs/details/5960371925?utm_medium=mobile-app&utm_source=android-app",
    },
    {
        "id": "5960462755",
        "title": "Economist",
        "company": "International Coffee Organisation",
        "location_raw": "London",
        "modified": "2026-11-20T06:28:33Z",
        "salary_raw": "£3500 - £4000/month",
        "salary_is_predicted": False,
        "contract_time": "full_time",
        "tracker_hash": "75CAB68752888CCC8A51DCC9052E14E1C74AC988",
    },
]

# Trimmed from app.adzuna.com/app/jobs/get_ad for 5575618204 (predicted salary, fetched 2026-11-23).
AD_PREDICTED = {
    "ad": {
        "id": "5575618204",
        "title": "Commodities Macro Analyst",
        "company": "DRW",
        "location_raw": "London",
        "locations": [
            {"id": 86384, "level": 2, "name": "London", "lat": "51.503378", "lng": "-0.139134"},
            {"id": 86383, "level": 1, "name": "UK", "lat": None, "lng": None},
        ],
        "description": "<p><strong>DRW</strong> is a trading firm.</p>",
        "salary_min": None,
        "salary_max": None,
        "salary_predicted": "48218",
        "salary_is_predicted": 1,
        "created": "2026-01-09T09:31:41",
        "valid_through": "2026-12-07T09:56:49",
        "contract_time": None,
        "contract_type": None,
        "url": "https://www.adzuna.co.uk/jobs/land/ad/5575618204?utm_medium=mobile-app",
        "url_with_ga": "https://boards.greenhouse.io/drweng/jobs/7518800?utm_source=adzuna",
        "source": {"site": "SourceStack", "currency_code": "GBP"},
        "category": {"label": "Accounting & Finance Jobs"},
        "is_deleted": 0,
    }
}

# Trimmed from app.adzuna.com/app/jobs/get_ad for 5960462755 (advertised salary, fetched 2026-11-24).
AD_ADVERTISED = {
    "ad": {
        "id": "5960462755",
        "title": "Economist",
        "company": "International Coffee Organisation",
        "location_raw": "London",
        "locations": [
            {"id": 86384, "level": 2, "name": "London", "lat": "51.503378", "lng": "-0.139134"},
            {"id": 86383, "level": 1, "name": "UK", "lat": None, "lng": None},
        ],
        "description": "<p>Research and statistics on the coffee economy.</p>",
        "salary_min": "42000",
        "salary_max": "48000",
        "salary_raw": "£3500 - £4000/month",
        "salary_is_predicted": 0,
        "created": "2026-11-10T15:40:23",
        "valid_through": "2026-12-08T00:43:59",
        "contract_time": "full_time",
        "contract_type": None,
        "url": "https://www.adzuna.co.uk/jobs/land/ad/5960462755?utm_medium=mobile-app",
        "url_with_ga": "https://click.appcast.io/t/example?utm_source=adzuna",
        "source": {"site": "CV-Library", "currency_code": "GBP"},
        "category": {"label": "Scientific & QA Jobs"},
        "is_deleted": 0,
    }
}

# Trimmed from www.adzuna.co.uk/jobs/details/5960371925?utm_medium=mobile-app&utm_source=android-app
# (fetched 2026-11-24). Notice baseSalary mislabels £3,500-£4,000/month as YEAR, so jobrake ignores it.
# The country is a name here, as on Australia's pages, where GB's give its code.
DIRECT_HTML = (
    '<html><head><script type="application/ld+json">'
    '{"@type": "JobPosting", "title": "Economist", "employmentType": ["FULL_TIME"],'
    ' "datePosted": "2026-11-10T10:12:00", "validThrough": "2026-12-07T20:48:12",'
    ' "industry": "Scientific & QA",'
    ' "hiringOrganization": {"@type": "Organization", "name": "Cameron Clarke Associates"},'
    ' "jobLocation": {"@type": "Place", "address": {"addressLocality": "Finsbury",'
    ' "addressRegion": "Central London", "addressCountry": "United Kingdom"},'
    ' "geo": {"latitude": "51.523729", "longitude": "-0.114816"}},'
    ' "baseSalary": {"currency": "GBP", "value": {"minValue": "3500", "maxValue": "4000",'
    ' "unitText": "YEAR"}},'
    ' "description": "<p>Support the global coffee sector.</p>"}'
    "</script></head><body></body></html>"
)


def _search_page(docs: Sequence[object], total: int) -> str:
    return json.dumps({"contract": {"results": {"docs": docs, "pager": {"total_entries": total}}}})


def _numbered(count: int, start: int = 1) -> list[dict[str, object]]:
    return [{**CARDS[0], "id": str(5000000000 + index)} for index in range(start, start + count)]


def _details_search(
    cards: list[dict[str, object]], answers: dict[str, FetchResult], country: str = "gb"
) -> tuple[StubFetcher, list[JobDict]]:
    fetcher = StubFetcher(
        {
            "start_session": SESSION_OK,
            "/search?": ok(_search_page(cards, total=len(cards))),
            **answers,
        }
    )
    return fetcher, asyncio.run(adzuna.search(fetcher, country=country, details=True))


def test_signature_matches_android_app_vparamgenerator() -> None:
    # Pinned against com.adzuna.api.VParamGenerator (v1.7.0).
    assert (
        adzuna._sign("jobs", "/start_session", None, 1)  # noqa: SLF001  signer contract test
        == "BDBCBFBTUDUWKJXGSGHJVGVKUJJVDVVHSTXBUSFHFUFGJBD"
    )
    assert (
        adzuna._sign("jobs", "/search", "224409-test-sid", 2)  # noqa: SLF001
        == "BDBCBFFKJCXGVJSCISDGIVCBVSFWHDEWXGUESKJSWTEGUEJ"
    )
    assert (
        adzuna._sign("jobs_DE", "/start_session", None, 1)  # noqa: SLF001
        == "BDBCBFBGUSUGWIVTEUTBGHCWGUTGHCVCJTFDVCGWFVTDVSW"
    )


def test_search_starts_a_session_forwards_its_cookie_and_parses_cards() -> None:
    malformed: list[object] = [{"title": "No ID"}, {"id": True}, {"id": "abc"}, "not an object"]
    numeric = {**CARDS[2], "id": 5960462755}
    fetcher = PagedFetcher([SESSION_OK, _search_page([*CARDS[:2], numeric, *malformed], total=7)])
    jobs = asyncio.run(adzuna.search(fetcher, country="gb", query="economist", location="London"))

    start_query = parse_qs(urlsplit(fetcher.requests[0]).query)
    search_query = parse_qs(urlsplit(fetcher.requests[1]).query)
    assert "/app/jobs/start_session?" in fetcher.requests[0]
    assert start_query["counter"] == ["1"]
    assert start_query["app_version"] == ["1.7.0"]
    assert "/app/jobs/search?" in fetcher.requests[1]
    assert search_query["counter"] == ["2"]
    assert search_query["q"] == ["economist"]
    assert search_query["w"] == ["London"]
    assert search_query["p"] == ["1"]
    assert search_query["pp"] == ["50"]
    assert fetcher.headers[1] == {"Cookie": "session=jwt-session-token"}

    assert jobs == [
        {
            "site": "adzuna",
            "id": "5575618204",
            "url": "https://www.adzuna.co.uk/jobs/land/ad/5575618204",
            "title": "Commodities Macro Analyst",
            "company": "DRW",
            "locations": [{"name": "London", "country_code": "GB"}],
            "date": "2026-10-07",
        },
        {
            "site": "adzuna",
            "id": "5960371925",
            "url": "https://www.adzuna.co.uk/jobs/details/5960371925",
            "title": "Economist",
            "company": "Cameron Clarke Associates",
            "locations": [{"name": "London, UK, WC1X 8HB", "country_code": "GB"}],
            "date": "2026-11-23",
            "employment_type": "full_time",
            "site_data": {"contract_type": "permanent"},
        },
        {
            "site": "adzuna",
            "id": "5960462755",
            "url": "https://www.adzuna.co.uk/jobs/land/ad/5960462755",
            "title": "Economist",
            "company": "International Coffee Organisation",
            "locations": [{"name": "London", "country_code": "GB"}],
            "date": "2026-11-20",
            "employment_type": "full_time",
        },
    ]


def test_a_session_with_a_blank_id_stops_before_the_search() -> None:
    fetcher = PagedFetcher([ok(json.dumps({"sid": "  ", "domain": {}}))])
    with pytest.raises(Stopped, match="Adzuna ") as stop:
        asyncio.run(adzuna.search(fetcher, country="gb"))
    assert stop.value.partial == []
    assert len(fetcher.requests) == 1


def test_a_session_without_a_cookie_still_searches() -> None:
    fetcher = PagedFetcher([ok(SESSION_BODY), _search_page(CARDS[:1], total=1)])
    [job] = asyncio.run(adzuna.search(fetcher, country="gb"))
    assert job["id"] == "5575618204"
    assert fetcher.headers[1] == {}


@pytest.mark.parametrize(
    ("country", "context", "max_age_hours", "radius_sent", "days_sent"),
    [
        ("uk", "jobs", 25, "10", "2"),  # GB takes the radius in miles: 16 km -> 10 miles
        ("DEU", "jobs_DE", 24, "16", "1"),
    ],
)
def test_search_routes_the_edition_and_converts_radius_and_age(
    country: str, context: str, max_age_hours: int, radius_sent: str, days_sent: str
) -> None:
    fetcher = PagedFetcher([SESSION_OK, _search_page([], total=0)])
    asyncio.run(
        adzuna.search(
            fetcher,
            country=country,
            location="Berlin",
            radius=16,
            max_age_hours=max_age_hours,
            results=5,
        )
    )
    assert f"/app/{context}/start_session?" in fetcher.requests[0]
    assert f"/app/{context}/search?" in fetcher.requests[1]
    query = parse_qs(urlsplit(fetcher.requests[1]).query)
    assert query["d"] == [radius_sent]
    assert query["f"] == [days_sent]
    assert query["pp"] == ["5"]


def test_search_asks_for_each_page_by_number() -> None:
    # One card repeats across the page boundary.
    page1 = _search_page(_numbered(50, start=1), total=80)
    page2 = _search_page(_numbered(30, start=50), total=80)
    fetcher = PagedFetcher([SESSION_OK, page1, page2])
    jobs = asyncio.run(adzuna.search(fetcher, country="gb", results=100))
    assert len(jobs) == 79
    assert parse_qs(urlsplit(fetcher.requests[2]).query)["p"] == ["2"]


@pytest.mark.parametrize(("per_page", "total"), [(50, 5000), (10, 800)])
def test_search_stops_at_the_page_cap_and_warns(caplog, per_page: int, total: int) -> None:
    # Adzuna answers a page past the cap with the last one again, so short pages stop at the cap
    # too, and warn though the reported total fits in 20 full pages.
    pages = [
        _search_page(_numbered(per_page, start=1 + per_page * index), total=total)
        for index in range(adzuna.MAX_PAGES)
    ]
    fetcher = PagedFetcher([SESSION_OK, *pages, pages[-1]])
    jobs = asyncio.run(adzuna.search(fetcher, country="gb", results=1500))
    assert len(jobs) == per_page * adzuna.MAX_PAGES
    assert len(fetcher.requests) == 1 + adzuna.MAX_PAGES
    assert "Adzuna serves at most 20 pages per search" in caplog.text


def test_details_read_get_ad_and_leave_a_predicted_salary_out() -> None:
    _, [job] = _details_search(CARDS[:1], {"id=5575618204": ok(json.dumps(AD_PREDICTED))})
    assert job["description"] == "DRW is a trading firm."
    assert job["apply_url"] == "https://boards.greenhouse.io/drweng/jobs/7518800?utm_source=adzuna"
    assert job["date"] == "2026-01-09"
    assert job["posted_at"] == "2026-01-09T09:31:41"
    assert job["expires_at"] == "2026-12-07T09:56:49"
    assert job["locations"] == [
        {"name": "London", "country_code": "GB", "latitude": 51.503378, "longitude": -0.139134}
    ]
    assert job["site_data"] == {"category": "Accounting & Finance Jobs", "source": "SourceStack"}
    assert "salary_min" not in job


def test_details_read_a_direct_link_page_and_ignore_its_mislabeled_salary() -> None:
    # Only the page can fill the other fields.
    card = {key: CARDS[1][key] for key in ("id", "direct_link")}
    _, jobs = _details_search([card], {"/jobs/details/5960371925": ok(DIRECT_HTML)})
    assert jobs == [
        {
            "site": "adzuna",
            "id": "5960371925",
            "url": "https://www.adzuna.co.uk/jobs/details/5960371925",
            "title": "Economist",
            "company": "Cameron Clarke Associates",
            "locations": [
                {
                    "name": "Finsbury, Central London, GB",
                    "city": "Finsbury",
                    "region": "Central London",
                    "country_code": "GB",
                    "latitude": 51.523729,
                    "longitude": -0.114816,
                }
            ],
            "date": "2026-11-10",
            "description": "Support the global coffee sector.",
            "employment_type": "full_time",
            "posted_at": "2026-11-10T10:12:00",
            "expires_at": "2026-12-07T20:48:12",
            "site_data": {"category": "Scientific & QA"},
        }
    ]


def test_details_read_the_yearly_salary_adzuna_works_out_from_a_monthly_one() -> None:
    # Only the ad can fill the other fields.
    card = {key: CARDS[2][key] for key in ("id", "tracker_hash")}
    _, jobs = _details_search([card], {"id=5960462755": ok(json.dumps(AD_ADVERTISED))})
    assert jobs == [
        {
            "site": "adzuna",
            "id": "5960462755",
            "url": "https://www.adzuna.co.uk/jobs/land/ad/5960462755",
            "title": "Economist",
            "company": "International Coffee Organisation",
            "locations": [
                {
                    "name": "London",
                    "country_code": "GB",
                    "latitude": 51.503378,
                    "longitude": -0.139134,
                }
            ],
            "date": "2026-11-10",
            "description": "Research and statistics on the coffee economy.",
            "employment_type": "full_time",
            "salary_min": 42000.0,
            "salary_max": 48000.0,
            "salary_currency": "GBP",
            "salary_period": "YEAR",
            "posted_at": "2026-11-10T15:40:23",
            "expires_at": "2026-12-08T00:43:59",
            "apply_url": "https://click.appcast.io/t/example?utm_source=adzuna",
            "site_data": {"category": "Scientific & QA Jobs", "source": "CV-Library"},
        }
    ]


def test_details_read_a_land_link_and_fall_back_to_the_edition() -> None:
    land_card = {
        **CARDS[0],
        "id": "5968091702",
        "tracker_hash": None,
        "direct_link": "/land/ad/5968091702?utm_medium=mobile-app&v="
        "1D4CE7104B58E54C5AD65BC5AD123BB3ECEDD44F",
    }
    blank_fields = {
        "ad": {
            **AD_ADVERTISED["ad"],
            "location_raw": "   ",
            "source": {"site": "CV-Library", "currency_code": "  "},
        }
    }
    # A repeat of the card without its hash leaves the first card's hash to read.
    fetcher, [job] = _details_search(
        [land_card, {**land_card, "direct_link": None}],
        {"id=5968091702": ok(json.dumps(blank_fields))},
        country="de",
    )
    assert "vhash=1D4CE7104B58E54C5AD65BC5AD123BB3ECEDD44F" in fetcher.requests[2]
    assert job["description"] == "Research and statistics on the coffee economy."
    assert job["salary_currency"] == "EUR"
    assert job["locations"][0]["name"] == "London"


def test_details_keep_the_card_of_a_deleted_ad() -> None:
    deleted = {"ad": {**AD_PREDICTED["ad"], "is_deleted": 1}}
    _, [job] = _details_search(CARDS[:1], {"id=5575618204": ok(json.dumps(deleted))})
    assert job["title"] == "Commodities Macro Analyst"
    assert "description" not in job


@pytest.mark.parametrize("status", [404, 410])
@pytest.mark.parametrize(
    ("card", "address"),
    [(CARDS[0], "/get_ad?"), (CARDS[1], "/jobs/details/5960371925")],
    ids=["get-ad", "details-page"],
)
def test_details_keep_the_card_of_a_gone_ad(card, address: str, status: int) -> None:
    _, [job] = _details_search([card], {address: FetchResult("stub", status)})
    assert job["title"] == card["title"]
    assert "description" not in job


@pytest.mark.parametrize(
    "head",
    [
        "",
        # JSON-LD without a place or description leaves the card's place and the page body.
        '<head><script type="application/ld+json">'
        '{"@type": "JobPosting", "title": "Economist"}</script></head>',
    ],
    ids=["no-json-ld", "sparse-json-ld"],
)
def test_details_read_a_details_page_body(head: str) -> None:
    link = "/details/5954501613?utm_medium=mobile-app&utm_source=android-app"
    card = {**CARDS[1], "id": "5954501613", "location_raw": "Munich", "direct_link": link}
    html = (
        f'<html>{head}<body><section class="adp-body"><p>Munich role.</p></section></body></html>'
    )
    _, [job] = _details_search([card], {"/details/5954501613": ok(html)}, country="de")
    assert job["description"] == "Munich role."
    assert job["locations"] == [{"name": "Munich", "country_code": "DE"}]


def test_details_stop_on_a_get_ad_answer_without_an_ad() -> None:
    answers = {"id=5575618204": ok(json.dumps({"error": "rate limited"}))}
    with pytest.raises(Stopped, match="Rerun the search to retry") as stop:
        _details_search(CARDS[:1], answers)
    # Adzuna has no postings to retry a URL with, so the CLI names no retry command.
    assert stop.value.failed == []
    assert len(stop.value.partial) == 1


def test_details_stop_on_a_click_out_link_without_reading_it() -> None:
    # A link with /details/ only in its query clicks out, so it names no details page to read.
    click_out = {
        **CARDS[0],
        "tracker_hash": None,
        "direct_link": "/land/ad/5575618204?r=/details/1",
    }
    fetcher = StubFetcher(
        {"start_session": SESSION_OK, "/search?": ok(_search_page([click_out], total=1))}
    )
    with pytest.raises(Stopped) as stop:
        asyncio.run(adzuna.search(fetcher, country="gb", details=True))
    assert stop.value.partial[0]["url"] == "https://www.adzuna.co.uk/jobs/land/ad/5575618204"
    assert len(fetcher.requests) == 2


def test_card_and_identify_read_adzuna_urls_and_reject_others() -> None:
    assert identify("https://www.adzuna.co.uk/jobs/land/ad/5575618204?v=ABC") == (
        "adzuna",
        "5575618204",
    )
    assert identify("https://www.adzuna.co.uk/jobs/details/5960371925") == ("adzuna", "5960371925")
    assert identify("https://www.adzuna.de/land/ad/5954501613") == ("adzuna", "5954501613")
    assert identify("https://adzuna.com/details/5794344677") == ("adzuna", "5794344677")
    assert identify("https://www.adzuna.co.uk/jobs/search?q=economist") is None
    assert identify("https://evil@www.adzuna.co.uk/jobs/land/ad/5575618204") is None
    assert identify("https://www.adzuna.co.uk:8443/jobs/land/ad/5575618204") is None
    with pytest.raises(ValueError, match="not an Adzuna posting URL"):
        adzuna.card("https://www.adzuna.co.uk/jobs/search")

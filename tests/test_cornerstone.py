"""Cornerstone career site bootstrap, parsing, filtering, and paging tests."""

import asyncio
import json

import pytest
from fakes import PagedFetcher, StubFetcher, network_down, not_found, ok

from jobrake import Stopped
from jobrake.fetchkit import FetchResult
from jobrake.sites import cornerstone

WB_BOARD = "https://worldbankgroup.csod.com/ux/ats/careersite/1/home?c=worldbankgroup"
WB_API = "https://us.api.csod.com/rec-job-search/external/jobs"
HENKEL_BOARD = "https://henkel.csod.com/ux/ats/careersite/1/home?c=henkel"
HENKEL_API = "https://eu-fra.api.csod.com/rec-job-search/external/jobs"


def board_html(
    *,
    corp: str = "worldbankgroup",
    cloud: str = "https://us.api.csod.com/",
    token: str = "anon-token-1",
    culture_id: int = 1,
    culture_name: str = "en-US",
) -> str:
    context = {
        "corp": corp,
        "user": -100,
        "cultureID": culture_id,
        "cultureName": culture_name,
        "endpoints": {"cloud": cloud, "api": "/"},
        "token": token,
    }
    return (
        "<!DOCTYPE html><html><body>"
        f"<script>if(!csod.context || !csod.context.token) csod.context={json.dumps(context)};</script>"
        "</body></html>"
    )


# Two requisitions from World Bank Group (fetched 2026-11-23/24), with descriptions trimmed.
WB_REQUISITIONS = [
    {
        "requisitionId": 39579,
        "postingEffectiveDate": "11/23/2026",
        "postingExpirationDate": "12/8/2026",
        "displayJobTitle": "Regional Industry Director, FIG- West, Central and North Africa",
        "locations": [{"city": "Abidjan", "country": "CI"}, {"city": "Dakar", "country": "SN"}],
        "externalDescription": " At the International Finance Corporation (IFC), you will lead FIG. ",
    },
    {
        "requisitionId": 39580,
        "postingEffectiveDate": "11/23/2026",
        "postingExpirationDate": "12/9/2026",
        "displayJobTitle": "Senior Economist",
        "locations": [{"city": "Washington, DC", "state": "DC", "country": "US"}],
        "externalDescription": " Conduct macroeconomic analysis for country programs. ",
    },
]

# One requisition from Henkel's EU board (fetched 2026-11-24), with en-GB date and "-" expiration.
HENKEL_REQUISITION = {
    "requisitionId": 90427,
    "postingEffectiveDate": "24/11/2026",
    "postingExpirationDate": "-",
    "displayJobTitle": "IT Service Engineer (Digital Solutions)",
    "locations": [
        {"city": "Makati City", "country": "PH"},
        {"city": "Makati", "state": "NATIONAL CAPITAL REGION", "country": "PH"},
    ],
    "externalDescription": " About this Position Build reliable IT services. ",
}


def page(requisitions, total=None):
    total = len(requisitions) if total is None else total
    return json.dumps(
        {
            "status": "Success",
            "data": {"totalCount": total, "requisitions": requisitions, "filters": []},
        }
    )


def numbered(count, start=1):
    return [{**WB_REQUISITIONS[0], "requisitionId": n} for n in range(start, start + count)]


def test_a_search_reads_the_boards_token_and_parses_requisitions():
    # A JSON true is an int to isinstance, and str() of it would invent a bogus ID.
    malformed = [{"displayJobTitle": "no id"}, {"requisitionId": True}, "not an object"]
    fetcher = StubFetcher(
        {
            "worldbankgroup.csod.com": ok(board_html()),
            WB_API: ok(page([*WB_REQUISITIONS, *malformed], total=5)),
        }
    )
    jobs = asyncio.run(cornerstone.search(fetcher, board=WB_BOARD))
    assert jobs == [
        {
            "site": "cornerstone",
            "id": "worldbankgroup:39579",
            "url": "https://worldbankgroup.csod.com/ux/ats/careersite/1/home/requisition/39579?c=worldbankgroup",
            "title": "Regional Industry Director, FIG- West, Central and North Africa",
            "company": None,
            "locations": [
                {"name": "Abidjan, CI", "city": "Abidjan", "country_code": "CI"},
                {"name": "Dakar, SN", "city": "Dakar", "country_code": "SN"},
            ],
            "date": "2026-11-23",
            "description": "At the International Finance Corporation (IFC), you will lead FIG.",
            "posted_at": "2026-11-23",
            "expires_at": "2026-12-08",
        },
        {
            "site": "cornerstone",
            "id": "worldbankgroup:39580",
            "url": "https://worldbankgroup.csod.com/ux/ats/careersite/1/home/requisition/39580?c=worldbankgroup",
            "title": "Senior Economist",
            "company": None,
            "locations": [
                {
                    "name": "Washington, DC, DC, US",
                    "city": "Washington, DC",
                    "region": "DC",
                    "country_code": "US",
                }
            ],
            "date": "2026-11-23",
            "description": "Conduct macroeconomic analysis for country programs.",
            "posted_at": "2026-11-23",
            "expires_at": "2026-12-09",
        },
    ]
    assert fetcher.requests == [WB_BOARD, WB_API]
    assert fetcher.headers[1] == {
        "Authorization": "Bearer anon-token-1",
        "CSOD-Accept-Language": "en-US",
    }


def test_search_uses_the_boards_regional_api_host_and_culture_dates():
    # Henkel uses the Frankfurt cloud and en-GB (day/month/year) dates with "-" for no expiry.
    fetcher = StubFetcher(
        {
            "henkel.csod.com": ok(
                board_html(
                    corp="henkel",
                    cloud="https://eu-fra.api.csod.com/",
                    token="eu-tok",
                    culture_id=2,
                    culture_name="en-GB",
                )
            ),
            HENKEL_API: ok(page([HENKEL_REQUISITION], total=1)),
        }
    )
    (job,) = asyncio.run(cornerstone.search(fetcher, board=HENKEL_BOARD))
    assert fetcher.requests == [HENKEL_BOARD, HENKEL_API]
    assert fetcher.headers[1] == {
        "Authorization": "Bearer eu-tok",
        "CSOD-Accept-Language": "en-GB",
    }
    assert fetcher.bodies[1]["cultureId"] == 2
    assert fetcher.bodies[1]["cultureName"] == "en-GB"
    assert job == {
        "site": "cornerstone",
        "id": "henkel:90427",
        "url": "https://henkel.csod.com/ux/ats/careersite/1/home/requisition/90427?c=henkel",
        "title": "IT Service Engineer (Digital Solutions)",
        "company": None,
        "locations": [
            {"name": "Makati City, PH", "city": "Makati City", "country_code": "PH"},
            {
                "name": "Makati, NATIONAL CAPITAL REGION, PH",
                "city": "Makati",
                "region": "NATIONAL CAPITAL REGION",
                "country_code": "PH",
            },
        ],
        "date": "2026-11-24",
        "description": "About this Position Build reliable IT services.",
        "posted_at": "2026-11-24",
    }


@pytest.mark.parametrize(
    ("raw", "culture", "expected"),
    [
        # Short dates Cornerstone sent on 2026-11-24 in Thai, Arabic, and Bulgarian.
        ("24/11/2569", "th-TH", "2026-11-24"),
        ("24\u200f\u200f/11\u200f\u200f/2026", "ar-AE", "2026-11-24"),
        ("24.11.2026\u202f\u0433.", "bg-BG", "2026-11-24"),
        ("11/24/2026", "en-US", "2026-11-24"),
        ("24.11.2026", "de-DE", "2026-11-24"),
        # Hungarian dates put the year first and Czech dates put it last, both with spaces.
        ("2026. 11. 24.", "hu-HU", "2026-11-24"),
        ("24. 11. 2026.", "cs-CZ", "2026-11-24"),
        ("2026-11-24", "de-DE", "2026-11-24"),
        # A two-digit year names no century, so the date is left out, as are invalid dates.
        ("24/11/26", "en-GB", None),
        ("32/13/2026", "en-GB", None),
        ("soon", "en-GB", None),
    ],
)
def test_short_dates_read_in_every_culture(raw, culture, expected):
    requisition = {
        **HENKEL_REQUISITION,
        "postingEffectiveDate": raw,
        "postingExpirationDate": raw,
    }
    fetcher = StubFetcher(
        {
            "henkel.csod.com": ok(
                board_html(
                    corp="henkel", cloud="https://eu-fra.api.csod.com/", culture_name=culture
                )
            ),
            HENKEL_API: ok(page([requisition], total=1)),
        }
    )
    (job,) = asyncio.run(cornerstone.search(fetcher, board=HENKEL_BOARD))
    assert job["date"] == expected
    if expected is None:
        assert "posted_at" not in job
        assert "expires_at" not in job
    else:
        assert (job["posted_at"], job["expires_at"]) == (expected, expected)


def test_a_place_with_only_a_country_is_named_by_its_code():
    requisition = {**WB_REQUISITIONS[0], "locations": [{"country": "PS"}]}
    fetcher = StubFetcher(
        {"worldbankgroup.csod.com": ok(board_html()), WB_API: ok(page([requisition]))}
    )
    (job,) = asyncio.run(cornerstone.search(fetcher, board=WB_BOARD))
    assert job["locations"] == [{"name": "PS", "country_code": "PS"}]


def test_search_sends_keywords_country_and_age_rounded_up_to_days():
    fetcher = StubFetcher(
        {"worldbankgroup.csod.com": ok(board_html()), WB_API: ok(page([], total=0))}
    )
    asyncio.run(
        cornerstone.search(
            fetcher, board=WB_BOARD, query=" economist ", country="in", max_age_hours=25, results=50
        )
    )
    assert fetcher.bodies[1] == {
        "careerSiteId": 1,
        "careerSitePageId": 1,
        "pageNumber": 1,
        "pageSize": 50,
        "cultureId": 1,
        "cultureName": "en-US",
        "searchText": "economist",
        "states": [],
        "countryCodes": ["IN"],
        "cities": [],
        "placeID": "",
        "radius": None,
        "postingsWithinDays": 2,
        "customFieldCheckboxKeys": [],
        "customFieldDropdowns": [],
        "customFieldRadios": [],
    }


@pytest.mark.parametrize(
    ("filters", "country_codes", "days"),
    [
        ({"country": "IND", "max_age_hours": 24}, ["IN"], 1),
        ({}, [], None),  # an unfiltered search sends a null age
    ],
)
def test_search_sends_the_country_and_age_filters(filters, country_codes, days):
    fetcher = StubFetcher(
        {"worldbankgroup.csod.com": ok(board_html()), WB_API: ok(page([], total=0))}
    )
    asyncio.run(cornerstone.search(fetcher, board=WB_BOARD, **filters))
    assert fetcher.bodies[1]["countryCodes"] == country_codes
    assert fetcher.bodies[1]["postingsWithinDays"] == days


def test_search_pages_by_page_number():
    # A requisition added between pages repeats an ID on the next page.
    pages = [
        board_html(),
        page(numbered(1000, 1), total=2500),
        page(numbered(1000, 1000), total=2500),
        page(numbered(1000, 1999), total=2500),
    ]
    fetcher = PagedFetcher(pages)
    jobs = asyncio.run(cornerstone.search(fetcher, board=WB_BOARD, results=2500))
    assert [job["id"] for job in jobs] == [f"worldbankgroup:{n}" for n in range(1, 2501)]
    assert [(body["pageNumber"], body["pageSize"]) for body in fetcher.bodies[1:]] == [
        (1, 1000),
        (2, 1000),
        (3, 1000),
    ]


def test_an_early_empty_page_stops_naming_the_career_site():
    fetcher = PagedFetcher([board_html(), page(numbered(2, 1), total=10), page([], total=10)])
    with pytest.raises(
        Stopped, match=r"^Cornerstone site https://worldbankgroup\.csod\.com/.* 10"
    ) as stop:
        asyncio.run(cornerstone.search(fetcher, board=WB_BOARD, results=10))
    assert len(stop.value.partial) == 2


def test_a_posting_url_names_its_career_site():
    # A posting URL, a second careerSiteId, uppercase host, and omitted ?c= all work.
    posting_url = "https://PROJECTHOPE.csod.com/ux/ats/careersite/2/home/requisition/2001"
    fetcher = StubFetcher(
        {
            "projecthope.csod.com": ok(board_html(corp="projecthope")),
            WB_API: ok(page([{**WB_REQUISITIONS[0], "requisitionId": 2001}], total=1)),
        }
    )
    (job,) = asyncio.run(cornerstone.search(fetcher, board=posting_url))
    assert (
        fetcher.requests[0] == "https://projecthope.csod.com/ux/ats/careersite/2/home?c=projecthope"
    )
    assert fetcher.bodies[1]["careerSiteId"] == 2
    assert fetcher.bodies[1]["careerSitePageId"] == 2
    assert job["id"] == "projecthope:2001"
    assert (
        job["url"]
        == "https://projecthope.csod.com/ux/ats/careersite/2/home/requisition/2001?c=projecthope"
    )


@pytest.mark.parametrize(
    "board",
    [
        "https://acme.csod.com/ux/ats/careersite/3/home?c=acme_corp",  # a c distinct from the host
        f"{WB_BOARD}&lang=de-DE",
    ],
)
def test_a_board_query_stays_as_given(board):
    fetcher = StubFetcher({"csod.com/ux/": ok(board_html()), WB_API: ok(page([], total=0))})
    asyncio.run(cornerstone.search(fetcher, board=board))
    assert fetcher.requests[0] == board


@pytest.mark.parametrize(
    "board",
    [
        "https://example.com/ux/ats/careersite/1/home?c=example",
        "https://us.api.csod.com/ux/ats/careersite/1/home?c=us",
        "https://csod.com/ux/ats/careersite/1/home?c=csod",
        "https://-.csod.com/ux/ats/careersite/1/home?c=x",
        "https://worldbankgroup.csod.com:8443/ux/ats/careersite/1/home?c=worldbankgroup",
        "https://user@worldbankgroup.csod.com/ux/ats/careersite/1/home?c=worldbankgroup",
        "worldbankgroup.csod.com/ux/ats/careersite/1/home?c=worldbankgroup",
        "https://worldbankgroup.csod.com/ux/ats/careersite/0/home?c=worldbankgroup",
        "https://worldbankgroup.csod.com/ux/ats/careersite/abc/home?c=worldbankgroup",
        "https://worldbankgroup.csod.com/ux/ats/careersite/1/other?c=worldbankgroup",
        "https://worldbankgroup.csod.com/ux/ats/careersite/1/home/extra",
        "https://[/ux/ats/careersite/1/home",
    ],
)
def test_a_board_url_off_a_cornerstone_career_site_is_refused(board):
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="not a Cornerstone career site URL"):
        asyncio.run(cornerstone.search(fetcher, board=board))
    assert fetcher.requests == []


ERROR_PAGE = "https://worldbankgroup.csod.com/error.aspx"


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        # A 404 or redirect to /error.aspx names the unknown career site.
        (not_found(), "Cornerstone has no career site at"),
        (FetchResult(ERROR_PAGE, 200, "<title>Error</title>"), "Cornerstone has no career site at"),
        # A server error on that page is a failed request, not an unknown career site.
        (FetchResult(ERROR_PAGE, 500, "Internal Server Error"), r"for board .* failed: HTTP 500"),
        (network_down(), r"Cornerstone request for board .* failed: connection reset"),
        # Missing context, blank token, or a cloud URL off csod.com stops as unreadable.
        (ok("<html><body>no context</body></html>"), "cannot read"),
        (ok(board_html(token=" ")), "cannot read"),
        (ok(board_html(cloud="https://evil.example/")), "cannot read"),
        (ok(board_html(cloud="http://us.api.csod.com/")), "cannot read"),
    ],
    ids=[
        "404",
        "error-page",
        "server-error",
        "network-error",
        "no-context",
        "blank-token",
        "foreign-cloud",
        "http-cloud",
    ],
)
def test_a_board_page_without_a_usable_context_stops_cleanly(answer, message):
    fetcher = StubFetcher({"worldbankgroup.csod.com": answer})
    with pytest.raises(Stopped, match=message):
        asyncio.run(cornerstone.search(fetcher, board=WB_BOARD))
    assert fetcher.requests == [WB_BOARD]

"""StepStone listings API paging and parsing tests."""

import asyncio
import json
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import PagedFetcher, StubFetcher, ok

from jobrake import utils
from jobrake.fetchkit import FetchResult
from jobrake.sites import stepstone

# Two cards from naps-facade/v4/listings/search, trimmed to the fields jobrake reads plus a few it
# leaves out. The first is a single-city posting with coordinates, the second a multi-city posting
# whose 0, 0 stands for no coordinate (fetched 2026-11-15).
CARDS: list[dict[str, object]] = [
    {
        "id": "14660809",
        "title": "Data Scientist (w/m/d)",
        "companyName": "KBV",
        "companyLogoURL": "https://www.stepstone.de/logo/kbv.gif",
        "location": "Brühl",
        "country": "de",
        "latitude": 49.4026985168457,
        "longitude": 8.538100242614746,
        "language": "de",
        "datePosted": 1793509515882,
        "dateOriginal": 1793509515882,
        "dateExpire": 1796115626107,
        "section": "main",
        "listingLabels": ["BLAD", "REMOTE"],
        "url": "https://developer.stepstone.com/fakeListingUrlPleaseIgnore",
        "salaryDetails": {"min": None, "max": None},
        "employmentType": None,
    },
    {
        "id": "14569042",
        "title": "Volkswirt im Transfer Pricing (m/w/d)",
        "companyName": "Deloitte",
        "location": "Berlin, Düsseldorf, München",
        "country": "de",
        "latitude": 0.0,
        "longitude": 0.0,
        "language": "de",
        "datePosted": 1793509515882,
        "dateExpire": 1796115626107,
        "section": "regionalExtended",
        "listingLabels": ["BLAD"],
    },
]

# A posting page: an unrelated JSON-LD block, then the JobPosting block the site serves, and the
# JobAdContent literal that names the offer language and the card's location label. jobLocation
# carries a street and one city, and hiringOrganization's url is a path, as a page gave it on
# 2026-12-07.
POSTING = (
    '<html><head><script type="application/ld+json">'
    '{"@type": "WebSite", "name": "StepStone"}</script>'
    '<script type="application/ld+json">{"@type": "JobPosting", "title": "Data Scientist",'
    ' "employmentType": "FULL_TIME", "datePosted": "2026-11-14T14:03:07.607Z",'
    ' "validThrough": "2026-11-29T13:50:48.89Z",'
    ' "hiringOrganization": {"name": "KBV", "url": "/cmp/en/TUEV-SUED-AG-54474/work.html",'
    ' "logo": "https://www.stepstone.de/logo/kbv.gif"},'
    ' "jobLocation": {"address": {"streetAddress": "Leipziger Stra\\u00dfe 35",'
    ' "addressLocality": "Wiesbaden", "addressCountry": "DE"},'
    ' "geo": {"latitude": 50.09116, "longitude": 8.28064}},'
    ' "description": "<p>Join us <b>today</b></p>"}</script>'
    '<script>window.JobAdContent = { props: {"offerLanguage":"de",'
    ' "metaData":{"contractType":"Permanent contract","workType":"Full Time",'
    ' "location":"Wiesbaden"}} }</script>'
    "</head><body></body></html>"
)


def _page(cards: list[dict[str, object]], total: int) -> str:
    return json.dumps({"data": {"items": cards, "totalItems": total, "limit": 50, "offset": 0}})


def test_search_parses_each_card_and_drops_a_zero_coordinate() -> None:
    fetcher = PagedFetcher([_page(CARDS, 2)])
    assert asyncio.run(stepstone.search(fetcher, query="data", location="Brühl")) == [
        {
            "site": "stepstone",
            "id": "14660809",
            "url": "https://www.stepstone.de/job/14660809",
            "title": "Data Scientist (w/m/d)",
            "company": "KBV",
            "locations": [
                {
                    "name": "Brühl",
                    "country_code": "DE",
                    "latitude": 49.4026985168457,
                    "longitude": 8.538100242614746,
                }
            ],
            "date": "2026-11-01",
            "language": "de",
            "company_logo": "https://www.stepstone.de/logo/kbv.gif",
            "posted_at": "2026-11-01T05:05:15.882000+00:00",
            "expires_at": "2026-12-01T09:00:26.107000+00:00",
            "site_data": {"section": "main", "labels": ["BLAD", "REMOTE"]},
        },
        {
            "site": "stepstone",
            "id": "14569042",
            "url": "https://www.stepstone.de/job/14569042",
            "title": "Volkswirt im Transfer Pricing (m/w/d)",
            "company": "Deloitte",
            "locations": [{"name": "Berlin, Düsseldorf, München", "country_code": "DE"}],
            "date": "2026-11-01",
            "language": "de",
            "posted_at": "2026-11-01T05:05:15.882000+00:00",
            "expires_at": "2026-12-01T09:00:26.107000+00:00",
            "site_data": {"section": "regionalExtended", "labels": ["BLAD"]},
        },
    ]


def test_an_escaped_title_is_decoded() -> None:
    # As the search API sent posting 14061975 on 2026-12-22.
    escaped = {**CARDS[0], "title": "(Associate) Manager Data Science &amp; AI (m/w/d)"}
    [job] = asyncio.run(stepstone.search(PagedFetcher([_page([escaped], 1)]), query="data"))

    assert job["title"] == "(Associate) Manager Data Science & AI (m/w/d)"


def test_a_title_sent_unescaped_keeps_its_ampersand() -> None:
    plain = {**CARDS[0], "title": "Einkauf&regionaler Vertrieb"}
    [job] = asyncio.run(stepstone.search(PagedFetcher([_page([plain], 1)]), query="data"))

    assert job["title"] == "Einkauf&regionaler Vertrieb"


def test_a_card_on_the_prime_meridian_keeps_its_coordinates() -> None:
    greenwich = {**CARDS[0], "location": "Greenwich", "latitude": 51.48, "longitude": 0.0}
    [job] = asyncio.run(stepstone.search(PagedFetcher([_page([greenwich], 1)]), query="data"))

    assert job["locations"][0]["latitude"] == 51.48
    assert job["locations"][0]["longitude"] == 0.0


def test_search_pages_until_the_reported_total_with_its_filters_on_every_page() -> None:
    fetcher = PagedFetcher([_page(CARDS, 3), _page(CARDS[:1], 3)])
    jobs = asyncio.run(stepstone.search(fetcher, query="data", remote=True))

    assert [job["id"] for job in jobs] == ["14660809", "14569042"]
    assert len(fetcher.requests) == 2
    assert [len(headers["ApiKey"]) for headers in fetcher.headers] == [30, 30]
    assert "workFromHome=1" in fetcher.requests[1]


def test_search_sends_its_filters_as_the_app_does(monkeypatch) -> None:
    class Noon(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 22, 12, tzinfo=tz)

    monkeypatch.setattr(utils, "datetime", Noon)
    fetcher = PagedFetcher([_page([], 0)])
    asyncio.run(
        stepstone.search(fetcher, query="data", location="Mannheim", radius=50, max_age_hours=24)
    )

    sent = parse_qs(urlsplit(fetcher.requests[0]).query)
    assert sent.pop("installId")  # random for each search
    assert sent == {
        "itemsSection": ["main"],
        "what": ["data"],
        "where": ["Mannheim"],
        "radius": ["50"],
        "sinceDate": ["1797854400000"],  # 2026-12-21 12:00 UTC in milliseconds
        "appname": ["STST"],
        "client": ["ANDROID"],
        "country": ["de"],
        "language": ["de"],
        "offset": ["0"],
        "limit": ["50"],
    }


def test_blank_search_terms_are_left_out_of_the_request() -> None:
    fetcher = PagedFetcher([_page([], 0)])
    asyncio.run(stepstone.search(fetcher, query="  ", location=" Köln "))

    assert "what=" not in fetcher.requests[0]
    assert "where=K%C3%B6ln&" in fetcher.requests[0]


def test_a_card_without_a_posting_number_is_skipped() -> None:
    # Each of these ids gives a posting URL that card rejects.
    malformed: list[dict[str, object]] = [{"title": "No ID"}, {"id": True}, {"id": "abc"}]
    malformed += [{"id": -5}, {"id": "1/"}]
    fetcher = PagedFetcher([_page([*malformed, CARDS[0]], 6)])
    jobs = asyncio.run(stepstone.search(fetcher, query="data"))

    assert [job["id"] for job in jobs] == ["14660809"]


def test_details_fill_the_description_and_employment_type() -> None:
    fetcher = StubFetcher({"offset=0": ok(_page(CARDS[:1], 1)), "/job/14660809": ok(POSTING)})
    [job] = asyncio.run(stepstone.search(fetcher, query="data", details=True))

    assert job["description"] == "Join us today"
    assert job["employment_type"] == "full_time"
    # The page's key joins the ones the card filled.
    assert job["site_data"].keys() == {"section", "labels", "contract_type"}


def test_postings_builds_a_whole_record_from_a_url_with_no_card() -> None:
    fetcher = StubFetcher({"/job/14569042": ok(POSTING)})
    url = "https://www.stepstone.de/job/14569042"
    assert asyncio.run(stepstone.postings(fetcher, [url])) == {
        url: {
            "site": "stepstone",
            "id": "14569042",
            "url": url,
            "title": "Data Scientist",
            "company": "KBV",
            "locations": [
                {
                    "name": "Wiesbaden",
                    "city": "Wiesbaden",
                    "country_code": "DE",
                    "latitude": 50.09116,
                    "longitude": 8.28064,
                }
            ],
            "date": "2026-11-14",
            "description": "Join us today",
            "employment_type": "full_time",
            "language": "de",
            # The page names the employer's page by its path.
            "company_url": "https://www.stepstone.de/cmp/en/TUEV-SUED-AG-54474/work.html",
            "company_logo": "https://www.stepstone.de/logo/kbv.gif",
            "posted_at": "2026-11-14T14:03:07.607Z",
            "expires_at": "2026-11-29T13:50:48.89Z",
            "site_data": {"contract_type": "Permanent contract"},
        }
    }


@pytest.mark.parametrize(
    ("work_type", "expected"),
    [
        # The workType of postings 14660809, 14687027, 14754154, and 14690657 (2026-11-15), and of
        # 14937242 (2026-12-29). The JSON-LD of all five says FULL_TIME.
        ("Full Time", "full_time"),
        ("Full Time, Home office possible", "full_time"),
        ("Full Time, Home office possible, Part time", None),
        ("", None),
        ("Home office possible, Part time", "part_time"),
    ],
)
def test_employment_type_is_the_one_working_time_the_page_lists(work_type, expected) -> None:
    url = "https://www.stepstone.de/job/14754154"
    page = POSTING.replace('"workType":"Full Time"', f'"workType":"{work_type}"')
    job = asyncio.run(stepstone.postings(StubFetcher({"/job/14754154": ok(page)}), [url]))[url]

    assert job is not None
    assert job.get("employment_type") == expected


def test_a_blank_employer_address_leaves_company_url_out() -> None:
    url = "https://www.stepstone.de/job/14569042"
    page = POSTING.replace("/cmp/en/TUEV-SUED-AG-54474/work.html", " ")
    job = asyncio.run(stepstone.postings(StubFetcher({"/job/14569042": ok(page)}), [url]))[url]

    assert job is not None
    assert "company_url" not in job


def test_a_page_whose_employer_address_does_not_parse_is_left_out() -> None:
    url = "https://www.stepstone.de/job/14569042"
    page = POSTING.replace("/cmp/en/TUEV-SUED-AG-54474/work.html", "http://[bad")
    found = asyncio.run(stepstone.postings(StubFetcher({"/job/14569042": ok(page)}), [url]))

    assert found == {}


@pytest.mark.parametrize(
    ("label", "locality", "name"),
    [
        # The first city's address under the card's label, as on posting 14611747 (2026-11-15).
        ("Darmstadt, Bensheim ", "Darmstadt", "Darmstadt, Bensheim"),
        # The label again in addressLocality, as on posting 10002139.
        ("Berlin, Bonn, Hamburg", "Berlin, Bonn, Hamburg", "Berlin, Bonn, Hamburg"),
        # A label the page escapes, here for its quotes.
        ('Hamburg "Hafen", Kiel', "Hamburg", 'Hamburg "Hafen", Kiel'),
    ],
)
def test_a_page_keeps_the_label_of_a_posting_open_in_several_cities(label, locality, name):
    address = {"addressLocality": locality, "addressCountry": "DE"}
    block = {"@type": "JobPosting", "jobLocation": {"address": address}}
    meta = json.dumps({"location": label}, separators=(",", ":"))  # as compact as the page's
    page = (
        f'<script type="application/ld+json">{json.dumps(block)}</script>'
        f'<script>window.JobAdContent = {{"metaData":{meta}}}</script>'
    )
    fetcher = StubFetcher({"/job/1": ok(page)})
    found = asyncio.run(stepstone.postings(fetcher, ["https://www.stepstone.de/job/1"]))
    job = found["https://www.stepstone.de/job/1"]

    assert job is not None
    assert job["locations"] == [{"name": name, "city": locality, "country_code": "DE"}]


def test_a_page_whose_card_label_does_not_parse_names_the_place_from_its_block():
    address = {"addressLocality": "Wiesbaden", "addressCountry": "DE"}
    block = {"@type": "JobPosting", "jobLocation": {"address": address}}
    page = (
        '<script>window.JobAdContent = {"metaData":{"location":</script>'
        f'<script type="application/ld+json">{json.dumps(block)}</script>'
    )
    fetcher = StubFetcher({"/job/1": ok(page)})
    found = asyncio.run(stepstone.postings(fetcher, ["https://www.stepstone.de/job/1"]))
    job = found["https://www.stepstone.de/job/1"]

    assert job is not None
    assert job["locations"] == [{"name": "Wiesbaden", "city": "Wiesbaden", "country_code": "DE"}]


@pytest.mark.parametrize("status", [404, 410])
def test_a_gone_posting_keeps_its_card(status) -> None:
    gone = FetchResult(url="stub", status=status)
    fetcher = StubFetcher({"offset=0": ok(_page(CARDS[:1], 1)), "/job/14660809": gone})
    [job] = asyncio.run(stepstone.search(fetcher, query="data", details=True))

    assert "description" not in job
    assert job["company"] == "KBV"


def test_card_reads_a_job_url_and_a_slug_url() -> None:
    assert stepstone.card("https://www.stepstone.de/job/14569042")["id"] == "14569042"
    slug = (
        "https://www.stepstone.de/stellenangebote--Data-Scientist-Berlin-KBV--14569042-inline.html"
    )
    assert stepstone.card(slug)["id"] == "14569042"


def test_card_rejects_a_non_posting_url() -> None:
    with pytest.raises(ValueError, match="not a StepStone posting URL"):
        stepstone.card("https://www.stepstone.de/jobs/in-berlin")

"""Workday career site parsing and paging tests."""

import asyncio
import json
from datetime import date

import pytest
from fakes import PagedFetcher, StubFetcher, network_down, not_found, ok, rate_limited

from jobrake import Stopped
from jobrake.fetchkit import FetchResult
from jobrake.sites import workday

BOARD = "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"
# The API of a site with a host of its own is read on the shared host of its data center.
API = "https://wd5.myworkdaysite.com/wday/cxs/nvidia/NVIDIAExternalCareerSite"
OWN_API = "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite"

# Three cards from POST {OWN_API}/jobs on 2026-10-28.
CARDS = [
    {
        "title": "Networking Architect",
        "externalPath": "/job/US-CA-Santa-Clara/Networking-Architect_JR1996377",
        "locationsText": "US, CA, Santa Clara",
        "postedOn": "Posted Today",
        "bulletFields": ["JR1996377"],
    },
    {
        "title": "Principal Architect, System Software - Orbital Data Center",
        "externalPath": "/job/US-CA-Santa-Clara/"
        "Principal-Architect--System-Software---Orbital-Data-Center_JR2019010",
        "locationsText": "2 Locations",
        "postedOn": "Posted Today",
        "bulletFields": ["JR2019010"],
    },
    {
        "title": "AI Research Scientist",
        "externalPath": "/job/Singapore-Singapore-Suntec-Tower/AI-Research-Scientist_JR2018673",
        "locationsText": "2 Locations",
        "postedOn": "Posted 30+ Days Ago",
        "bulletFields": ["JR2018673"],
    },
]


def page(cards, total=None):
    total = len(cards) if total is None else total
    return json.dumps(
        {"total": total, "jobPostings": cards, "facets": [], "userAuthenticated": False}
    )


def numbered(count, start=0):
    return [
        {**CARDS[0], "externalPath": f"/job/Remote/Engineer_JR{n}"}
        for n in range(start, start + count)
    ]


@pytest.fixture
def today(monkeypatch):
    monkeypatch.setattr(workday, "_today", lambda: date(2026, 10, 28))


def test_a_search_page_parses_into_records(today):
    fetcher = StubFetcher({"/jobs": ok(page(CARDS))})
    jobs = asyncio.run(workday.search(fetcher, board=BOARD, query="architect"))
    assert jobs == [
        {
            "site": "workday",
            "id": "nvidia:JR1996377",
            "url": f"{BOARD}/job/US-CA-Santa-Clara/Networking-Architect_JR1996377",
            "title": "Networking Architect",
            "company": None,
            "locations": [{"name": "US, CA, Santa Clara"}],
            "date": "2026-10-28",
        },
        {
            "site": "workday",
            "id": "nvidia:JR2019010",
            "url": f"{BOARD}/job/US-CA-Santa-Clara/"
            "Principal-Architect--System-Software---Orbital-Data-Center_JR2019010",
            "title": "Principal Architect, System Software - Orbital Data Center",
            "company": None,
            "locations": [],
            "date": "2026-10-28",
        },
        {
            "site": "workday",
            "id": "nvidia:JR2018673",
            "url": f"{BOARD}/job/Singapore-Singapore-Suntec-Tower/AI-Research-Scientist_JR2018673",
            "title": "AI Research Scientist",
            "company": None,
            "locations": [],
            "date": None,
        },
    ]
    assert fetcher.requests == [f"{API}/jobs"]
    assert fetcher.bodies == [
        {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "architect"}
    ]


# GET {OWN_API}/job/US-CA-Santa-Clara/Networking-Architect_JR1996377 on 2026-10-28, trimmed to
# jobPostingInfo and hiringOrganization, with the description cut to two short paragraphs.
DETAIL = {
    "jobPostingInfo": {
        "id": "9683fb87cfe610016c0dba112fad0000",
        "title": "Networking Architect",
        "jobDescription": "<p>NVIDIA Networking leads.</p><p>What you will do:</p>",
        "location": "US, CA, Santa Clara",
        "postedOn": "Posted Today",
        "startDate": "2026-10-27",
        "timeType": "Full time",
        "jobReqId": "JR1996377",
        "jobPostingId": "Networking-Architect_JR1996377",
        "jobRequisitionLocation": {
            "descriptor": "US, CA, Santa Clara",
            "country": {
                "descriptor": "United States of America",
                "id": "bc33aa3152ec42d4995f4791a106ed09",
                "alpha2Code": "US",
            },
        },
        "externalUrl": f"{BOARD}/job/US-CA-Santa-Clara/Networking-Architect_JR1996377",
    },
    "hiringOrganization": {"name": "2100 NVIDIA USA", "url": ""},
}

POSTING = f"{BOARD}/job/US-CA-Santa-Clara/Networking-Architect_JR1996377"
# The record DETAIL fills, from a card or from its URL alone.
FILLED = {
    "site": "workday",
    "id": "nvidia:JR1996377",
    "url": POSTING,
    "title": "Networking Architect",
    "company": None,
    "locations": [{"name": "US, CA, Santa Clara", "country_code": "US"}],
    "date": "2026-10-27",  # the start date, a day before the card's "Posted Today"
    "description": "NVIDIA Networking leads.\nWhat you will do:",
    "employment_type": "full_time",
    "posted_at": "2026-10-27",
}


# GET {OWN_API}/job/US-CA-Santa-Clara/Principal-Architect--System-Software---Orbital-Data-Center_JR2019010
# on 2026-10-28, a card that says "2 Locations", trimmed to the fields jobrake reads, with the
# description cut to its first sentence.
TWO_PLACES = {
    "jobPostingInfo": {
        "title": "Principal Architect, System Software - Orbital Data Center",
        "jobDescription": "<p><span>Space-1 is NVIDIA&#39;s first Orbital Data Center (ODC) "
        "module.</span></p>",
        "location": "US, CA, Santa Clara",
        "additionalLocations": ["US, Remote"],
        "startDate": "2026-10-27",
        "timeType": "Full time",
        "jobRequisitionLocation": {
            "descriptor": "US, CA, Santa Clara",
            "country": {"descriptor": "United States of America", "alpha2Code": "US"},
        },
    }
}


def test_a_detail_without_a_location_or_title_keeps_the_cards(today):
    places = ("location", "additionalLocations")
    info = {
        name: value for name, value in TWO_PLACES["jobPostingInfo"].items() if name not in places
    } | {"title": "   "}
    fetcher = StubFetcher(
        {
            "/jobs": ok(page(CARDS[:1])),
            "Networking-Architect_JR1996377": ok(json.dumps({"jobPostingInfo": info})),
        }
    )
    (job,) = asyncio.run(workday.search(fetcher, board=BOARD, details=True))
    # The requisition's country stays off the card's place.
    assert job["locations"] == [{"name": "US, CA, Santa Clara"}]
    assert job["title"] == "Networking Architect"


PLACELESS = {
    "jobPostingInfo": {
        **{name: value for name, value in DETAIL["jobPostingInfo"].items() if name != "location"},
        "additionalLocations": [""],
    }
}


@pytest.mark.parametrize(
    ("detail", "places"),
    [
        (DETAIL, [{"name": "US, CA, Santa Clara", "country_code": "US"}]),
        (PLACELESS, [{"name": "US, CA, Santa Clara"}]),  # a blank place keeps the card's
    ],
)
def test_a_cached_posting_fills_a_card_as_a_fresh_read_does(today, isolated_cache, detail, places):
    shared = (
        "https://wd5.myworkdaysite.com/recruiting/nvidia/NVIDIAExternalCareerSite"
        "/job/US-CA-Santa-Clara/Networking-Architect_JR1996377"
    )
    fetcher = StubFetcher(
        {"/jobs": ok(page(CARDS[:1])), "Networking-Architect_JR1996377": ok(json.dumps(detail))}
    )
    # Read first through its shared-host address, the posting fills the search card from the cache,
    # and its record keeps the posting's own address.
    posting = asyncio.run(workday.postings(fetcher, [shared]))[shared]
    assert posting is not None and posting["url"] == POSTING
    (cached,) = asyncio.run(workday.search(fetcher, board=BOARD, details=True))
    assert len(fetcher.requests) == 2
    isolated_cache.close()
    isolated_cache.path.unlink()
    (fresh,) = asyncio.run(workday.search(fetcher, board=BOARD, details=True))
    assert cached == fresh
    assert fresh["locations"] == places


def test_details_fill_each_card_and_stop_when_one_fails(today, caplog):
    fetcher = StubFetcher(
        {
            "/jobs": ok(page([*CARDS, *numbered(2)])),
            "Networking-Architect_JR1996377": ok(json.dumps(DETAIL)),
            "Orbital-Data-Center_JR2019010": ok(json.dumps(TWO_PLACES)),
            "AI-Research-Scientist_JR2018673": not_found(),  # removed since the search
            "Engineer_JR0": ok("not JSON"),
            "Engineer_JR1": network_down(),
        }
    )
    two_places = {
        "site": "workday",
        "id": "nvidia:JR2019010",
        "url": f"{BOARD}/job/US-CA-Santa-Clara/"
        "Principal-Architect--System-Software---Orbital-Data-Center_JR2019010",
        "title": "Principal Architect, System Software - Orbital Data Center",
        "company": None,
        "locations": [
            {"name": "US, CA, Santa Clara", "country_code": "US"},
            {"name": "US, Remote"},
        ],
        "date": "2026-10-27",
        "description": "Space-1 is NVIDIA's first Orbital Data Center (ODC) module.",
        "employment_type": "full_time",
        "posted_at": "2026-10-27",
    }
    assert asyncio.run(workday.search(fetcher, board=BOARD, results=2, details=True)) == [
        FILLED,
        two_places,
    ]
    assert fetcher.requests[1] == f"{API}/job/US-CA-Santa-Clara/Networking-Architect_JR1996377"
    with pytest.raises(Stopped, match="details for 2 of 5 postings") as stop:
        asyncio.run(workday.search(fetcher, board=BOARD, details=True))
    assert [job["id"] for job in stop.value.partial] == [
        "nvidia:JR1996377",
        "nvidia:JR2019010",
        "nvidia:JR2018673",
        "nvidia:JR0",
        "nvidia:JR1",
    ]
    assert stop.value.partial[:2] == [FILLED, two_places]
    # The gone posting is not among the failed ones, which postings can retry.
    assert stop.value.failed == [
        f"{BOARD}/job/Remote/Engineer_JR0",
        f"{BOARD}/job/Remote/Engineer_JR1",
    ]
    assert caplog.text.count("skipping posting") == 2


def test_challenged_postings_end_the_detail_reads(today, caplog):
    # Cloudflare answers a posting with its challenge page under HTTP 429.
    fetcher = StubFetcher(
        {
            "/jobs": ok(page(numbered(6))),
            "Engineer_JR0": ok(json.dumps(DETAIL)),
            "Engineer_JR": rate_limited(),
        }
    )
    with pytest.raises(Stopped) as stop:
        asyncio.run(workday.search(fetcher, board=BOARD, details=True))
    assert stop.value.failed == [f"{BOARD}/job/Remote/Engineer_JR{n}" for n in range(1, 6)]
    # Three refusals in a row end the reads, so the last two postings are never requested.
    assert fetcher.requests[1:] == [f"{API}/job/Remote/Engineer_JR{n}" for n in range(4)]
    assert caplog.text.count("bot check refused the request (HTTP 429)") == 3


def test_postings_fetch_each_posting_once_and_key_it_by_reference(caplog):
    url = POSTING
    copied = (
        "https://NVIDIA.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite"
        "/job/US-CA-Santa-Clara/Networking-Architect_JR1996377/?source=email#apply"
    )
    gone, failed = f"{BOARD}/job/Remote/Engineer_JR0", f"{BOARD}/job/Remote/Engineer_JR1"
    withdrawn, blocked = f"{BOARD}/job/Remote/Engineer_JR2", f"{BOARD}/job/Remote/Engineer_JR3"
    blank_url = f"{BOARD}/job/Remote/Engineer_JR4"
    # A withdrawn posting's 403 names error S22, in the shape of Workday's 404 body, and any other
    # 403 body is a block.
    s22 = {"errorCode": "S22", "httpStatus": 403, "message": "permission denied"}
    # make_job refuses a posting whose own address is blank.
    malformed = {"jobPostingInfo": {"title": "T", "externalUrl": " "}}
    fetcher = StubFetcher(
        {
            "Networking-Architect_JR1996377": ok(json.dumps(DETAIL)),
            "Engineer_JR0": not_found(),
            "Engineer_JR1": network_down(),
            "Engineer_JR2": FetchResult("stub", 403, json.dumps(s22), error="HTTP 403"),
            "Engineer_JR3": FetchResult("stub", 403, "<html>blocked</html>", error="HTTP 403"),
            "Engineer_JR4": ok(json.dumps(malformed)),
        }
    )
    references = [url, copied, gone, failed, withdrawn, blocked, blank_url]
    got = asyncio.run(workday.postings(fetcher, references))
    # The URL alone fills the record, and a failed read leaves its reference out.
    assert got == {url: FILLED, copied: FILLED, gone: None, withdrawn: None}
    assert fetcher.requests == [
        f"{API}/job/US-CA-Santa-Clara/Networking-Architect_JR1996377",
        *(f"{API}/job/Remote/Engineer_JR{n}" for n in range(5)),
    ]
    assert "skipping posting" in caplog.text


def test_a_posting_opened_from_the_sites_list_is_read_at_its_job_path():
    # The address a browser showed for a posting opened from Zillow's list on 2026-12-07 had this
    # form, without the posting's place.
    shown = (
        "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite"
        "/details/Networking-Architect_JR1996377?q=architect"
    )
    fetcher = StubFetcher({"Networking-Architect_JR1996377": ok(json.dumps(DETAIL))})
    assert asyncio.run(workday.postings(fetcher, [shown])) == {shown: FILLED}
    assert fetcher.requests == [f"{API}/job/Networking-Architect_JR1996377"]


def test_a_posting_without_its_own_address_keeps_the_reference():
    info = {
        name: value for name, value in DETAIL["jobPostingInfo"].items() if name != "externalUrl"
    }
    fetcher = StubFetcher({"JR1996377": ok(json.dumps({"jobPostingInfo": info}))})
    assert asyncio.run(workday.postings(fetcher, [POSTING])) == {POSTING: FILLED}


@pytest.mark.parametrize(
    "reference",
    [
        BOARD,  # the career site, not one of its postings
        f"{BOARD}/job/Remote/Engineer",  # no requisition ID
        f"{BOARD}/Remote/Engineer_JR1",  # no job segment, which the API would answer 404
        f"{API}/job/Remote/Engineer_JR1",  # the API's address
        f"{OWN_API}/job/Remote/Engineer_JR1",  # the API's address on the site's own host
        f"{BOARD}/job/../../wday/Engineer_JR1",  # a client resolves the dot-segments away
        "https://careers.nvidia.com/NVIDIAExternalCareerSite/job/Remote/Engineer_JR1",
    ],
)
def test_postings_reject_a_reference_that_is_not_a_workday_posting(reference):
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="not a Workday posting URL"):
        asyncio.run(workday.postings(fetcher, [POSTING, reference]))
    assert fetcher.requests == []


def test_a_relative_posting_date_counts_back_from_today(today):
    labels = ["Posted Yesterday", "Posted 3 Days Ago", "Posted 30+ Days Ago", "Publié hier", None]
    cards = [{**card, "postedOn": label} for card, label in zip(numbered(5), labels, strict=True)]
    jobs = asyncio.run(workday.search(StubFetcher({"/jobs": ok(page(cards))}), board=BOARD))
    assert [job["date"] for job in jobs] == ["2026-10-27", "2026-10-25", None, None, None]


def test_a_board_url_names_its_career_site():
    copied = "https://NVIDIA.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/x?q=1#top"
    fetcher = StubFetcher({"/jobs": ok(page([]))})
    asyncio.run(workday.search(fetcher, board=copied))
    assert fetcher.requests == [f"{API}/jobs"]


def test_a_career_site_on_the_shared_host_names_its_tenant_in_the_path():
    # The API takes the tenant from the path in lowercase.
    host = "https://wd5.myworkdaysite.com"
    site, api = f"{host}/recruiting/guidewire/external", f"{host}/wday/cxs/guidewire/external"
    path = POSTING.removeprefix(BOARD)
    fetcher = StubFetcher({"/jobs": ok(page(CARDS[:1])), path: ok(json.dumps(DETAIL))})
    [job] = asyncio.run(workday.search(fetcher, board=f"{host}/recruiting/Guidewire/external"))
    assert (job["id"], job["url"]) == ("guidewire:JR1996377", site + path)
    asyncio.run(workday.postings(fetcher, [job["url"]]))
    assert fetcher.requests == [f"{api}/jobs", api + path]


@pytest.mark.parametrize(
    "board",
    [
        "https://wd5.myworkdaysite.com/recruiting/guidewire",
        "https://wd5.myworkdaysite.com/guidewire/external",
        "https://nvidia.wd5.myworkdaysite.com/recruiting/nvidia/NVIDIAExternalCareerSite",
        "https://nvidia.wd5.myworkdayjobs.com/en-US",
        "nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite",
        "https://careers.nvidia.com/NVIDIAExternalCareerSite",
        "https://nvidia.wd5.myworkdayjobs.com:1234/NVIDIAExternalCareerSite",
        "https://nvidia.wd5.myworkdayjobs.com:garbage/NVIDIAExternalCareerSite",
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/../wday",
        f"{API}/jobs",
        f"{OWN_API}/jobs",
    ],
)
def test_a_board_url_off_a_workday_career_site_is_refused(board):
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="not a Workday career site URL"):
        asyncio.run(workday.search(fetcher, board=board))
    assert fetcher.requests == []


def test_only_a_404_on_the_first_page_means_an_unknown_site():
    board = "https://nvidia.wd5.myworkdayjobs.com/NoSuchSiteJrZz9"
    with pytest.raises(Stopped, match=f"no career site at '{board}'") as stop:
        asyncio.run(workday.search(StubFetcher({"/jobs": not_found()}), board=board))
    assert stop.value.partial == []
    fetcher = PagedFetcher([page(numbered(20), total=40), not_found()])
    with pytest.raises(Stopped, match=r"failed: HTTP 404\. Kept the 20 postings") as stop:
        asyncio.run(workday.search(fetcher, board=BOARD, results=40))
    assert len(stop.value.partial) == 20


def test_a_tenant_its_data_center_lacks_means_an_unknown_site():
    # Fetched 2026-12-07 from wd5.myworkdaysite.com/wday/cxs/intel/External/jobs; Intel's career
    # site is in wd1.
    body = '{"errorCode":"HTTP_422","httpStatus":422,"message":"","messageParams":{}}'
    board = "https://intel.wd5.myworkdayjobs.com/External"
    fetcher = StubFetcher({"/jobs": FetchResult(url="stub", status=422, text=body)})
    with pytest.raises(Stopped, match=f"no career site at '{board}'"):
        asyncio.run(workday.search(fetcher, board=board))


def test_a_422_after_the_first_page_is_a_failed_request():
    fetcher = PagedFetcher([page(numbered(20), total=40), FetchResult(url="stub", status=422)])
    with pytest.raises(Stopped) as stop:
        asyncio.run(workday.search(fetcher, board=BOARD, results=40))
    assert "no career site" not in str(stop.value)
    assert len(stop.value.partial) == 20


def test_a_challenged_search_stops_naming_the_bot_check():
    fetcher = PagedFetcher([page(numbered(20), total=40), rate_limited()])
    with pytest.raises(Stopped, match="bot check refused the request") as stop:
        asyncio.run(workday.search(fetcher, board=BOARD, results=40))
    assert len(stop.value.partial) == 20


def test_a_card_without_a_requisition_id_is_skipped():
    malformed = [
        {**CARDS[0], "externalPath": "/job/no-requisition"},
        {**CARDS[0], "externalPath": "/job/Remote/Data_Scientist"},  # a title word, not an ID
        {**CARDS[0], "externalPath": "/job/Remote/Senior-Analyst_JR_2024_00123"},
        CARDS[1],
    ]
    jobs = asyncio.run(workday.search(StubFetcher({"/jobs": ok(page(malformed))}), board=BOARD))
    # An ID with underscores of its own stays whole.
    assert [job["id"] for job in jobs] == ["nvidia:JR_2024_00123", "nvidia:JR2019010"]


def test_a_card_whose_url_card_cannot_read_back_is_skipped():
    # postings and a details search fetch a posting from its URL.
    malformed = [
        {**CARDS[0], "externalPath": "/details/Remote/Engineer_JR1"},  # outside /job/
        {**CARDS[0], "externalPath": "/job/Remote/Engineer_JR2?source=x"},  # card reads JR2
        {**CARDS[0], "externalPath": "/job/Remote/Eng\nineer_JR3"},  # urlsplit drops the newline
        CARDS[1],
    ]
    jobs = asyncio.run(workday.search(StubFetcher({"/jobs": ok(page(malformed))}), board=BOARD))
    assert [job["id"] for job in jobs] == ["nvidia:JR2019010"]


def test_search_pages_by_offset():
    # A posting added between two requests repeats a card on the next page.
    pages = [numbered(20), numbered(5, 19), numbered(1, 24)]
    fetcher = PagedFetcher([page(cards, total=2000) for cards in pages])
    jobs = asyncio.run(workday.search(fetcher, board=BOARD, results=25))
    assert [job["id"] for job in jobs] == [f"nvidia:JR{n}" for n in range(25)]
    requested = [(body["offset"], body["limit"]) for body in fetcher.bodies]
    assert requested == [(0, 20), (20, 20), (25, 20)]


def test_an_early_empty_page_stops_naming_the_career_site():
    fetcher = PagedFetcher([page(numbered(20), total=2000), page([], total=2000)])
    with pytest.raises(Stopped, match=f"^Workday site {BOARD} reported 2000 postings") as stop:
        asyncio.run(workday.search(fetcher, board=BOARD, results=100))
    assert len(stop.value.partial) == 20


def test_the_first_pages_total_stands_and_warns_at_the_cap(caplog, monkeypatch):
    # A career site can report total 0 on later pages.
    monkeypatch.setattr(workday, "MAX_TOTAL", 43)
    pages = [page(numbered(20), total=43), page(numbered(20, 20), total=0)]
    fetcher = PagedFetcher([*pages, page(numbered(3, 40), total=0)])
    assert len(asyncio.run(workday.search(fetcher, board=BOARD, results=100))) == 43
    assert "Workday reports at most 43 postings per search" in caplog.text


def test_a_total_below_the_cap_does_not_warn(caplog):
    fetcher = PagedFetcher([page(numbered(20), total=25), page(numbered(5, 20), total=25)])
    assert len(asyncio.run(workday.search(fetcher, board=BOARD, results=100))) == 25
    assert "at most" not in caplog.text

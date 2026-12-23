"""iCIMS portal parsing and paging tests."""

import asyncio
import json
import logging

import pytest
from fakes import PagedFetcher, StubFetcher, network_down, not_found, ok

from jobrake import Stopped
from jobrake.fetchkit import FetchResult
from jobrake.sites import icims

BOARD = "https://careers-usu.icims.com"
SEARCH = f"{BOARD}/jobs/search?ss=1&in_iframe=1"

# Two cards from GET {portal}/jobs/search?ss=1&pr={n}&in_iframe=1 on 2026-11-23, trimmed to the
# markup jobrake reads and two of each card's fields. USU's portal labels the places among the
# card's fields, and BrightSpring's in the card's header.
USU_CARD = """<li class="iCIMS_JobCardItem"><div class="row">
<div class="col-xs-6 header left">
<span class="sr-only field-label">Location : Name</span>
<span>
Logan Campus</span>
</div>
<div class="col-xs-6 header right">
<span class="sr-only field-label">Posted Date</span>
<span title="11/7/2025 12:49 PM">
1 year ago<span class="sr-only">(11/7/2025 12:49 PM)</span></span>
</div>
<div class="col-xs-12 title">
<a class="iCIMS_Anchor" href="https://careers-usu.icims.com/jobs/9668/energy-engineering-professor/job?in_iframe=1" title="9668 - Energy Engineering Professor">
<span class="sr-only field-label">Requisition Title</span>
<h3>
Energy Engineering Professor</h3>
</a>
</div>
<div class="col-xs-12 additionalFields"><dl class="iCIMS_JobHeaderGroup">
<div class="iCIMS_JobHeaderTag">
<dt class="iCIMS_JobHeaderField">Requisition ID</dt>
<dd class="iCIMS_JobHeaderData"><span>
2025-9668</span>
</dd>
</div>
<div class="iCIMS_JobHeaderTag">
<dt class="iCIMS_JobHeaderField"><span aria-hidden="true" class="glyphicons glyphicons-map-marker"></span>
<span class="sr-only field-label">Job Locations</span>
</dt>
<dd class="iCIMS_JobHeaderData"><span>
US-UT-Logan | US-UT-Price | US-UT-Vernal</span>
</dd>
</div>
</dl></div>
</div></li>"""
BRIGHTSPRING_CARD = """<li class="iCIMS_JobCardItem"><div class="row">
<div class="col-xs-6 header left">
<span class="sr-only field-label">Job Locations</span>
<span>
US-GA-MACON | US-GA-LAWRENCEVILLE | US-GA-ATLANTA</span>
</div>
<div class="col-xs-6 header right">
</div>
<div class="col-xs-12 title">
<a class="iCIMS_Anchor" href="https://careers-brightspring.icims.com/jobs/205589/full-time-board-certified-behavioral-analyst/job?in_iframe=1" title="205589 - Full-Time Board Certified Behavioral Analyst">
<span class="sr-only field-label">Title</span>
<h3>
Full-Time Board Certified Behavioral Analyst</h3>
</a>
</div>
<div class="col-xs-12 additionalFields"><dl class="iCIMS_JobHeaderGroup">
<div class="iCIMS_JobHeaderTag">
<dt class="iCIMS_JobHeaderField">Category</dt>
<dd class="iCIMS_JobHeaderData"><span>
Therapy</span>
</dd>
</div>
</dl></div>
</div></li>"""
POSTING = f"{BOARD}/jobs/9668/energy-engineering-professor/job"
CARD = {
    "site": "icims",
    "id": "careers-usu:9668",
    "url": POSTING,
    "title": "Energy Engineering Professor",
    "company": None,
    "locations": [{"name": "US-UT-Logan"}, {"name": "US-UT-Price"}, {"name": "US-UT-Vernal"}],
    "date": None,
}


def listing(cards, number=1, pages=1):
    """Wrap cards as a search page. A page without cards has no header, as the portal sends it."""
    header = (
        '<div class="container-fluid iCIMS_SearchResultsHeader">'
        f'<h2 class="iCIMS_SubHeader iCIMS_SubHeader_Jobs">\nSearch Results\nPage {number} of '
        f"{pages} \n</h2></div>"
    )
    return (
        '<html><body><div class="iCIMS_MainWrapper iCIMS_ListingsPage">'
        f'{header if cards else ""}<ul class="container-fluid iCIMS_JobsTable">{"".join(cards)}'
        "</ul></div></body></html>"
    )


def numbered(count, start=0):
    return [
        f'<li class="iCIMS_JobCardItem"><a class="iCIMS_Anchor" href="{BOARD}/jobs/{n}/engineer/'
        'job?in_iframe=1"><h3>Engineer</h3></a></li>'
        for n in range(start, start + count)
    ]


def test_a_search_page_parses_into_records():
    fetcher = StubFetcher({"/jobs/search": ok(listing([USU_CARD, BRIGHTSPRING_CARD]))})
    jobs = asyncio.run(icims.search(fetcher, board=f"{BOARD}/jobs/intro", query=" professor "))
    assert jobs == [
        CARD,
        {
            "site": "icims",
            "id": "careers-brightspring:205589",
            "url": "https://careers-brightspring.icims.com/jobs/205589/"
            "full-time-board-certified-behavioral-analyst/job",
            "title": "Full-Time Board Certified Behavioral Analyst",
            "company": None,
            "locations": [
                {"name": "US-GA-MACON"},
                {"name": "US-GA-LAWRENCEVILLE"},
                {"name": "US-GA-ATLANTA"},
            ],
            "date": None,
        },
    ]
    assert fetcher.requests == [f"{SEARCH}&searchKeyword=professor&pr=0"]


@pytest.mark.parametrize(
    ("label", "locations"),
    [
        ("Job Location", CARD["locations"]),  # Prime Healthcare's portal says this
        ("Standorte", []),  # an employer may label the field anything
    ],
)
def test_a_card_reads_its_places_only_under_the_job_location_label(label, locations):
    fetcher = PagedFetcher([listing([USU_CARD.replace("Job Locations", label)])])
    assert asyncio.run(icims.search(fetcher, board=BOARD)) == [CARD | {"locations": locations}]


def test_a_card_link_relative_to_the_portal_names_its_posting():
    relative = numbered(1)[0].replace(BOARD, "")
    fetcher = StubFetcher({"/jobs/search": ok(listing([relative]))})
    (job,) = asyncio.run(icims.search(fetcher, board=BOARD))
    assert (job["id"], job["url"]) == ("careers-usu:0", f"{BOARD}/jobs/0/engineer/job")


def test_a_card_without_a_posting_link_is_skipped():
    unlinked = '<li class="iCIMS_JobCardItem"><h3>Engineer</h3></li>'
    elsewhere = numbered(1)[0].replace("/job?", "/apply?")
    fetcher = StubFetcher({"/jobs/search": ok(listing([unlinked, elsewhere, USU_CARD]))})
    assert asyncio.run(icims.search(fetcher, board=BOARD)) == [CARD]


def test_a_search_reads_each_page_up_to_the_last(caplog):
    # The portal counts pages, not postings, so the count is an estimate until the last page.
    pages = [
        listing(numbered(2), 1, 3),
        listing(numbered(2, 2), 2, 3),
        listing(numbered(1, 4), 3, 3),
    ]
    fetcher = PagedFetcher(pages)
    with caplog.at_level(logging.INFO, logger="jobrake.sites.icims"):
        jobs = asyncio.run(icims.search(fetcher, board=BOARD, query="professor"))
    assert [job["id"] for job in jobs] == [f"careers-usu:{n}" for n in range(5)]
    # The portal's own pager links drop the keyword, so every page's request names it.
    assert fetcher.requests == [f"{SEARCH}&searchKeyword=professor&pr={n}" for n in range(3)]
    progress = [record.progress for record in caplog.records if hasattr(record, "progress")]
    assert progress == [(2, 6), (4, 6), (5, 5)]


def test_a_search_that_matches_nothing_is_empty():
    fetcher = PagedFetcher([listing([])])
    assert asyncio.run(icims.search(fetcher, board=BOARD, query="zzqx")) == []


# A page past the last one comes back without cards or a header.
@pytest.mark.parametrize(
    "second", [listing([]), listing(numbered(2), 1, 3)], ids=["empty", "repeated"]
)
def test_a_search_ends_at_an_empty_or_repeated_page_with_a_warning(caplog, second):
    fetcher = PagedFetcher([listing(numbered(2), 1, 3), second])
    jobs = asyncio.run(icims.search(fetcher, board=BOARD))
    assert [job["id"] for job in jobs] == ["careers-usu:0", "careers-usu:1"]
    assert "reported 3 pages but sent 1" in caplog.text


@pytest.mark.parametrize(
    ("second", "match"),
    [
        (network_down(), "iCIMS request failed: connection reset"),
        # The portal served the first page, so it exists.
        (not_found(), "iCIMS request failed: HTTP 404"),
    ],
)
def test_a_search_cut_short_keeps_the_pages_it_read(second, match):
    fetcher = PagedFetcher([listing(numbered(2), 1, 3), second])
    with pytest.raises(Stopped, match=match) as stop:
        asyncio.run(icims.search(fetcher, board=BOARD))
    assert [job["id"] for job in stop.value.partial] == ["careers-usu:0", "careers-usu:1"]


@pytest.mark.parametrize(
    ("first", "match"),
    [
        (not_found(), "iCIMS has no portal at 'https://careers-usu.icims.com'"),
        # Without in_iframe=1 a portal answers with the employer's wrapper page.
        (ok("<html><body><iframe></iframe></body></html>"), "not an iCIMS search page"),
        (ok(listing(numbered(1)).replace("Page 1 of 1", "")), "which page of how many"),
    ],
)
def test_a_first_page_that_is_not_a_search_page_stops_the_search(first, match):
    with pytest.raises(Stopped, match=match) as stop:
        asyncio.run(icims.search(PagedFetcher([first]), board=BOARD))
    assert stop.value.partial == []


# A posting page's JSON-LD as USU's portal sent it on 2026-11-23, trimmed to the fields jobrake
# reads. The description is cut short, and two more places follow in the card's order. USU's portal leaves the organization's name empty.
DETAIL = {
    "@type": "JobPosting",
    "title": "Energy Engineering Professor",
    "hiringOrganization": {"name": "UNAVAILABLE", "sameAs": "UNAVAILABLE"},
    "datePosted": "2025-11-07T05:00:00.000Z",
    "validThrough": "2026-11-07T05:00:00.000Z",
    "employmentType": "FULL_TIME",
    "occupationalCategory": "Faculty",
    "jobLocation": [
        {"address": {"addressCountry": "US", "addressLocality": "Logan", "addressRegion": "UT"}},
        {"address": {"addressCountry": "US", "addressLocality": "Price", "addressRegion": "UT"}},
        {
            "address": {
                "addressCountry": "US",
                "addressLocality": "Vernal",
                "addressRegion": "UNAVAILABLE",
            }
        },
    ],
    "description": "<h2>Overview</h2>\n<p>Utah State University seeks a professor.</p>",
}
# The record DETAIL fills, from a card or from its URL alone.
FILLED = {
    "site": "icims",
    "id": "careers-usu:9668",
    "url": POSTING,
    "title": "Energy Engineering Professor",
    "company": None,
    "locations": [
        {"name": "Logan, UT, US", "city": "Logan", "region": "UT", "country_code": "US"},
        {"name": "Price, UT, US", "city": "Price", "region": "UT", "country_code": "US"},
        {"name": "Vernal, US", "city": "Vernal", "country_code": "US"},
    ],
    "date": "2025-11-07",
    "description": "Overview\nUtah State University seeks a professor.",
    "employment_type": "full_time",
    "posted_at": "2025-11-07T05:00:00.000Z",
    "expires_at": "2026-11-07T05:00:00.000Z",
    "site_data": {"category": "Faculty"},
}


def posting(block):
    return (
        '<html><head><script type="application/ld+json">'
        f"{json.dumps(block)}</script></head><body></body></html>"
    )


def test_details_fill_each_card_from_its_posting_page():
    business_unit = {
        **DETAIL,
        "hiringOrganization": {"name": "SpringHealth", "sameAs": "https://springhealth.example"},
    }
    fetcher = StubFetcher(
        {
            "/jobs/search": ok(listing([USU_CARD, *numbered(1)])),
            "/jobs/9668/": ok(posting(DETAIL)),
            "/jobs/0/": ok(posting(business_unit)),
        }
    )
    assert asyncio.run(icims.search(fetcher, board=BOARD, details=True)) == [
        FILLED,
        FILLED
        | {
            "id": "careers-usu:0",
            "url": f"{BOARD}/jobs/0/engineer/job",
            "company": "SpringHealth",
            "company_url": "https://springhealth.example",
        },
    ]
    assert fetcher.requests[1] == f"{POSTING}?in_iframe=1"


def test_details_keep_a_closed_card_and_stop_on_unreadable_page():
    fetcher = StubFetcher(
        {
            "/jobs/search": ok(listing(numbered(2, 1))),
            "/jobs/1/": FetchResult("stub", 410, listing(numbered(2, 7))),  # closed since
            "/jobs/2/": ok(listing(numbered(2, 7))),  # a page without the posting's data
        }
    )
    with pytest.raises(Stopped, match="details for 1 of 2 postings") as stop:
        asyncio.run(icims.search(fetcher, board=BOARD, details=True))
    assert stop.value.partial == [
        CARD
        | {
            "id": f"careers-usu:{n}",
            "url": f"{BOARD}/jobs/{n}/engineer/job",
            "title": "Engineer",
            "locations": [],
        }
        for n in (1, 2)
    ]
    # The closed posting is not among the failed ones, which postings can retry.
    assert stop.value.failed == [f"{BOARD}/jobs/2/engineer/job"]


def test_postings_tell_a_closed_posting_from_a_failed_one():
    closed, failed = f"{BOARD}/jobs/1/job", f"{BOARD}/jobs/2/job"
    fetcher = StubFetcher(
        {
            "/jobs/9668/": ok(posting(DETAIL)),
            "/jobs/1/": FetchResult("stub", 410, listing(numbered(2, 7))),
            "/jobs/2/": not_found(),
        }
    )
    # Unlike the 410 a closed posting answers, a 404 says nothing about the posting.
    got = asyncio.run(icims.postings(fetcher, [POSTING, closed, failed]))
    assert got == {POSTING: FILLED, closed: None}
    assert fetcher.requests == [f"{url}?in_iframe=1" for url in (POSTING, closed, failed)]


def test_a_posting_with_one_place_outside_a_list_keeps_it():
    # A JSON-LD property with one value may hold it without a list.
    address = {"addressCountry": "US", "addressLocality": "Logan", "addressRegion": "UT"}
    fetcher = StubFetcher(
        {"/jobs/9668/": ok(posting(DETAIL | {"jobLocation": {"address": address}}))}
    )
    place = {"name": "Logan, UT, US", "city": "Logan", "region": "UT", "country_code": "US"}
    assert asyncio.run(icims.postings(fetcher, [POSTING])) == {
        POSTING: FILLED | {"locations": [place]}
    }


def test_a_value_the_portal_marks_unavailable_is_left_out():
    blank = dict.fromkeys(
        ("title", "description", "datePosted", "validThrough", "employmentType"), "UNAVAILABLE"
    )
    fetcher = StubFetcher({"/jobs/9668/": ok(posting(DETAIL | blank | {"jobLocation": []}))})
    assert asyncio.run(icims.postings(fetcher, [POSTING])) == {
        POSTING: CARD | {"title": None, "locations": [], "site_data": {"category": "Faculty"}}
    }


@pytest.mark.parametrize(
    ("reference", "posting_id", "url"),
    [
        (f"{POSTING}?in_iframe=1", "careers-usu:9668", POSTING),
        (
            "http://CAREERS-USU.icims.com/jobs/9668/energy-engineering-professor/job/?mode=view#x",
            "careers-usu:9668",
            POSTING,
        ),
        # The portal serves a posting under any title slug, or none.
        (f"{BOARD}/jobs/9668/job", "careers-usu:9668", f"{BOARD}/jobs/9668/job"),
        (
            "https://jobs-acme.icims.com/jobs/12/data%20analyst/job/",
            "jobs-acme:12",
            "https://jobs-acme.icims.com/jobs/12/data%20analyst/job",
        ),
    ],
)
def test_card_reads_a_posting_url_as_the_card_a_search_gives(reference, posting_id, url):
    named = icims.card(reference)
    assert (named["id"], named["url"]) == (posting_id, url)
    assert icims.card(named["url"]) == named


@pytest.mark.parametrize(
    "reference",
    [
        BOARD,  # the portal, not one of its postings
        f"{BOARD}/jobs/search?ss=1",
        f"{BOARD}/jobs/9668/energy-engineering-professor/apply",
        f"{BOARD}/jobs/energy-engineering-professor/job",  # no posting number
        f"{BOARD}/jobs/9668/../job",  # a client would request /jobs/job
        f"{BOARD}/jobs/９６６８/job",  # noqa: RUF001  fullwidth digits are the input under test
        "https://careers.usu.edu/jobs/9668/job",
        "https://careers-usu.icims.com.example.com/jobs/9668/job",
        "https://careers-usu.icims.com:8443/jobs/9668/job",
        "https://user@careers-usu.icims.com/jobs/9668/job",
    ],
)
def test_postings_reject_a_reference_that_is_not_an_icims_posting(reference):
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="not an iCIMS posting URL"):
        asyncio.run(icims.postings(fetcher, [POSTING, reference]))
    assert fetcher.requests == []

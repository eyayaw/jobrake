"""Avature portal parsing and paging tests."""

import asyncio
import json
import logging

import pytest
from fakes import PagedFetcher, StubFetcher, network_down, not_found, ok

from jobrake import Stopped
from jobrake.fetchkit import FetchResult
from jobrake.sites import avature

BOARD = "https://bloomberg.avature.net/careers"
SEARCH = f"{BOARD}/SearchJobs/"
POSTING = f"{BOARD}/JobDetail/Product-Analyst-Data-Quality-Analytics/46293"

# Cards from GET {portal}/SearchJobs/ on 2026-11-23, trimmed to the markup jobrake reads and a
# field or two of each employer's own. Siemens' portal splits a place into parts, links a posting
# without its title slug, and sits behind jobs.siemens.com. Avature's own portal marks its cards
# article--jobs and shows the place among fields it labels with icons.
BLOOMBERG_CARD = f"""<article class="article article--result" id="article--1">
<div class="article__header"><div class="article__header__text">
<h3 class="article__header__text__title title title--04">
<a class="link" href="{POSTING}">
            Product Analyst - Data Quality Analytics        </a>
</h3>
<div class="article__header__text__subtitle">
<span class="list-item-location">New York, New York, United States of America</span>
</div>
</div></div>
<div class="article__footer">
<a class="button button--primary" href="{POSTING}" tabindex="0">Apply</a>
<a class="button button--secondary" href="{BOARD}/SaveJob?jobId=46293" tabindex="0">Save</a>
</div>
</article>"""
SIEMENS_CARD = """<article class="article article--result 1" id="article--1">
<div class="article__header"><div class="article__header__text">
<h3 class="article__header__text__title title title--h3 title--white" data-au="ag-h3-6">
<a class="link" data-au="ag-a-10" href="https://jobs.siemens.com/en_US/externaljobs/JobDetail/530522">
Union HVAC Mechanical Equipment Serviceman</a>
</h3>
<div class="article__header__text__subtitle">
<span class="list-item-location">
<span class="list-item-jobCity">Phoenix</span>
<span aria-hidden="true" class="separator">,</span>
<span class="list-item-jobState">Arizona</span>
<span aria-hidden="true" class="separator">,</span>
<span class="list-item-jobCountry">United States of America</span>
</span>
<span aria-hidden="true" class="separator">•</span>
<span class="list-item-jobId">Job ID: 530522</span>
</div>
</div></div>
</article>"""
AVATURE_CARD = """<article class="article article--jobs js_collapsible js_collapsible--enabled">
<div class="article__header js_collapsible__header"><div class="article__header__text">
<h3 class="article__header__text__title article__header__text__title--8">
<a href="https://careers.avature.net/en_US/main/JobDetail/Argentina-Backend-Software-Engineer-Argentina/7057">
Backend Software Engineer</a>
</h3>
</div></div>
<div class="article__footer"><div class="article__footer__info">
<p><span aria-hidden="true" class="icon icon-tag"></span>Development</p>
<p><span aria-hidden="true" class="icon icon-address"></span>Argentina</p>
</div></div>
</article>"""
# What a search that matched nothing, and a page past the last one, hold in place of a posting.
NO_JOBS = """<article class="article article--result"><div class="article__header">
<div class="article__header__text"><h3 class="article__header__text__title title title--04">
No jobs found</h3></div></div></article>"""
CARD = {
    "site": "avature",
    "id": "bloomberg:46293",
    "url": POSTING,
    "title": "Product Analyst - Data Quality Analytics",
    "company": None,
    "locations": [{"name": "New York, New York, United States of America"}],
    "date": None,
}


def listing(cards, legend, kind="job", page="SearchJobs"):
    """Wrap cards as a search page with its count of results, as in ``1-12 of 317 results``."""
    return (
        f'<html><head><meta name="avature.portal.page" content="{page}">'
        f'<link rel="alternate" type="application/rss+xml" href="{SEARCH}feed/?{kind}RecordsPerPage='
        '2&" title="Jobs"></head><body><div class="list-controls__text">'
        f'<div class="list-controls__text__legend" aria-live="polite">\n{legend}\n</div></div>'
        f"{''.join(cards) or NO_JOBS}</body></html>"
    )


def numbered(count, start=0, board=BOARD):
    return [
        '<article class="article article--result"><h3>'
        f'<a class="link" href="{board}/JobDetail/Engineer/{n}">Engineer</a></h3></article>'
        for n in range(start, start + count)
    ]


def ids(jobs):
    return [job["id"] for job in jobs]


def test_a_search_page_parses_into_records():
    fetcher = StubFetcher({"/SearchJobs/": ok(listing([BLOOMBERG_CARD], "1 results"))})
    board = f"{BOARD}/SearchJobs/?jobOffset=12"  # any page on the portal names it
    assert asyncio.run(avature.search(fetcher, board=board, query=" data/quality analyst ")) == [
        CARD
    ]
    # The keyword is one path segment of the search address.
    assert fetcher.requests == [f"{SEARCH}data%2Fquality%20analyst"]


def test_a_card_names_a_place_only_where_its_portal_marks_one():
    siemens = "https://siemens.avature.net/en_US/externaljobs"
    served = FetchResult("https://jobs.siemens.com/en_US/externaljobs/SearchJobs/", 200)
    served.text = listing([SIEMENS_CARD], "1 - 1 of 1 results", kind="folder")
    (job,) = asyncio.run(avature.search(PagedFetcher([served]), board=siemens))
    assert job["locations"] == [{"name": "Phoenix, Arizona, United States of America"}]
    main = "https://careers.avature.net/en_US/main"
    fetcher = PagedFetcher([listing([AVATURE_CARD], "1 results")])
    assert asyncio.run(avature.search(fetcher, board=main)) == [
        {
            "site": "avature",
            "id": "careers:7057",
            "url": f"{main}/JobDetail/Argentina-Backend-Software-Engineer-Argentina/7057",
            "title": "Backend Software Engineer",
            "company": None,
            "locations": [],
            "date": None,
        }
    ]


def test_a_portal_behind_an_employers_domain_is_read_through_its_tenant_host():
    # ecb.avature.net answers 301 to talent.ecb.europa.eu, whose pages link postings there.
    alias, served = "https://ecb.avature.net/careers", "https://talent.ecb.europa.eu/careers"
    elsewhere = numbered(1, 9, board="https://jobs.example.com/careers")
    pages = [
        FetchResult(
            f"{served}/SearchJobs/", 200, listing(numbered(2, board=served), "1-2 of 3 results")
        ),
        listing(numbered(1, 2, board=served) + elsewhere, "3-3 of 3 results"),
    ]
    fetcher = PagedFetcher(pages)
    jobs = asyncio.run(avature.search(fetcher, board=alias))
    assert [(job["id"], job["url"]) for job in jobs] == [
        (f"ecb:{n}", f"{alias}/JobDetail/Engineer/{n}") for n in range(3)
    ]
    # The tenant's host is asked once, and the later pages go where it redirected.
    assert fetcher.requests == [f"{alias}/SearchJobs/", f"{served}/SearchJobs/?jobOffset=2"]


def test_a_card_without_a_posting_link_on_its_portal_is_skipped():
    elsewhere = numbered(1, board="https://jobs.example.com/careers")
    not_a_posting = numbered(1)[0].replace("/JobDetail/", "/Apply/")
    cards = [*elsewhere, not_a_posting, BLOOMBERG_CARD]
    fetcher = PagedFetcher([listing(cards, "1-3 of 3 results")])
    assert asyncio.run(avature.search(fetcher, board=BOARD)) == [CARD]


def test_a_search_pages_by_the_offset_its_portal_names(caplog):
    pages = [
        listing(numbered(2), "1-2 of 5 results", kind="folder"),
        listing(numbered(2, 2), "Showing 3-4 of 5 results", kind="folder"),
        listing(numbered(1, 4), "5-5 of 5 results", kind="folder"),
    ]
    fetcher = PagedFetcher(pages)
    with caplog.at_level(logging.INFO, logger="jobrake.sites.avature"):
        jobs = asyncio.run(avature.search(fetcher, board=BOARD, query="engineer"))
    assert ids(jobs) == [f"bloomberg:{n}" for n in range(5)]
    assert fetcher.requests == [
        f"{SEARCH}engineer",
        f"{SEARCH}engineer?folderOffset=2",
        f"{SEARCH}engineer?folderOffset=4",
    ]
    progress = [record.progress for record in caplog.records if hasattr(record, "progress")]
    assert progress == [(2, 5), (4, 5), (5, 5)]


# Siemens' portal says "999+" at any offset. A page past the last posting has no cards, and may
# have no count either.
CAPPED = [listing(numbered(600, n * 600), "1 - 600 of 999+ results") for n in range(3)]
PAST_THE_LAST = [listing([], "1 - 0 of 999+ results"), listing([], "")]


@pytest.mark.parametrize("empty", PAST_THE_LAST)
def test_a_count_that_stops_at_999_is_a_lower_bound(empty):
    fetcher = PagedFetcher([*CAPPED, empty])
    assert len(asyncio.run(avature.search(fetcher, board=BOARD, results=5000))) == 1800


@pytest.mark.parametrize("empty", PAST_THE_LAST)
def test_an_empty_page_before_999_cuts_the_search_short(empty):
    fetcher = PagedFetcher([CAPPED[0], empty])
    with pytest.raises(Stopped, match="reported 999 postings but sent an empty page after 600"):
        asyncio.run(avature.search(fetcher, board=BOARD, results=5000))


def test_a_search_that_matches_nothing_is_empty():
    # Avature's own portal shows no count then.
    fetcher = PagedFetcher([listing([], "")])
    assert asyncio.run(avature.search(fetcher, board=BOARD, query="zzqx")) == []


@pytest.mark.parametrize(
    ("second", "match"),
    [
        (listing([], "1-0 of 5 results"), "reported 5 postings but sent an empty page after 2"),
        # An empty page without a count leaves the earlier count standing.
        (listing([], ""), "reported 5 postings but sent an empty page after 2"),
        (network_down(), "Avature request failed: connection reset"),
        # The portal served the first page, so it exists.
        (not_found(), "Avature request failed: HTTP 404"),
    ],
)
def test_a_search_cut_short_keeps_the_pages_it_read(second, match):
    fetcher = PagedFetcher([listing(numbered(2), "1-2 of 5 results"), second])
    with pytest.raises(Stopped, match=match) as stop:
        asyncio.run(avature.search(fetcher, board=BOARD))
    assert ids(stop.value.partial) == ["bloomberg:0", "bloomberg:1"]


@pytest.mark.parametrize(
    ("first", "match"),
    [
        (not_found(), "Avature has no portal at 'https://bloomberg.avature.net/careers'"),
        (ok(listing(numbered(1), "1 results", page="Home")), "not an Avature search page"),
        (ok(listing(numbered(1), "1 results", kind="page")), "name its offset parameter"),
        (ok(listing(numbered(1), "")), "does not count its results"),
        # A count this version does not read stops the search, where a guess could end it early.
        (ok(listing(numbered(1), "1-12 of 1,317 results")), "does not count its results"),
    ],
)
def test_a_first_page_that_is_not_a_search_page_stops_the_search(first, match):
    with pytest.raises(Stopped, match=match) as stop:
        asyncio.run(avature.search(PagedFetcher([first]), board=BOARD))
    assert stop.value.partial == []


@pytest.mark.parametrize("query", [".", " .. "])
def test_a_query_of_dots_is_refused_before_any_request(query):
    # A client resolves SearchJobs/.. to the portal's home page.
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="cannot be searched on Avature"):
        asyncio.run(avature.search(fetcher, board=BOARD, query=query))
    assert fetcher.requests == []


# A posting page as Bloomberg's portal sent it on 2026-11-23, cut to one field of each kind: the
# title in a field of its own, fields the employer labels, and the description's rich text. The
# line for screen readers is Macquarie's, which heads each section it can collapse.
DETAIL = """<html><head>
<meta name="avature.portal.page" content="JobDetail">
<meta property="og:title" content="Product Analyst - Data Quality Analytics" />
<meta property="og:site_name" content="Bloomberg" />
</head><body>
<article class="article article--details regular-fields--cols-2Z"><div class="article__content">
<div class="article__content__view"><div class="article__content__view__field">
<div class="article__content__view__field__label">Location</div>
<div class="article__content__view__field__value">New York</div>
</div><div class="article__content__view__field">
<div class="article__content__view__field__label">Ref #</div>
<div class="article__content__view__field__value">10055182</div>
</div></div></div></article>
<article class="article article--details"><div class="article__header">
<h3>Description &amp; Requirements</h3>
<p class="visibility--hidden--visually">Press space or enter keys to toggle section visibility</p>
</div><div class="article__content"><div class="article__content__view">
<div class="article__content__view__field tf_replaceFieldVideoTokens field--rich-text">
<div class="article__content__view__field__value">
<p><b>The Role:</b></p><p>We are looking for a Data Quality Analyst.</p>
</div></div></div></div></article>
<article class="article article--actions"><a href="/careers/Login">Apply Now</a></article>
</body></html>"""
FILLED = CARD | {
    "company": "Bloomberg",
    "description": "Description & Requirements\nThe Role:\nWe are looking for a Data Quality Analyst.",
}
# Maximus builds its posting page itself, as Job-Description. Of the six portals read on
# 2026-11-23, only its page holds a schema.org JobPosting, here with a shorter description.
MAXIMUS = "https://maximus.avature.net/careers"
MAXIMUS_POSTING = (
    f"{MAXIMUS}/Job-Description/Network-Monitoring-Engineer-Annapolis-Junction-MD-USA-Onsite/45146"
)
MAXIMUS_DETAIL = {
    "@context": "https://schema.org/",
    "@type": "JobPosting",
    "title": "Network Monitoring Engineer",
    "description": "Maximus is seeking a Network Monitoring Engineer.</br></br>Active Secret "
    "Security clearance required.</br>",
    "hiringOrganization": {"@type": "Organization", "name": "Maximus", "logo": "maximuslogo.png"},
    "datePosted": "2026-11-23",
    "jobLocation": {
        "@type": "Place",
        "address": {
            "@type": "PostalAddress",
            "addressCountry": "USA",
            "addressRegion": "MD",
            "addressLocality": "Annapolis Junction",
            "postalCode": "20701",
        },
    },
    "employmentType": "FULL_TIME",
    "baseSalary": {
        "@type": "MonetaryAmount",
        "value": {"@type": "QuantitativeValue", "minValue": 100000, "maxValue": 125000},
    },
}
ERROR = FetchResult(f"{BOARD}/Error", 403, "<html><body>Page not found</body></html>")


def structured(block, page="Job-Description"):
    return (
        f'<html><head><meta name="avature.portal.page" content="{page}">'
        f'<script type="application/ld+json">{json.dumps(block)}</script></head>'
        "<body></body></html>"
    )


def test_details_fill_each_card_and_stop_when_one_fails():
    cards = [BLOOMBERG_CARD, *numbered(3)]
    fetcher = StubFetcher(
        {
            "/SearchJobs/": ok(listing(cards, "1-4 of 4 results")),
            "/46293": ok(DETAIL),
            "/Engineer/0": ok(DETAIL.replace("Bloomberg", "Bloomberg LP")),
            "/Engineer/1": ERROR,  # closed since
            "/Engineer/2": ok(listing(numbered(2, 7), "1-2 of 2 results")),  # not a posting page
        }
    )
    assert asyncio.run(avature.search(fetcher, board=BOARD, results=2, details=True)) == [
        FILLED,
        FILLED
        | {
            "id": "bloomberg:0",
            "url": f"{BOARD}/JobDetail/Engineer/0",
            "company": "Bloomberg LP",
            "locations": [],
        },
    ]
    with pytest.raises(Stopped, match="details for 1 of 4 postings") as stop:
        asyncio.run(avature.search(fetcher, board=BOARD, details=True))
    assert [job.get("description") is not None for job in stop.value.partial] == [
        True,
        True,
        False,
        False,
    ]
    # The closed posting is not among the failed ones, which postings can retry.
    assert stop.value.failed == [f"{BOARD}/JobDetail/Engineer/2"]


def test_a_double_escaped_ampersand_in_the_posting_title_is_decoded():
    # Bloomberg's og:title on 2026-12-19 escaped the ampersand twice.
    page = DETAIL.replace(
        "Product Analyst - Data Quality Analytics",
        "Senior Accounting Analyst, Core Accounting - Finance &amp;amp; Administration",
    )
    posting = asyncio.run(avature.postings(PagedFetcher([page]), [POSTING]))[POSTING]
    assert posting is not None
    assert (
        posting["title"] == "Senior Accounting Analyst, Core Accounting - Finance & Administration"
    )


def test_postings_fetch_each_posting_once_and_key_it_by_reference(caplog):
    copied = "http://BLOOMBERG.avature.net/careers/JobDetail/46293/?source=LinkedIn#apply"
    closed, failed = f"{BOARD}/JobDetail/x/46291", f"{BOARD}/JobDetail?jobId=2"
    fetcher = StubFetcher(
        {"/46293": ok(DETAIL), "/46291": ERROR, "jobId=2": FetchResult("stub", 403)}
    )
    got = asyncio.run(avature.postings(fetcher, [POSTING, copied, closed, failed]))
    # A posting read from its URL alone has no place: the page shows one only in a labeled field.
    read = FILLED | {"locations": []}
    assert got == {POSTING: read, copied: read, closed: None}
    assert fetcher.requests == [POSTING, closed, failed]
    assert "skipping posting" in caplog.text


def test_a_posting_page_with_structured_data_fills_what_its_markup_lacks():
    fetcher = StubFetcher({"/45146": ok(structured(MAXIMUS_DETAIL))})
    place = {
        "name": "Annapolis Junction, MD, US",
        "city": "Annapolis Junction",
        "region": "MD",
        "country_code": "US",
    }
    assert asyncio.run(avature.postings(fetcher, [MAXIMUS_POSTING])) == {
        MAXIMUS_POSTING: {
            "site": "avature",
            "id": "maximus:45146",
            "url": MAXIMUS_POSTING,
            "title": "Network Monitoring Engineer",
            "company": "Maximus",
            "locations": [place],
            "date": "2026-11-23",
            "description": "Maximus is seeking a Network Monitoring Engineer.\n"
            "Active Secret Security clearance required.",
            "employment_type": "full_time",
            "posted_at": "2026-11-23",
        }
    }


# The start of the ECB's posting page on 2026-11-23. It has none of Avature's labeled fields: a
# fact and a part of the text are each a paragraph with a title and a value.
ECB_DETAIL = """<html><head>
<meta name="avature.portal.page" content="JobDetail">
<meta property="og:title" content="Economist (ESCB/IO) - EU Institutions and Fora" />
</head><body>
<article class="article article--details"><div class="article__content article__content--jobview">
<p class="paragraph view__separator">
<span data-map="item-title"><strong>General Information</strong></span>
<span data-map="item-value"></span>
</p>
<p class="paragraph">
<span data-map="item-title"><strong>Contract end date</strong></span>
<span data-map="item-value">31.12.2027</span>
</p>
<p class="paragraph view__separator">
<span data-map="item-title"><strong>Your team</strong></span>
<span data-map="item-value"><div><div>You will be part of the EU Institutions and Fora Division.</div></div></span>
</p>
</div></article>
</body></html>"""


def test_facts_an_employer_lays_out_its_own_way_stay_in_the_description():
    fetcher = StubFetcher({"/46293": ok(ECB_DETAIL)})
    assert asyncio.run(avature.postings(fetcher, [POSTING])) == {
        POSTING: CARD
        | {
            "title": "Economist (ESCB/IO) - EU Institutions and Fora",
            "locations": [],
            "description": "General Information\nContract end date\n31.12.2027\n"
            "Your team\nYou will be part of the EU Institutions and Fora Division.",
        }
    }


@pytest.mark.parametrize(
    "page",
    [
        structured(MAXIMUS_DETAIL, page="Login"),
        structured(MAXIMUS_DETAIL | {"description": ""}),
        DETAIL.replace("article--details", "article--other"),
    ],
)
def test_a_page_without_a_posting_is_a_failed_read(page, caplog):
    fetcher = StubFetcher({"/46293": ok(page)})
    assert asyncio.run(avature.postings(fetcher, [POSTING])) == {}
    assert "skipping posting" in caplog.text


def test_a_posting_page_without_a_description_suggests_the_posting_closed(caplog):
    # Bloomberg's portal answered a posting its search no longer listed with the title and no
    # detail section on 2026-12-07.
    frame = DETAIL.partition("<body>")[0] + "<body></body></html>"
    assert asyncio.run(avature.postings(StubFetcher({"/46293": ok(frame)}), [POSTING])) == {}
    assert "has no description" in caplog.text


@pytest.mark.parametrize(
    ("reference", "posting_id", "url"),
    [
        (f"{POSTING}?source=LinkedIn", "bloomberg:46293", POSTING),
        # A portal serves a posting under any title slug, or none, and by its ID in the query.
        (f"{BOARD}/JobDetail/46293/", "bloomberg:46293", f"{BOARD}/JobDetail/46293"),
        (
            "https://mgl.avature.net/en_US/careers/JobDetail?source=x&jobId=25164",
            "mgl:25164",
            "https://mgl.avature.net/en_US/careers/JobDetail?jobId=25164",
        ),
        (MAXIMUS_POSTING, "maximus:45146", MAXIMUS_POSTING),
    ],
)
def test_card_reads_a_posting_url_as_the_card_a_search_gives(reference, posting_id, url):
    named = avature.card(reference)
    assert (named["id"], named["url"]) == (posting_id, url)
    assert avature.card(named["url"]) == named


@pytest.mark.parametrize(
    "reference",
    [
        BOARD,  # the portal, not one of its postings
        f"{BOARD}/SearchJobs/analyst",
        f"{BOARD}/JobDetail/Product-Analyst-Data-Quality-Analytics",  # no posting number
        f"{BOARD}/JobDetail?jobId=",
        f"{BOARD}/SaveJob?jobId=46293",
        f"{BOARD}/JobDetail/../46293",  # a client would request /careers/46293
        f"{BOARD}/../careers/JobDetail/x/46293",
        f"{BOARD}/JobDetail/x/４６２９３",  # noqa: RUF001  fullwidth digits are the input under test
        f"{BOARD}/JobDetail?jobId=４６２９３",  # noqa: RUF001  fullwidth digits are the input under test
        "https://bloomberg.avature.net/JobDetail/x/46293",  # no portal before the page
        "https://talent.ecb.europa.eu/careers/JobDetail/Senior-Economist-Research/15450",
        "https://bloomberg.avature.net.example.com/careers/JobDetail/x/46293",
        "https://bloomberg.avature.net:8443/careers/JobDetail/x/46293",
        "https://user@bloomberg.avature.net/careers/JobDetail/x/46293",
    ],
)
def test_postings_reject_a_reference_that_is_not_an_avature_posting(reference):
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="not an Avature posting URL"):
        asyncio.run(avature.postings(fetcher, [POSTING, reference]))
    assert fetcher.requests == []

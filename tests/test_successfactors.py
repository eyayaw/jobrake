"""SuccessFactors career site parsing and paging tests."""

import asyncio
import logging

import pytest
from fakes import PagedFetcher, StubFetcher, not_found, ok

from jobrake import Stopped
from jobrake.fetchkit import FetchResult
from jobrake.sites import successfactors

BOARD = "https://careers.ey.com"
SEARCH = f"{BOARD}/search/?q="

# A row from GET https://careers.ey.com/search/?q=&locationsearch=Berlin on 2026-11-23 and a tile
# from GET https://careers.carlsberg.com/search/?q= on 2026-11-23, trimmed to the markup jobrake
# reads, one of the tile's three screen sizes, and one of its other fields.
EY_ROW = """<tr class="data-row">
<td class="colTitle" headers="hdrTitle">
<span class="jobTitle hidden-phone">
<a href="/ey/job/Berlin-Rechtsanwalt-Arbeitsrecht-EY-Law-%28wmd%29-BE-10117/1454761633/" class="jobTitle-link">Rechtsanwalt Arbeitsrecht - EY Law (w/m/d)</a>
</span>
<div class="jobdetail-phone visible-phone">
<span class="jobTitle visible-phone">
<a class="jobTitle-link" href="/ey/job/Berlin-Rechtsanwalt-Arbeitsrecht-EY-Law-%28wmd%29-BE-10117/1454761633/">Rechtsanwalt Arbeitsrecht - EY Law (w/m/d)</a>
</span>
<span class="jobState visible-phone">BE</span>
</div>
</td>
<td class="colLocation hidden-phone" headers="hdrLocation">
<span class="jobLocation">
Berlin, BE, DE, 10117

<small class="nobr">+1 more&hellip;</small>
</span>
</td>
<td class="hidden-phone"></td>
</tr>"""
CARLSBERG_TILE = """<li class="job-tile job-id-1459556833 job-row-index-1" data-url="/CarlsbergDK/job/Valby-Carlsberg-Brand-Manager%2C-Marketing%2C%E2%80%AFValby%2C-Carlsberg-Denmark/1459556833/" data-row-index="1">
<div class="job-tile-cell"><div class="row job job-row">
<div class="col-md-12 sub-section sub-section-desktop hidden-xs hidden-sm">
<div class="oneline"><div class="tiletitle">
<span class="sr-only">Title</span>
<span class="col-md-12 section-title title" role="heading" aria-level="2">
<a class="jobTitle-link" href="/CarlsbergDK/job/Valby-Carlsberg-Brand-Manager%2C-Marketing%2C%E2%80%AFValby%2C-Carlsberg-Denmark/1459556833/">
Carlsberg Brand Manager, Marketing, Valby, Carlsberg Denmark
</a>
</span>
</div></div>
<div class="oneline">
<div id="job-1459556833-desktop-section-date" class="section-field date">
<span class="section-label">Posting Date</span>
<div id="job-1459556833-desktop-section-date-value">23 Nov 2026
</div>
</div>
<div id="job-1459556833-desktop-section-location" class="section-field location">
<span class="section-label">Location</span>
<div id="job-1459556833-desktop-section-location-value">Valby, DK
</div>
</div>
</div>
</div>
</div></div>
</li>"""
POSTING = f"{BOARD}/ey/job/Berlin-Rechtsanwalt-Arbeitsrecht-EY-Law-%28wmd%29-BE-10117/1454761633/"
CARD = {
    "site": "successfactors",
    "id": "careers.ey.com:1454761633",
    "url": POSTING,
    "title": "Rechtsanwalt Arbeitsrecht - EY Law (w/m/d)",
    "company": None,
    "locations": [{"name": "Berlin, BE, DE, 10117"}],
    "date": None,
}
NO_MATCH = '<div id="noresults" class="alert alert-block"><div id="attention">No match.</div></div>'


def page(body, kind="coreCSB search-page body"):
    """Wrap markup as a career site's page, which calls ``j2w.init``."""
    script = '<script type="text/javascript">\n//<![CDATA[\nj2w.init({"locale" : "en_US"});\n//]]>'
    return f'<html><head>{script}</script></head><body class="{kind}">{body}</body></html>'


def shown(first, last, total, words="Results {} \N{EN DASH} {} of {}"):
    """Word a table's count of results as a career site does."""
    return words.format(first, last, total)


def table(rows, count=None):
    count = count or shown(1, 25, 9544)
    return page(
        f'<div class="searchResultsShell"><span class="paginationLabel">{count}</span>'
        f'<table id="searchresults"><tbody>{"".join(rows)}</tbody></table></div>'
    )


def tiles(items, count="Showing 1 to 10 of 87 Jobs"):
    return page(
        f'<span id="tile-search-results-label">{count}</span>'
        f'<ul id="job-tile-list">{"".join(items)}</ul>'
    )


def numbered(count, start=0):
    return [
        f'<tr class="data-row"><td><a class="jobTitle-link" href="/job/Engineer/{n}/">Engineer</a>'
        "</td></tr>"
        for n in range(start, start + count)
    ]


def ids(jobs):
    return [job["id"] for job in jobs]


def test_a_table_row_parses_into_a_record():
    fetcher = StubFetcher({"/search/": ok(table([EY_ROW], shown(1, 1, 1)))})
    board = f"{BOARD}/search/?q=tax&startrow=50"  # any page on the career site names it
    jobs = asyncio.run(
        successfactors.search(fetcher, board=board, query=" arbeitsrecht ", location=" Berlin ")
    )
    assert jobs == [CARD]
    assert fetcher.requests == [f"{BOARD}/search/?q=arbeitsrecht&locationsearch=Berlin&startrow=0"]


def test_a_tile_parses_into_a_record():
    board = "https://careers.carlsberg.com"
    fetcher = PagedFetcher([tiles([CARLSBERG_TILE], "Showing 1 to 1 of 1 Jobs")])
    assert asyncio.run(successfactors.search(fetcher, board=board)) == [
        {
            "site": "successfactors",
            "id": "careers.carlsberg.com:1459556833",
            "url": f"{board}/CarlsbergDK/job/Valby-Carlsberg-Brand-Manager%2C-Marketing%2C"
            "%E2%80%AFValby%2C-Carlsberg-Denmark/1459556833/",
            "title": "Carlsberg Brand Manager, Marketing, Valby, Carlsberg Denmark",
            "company": None,
            "locations": [{"name": "Valby, DK"}],
            "date": None,
        }
    ]


@pytest.mark.parametrize(
    ("row", "error"),
    [
        ('<tr class="data-row"><td>Engineer</td></tr>', "no posting link"),
        (
            '<tr class="data-row"><a class="jobTitle-link" href="https://example.com/job/x/1/">x'
            "</a></tr>",
            "not a posting URL on https://careers.ey.com",
        ),
        (
            '<tr class="data-row"><a class="jobTitle-link" href="/talentcommunity/apply/1/">x</a>'
            "</tr>",
            "not a posting URL",
        ),
        (  # a client would ask for /1/
            '<tr class="data-row"><a class="jobTitle-link" href="https://careers.ey.com/job/../1/">'
            "x</a></tr>",
            "not a posting URL",
        ),
    ],
)
def test_a_card_that_does_not_link_a_posting_on_the_site_is_skipped(row, error, caplog):
    fetcher = PagedFetcher([table([row, EY_ROW], shown(1, 2, 2))])
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.successfactors"):
        assert asyncio.run(successfactors.search(fetcher, board=BOARD)) == [CARD]
    assert error in caplog.text


def test_a_search_reads_each_page_up_to_the_count():
    # The count is the third number, whatever the language of the words around it.
    pages = [
        table(numbered(25), shown(1, 25, 30)),
        table(numbered(5, 25), shown(26, 30, 30, "Ergebnisse {} \N{EN DASH} {} von {}")),
    ]
    fetcher = PagedFetcher(pages)
    jobs = asyncio.run(successfactors.search(fetcher, board=BOARD))
    assert ids(jobs) == [f"careers.ey.com:{n}" for n in range(30)]
    assert fetcher.requests == [f"{SEARCH}&startrow=0", f"{SEARCH}&startrow=25"]


def test_a_search_for_fewer_postings_than_a_page_holds_reads_one_page():
    fetcher = PagedFetcher([table(numbered(25), shown(1, 25, 30))])
    jobs = asyncio.run(successfactors.search(fetcher, board=BOARD, results=3))
    assert ids(jobs) == [f"careers.ey.com:{n}" for n in range(3)]


@pytest.mark.parametrize(
    "listed",
    [
        # EY's site lists nothing, and Carlsberg's its ten most recent postings.
        "",
        '<span id="tile-search-results-label">Showing 1 to 10 of 10 Jobs</span>'
        f'<ul id="job-tile-list">{CARLSBERG_TILE}</ul>',
    ],
)
def test_a_search_that_matches_nothing_is_empty(listed):
    fetcher = PagedFetcher([page(NO_MATCH + listed)])
    assert asyncio.run(successfactors.search(fetcher, board=BOARD, query="zzqq")) == []


@pytest.mark.parametrize(
    ("second", "match"),
    [
        # Past its last page, JTI's site says nothing matched and lists ten postings.
        (page(NO_MATCH + "".join(numbered(10, 90))), "reported 30 postings but sent an empty page"),
        (table([], shown(26, 25, 30)), "reported 30 postings but sent an empty page"),
        # The site served the first page, so it exists.
        (not_found(), "SuccessFactors request failed: HTTP 404"),
        (table(numbered(5, 25), "Page 2"), "cannot read"),
    ],
)
def test_a_search_cut_short_keeps_the_pages_it_read(second, match):
    fetcher = PagedFetcher([table(numbered(25), shown(1, 25, 30)), second])
    with pytest.raises(Stopped, match=match) as stop:
        asyncio.run(successfactors.search(fetcher, board=BOARD))
    assert len(stop.value.partial) == 25


@pytest.mark.parametrize(
    ("first", "match"),
    [
        (ok("<html><body>Jobs at Acme</body></html>"), "has no SuccessFactors job search"),
        (not_found(), "has no SuccessFactors job search. Copy the address"),
        # Bombardier's site, whose cards load from an address robots.txt disallows.
        (ok(page("", kind="coreCSB search-page body unify")), "newer job search"),
    ],
)
def test_a_first_page_that_is_not_a_search_page_stops_the_search(first, match):
    with pytest.raises(Stopped, match=match) as stop:
        asyncio.run(successfactors.search(PagedFetcher([first]), board=BOARD))
    assert stop.value.partial == []


# The microdata of GET {POSTING} on 2026-11-23, with its description cut to two paragraphs.
DETAIL = """<div class="jobDisplayShell" itemscope="itemscope" itemtype="http://schema.org/JobPosting">
<span itemprop="jobLocation" itemscope itemtype="http://schema.org/Place"><span itemprop="address" itemscope itemtype="http://schema.org/PostalAddress"><meta itemprop="addressLocality" content="Hamburg"><meta itemprop="addressRegion" content="HH"><meta itemprop="postalCode" content="20148"><meta itemprop="addressCountry" content="DE"></span><span itemprop="address" itemscope itemtype="http://schema.org/PostalAddress"><meta itemprop="addressLocality" content="Berlin"><meta itemprop="addressRegion" content="BE"><meta itemprop="postalCode" content="10117"><meta itemprop="addressCountry" content="DE"></span></span>
<meta itemprop="datePosted" content="Thu Nov 05 00:00:00 UTC 2026"><meta itemprop="validThrough" content="Thu Nov 04 23:00:00 UTC 2027"><meta itemprop="hiringOrganization" content="EY">
<div class="jobDisplay"><div class="content">
<div class="jobTitle"><div class="applylink pull-right"><a href="/talentcommunity/apply/1454761633/">Apply now »</a></div></div>
<div class="job">
<h1><span itemprop="title" data-careersite-propertyid="title">Rechtsanwalt Arbeitsrecht - EY Law (w/m/d)</span></h1>
<span class="jobdescription" itemprop="description"><p>Are you ready to shape your future with confidence?</p><p>Gemeinsam die Welt jeden Tag ein bisschen besser machen.</p></span>
</div>
</div></div>
</div>"""
# What a closed posting's page keeps of that, as three of EY's did on 2026-12-03.
CLOSED = """<div class="jobDisplayShell" itemscope="itemscope">
<div class="jobDisplay"><div class="content"><div class="jobTitle"></div>
<div class="job"><p><strong>The Job is no longer available.</strong></p></div>
</div></div>
</div>"""
FILLED = {
    **CARD,
    "company": "EY",
    "locations": [
        {"name": "Hamburg, HH, DE", "city": "Hamburg", "region": "HH", "country_code": "DE"},
        {"name": "Berlin, BE, DE", "city": "Berlin", "region": "BE", "country_code": "DE"},
    ],
    "date": "2026-11-05",
    "description": "Are you ready to shape your future with confidence?\n"
    "Gemeinsam die Welt jeden Tag ein bisschen besser machen.",
    "posted_at": "2026-11-05T00:00:00+00:00",
    "expires_at": "2027-11-04T23:00:00+00:00",
}


class Unfollowing(StubFetcher):
    """Record whether each request follows redirects."""

    def __init__(self, responses):
        super().__init__(responses)
        self.follows: list[bool] = []

    async def fetch(self, url, *, headers=None, json=None, follow_redirects=True):
        self.follows.append(follow_redirects)
        return await super().fetch(url, headers=headers, json=json)


def test_details_fill_a_card_and_keep_the_card_of_a_closed_posting():
    fetcher = Unfollowing(
        {
            "/search/": ok(table([EY_ROW, *numbered(1)], shown(1, 2, 2))),
            "/1454761633/": ok(page(DETAIL)),
            "/Engineer/0/": ok(page(CLOSED)),  # closed since the search
        }
    )
    jobs = asyncio.run(successfactors.search(fetcher, board=BOARD, details=True))
    closed = {"id": "careers.ey.com:0", "url": f"{BOARD}/job/Engineer/0/", "title": "Engineer"}
    assert jobs == [FILLED, CARD | closed | {"locations": []}]
    # A posting is read at its own address, as a redirect may lead to an error page robots.txt
    # disallows.
    assert fetcher.requests[1:] == [POSTING, f"{BOARD}/job/Engineer/0/"]
    assert fetcher.follows == [True, False, False]


@pytest.mark.parametrize(
    "answer",
    [
        FetchResult("stub", 302, headers={"Location": "/errorpage/?errortype=Exception"}),
        ok(page("<p>Maintenance</p>")),
        ok(page(DETAIL[: DETAIL.index('<span class="jobdescription"')])),  # no description
    ],
)
def test_details_stop_on_a_posting_page_they_cannot_read(answer):
    fetcher = StubFetcher({"/search/": ok(table([EY_ROW], shown(1, 1, 1))), "/job/": answer})
    with pytest.raises(Stopped, match="details for 1 of 1 postings") as stop:
        asyncio.run(successfactors.search(fetcher, board=BOARD, details=True))
    assert stop.value.partial == [CARD]
    # The site exports no postings to retry them with.
    assert stop.value.failed == []


def test_a_place_the_site_labels_without_parts_keeps_its_label():
    # A place without a region, as on Carlsberg's posting page on 2026-11-23.
    address = '<meta itemprop="streetAddress" content="Valby, DK">'
    detail = DETAIL.replace(DETAIL[DETAIL.index("<meta") : DETAIL.index("</span></span>")], address)
    fetcher = StubFetcher(
        {"/search/": ok(table([EY_ROW], shown(1, 1, 1))), "/job/": ok(page(detail))}
    )
    (job,) = asyncio.run(successfactors.search(fetcher, board=BOARD, details=True))
    assert job["locations"] == [{"name": "Valby, DK"}]


def test_a_date_in_another_format_is_left_out(caplog):
    detail = DETAIL.replace("Thu Nov 05 00:00:00 UTC 2026", "Thu Nov 05 00:00:00 CET 2026")
    fetcher = StubFetcher(
        {"/search/": ok(table([EY_ROW], shown(1, 1, 1))), "/job/": ok(page(detail))}
    )
    with caplog.at_level(logging.WARNING, logger="jobrake"):
        (job,) = asyncio.run(successfactors.search(fetcher, board=BOARD, details=True))
    assert "posted_at" not in job
    assert job["date"] is None
    assert job["expires_at"] == "2027-11-04T23:00:00+00:00"
    assert "Thu Nov 05 00:00:00 CET 2026" in caplog.text

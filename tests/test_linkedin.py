"""LinkedIn search, lookup, and posting-page tests."""

import asyncio
import json
import logging
from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import PagedFetcher, StubFetcher, network_down, not_found, ok, rate_limited

from jobrake import Stopped, cache
from jobrake.fetchkit import FetchResult
from jobrake.models import JobDict
from jobrake.sites import linkedin
from jobrake.sites.linkedin import client

pytestmark = pytest.mark.usefixtures("unlimited")


def linkedin_card(job_id, title="Economist", company="Acme"):
    return f"""
    <div class="base-search-card">
      <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/{job_id}?trk=x"></a>
      <span class="sr-only">{title}</span>
      <h4 class="base-search-card__subtitle"><a>{company}</a></h4>
      <div class="base-search-card__metadata">
        <span class="job-search-card__location">Seattle, WA</span>
        <time datetime="2026-08-01"></time>
      </div>
    </div>"""


def test_linkedin_parses_cards_and_dedups_by_posting_id():
    html = (
        linkedin_card("role-111")
        + linkedin_card("222")
        + linkedin_card("other-111")
        + linkedin_card("search")
        # details=True would request a card's link, so a link off LinkedIn is no card.
        + linkedin_card("role-333").replace("www.linkedin.com", "jobs.example.net")
        + linkedin_card("role-444").replace("https://www.linkedin.com", "https://[broken")
        # postings refuses a LinkedIn address off a posting's page, so such a link is no card.
        + linkedin_card("role-555").replace("/jobs/view/", "/jobs/collections/")
    )
    fetcher = StubFetcher({"seeMoreJobPostings": ok(html)})
    jobs = asyncio.run(linkedin.search(fetcher, query="economist", location="Seattle", results=3))
    assert [j["url"] for j in jobs] == [
        "https://www.linkedin.com/jobs/view/role-111",
        "https://www.linkedin.com/jobs/view/222",
    ]
    assert jobs[0]["id"] == "111"


# Posting 4502859865 as the guest search listed it and as its own page showed it, fetched
# 2026-12-22 and trimmed to the markup jobrake reads, with the description cut to one sentence.
SERVED_URL = (
    "https://uk.linkedin.com/jobs/view/lead-economist-and-policy-specialist-at-rssb-4502859865"
)
SERVED_CARD = f"""<li>
  <div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:4502859865">
    <a class="base-card__full-link" href="{SERVED_URL}?position=2&amp;pageNum=0">
      <span class="sr-only">
        Lead Economist and Policy Specialist
      </span>
    </a>
    <div class="base-search-card__info">
      <h3 class="base-search-card__title">Lead Economist and Policy Specialist</h3>
      <h4 class="base-search-card__subtitle">
        <a class="hidden-nested-link" href="https://uk.linkedin.com/company/rssb?trk=x">
          RSSB
        </a>
      </h4>
      <div class="base-search-card__metadata">
        <span class="job-search-card__location">
          London Area, United Kingdom
        </span>
        <span class="job-posting-benefits__text">Be an early applicant</span>
        <time class="job-search-card__listdate" datetime="2026-12-21">1 day ago</time>
      </div>
    </div>
  </div>
</li>"""
SERVED_PAGE = """<html><head><script type="application/ld+json">{
  "@context": "http://schema.org", "@type": "JobPosting",
  "datePosted": "2026-12-21T12:41:57.000Z", "validThrough": "2027-01-20T12:41:56.000Z",
  "title": "Lead Economist and Policy Specialist", "employmentType": "FULL_TIME",
  "description": "&lt;p&gt;RSSB is seeking a Lead Economist &amp;amp; Policy Specialist.&lt;/p&gt;",
  "hiringOrganization": {"@type": "Organization", "name": "RSSB",
    "sameAs": "https://uk.linkedin.com/company/rssb",
    "logo": "https://media.licdn.com/dms/image/rssb_logo?e=2147483647&amp;v=beta"},
  "industry": "Rail Transportation", "skills": "",
  "jobLocation": {"@type": "Place", "address": {"@type": "PostalAddress", "addressCountry": "GB",
    "addressLocality": "London Area", "addressRegion": null, "streetAddress": null},
    "latitude": 51.51649, "longitude": -0.128427},
  "educationRequirements": {"@type": "EducationalOccupationalCredential",
    "credentialCategory": "bachelor degree"},
  "experienceRequirements": {"@type": "OccupationalExperienceRequirements",
    "monthsOfExperience": 6}
}</script></head><body>
<button data-tracking-control-name="public_jobs_apply-link-onsite" id="topbar-apply">Apply</button>
<a class="topcard__org-name-link" href="https://uk.linkedin.com/company/rssb?trk=x"> RSSB </a>
<span class="topcard__flavor topcard__flavor--bullet"> London Area, United Kingdom </span>
<figcaption class="num-applicants__caption"> Be among the first 25 applicants </figcaption>
</body></html>"""
SERVED_SUMMARY = {
    "site": "linkedin",
    "id": "4502859865",
    "url": SERVED_URL,
    "title": "Lead Economist and Policy Specialist",
    "company": "RSSB",
    "locations": [{"name": "London Area, United Kingdom"}],
    "date": "2026-12-21",
}


def test_a_search_card_parses_into_a_whole_record():
    fetcher = StubFetcher({"seeMoreJobPostings": ok(SERVED_CARD)})
    assert asyncio.run(linkedin.search(fetcher, location="London, England", results=1)) == [
        SERVED_SUMMARY
    ]


def test_details_fill_a_card_into_a_whole_record():
    fetcher = StubFetcher({"seeMoreJobPostings": ok(SERVED_CARD), SERVED_URL: ok(SERVED_PAGE)})
    search = linkedin.search(fetcher, location="London, England", results=1, details=True)
    assert asyncio.run(search) == [
        SERVED_SUMMARY
        | {
            "locations": [
                {
                    "name": "London Area, United Kingdom",
                    "city": "London Area",
                    "country_code": "GB",
                    "latitude": 51.51649,
                    "longitude": -0.128427,
                }
            ],
            "description": "RSSB is seeking a Lead Economist & Policy Specialist.",
            "company_url": "https://uk.linkedin.com/company/rssb",
            "company_logo": "https://media.licdn.com/dms/image/rssb_logo?e=2147483647&v=beta",
            "employment_type": "full_time",
            "posted_at": "2026-12-21T12:41:57.000Z",
            "expires_at": "2027-01-20T12:41:56.000Z",
            "apply_type": "onsite",
            "experience_months": 6,
            "education": "bachelor degree",
        }
    ]


def test_pagination_advances_by_every_served_card_until_an_empty_page(caplog):
    unparsable = '<div class="base-search-card"><span>no link</span></div>'
    fetcher = PagedFetcher(
        [
            linkedin_card("111") + linkedin_card("222"),
            linkedin_card("111") + linkedin_card("222"),  # overlapped offsets: nothing new
            unparsable + linkedin_card("333"),
            "",
        ]
    )
    with caplog.at_level(logging.INFO, logger="jobrake.sites.linkedin"):
        jobs = asyncio.run(linkedin.search(fetcher, query="x", location="Seattle", results=10))

    assert [job["id"] for job in jobs] == ["111", "222", "333"]
    starts = [parse_qs(urlsplit(url).query)["start"] for url in fetcher.requests]
    assert starts == [["0"], ["2"], ["4"], ["6"]]  # the unparsable card counts too
    progress = [record.progress for record in caplog.records if hasattr(record, "progress")]
    assert progress == [(2, 10), (2, 10), (3, 10)]


def test_a_first_page_without_one_readable_card_stops_the_search():
    # As after a change to the card's markup: the cards arrive, and none links a posting.
    unparsable = '<div class="base-search-card"><span>no link</span></div>'
    fetcher = PagedFetcher([unparsable * 10])
    with pytest.raises(Stopped, match="none of its 10 results links to a posting"):
        asyncio.run(linkedin.search(fetcher, query="x", location="Seattle", results=30))
    assert len(fetcher.requests) == 1


def test_a_failed_page_stops_the_search_keeping_the_earlier_pages():
    refusals = [rate_limited() for _ in range(1 + client.RETRIES)]
    fetcher = PagedFetcher([ok(linkedin_card("111") + linkedin_card("222")), *refusals])
    with pytest.raises(Stopped, match=r"HTTP 429\. Kept the 2 postings") as stop:
        asyncio.run(linkedin.search(fetcher, query="x", location="Seattle", results=5))
    assert [job["id"] for job in stop.value.partial] == ["111", "222"]
    assert len(fetcher.requests) == 1 + (1 + client.RETRIES)  # the second page's retries


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (FetchResult("https://www.linkedin.com/login", 200, "<form></form>"), "not a results page"),
        # the endpoint's own path, without its 200
        (FetchResult("stub", 204), "not a results page"),
        (FetchResult("stub", text="[]"), "the fetcher reported no HTTP status"),
    ],
)
def test_an_answer_other_than_the_endpoints_200_stops_the_search_keeping_the_earlier_pages(
    answer, message
):
    fetcher = PagedFetcher([linkedin_card("111"), answer])
    with pytest.raises(Stopped, match=message) as stop:
        asyncio.run(linkedin.search(fetcher, query="x", location="Seattle", results=5))
    assert [job["id"] for job in stop.value.partial] == ["111"]


def test_warns_on_empty_first_page(caplog):
    fetcher = StubFetcher({"seeMoreJobPostings": ok("<!DOCTYPE html>\n<!---->")})
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        jobs = asyncio.run(linkedin.search(fetcher, query="x", location="Amsterdam"))
    assert jobs == []
    assert (
        "returned no postings for location='Amsterdam'. Either nothing matches, or the location"
        in caplog.text
    )


def test_warns_when_the_offset_cap_cuts_a_search_short(caplog):
    # 100 pages of 10 cards reach offset 1,000, past which LinkedIn serves nothing.
    pages = ["".join(linkedin_card(1000 + 10 * page + n) for n in range(10)) for page in range(100)]
    fetcher = PagedFetcher(pages)
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        jobs = asyncio.run(linkedin.search(fetcher, query="x", location="Seattle", results=2000))
    assert len(jobs) == 1000
    assert "serves nothing past offset 1000, fewer postings than requested" in caplog.text


def test_warns_when_a_geoid_search_starts_empty(caplog):
    fetcher = StubFetcher({"seeMoreJobPostings": ok("")})
    assert asyncio.run(linkedin.search(fetcher, geoid="102011674")) == []
    assert "returned no postings for geoId=102011674" in caplog.text


def test_no_warning_when_pagination_simply_ends(caplog):
    fetcher = PagedFetcher([linkedin_card("111"), ""])
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        jobs = asyncio.run(linkedin.search(fetcher, query="x", location="Seattle", results=5))
    assert [j["id"] for j in jobs] == ["111"]  # a card-less page: normal end
    assert caplog.records == []


def test_companies_lists_usable_candidates_in_linkedin_order():
    hits = [
        {"id": " 1173 ", "displayName": " ABN AMRO Bank N.V. ", "trackingId": "unused"},
        {"id": "2948083", "displayName": "ABN AMRO MeesPierson"},
        {"id": "company-slug", "displayName": "Acme"},
        {"id": "１２３", "displayName": "Acme"},  # noqa: RUF001  fullwidth digits are the input under test
        {"id": "456", "displayName": "   "},
        {"id": 789, "displayName": "Acme"},
        None,
    ]
    fetcher = StubFetcher({"typeaheadHits": ok(json.dumps(hits))})
    assert asyncio.run(linkedin.companies(fetcher, " ABN & AMRO ")) == [
        {"id": "1173", "name": "ABN AMRO Bank N.V."},
        {"id": "2948083", "name": "ABN AMRO MeesPierson"},
    ]
    assert len(fetcher.requests) == 1
    assert parse_qs(urlsplit(fetcher.requests[0]).query) == {
        "query": ["ABN & AMRO"],
        "typeaheadType": ["COMPANY"],
    }
    with pytest.raises(ValueError, match="Pass the company name"):
        asyncio.run(linkedin.companies(fetcher, "   "))
    assert len(fetcher.requests) == 1


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (ok("[]"), []),
        (network_down(), None),
        (ok("<html>Sign in</html>"), None),
        (ok("{}"), None),
        (ok('[{"id": "bad", "displayName": "Acme"}]'), None),
    ],
)
def test_company_lookup_distinguishes_no_matches_from_failure(response, expected):
    fetcher = StubFetcher({"typeaheadHits": response})
    if expected is None:
        with pytest.raises(Stopped, match="LinkedIn "):
            asyncio.run(linkedin.companies(fetcher, "Acme"))
    else:
        assert asyncio.run(linkedin.companies(fetcher, "Acme")) == expected


def test_places_lists_usable_candidates_in_order():
    hits = [
        {"id": "1", "displayName": "Amsterdam, North Holland, Netherlands", "type": "GEO"},
        {"id": "   ", "displayName": "Amsterdam Area"},
        {"id": "3", "displayName": "   "},
        {"id": "2", "displayName": "Amsterdam, New York, United States", "type": "GEO"},
        {"id": "4", "displayName": "Amsterdam North Holland Netherlands"},
    ]
    fetcher = StubFetcher({"typeaheadHits": ok(json.dumps(hits))})
    assert asyncio.run(linkedin.places(fetcher, "amsterdam, ")) == [
        {"id": "1", "name": "Amsterdam, North Holland, Netherlands"},
        {"id": "2", "name": "Amsterdam, New York, United States"},
        {"id": "4", "name": "Amsterdam North Holland Netherlands"},
    ]
    assert "query=amsterdam%2C&" in fetcher.requests[0]
    with pytest.raises(ValueError, match="blank"):
        asyncio.run(linkedin.places(fetcher, "   "))
    assert len(fetcher.requests) == 1


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (
            {
                "query": "data",
                "company_ids": ["1173", "2220078"],
                "easy_apply": True,
                "early_applicant": True,
            },
            {
                "keywords": ["data"],
                "geoId": ["102890719"],
                "distance": ["25"],
                "f_TPR": ["r172800"],
                "sortBy": ["DD"],
                "f_C": ["1173,2220078"],
                "f_AL": ["true"],
                "f_EA": ["true"],
            },
        ),
        (
            {"query": "", "company_ids": [], "easy_apply": False, "early_applicant": False},
            {
                "keywords": [""],
                "geoId": ["102890719"],
                "distance": ["25"],
                "f_TPR": ["r172800"],
                "sortBy": ["DD"],
            },
        ),
    ],
    ids=["all-on", "all-off"],
)
def test_paginated_search_preserves_filters(filters, expected):
    fetcher = PagedFetcher([linkedin_card("111"), linkedin_card("222")])
    jobs = asyncio.run(
        linkedin.search(
            fetcher, geoid="102890719", max_age_hours=48, radius=40, results=2, **filters
        )
    )
    assert [job["id"] for job in jobs] == ["111", "222"]
    assert len(fetcher.requests) == 2
    # Kilometers go out as whole miles, here with a geoId and no location.
    for start, url in enumerate(fetcher.requests):
        params = parse_qs(urlsplit(url).query, keep_blank_values=True)
        assert params == expected | {"start": [str(start)]}


def test_search_by_geoid_needs_no_location_or_query():
    fetcher = StubFetcher({"seeMoreJobPostings": ok(linkedin_card("111"))})
    asyncio.run(linkedin.search(fetcher, results=1, geoid="12345"))
    assert "geoId=12345" in fetcher.requests[0]
    assert "location=" not in fetcher.requests[0]
    assert "f_TPR" not in fetcher.requests[0]  # no age limit by default


def test_search_details_hydrate_from_the_canonical_page():
    # A posting open in several cities can show one on its card and another on its page.
    place = {"address": {"addressLocality": "Bellevue", "addressRegion": "WA"}}
    page = job_page(jobLocation=place) + bullet("Bellevue, WA")
    fetcher = StubFetcher(
        {"seeMoreJobPostings": ok(linkedin_card("111")), "jobs/view/111": ok(page)}
    )
    jobs = asyncio.run(
        linkedin.search(fetcher, query="x", location="Seattle", results=1, details=True)
    )
    assert jobs[0]["description"] == "Great & big role"
    assert jobs[0]["employment_type"] == "full_time"
    assert jobs[0]["title"] == "Economist"  # summary fields survive the merge
    # The page's place replaces the card's whole, so its name and parts name one city.
    assert jobs[0]["locations"] == [{"name": "Bellevue, WA", "city": "Bellevue", "region": "WA"}]
    fetcher = StubFetcher(
        {
            "seeMoreJobPostings": ok(linkedin_card("222")),
            "jobs/view/222": ok(job_page(jobLocation=[{}, {}])),  # entries without a part
        }
    )
    jobs = asyncio.run(
        linkedin.search(fetcher, query="x", location="Seattle", results=1, details=True)
    )
    assert jobs[0]["locations"] == [
        {"name": "Seattle, WA"}
    ]  # a page without a place keeps the card's
    cards = StubFetcher({"seeMoreJobPostings": ok(linkedin_card("222"))})
    again = asyncio.run(
        linkedin.search(cards, query="x", location="Seattle", results=1, details=True)
    )
    assert again[0]["locations"] == [{"name": "Seattle, WA"}]  # and so does its cached record


def test_search_keeps_the_summary_when_the_posting_is_gone():
    fetcher = StubFetcher(
        {"seeMoreJobPostings": ok(linkedin_card("111")), "jobs/view/111": not_found()}
    )
    jobs = asyncio.run(
        linkedin.search(fetcher, query="x", location="Seattle", results=1, details=True)
    )
    assert jobs[0]["title"] == "Economist"
    assert "description" not in jobs[0]


def test_search_stops_when_a_posting_cannot_be_fetched():
    fetcher = StubFetcher(
        {"seeMoreJobPostings": ok(linkedin_card("111")), "jobs/view/111": rate_limited()}
    )
    with pytest.raises(Stopped, match="details for 1 of 1 postings") as stop:
        asyncio.run(
            linkedin.search(fetcher, query="x", location="Seattle", results=1, details=True)
        )
    assert [job["title"] for job in stop.value.partial] == ["Economist"]
    assert stop.value.failed == ["https://www.linkedin.com/jobs/view/111"]


CANONICAL = "https://nl.linkedin.com/jobs/view/economist-at-acme-111"


def in_en_us(page):
    """Return the address a read requests for ``page``, which asks for it in en-US."""
    return f"{page}?_l=en_US"


def job_page(apply="offsite", **overrides):
    posting = {
        "@type": "JobPosting",
        "description": "&lt;p&gt;Great &amp;amp; big role&lt;/p&gt;",
        "employmentType": "FULL_TIME",
        "datePosted": "2026-08-05T08:04:27.000Z",
        "validThrough": "2026-09-04T08:04:27.000Z",
        "hiringOrganization": {"sameAs": "https://nl.linkedin.com/company/acme"},
        "jobLocation": {"address": {"addressCountry": "NL"}, "latitude": 52.37},
    } | overrides
    button = (
        f'<button data-tracking-control-name="public_jobs_apply-link-{apply}"></button>'
        if apply
        else ""
    )
    return f"""
    <html><script type="application/ld+json">{json.dumps(posting)}</script>
    {button}
    <figcaption class="num-applicants__caption">Over 200 applicants</figcaption></html>"""


def blockless_page():
    # A country-level posting: a real posting page, localized, no schema.org block.
    return """
    <html><script type="application/ld+json">{"@type": "Organization"}</script>
    <div class="show-more-less-html__markup">Great &amp; big role</div>
    <button data-tracking-control-name="public_jobs_apply-link-offsite"></button>
    <li class="description__job-criteria-item">
      <h3 class="description__job-criteria-subheader">Tipo de empleo</h3>
      <span class="description__job-criteria-text">Jornada completa</span>
    </li>
    <div class="salary compensation__salary">756.000,00 AED/año - 924.000,00 AED/año</div>
    <figcaption class="num-applicants__caption">Over 200 applicants</figcaption></html>"""


def en_fragment(url=CANONICAL):
    # The same posting's guest fragment: identical markup in en-US, and the cheapest place LinkedIn
    # writes down the canonical URL.
    return f"""
    <html><a class="topcard__link" href="{url}?trk=public_jobs_topcard-title">
      <h2 class="top-card-layout__title topcard__title">Economist</h2></a>
    <a class="topcard__org-name-link"
      href="https://uk.linkedin.com/company/acme?trk=public_jobs_topcard-org-name">Acme</a>
    <span class="topcard__flavor topcard__flavor--bullet">Seattle, WA</span>
    <span class="num-applicants__caption topcard__flavor--metadata topcard__flavor--bullet">
      109 applicants</span>
    <img class="artdeco-entity-image" data-delayed-url="https://media.licdn.com/acme-logo.png"/>
    <div class="show-more-less-html__markup">Great &amp; big role</div>
    <li class="description__job-criteria-item">
      <h3 class="description__job-criteria-subheader">Employment type</h3>
      <span class="description__job-criteria-text">Full-time</span>
    </li>
    <div class="salary compensation__salary">AED 756,000.00/yr - AED 924,000.00/yr</div></html>"""


FRAGMENT = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting"
LOOKUP = f"{FRAGMENT}/111?_l=en_US"  # the guest fragment request for posting 111
OTHER = "https://nl.linkedin.com/jobs/view/other-at-acme-222"
WWW = "https://www.linkedin.com/jobs/view/economist-at-acme-111"
ABSENT = "<no such key>"


def bullet(place):
    return f'<span class="topcard__flavor topcard__flavor--bullet">{place}</span>'


def canonical_link(url):
    return f'<link rel="canonical" href="{url}">'


def fetched(found, reference) -> JobDict:
    """Return the record postings() fetched for a reference, failing for a gone or unfetched one."""
    job = found.get(reference)
    assert job is not None
    return job


def parsed(page) -> JobDict:
    """Return the record postings() builds from ``page`` served as CANONICAL."""
    fetcher = StubFetcher({"economist-at-acme-111": ok(page)})
    return fetched(asyncio.run(linkedin.postings(fetcher, [CANONICAL])), CANONICAL)


CLOSED = """<figure class="closed-job closed-job__flavor topcard__flavor-row">
  <figcaption class="closed-job__flavor--closed">No longer accepting applications</figcaption>
</figure>"""
# schema.org allows a list or an object where a string is typical.
UNION_VALUED = job_page(
    description={"@type": "Thing"},
    employmentType=["FULL_TIME", "CONTRACTOR"],
    hiringOrganization={
        "sameAs": ["https://nl.linkedin.com/company/acme"],
        "logo": {"@type": "ImageObject", "url": "https://media.licdn.com/acme.png"},
    },
    jobLocation={
        "address": {"addressCountry": {"@type": "Country", "name": "US"}},
        "latitude": "52.37",
    },
)
GRAPH = {
    "@graph": [
        {"@type": "Organization"},
        {"@type": ["Thing", "JobPosting"], "description": "Role"},
    ]
}


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        pytest.param(
            job_page(),
            {
                "description": "Great & big role",  # unescaped, then de-tagged
                "employment_type": "full_time",  # unified across sites
                "posted_at": "2026-08-05T08:04:27.000Z",  # timestamps kept whole
                "expires_at": "2026-09-04T08:04:27.000Z",
                "salary_min": ABSENT,
                "experience_months": ABSENT,
                "site_data": ABSENT,
            },
            id="a typical block",
        ),
        pytest.param(
            job_page(
                baseSalary={
                    "currency": "USD",
                    "value": {"minValue": 105000, "maxValue": 135000, "unitText": "YEAR"},
                },
                experienceRequirements={"monthsOfExperience": 36},
                educationRequirements={"credentialCategory": "bachelor degree"},
            ),
            {
                "salary_min": 105000,
                "salary_max": 135000,
                "salary_currency": "USD",
                "salary_period": "YEAR",
                "experience_months": 36,
                "education": "bachelor degree",
            },
            id="salary and requirements",
        ),
        pytest.param(
            job_page(experienceRequirements={"monthsOfExperience": 24.5}),
            {"experience_months": ABSENT},  # JobDict stores whole months
            id="fractional months of experience",
        ),
        pytest.param(
            job_page(experienceRequirements="3 years"),
            {"experience_months": ABSENT},
            id="experience as a bare string",
        ),
        # When a page has both the top card's markup and the block, the block wins.
        pytest.param(
            job_page(title="Senior Economist", hiringOrganization={"name": "Acme BV"})
            + en_fragment(),
            {"title": "Senior Economist", "company": "Acme BV"},
            id="the block over the markup",
        ),
        # Entities inside a script element reach the parser undecoded, so every string in the
        # block needs decoding, not just the description markup.
        pytest.param(
            job_page(
                title="Data &amp; Analytics Lead",
                hiringOrganization={
                    "name": "Johnson &amp; Johnson",
                    "logo": "https://media.licdn.com/logo?e=1&amp;v=beta",
                },
            ),
            {
                "title": "Data & Analytics Lead",
                "company": "Johnson & Johnson",
                "company_logo": "https://media.licdn.com/logo?e=1&v=beta",
            },
            id="entities",
        ),
        pytest.param(
            UNION_VALUED,
            {
                "description": ABSENT,  # an object is not a description
                "employment_type": "full_time",  # the first of a list
                "company_url": "https://nl.linkedin.com/company/acme",
                "company_logo": "https://media.licdn.com/acme.png",  # unwrapped ImageObject
            },
            id="union values",
        ),
        pytest.param(
            f'<script type="application/ld+json">{json.dumps(GRAPH)}</script>',
            {"description": "Role"},
            id="a block inside a graph",
        ),
        pytest.param(job_page() + CLOSED, {"site_data": {"closed": True}}, id="closed"),
        pytest.param(job_page(apply=None), {"apply_type": ABSENT}, id="no apply button"),
        # A country-level posting falls back to the markup. Its structured fields stay absent,
        # and localized labels and number formats must not half-parse into wrong values.
        pytest.param(
            blockless_page(),
            {
                "description": "Great & big role",
                "apply_type": "offsite",
                "posted_at": ABSENT,
                "employment_type": ABSENT,
                "salary_min": ABSENT,
            },
            id="localized markup without the block",
        ),
    ],
)
def test_a_posting_page_maps_what_it_can_extract_and_omits_the_rest(page, expected):
    job = parsed(page)
    assert {name: job.get(name, ABSENT) for name in expected} == expected


DELFT = {"addressLocality": "Delft", "addressRegion": "ZH", "addressCountry": "NL"}


@pytest.mark.parametrize(
    ("page", "locations"),
    [
        pytest.param(
            job_page(),
            [{"name": "NL", "country_code": "NL", "latitude": 52.37}],
            id="a country and a latitude",
        ),
        pytest.param(
            job_page(jobLocation={"address": DELFT}),
            [{"name": "Delft, ZH, NL", "city": "Delft", "region": "ZH", "country_code": "NL"}],
            id="a full address",
        ),
        # Each of several jobLocation entries is a place, named from its parts.
        pytest.param(
            job_page(
                jobLocation=[
                    {"address": {"addressLocality": "Delft", "addressCountry": "NL"}},
                    {"address": {"addressCountry": "JP"}},
                ]
            ),
            [
                {"name": "Delft, NL", "city": "Delft", "country_code": "NL"},
                {"name": "JP", "country_code": "JP"},
            ],
            id="several entries",
        ),
        pytest.param(
            job_page(jobLocation=[{"address": {"addressCountry": "DE"}}]),
            [{"name": "DE", "country_code": "DE"}],
            id="a list of one",
        ),
        # A Country object gives its name, and a latitude counts only when it is a number.
        pytest.param(UNION_VALUED, [{"name": "US", "country_code": "US"}], id="a country object"),
        pytest.param(
            job_page() + bullet("Amsterdam, North Holland, Netherlands"),
            [
                {
                    "name": "Amsterdam, North Holland, Netherlands",
                    "country_code": "NL",
                    "latitude": 52.37,
                }
            ],
            id="a lone place takes the top card's name",
        ),
        pytest.param(
            job_page(jobLocation={"address": {"addressLocality": "Utrecht"}})
            + bullet("Rotterdam, South Holland, Netherlands"),
            [{"name": "Rotterdam, South Holland, Netherlands", "city": "Utrecht"}],
            id="a lone place in another city is still one place",
        ),
    ],
)
def test_a_posting_page_names_its_places(page, locations):
    assert parsed(page)["locations"] == locations


@pytest.mark.parametrize("apply", ["offsite", "onsite", "whatevernext"])  # any value the page uses
def test_a_posting_page_reads_the_apply_kind(apply):
    assert parsed(job_page(apply=apply))["apply_type"] == apply


def test_a_blockless_page_maps_from_its_en_us_markup_in_one_request():
    # In en-US, a page without the block has the fragment's markup, so the fragment adds nothing.
    fetcher = StubFetcher({"economist-at-acme-111": ok(en_fragment()), "jobPosting": not_found()})
    job = fetched(asyncio.run(linkedin.postings(fetcher, [CANONICAL])), CANONICAL)
    assert fetcher.requests == [in_en_us(CANONICAL)]
    # A posting page has to yield a whole job, card or no card.
    assert (job["title"], job["company"]) == ("Economist", "Acme")
    # the place bullet, not the applicant count sitting in the bullet beside it
    assert job["locations"] == [{"name": "Seattle, WA"}]
    assert job["employment_type"] == "full_time"
    assert (job["salary_min"], job["salary_max"]) == (756000.0, 924000.0)
    assert (job["salary_currency"], job["salary_period"]) == ("AED", "YEAR")
    assert job["company_url"] == "https://uk.linkedin.com/company/acme"
    assert job["company_logo"] == "https://media.licdn.com/acme-logo.png"


def test_postings_have_three_outcomes():
    gone = "https://nl.linkedin.com/jobs/view/gone-at-acme-222"
    gone_alias = "https://www.linkedin.com/jobs/view/gone-at-acme-222"
    removed = "https://nl.linkedin.com/jobs/view/removed-at-acme-444"
    flaky = "https://nl.linkedin.com/jobs/view/flaky-at-acme-333"
    fetcher = StubFetcher(
        {
            "economist-at-acme-111": ok(job_page()),
            "gone-at": not_found(),
            "removed-at": FetchResult(url="stub", status=410),
            "flaky-at": rate_limited(),
        }
    )
    references = [CANONICAL, CANONICAL, gone, gone_alias, removed, flaky]
    got = asyncio.run(linkedin.postings(fetcher, references))
    assert fetched(got, CANONICAL)["employment_type"] == "full_time"
    assert (got[gone], got[gone_alias]) == (None, None)  # gone, and the alias shares it
    assert got[removed] is None  # a 410 says gone as a 404 does
    assert flaky not in got  # transient: safe to retry
    assert fetcher.requests.count(in_en_us(CANONICAL)) == 1  # deduped
    assert sum(1 for u in fetcher.requests if "gone-at" in u) == 1  # so is the alias


def test_a_posting_page_sent_without_http_200_is_left_out():
    fetcher = StubFetcher({"economist-at-acme-111": FetchResult("stub", 203, job_page())})
    assert asyncio.run(linkedin.postings(fetcher, [CANONICAL])) == {}


def test_postings_overlap_page_reads_and_keep_reference_order(caplog):
    references = [f"https://nl.linkedin.com/jobs/view/role-{n}" for n in range(111, 119)]

    class Overlapping(StubFetcher):
        active = 0
        peak = 0

        async def fetch(self, url, *, headers=None, json=None, follow_redirects=True):
            self.active += 1
            self.peak = max(self.peak, self.active)
            # Every read yields so that each worker starts one, and the first posting ends last.
            for _ in range(10 if url == in_en_us(references[0]) else 1):
                await asyncio.sleep(0)
            self.active -= 1
            return await super().fetch(
                url, headers=headers, json=json, follow_redirects=follow_redirects
            )

    fetcher = Overlapping({"linkedin.com": ok(job_page())})
    with caplog.at_level(logging.INFO, logger="jobrake.sites.linkedin"):
        got = asyncio.run(linkedin.postings(fetcher, references))
    assert fetcher.peak == 6
    assert fetcher.requests[-1] == in_en_us(references[0])
    assert list(got) == references
    assert all(fetched(got, ref)["description"] == "Great & big role" for ref in references)
    progress = [record.progress for record in caplog.records if hasattr(record, "progress")]
    assert progress == [(n, 8) for n in range(9)]


def test_a_lone_persistent_429_skips_its_posting_and_reads_the_rest(caplog):
    references = [f"https://nl.linkedin.com/jobs/view/role-{n}" for n in range(111, 135)]
    refused = references[7]
    fetcher = StubFetcher({"role-118": rate_limited(), "linkedin.com": ok(job_page())})
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        got = asyncio.run(linkedin.postings(fetcher, references))
    assert list(got) == [reference for reference in references if reference != refused]
    assert fetcher.requests.count(in_en_us(refused)) == 1 + client.RETRIES
    assert [record.getMessage() for record in caplog.records] == [
        f"skipping posting {refused}: LinkedIn rate limited it through 5 retries (HTTP 429). "
        "Retry it later"
    ]


def test_a_rate_limited_www_page_does_not_fall_back_to_the_fragment():
    fetcher = StubFetcher({"jobs/view/": rate_limited(), "jobPosting/111": not_found()})
    assert asyncio.run(linkedin.postings(fetcher, [WWW])) == {}
    assert fetcher.requests == [in_en_us(WWW)] * (1 + client.RETRIES)


def test_rate_limited_fragment_fails_a_redirected_posting():
    expired = FetchResult("https://nl.linkedin.com/jobs/search?trk=expired_jd_redirect", 200, "")
    fetcher = StubFetcher({"economist-at-acme-111": expired, "jobPosting/111": rate_limited()})
    assert asyncio.run(linkedin.postings(fetcher, [CANONICAL])) == {}
    assert fetcher.requests == [in_en_us(CANONICAL)] + [LOOKUP] * (1 + client.RETRIES)


@pytest.mark.parametrize("suffix", ["/", "?trk=public_jobs", "/?trk=public_jobs", "#apply"])
def test_postings_reduce_a_url_to_its_page(suffix):
    fetcher = StubFetcher({"economist-at-acme-111": ok(job_page())})
    got = asyncio.run(linkedin.postings(fetcher, [CANONICAL + suffix]))
    assert fetched(got, CANONICAL + suffix)["url"] == CANONICAL  # keyed as passed
    # fetched without a trailing slash, or the page omits the block
    assert fetcher.requests == [in_en_us(CANONICAL)]


def test_a_details_search_caches_the_page_without_its_card():
    page = job_page(title=" ")
    responses = {"seeMoreJobPostings": ok(linkedin_card("111")), "jobs/view/111": ok(page)}
    jobs = asyncio.run(
        linkedin.search(
            StubFetcher(responses), query="x", location="Seattle", results=1, details=True
        )
    )
    # the page's date wins over the card's, and its blank title leaves the card's
    assert (jobs[0]["date"], jobs[0]["title"]) == ("2026-08-05", "Economist")
    got = asyncio.run(linkedin.postings(StubFetcher({}), ["111"]))
    assert fetched(got, "111")["title"] is None  # the cached page keeps no card value
    cards = StubFetcher({"seeMoreJobPostings": ok(linkedin_card("111"))})
    again = asyncio.run(
        linkedin.search(cards, query="x", location="Seattle", results=1, details=True)
    )
    assert again == jobs  # a cached page fills the card as a fresh one does


def test_postings_attempt_each_posting_once(caplog):
    moved = "https://uk.linkedin.com/jobs/view/senior-economist-at-acme-111"
    fetcher = StubFetcher({"-111": ok("<html><body>signup wall</body></html>")})
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        got = asyncio.run(linkedin.postings(fetcher, [CANONICAL, moved]))
    assert got == {}  # nothing parsed: absent, safe to retry later
    assert len(fetcher.requests) == 1  # but the alias spends no second request now
    assert "no fields" in caplog.text


SLUGLESS = [
    "111",
    f"{FRAGMENT}/111",
    "https://nl.linkedin.com/jobs/view/111",
    "https://www.linkedin.com:443/jobs/view/111",
    "https://www.linkedin.com/comm/jobs/view/111?trk=eml",  # a job alert email's link
    "https://nl.linkedin.com/jobs/search/?currentJobId=111&keywords=economist",
    "https://nl.linkedin.com/jobs/view/111?currentJobId=222",  # the path names the posting
]


def resolving_fetcher():
    return StubFetcher(
        {
            "jobPosting/111": ok(en_fragment()),
            "economist-at-acme-111": ok(job_page(title="Economist")),
        }
    )


@pytest.mark.parametrize("reference", SLUGLESS)
def test_postings_resolve_a_slugless_reference_before_fetching_the_page(reference):
    fetcher = resolving_fetcher()
    job = fetched(asyncio.run(linkedin.postings(fetcher, [reference])), reference)
    # /jobs/view/111 answers without the schema.org block, so the ID buys the canonical URL from
    # the fragment first, even when the reference names a country.
    assert fetcher.requests == [LOOKUP, in_en_us(CANONICAL)]
    assert (job["id"], job["url"], job["title"]) == ("111", CANONICAL, "Economist")
    assert job["posted_at"] == "2026-08-05T08:04:27.000Z"  # what the block adds


@pytest.mark.parametrize(
    "reference",
    [CANONICAL, WWW, "https://linkedin.com/jobs/view/economist-at-acme-111", *SLUGLESS],
)
def test_a_posting_read_by_id_answers_its_other_addresses_from_the_cache(reference):
    fetcher = resolving_fetcher()
    job = fetched(asyncio.run(linkedin.postings(fetcher, ["111"])), "111")
    fetcher.requests.clear()
    # The cache stores both the address and the posting, so no reference sends a request.
    assert asyncio.run(linkedin.postings(fetcher, [reference])) == {reference: job}
    assert fetcher.requests == []


@pytest.mark.parametrize(
    "reference",
    [
        "https://www.linkedin.com/jobs/search",  # no posting id anywhere
        "https://www.linkedin.com/jobs/search/?currentJobId=111%2F222",  # not one id
        "https://example.test/private-123",  # another site's page ending in digits
        "https://nl.linkedin.com/company/acme-111",  # linkedin, but not a posting
        "ftp://nl.linkedin.com/jobs/view/economist-at-acme-111",  # not a web address
        "http://nl.linkedin.com/jobs/view/economist-at-acme-111",  # a cleartext request
        "https://notlinkedin.com/jobs/view/economist-at-acme-111",  # a host that ends alike
        "https://nl.linkedin.com:8443/jobs/view/economist-at-acme-111",  # another port
        "https://nl.linkedin.com/jobs/view/../../feed/economist-at-acme-111",  # resolves elsewhere
        "https://www.linkedin.com/jobs/search/../?currentJobId=111",  # a dot-segment before the ID
        "https://nl.linkedin.com/jobs/view/222/economist-at-acme-111",  # two segments after view
        "https://user:secret@nl.linkedin.com/jobs/view/economist-at-acme-111",  # credentials
        "https://nl.linkedin.com/jobs/view/economist-at-acme-\uff11\uff11\uff11",  # fullwidth digits
        "   ",  # a blank argument, which names nothing at all
    ],
)
def test_postings_reject_a_reference_that_is_not_a_linkedin_posting(reference):
    # A wrong address must fail rather than quietly become whichever linkedin posting shares its
    # trailing digits, or vanish and leave a short result.
    fetcher = StubFetcher({})
    with pytest.raises(ValueError, match="posting ID"):
        asyncio.run(linkedin.postings(fetcher, [CANONICAL, reference]))
    assert fetcher.requests == []


@pytest.mark.parametrize(
    "fragment",
    [
        pytest.param(en_fragment(url=OTHER), id="names another posting"),
        pytest.param("<html>no topcard</html>", id="names no posting"),
    ],
)
def test_postings_distrust_a_lookup_that_names_another_page(fragment):
    fetcher = StubFetcher({"jobPosting/111": ok(fragment)})
    assert asyncio.run(linkedin.postings(fetcher, ["111"])) == {}
    # Nothing is fetched on a link jobrake cannot tie back to posting 111.
    assert fetcher.requests == [LOOKUP]


def test_postings_collapse_the_addresses_of_one_posting():
    page = canonical_link(CANONICAL) + job_page(title="Economist")
    fetcher = StubFetcher({"economist-at-acme-111": ok(page)})
    references = [WWW, CANONICAL, "https://uk.linkedin.com/jobs/view/economist-at-acme-111", "111"]
    got = asyncio.run(linkedin.postings(fetcher, references))
    # One posting, read once from the first reference: the www page names the canonical one.
    assert fetcher.requests == [in_en_us(WWW), in_en_us(CANONICAL)]
    assert list(got) == references
    assert all(job == got[CANONICAL] for job in got.values())
    assert fetched(got, "111")["url"] == CANONICAL


def test_postings_stop_looking_up_ids_after_a_run_of_rate_limits(caplog):
    fetcher = StubFetcher({"jobPosting": rate_limited()})
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        assert asyncio.run(linkedin.postings(fetcher, [str(n) for n in range(111, 135)])) == {}
    # The six lookups in progress can retry. The workers refused first and second each start one
    # more before the third refusal ends the reads, and the remaining IDs never start.
    assert fetcher.requests.count(LOOKUP) == 6
    assert set(fetcher.requests) <= {f"{FRAGMENT}/{n}?_l=en_US" for n in range(111, 119)}
    assert "stopped at 0 of 24: 3 in a row were rate limited" in caplog.text


def test_postings_keep_what_they_resolved_in_reference_order(caplog):
    other = "https://nl.linkedin.com/jobs/view/other-at-acme-444"
    fetcher = StubFetcher(
        {
            "jobPosting/111": ok(en_fragment()),
            "economist-at-acme-111": ok(job_page(title="Economist")),
            "jobPosting/444": ok(en_fragment(url=other)),
            "other-at-acme-444": ok(job_page(title="Other")),
            "jobPosting/222": not_found(),  # gone
            "jobPosting/333": network_down(),  # retryable
        }
    )
    references = ["333", "444", "222", "111"]
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        got = asyncio.run(linkedin.postings(fetcher, references))
    assert list(got) == ["444", "222", "111"]  # reference order, the failure left out
    assert got["222"] is None
    assert [fetched(got, ref)["title"] for ref in ("444", "111")] == ["Other", "Economist"]
    assert [record.message for record in caplog.records] == [
        f"skipping posting {FRAGMENT}/333: connection reset",
    ]
    # a rerun asks only about the postings it did not fetch: 444 and 111 come from the cache
    # with their URLs
    fetcher.requests.clear()
    assert asyncio.run(linkedin.postings(fetcher, references)) == got
    assert fetcher.requests == [f"{FRAGMENT}/333?_l=en_US", f"{FRAGMENT}/222?_l=en_US"]


@pytest.mark.parametrize("by_id", [False, True])
def test_postings_fetch_a_us_posting_on_www(caplog, by_id):
    reference = "111" if by_id else WWW
    fetcher = StubFetcher(
        {
            "jobPosting/111": ok(en_fragment(url=WWW)),
            WWW: ok(canonical_link(WWW) + job_page(title="Economist")),
        }
    )
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        job = fetched(asyncio.run(linkedin.postings(fetcher, [reference])), reference)
    assert (job["id"], job["url"], job["title"]) == ("111", WWW, "Economist")
    assert job["posted_at"] == "2026-08-05T08:04:27.000Z"
    assert fetcher.requests == [LOOKUP] * by_id + [in_en_us(WWW)]
    assert caplog.records == []


@pytest.mark.parametrize(
    "address",
    [
        WWW,  # a foreign posting on www
        "https://nl.linkedin.com/jobs/view/analyst-at-acme-111",  # a renamed posting's old slug
    ],
)
def test_postings_follow_a_pages_canonical_link_to_another_address(address):
    fetcher = StubFetcher(
        {
            address: ok(canonical_link(CANONICAL) + en_fragment(url=address)),
            CANONICAL: ok(job_page(title="Economist")),
        }
    )
    got = asyncio.run(linkedin.postings(fetcher, [address]))
    job = fetched(got, address)
    assert fetcher.requests == [in_en_us(address), in_en_us(CANONICAL)]
    assert (job["url"], job["title"], job["description"]) == (
        CANONICAL,
        "Economist",
        "Great & big role",
    )
    assert job["posted_at"] == "2026-08-05T08:04:27.000Z"
    assert job["locations"] == [{"name": "NL", "country_code": "NL", "latitude": 52.37}]
    assert asyncio.run(linkedin.postings(StubFetcher({}), [address])) == got


def test_a_canonical_link_spelling_the_pages_address_another_way_costs_no_second_request():
    encoded = "https://de.linkedin.com/jobs/view/%C3%B6konom-at-acme-111"
    link = canonical_link("https://de.linkedin.com/jobs/view/ökonom-at-acme-111")
    fetcher = StubFetcher({"-111": ok(link + job_page(title="Economist"))})
    job = fetched(asyncio.run(linkedin.postings(fetcher, [encoded])), encoded)
    assert (job["url"], job["title"]) == (encoded, "Economist")
    assert fetcher.requests == [in_en_us(encoded)]


def test_a_page_whose_canonical_link_names_another_posting_is_skipped_with_the_reason(caplog):
    fetcher = StubFetcher({CANONICAL: ok(canonical_link(OTHER) + job_page())})
    with caplog.at_level(logging.WARNING, logger="jobrake.sites.linkedin"):
        assert asyncio.run(linkedin.postings(fetcher, [CANONICAL])) == {}
    assert f"skipping posting {CANONICAL}: its page names {OTHER} as canonical" in caplog.text


@pytest.mark.parametrize(
    "www_page",
    [
        pytest.param(not_found(), id="gone"),
        pytest.param(network_down(), id="unreachable"),
        pytest.param(ok(canonical_link(WWW)), id="names itself and has no fields"),
        pytest.param(ok(job_page(title="Wrong")), id="names no canonical address"),
        pytest.param(
            ok(canonical_link(OTHER) + job_page(title="Wrong")), id="names another posting"
        ),
    ],
)
def test_postings_resolve_a_www_page_they_cannot_use_with_the_guest_fragment(www_page, caplog):
    fetcher = StubFetcher(
        {
            WWW: www_page,
            "jobPosting/111": ok(en_fragment()),
            CANONICAL: ok(job_page(title="Economist")),
        }
    )
    job = fetched(asyncio.run(linkedin.postings(fetcher, [WWW])), WWW)
    assert (job["url"], job["title"], job["posted_at"]) == (
        CANONICAL,
        "Economist",
        "2026-08-05T08:04:27.000Z",
    )
    assert fetcher.requests == [in_en_us(WWW), LOOKUP, in_en_us(CANONICAL)]
    assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []


def test_a_failed_page_does_not_repeat_the_guest_lookup_it_already_used():
    fetcher = StubFetcher(
        {
            WWW: ok("<html>Sign in</html>"),
            "jobPosting/111": ok(en_fragment()),
            CANONICAL: ok("<html>Sign in</html>"),
        }
    )
    assert asyncio.run(linkedin.postings(fetcher, [WWW])) == {}
    assert fetcher.requests == [in_en_us(WWW), LOOKUP, in_en_us(CANONICAL)]


def test_two_pages_that_name_each_other_as_canonical_end_after_one_read_of_each():
    renamed = "https://nl.linkedin.com/jobs/view/analyst-at-acme-111"
    fetcher = StubFetcher(
        {
            CANONICAL: ok(canonical_link(renamed) + job_page()),
            renamed: ok(canonical_link(CANONICAL) + job_page()),
        }
    )
    assert asyncio.run(linkedin.postings(fetcher, [CANONICAL])) == {}
    assert fetcher.requests == [in_en_us(CANONICAL), in_en_us(renamed)]


@pytest.mark.parametrize("has_fields", [False, True])
def test_an_expired_page_cannot_replace_fields_from_its_surviving_fragment(has_fields):
    search_page = '<img class="artdeco-entity-image" data-delayed-url="wrong-logo.png">'
    expired = FetchResult(
        "https://nl.linkedin.com/jobs/search?trk=expired_jd_redirect", 200, search_page
    )
    fragment = en_fragment() if has_fields else f'<a class="topcard__link" href="{CANONICAL}"></a>'
    fetcher = StubFetcher({CANONICAL: expired, "jobPosting/111": ok(fragment)})
    got = asyncio.run(linkedin.postings(fetcher, ["111"]))
    if not has_fields:
        assert got == {}
        assert cache.CACHE.get("linkedin", ["111"]) == {}
        return
    job = fetched(got, "111")
    assert (job["title"], job["company"], job["company_logo"]) == (
        "Economist",
        "Acme",
        "https://media.licdn.com/acme-logo.png",
    )
    assert job["url"] == CANONICAL
    assert fetcher.requests == [LOOKUP, in_en_us(CANONICAL)]


@pytest.mark.parametrize("metadata", [False, True])
def test_postings_reuse_a_response_already_redirected_to_its_canonical_url(metadata):
    link = canonical_link(CANONICAL) if metadata else ""
    redirected = FetchResult(CANONICAL, 200, link + job_page(title="Economist"))
    fetcher = StubFetcher({WWW: redirected, "jobPosting/111": not_found()})
    job = fetched(asyncio.run(linkedin.postings(fetcher, [WWW])), WWW)
    assert (job["url"], job["title"]) == (CANONICAL, "Economist")
    assert fetcher.requests == [in_en_us(WWW)]

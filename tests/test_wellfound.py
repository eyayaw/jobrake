"""Wellfound search pages and public posting URLs."""

import asyncio
import json

import pytest
from fakes import PagedFetcher

from jobrake import Stopped, identify
from jobrake.fetchkit import FetchResult
from jobrake.sites import wellfound

# Trimmed from /role/r/data-scientist and /jobs/5276420-data-scientist on 2026-12-19.
URL = "https://wellfound.com/jobs/5276420-data-scientist"
PREMIER = {
    "id": "5276420",
    "slug": "data-scientist",
    "title": "Data Scientist",
    "jobType": "full-time",
    "locationNames": ["Charlotte"],
    "remoteConfig": {"kind": "REMOTE", "wfhFlexible": False},
    "acceptedRemoteLocationNames": ["United States"],
    "yearsExperienceMin": 2,
    "compensation": "$72k \u2013 $120k",
    "liveStartAt": 1795996800,
    "isBookmarked": False,
}
POSTING = {
    "@type": "JobPosting",
    "title": "Data Scientist",
    "hiringOrganization": {"name": "Premier.ag", "sameAs": "http://www.premier.ag"},
    "employmentType": "FULL_TIME",
    "jobLocationType": "TELECOMMUTE",
    "jobLocation": [
        {
            "address": {
                "addressLocality": "Charlotte",
                "addressRegion": "North Carolina",
                "addressCountry": "United States",
            },
            "latitude": 35.2271,
            "longitude": -80.8431,
        }
    ],
    "description": "<p>This position will support independent and collaborative research programs</p>",
    "datePosted": "2026-11-30T00:00:00Z",
    "experienceRequirements": {"monthsOfExperience": 24},
    "baseSalary": {
        "currency": "USD",
        "value": {"unitText": "YEAR", "minValue": 72000.0, "maxValue": 120000.0},
    },
    "directApply": False,
}
DETAIL = f"""<a href="/company/premier-ag">Premier.ag</a>
<script type="application/ld+json">{json.dumps(POSTING)}</script>"""


def page(*postings, total=1, pages=1, company=None):
    search = {"totalJobCount": total, "pageCount": pages, "startups": []}
    key = 'seoLandingPageJobSearchResults({"page":1,"remote":true,"role":"data-scientist"})'
    data = {"ROOT_QUERY": {"talent": {key: search}}}
    if postings:
        search["startups"].append({"__ref": "StartupResult:355120"})
        data["StartupResult:355120"] = {
            **(company or {"name": "Premier.ag", "slug": "premier-ag"}),
            "highlightedJobListings": [
                {"__ref": f"JobListingSearchResult:{job['id']}"} for job in postings
            ],
        }
    data.update({f"JobListingSearchResult:{job['id']}": job for job in postings})
    props = {"props": {"pageProps": {"apolloState": {"data": data}}}}
    return f'<script id="__NEXT_DATA__">{json.dumps(props)}</script>'


def test_search_keeps_remote_eligibility_separate_from_office_locations():
    fetcher = PagedFetcher([page(PREMIER)])
    jobs = asyncio.run(wellfound.search(fetcher, role="data-scientist", remote=True))
    assert fetcher.requests == ["https://wellfound.com/role/r/data-scientist"]
    assert jobs == [
        {
            "site": "wellfound",
            "id": "5276420",
            "url": URL,
            "title": "Data Scientist",
            "company": "Premier.ag",
            "company_url": "https://wellfound.com/company/premier-ag",
            "locations": [{"name": "Charlotte"}],
            "date": "2026-11-30",
            "posted_at": "2026-11-30T00:00:00+00:00",
            "employment_type": "full_time",
            "workplace_type": "remote",
            "experience_months": 24,
            "site_data": {
                "acceptedRemoteLocationNames": ["United States"],
                "compensation": "$72k \u2013 $120k",
            },
        }
    ]


def test_postings_reads_the_public_page_without_a_search():
    link = URL + "?source=jobs"
    fetcher = PagedFetcher([DETAIL])
    jobs = asyncio.run(wellfound.postings(fetcher, [link]))
    assert fetcher.requests == [URL]
    assert jobs == {
        link: {
            "site": "wellfound",
            "id": "5276420",
            "url": URL,
            "title": "Data Scientist",
            "company": "Premier.ag",
            "company_url": "https://wellfound.com/company/premier-ag",
            "locations": [
                {
                    "name": "Charlotte, North Carolina, United States",
                    "city": "Charlotte",
                    "region": "North Carolina",
                    "latitude": 35.2271,
                    "longitude": -80.8431,
                }
            ],
            "date": "2026-11-30",
            "posted_at": "2026-11-30T00:00:00Z",
            "description": "This position will support independent and collaborative research programs",
            "employment_type": "full_time",
            "workplace_type": "remote",
            "experience_months": 24,
            "salary_min": 72000.0,
            "salary_max": 120000.0,
            "salary_period": "YEAR",
            "salary_currency": "USD",
        }
    }


def test_postings_keeps_country_only_locations():
    # /jobs/364814-data-scientist on 2026-12-19.
    url = "https://wellfound.com/jobs/364814-data-scientist"
    posting = {
        "@type": "JobPosting",
        "title": "Data Scientist",
        "hiringOrganization": {"name": "SnagR"},
        "description": "<p>What we're looking for</p>",
        "jobLocation": [
            {"address": {"addressCountry": "Hong Kong"}},
            {"address": {"addressCountry": "United Kingdom"}},
        ],
    }
    fetcher = PagedFetcher([f'<script type="application/ld+json">{json.dumps(posting)}</script>'])
    job = asyncio.run(wellfound.postings(fetcher, [url]))[url]
    assert job is not None
    assert job["locations"] == [{"name": "Hong Kong"}, {"name": "United Kingdom"}]


@pytest.mark.parametrize(
    ("config", "remote", "expected"),
    [
        (None, True, "remote"),
        ({"kind": "ONSITE_OR_REMOTE"}, False, None),
        ({"kind": "ONSITE"}, True, "on_site"),
    ],
)
def test_search_follows_the_displayed_work_policy(config, remote, expected):
    posting = {**PREMIER, "remoteConfig": config, "remote": remote}
    fetcher = PagedFetcher([page(posting)])
    jobs = asyncio.run(wellfound.search(fetcher, role="data-scientist"))
    assert jobs[0].get("workplace_type") == expected


# Trimmed from /role/r/data-scientist and /jobs/364814-data-scientist on 2026-12-19.
CHOICE = {
    "id": "364814",
    "slug": "data-scientist",
    "title": "Data Scientist",
    "jobType": "full-time",
    "locationNames": ["Hong Kong", "United Kingdom"],
    "remote": True,
    "remoteConfig": {"kind": "ONSITE_OR_REMOTE", "wfhFlexible": False},
    "liveStartAt": 1677565286,
}
CHOICE_POSTING = {
    "@type": "JobPosting",
    "title": "Data Scientist",
    "hiringOrganization": {"name": "SnagR"},
    "employmentType": "FULL_TIME",
    "jobLocationType": "TELECOMMUTE",
    "jobLocation": [
        {"address": {"addressCountry": "Hong Kong"}},
        {"address": {"addressCountry": "United Kingdom"}},
    ],
    "description": "<p>What we're looking for</p>",
    "datePosted": "2023-02-28T06:21:26Z",
}


def choice_page(policy):
    label = '<span class="text-md font-semibold">Remote Work Policy</span>'
    shown = f"<div>{label}<p>{policy}</p></div>" if policy else ""
    script = f'<script type="application/ld+json">{json.dumps(CHOICE_POSTING)}</script>'
    return f'<a href="/company/snagr-1">SnagR</a>{script}{shown}'


def test_details_leave_out_the_workplace_of_an_office_or_remote_posting():
    fetcher = PagedFetcher([page(CHOICE), choice_page("Onsite or remote")])
    jobs = asyncio.run(wellfound.search(fetcher, role="data-scientist", details=True))
    assert jobs == [
        {
            "site": "wellfound",
            "id": "364814",
            "url": "https://wellfound.com/jobs/364814-data-scientist",
            "title": "Data Scientist",
            "company": "SnagR",
            "company_url": "https://wellfound.com/company/snagr-1",
            "locations": [{"name": "Hong Kong"}, {"name": "United Kingdom"}],
            "date": "2023-02-28",
            "posted_at": "2023-02-28T06:21:26Z",
            "description": "What we're looking for",
            "employment_type": "full_time",
        }
    ]


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        ("Remote only", "remote"),
        # /jobs/5375986, a remote posting, shows no policy.
        (None, "remote"),
        ("Onsite or remote", None),
        # Search results can flag an office posting as remote, too.
        ("In office<!-- --> - WFH flexibility", None),
    ],
)
def test_postings_follow_the_displayed_work_policy(policy, expected):
    url = "https://wellfound.com/jobs/364814-data-scientist"
    job = asyncio.run(wellfound.postings(PagedFetcher([choice_page(policy)]), [url]))[url]
    assert job is not None
    assert job.get("workplace_type") == expected


def test_a_posting_that_is_not_remote_and_shows_no_policy_has_no_workplace():
    url = "https://wellfound.com/jobs/364814-data-scientist"
    office = choice_page(None).replace('"jobLocationType": "TELECOMMUTE", ', "")
    job = asyncio.run(wellfound.postings(PagedFetcher([office]), [url]))[url]
    assert job is not None
    assert "workplace_type" not in job


def test_missing_company_slug_only_omits_the_profile_url():
    fetcher = PagedFetcher([page(PREMIER, company={"name": "Premier.ag"})])
    [job] = asyncio.run(wellfound.search(fetcher, remote=True))
    assert job["company"] == "Premier.ag"
    assert "company_url" not in job


def test_details_fetches_only_the_first_postings_wellfound_lists():
    # Prachub on /role/r/data-scientist, 2026-12-19, with the older posting put first.
    newer = {
        "id": "5375029",
        "slug": "junior-data-scientist",
        "title": "Junior Data Scientist",
        "liveStartAt": 1797555418,
    }
    older = {
        "id": "5079536",
        "slug": "junior-software-engineer-clone",
        "title": "Data Scientist",
        "liveStartAt": 1794732360,
    }
    results = page(older, newer, total=2)
    fetcher = PagedFetcher([results, FetchResult("stub", 410)])
    jobs = asyncio.run(wellfound.search(fetcher, remote=True, results=1, details=True))
    assert fetcher.requests == [
        "https://wellfound.com/remote",
        "https://wellfound.com/jobs/5079536-junior-software-engineer-clone",
    ]
    assert [job["id"] for job in jobs] == ["5079536"]


@pytest.mark.parametrize(
    ("options", "path"),
    [
        ({"role": ".net-developer"}, "/role/.net-developer"),
        ({"location": "berlin"}, "/location/berlin"),
        (
            {"role": "data-scientist", "location": "albuquerque"},
            "/role/l/data-scientist/albuquerque",
        ),
    ],
)
def test_empty_search(options, path):
    # /role/l/data-scientist/albuquerque returned pageCount 1 and no employers on 2026-12-19.
    fetcher = PagedFetcher([page(total=0)])
    assert asyncio.run(wellfound.search(fetcher, **options)) == []
    assert fetcher.requests == ["https://wellfound.com" + path]


def test_search_stops_at_page_count_and_warns_about_unlisted_matches(caplog):
    other = {
        "id": "5243240",
        "slug": "data-scientist",
        "title": "Data Scientist",
        "liveStartAt": 1796644340,
    }
    fetcher = PagedFetcher([page(PREMIER, pages=2, total=4), page(other, pages=2, total=3)])
    jobs = asyncio.run(wellfound.search(fetcher, role="data-scientist"))
    assert [job["id"] for job in jobs] == ["5276420", "5243240"]
    assert fetcher.requests == [
        "https://wellfound.com/role/data-scientist",
        "https://wellfound.com/role/data-scientist?page=2",
    ]
    assert "2 of 3" in caplog.text


def test_a_search_with_matches_but_no_listed_posting_stops():
    with pytest.raises(Stopped, match="reported 4 postings but sent none"):
        asyncio.run(wellfound.search(PagedFetcher([page(total=4)]), remote=True))


@pytest.mark.parametrize("status", [303, 404])
def test_unknown_slug_never_falls_back_to_a_broader_search(status):
    fetcher = PagedFetcher(
        [FetchResult("stub", status, headers={"Location": "/role/data-scientist"})]
    )
    with pytest.raises(Stopped, match="slugs"):
        asyncio.run(wellfound.search(fetcher, role="data-scientist", location="unknown"))
    assert fetcher.followed == [False]


def test_missing_results_on_a_later_page_stop_the_search():
    fetcher = PagedFetcher([page(PREMIER, pages=2, total=2), "<html>Access restricted</html>"])
    with pytest.raises(Stopped) as stopped:
        asyncio.run(wellfound.search(fetcher, remote=True))
    assert [job["id"] for job in stopped.value.partial] == ["5276420"]


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"location": "berlin", "remote": True},
        {"role": "data scientist"},
        {"location": ".."},
        {"role": "r/data-scientist"},
        {"location": "new-york?page=2"},
    ],
)
def test_invalid_search(options):
    with pytest.raises(ValueError, match="Wellfound"):
        wellfound.search.check(**options)


@pytest.mark.parametrize(
    "link",
    [
        URL,
        "https://www.wellfound.com/jobs/5276420-data-scientist/?source=jobs",
    ],
)
def test_identify_recognizes_wellfound_posting_urls(link):
    assert identify(link) == ("wellfound", "5276420")


@pytest.mark.parametrize(
    "link",
    [
        "https://wellfound.com/jobs/5276420",
        "https://wellfound.com/jobs/5276420-data-scientist/apply",
        "https://wellfound.com:443/jobs/5276420-data-scientist",
        "https://user@wellfound.com/jobs/5276420-data-scientist",
        "https://wellfound.com.evil.example/jobs/5276420-data-scientist",
    ],
)
def test_unrecognized_posting_urls(link):
    assert identify(link) is None


@pytest.mark.parametrize("status", [404, 410])
def test_unknown_and_removed_postings(status):
    fetcher = PagedFetcher([FetchResult("stub", status)])
    assert asyncio.run(wellfound.postings(fetcher, [URL])) == {URL: None}


def test_missing_posting_markup_is_a_failed_read():
    fetcher = PagedFetcher(["<html>Access restricted</html>"])
    assert asyncio.run(wellfound.postings(fetcher, [URL])) == {}


def test_challenged_search_stops_naming_the_bot_check():
    fetcher = PagedFetcher([page(PREMIER, pages=2, total=2), FetchResult("stub", 403)])
    with pytest.raises(Stopped, match="bot check refused the request") as stop:
        asyncio.run(wellfound.search(fetcher, remote=True))
    assert [job["id"] for job in stop.value.partial] == ["5276420"]


def test_challenged_postings_end_the_detail_reads(caplog):
    cards = [
        {**PREMIER, "id": str(5276420 + n), "slug": f"role-{n}", "liveStartAt": 1795996800 - n}
        for n in range(5)
    ]
    responses = [page(*cards, total=5), DETAIL, *(FetchResult("stub", 403) for _ in range(4))]
    fetcher = PagedFetcher(responses)
    with pytest.raises(Stopped) as stop:
        asyncio.run(wellfound.search(fetcher, remote=True, details=True))
    assert stop.value.failed == [
        f"https://wellfound.com/jobs/{5276420 + n}-role-{n}" for n in range(1, 5)
    ]
    # Three refusals in a row end the reads, so the last posting is never requested.
    assert fetcher.requests[1:] == [
        f"https://wellfound.com/jobs/{5276420 + n}-role-{n}" for n in range(4)
    ]
    assert caplog.text.count("bot check refused the request (HTTP 403)") == 3

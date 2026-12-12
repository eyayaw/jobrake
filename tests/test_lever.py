"""Lever Postings API parsing tests."""

import asyncio
import json

import pytest
from fakes import StubFetcher, network_down, not_found, ok

from jobrake import Stopped
from jobrake.sites import lever

GLOBAL = "https://api.lever.co/v0/postings"
EU = "https://api.eu.lever.co/v0/postings"

# api.eu.lever.co/v0/postings/tomtom?mode=json, fetched 2026-12-12. Shortened the HTML and
# repeated the first heading in opening to check it is ignored. The second posting omits the
# department and uses remote instead of hybrid to cover a second workplace type.
POSTINGS = [
    {
        "id": "b210eab0-bb70-4a4c-a4a3-1d3f32367bf9",
        "text": "Senior Data Scientist",
        "hostedUrl": "https://jobs.eu.lever.co/tomtom/b210eab0-bb70-4a4c-a4a3-1d3f32367bf9",
        "applyUrl": "https://jobs.eu.lever.co/tomtom/b210eab0-bb70-4a4c-a4a3-1d3f32367bf9/apply",
        "createdAt": 1796051351509,
        "country": "ES",
        "workplaceType": "hybrid",
        "categories": {
            "commitment": "Employee, Full Time",
            "department": "LOCATION INTELLIGENCE",
            "location": "Madrid, Spain",
            "team": "LI Signals and Intelligence",
            "allLocations": ["Madrid, Spain"],
        },
        "opening": "<p><strong>Meet the team</strong></p>",
        "description": "<p><strong>Meet the team</strong></p>\n"
        "<p>Join Signals &amp; Intelligence.</p>",
        "lists": [
            {
                "text": "What you will do: ",
                "content": "<div>\n<li>Analyze traffic flows.</li>\n"
                "<li>Build data pipelines.</li>\n</div>",
            }
        ],
        "additional": "<div><strong>What we offer</strong></div>"
        "<div>&nbsp;</div><div>Paid learning days.</div>",
    },
    {
        "id": "677cc96e-6772-4b73-9140-08fbb7412bad",
        "text": "Customer Solution Manager",
        "hostedUrl": "https://jobs.eu.lever.co/tomtom/677cc96e-6772-4b73-9140-08fbb7412bad",
        "applyUrl": "https://jobs.eu.lever.co/tomtom/677cc96e-6772-4b73-9140-08fbb7412bad/apply",
        "createdAt": 1760340796687,
        "country": "JP",
        "workplaceType": "remote",
        "categories": {
            "commitment": "Employee, Full Time",
            "location": "Tokyo, Japan",
            "team": "CRO Sales Automotive",
            "allLocations": ["Tokyo, Japan", "Nagoya, Japan"],
        },
        "description": "",
        "lists": [
            {
                "text": "The impact you'll make",
                "content": "<div>\n<li>Lead the account.</li>\n</div>",
            }
        ],
        "additional": "<div>Personal development budget.</div>",
    },
]


def test_a_board_on_the_eu_host_parses_into_records_after_a_global_404():
    fetcher = StubFetcher(
        {"api.lever.co": not_found(), "api.eu.lever.co": ok(json.dumps(POSTINGS))}
    )
    assert asyncio.run(lever.search(fetcher, board="tomtom")) == [
        {
            "site": "lever",
            "id": "b210eab0-bb70-4a4c-a4a3-1d3f32367bf9",
            "url": "https://jobs.eu.lever.co/tomtom/b210eab0-bb70-4a4c-a4a3-1d3f32367bf9",
            "title": "Senior Data Scientist",
            "company": None,
            "locations": [{"name": "Madrid, Spain", "country_code": "ES"}],
            "date": "2026-11-30",
            "description": "Meet the team\nJoin Signals & Intelligence.\nWhat you will do:\n"
            "Analyze traffic flows.\nBuild data pipelines.\nWhat we offer\nPaid learning days.",
            "employment_type": "employee_full_time",
            "department": "LOCATION INTELLIGENCE",
            "workplace_type": "hybrid",
            "posted_at": "2026-11-30T15:09:11.509000+00:00",
            "apply_url": "https://jobs.eu.lever.co/tomtom/b210eab0-bb70-4a4c-a4a3-1d3f32367bf9/apply",
            "team": "LI Signals and Intelligence",
        },
        {
            "site": "lever",
            "id": "677cc96e-6772-4b73-9140-08fbb7412bad",
            "url": "https://jobs.eu.lever.co/tomtom/677cc96e-6772-4b73-9140-08fbb7412bad",
            "title": "Customer Solution Manager",
            "company": None,
            "locations": [
                {"name": "Tokyo, Japan", "country_code": "JP"},
                {"name": "Nagoya, Japan"},
            ],
            "date": "2025-10-13",
            "description": "The impact you'll make\nLead the account.\nPersonal development budget.",
            "employment_type": "employee_full_time",
            "workplace_type": "remote",
            "posted_at": "2025-10-13T07:33:16.687000+00:00",
            "apply_url": "https://jobs.eu.lever.co/tomtom/677cc96e-6772-4b73-9140-08fbb7412bad/apply",
            "team": "CRO Sales Automotive",
        },
    ]
    assert fetcher.requests == [f"{GLOBAL}/tomtom?mode=json", f"{EU}/tomtom?mode=json"]


def test_the_description_keeps_every_section_on_its_own_line():
    posting = {
        **POSTINGS[0],
        "description": "Build software",
        "lists": [{"text": "Requirements", "content": "<li>Python</li>"}],
        "salaryDescription": "Plus commission",
        "additional": "Benefits included",
    }
    fetcher = StubFetcher({"api.lever.co": ok(json.dumps([posting]))})
    (job,) = asyncio.run(lever.search(fetcher, board="tomtom"))
    assert job["description"] == (
        "Build software\nRequirements\nPython\nPlus commission\nBenefits included"
    )
    # An unreadable lists field drops only its own sections from the description.
    fetcher = StubFetcher({"api.lever.co": ok(json.dumps([{**posting, "lists": 1}]))})
    (job,) = asyncio.run(lever.search(fetcher, board="tomtom"))
    assert job["description"] == "Build software\nPlus commission\nBenefits included"


def test_an_empty_global_board_skips_the_eu_host():
    fetcher = StubFetcher({"api.lever.co": ok("[]")})
    assert asyncio.run(lever.search(fetcher, board="example")) == []
    assert fetcher.requests == [f"{GLOBAL}/example?mode=json"]


def test_a_network_failure_skips_the_eu_host():
    fetcher = StubFetcher({"api.lever.co": network_down(), "api.eu.lever.co": ok("[]")})
    with pytest.raises(Stopped, match="connection reset"):
        asyncio.run(lever.search(fetcher, board="tomtom"))
    assert fetcher.requests == [f"{GLOBAL}/tomtom?mode=json"]

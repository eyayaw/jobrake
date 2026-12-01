"""Tests for the job data model."""

import math
import pickle

import pytest

from jobrake.models import (
    IDENTITY_FIELDS,
    SUMMARY_FIELDS,
    Stopped,
    employment_type,
    make_job,
    workplace_type,
)


def test_employment_type_is_unified_across_sites():
    # LinkedIn uses schema.org enums, Indeed uses labels, and Ashby uses camelCase enums
    assert employment_type("FULL_TIME") == employment_type("Full-time") == "full_time"
    assert employment_type("CONTRACTOR") == employment_type("Contract") == "contract"
    assert employment_type("INTERN") == employment_type("Internship") == "internship"
    assert [employment_type(label) for label in ("FullTime", "PartTime", "Intern")] == [
        "full_time",
        "part_time",
        "internship",
    ]
    assert employment_type(None) is None
    assert employment_type("---") is None


def test_workplace_type_reads_the_sites_labels_and_nothing_else():
    # Ashby's OnSite, then the spelling Lever's API sends and the one its README lists.
    labels = ("OnSite", "onsite", "on-site", "Remote", "Hybrid")
    assert [workplace_type(label) for label in labels] == [
        "on_site",
        "on_site",
        "on_site",
        "remote",
        "hybrid",
    ]
    # Lever's unspecified, and slugs of labels no site sends, are no workplace type.
    assert [workplace_type(label) for label in ("unspecified", "Hybrid work", None)] == [None] * 3
    assert "workplace_type" not in make_job(site="x", id="1", url="u", workplace_type="anywhere")


def test_site_data_keeps_the_fields_with_a_value_and_rejects_another_shape():
    fields = {
        "team": "Data",
        "levels": [],
        "note": "",
        "rank": None,
        "open": False,
    }
    assert make_job(site="x", id="1", url="u", site_data=fields)["site_data"] == {
        "team": "Data",
        "open": False,
    }
    assert "site_data" not in make_job(site="x", id="1", url="u", site_data={"team": None})
    # A cache row of another shape must fail here, so the cache reads it as a miss.
    for malformed in (["Data"], {1: "Data"}):
        with pytest.raises(TypeError):
            make_job(site="x", id="1", url="u", site_data=malformed)


def test_keywords_drop_blank_entries_and_reject_another_shape():
    # Personio employers type "finance ,mittelstand", and a trailing comma leaves an empty entry.
    keywords = ["finance ", "mittelstand", ""]
    assert make_job(site="x", id="1", url="u", keywords=keywords)["keywords"] == [
        "finance",
        "mittelstand",
    ]
    assert "keywords" not in make_job(site="x", id="1", url="u", keywords=[" "])
    for malformed in ("finance,mittelstand", [1]):
        with pytest.raises(TypeError):
            make_job(site="x", id="1", url="u", keywords=malformed)


def test_job_dict_keeps_summary_keys_and_omits_unavailable_detail():
    job = make_job(
        site="linkedin",
        id=" 1 ",
        url="u",
        title="t",
        company="c",
        locations=[{"name": "   "}],
        description="   ",
        company_url="   ",
        salary_min=None,
    )
    assert set(job) == {*IDENTITY_FIELDS, *SUMMARY_FIELDS}
    assert job["id"] == "1"
    assert job["locations"] == []
    assert job["date"] is None


def test_a_detail_of_zero_is_a_value_and_stays():
    # No applicants yet, or an unpaid role's salary of 0, says more than a missing key.
    zeros = {"applicants": 0, "experience_months": 0, "salary_min": 0, "salary_max": 0.0}
    job = make_job(site="x", id="1", url="u", **zeros)
    assert {name: job.get(name) for name in zeros} == zeros


def test_date_falls_back_to_the_posting_timestamp():
    job = make_job(
        site="indeed",
        id="1",
        title="t",
        company="c",
        url="u",
        posted_at="2026-08-05T08:04:27.000Z",
    )
    assert job["date"] == "2026-08-05"
    assert job["posted_at"] == "2026-08-05T08:04:27.000Z"  # kept whole
    # A date that does not parse falls back too.
    unreadable = make_job(site="x", id="1", url="u", date="last week", posted_at="2026-08-05")
    assert unreadable["date"] == "2026-08-05"
    # A readable date stands, as for a posting the site lists again after its first publication.
    relisted = make_job(site="x", id="1", url="u", date="2026-09-01", posted_at="2026-08-05")
    assert relisted["date"] == "2026-09-01"


def test_a_timestamp_that_is_not_iso_8601_is_left_out_with_a_warning(caplog):
    job = make_job(
        site="x", id="1", url="u", date="soon", posted_at=1763000000, expires_at="next spring"
    )
    assert job["date"] is None
    assert "posted_at" not in job
    assert "expires_at" not in job
    # Each warning names the field and the posting, so a user can find the value.
    assert "date 'soon' of u is not" in caplog.text
    assert "posted_at 1763000000 of u is not" in caplog.text
    assert "expires_at 'next spring' of u is not" in caplog.text


def test_make_job_rejects_a_record_outside_job_dict():
    # A cached row from an older field set must fail here rather than reach callers.
    with pytest.raises(TypeError, match="headcount"):
        make_job(site="linkedin", id="1", url="u", headcount=4)
    for identity in ({"id": "1"}, {"id": 1, "url": "u"}, {"id": " ", "url": "u"}):
        with pytest.raises(TypeError, match="must be a nonblank string"):
            make_job(site="linkedin", **identity)
    # So must a row whose detail has another type, which a parser would have left out.
    for name, value in [
        ("applicants", "200"),
        ("applicants", True),
        ("experience_months", 1.5),
        ("workplace_type", ["remote"]),
        ("salary_min", math.nan),
        ("salary_max", "100000"),
        ("department", ["Data"]),
        ("description", 5),
    ]:
        with pytest.raises(TypeError, match=f"job field {name} must be"):
            make_job(site="linkedin", id="1", url="u", **{name: value})
    assert make_job(site="linkedin", id="1", url="u", salary_min=50000)["salary_min"] == 50000


def test_stopped_keeps_its_partial_across_processes():
    # A process pool pickles a worker's exception to hand it back.
    job = make_job(site="linkedin", id="1", url="u")
    stop = pickle.loads(pickle.dumps(Stopped("HTTP 429", partial=[job])))
    assert (str(stop), stop.partial) == ("HTTP 429", [job])


def test_a_place_keeps_what_the_site_gives_and_a_malformed_one_is_rejected():
    locations = [
        {"city": " Berlin ", "country_code": "de", "latitude": 52.5},
        {"name": "Berlin, DE", "city": "Berlin", "country_code": "DE", "latitude": 52.5},  # again
        {"name": "Boston", "country_code": "Germany"},  # a country name, not a code
        {"name": "Hanoi", "country_code": "vnm"},  # an alpha-3 code
        {"name": "Leeds", "country_code": "UK"},  # ISO reserves UK for GB
        {"name": "Nowhere", "country_code": "ZZ"},  # unassigned
        {"name": "Juba", "country_code": "ß"},  # upper-cases to SS, South Sudan's code
        {"latitude": 1.0},  # coordinates alone name no place
        {"name": "Remote", "country_code": "US"},
        {"name": "Remote", "region": "Ontario"},  # matching names do not make these places equal
    ]
    job = make_job(site="x", id="1", url="u", locations=locations)
    assert job["locations"] == [
        {
            "name": "Berlin, DE",
            "city": "Berlin",
            "country_code": "DE",
            "latitude": 52.5,
        },
        {"name": "Boston"},
        {"name": "Hanoi", "country_code": "VN"},
        {"name": "Leeds", "country_code": "GB"},
        {"name": "Nowhere"},
        {"name": "Juba"},
        {"name": "Remote", "country_code": "US"},
        {"name": "Remote", "region": "Ontario"},
    ]
    # A cache row passes through make_job again, so a record must read back as it was written.
    assert make_job(**job) == job
    # A cache row of another shape must fail here, so the cache reads it as a miss.
    for malformed in ("Berlin", ["Berlin"], [{"name": "Berlin", "zip": "10115"}]):
        with pytest.raises(TypeError):
            make_job(site="x", id="1", url="u", locations=malformed)

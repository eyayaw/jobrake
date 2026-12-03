"""The site contract, and how ``scrape`` routes to a site and checks its options."""

import asyncio
import inspect
import logging
from typing import Annotated

import pytest
from fakes import StubFetcher, ok

from jobrake import check, cli, identify, scrape, sites
from jobrake.models import Stopped, make_job
from jobrake.sites import SITES
from jobrake.sites.postings import RateLimited, fill_details, readable_url
from jobrake.utils import SITE_NAMES, checked, site_options


def test_every_site_has_the_name_its_messages_use():
    # A site missing here would show its key, such as "academictransfer", in its errors.
    assert SITE_NAMES.keys() == SITES.keys()


@pytest.mark.parametrize("site", SITES)
def test_a_site_meets_the_site_contract(site):
    module = SITES[site]
    assert (module.__doc__ or "").splitlines()[0]  # the CLI help
    assert "search" in module.__all__
    assert set(module.__all__) <= set(cli.COMMANDS)  # the functions the CLI knows how to run
    if "postings" in module.__all__:
        assert callable(getattr(module, "card", None))  # postings' link reader, for identify
    for name in module.__all__:
        function = getattr(module, name)
        assert inspect.getdoc(function), name  # its command's CLI help
        assert inspect.iscoroutinefunction(function), name
        options = site_options(function)
        positional = [option for option, spec in options.items() if spec.positional]
        assert len(positional) == (name != "search"), name
        # Every exported function checks its arguments before any request, and takes its fetcher by
        # name as well as by position.
        fetcher = StubFetcher({})
        text = {option: ["x"] if name == "postings" else "x" for option in positional}
        with pytest.raises(TypeError, match=f"^{site}: "):
            asyncio.run(function(fetcher=fetcher, **text, bogus=1))
        assert fetcher.requests == []
    # A name two sites share keeps one type, apart from accepting None.
    kinds = {name: option.kind for name, option in site_options(module.search).items()}
    for other in SITES.values():
        for name, option in site_options(other.search).items():
            assert kinds.get(name, option.kind) == option.kind, name


async def unannotated(fetcher, *, query: str): ...


async def floating(fetcher, *, ratio: Annotated[float, "a ratio"]): ...


async def flag_on(fetcher, *, strict: Annotated[bool, "strict parsing"] = True): ...


async def either(fetcher, *, key: Annotated[str | int | None, "a key"] = None): ...


@pytest.mark.parametrize(
    ("function", "match"),
    [
        (unannotated, "annotate query as Annotated"),
        (floating, "ratio is <class 'float'>. Use str, int, bool, or list"),
        (flag_on, "the boolean option strict must default to False"),
        (either, r"key is str \| int \| None. Use str, int, bool, or list"),
    ],
)
def test_a_site_function_the_cli_cannot_build_fails_when_decorated(function, match):
    with pytest.raises(TypeError, match=f"test_scrape.{function.__name__}: {match}"):
        checked(function)


@pytest.mark.parametrize(
    ("site", "kwargs", "error", "match"),
    [
        ("glassdoor", {}, ValueError, "glassdoor"),
        ("indeed", {}, TypeError, r"indeed: missing .* 'country'. Its options are query, country"),
        ("linkedin", {"location": "Seattle", "country": "us"}, TypeError, "argument 'country'"),
        ("indeed", {"country": 5}, TypeError, "country must be a string, got 5"),
        ("indeed", {"country": "us", "remote": "false"}, TypeError, "remote must be a boolean"),
        ("linkedin", {"location": 5}, TypeError, "location must be a string or None"),
        ("linkedin", {"location": "Seattle", "results": True}, TypeError, "results must be an"),
        ("linkedin", {"location": "Seattle", "results": 2.5}, TypeError, "results must be an"),
        ("linkedin", {"location": "Seattle", "company_ids": "1173"}, TypeError, "list of strings"),
        ("linkedin", {"location": "Seattle", "company_ids": [1173]}, TypeError, "list of strings"),
        ("linkedin", {"location": "Seattle", "results": 0}, ValueError, r"results \(0\) must be"),
        ("indeed", {"country": "us", "radius": -1}, ValueError, "radius"),
        ("indeed", {"country": "us", "max_age_hours": 0}, ValueError, "max_age_hours"),
        (
            "indeed",
            {"country": " "},
            ValueError,
            "country is blank. Pass the ISO 3166-1 code",
        ),
        # The site validators raise the rows below, except the blank list entry, which
        # @checked rejects on every site.
        ("indeed", {"country": "atlantis"}, ValueError, "not an ISO 3166-1 code"),
        ("indeed", {"country": "si"}, ValueError, "Indeed has no edition"),
        ("adzuna", {"country": "jp"}, ValueError, "Adzuna has no edition"),
        (
            "indeed",
            {"country": "us", "company_ids": [" "]},
            ValueError,
            "company_ids contains a blank entry",
        ),
        ("indeed", {"country": "us", "company_ids": ["a", "b"]}, ValueError, "one employer key"),
        ("linkedin", {}, ValueError, "location is required"),
        ("linkedin", {"location": "   "}, ValueError, "location is required"),
        ("linkedin", {"geoid": ""}, ValueError, "must use digits"),
        ("linkedin", {"location": "Seattle", "company_ids": ["Acme"]}, ValueError, "company ID"),
        ("linkedin", {"location": "Seattle", "company_ids": ["１２３"]}, ValueError, "company ID"),  # noqa: RUF001  fullwidth digits are the input under test
        ("workday", {"board": "https://example.com/jobs"}, ValueError, "not a Workday career site"),
        (
            "workday",
            {"board": "https://[/x"},
            ValueError,
            "not a Workday career site",
        ),  # urlsplit refuses
        (
            "cornerstone",
            {"board": "https://example.com/jobs"},
            ValueError,
            "not a Cornerstone career site",
        ),
        (
            "cornerstone",
            {"board": "https://[/x"},
            ValueError,
            "not a Cornerstone career site",
        ),  # urlsplit refuses
        (
            "avature",
            {"board": "https://talent.ecb.europa.eu/careers"},
            ValueError,
            "not an Avature portal URL",
        ),  # the employer's own domain
        (
            "avature",
            {"board": "https://bloomberg.avature.net"},
            ValueError,
            "not an Avature portal",
        ),
        (
            "avature",
            {"board": "https://bloomberg.avature.net/careers/../jobs"},
            ValueError,
            "not an Avature portal URL",
        ),  # a client would ask for /jobs
        ("avature", {"board": "https://[/x"}, ValueError, "not an Avature portal URL"),
        ("successfactors", {"board": "careers.ey.com"}, ValueError, "not a career site URL"),
        ("successfactors", {"board": "https://careers"}, ValueError, "not a career site URL"),
        (
            "successfactors",
            {"board": "https://careers.ey.com:8443"},
            ValueError,
            "not a career site URL",
        ),  # the requests would go to port 443
        ("successfactors", {"board": "https://[/x"}, ValueError, "not a career site URL"),
        # The one site that takes any host name refuses an IP address, in any of its number forms.
        ("successfactors", {"board": "https://127.0.0.1"}, ValueError, "not a career site URL"),
        ("successfactors", {"board": "https://0x7f.0x1"}, ValueError, "not a career site URL"),
        ("icims", {"board": "https://example.com/jobs"}, ValueError, "not an iCIMS portal URL"),
        ("icims", {"board": "careers-usu.icims.com"}, ValueError, "not an iCIMS portal URL"),
        (
            "icims",
            {"board": "https://[/x"},
            ValueError,
            "not an iCIMS portal URL",
        ),  # urlsplit refuses
        (
            "academictransfer",
            {"vacancy_type": "phd"},
            ValueError,
            "unknown AcademicTransfer vacancy type 'phd'. "
            "Use one of scientific, non_scientific, all",
        ),
        (
            "aea",
            {"jel": ["Labor"]},
            ValueError,
            "unknown AEA JOE JEL field 'Labor'. Use one of 00, A, B",
        ),
        ("inomics", {"category": ["Dean"]}, ValueError, "unknown INOMICS category 'Dean'"),
        ("inomics", {"jel": ["Y"]}, ValueError, "unknown INOMICS JEL field 'Y'. Use one of A, B"),
        # The slug INOMICS's search takes for a JEL field is not a value --jel accepts.
        ("inomics", {"jel": ["laweconomics"]}, ValueError, "unknown INOMICS JEL field"),
        ("inomics", {"country": "zz"}, ValueError, "not an ISO 3166-1 code"),
        # A blank optional country would search every country, or none.
        ("inomics", {"country": " "}, ValueError, "not an ISO 3166-1 code"),
        # Unicode upper-cases ß to SS, South Sudan's code.
        ("inomics", {"country": "ß"}, ValueError, "not an ISO 3166-1 code"),
    ],
)
def test_check_and_scrape_reject_bad_options_before_any_request(site, kwargs, error, match):
    with pytest.raises(error, match=match):
        check(site, query="x", **kwargs)
    fetcher = StubFetcher({})
    with pytest.raises(error, match=match):
        asyncio.run(scrape(site, query="x", fetcher=fetcher, **kwargs))
    assert fetcher.requests == []


@pytest.mark.parametrize(
    ("link", "named"),
    [
        (
            "https://nl.linkedin.com/jobs/view/economist-at-acme-4449382178?trk=x",
            ("linkedin", "4449382178"),
        ),
        ("https://www.linkedin.com/comm/jobs/view/4449382178?trk=eml", ("linkedin", "4449382178")),
        (
            "https://www.linkedin.com/jobs/search/?currentJobId=4449382178",
            ("linkedin", "4449382178"),
        ),
        (
            "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4449382178",
            ("linkedin", "4449382178"),
        ),
        (
            "https://nl.indeed.com/viewjob?jk=1a2b3c4d5e6f7a8b&from=serp",
            ("indeed", "1a2b3c4d5e6f7a8b"),
        ),
        (
            "https://www.indeed.com/jobs?q=economist&vjk=1a2b3c4d5e6f7a8b",
            ("indeed", "1a2b3c4d5e6f7a8b"),
        ),
        # HTTPS's own port names the same address.
        ("https://www.indeed.com:443/viewjob?jk=1a2b3c4d5e6f7a8b", ("indeed", "1a2b3c4d5e6f7a8b")),
        (
            "https://NVIDIA.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite"
            "/job/US-CA-Santa-Clara/Networking-Architect_JR1996377/?source=email",
            ("workday", "nvidia:JR1996377"),
        ),
        (
            "https://jobs.smartrecruiters.com/BoschGroup/744000158197889-product-expert?trk=x",
            ("smartrecruiters", "744000158197889"),
        ),
        (
            "https://jobs.smartrecruiters.com/Bosch Group/744000158197889",
            ("smartrecruiters", "744000158197889"),
        ),
        (
            "https://www.adzuna.co.uk/jobs/land/ad/5575618204?utm_medium=mobile-app",
            ("adzuna", "5575618204"),
        ),
        (
            "https://www.adzuna.de/details/5954501613",
            ("adzuna", "5954501613"),
        ),
        (
            "https://main-princeton.icims.com/jobs/23591/sr.-business-intelligence-analyst/job?in_iframe=1",
            ("icims", "main-princeton:23591"),
        ),
        (
            "https://mgl.avature.net/en_US/careers/JobDetail?jobId=25164&source=LinkedIn",
            ("avature", "mgl:25164"),
        ),
    ],
)
def test_identify_names_the_site_and_id_a_search_gives(link, named):
    assert identify(link) == named


@pytest.mark.parametrize(
    "link",
    [
        "",
        "not a url",
        "4449382178",  # a LinkedIn ID, but not a link
        # urlsplit refuses an unbalanced bracket, and a port that is not a number.
        "https://[/viewjob?jk=1a2b3c4d5e6f7a8b",
        "https://www.indeed.com:abc/viewjob?jk=1a2b3c4d5e6f7a8b",
        "https://boards.greenhouse.io/airbnb/jobs/7649441",
        "https://www.indeed.com/viewjob",
        # A posting link carries neither credentials nor a port.
        "https://acme@www.indeed.com/viewjob?jk=1a2b3c4d5e6f7a8b",
        "https://www.indeed.com:8443/viewjob?jk=1a2b3c4d5e6f7a8b",
        # A host name's labels are never empty and never start or end with a hyphen.
        "https://-.indeed.com/viewjob?jk=1a2b3c4d5e6f7a8b",
        "https://www..linkedin.com/jobs/view/4449382178",
        "https://example.com/jobs/view/4449382178",
        "https://inomics.com/scholarship/postdoctoral-scholarship-1555359",
        # A SuccessFactors posting is on the employer's own domain, where its address looks like
        # one on any other website.
        "https://careers.ey.com/ey/job/Berlin-Rechtsanwalt-Arbeitsrecht-EY-Law/1454761633/",
        # A posting ID holds digits 0-9, and \d also matches other scripts' digits.
        "https://www.stepstone.de/job/１４５６９０４２",  # noqa: RUF001  fullwidth digits are the input under test
        "https://jobs.smartrecruiters.com/BoschGroup/７４４０００１５８１９７８８９",  # noqa: RUF001  fullwidth digits are the input under test
    ],
)
def test_identify_gives_none_for_a_link_no_site_reads(link):
    assert identify(link) is None


@pytest.mark.parametrize(
    "site", [site for site, module in SITES.items() if hasattr(module, "card")]
)
def test_card_names_a_link_urlsplit_refuses_in_its_own_message(site):
    # urlsplit raises its own ValueError, "Invalid IPv6 URL", for an unbalanced bracket.
    with pytest.raises(ValueError, match=r"^'https://\[/job/1' is (not|neither) "):
        SITES[site].card("https://[/job/1")


def test_a_card_url_that_reads_back_as_another_posting_is_refused():
    # postings would key the posting under the ID card reads, not the card's own.
    def card(url):
        return make_job(site="acme", id="2", url=url)

    with pytest.raises(TypeError, match="does not read back as posting '1'"):
        readable_url(card, "1", "https://acme.test/1")


def test_a_filled_card_keeps_its_own_url():
    # A posting can name another address for itself, such as its page under a new title slug.
    card = make_job(site="acme", id="1", url="https://acme.test/1")

    async def read(fetcher, url):
        return {"url": "https://acme.test/renamed-1", "description": "Text"}

    [job] = asyncio.run(fill_details(StubFetcher({}), [card], read))
    assert (job["url"], job["description"]) == ("https://acme.test/1", "Text")


@pytest.mark.parametrize("workers", [1, 4])
def test_only_three_rate_limited_postings_in_a_row_end_the_reads(workers, caplog):
    # r is rate limited, s fails another way, and o is read. Any other outcome breaks a run.
    # This reader never waits, so with four workers the first reads every posting up to the stop,
    # and the other three start after it and must find nothing left to take.
    outcomes = "rrorsrrorrroo"
    cards = [
        make_job(site="acme", id=str(n), url=f"https://acme.test/{n}") for n in range(len(outcomes))
    ]
    read_urls = []

    async def read(fetcher, url):
        read_urls.append(url)
        outcome = outcomes[int(url.rsplit("/", 1)[-1])]
        if outcome == "r":
            raise RateLimited("rate limited")
        if outcome == "s":
            raise Stopped("unreadable")
        return {"description": "Text"}

    with (
        caplog.at_level(logging.INFO, logger="jobrake.sites.acme"),
        pytest.raises(Stopped, match="details for 11 of 13 postings") as stop,
    ):
        asyncio.run(fill_details(StubFetcher({}), cards, read, workers=workers))
    # The run of three ends at the eleventh posting, so no worker reads the last two.
    assert read_urls == [card["url"] for card in cards[:11]]
    progress = [record.progress for record in caplog.records if hasattr(record, "progress")]
    assert progress == [(n, 13) for n in range(12)]
    assert [n for n, job in enumerate(stop.value.partial) if "description" in job] == [2, 7]
    assert len(stop.value.failed) == 11


def test_an_error_raised_while_rate_limits_end_the_reads_is_not_hidden():
    cards = [make_job(site="acme", id=str(n), url=f"https://acme.test/{n}") for n in range(4)]

    async def read(fetcher, url):
        if url != cards[0]["url"]:
            raise RateLimited("rate limited")
        try:
            await asyncio.Future()  # in flight until the run of rate limits cancels it
        except asyncio.CancelledError:
            raise RuntimeError("fetcher failed") from None

    with pytest.raises(RuntimeError, match="fetcher failed"):
        asyncio.run(fill_details(StubFetcher({}), cards, read, workers=2))


@pytest.mark.parametrize(
    "site", [site for site, module in SITES.items() if "postings" in module.__all__]
)
def test_postings_check_refuses_a_reference_the_call_refuses(site):
    with pytest.raises(ValueError, match=r"^'not a url' is (not|neither) "):
        SITES[site].postings.check(references=["not a url"])


def test_check_and_scrape_accept_an_explicit_zero_radius():
    check("linkedin", query="x", location="Seattle", radius=0)
    fetcher = StubFetcher({"seeMoreJobPostings": ok("")})
    asyncio.run(scrape("linkedin", query="x", location="Seattle", radius=0, fetcher=fetcher))
    assert len(fetcher.requests) == 1
    assert "distance=0" in fetcher.requests[0]


def test_a_registered_site_needs_no_change_to_scrape(fake_site):
    jobs = asyncio.run(
        scrape("fakesite", query="x", board="acme", tags=["a"], results=2, fetcher=StubFetcher({}))
    )
    assert [job["site"] for job in jobs] == ["fakesite", "fakesite"]
    # Options the caller leaves out keep the site's own defaults.
    assert fake_site.calls == [
        {"query": "x", "board": "acme", "results": 2, "remote": False, "tags": ["a"]}
    ]
    with pytest.raises(TypeError, match=r"fakesite: .* argument 'location'"):
        asyncio.run(scrape("fakesite", query="x", location="Seattle"))
    with pytest.raises(TypeError, match="tags must be a list of strings or None"):
        asyncio.run(scrape("fakesite", query="x", tags="a"))
    assert len(fake_site.calls) == 1
    # An explicit None passes for an option that may be None.
    asyncio.run(scrape("fakesite", query="x", tags=None, fetcher=StubFetcher({})))
    assert fake_site.calls[-1]["tags"] is None


def test_scrape_closes_only_the_fetcher_it_created(fake_site, monkeypatch):
    given = StubFetcher({})
    asyncio.run(scrape("fakesite", query="x", fetcher=given))
    created = StubFetcher({})
    monkeypatch.setattr(sites, "HttpxFetcher", lambda: created)
    asyncio.run(scrape("fakesite", query="x"))
    assert (given.closed, created.closed) == (0, 1)


def test_scrape_closes_its_fetcher_after_a_search_failure(fake_site, monkeypatch):
    async def failing(fetcher, *, query: Annotated[str, "job title or keywords"]):
        raise RuntimeError("interrupted")

    created = StubFetcher({})
    monkeypatch.setattr(sites, "HttpxFetcher", lambda: created)
    monkeypatch.setattr(fake_site, "search", failing)
    with pytest.raises(RuntimeError):
        asyncio.run(scrape("fakesite", query="x"))
    assert created.closed == 1


def test_checked_type_error_lists_only_actual_options():
    with pytest.raises(TypeError) as missing_positional:
        sites.SITES["linkedin"].postings.check()
    assert "It takes no options" not in str(missing_positional.value)

    with pytest.raises(TypeError, match=r"It takes no options"):
        sites.SITES["econjobmarket"].search.check(bogus=1)

    with pytest.raises(TypeError, match=r"Its options are country"):
        sites.SITES["indeed"].places.check()

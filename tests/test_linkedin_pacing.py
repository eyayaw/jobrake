"""LinkedIn fabric pacing, discovery, redirect, and retry tests."""

import asyncio
import heapq
import itertools

import httpx
import pytest
from fakes import StubFetcher, ok, rate_limited

from jobrake import Stopped
from jobrake.fetchkit import FetchResult, HttpxFetcher
from jobrake.sites import linkedin
from jobrake.sites.linkedin import client

TURN = client.WINDOW / client.REQUESTS  # the spacing between unpinned requests

# A test about the waits themselves asks for ``clock``, which replaces this fixture's clock.
pytestmark = pytest.mark.usefixtures("unlimited")


class VirtualClock:
    """
    Time that passes only as the test moves it.

    ``now`` is what the pacer reads as the time. A sleep parks its caller, and ``elapse`` wakes
    the sleepers in the order of their wake times, moving ``now`` to each.
    """

    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []  # the seconds each sleep asked for
        self._callers: list[asyncio.Task[object]] = []
        self._sleepers: list[tuple[float, int, asyncio.Future[None]]] = []
        self._order = itertools.count()  # keeps sleepers with one wake time in arrival order
        self._yield = asyncio.sleep  # the real one, taken before the fixture replaces it

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        waiter = asyncio.get_running_loop().create_future()
        heapq.heappush(self._sleepers, (self.now + seconds, next(self._order), waiter))
        await waiter

    async def start(self, *callers):
        """Start each caller as a task and let it run until it sleeps or finishes."""
        tasks = [asyncio.ensure_future(caller) for caller in callers]
        self._callers += tasks
        await self._yield(0)
        return tasks

    async def elapse(self):
        """Let time pass until every caller has finished, waking each sleeper at its wake time."""
        while not all(caller.done() for caller in self._callers):
            await self._yield(0)
            if not self._sleepers:
                continue
            wake, _, waiter = heapq.heappop(self._sleepers)
            if not waiter.cancelled():  # a canceled caller left its sleep behind
                self.now = max(self.now, wake)
                waiter.set_result(None)

    def run(self, *callers, return_exceptions=False):
        """Run the callers together to the end and return their results, as ``gather`` does."""

        async def drive():
            tasks = await self.start(*callers)
            await self.elapse()
            return await asyncio.gather(*tasks, return_exceptions=return_exceptions)

        return asyncio.run(drive())


@pytest.fixture
def clock(monkeypatch, unlimited):
    """Put the pacer on virtual time. A 429 is still retried at once, as under ``unlimited``."""
    virtual = VirtualClock()
    monkeypatch.setattr(client, "monotonic", lambda: virtual.now)
    # client.py calls asyncio.sleep through the module, so there is no LinkedIn-local name to
    # patch. This replaces asyncio.sleep for the whole process until the test ends.
    monkeypatch.setattr(asyncio, "sleep", virtual.sleep)
    return virtual


def paced(fetcher, name="x"):
    """Send one paced request through the company lookup, which reads ``[]`` as no match."""
    return linkedin.companies(fetcher, name)


def know(*fabrics):
    client.POOL.known = {name: f'"{name}"' for name in fabrics}


def cookies(fetcher):
    return [headers["cookie"] for headers in fetcher.headers]


class Routing(StubFetcher):
    """
    Answer a pinned request from its fabric and an unpinned one from the next in ``fabrics``.

    A fabric in ``refusing`` answers with a 429.
    """

    def __init__(self, fabrics=(), refusing=()):
        super().__init__({})
        self.fabrics = list(fabrics)
        self.refusing = refusing

    async def fetch(self, url, *, headers=None, json=None, follow_redirects=True):
        self.requests.append(url)
        self.headers.append(headers or {})
        cookie = self.headers[-1]["cookie"]
        fabric = cookie[6:-1] if cookie != "lidc=" else self.fabrics.pop(0)
        answer = rate_limited() if fabric in self.refusing else ok("[]")
        learned = {
            "x-li-fabric": fabric,
            "set-cookie": f'bcookie="x"; Path=/, lidc="{fabric}"; Path=/',
        }
        return FetchResult(url, answer.status, answer.text, learned)


SHIPPED_DELAY = client.RETRY_DELAY  # read before ``unlimited`` sets it to 0


def test_the_budget_is_the_measured_one():
    # The tests below derive their waits from these, so a retuning has to show up here.
    budget = (client.WINDOW, client.REQUESTS, client.RETRIES, len(client.FABRICS))
    assert budget == (11.6, 5, 5, 3)
    assert SHIPPED_DELAY == client.WINDOW


def test_a_new_process_pins_each_request_to_a_measured_fabric_in_turn():
    fetcher = StubFetcher({"linkedin.com": ok("[]")})
    for _ in range(3):
        asyncio.run(paced(fetcher))
    assert cookies(fetcher) == [f"lidc={cookie}" for cookie in client.FABRICS.values()]


def test_requests_go_unpinned_until_three_fabrics_are_known():
    client.POOL.known = {}
    fetcher = Routing(["prod-a", "prod-b", "prod-a", "prod-c"])
    for _ in range(8):
        assert asyncio.run(paced(fetcher)) == []

    assert cookies(fetcher)[:4] == ["lidc="] * 4
    # Then each fabric in turn, least recently used first: prod-a answered the third request,
    # after prod-b.
    assert cookies(fetcher)[4:] == [
        'lidc="prod-b"',
        'lidc="prod-a"',
        'lidc="prod-c"',
        'lidc="prod-b"',
    ]


def test_redirect_hops_keep_their_pin_and_share_the_request_budget(clock):
    burst = client.REQUESTS * len(client.FABRICS)  # the hops one window allows
    sends = []

    def respond(request):
        sends.append((clock.now, request.headers.get("cookie")))
        if len(sends) == burst + 1:
            return httpx.Response(200, text="[]")
        return httpx.Response(302, headers={"location": f"/hop/{len(sends)}"})

    async def lookup():
        async with HttpxFetcher(
            headers={"cookie": "session=private"}, transport=httpx.MockTransport(respond)
        ) as fetcher:
            return await paced(fetcher)

    assert clock.run(lookup()) == [[]]
    pins = [f"lidc={cookie}" for cookie in client.FABRICS.values()]
    assert [stamp for stamp, _ in sends] == [0.0] * burst + [client.WINDOW]
    assert sorted(cookie for _, cookie in sends[:burst]) == sorted(pins * client.REQUESTS)
    assert sends[-1][1] in pins
    assert clock.sleeps == [client.WINDOW]


def test_redirects_resolve_locations_learn_cookies_and_retry_only_the_current_hop():
    sends = []
    responses = iter(
        [
            httpx.Response(
                301,
                headers={
                    "location": "/one",
                    "x-li-fabric": "prod-lor1",
                    "set-cookie": 'lidc="b=Olearned"',
                },
            ),
            httpx.Response(302, headers={"location": "//nl.linkedin.com/two"}),
            httpx.Response(303, headers={"location": "https://de.linkedin.com/three"}),
            httpx.Response(307, headers={"location": "../four"}),
            httpx.Response(308, headers={"location": "/five"}),
            httpx.Response(429),
            httpx.Response(200, text="[]"),
        ]
    )

    def respond(request):
        sends.append((str(request.url), request.headers["cookie"]))
        return next(responses)

    async def run():
        async with HttpxFetcher(transport=httpx.MockTransport(respond)) as fetcher:
            return await paced(fetcher)

    assert asyncio.run(run()) == []
    assert sends == [
        (
            "https://www.linkedin.com/jobs-guest/api/typeaheadHits?query=x&typeaheadType=COMPANY",
            'lidc="b=OGST02"',
        ),
        ("https://www.linkedin.com/one", 'lidc="b=TGST02"'),
        ("https://nl.linkedin.com/two", 'lidc="b=VGST02"'),
        ("https://de.linkedin.com/three", 'lidc="b=Olearned"'),
        ("https://de.linkedin.com/four", 'lidc="b=TGST02"'),
        ("https://de.linkedin.com/five", 'lidc="b=VGST02"'),
        ("https://de.linkedin.com/five", 'lidc="b=Olearned"'),
    ]


@pytest.mark.parametrize("finishes", [True, False])
def test_redirect_limit_allows_twenty_hops_and_stops_a_loop(finishes):
    requests = []

    def respond(request):
        requests.append(str(request.url))
        if finishes and len(requests) == 21:
            return httpx.Response(200, text="[]")
        return httpx.Response(302, headers={"location": "/loop"})

    async def run():
        async with HttpxFetcher(transport=httpx.MockTransport(respond)) as fetcher:
            return await paced(fetcher)

    if finishes:
        assert asyncio.run(run()) == []
    else:
        with pytest.raises(Stopped, match="exceeded 20 redirects") as stop:
            asyncio.run(run())
        assert stop.value.partial == []
    assert len(requests) == 21


@pytest.mark.parametrize(
    "location",
    [
        "http://www.linkedin.com/page",
        "https://linkedin.com.evil.test/page",
        "https://evillinkedin.com/page",
        "https://www.linkedin.com:8443/page",
        "https://user:secret@www.linkedin.com/page",
        "https://[bad",
    ],
)
def test_an_invalid_redirect_fails_before_another_request(location):
    redirect = FetchResult("https://www.linkedin.com/start", 302, headers={"location": location})
    fetcher = StubFetcher({"linkedin.com": redirect})
    with pytest.raises(Stopped, match="invalid LinkedIn redirect") as stop:
        asyncio.run(paced(fetcher))
    assert stop.value.partial == []
    assert len(fetcher.requests) == 1


def test_an_answer_moves_an_unpinned_requests_charge_to_its_fabric(clock):
    client.POOL.known = {}
    assert clock.run(paced(Routing(["prod-a"]))) == [[]]
    assert client.POOL.history == {None: [], "prod-a": [0.0]}


def test_pacing_charges_unanswered_and_rerouted_requests_to_possible_fabrics(clock):
    spare = client.REQUESTS - 1  # what a window has left beside one unanswered request
    know("prod-a", "prod-b")
    pool = client.POOL
    assert pool.pick(set()) == (None, 0.0)  # unanswered, so it may have landed on either
    pool.unpinned = client.DISCOVERY
    clock.now = later = TURN + 0.1  # just past discovery's spacing
    picks = sorted(pool.pick(set()) for _ in range(2 * spare))
    assert picks == [("prod-a", 0.0)] * spare + [("prod-b", 0.0)] * spare
    until_the_first_leaves = client.WINDOW - later
    assert pool.pick(set()) == ("prod-a", until_the_first_leaves)

    answer = FetchResult(url="stub", status=200, headers={"x-li-fabric": "prod-a"})
    pool.learn(None, answer, 0.0)
    assert pool.pick(set()) == ("prod-b", 0.0)  # its reserved slot is free again
    assert pool.pick(set()) == ("prod-a", until_the_first_leaves)

    pool.learn("prod-b", answer, later)
    pool.unpinned = client.DISCOVERY
    clock.now = client.WINDOW
    # The reroute filled prod-a's window.
    assert pool.pick(set()) == ("prod-a", pytest.approx(later))


def test_pacing_drops_a_pin_whose_request_lands_elsewhere(monkeypatch):
    monkeypatch.setattr(client, "DISCOVERY", 1)
    know("prod-a", "prod-b", "prod-c")
    client.POOL.unpinned = 1  # discovery is spent

    class Rerouting(Routing):
        async def fetch(self, url, *, headers=None, json=None, follow_redirects=True):
            result = await super().fetch(
                url, headers=headers, json=json, follow_redirects=follow_redirects
            )
            if (headers or {})["cookie"] == 'lidc="prod-b"':
                result.headers = {"x-li-fabric": "prod-a"}
            return result

    fetcher = Rerouting(["prod-d"])
    for _ in range(5):
        asyncio.run(paced(fetcher))
    # prod-b took the second turn and never another. Its drop restarted discovery,
    # which found prod-d; the rest go on least recently used first.
    assert sorted(client.POOL.known) == ["prod-a", "prod-c", "prod-d"]
    assert cookies(fetcher) == [
        'lidc="prod-a"',
        'lidc="prod-b"',
        "lidc=",
        'lidc="prod-c"',
        'lidc="prod-a"',
    ]


def test_a_concurrent_request_waits_for_the_next_turn(monkeypatch, clock):
    monkeypatch.setattr(client, "DISCOVERY", 1)
    know("prod-a", "prod-b")
    fetcher = Routing(["prod-c"])
    assert clock.run(paced(fetcher), paced(fetcher)) == [[], []]
    # The first caller's unpinned request takes the turn and finds prod-c. It may land on any
    # fabric, so the second waits for discovery's spacing, then chooses among three.
    assert cookies(fetcher) == ["lidc=", 'lidc="prod-a"']
    assert clock.sleeps == [TURN]


class OneFabric(StubFetcher):
    """Answer every request as prod-a and note when it was sent."""

    def __init__(self, clock):
        super().__init__({})
        self.clock = clock
        self.sends: list[float] = []

    async def fetch(self, url, *, headers=None, json=None, follow_redirects=True):
        self.sends.append(self.clock.now)
        return FetchResult(url, 200, "[]", {"x-li-fabric": "prod-a"})


@pytest.fixture
def nearly_full(monkeypatch, clock):
    """Return a fetcher for prod-a, the one fabric known, one request short of a full window."""
    monkeypatch.setattr(client, "DISCOVERY", 0)  # no unpinned requests to find more fabrics
    know("prod-a")
    client.POOL.history = {"prod-a": [0.0] * (client.REQUESTS - 1)}
    return OneFabric(clock)


def test_waiters_on_a_fabric_stay_paced_after_an_event_loop_stall(clock, nearly_full):
    async def stall():
        # One request fills the window, six wait.
        requests = await clock.start(*(paced(nearly_full) for _ in range(7)))
        clock.now = 10 * client.WINDOW  # every wait ran out while the loop was blocked
        await clock.elapse()
        await asyncio.gather(*requests)

    asyncio.run(stall())
    sends = nearly_full.sends
    assert len(sends) == 7
    paired = zip(sends, sends[client.REQUESTS :], strict=False)
    assert all(later >= earlier + client.WINDOW for earlier, later in paired)


def test_waiters_take_a_new_turn_when_discovery_starts(monkeypatch, clock, nearly_full):
    async def discover():
        # One request sends at once, three wait for the window.
        requests = await clock.start(*(paced(nearly_full) for _ in range(4)))
        # With one fabric known and requests to spare, discovery starts.
        monkeypatch.setattr(client, "DISCOVERY", 12)
        await clock.elapse()
        await asyncio.gather(*requests)

    asyncio.run(discover())
    # The three wake together and leave a turn apart.
    assert nearly_full.sends == pytest.approx(
        [0.0, client.WINDOW, client.WINDOW + TURN, client.WINDOW + 2 * TURN]
    )


def test_a_canceled_wait_leaves_the_fabric_free(clock, nearly_full):
    async def cancel():
        # One request sends at once, a full window of them waits.
        requests = await clock.start(*(paced(nearly_full) for _ in range(1 + client.REQUESTS)))
        for request in requests:
            request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)
        await clock.start(paced(nearly_full))
        await clock.elapse()
        return [request.cancelled() for request in requests]

    assert asyncio.run(cancel()) == [False] + [True] * client.REQUESTS
    # The canceled waiters spent no capacity, so a later request goes out with the next window.
    assert nearly_full.sends == [0.0, client.WINDOW]


def test_an_unpinned_request_waits_until_every_fabric_is_paced(clock):
    # A reroute left one fabric known, so discovery runs. prod-b took a full window 0.5 s ago,
    # and the unpinned request might land there.
    filled, clock.now = 1.0, 1.5
    wait = filled + client.WINDOW - clock.now
    know("prod-a")
    client.POOL.sent = {"prod-a": 0.0, "prod-b": filled}
    client.POOL.history = {"prod-b": [filled] * client.REQUESTS}
    fetcher = StubFetcher({"linkedin.com": ok("[]")})
    assert clock.run(paced(fetcher)) == [[]]
    assert cookies(fetcher) == ["lidc="]
    assert clock.sleeps == [wait]


def test_a_retry_skips_the_fabric_that_refused_an_unpinned_attempt():
    # Two fabrics are known, so discovery runs. The unpinned attempt lands on prod-b, which
    # refuses it. That finds no new fabric, so discovery goes on.
    know("prod-a", "prod-b")
    fetcher = Routing(["prod-b"], refusing={"prod-b"})
    assert asyncio.run(paced(fetcher)) == []
    assert cookies(fetcher) == ["lidc=", 'lidc="prod-a"']


def test_a_retry_waits_for_an_untried_fabric_over_the_one_that_refused_it(monkeypatch, clock):
    monkeypatch.setattr(client, "DISCOVERY", 0)
    know("prod-a", "prod-b")
    client.POOL.history = {"prod-b": [0.0] * client.REQUESTS}  # a full window
    fetcher = Routing(refusing={"prod-a"})
    assert clock.run(paced(fetcher)) == [[]]
    assert cookies(fetcher) == ['lidc="prod-a"', 'lidc="prod-b"']
    assert clock.sleeps == [client.WINDOW]


RETRY_DELAY = 7.0  # unlike any wait the pacing computes


@pytest.mark.parametrize(
    ("known", "refusing", "pins", "retry_waits"),
    [
        pytest.param(
            ["prod-a", "prod-b"], {"prod-a"}, ["prod-a", "prod-b"], 0, id="another fabric answers"
        ),
        # A retry that returns to a fabric waits for its window first.
        pytest.param(
            ["prod-a", "prod-b"],
            {"prod-a", "prod-b"},
            ["prod-a", "prod-b"] * 3,
            client.RETRIES - 1,  # the first retry had prod-b left to try
            id="both fabrics refuse",
        ),
        pytest.param(
            ["prod-a"],
            {"prod-a"},
            ["prod-a"] * (1 + client.RETRIES),
            client.RETRIES,
            id="only known fabric refuses",
        ),
    ],
)
def test_a_retry_waits_only_once_every_known_fabric_refused(
    monkeypatch, clock, known, refusing, pins, retry_waits
):
    monkeypatch.setattr(client, "DISCOVERY", 0)  # discovery stops once a fabric is known
    monkeypatch.setattr(client, "RETRY_DELAY", RETRY_DELAY)
    know(*known)
    fetcher = Routing(refusing=refusing)
    (outcome,) = clock.run(paced(fetcher), return_exceptions=True)
    assert isinstance(outcome, Stopped) if retry_waits else outcome == []
    assert cookies(fetcher) == [f'lidc="{fabric}"' for fabric in pins]
    assert clock.sleeps == [RETRY_DELAY] * retry_waits


def test_retries_go_out_unpinned_without_the_retry_delay_while_no_fabric_is_known(
    monkeypatch, clock
):
    monkeypatch.setattr(client, "RETRY_DELAY", RETRY_DELAY)
    client.POOL.known = {}
    fetcher = StubFetcher({"linkedin.com": rate_limited()})  # no answer names a fabric
    (outcome,) = clock.run(paced(fetcher), return_exceptions=True)
    assert isinstance(outcome, Stopped)
    assert cookies(fetcher) == ["lidc="] * (1 + client.RETRIES)
    assert RETRY_DELAY not in clock.sleeps


def test_concurrent_retries_try_each_fabric_once_and_keep_each_fabric_paced(monkeypatch, clock):
    # Three callers share the pacer. Every fabric refuses the target request, and the other two
    # callers fill what is left of each fabric's window.
    monkeypatch.setattr(client, "DISCOVERY", 0)
    fabrics = ("prod-a", "prod-b", "prod-c")
    know(*fabrics)
    sends: dict[str, list[float]] = {}  # send times per fabric
    target: list[str] = []  # the fabrics the target request went to

    class Refusing(StubFetcher):
        async def fetch(self, url, *, headers=None, json=None, follow_redirects=True):
            self.requests.append(url)
            fabric = (headers or {})["cookie"][6:-1]
            sends.setdefault(fabric, []).append(clock.now)
            if "query=target" in url:
                target.append(fabric)
            result = rate_limited() if "query=target" in url else ok("[]")
            result.headers = {"x-li-fabric": fabric}
            return result

    fetcher = Refusing({})

    async def caller(name):
        for i in range(6):
            await paced(fetcher, f"{name}{i}")

    refused, b_result, c_result = clock.run(
        paced(fetcher, "target"), caller("b"), caller("c"), return_exceptions=True
    )
    assert isinstance(refused, Stopped)
    assert (b_result, c_result) == (None, None)
    for name in "bc":
        queries = [url for url in fetcher.requests if f"query={name}" in url]
        assert len(queries) == len(set(queries)) == 6
    assert len(target) == 1 + client.RETRIES
    assert sorted(target[:3]) == list(fabrics)  # all three before any again
    for fabric, times in sends.items():
        paired = zip(times, times[client.REQUESTS :], strict=False)
        assert all(later >= earlier + client.WINDOW for earlier, later in paired), fabric


def test_concurrent_postings_calls_run_their_own_workers_on_one_shared_budget(clock):
    workers = 2 * len(client.FABRICS)  # two for each fabric, in every call
    budget = client.REQUESTS * len(client.FABRICS)  # the sends one window allows
    references = [
        [f"https://nl.linkedin.com/jobs/view/role-{n}" for n in range(first, first + 8)]
        for first in (111, 211)
    ]
    sends: list[float] = []
    all_reading, release = asyncio.Event(), asyncio.Event()

    class Holding(StubFetcher):
        reading = 0  # page reads in flight

        async def fetch(self, url, *, headers=None, json=None, follow_redirects=True):
            sends.append(clock.now)
            self.reading += 1
            if all(fetcher.reading == workers for fetcher in fetchers):
                all_reading.set()
            await release.wait()
            self.reading -= 1
            return await super().fetch(
                url, headers=headers, json=json, follow_redirects=follow_redirects
            )

    # A fetcher for each call, so the budget they share is the process's and no fetcher's own.
    page = '<div class="show-more-less-html__markup">A role</div>'
    fetchers = [Holding({"linkedin.com": ok(page)}) for _ in references]

    async def overlap():
        calls = await clock.start(*map(linkedin.postings, fetchers, references))
        # Calls that shared one pool of workers would never have this many reads in flight.
        await all_reading.wait()
        held = [fetcher.reading for fetcher in fetchers]
        release.set()
        await clock.elapse()
        return held, await asyncio.gather(*calls)

    # The real-time limit turns a wait that can never end into a failure.
    held, found = asyncio.run(asyncio.wait_for(overlap(), timeout=5))
    assert held == [workers, workers]
    assert [list(got) for got in found] == references
    assert all(job["description"] == "A role" for got in found for job in got.values())
    # Both calls draw on one budget: neither alone would fill a window with its eight reads.
    assert sends == [0.0] * budget + [client.WINDOW]
    assert clock.sleeps == [client.WINDOW]

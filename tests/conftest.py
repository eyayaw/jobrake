"""Shared pytest fixtures for test isolation, LinkedIn pacing, and a fake site."""

import itertools
from types import SimpleNamespace

import fakesite
import pytest

from jobrake import cache, fetchkit, sites
from jobrake.sites.linkedin import client


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    """Point the shared cache at a per-test database."""
    # A developer's own cache settings must not reach the suite.
    for name in ("JOBRAKE_CACHE_PATH", "JOBRAKE_CACHE_TTL"):
        monkeypatch.delenv(name, raising=False)
    isolated = cache.Cache(tmp_path / "jobrake.sqlite3")
    monkeypatch.setattr(cache, "CACHE", isolated)
    yield isolated
    isolated.close()


@pytest.fixture
def clear_cache(isolated_cache):
    """Return a function that empties the shared cache, so the next read of a posting fetches it."""

    def clear():
        isolated_cache.close()
        isolated_cache.path.unlink(missing_ok=True)

    return clear


@pytest.fixture(autouse=True)
def fresh_fabrics(monkeypatch):
    """Start every test with a new fabric pool, as a new process does."""
    monkeypatch.setattr(client, "POOL", client.Fabrics())


@pytest.fixture
def unlimited(monkeypatch):
    """Expire every fabric's window, so no request waits, and retry a 429 at once."""
    monkeypatch.setattr(client, "monotonic", itertools.count(0.0, client.WINDOW).__next__)
    monkeypatch.setattr(client, "RETRY_DELAY", 0)


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    """Record the seconds a ``RetryingFetcher`` would wait, without waiting."""
    seconds: list[float] = []

    async def sleep(wait: float) -> None:
        seconds.append(wait)

    monkeypatch.setattr(fetchkit, "asyncio", SimpleNamespace(sleep=sleep))
    return seconds


@pytest.fixture(autouse=True)
def reliefweb_appname(monkeypatch):
    """Give every ReliefWeb search the appname it needs, in place of a developer's own."""
    monkeypatch.setenv("JOBRAKE_RELIEFWEB_APPNAME", "jobrake-tests")


@pytest.fixture
def fake_site(monkeypatch):
    """Register tests/fakesite.py and clear its recorded calls."""
    monkeypatch.setitem(sites.SITES, "fakesite", fakesite)
    monkeypatch.setattr(fakesite, "calls", [])
    return fakesite

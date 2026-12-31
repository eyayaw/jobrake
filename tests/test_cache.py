"""Cache tests for stored records, expiry, rows that no longer fit, and corrupt data."""

import contextlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest

from jobrake import cache as cache_module
from jobrake.cache import TTL, Cache
from jobrake.models import make_job

JOB = make_job(
    site="linkedin", id="111", url="https://nl.linkedin.com/jobs/view/111", experience_months=25
)


@pytest.fixture
def make_cache(tmp_path):
    caches = []

    def make():
        cache = Cache(tmp_path / "jobrake.sqlite3")
        caches.append(cache)
        return cache

    yield make
    for cache in caches:
        cache.close()


def run_sql(cache, sql, params=()):
    with contextlib.closing(sqlite3.connect(cache.path)) as conn, conn:
        return conn.execute(sql, params).fetchall()


def test_a_record_comes_back_under_its_own_site(make_cache):
    cache = make_cache()
    cache.put([JOB])
    assert cache.get("linkedin", ["111", "999"]) == {"111": JOB}
    assert cache.get("indeed", ["111"]) == {}


def test_threads_share_the_cache(make_cache):
    cache = make_cache()
    start = threading.Barrier(8)

    def store_and_read(worker):
        start.wait()
        ids = [f"{worker}-{n}" for n in range(50)]
        for posting_id in ids:
            cache.put([JOB | {"id": posting_id}])
            cache.close()
        return len(cache.get("linkedin", ids))

    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(store_and_read, range(8))) == [50] * 8


def test_threads_that_first_use_the_cache_together_get_the_same_one(monkeypatch):
    building = threading.Barrier(2, timeout=10)

    def build():
        building.wait()  # both threads are past the lookup before either cache exists
        return object()

    monkeypatch.setattr(cache_module, "Cache", build)
    monkeypatch.delattr(cache_module, "CACHE")
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: cache_module.CACHE, range(2))
    assert first is second


def test_a_lookup_past_sqlites_parameter_limit_finds_its_records_and_keeps_the_cache(make_cache):
    cache = make_cache()
    cache.put([JOB])
    with contextlib.closing(sqlite3.connect(":memory:")) as conn:
        limit = conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    # The cached ID comes last, past the limit, so a lookup that reads only the first IDs misses it.
    assert cache.get("linkedin", [f"x{n}" for n in range(limit)] + ["111"]) == {"111": JOB}
    assert cache.get("linkedin", ["111"]) == {"111": JOB}


def test_expired_rows_miss_and_are_deleted_when_the_cache_opens(make_cache):
    cache = make_cache()
    # The posting read again is fresh, although it was stored first.
    cache.put([{**JOB, "id": posting} for posting in ("again", "old")])
    run_sql(cache, "UPDATE jobs SET stored_at = stored_at - ?", (TTL + 1,))
    cache.put([{**JOB, "id": "again"}])
    assert cache.get("linkedin", ["again", "old"]).keys() == {"again"}
    reopened = make_cache()
    reopened.get("linkedin", ["again"])
    assert run_sql(reopened, "SELECT id FROM jobs") == [("again",)]


def test_a_row_that_no_longer_fits_job_dict_is_a_miss(make_cache, caplog):
    # A row from an older field set passes through make_job, which rejects it.
    # Its neighbors keep coming back, and the next fetch replaces it.
    cache = make_cache()
    other = make_job(site="linkedin", id="222", url="https://nl.linkedin.com/jobs/view/222")
    cache.put([JOB, other])
    moved_on = json.dumps({**JOB, "headcount": 4})
    retyped = json.dumps({**JOB, "id": "333", "experience_months": "25"})
    run_sql(cache, "UPDATE jobs SET job = ? WHERE id = '111'", (moved_on,))
    run_sql(cache, "INSERT INTO jobs VALUES ('linkedin', '333', ?, unixepoch())", (retyped,))
    with caplog.at_level(logging.DEBUG, logger="jobrake.cache"):
        assert cache.get("linkedin", ["111", "222", "333"]) == {"222": other}
    assert "2 rows for LinkedIn did not fit JobDict" in caplog.text
    cache.put([JOB])
    assert cache.get("linkedin", ["111"]) == {"111": JOB}


def test_corrupt_data_disables_the_cache_with_one_warning(make_cache, caplog):
    cache = make_cache()
    cache.put([JOB])
    run_sql(cache, "UPDATE jobs SET job = ?", ("not json",))
    assert cache.get("linkedin", ["111"]) == {}
    assert cache.get("linkedin", ["111"]) == {}  # later lookups miss quietly
    (warning,) = caplog.records
    assert warning.message.startswith(f"cache disabled ({cache.path})")


def test_a_cache_that_cannot_open_misses_and_skips_writes_with_one_warning(tmp_path, caplog):
    # A file sits where the cache's folder would go, so the database cannot be created. Lookups
    # miss and writes are skipped, which is all the posting loop needs to keep fetching.
    (tmp_path / "blocker").write_text("")
    cache = Cache(tmp_path / "blocker" / "jobrake.sqlite3")
    assert cache.get("linkedin", ["111"]) == {}
    cache.put([JOB])
    assert cache.get("linkedin", ["111"]) == {}
    (warning,) = caplog.records
    assert warning.message.startswith(f"cache disabled ({cache.path})")


def test_a_lock_another_connection_holds_pauses_the_cache_and_keeps_it(
    make_cache, monkeypatch, caplog
):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    cache = make_cache()
    cache.put([JOB])
    with contextlib.closing(sqlite3.connect(cache.path)) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        start = time.perf_counter()
        cache.put([{**JOB, "id": "222"}])
        # Allow short commits, but stay well below SQLite's five-second default.
        assert 0.01 <= time.perf_counter() - start < 2
    # The pause skips the cache without waiting on SQLite, even once the lock has gone.
    assert cache.get("linkedin", ["111"]) == {}
    cache.put([{**JOB, "id": "333"}])
    assert caplog.text.count("is locked by another connection") == 1
    clock[0] = 59
    assert cache.get("linkedin", ["111"]) == {}
    clock[0] = 60
    cache.put([{**JOB, "id": "444"}])
    assert cache.get("linkedin", ["111", "222", "333", "444"]).keys() == {"111", "444"}


def test_an_unserializable_record_disables_the_cache(make_cache, caplog):
    cache = make_cache()
    cache.put([JOB])
    cache.put([{**JOB, "id": "222", "description": object()}])
    # The stored row would hit on a cache that stayed enabled.
    assert cache.get("linkedin", ["111"]) == {}
    assert "disabled" in caplog.text


def test_environment_supplies_path_and_ttl(tmp_path, monkeypatch):
    path = tmp_path / "elsewhere" / "jobrake.sqlite3"
    monkeypatch.setenv("JOBRAKE_CACHE_PATH", str(path))
    monkeypatch.setenv("JOBRAKE_CACHE_TTL", "5400")

    cache = Cache()

    assert (cache.path, cache.ttl) == (path, 5400)
    # An argument beats the variable.
    assert Cache(tmp_path / "given.sqlite3").path == tmp_path / "given.sqlite3"


@pytest.mark.parametrize("seconds", ["", "0", "-1", "weekly", "inf", "nan"])
def test_an_unusable_environment_ttl_falls_back(monkeypatch, seconds):
    monkeypatch.setenv("JOBRAKE_CACHE_TTL", seconds)
    assert Cache().ttl == 604800  # 7 days


@pytest.mark.parametrize(
    ("platform", "variable", "folder"),
    [
        ("darwin", None, "home/Library/Caches"),
        ("win32", None, "home/AppData/Local"),
        ("win32", "LOCALAPPDATA", "set"),
        ("linux", None, "home/.cache"),
        ("linux", "XDG_CACHE_HOME", "set"),
    ],
)
def test_the_default_path_is_the_platforms_cache_folder(
    monkeypatch, tmp_path, platform, variable, folder
):
    for name in ("LOCALAPPDATA", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    if variable:
        monkeypatch.setenv(variable, str(tmp_path / "set"))
    monkeypatch.setattr("jobrake.cache.Path.home", lambda: tmp_path / "home")
    monkeypatch.setattr("jobrake.cache.sys.platform", platform)
    assert Cache().path == tmp_path / folder / "jobrake" / "jobrake.sqlite3"


def test_an_unexpandable_cache_path_disables_the_cache(monkeypatch, tmp_path, caplog):
    # A default path is available, and the cache must not move there from the path the user set.
    monkeypatch.setenv("JOBRAKE_CACHE_PATH", "~nonexistent_user_xyz/jobrake.sqlite3")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(
        "jobrake.cache.Path.expanduser", mock.Mock(side_effect=RuntimeError("no home"))
    )
    cache = Cache()
    assert cache.path is None
    assert cache.get("linkedin", ["111"]) == {}
    assert "cache disabled. Set JOBRAKE_CACHE_PATH to an absolute path" in caplog.text


def test_unset_home_disables_default_cache_instead_of_crashing(monkeypatch, caplog):
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr("jobrake.cache.Path.home", mock.Mock(side_effect=RuntimeError("no home")))
    cache = Cache()
    assert cache.path is None
    assert cache.get("linkedin", ["111"]) == {}
    cache.put([JOB])
    assert "cache disabled" in caplog.text


def test_the_shared_cache_reads_the_environment_on_first_use(tmp_path):
    # A fresh interpreter, because the suite's fixture replaces the shared cache.
    code = """
import os
import jobrake
from jobrake import cache

assert "CACHE" not in vars(cache), "importing jobrake built the shared cache"
os.environ["JOBRAKE_CACHE_TTL"] = "5400"
assert cache.CACHE.ttl == 5400
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("JOBRAKE_CACHE_")}
    env["JOBRAKE_CACHE_PATH"] = str(tmp_path / "jobrake.sqlite3")
    subprocess.run([sys.executable, "-c", code], env=env, check=True)

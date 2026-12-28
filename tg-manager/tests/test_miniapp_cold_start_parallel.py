"""Real loopback HTTP: simultaneous first visits reuse the same static build."""
import asyncio
from collections import Counter
import gzip
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.test_miniapp_compression import _assets, _build_app


@pytest.mark.asyncio
async def test_simultaneous_visits_prepare_each_static_version_once(monkeypatch):
    from services import miniapp_gzip, miniapp_minify

    monkeypatch.setenv("MINIAPP_LAZY", "0")
    counts = Counter()
    lock = threading.Lock()
    safe = miniapp_minify.safe
    compress = miniapp_gzip.compress

    def measured_safe(fn, src, label):
        with lock:
            counts[("minify", label)] += 1
        time.sleep(0.045)  # guarantee overlapping cache misses; not a speed estimate
        return safe(fn, src, label)

    def measured_compress(body, *, static_js=False, full_html=False):
        with lock:
            counts[("gzip", static_js)] += 1
        time.sleep(0.045)
        return compress(body, static_js=static_js, full_html=full_html)

    monkeypatch.setattr(miniapp_minify, "safe", measured_safe)
    monkeypatch.setattr(miniapp_gzip, "compress", measured_compress)
    path = _assets()[1]

    async with TestClient(TestServer(_build_app()), auto_decompress=False) as client:
        async def fetch(url):
            async with client.get(url, headers={"Accept-Encoding": "gzip"}) as response:
                assert response.status == 200
                assert response.headers["Content-Encoding"] == "gzip"
                return response.headers["ETag"], gzip.decompress(await response.read())

        for url in ("/miniapp?full=1", "/miniapp/" + path):
            first, *more = await asyncio.gather(*(fetch(url) for _ in range(12)))
            assert first[1] and all(answer == first for answer in more)
            assert await fetch(url) == first

    assert counts == {("minify", "index.html"): 1,
                      ("minify", path.rsplit("/", 1)[-1]): 1,
                      ("gzip", False): 1, ("gzip", True): 1}


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_cancel_static_build_for_other_client():
    from services.miniapp_static_flight import StaticFlight

    gate = threading.Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    rendezvous = StaticFlight()

    def compute():
        loop.call_soon_threadsafe(entered.set)
        assert gate.wait(2), "test did not release static build"
        return b"body"

    first = asyncio.create_task(rendezvous.run(("asset", "one", 1), compute))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(rendezvous.run(("asset", "one", 1), pytest.fail,
                                                   "same-version second build"))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        independent = await rendezvous.run(("asset", "one", 2), lambda: b"new")
        assert independent == b"new"
        gate.set()
        assert await asyncio.wait_for(second, 2) == b"body"
    finally:
        gate.set()


@pytest.mark.asyncio
async def test_failed_static_build_is_not_retained():
    from services.miniapp_static_flight import StaticFlight

    def fail():
        raise OSError("synthetic asset-read fault")

    rendezvous = StaticFlight()
    key = ("asset", "one", 1)
    with pytest.raises(OSError, match="synthetic asset-read fault"):
        await rendezvous.run(key, fail)
    assert await rendezvous.run(key, lambda: b"fresh") == b"fresh"


@pytest.mark.asyncio
async def test_new_arrival_after_compute_sees_published_value_before_http_waiter(monkeypatch):
    from services.miniapp_static_flight import StaticFlight

    flight = StaticFlight()
    key = ("asset", "key", 1)
    entered = asyncio.Event()
    release = asyncio.Event()
    counts = []
    cache = {}

    async def controlled_thread(compute):
        counts.append(key)
        entered.set()
        await release.wait()
        return compute()

    async def serve():
        if key not in cache:
            return await flight.run(key, lambda: b"body",
                                    publish=lambda body: cache.update({key: body}))
        return cache[key]

    monkeypatch.setattr(asyncio, "to_thread", controlled_thread)
    first = asyncio.create_task(serve())
    await entered.wait()
    followers = []
    release.set()
    asyncio.get_running_loop().call_soon(lambda: followers.append(asyncio.create_task(serve())))
    assert await first == b"body"
    assert await followers[0] == b"body"
    assert counts == [key]


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,old,new", [
    ("index.html", "<html><body>old</body></html>", "<html><body>fresh</body></html>"),
    ("screens/sample.js", "const current = 'old';", "const current = 'fresh';"),
])
async def test_late_old_version_does_not_evict_current_static_version(
    monkeypatch, tmp_path, filename, old, new,
):
    from services import miniapp_minify
    from tests import test_miniapp_compression

    monkeypatch.setenv("MINIAPP_LAZY", "0")
    monkeypatch.setattr(test_miniapp_compression, "ROOT", str(tmp_path))
    file = tmp_path / "mini_app" / filename
    file.parent.mkdir(parents=True)
    file.write_text(old, encoding="utf-8")
    safe = miniapp_minify.safe
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    observed = []

    def hold_old(fn, src, label):
        observed.append(src)
        if src == old:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(4), "timed out waiting for successor publication"
        return safe(fn, src, label)

    monkeypatch.setattr(miniapp_minify, "safe", hold_old)
    path = "/miniapp?full=1" if filename == "index.html" else "/miniapp/" + filename
    async with TestClient(TestServer(_build_app()), auto_decompress=False) as client:
        async def fetch():
            async with client.get(path, headers={"Accept-Encoding": "gzip"}) as response:
                assert response.status == 200 and response.headers.get("Content-Encoding") == "gzip"
                return response.headers["ETag"], gzip.decompress(await response.read())

        pending = asyncio.create_task(fetch())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            file.write_text(new, encoding="utf-8")
            fresh = await asyncio.wait_for(fetch(), 2)
            release.set()
            late = await asyncio.wait_for(pending, 2)
            assert late[0] != fresh[0]
            assert b"old" in late[1] and b"fresh" in fresh[1]
            assert await fetch() == fresh
            assert observed == [old, new]
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_first_open_builds_run_at_most_two_threads_at_a_time():
    """Прод 27.12.2026, 18:19: первое открытие после выкладки — ~80 скриптов
    разом, каждый в своём потоке. Сборка держит GIL, и цикл событий ждал его в
    очереди среди десятков потоков: ответы по 3–5,4 с, цикл стоял 2–3,4 с."""
    from services import miniapp_static_flight as msf

    flight = msf.StaticFlight()
    lock = threading.Lock()
    now = {"n": 0, "peak": 0}

    def compute(i):
        with lock:
            now["n"] += 1
            now["peak"] = max(now["peak"], now["n"])
        time.sleep(0.02)
        with lock:
            now["n"] -= 1
        return i

    got = await asyncio.gather(*(flight.run(("asset", i, 1), compute, i) for i in range(12)))
    assert got == list(range(12))
    assert now["peak"] <= msf.MAX_PARALLEL == 2

"""Первое открытие мини-аппа после выкладки не останавливает процесс.

ЧТО БЫЛО. Бот, мини-апп и исполнитель операций — один процесс и один цикл
событий. Первое открытие после каждой выкладки делало на этом цикле:

* минификацию страницы (2 МБ, ~0,4 с чистого CPU) и её gzip;
* минификацию и gzip каждого из ~90 скриптов экранов (ещё ~0,4 с);
* сверку версий всех скриптов через `realpath` — сотни lstat на открытие.
  Пока рядом в потоке шла нарезка страницы (services/miniapp_lazy.py), каждый
  такой системный вызов отпускал GIL и ждал его обратно до 5 мс.

Замер 07.12.2026 (стенд с заморозкой кучи, как в проде): самая длинная
остановка цикла 0,66–1,34 с, в сумме 1,6–1,9 с. В это время стояли ответы
бота, другие экраны и пульс операций. После: 0,12–0,26 с, в сумме 0,1–0,4 с.

Проверки детерминированные: тяжёлое идёт НЕ в потоке цикла, а путь
запоминается.
"""
from __future__ import annotations

import asyncio
import os
import threading

from aiohttp.test_utils import TestClient, TestServer

from tests.test_miniapp_compression import _build_app


def test_asset_paths_are_resolved_once(monkeypatch):
    from services import miniapp_assets as ma

    ma.resolve.cache_clear()
    calls = []
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: calls.append(p) or real(p, *a, **k))
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mini_app")
    first = ma.resolve(root, "screens/accounts_list.js")
    n = len(calls)
    assert first and first.endswith("accounts_list.js")
    for _ in range(5):
        assert ma.resolve(root, "screens/accounts_list.js") == first
    assert len(calls) == n, "путь скрипта пересчитывается на каждом открытии страницы"
    # Выход наружу по-прежнему закрыт.
    assert ma.resolve(root, "../main.py") is None


def test_page_and_scripts_are_minified_off_the_event_loop(monkeypatch):
    from services import miniapp_minify as mm

    monkeypatch.setenv("MINIAPP_LAZY", "0")   # нарезка и так в потоке; меряем отдачу
    on_loop: list[str] = []
    loop_thread: dict = {}

    def spy(fn, name):
        def wrapped(src, *a, **k):
            if threading.get_ident() == loop_thread.get("id"):
                on_loop.append(name)
            return fn(src, *a, **k)
        return wrapped

    monkeypatch.setattr(mm, "minify_html", spy(mm.minify_html, "minify_html"))
    monkeypatch.setattr(mm, "strip_js", spy(mm.strip_js, "strip_js"))
    monkeypatch.setattr(mm, "strip_css", spy(mm.strip_css, "strip_css"))

    async def go():
        loop_thread["id"] = threading.get_ident()
        cli = TestClient(TestServer(_build_app()), auto_decompress=False)
        await cli.start_server()
        try:
            r = await cli.get("/miniapp", headers={"Accept-Encoding": "gzip"})
            assert r.status == 200
            for path in ("/miniapp/screens/accounts_list.js", "/miniapp/ui_kit.css"):
                a = await cli.get(path, headers={"Accept-Encoding": "gzip"})
                assert a.status == 200, path
                assert a.headers.get("Content-Encoding") == "gzip"
        finally:
            await cli.close()

    asyncio.run(go())
    assert not on_loop, (
        f"минификация на цикле событий: {sorted(set(on_loop))} — первое открытие "
        "после выкладки останавливает бот и операции")

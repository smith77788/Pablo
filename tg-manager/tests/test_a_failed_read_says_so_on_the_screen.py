"""Экран, у которого часть данных не загрузилась, говорит об этом, а не показывает «пусто».

Чтения мини-аппа обёрнуты в `_safe_fetch`/`_safe_count`/`_safe_fetchrow`/
`_safe_fetchval` (868 вызовов на 22.12.2026). Они глотают ошибку базы и отдают
пустой список или ноль, чтобы один сломанный блок не ронял весь экран. Цена —
владелец видит пустой модуль там, где данные просто не загрузились, и делает
вывод, что модуль «полупустой» (жалоба 21.12.2026, AUDIT_MODULES.md). Так два
списка (#880) были пустыми неделями, и никто этого не видел.

Теперь каждое проглоченное чтение считается на время запроса, а ответ несёт
заголовок X-Infragram-Degraded с их числом. Мини-апп показывает по нему
«Часть данных не загрузилась». Здесь проверяется поведение слоя: заголовок есть
после сбоя, в том числе внутри asyncio.gather, и его нет у чистого ответа.
"""
from __future__ import annotations

import asyncio
import os

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api as M

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Pool:
    def __init__(self, broken: bool) -> None:
        self.broken = broken

    async def _answer(self, value):
        if self.broken:
            raise RuntimeError('column "member_count" does not exist')
        return value

    async def fetch(self, q, *a):
        return await self._answer([])

    async def fetchrow(self, q, *a):
        return await self._answer(None)

    async def fetchval(self, q, *a):
        return await self._answer(0)

    async def execute(self, q, *a):
        return "OK"


def _get(handler):
    async def go():
        app = web.Application()
        M.setup_routes(app, _Pool(broken=False))
        app.router.add_get("/api/miniapp/_probe_degraded", handler)
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/miniapp/_probe_degraded")
            return resp.status, resp.headers.get(M.DEGRADED_HEADER)
    return asyncio.run(go())


def test_a_swallowed_read_marks_the_response():
    broken = _Pool(broken=True)

    async def handler(request):
        rows = await M._safe_fetch(broken, "SELECT 1")
        return web.json_response({"rows": rows})

    status, header = _get(handler)
    assert status == 200, "страховка по-прежнему не роняет экран"
    assert header == "1", (
        "ответ с проглоченной ошибкой чтения ушёл без заголовка: экран "
        "покажет «пусто», и владелец решит, что данных нет")


def test_reads_inside_gather_are_counted_too():
    broken = _Pool(broken=True)

    async def handler(request):
        await asyncio.gather(
            M._safe_count(broken, "SELECT 1"),
            M._safe_fetchrow(broken, "SELECT 1"),
            M._safe_fetchval(broken, "SELECT 1"),
        )
        return web.json_response({})

    _status, header = _get(handler)
    assert header == "3", f"сбои внутри gather не дошли до ответа: {header!r}"


def test_a_clean_response_has_no_mark():
    good = _Pool(broken=False)

    async def handler(request):
        await M._safe_fetch(good, "SELECT 1")
        return web.json_response({})

    _status, header = _get(handler)
    assert header is None, "у ответа без сбоев не должно быть пометки"


def test_the_mini_app_turns_the_mark_into_a_message():
    with open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8") as fh:
        index = fh.read()
    with open(os.path.join(ROOT, "mini_app", "screens", "quiet_notices.js"), encoding="utf-8") as fh:
        notices = fh.read()
    assert "r.headers?.get?.('X-Infragram-Degraded')" in index, "api() не читает пометку"
    assert "degradedNote" in index and "function degradedNote" in notices
    assert "Часть данных не загрузилась" in notices

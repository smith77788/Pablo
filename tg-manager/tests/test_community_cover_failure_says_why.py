"""Сбой перерисовки обложки поста сообщества отвечает по-русски, а не падает сам.

Ручка «новая ИИ-обложка» (POST …/ai/draft/{did}/cover) при сбое отвечала
`_err(_INTERNAL_ERROR, 500)`, но имя `_INTERNAL_ERROR` в модуль не было
импортировано: вместо ответа владельцу — NameError внутри обработчика сбоя
(его же ловил ruff F821 в scripts/check.sh, и проверка падала у всех PR).
Теперь, как у остальных ручек модуля, — owner_reason.response с причиной.
"""
from __future__ import annotations

import asyncio
import json

from aiohttp import web

from services import community_ai as cai
from services import community_builder as cb
from services import mini_app_api as M
from services import mini_app_community_builder as CB

PATH = "/api/miniapp/cb/community/{cid}/ai/draft/{did}/cover"


class _Req:
    def __init__(self):
        self.match_info = {"cid": "7", "did": "3"}
        self.headers = {}
        self.query = {}

    async def json(self):
        return {}


def test_cover_failure_is_a_russian_500_not_a_crash(monkeypatch):
    async def fetchval(pool, sql, *args):
        return 1

    async def get_community(pool, uid, cid):
        return {"id": cid}

    async def broken(pool, com, did):
        raise RuntimeError("модель не ответила")
    monkeypatch.setattr(M, "_get_uid", lambda r: 501)
    monkeypatch.setattr(M, "_safe_fetchval", fetchval)
    monkeypatch.setattr(cb, "get_community", get_community)
    monkeypatch.setattr(cai, "redraw_cover", broken)
    app = web.Application()
    CB.setup_routes(app, object())
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == "POST" and info.get("formatter") == PATH:
            resp = asyncio.run(r.handler(_Req()))
            break
    else:
        raise AssertionError(PATH)
    assert resp.status >= 500
    assert json.loads(resp.body.decode("utf-8"))["error"] == "Не удалось нарисовать обложку, попробуйте ещё раз."

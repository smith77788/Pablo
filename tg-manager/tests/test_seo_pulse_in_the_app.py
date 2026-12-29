"""SEO-пульс бота — в мини-аппе (S3, seo).

«🔍 SEO» бота и «📜 История» были только в боте: мини-апп разбирал то, что
вписали руками, и ничего не сохранял. Теперь мини-апп проверяет настоящего
бота той же оценкой, пишет её в ту же историю и показывает, что изменилось
между двумя последними проверками.
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiohttp import web
from database import db
from services import bot_api
from services import mini_app_api as M
from services import mini_app_seo_pulse as SP

APP = Path(__file__).resolve().parents[1] / "mini_app"
UID = 770091
NOW = datetime(2026, 12, 25, tzinfo=UTC)


def _row(score, tips, days_ago):
    return {"score": score, "tips_json": json.dumps(tips, ensure_ascii=False),
            "checked_at": NOW - timedelta(days=days_ago)}


HISTORY = [_row(70, ["📃 Краткое описание мало"], 0),
           _row(55, ["📄 Описание пустое", "📃 Краткое описание мало"], 2),
           _row(60, ["📄 Описание пустое"], 5)]


class _Req:
    def __init__(self, query=None, bot_id="5"):
        self.match_info = {"bot_id": bot_id}
        self.query = query or {}
        self.headers = {}

    async def json(self):
        return {}


class _Pool:
    def __init__(self, audience=0):
        self.audience = audience

    async def fetchval(self, sql, *args):
        assert "bot_users" in sql
        return self.audience


def _call(monkeypatch, method, path, *, query=None, bot=None, plan=True,
          history=HISTORY, telegram=None, audience=0):
    import bot.utils.subscription as sub
    saved = []

    async def _plan(pool, uid, plan_name):
        assert uid == UID and plan_name == SP.MIN_PLAN
        return plan

    async def _hist(pool, uid, etype, eid, limit=10):
        assert uid == UID
        return history[:limit]

    async def _get_bot(pool, bot_id, uid, **kw):
        assert uid == UID
        return bot

    async def _save(pool, owner_id, entity_type, entity_id, score, tips=None):
        saved.append((owner_id, entity_type, entity_id, score, list(tips or [])))

    tg = telegram or {}

    def _tg(field, default):
        async def _f(sess, token, *a, **k):
            assert token == "TOKEN"
            val = tg.get(field, default)
            if isinstance(val, Exception):
                raise val
            return val
        return _f

    monkeypatch.setattr(sub, "require_plan", _plan)
    monkeypatch.setattr(db, "get_seo_score_history", _hist)
    monkeypatch.setattr(db, "get_bot", _get_bot)
    monkeypatch.setattr(db, "save_seo_score", _save)
    monkeypatch.setattr(bot_api, "get_my_name", _tg("name", "Магазин цветов"))
    monkeypatch.setattr(bot_api, "get_my_description", _tg("description", ""))
    monkeypatch.setattr(bot_api, "get_my_short_description", _tg("short", ""))
    monkeypatch.setattr(bot_api, "get_my_commands", _tg("commands", []))
    async def _can_use(pool, uid, bot_id):
        assert uid == UID
        return bot is not None

    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    monkeypatch.setattr(M, "_user_can_use_bot", _can_use)
    app = web.Application()
    SP.setup_routes(app, _Pool(audience))
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == method and (info.get("formatter") or info.get("path")) == path:
            resp = asyncio.run(r.handler(_Req(query)))
            return resp.status, json.loads(resp.body.decode("utf-8")), saved
    raise AssertionError(path)


def test_history_says_what_was_fixed_and_what_appeared():
    d = SP.summarize(HISTORY)
    assert d["latest"] == 70 and d["best"] == 70 and d["worst"] == 55 and d["count"] == 3
    assert [c["delta"] for c in d["checks"]] == [15, -5, None]
    assert d["fixed"] == ["📄 Описание пустое"] and d["appeared"] == []


def test_an_empty_or_broken_history_does_not_fail():
    assert SP.summarize([]) == {"checks": [], "count": 0, "latest": None, "best": None,
                                "worst": None, "fixed": [], "appeared": []}
    assert SP.parse_tips("не json") == [] and SP.parse_tips('{"a": 1}') == []
    assert SP.parse_tips(None) == [] and SP.parse_tips('["", "совет", 3]') == ["совет"]


def test_the_history_route_reads_the_owners_checks(monkeypatch):
    st, d, _ = _call(monkeypatch, "GET", "/api/miniapp/seo/history",
                     query={"type": "bot", "id": "5", "limit": "2"})
    assert st == 200 and d["id"] == 5 and d["count"] == 2 and d["latest"] == 70


def test_the_history_route_refuses_unknown_types_and_ids(monkeypatch):
    for q in ({"type": "user", "id": "5"}, {"type": "bot", "id": "x"}, {"type": "bot"},
              {"type": "bot", "id": "-3"}):
        st, d, _ = _call(monkeypatch, "GET", "/api/miniapp/seo/history", query=q)
        assert st == 400 and d["error"]


def test_without_starter_the_history_is_locked(monkeypatch):
    st, d, _ = _call(monkeypatch, "GET", "/api/miniapp/seo/history",
                     query={"type": "bot", "id": "5"}, plan=False)
    assert st == 200 and d["locked"] and d["checks"] == []


def test_a_check_scores_the_bot_like_the_bot_does_and_saves_it(monkeypatch):
    from bot.handlers.seo import _seo_score
    bot = {"bot_id": 5, "token": "TOKEN", "username": "flowers_shop_bot", "first_name": "F"}
    tg = {"name": "Магазин цветов", "description": "Доставка цветов по городу " * 10,
          "short": "Цветы за час", "commands": [{"command": "start"}, {"command": "help"}]}
    st, d, saved = _call(monkeypatch, "POST", "/api/miniapp/seo/bot/{bot_id}/check",
                         bot=bot, telegram=tg, audience=150)
    want, tips = _seo_score(tg["name"], tg["description"], tg["short"], tg["commands"], 150,
                            username="flowers_shop_bot")
    assert st == 200 and d["score"] == want and d["tips"] == tips and d["audience"] == 150
    assert saved == [(UID, "bot", 5, want, tips)]


def test_a_telegram_field_that_fails_counts_as_empty(monkeypatch):
    bot = {"bot_id": 5, "token": "TOKEN", "username": "", "first_name": "Имя бота"}
    st, d, saved = _call(monkeypatch, "POST", "/api/miniapp/seo/bot/{bot_id}/check",
                         bot=bot, telegram={"name": RuntimeError("нет сети"),
                                            "commands": RuntimeError("нет сети")})
    assert st == 200 and saved and saved[0][3] == d["score"]


def test_a_foreign_bot_is_not_checked(monkeypatch):
    st, _, saved = _call(monkeypatch, "POST", "/api/miniapp/seo/bot/{bot_id}/check", bot=None)
    assert st == 404 and not saved


def test_without_starter_nothing_is_checked(monkeypatch):
    bot = {"bot_id": 5, "token": "TOKEN", "username": "x", "first_name": "x"}
    st, d, saved = _call(monkeypatch, "POST", "/api/miniapp/seo/bot/{bot_id}/check",
                         bot=bot, plan=False)
    assert st == 403 and "Starter" in d["error"] and not saved


def test_the_bot_card_opens_the_pulse():
    src = (APP / "screens" / "bot_detail.js").read_text(encoding="utf-8")
    assert "m.default(${bid})" in src and "/miniapp/seo_pulse.js" in src
    mod = (APP / "seo_pulse.js").read_text(encoding="utf-8")
    assert "export default async function openSeoPulse" in mod
    assert "/api/miniapp/seo/history?type=bot" in mod and "/check" in mod

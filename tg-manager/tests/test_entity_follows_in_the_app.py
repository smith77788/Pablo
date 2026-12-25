"""Слежение за объектами — в мини-аппе (S3, reg_checker).

«📌 Следить» и /follows были только в боте. Теперь мини-апп показывает список,
добавляет объект по @username или номеру — только тот, что уже разбирали
(entity_last_known), — и убирает его из слежения.
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from aiohttp import web
from database import db
from services import mini_app_api as M
from services import mini_app_entity_follows as EF

APP = Path(__file__).resolve().parents[1] / "mini_app"
UID = 770081
NOW = datetime(2026, 12, 23, tzinfo=UTC)
FOLLOW = {"id": 1, "entity_id": 777, "entity_type": "channel", "label": None,
          "username": "news", "display_name": "Новости", "created_at": NOW,
          "last_checked_at": None}


class _Req:
    def __init__(self, body=None, entity_id="777"):
        self.match_info = {"entity_id": entity_id}
        self._body = body
        self.headers = {}
        self.query = {}

    async def json(self):
        return self._body


class _Pool:
    def __init__(self, known, count=0):
        self.known = known
        self.count = count
        self.asked = []

    async def fetchrow(self, sql, *args):
        self.asked.append((sql, args))
        return self.known

    async def fetchval(self, sql, *args):
        return self.count


def _call(monkeypatch, method, path, body=None, *, known=None, count=0,
          entity_id="777", removed=True):
    writes = []

    async def _follows(pool, uid, limit=50, offset=0):
        # Та же подпись, что у настоящей database.db.get_follows: список
        # отдаётся страницами, и заглушка без `offset` делала бы стенд
        # зелёным там, где дверь падает.
        assert uid == UID
        return [FOLLOW] if not offset else []

    async def _count(pool, uid):
        assert uid == UID
        return 1

    async def _follow(pool, uid, eid, etype, label=None):
        writes.append(("follow", uid, eid, etype, label))
        return True

    async def _unfollow(pool, uid, eid):
        writes.append(("unfollow", uid, eid))
        return removed

    monkeypatch.setattr(db, "get_follows", _follows)
    monkeypatch.setattr(db, "count_follows", _count)
    monkeypatch.setattr(db, "follow_entity", _follow)
    monkeypatch.setattr(db, "unfollow_entity", _unfollow)
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    pool = _Pool(known, count)
    app = web.Application()
    EF.setup_routes(app, pool)
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == method and (info.get("formatter") or info.get("path")) == path:
            resp = asyncio.run(r.handler(_Req(body, entity_id)))
            return resp.status, json.loads(resp.body.decode("utf-8")), writes, pool
    raise AssertionError(path)


def test_targets_are_read_like_the_bot_reads_them():
    assert EF.parse_target("@News_Ch") == ("username", "news_ch")
    assert EF.parse_target("https://t.me/news_ch") == ("username", "news_ch")
    assert EF.parse_target("-1001234") == ("id", -1001234)
    assert EF.parse_target(42) == ("id", 42)
    for bad in ("", "ab", "кириллица", True, None, 0, "a b c"):
        assert EF.parse_target(bad) is None


def test_the_list_shows_names_from_the_last_check(monkeypatch):
    st, d, _, _ = _call(monkeypatch, "GET", "/api/miniapp/follows")
    assert st == 200
    # Один ответ обслуживает окно из разбора И вкладку «Наблюдение», поэтому
    # у строки есть оба набора имён: иначе одна из дверей читала бы пустоту.
    assert d["items"] == [{"entity_id": 777, "entity_type": "channel", "label": "",
                           "username": "news", "name": "Новости",
                           "since": NOW.isoformat(), "checked_at": None,
                           "id": 1, "display_name": "Новости",
                           "type_label": "Канал",
                           "created_at": NOW.isoformat(),
                           "last_checked_at": None}]
    assert d["total"] == 1 and d["follows"] == d["items"]


def test_an_analysed_object_is_followed_by_username(monkeypatch):
    known = {"entity_id": 777, "entity_type": "channel", "username": "News", "display_name": "N"}
    st, d, writes, pool = _call(monkeypatch, "POST", "/api/miniapp/follows",
                                {"target": "@News", "label": "  конкурент  "}, known=known)
    assert st == 200 and d["added"] and d["entity_id"] == 777
    assert writes == [("follow", UID, 777, "channel", "конкурент")]
    assert pool.asked[0][1] == ("news",)


def test_an_unknown_object_asks_for_an_analysis_first(monkeypatch):
    st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/follows", {"target": "@nobody"})
    assert st == 404 and "Полный разбор" in d["error"] and not writes


def test_the_follow_list_has_a_ceiling(monkeypatch):
    known = {"entity_id": 1, "entity_type": "user", "username": "u", "display_name": "U"}
    st, _, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/follows", {"target": 1},
                             known=known, count=EF.MAX_FOLLOWS)
    assert st == 409 and not writes


def test_a_bad_target_is_refused_before_any_lookup(monkeypatch):
    st, _, writes, pool = _call(monkeypatch, "POST", "/api/miniapp/follows", {"target": "!!"})
    assert st == 400 and not writes and not pool.asked


def test_unfollow_removes_only_the_owners_entry(monkeypatch):
    st, _, writes, _ = _call(monkeypatch, "DELETE", "/api/miniapp/follows/{entity_id}")
    assert st == 200 and writes == [("unfollow", UID, 777)]
    st, _, _, _ = _call(monkeypatch, "DELETE", "/api/miniapp/follows/{entity_id}", removed=False)
    assert st == 404


def test_the_reg_check_screen_opens_the_follow_list():
    src = (APP / "screens" / "app_campaigns.js").read_text(encoding="utf-8")
    assert "regFollows()" in src and "/miniapp/entity_follows.js" in src
    mod = (APP / "entity_follows.js").read_text(encoding="utf-8")
    assert "export async function openFollows" in mod and "/api/miniapp/follows" in mod

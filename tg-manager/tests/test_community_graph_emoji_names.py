"""Граф сообщества не падает на имени из одних эмодзи.

С 25.12.2026 в журнале прода каждые 10 минут: «community_ai.graph_tick …
ValueError: Пустое название» из upsert_entity ← sync_member. Имя участника в
Telegram было из одних эмодзи или знаков, у него пустой ключ norm(), и такт
обрывался целиком: граф не догонял ни это сообщество, ни все следующие.
"""
from __future__ import annotations

import asyncio

from services import community_ai, community_graph as cg


def test_emoji_only_name_falls_back_to_username():
    m = {"full_name": "🔥🔥", "username": "anna_k", "tg_user_id": 7}
    title = cg._member_title(m)
    assert title == "@anna_k" and cg.norm(title)


def test_emoji_only_name_without_username_falls_back_to_id():
    for name in ("🔥", "★ ★", "   ", None):
        title = cg._member_title({"full_name": name, "username": None, "tg_user_id": 42})
        assert title == "Участник 42" and cg.norm(title), name


def test_a_real_name_is_kept():
    assert cg._member_title({"full_name": "Анна 🔥", "username": "a", "tg_user_id": 1}) == "Анна 🔥"


class _Pool:
    async def fetch(self, sql, *a):
        return [{"id": 1}, {"id": 2}, {"id": 3}]


def test_one_broken_community_does_not_stop_the_rest(monkeypatch, caplog):
    done = []

    async def sync(pool, cid):
        if cid == 1:
            raise ValueError("Пустое название")
        done.append(cid)
        return {}

    async def zero(pool):
        return 0
    from services import community_exchange, community_opportunities
    monkeypatch.setattr(cg, "sync_community", sync)
    monkeypatch.setattr(community_opportunities, "expire_intros", zero)
    monkeypatch.setattr(community_exchange, "expire_requests", zero)
    caplog.set_level("ERROR", logger="services.community_ai")
    n = asyncio.new_event_loop().run_until_complete(community_ai.graph_tick(_Pool()))
    assert done == [2, 3], "сообщества после сломанного тоже пересобраны"
    assert n["communities"] == 2 and n["failed"] == 1
    assert any("сообщество 1" in r.getMessage() for r in caplog.records)


# ── Заявки и компании: та же беда, другой вход ───────────────────────────────
# Заголовок заявки биржи или название компании тоже бывают из одних эмодзи
# («🔥🔥🔥», «⭐️»). upsert_entity отказывал «Пустое название», и пересборка
# графа всего сообщества обрывалась на этой записи при каждом такте: заявки
# после неё в граф не попадали никогда.

class _Conn:
    def __init__(self):
        self.titles = []

    async def fetchval(self, sql, *a):
        if "INSERT INTO cb_entities" in sql:
            self.titles.append(a[2])
            assert cg.norm(a[2]), "в граф уходит только название с ключом"
            return 10 + len(self.titles)
        return None

    async def execute(self, sql, *a):
        return "OK"


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


class _RowPool:
    def __init__(self, row):
        self.row, self.conn = row, _Conn()

    async def fetchrow(self, sql, *a):
        return self.row

    def acquire(self):
        return _Acquire(self.conn)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_emoji_only_listing_title_takes_the_body_line():
    pool = _RowPool({"id": 5, "community_id": 1, "kind": "offer", "status": "published",
                     "title": "🔥🔥🔥", "body": "⭐️\nНастройка рекламы в Telegram", "author_user_id": None})
    assert _run(cg.sync_listing(pool, 1, 5))
    assert pool.conn.titles == ["Настройка рекламы в Telegram"]


def test_emoji_only_listing_without_text_gets_a_numbered_name():
    pool = _RowPool({"id": 6, "community_id": 1, "kind": "request", "status": "approved",
                     "title": "🚀", "body": "", "author_user_id": None})
    assert _run(cg.sync_listing(pool, 1, 6))
    assert pool.conn.titles == ["Публикация 6"]


def test_emoji_only_company_name_gets_a_numbered_name():
    pool = _RowPool({"id": 9, "community_id": 1, "name": "⭐️⭐️", "description": "", "category": "",
                     "website": "", "verified": False, "contact_user_id": None})
    assert _run(cg.sync_company(pool, 1, 9))
    assert pool.conn.titles == ["Компания 9"]


def test_real_listing_title_is_kept():
    pool = _RowPool({"id": 7, "community_id": 1, "kind": "offer", "status": "published",
                     "title": "Дизайн логотипов 🔥", "body": "", "author_user_id": None})
    _run(cg.sync_listing(pool, 1, 7))
    assert pool.conn.titles == ["Дизайн логотипов 🔥"]

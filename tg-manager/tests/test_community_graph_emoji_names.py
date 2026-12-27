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

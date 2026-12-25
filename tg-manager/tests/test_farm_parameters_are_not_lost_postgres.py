"""Ферма отлёжки не теряет параметры молча.

Четыре корня, найденные при разборе модуля:
  1. сохранение профиля без части полей возвращало пропущенные к значениям по умолчанию;
  2. неизвестное значение («turbo») тихо превращалось в «средний»;
  3. удаление профиля с выключенным ИИ ВКЛЮЧАЛО ИИ у его ресурсов (без профиля доля ИИ — 50%);
  4. отказ Telegram поставить аватар, адрес или обсуждение нигде не записывался, а ресурс
     помечался оформленным.
"""
from __future__ import annotations

import random
from unittest.mock import AsyncMock

import asyncpg
import pytest
import pytest_asyncio

from services import account_manager as am
from services import resource_farm as rf
from services import resource_farm_ops as ops
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 983_100_001


class NoDelay(random.Random):
    def uniform(self, a, b):
        return 0


@pytest_asyncio.fixture
async def pool(migrated_local_dsn):  # noqa: F811
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as p:
        yield p


async def _profile(pool, **extra):
    res = await rf.save_profile(pool, OWNER, {
        "name": "Космос", "preset": "slow", "topic": "космос", "ai_prompt": "коротко",
        "ai_share": 0, "activity": "off", "schedule_days": 7, "templates": ["раз"], **extra})
    assert res["ok"], res
    return int(res["profile"]["id"])


async def _resource(pool, **cols):
    base = {"owner_id": OWNER, "kind": "channel", "status": "warming", "title": "Космос",
            "creator_acc_id": 5, "tg_id": random.randrange(10**6, 10**12), "access_hash": 1, **cols}
    names = ", ".join(base)
    marks = ", ".join(f"${i + 1}" for i in range(len(base)))
    return await pool.fetchval(f"INSERT INTO farm_resources({names}) VALUES({marks}) RETURNING id",
                               *base.values())


@pytest.mark.asyncio
async def test_a_partial_save_keeps_the_fields_it_did_not_send(pool):
    pid = await _profile(pool)
    assert (await rf.save_profile(pool, OWNER, {"id": pid, "topic": "звёзды"}))["ok"]
    got = await rf.get_profile(pool, OWNER, pid)
    assert got["topic"] == "звёзды"
    assert (got["name"], got["preset"], got["ai_prompt"], got["ai_share"], got["activity"],
            got["schedule_days"], got["templates"]) == (
        "Космос", "slow", "коротко", 0, "off", 7, ["раз"])


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("preset", "turbo"), ("activity", "max"),
                                          ("ai_share", 140), ("ai_share", "много"), ("schedule_days", 90)])
async def test_an_unknown_value_is_refused_not_replaced(pool, field, value):
    pid = await _profile(pool)
    before = await rf.get_profile(pool, OWNER, pid)
    res = await rf.save_profile(pool, OWNER, {"id": pid, field: value})
    assert not res["ok"] and res["error"]
    assert await rf.get_profile(pool, OWNER, pid) == before


@pytest.mark.asyncio
async def test_deleting_a_profile_in_use_does_not_switch_ai_on(pool):
    pid = await _profile(pool)
    rid = await _resource(pool, profile_id=pid)
    res = await rf.delete_profile(pool, OWNER, pid)
    assert res is False, "профиль ведёт ресурс: удаление без замены меняет чужие настройки"
    assert await pool.fetchval("SELECT profile_id FROM farm_resources WHERE id=$1", rid) == pid


@pytest.mark.asyncio
async def test_a_refused_decoration_is_not_reported_as_done(pool, monkeypatch):
    job = await pool.fetchrow(
        "INSERT INTO farm_create_jobs(owner_id,kind,requested,make_public,with_discussion,with_avatar) "
        "VALUES($1,'channel',1,TRUE,TRUE,TRUE) RETURNING *", OWNER)
    rid = await _resource(pool, job_id=job["id"], job_slot=1)
    monkeypatch.setattr(am, "set_channel_photo", AsyncMock(return_value="PHOTO_INVALID"))
    monkeypatch.setattr(am, "set_channel_username", AsyncMock(return_value="CHANNELS_ADMIN_PUBLIC_TOO_MUCH"))
    monkeypatch.setattr(am, "create_channel_invite_link", AsyncMock(return_value={"link": "https://t.me/+x"}))
    monkeypatch.setattr(am, "create_channel", AsyncMock(return_value={"channel_id": 77, "access_hash": 7}))
    monkeypatch.setattr(am, "set_discussion_group", AsyncMock(return_value=False))
    monkeypatch.setattr(ops.asyncio, "sleep", AsyncMock())
    await ops._decorate_channel(pool, OWNER, rid, {"id": 5, "session_str": "synthetic"}, job, None, NoDelay())
    row = await pool.fetchrow("SELECT decorated, last_error FROM farm_resources WHERE id=$1", rid)
    assert row["decorated"] is False
    for word in ("аватар", "адрес", "обсуждени"):
        assert word in (row["last_error"] or "").lower(), row["last_error"]

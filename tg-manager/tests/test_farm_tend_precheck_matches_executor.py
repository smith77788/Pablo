"""Планировщик фермы не заводит пустую «отлёжку», и просроченные без исполнителя
ресурсы не держат такт вечно.

Жалоба владельца (скриншот операций): каждые 15 минут создаётся «Ферма:
отлёжка», которая «завершена», но за запуск не сделала ничего — список операций
забит пустыми запусками.

Два корня:
  1. такт запускался по любому ресурсу владельца, хотя конкретной работы
     (пост/проверка живости/подвес бота) не было — вероятностная живость почти
     всегда ничего не делает; теперь операцию заводит только `_has_tend_work`;
  2. ресурс, которому пора на проверку живости или публикацию, но чей
     создатель недоступен, оставался «пора» ВЕЧНО (alive_checked_at=NULL /
     next_post_at<=now()), и каждый такт плодил ещё одну пустую операцию;
     теперь исполнитель сдвигает курсор/срок вперёд.

ЗАПУСК: нужен INFRAGRAM_TEST_DSN (живой Postgres), как у других *_postgres.py.
"""
from __future__ import annotations

import os
import random
import uuid
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import op_worker
from services import resource_farm_ops as ops
from services import resource_farm_runner as runner


@pytest.fixture
def local_dsn():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("needs test PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}, (
        "requires a disposable loopback database")
    return dsn


class NoDelay(random.Random):
    def uniform(self, a, b):
        return 0

    def randint(self, a, b):
        return a


def _owner() -> int:
    return 980000000000000 + uuid.uuid4().int % 10000000000000


async def _add(pool, owner, **kw):
    cols = {"owner_id": owner, "kind": "channel", "status": "warming",
            "title": "precheck", "creator_acc_id": 5, "tg_id": 7,
            "next_post_at": None, "alive_checked_at": None}
    cols.update(kw)
    names = ", ".join(cols)
    ph = ", ".join(f"${i + 1}" for i in range(len(cols)))
    return await pool.fetchval(
        f"INSERT INTO farm_resources ({names}) VALUES ({ph}) RETURNING id",
        *cols.values())


# ── 1. Пре-чек конкретной работы ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_no_concrete_work_means_no_operation(local_dsn):
    """Ресурс есть, но пост не к сроку и проверка свежая — такта быть не должно."""
    owner = _owner()
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=3) as pool:
        rid = await _add(pool, owner)
        await pool.execute(
            "UPDATE farm_resources SET next_post_at=now()+interval '2 hours', "
            "alive_checked_at=now()-interval '1 hour' WHERE id=$1", rid)
        try:
            assert await runner._has_tend_work(pool, owner) is False
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", rid)


@pytest.mark.asyncio
@pytest.mark.parametrize("setup", ["post_due", "alive_due", "orphan_bot", "bot_due"])
async def test_concrete_work_is_detected(local_dsn, setup):
    owner = _owner()
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=3) as pool:
        rid = await _add(pool, owner)
        try:
            if setup == "post_due":
                await pool.execute(
                    "UPDATE farm_resources SET next_post_at=now()-interval '1 minute', "
                    "alive_checked_at=now() WHERE id=$1", rid)
            elif setup == "alive_due":
                # пост не к сроку, но проверки живости не было ни разу
                await pool.execute(
                    "UPDATE farm_resources SET next_post_at=now()+interval '2 hours', "
                    "alive_checked_at=NULL WHERE id=$1", rid)
            elif setup == "orphan_bot":
                await pool.execute(
                    "UPDATE farm_resources SET kind='bot', host_resource_id=NULL, "
                    "bot_username='b', next_post_at=now()+interval '2 hours', "
                    "alive_checked_at=now() WHERE id=$1", rid)
            else:  # bot_due
                await pool.execute(
                    "UPDATE farm_resources SET kind='bot', next_post_at=now()-interval '1 minute', "
                    "alive_checked_at=now() WHERE id=$1", rid)
            assert await runner._has_tend_work(pool, owner) is True
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", rid)


@pytest.mark.asyncio
async def test_run_once_skips_owner_without_concrete_work(local_dsn, monkeypatch):
    owner = _owner()
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=3) as pool:
        rid = await _add(pool, owner)
        # Попадает в широкую выборку владельцев планировщика (next_post_at в окне
        # +10 минут), но публиковать ещё НЕ пора (<= now() ложно) и проверка
        # свежая: именно здесь работал только пре-чек, а не выборка владельцев.
        await pool.execute(
            "UPDATE farm_resources SET next_post_at=now()+interval '5 minutes', "
            "alive_checked_at=now()-interval '1 hour' WHERE id=$1", rid)
        submitted: list[tuple[int, str]] = []

        async def fake_submit(_pool, oid, op_type, params, label):
            submitted.append((int(oid), op_type))
            return 1

        monkeypatch.setattr(runner, "_submit", fake_submit)
        monkeypatch.setattr(runner.rf, "refresh_readiness", AsyncMock(return_value=0))
        try:
            await runner.run_once(pool)
            assert (owner, "farm_tend") not in submitted, (
                "пустую «отлёжку» заводить нельзя")
            # А как только пост к сроку — операция появляется.
            await pool.execute(
                "UPDATE farm_resources SET next_post_at=now()-interval '1 minute' WHERE id=$1", rid)
            await runner.run_once(pool)
            assert (owner, "farm_tend") in submitted
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", rid)


# ── 2. Просроченные без исполнителя не держат такт вечно ──────────────────────

def _offline_no_account(monkeypatch, owner):
    """Создатель недоступен: _accounts для проверки отдаёт пусто."""
    async def accounts(_pool, uid, ids, action):
        assert uid == owner
        return []

    async def deny(*a, **k):
        pytest.fail("нет исполнителя — внешних эффектов быть не должно")

    monkeypatch.setattr(ops, "_accounts", accounts)
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "try_claim_account", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(ops.tg, "check_alive", deny)
    monkeypatch.setattr(ops.tg, "promote_bot", deny)


@pytest.mark.asyncio
async def test_alive_check_backs_off_when_creator_unavailable(local_dsn, monkeypatch):
    owner = _owner()
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=3) as pool:
        rid = await _add(pool, owner)
        await pool.execute(
            "UPDATE farm_resources SET next_post_at=now()+interval '2 hours', "
            "alive_checked_at=NULL WHERE id=$1", rid)
        try:
            _offline_no_account(monkeypatch, owner)
            # До фикса предикат остаётся истинным вечно — тут он обязан стать
            # ложным после прохода обслуживания.
            assert await runner._has_tend_work(pool, owner) is True
            counters = {"posts": 0, "post_fail": 0, "bot_posts": 0, "joins": 0,
                        "views": 0, "chat": 0, "backup": 0, "checked": 0, "lost": 0}
            blockers = {"check_unavailable": 0}
            await ops._maintain(pool, owner, 11, counters, NoDelay(), blockers)
            assert blockers["check_unavailable"] == 1
            checked_at = await pool.fetchval(
                "SELECT alive_checked_at FROM farm_resources WHERE id=$1", rid)
            assert checked_at is not None, "курсор проверки обязан сдвинуться"
            # Сдвинут назад на ~18ч → следующая проверка через ~6ч, не сейчас.
            assert await runner._has_tend_work(pool, owner) is False
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", rid)


@pytest.mark.asyncio
async def test_lease_denied_post_is_pushed_forward_not_left_overdue(local_dsn, monkeypatch):
    owner = _owner()
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=3) as pool:
        rid = await _add(pool, owner, profile_id=None)
        op_id = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id, op_type, status, params) "
            "VALUES($1, 'farm_tend', 'running', '{}') RETURNING id", owner,
        )
        await pool.execute(
            "UPDATE farm_resources SET next_post_at=now()-interval '1 minute', "
            "alive_checked_at=now() WHERE id=$1", rid)
        try:
            async def post_accounts(_pool, uid, ids, action):
                return [{"id": int(i)} for i in (ids or [])]

            monkeypatch.setattr(ops, "_accounts", post_accounts)
            monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
            # Аренда занята другой операцией → claim неуспешен.
            monkeypatch.setattr(op_worker, "try_claim_account", AsyncMock(return_value=False))
            monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())

            async def deny(*a, **k):
                pytest.fail("аренда занята — публиковать нельзя")

            monkeypatch.setattr(ops.tg, "check_alive", deny)

            result = await ops.exec_tend(pool, None, op_id, owner, {})
            assert result["tend_blockers"]["lease_denied"] >= 1
            nxt = await pool.fetchval(
                "SELECT next_post_at > now() FROM farm_resources WHERE id=$1", rid)
            assert nxt is True, "просроченный пост без аренды обязан уехать вперёд"
            assert await runner._has_tend_work(pool, owner) is False
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", rid)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)


# ── 3. Пре-чек не разойдётся с исполнителем ───────────────────────────────────

def test_precheck_predicates_track_the_executor_selections():
    """Выборки exec_tend/_maintain и пре-чек должны держать одни и те же рамки:
    статусы, пороги next_post_at<=now(), creator_acc_id>0 AND tg_id<>0, окно 24ч.
    Это защита от расхождения источников правды (урок invite_preflight)."""
    import inspect
    pre = inspect.getsource(runner._has_tend_work)
    tend = inspect.getsource(ops.exec_tend)
    maint = inspect.getsource(ops._maintain)
    # Статусы отлёжки — те же.
    assert "'warming','ready','reserved'" in pre.replace(" ", "")
    assert "'warming','ready','reserved'" in tend.replace(" ", "")
    # Порог публикации — наступивший срок, а не окно вперёд.
    assert "next_post_at <= now()" in pre
    assert "next_post_at <= now()" in tend
    # Окно суточной проверки и форма годного ресурса.
    assert "creator_acc_id > 0 AND tg_id <> 0" in pre
    assert "creator_acc_id > 0 AND tg_id <> 0" in maint
    assert "interval '24 hours'" in pre and "interval '24 hours'" in maint

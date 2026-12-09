"""Ферма отлёжки на НАСТОЯЩЕМ Postgres: запросы, отметки до действия, дедуп.

ЗАЧЕМ ОТДЕЛЬНО. Заглушка пула принимает любые параметры, поэтому ни ошибки
связывания (str вместо datetime, bigint[] против uuid), ни атомарность
условного UPDATE на юнит-тестах не видны в принципе (CLAUDE.md, класс 23).
А ферма держится именно на них: слот задания, слот поста и позиция заказа —
это отметки, которые ЦЕНОЙ необратимого действия обязаны быть уникальными.

КАК ЗАПУСТИТЬ (2 минуты, Postgres 16):

    D=/var/lib/postgresql/farmtest; mkdir -p $D/pg $D/sock; chown -R postgres $D
    su postgres -s /bin/bash -c "initdb -D $D/pg -U postgres -A trust"
    su postgres -s /bin/bash -c "pg_ctl -D $D/pg \\
        -o \\"-p 55432 -k $D/sock -c listen_addresses=''\\" -l $D/pg/log start"
    psql -h $D/sock -p 55432 -U postgres -c 'CREATE DATABASE infra'
    export INFRAGRAM_TEST_DSN="postgresql://postgres@/infra?host=$D/sock&port=55432"
    pytest tests/test_resource_farm_postgres.py -v

Без переменной файл пропускается. Схему накатывает фикстура tests/conftest.py.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from services import resource_farm as rf

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN (см. docstring)")

OWNER = 990426
# Счётчик tg_id: (owner, kind, tg_id) уникален, поэтому два вызова помощника в
# одном тесте не должны давать один и тот же id.
_TG_SEQ = [7000000]

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    p = _run(_mk())
    yield p
    _run(p.close())


@pytest.fixture(autouse=True)
def clean(pool):
    async def _clean():
        for t in ("farm_order_items", "farm_order_recipients", "farm_orders",
                  "farm_post_log", "farm_resources", "farm_create_jobs",
                  "farm_templates", "farm_profiles", "farm_account_pace",
                  "farm_digest_log", "tg_accounts"):
            await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWNER)
    _run(_clean())


async def _seed_resources(pool, n, *, kind="channel", age_days=30, status="ready",
                          posts_per_day=1):
    ids = []
    created = datetime.now(timezone.utc) - timedelta(days=age_days)
    for i in range(n):
        _TG_SEQ[0] += 1
        rid = await pool.fetchval(
            """INSERT INTO farm_resources(owner_id, kind, status, title, tg_id, created_at,
                      last_post_at, posts_total, next_post_at)
               VALUES($1,$2,$3,$4,$5,$6,now(),$7,now()) RETURNING id""",
            OWNER, kind, status, f"Ресурс {i}", _TG_SEQ[0], created + timedelta(minutes=i),
            age_days * posts_per_day)
        ids.append(rid)
    return ids


async def _post_days(pool, rid, days, *, ok=True):
    """Записать по одному успешному посту в каждый из последних `days` дней."""
    base = datetime.now(timezone.utc)
    for d in range(days):
        slot = base - timedelta(days=d, hours=1)
        await pool.execute(
            "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, posted_at, ok, source) "
            "VALUES($1,$2,$3,$3,$4,'template')", rid, OWNER, slot, ok)


# ── Статусы и готовность на живой базе ───────────────────────────────────────

def test_the_status_check_rejects_a_status_the_product_does_not_know(pool):
    """CHECK в схеме — замок: опечатка в статусе не ложится в базу молча."""
    import asyncpg

    async def _go():
        with pytest.raises(asyncpg.IntegrityConstraintViolationError):
            await pool.execute(
                "INSERT INTO farm_resources(owner_id, kind, status, title) "
                "VALUES($1,'channel','почти_готов','x')", OWNER)
    _run(_go())
    # И обратное: каждый статус продукта база принимает (иначе CHECK и код
    # разъехались бы, и экран показывал бы статус, которого не записать).

    async def _all():
        for st in rf.STATUSES:
            await pool.execute(
                "INSERT INTO farm_resources(owner_id, kind, status, title) "
                "VALUES($1,'channel',$2,'x')", OWNER, st)
    _run(_all())


def test_refresh_readiness_promotes_only_what_really_posts_daily(pool):
    async def _go():
        young, silent, good = await _seed_resources(pool, 3, age_days=0, status="warming")
        await pool.execute("UPDATE farm_resources SET created_at=now() - interval '40 days' "
                           "WHERE id = ANY($1::bigint[])", [silent, good])
        await _post_days(pool, young, 3)
        await _post_days(pool, good, 21)
        # silent: возраст есть, публикаций нет.
        await pool.execute("UPDATE farm_resources SET last_post_at=NULL WHERE id=$1", silent)
        changed = await rf.refresh_readiness(pool, OWNER)
        rows = {r["id"]: dict(r) for r in await pool.fetch(
            "SELECT id, status, readiness, ready_at FROM farm_resources WHERE owner_id=$1", OWNER)}
        assert changed == 1
        assert rows[good]["status"] == "ready" and rows[good]["ready_at"] is not None
        assert rows[silent]["status"] == "warming"
        assert rows[young]["status"] == "warming"
        assert rows[good]["readiness"] > rows[silent]["readiness"]
    _run(_go())


def test_a_ready_resource_is_never_demoted_back_to_warming(pool):
    """Готовность — решение владельца и в одну сторону: статус не мигает."""
    async def _go():
        (rid,) = await _seed_resources(pool, 1, age_days=40, status="ready")
        await pool.execute("UPDATE farm_resources SET last_post_at=now() - interval '10 days', "
                           "ready_at=now() WHERE id=$1", rid)
        await rf.refresh_readiness(pool, OWNER)
        row = await pool.fetchrow("SELECT status, readiness FROM farm_resources WHERE id=$1", rid)
        assert row["status"] == "ready"
        assert row["readiness"] < 100, "оценка честно падает, а статус остаётся"
    _run(_go())


# ── Отметка ДО действия ──────────────────────────────────────────────────────

def test_a_job_slot_can_be_taken_only_once(pool):
    """Слот задания — цена создания: два прогона не создадут один ресурс дважды."""
    import asyncpg

    async def _go():
        jid = await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested) "
            "VALUES($1,'channel',10) RETURNING id", OWNER)
        await pool.execute(
            "INSERT INTO farm_resources(owner_id, kind, status, job_id, job_slot, title) "
            "VALUES($1,'channel','creating',$2,1,'a')", OWNER, jid)
        with pytest.raises(asyncpg.UniqueViolationError):
            await pool.execute(
                "INSERT INTO farm_resources(owner_id, kind, status, job_id, job_slot, title) "
                "VALUES($1,'channel','creating',$2,1,'b')", OWNER, jid)
    _run(_go())


def test_a_post_slot_is_claimed_once_even_from_two_parallel_runs(pool):
    """Слот поста (resource_id, slot_at): второй прогон НЕ отправит тот же пост."""
    async def _go():
        (rid,) = await _seed_resources(pool, 1, status="warming")
        slot = datetime.now(timezone.utc).replace(microsecond=0)
        claims = await asyncio.gather(*[pool.fetchval(
            "INSERT INTO farm_post_log(resource_id, owner_id, slot_at) VALUES($1,$2,$3) "
            "ON CONFLICT (resource_id, slot_at) DO NOTHING RETURNING id", rid, OWNER, slot)
            for _ in range(5)])
        assert len([c for c in claims if c]) == 1, claims
    _run(_go())


def test_a_resource_cannot_stand_in_two_live_order_items(pool):
    """Иначе один канал обещан двум получателям — и один из них не получит ничего."""
    import asyncpg

    async def _go():
        (rid,) = await _seed_resources(pool, 1)
        oid = await pool.fetchval(
            "INSERT INTO farm_orders(owner_id, kind, quantity) VALUES($1,'channel',1) RETURNING id",
            OWNER)
        await pool.execute("INSERT INTO farm_order_items(order_id, owner_id, resource_id) "
                           "VALUES($1,$2,$3)", oid, OWNER, rid)
        with pytest.raises(asyncpg.UniqueViolationError):
            await pool.execute("INSERT INTO farm_order_items(order_id, owner_id, resource_id) "
                               "VALUES($1,$2,$3)", oid, OWNER, rid)
        # Снятая с заказа позиция освобождает ресурс для нового заказа.
        await pool.execute("UPDATE farm_order_items SET status='released' WHERE resource_id=$1", rid)
        await pool.execute("INSERT INTO farm_order_items(order_id, owner_id, resource_id) "
                           "VALUES($1,$2,$3)", oid, OWNER, rid)
    _run(_go())


# ── Заказ: подбор, деление, возврат ──────────────────────────────────────────

def test_the_order_splits_evenly_and_takes_the_youngest_suitable(pool):
    """500 на 100 — по 5; и старые ресурсы остаются для заказов «от года».

    В масштабе примера владельца это 500 строк, поэтому здесь та же форма на
    меньших числах: 10 ресурсов разного возраста на 2 получателей.
    """
    async def _go():
        old = await _seed_resources(pool, 5, age_days=400)
        young = await _seed_resources(pool, 5, age_days=40)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 4, "min_age_days": 30,
            "recipients": "@recipient_one\n@recipient_two", "pace": "careful"})
        assert res["ok"], res
        oid = int(res["order"]["id"])
        assert res["reserved"] == 4
        rows = await pool.fetch(
            """SELECT i.resource_id, rc.username FROM farm_order_items i
                 JOIN farm_order_recipients rc ON rc.id=i.recipient_id
                WHERE i.order_id=$1""", oid)
        per = {}
        for r in rows:
            per.setdefault(r["username"], []).append(r["resource_id"])
        assert sorted(len(v) for v in per.values()) == [2, 2], per
        taken = {r["resource_id"] for r in rows}
        assert taken <= set(young), "взяли самые молодые из подходящих"
        assert not (taken & set(old)), "ресурсы от года остались под свои заказы"
        states = await pool.fetch(
            "SELECT status, order_id FROM farm_resources WHERE id = ANY($1::bigint[])", list(taken))
        assert all(s["status"] == "reserved" and s["order_id"] == oid for s in states)
    _run(_go())


def test_an_order_refuses_what_the_recipients_cannot_physically_hold(pool):
    """Два получателя по 450 не унесут 1000 — честный отказ, а не вечный недобор."""
    async def _go():
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 1000, "recipients": "@recipient_a\n@recipient_b",
            "per_recipient_cap": 450})
        assert not res["ok"] and "900" in res["error"]
    _run(_go())


def test_an_order_below_twenty_one_days_is_lifted_to_twenty_one(pool):
    """Передавать неотлежавшееся нельзя: порог владельца — нижняя граница."""
    async def _go():
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 1, "min_age_days": 3, "recipients": "@recipient_a"})
        assert res["ok"]
        assert int(res["order"]["min_age_days"]) == rf.READY_MIN_DAYS
    _run(_go())


def test_filling_an_order_does_not_hand_one_resource_to_two_orders(pool):
    async def _go():
        await _seed_resources(pool, 3, age_days=40)
        first = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 3, "recipients": "@recipient_a"})
        second = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 3, "recipients": "@recipient_b"})
        assert first["reserved"] == 3 and second["reserved"] == 0
        prog = await rf.order_progress(pool, OWNER, int(second["order"]["id"]))
        assert prog["shortfall"] == 3, "недобор видно на экране, а не молча"
    _run(_go())


def test_cancelling_an_order_returns_untransferred_resources_to_the_farm(pool):
    async def _go():
        ids = await _seed_resources(pool, 3, age_days=40)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 3, "recipients": "@recipient_a"})
        oid = int(res["order"]["id"])
        # Одна позиция уже передана — её ресурс НЕ возвращается.
        await pool.execute(
            "UPDATE farm_order_items SET status='transferred', transferred_at=now() "
            "WHERE order_id=$1 AND resource_id=$2", oid, ids[0])
        await pool.execute("UPDATE farm_resources SET status='transferred' WHERE id=$1", ids[0])
        assert await rf.set_order_status(pool, OWNER, oid, "cancelled")
        rows = {r["id"]: r["status"] for r in await pool.fetch(
            "SELECT id, status FROM farm_resources WHERE owner_id=$1", OWNER)}
        assert rows[ids[0]] == "transferred"
        assert rows[ids[1]] == "ready" and rows[ids[2]] == "ready"
        left = await pool.fetch(
            "SELECT status FROM farm_order_items WHERE order_id=$1 AND status='released'", oid)
        assert len(left) == 2
    _run(_go())


def test_a_full_recipient_hands_its_items_to_the_others_on_the_live_base(pool):
    """USER_CHANNELS_TOO_MUCH: позиции заполненного переезжают, а не падают."""
    from services.resource_farm_ops import reroute_full_recipient

    async def _go():
        await _seed_resources(pool, 4, age_days=40)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 4, "recipients": "@recipient_one\n@recipient_two"})
        oid = int(res["order"]["id"])
        full = await pool.fetchval(
            "SELECT id FROM farm_order_recipients WHERE order_id=$1 AND username='recipient_one'", oid)
        moved, stuck = await reroute_full_recipient(pool, oid, int(full))
        assert (moved, stuck) == (2, 0)
        per = {r["username"]: int(r["n"]) for r in await pool.fetch(
            """SELECT rc.username, count(i.id) AS n FROM farm_order_recipients rc
                 LEFT JOIN farm_order_items i ON i.recipient_id=rc.id
                      AND i.status IN ('planned','awaiting_join','transferring','transferred','confirmed')
                WHERE rc.order_id=$1 GROUP BY rc.username""", oid)}
        assert per == {"recipient_one": 0, "recipient_two": 4}
        assert await pool.fetchval(
            "SELECT is_full FROM farm_order_recipients WHERE id=$1", int(full)) is True
    _run(_go())


def test_when_nobody_can_take_more_the_item_fails_and_the_resource_returns(pool):
    from services.resource_farm_ops import reroute_full_recipient

    async def _go():
        ids = await _seed_resources(pool, 2, age_days=40)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 2, "recipients": "@recipient_one\n@recipient_two",
            "per_recipient_cap": 1})
        oid = int(res["order"]["id"])
        full = await pool.fetchval(
            "SELECT id FROM farm_order_recipients WHERE order_id=$1 AND username='recipient_one'", oid)
        moved, stuck = await reroute_full_recipient(pool, oid, int(full))
        assert (moved, stuck) == (0, 1), "второй получатель уже при своём пределе"
        back = await pool.fetch(
            "SELECT status, last_error FROM farm_resources WHERE owner_id=$1 AND status='ready'",
            OWNER)
        assert len(back) == 1 and "заполнен" in (back[0]["last_error"] or "")
        assert set(ids)  # ресурсы остались нашими, а не потерялись
    _run(_go())


# ── Подтверждение получения ──────────────────────────────────────────────────

def test_confirmation_moves_both_the_item_and_the_resource(pool):
    async def _go():
        ids = await _seed_resources(pool, 2, age_days=40)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 2, "recipients": "@recipient_one"})
        oid = int(res["order"]["id"])
        await pool.execute(
            "UPDATE farm_order_items SET status='transferred', transferred_at=now() "
            "WHERE order_id=$1", oid)
        await pool.execute(
            "UPDATE farm_resources SET status='transferred', recipient='recipient_one' "
            "WHERE id = ANY($1::bigint[])", ids)
        n = await rf.confirm_items(pool, OWNER, order_id=oid)
        assert n == 2
        rows = await pool.fetch(
            "SELECT status, confirmed_at FROM farm_resources WHERE owner_id=$1", OWNER)
        assert all(r["status"] == "confirmed" and r["confirmed_at"] for r in rows)
        assert await rf.confirm_items(pool, OWNER, order_id=oid) == 0, "повтор ничего не меняет"
    _run(_go())


def test_confirmation_never_reaches_another_owner(pool):
    """Скоуп держит ЗАПРОС: id позиции — обычное целое, его перебирают."""
    async def _go():
        ids = await _seed_resources(pool, 1, age_days=40)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 1, "recipients": "@recipient_one"})
        oid = int(res["order"]["id"])
        await pool.execute("UPDATE farm_order_items SET status='transferred' WHERE order_id=$1", oid)
        item = await pool.fetchval("SELECT id FROM farm_order_items WHERE order_id=$1", oid)
        assert await rf.confirm_items(pool, OWNER + 1, item_ids=[int(item)]) == 0
        assert await pool.fetchval(
            "SELECT status FROM farm_order_items WHERE id=$1", int(item)) == "transferred"
        assert set(ids)
    _run(_go())


# ── Темп аккаунтов на живой базе ─────────────────────────────────────────────

def test_the_account_pace_row_counts_a_day_and_survives_a_second_write(pool):
    from services.resource_farm_ops import _pace_rows, _pace_update

    async def _go():
        acc = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
            "VALUES($1,'+79990000426','s',TRUE) RETURNING id", OWNER)
        for _ in range(3):
            await _pace_update(pool, OWNER, int(acc), "channel", done=1)
        rows = await _pace_rows(pool, OWNER, "channel", [int(acc)])
        assert rows[int(acc)]["done_today"] == 3
        await _pace_update(pool, OWNER, int(acc), "channel", flood_s=600, learned_cap=12)
        rows = await _pace_rows(pool, OWNER, "channel", [int(acc)])
        p = rows[int(acc)]
        assert p["done_today"] == 3, "пауза не сбрасывает счётчик дня"
        assert p["learned_cap"] == 12 and p["flood_until"] is not None
        # Счёт — ЗА СУТКИ: вчерашний день не держит аккаунт вне круга сегодня.
        await pool.execute("UPDATE farm_account_pace SET day=CURRENT_DATE - 1, done_today=99 "
                           "WHERE acc_id=$1", int(acc))
        rows = await _pace_rows(pool, OWNER, "channel", [int(acc)])
        assert rows[int(acc)]["done_today"] == 0
    _run(_go())


def test_the_daily_digest_is_claimed_before_it_is_sent(pool):
    """Отметка сводки — цена отправки: вторая сводка за день не уйдёт."""
    async def _go():
        first = await pool.fetchval(
            "INSERT INTO farm_digest_log(owner_id, day) VALUES($1, CURRENT_DATE) "
            "ON CONFLICT DO NOTHING RETURNING owner_id", OWNER)
        second = await pool.fetchval(
            "INSERT INTO farm_digest_log(owner_id, day) VALUES($1, CURRENT_DATE) "
            "ON CONFLICT DO NOTHING RETURNING owner_id", OWNER)
        assert first == OWNER and second is None
    _run(_go())


# ── Выборки экрана ───────────────────────────────────────────────────────────

def test_the_list_filters_and_sorts_on_the_live_base(pool):
    """Каждый фильтр экрана — живой запрос: строка вместо даты роняет весь SELECT."""
    async def _go():
        await _seed_resources(pool, 3, age_days=400)
        await _seed_resources(pool, 2, age_days=25, status="warming", kind="group")
        all_ = await rf.list_resources(pool, OWNER)
        assert all_["total"] == 5
        assert all_["items"][0]["age_days"] <= all_["items"][-1]["age_days"], "сначала новые"
        only_old = await rf.list_resources(pool, OWNER, min_age=365)
        assert only_old["total"] == 3
        groups = await rf.list_resources(pool, OWNER, kind="group", status="warming")
        assert groups["total"] == 2 and groups["items"][0]["kind_label"] == "Группа"
        found = await rf.list_resources(pool, OWNER, q="Ресурс 1")
        assert found["total"] >= 1
        for sort in rf.SORTS:
            page = await rf.list_resources(pool, OWNER, sort=sort, limit=2)
            assert len(page["items"]) == 2 and page["total"] == 5, sort
        # Чужой владелец не видит ничего — скоуп в самом запросе.
        assert (await rf.list_resources(pool, OWNER + 1))["total"] == 0
    _run(_go())


def test_the_summary_counts_by_kind_and_by_age(pool):
    async def _go():
        await _seed_resources(pool, 2, age_days=400)
        await _seed_resources(pool, 1, age_days=40)
        await _seed_resources(pool, 1, age_days=5, status="warming", kind="bot")
        s = await rf.summary(pool, OWNER)
        assert s["totals"]["ready"] == 3 and s["totals"]["warming"] == 1
        assert s["by_kind"]["bot"]["warming"] == 1
        assert s["ready_age"]["channel"] == {"m1": 3, "y1": 2}
    _run(_go())


def test_the_export_carries_russian_headers_and_no_secrets(pool):
    async def _go():
        (rid,) = await _seed_resources(pool, 1, kind="bot", age_days=40)
        await pool.execute(
            "UPDATE farm_resources SET bot_username='helper42_bot', bot_token_enc='СЕКРЕТ' "
            "WHERE id=$1", rid)
        csv = await rf.export_csv(pool, OWNER)
        assert "Тип;Статус" in csv and "Готовность" in csv
        assert "helper42_bot" in csv
        assert "СЕКРЕТ" not in csv, "токен бота в выгрузку не попадает"
    _run(_go())


def test_a_profile_with_templates_survives_a_round_trip(pool):
    async def _go():
        res = await rf.save_profile(pool, OWNER, {
            "name": "Астрономия", "preset": "fast", "activity": "high", "ai_share": 70,
            "topic": "космос", "ai_prompt": "коротко", "templates": ["раз", "два", ""]})
        assert res["ok"]
        pid = int(res["profile"]["id"])
        got = await rf.get_profile(pool, OWNER, pid)
        assert got["preset"] == "fast" and got["ai_share"] == 70
        assert got["templates"] == ["раз", "два"], "пустые заготовки отброшены"
        # Повторное сохранение ЗАМЕНЯЕТ заготовки, а не копит их.
        await rf.save_profile(pool, OWNER, {"id": pid, "name": "Астрономия",
                                            "templates": ["три"]})
        assert (await rf.get_profile(pool, OWNER, pid))["templates"] == ["три"]
        assert await rf.get_profile(pool, OWNER + 1, pid) is None
        assert await rf.delete_profile(pool, OWNER + 1, pid) is False
        assert await rf.delete_profile(pool, OWNER, pid) is True
    _run(_go())


def test_a_job_takes_only_the_owners_accounts(pool):
    async def _go():
        mine = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
            "VALUES($1,'+79990000001','s',TRUE) RETURNING id", OWNER)
        alien = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
            "VALUES($1,'+79990000002','s',TRUE) RETURNING id", OWNER + 1)
        res = await rf.create_job(pool, OWNER, {
            "kind": "channel", "count": 5, "account_ids": [int(mine), int(alien)]})
        assert res["ok"]
        assert [int(x) for x in res["job"]["account_ids"]] == [int(mine)]
        await pool.execute("DELETE FROM tg_accounts WHERE id=$1", int(alien))
        # Только чужие аккаунты — честный отказ, а не задание на весь флот.
        bad = await rf.create_job(pool, OWNER, {
            "kind": "channel", "count": 5, "account_ids": [987654321]})
        assert not bad["ok"]
    _run(_go())


def test_a_bot_job_cannot_ask_for_more_than_botfather_allows(pool):
    async def _go():
        res = await rf.create_job(pool, OWNER, {"kind": "bot", "count": 100, "daily_cap": 200})
        assert res["ok"]
        assert int(res["job"]["daily_cap"]) == rf.BOTFATHER_MAX_BOTS
    _run(_go())


# ── Фоновый цикл: одна живая операция на задание, заказ и владельца ──────────

def test_the_runner_submits_one_operation_per_job_and_not_a_second(pool, monkeypatch):
    """Такт каждые 5 минут не должен плодить операции на то же задание.

    Живую операцию цикл узнаёт по `operation_queue` (op_type + params->>key),
    и это запрос — то есть проверять его надо на живой базе: jsonb приходит
    строкой, а `params->>'job_id'` сравнивается с текстом.
    """
    from services import resource_farm_runner as runner

    async def _go():
        calls = []

        async def _fake_submit(p, owner, op_type, params, *, label=None, **kw):
            calls.append((op_type, dict(params)))
            return await p.fetchval(
                "INSERT INTO operation_queue(owner_id, op_type, params, status) "
                "VALUES($1,$2,$3::jsonb,'pending') RETURNING id",
                owner, op_type, __import__("json").dumps(params))

        from services import operation_bus
        monkeypatch.setattr(operation_bus, "submit", _fake_submit)
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
        jid = await pool.fetchval(
            "INSERT INTO farm_create_jobs(owner_id, kind, requested) "
            "VALUES($1,'channel',5) RETURNING id", OWNER)
        first = await runner.run_once(pool)
        assert first["create"] == 1 and calls[0][0] == "farm_create"
        assert calls[0][1]["job_id"] == jid
        second = await runner.run_once(pool)
        assert second["create"] == 0, "вторую операцию на то же задание не ставим"
        # Операция закончилась — следующий такт поставит новую.
        await pool.execute("UPDATE operation_queue SET status='completed' WHERE owner_id=$1", OWNER)
        third = await runner.run_once(pool)
        assert third["create"] == 1
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
    _run(_go())


def test_the_runner_waits_before_the_next_tending_tick(pool, monkeypatch):
    """Отлёжка — такт, а не очередь тактов: пятиминутный цикл не шлёт её каждый раз."""
    from services import resource_farm_runner as runner

    async def _go():
        calls = []

        async def _fake_submit(p, owner, op_type, params, *, label=None, **kw):
            calls.append(op_type)
            return await p.fetchval(
                "INSERT INTO operation_queue(owner_id, op_type, params, status) "
                "VALUES($1,$2,$3::jsonb,'pending') RETURNING id",
                owner, op_type, __import__("json").dumps(params))

        from services import operation_bus
        monkeypatch.setattr(operation_bus, "submit", _fake_submit)
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
        (rid,) = await _seed_resources(pool, 1, status="warming", age_days=2)
        assert (await runner.run_once(pool))["tend"] == 1
        await pool.execute("UPDATE operation_queue SET status='completed' WHERE owner_id=$1", OWNER)
        assert (await runner.run_once(pool))["tend"] == 0, "свежий такт ещё не остыл"
        await pool.execute(
            "UPDATE operation_queue SET created_at=now() - interval '30 minutes' WHERE owner_id=$1",
            OWNER)
        assert (await runner.run_once(pool))["tend"] == 1
        assert set(calls) == {"farm_tend"} and rid
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
    _run(_go())


def test_the_runner_submits_a_transfer_only_when_something_is_due(pool, monkeypatch):
    from services import resource_farm_runner as runner

    async def _go():
        async def _fake_submit(p, owner, op_type, params, *, label=None, **kw):
            return await p.fetchval(
                "INSERT INTO operation_queue(owner_id, op_type, params, status) "
                "VALUES($1,$2,$3::jsonb,'pending') RETURNING id",
                owner, op_type, __import__("json").dumps(params))

        from services import operation_bus
        monkeypatch.setattr(operation_bus, "submit", _fake_submit)
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
        await _seed_resources(pool, 1, age_days=40)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 1, "recipients": "@recipient_one"})
        oid = int(res["order"]["id"])
        assert (await runner.run_once(pool))["transfer"] == 1
        await pool.execute("UPDATE operation_queue SET status='completed' WHERE owner_id=$1", OWNER)
        # Позиция ждёт часа — операции быть не должно.
        await pool.execute(
            "UPDATE farm_order_items SET next_attempt_at=now() + interval '2 hours' "
            "WHERE order_id=$1", oid)
        assert (await runner.run_once(pool))["transfer"] == 0
        # Сроки подошли — снова ставим.
        await pool.execute("UPDATE farm_order_items SET next_attempt_at=now() WHERE order_id=$1", oid)
        assert (await runner.run_once(pool))["transfer"] == 1
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
    _run(_go())


def test_an_order_with_nothing_left_to_do_closes_itself(pool, monkeypatch):
    from services import resource_farm_runner as runner

    async def _go():
        async def _fake_submit(p, owner, op_type, params, *, label=None, **kw):
            return 1

        from services import operation_bus
        monkeypatch.setattr(operation_bus, "submit", _fake_submit)
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
        ids = await _seed_resources(pool, 1, age_days=40)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 1, "recipients": "@recipient_one"})
        oid = int(res["order"]["id"])
        await pool.execute(
            "UPDATE farm_order_items SET status='confirmed', transferred_at=now(), "
            "confirmed_at=now() WHERE order_id=$1", oid)
        await pool.execute(
            "UPDATE farm_resources SET status='confirmed', creator_left=TRUE "
            "WHERE id = ANY($1::bigint[])", ids)
        await runner.run_once(pool)
        assert await pool.fetchval("SELECT status FROM farm_orders WHERE id=$1", oid) == "done"
    _run(_go())


def test_the_digest_names_what_waits_for_the_owner(pool):
    """Сводка обязана звать к действию: подтверждение получения и вступление."""
    from services import resource_farm_runner as runner

    async def _go():
        ids = await _seed_resources(pool, 2, age_days=400)
        res = await rf.create_order(pool, OWNER, {
            "kind": "channel", "quantity": 2, "recipients": "@recipient_one"})
        oid = int(res["order"]["id"])
        items = [r["id"] for r in await pool.fetch(
            "SELECT id FROM farm_order_items WHERE order_id=$1 ORDER BY id", oid)]
        await pool.execute("UPDATE farm_order_items SET status='transferred', "
                           "transferred_at=now() WHERE id=$1", items[0])
        await pool.execute("UPDATE farm_order_items SET status='awaiting_join' WHERE id=$1",
                           items[1])
        await pool.execute("UPDATE farm_resources SET status='transferred' WHERE id=$1", ids[0])
        text = await runner.digest_text(pool, OWNER)
        assert "Ферма отлёжки" in text
        assert "подтверждения" in text and "вступления" in text
        assert "Публикаций за сутки" in text
    _run(_go())

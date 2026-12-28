"""Рассылка по своему списку из @username — на настоящем Postgres, от отправки до экранов.

СЛУЧАЙ (24.12.2026, кампания «Сашка санек», операция №2549): получатели заданы
только @username, их id в журнале — 0, и частичный уникальный индекс дедупа
держал ОДНУ строку на всех. Отчёт видел 1 доставку при четырёх, экран операции
— ноль записей журнала, а повторный прогон писал уже получившим второй раз.

Заглушена только граница с Telegram (`account_manager.send_message`); индекс
дедупа, запрос аудитории, журнал операции и учёт прогресса — настоящие.
Без `INFRAGRAM_TEST_DSN` файл пропускается (рецепт стенда — в
tests/test_op_finish_paths_e2e_postgres.py).
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 990812
NAMES = ["anna", "Bob", "carl", "dina", "egor"]

_LOOP: asyncio.AbstractEventLoop | None = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _boot():
        conn = await asyncpg.connect(DSN)
        files = ["schema.sql"] + sorted(
            glob.glob("schema_v*.sql"),
            key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1)))
        for f in files:
            try:
                with open(f, encoding="utf-8") as fh:
                    await conn.execute(fh.read())
            except Exception:
                pass
        from services.mini_app_api import INLINE_MIGRATIONS
        for stmt in INLINE_MIGRATIONS:
            try:
                await conn.execute(stmt)
            except Exception:
                pass
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_boot())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p):
    await p.execute("DELETE FROM dm_campaigns WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM operation_log WHERE op_id IN "
                    "(SELECT id FROM operation_queue WHERE owner_id=$1)", OWNER)
    await p.execute("DELETE FROM operation_audit WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)


@pytest.fixture
def telegram(monkeypatch):
    from services import account_manager, dm_engine

    sent: list = []

    async def _send_message(session, dest, text, _acc=None, strict=False):
        sent.append(dest)
        return True

    async def _sleep(op_id, seconds, pool=None):
        return None

    monkeypatch.setattr(account_manager, "send_message", _send_message)
    monkeypatch.setattr(dm_engine, "_guarded_sleep", _sleep)
    return sent


async def _seed(p, params_extra=None):
    await _clean(p)
    acc = await p.fetchval(
        "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,first_name)"
        " VALUES($1,'+79960000001','sess',TRUE,'active','Xfbcpax') RETURNING id", OWNER)
    params = {"quiet_hours": False,
              "import_list": [{"user_id": 0, "username": n} for n in NAMES]}
    params.update(params_extra or {})
    cid = await p.fetchval(
        "INSERT INTO dm_campaigns(owner_id,name,text_template,target_type,status,params) "
        "VALUES($1,'Сашка санек','Привет','import_list','pending',$2::jsonb) RETURNING id",
        OWNER, json.dumps(params))
    op_id = await p.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, total_items) "
        "VALUES($1,'dm_campaign','running',$2::jsonb,1) RETURNING id",
        OWNER, json.dumps({"campaign_id": int(cid)}))
    return int(acc), int(cid), int(op_id)


def test_each_username_recipient_gets_its_own_journal_row(pool, telegram):
    from services import dm_engine

    acc, cid, op_id = _run(_seed(pool))
    _run(dm_engine.run_campaign(pool, None, cid, op_id=op_id))
    assert telegram == NAMES

    rows = _run(pool.fetch(
        "SELECT tg_user_id, username, status, account_id FROM dm_campaign_log "
        "WHERE campaign_id=$1 ORDER BY id", cid))
    assert [r["username"] for r in rows] == NAMES, (
        "журнал кампании свёл получателей по @username в одну строку — отчёт "
        "покажет 1 доставку вместо пяти и «Пользователь 0»")
    assert {r["status"] for r in rows} == {"sent"} and {r["account_id"] for r in rows} == {acc}
    camp = _run(pool.fetchrow(
        "SELECT sent_count, total_targets FROM dm_campaigns WHERE id=$1", cid))
    assert camp["sent_count"] == len(rows) == camp["total_targets"] == 5

    journal = _run(pool.fetch(
        "SELECT target, status, acc_id, outcome FROM operation_log WHERE op_id=$1 "
        "ORDER BY id", op_id))
    assert [j["target"] for j in journal] == ["@" + n for n in NAMES], (
        "рассылка не пишет журнал операции: экран операции покажет «по журналу 0»")
    assert {(j["status"], j["acc_id"], j["outcome"]) for j in journal} == {("ok", acc, "ok")}


def test_a_second_run_writes_nobody_twice(pool, telegram):
    """Дневной лимит, пауза или деплой — прогон начинается заново."""
    from services import dm_engine

    _, cid, op_id = _run(_seed(pool))
    _run(dm_engine.run_campaign(pool, None, cid, op_id=op_id))
    telegram.clear()
    _run(pool.execute("UPDATE dm_campaigns SET status='paused' WHERE id=$1", cid))
    _run(dm_engine.run_campaign(pool, None, cid, op_id=op_id))
    assert telegram == [], (
        f"повторный прогон написал второй раз: {telegram} — повторная ЛС от "
        "незнакомого аккаунта первая причина жалобы на спам")


def test_the_same_username_in_other_case_is_one_recipient(pool):
    from services import dm_engine

    _, cid, _ = _run(_seed(pool))
    assert _run(dm_engine._premark_dm_target(pool, cid, 1, 0, "Anna")) is True
    assert _run(dm_engine._premark_dm_target(pool, cid, 1, 0, "@anna")) is True
    assert _run(dm_engine._premark_dm_target(pool, cid, 1, 0, "bob")) is True
    n = _run(pool.fetchval("SELECT count(*) FROM dm_campaign_log WHERE campaign_id=$1", cid))
    assert n == 2
    # Снятие метки трогает только своего получателя.
    _run(dm_engine._unmark_dm_target(pool, cid, 0, "BOB"))
    left = _run(pool.fetch("SELECT username FROM dm_campaign_log WHERE campaign_id=$1", cid))
    assert [r["username"] for r in left] == ["Anna"]
    _run(dm_engine._settle_dm_target(pool, cid, 1, 0, "skip", "удалён", "anna"))
    st = _run(pool.fetchval("SELECT status FROM dm_campaign_log WHERE campaign_id=$1", cid))
    assert st == "skip"


def test_a_campaign_started_before_the_fix_does_not_write_the_first_people_again(pool, telegram):
    """Старая запись: одна строка «0» без username на всех, кто уже получил."""
    from services import dm_engine

    acc, cid, op_id = _run(_seed(pool))
    # Так писал прод до исправления: две попытки, одна строка на всех.
    _run(pool.execute(
        "INSERT INTO dm_campaign_log(campaign_id, account_id, tg_user_id, status) "
        "VALUES($1,$2,0,'sent')", cid, acc))
    _run(pool.execute("UPDATE dm_campaigns SET sent_count=2 WHERE id=$1", cid))
    _run(pool.execute(
        "INSERT INTO operation_audit(owner_id, operation_id, account_id, action, result) "
        "VALUES($1,$2,$3,'dm','sent'),($1,$2,$3,'dm','sent')", OWNER, op_id, acc))
    _run(dm_engine.run_campaign(pool, None, cid, op_id=op_id))
    assert telegram == NAMES[2:], (
        f"кампания, начатая до исправления, написала первым получателям снова: {telegram}")
    saved = _run(pool.fetchval("SELECT params->>$2 FROM dm_campaigns WHERE id=$1",
                               cid, dm_engine.LEGACY_USERNAME_KEY))
    assert saved == "2"
    total = _run(pool.fetchval("SELECT total_targets FROM dm_campaigns WHERE id=$1", cid))
    assert total == 5
    # И на следующем прогоне те же двое по-прежнему пропущены, а прочие — уже в журнале.
    telegram.clear()
    _run(dm_engine.run_campaign(pool, None, cid, op_id=op_id))
    assert telegram == []

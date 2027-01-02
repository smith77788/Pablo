"""Ban Weather видит, что делал аккаунт перед смертью, — на НАСТОЯЩЕМ Postgres.

ЧТО БЫЛО СЛОМАНО. Движок иммунитета (`services/immunity_engine.py`) на каждую
смерть аккаунта собирает окно «что этот аккаунт делал за 72 часа» и из него
строит сигнатуру смерти `op_mix|geo|warm|trust`. По доминирующему типу операции
в сигнатуре предохранитель на шторме блокирует ЭТОТ тип операции у владельца.

Окно читалось `WHERE operation_log.target = str(acc_id)`. Но в `target` журнал
пишет ЦЕЛЬ действия — ссылку на чат, юзернейм, «Имя · #id», — а аккаунт-
исполнитель лежит в отдельной колонке `acc_id` (schema_v396) и, для всех типов
операций с выбранными аккаунтами, в `operation_audit.account_id`. Поэтому окно
было ВСЕГДА пустым: op_mix = «idle», `op_type_from_signature` даёт None, и
`_arm_breaker` возвращал False на любом шторме. Предохранитель, выпущенный
3 сентября («Фаза 3 замыкает петлю»), не сработал ни разу. Тест индекса
(`test_operation_log_target_index_postgres.py`) сеял `target = (i % 1000)::text`
и повторял ту же ошибку, поэтому был зелёным.

Здесь журнал заполняется РОВНО так, как его пишут исполнители (цель — ссылка,
аккаунт — в acc_id; аудит операции — в operation_audit), и проверяется весь
путь: смена статуса → событие → сигнатура с типом операции → шторм →
предохранитель → отказ `operation_bus` в постановке того же типа.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py (нужен
INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN"
)

_OWNER = 991_740
_OTHER_OWNER = 991_741
_OP_BASE = 991_740_000

_LOOP = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
    return _LOOP.run_until_complete(coro)


async def _cleanup(p):
    for owner in (_OWNER, _OTHER_OWNER):
        ids = [r["id"] for r in await p.fetch(
            "SELECT id FROM tg_accounts WHERE owner_id=$1", owner)]
        if ids:
            await p.execute(
                "DELETE FROM account_status_events WHERE acc_id = ANY($1::bigint[])", ids)
            await p.execute(
                "DELETE FROM operation_audit WHERE account_id = ANY($1::bigint[])", ids)
        await p.execute("DELETE FROM tg_accounts WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM immunity_policy WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM immunity_signatures WHERE owner_id=$1", owner)
    await p.execute(
        "DELETE FROM operation_log WHERE op_id >= $1 AND op_id < $2",
        _OP_BASE, _OP_BASE + 1000)
    await p.execute(
        "DELETE FROM operation_queue WHERE id >= $1 AND id < $2",
        _OP_BASE, _OP_BASE + 1000)


@pytest.fixture
def pool():
    import asyncpg

    async def _make():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_make())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"нет Postgres по INFRAGRAM_TEST_DSN: {exc}")
    _run(_cleanup(p))
    yield p
    _run(_cleanup(p))
    _run(p.close())


async def _account(p, owner: int, n: int) -> int:
    return await p.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, acc_status, trust_score) "
        "VALUES($1, $2, $3, TRUE, 'active', 0.9) RETURNING id",
        owner, f"+7991{owner % 1000:03d}{n:04d}", f"s{owner}-{n}")


async def _op(p, op_id: int, owner: int, op_type: str) -> None:
    await p.execute(
        "INSERT INTO operation_queue(id, owner_id, op_type, status) VALUES($1,$2,$3,'done')",
        op_id, owner, op_type)


async def _join_like_writers(p, op_id: int, acc_id: int, links: int) -> None:
    """Строки журнала в той форме, в какой их пишет вступление
    (op_drivers/membership.py): цель — ссылка, исполнитель — acc_id."""
    await p.executemany(
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
        "VALUES($1,$2,$3,$4,$5,$6,$7)",
        [(op_id, i, f"https://t.me/chat_{op_id}_{i}",
          "error" if i % 4 == 0 else "ok", "вступил", acc_id,
          "flood_wait" if i % 4 == 0 else "ok")
         for i in range(links)])


def test_окно_активности_видит_действия_аккаунта_из_журнала(pool):
    from services import immunity_engine as ie

    async def go():
        acc = await _account(pool, _OWNER, 1)
        await _op(pool, _OP_BASE + 1, _OWNER, "bulk_join")
        await _join_like_writers(pool, _OP_BASE + 1, acc, 12)
        # Служебная строка (отказ аккаунту, выдача админки) — не действие
        # над целью и не сбой типа операции.
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
            "VALUES($1, 99, 'account_error', 'error', 'служебная', $2)", _OP_BASE + 1, acc)
        # Чужой аккаунт в той же операции — его строки в окно не попадают.
        other = await _account(pool, _OWNER, 2)
        await _join_like_writers(pool, _OP_BASE + 1, other, 30)
        at = await pool.fetchval("SELECT now() + INTERVAL '1 minute'")
        return await ie._gather_features(pool, acc, _OWNER, at)

    feats = _run(go())
    assert feats["op_counts"] == {"bulk_join": 12}, feats
    assert feats["actions_72h"] == 12
    assert feats["error_rate"] == pytest.approx(3 / 12)


def test_операция_без_исполнителя_в_журнале_видна_по_аудиту(pool):
    """Половина исполнителей не пишет acc_id в журнал целей (рассылка,
    каналы, боты). Но итог операции по каждому выбранному аккаунту ложится в
    operation_audit — его достаточно, чтобы тип операции попал в сигнатуру."""
    from services import immunity_engine as ie

    async def go():
        acc = await _account(pool, _OWNER, 3)
        await _op(pool, _OP_BASE + 2, _OWNER, "broadcast")
        # Журнал целей без исполнителя: так пишет рассылка.
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status, message) "
            "VALUES($1, 1, '@someone', 'ok', 'отправлено')", _OP_BASE + 2)
        await pool.execute(
            "INSERT INTO operation_audit(owner_id, operation_id, account_id, action, result) "
            "VALUES($1, $2, $3, 'broadcast', 'failed')", _OWNER, _OP_BASE + 2, acc)
        at = await pool.fetchval("SELECT now() + INTERVAL '1 minute'")
        return await ie._gather_features(pool, acc, _OWNER, at)

    feats = _run(go())
    assert feats["op_counts"] == {"broadcast": 1}, feats
    assert feats["error_rate"] == pytest.approx(1.0)


def test_окно_не_берёт_действия_старше_72_часов(pool):
    from services import immunity_engine as ie

    async def go():
        acc = await _account(pool, _OWNER, 4)
        await _op(pool, _OP_BASE + 3, _OWNER, "bulk_join")
        await _join_like_writers(pool, _OP_BASE + 3, acc, 5)
        await pool.execute(
            "UPDATE operation_log SET created_at = now() - INTERVAL '80 hours' "
            "WHERE op_id=$1", _OP_BASE + 3)
        at = await pool.fetchval("SELECT now()")
        return await ie._gather_features(pool, acc, _OWNER, at)

    feats = _run(go())
    assert feats["op_counts"] == {}, feats
    assert feats["actions_72h"] == 0


def test_выжившие_сравниваются_по_их_собственным_действиям(pool):
    from services import immunity_engine as ie

    async def go():
        for n, links in ((10, 4), (11, 6), (12, 8)):
            acc = await _account(pool, _OWNER, n)
            await _op(pool, _OP_BASE + n, _OWNER, "bulk_join")
            await _join_like_writers(pool, _OP_BASE + n, acc, links)
        return await ie._survivor_stats(pool, _OWNER, None)

    surv = _run(go())
    assert surv["median_actions_72h"] == pytest.approx(6.0), surv


def test_шторм_смертей_на_вступлении_взводит_предохранитель_и_bus_отказывает(pool, monkeypatch):
    """Весь путь петли: аккаунты вступали → спамблок → шторм →
    предохранитель на bulk_join у ЭТОГО владельца → submit отказывает.
    Другой тип операции и другой владелец не задеты."""
    from services import immunity_engine as ie
    from services import operation_bus

    monkeypatch.delenv("IMMUNITY_BREAKER", raising=False)

    async def go():
        dead = []
        for n in range(20, 24):
            acc = await _account(pool, _OWNER, n)
            await _op(pool, _OP_BASE + n, _OWNER, "bulk_join")
            await _join_like_writers(pool, _OP_BASE + n, acc, 10)
            dead.append(acc)
        # Живой хвост флота, чтобы доля выкошенных считалась честно.
        for n in range(40, 44):
            await _account(pool, _OWNER, n)
        # Чужой владелец с живыми аккаунтами — его не трогаем.
        await _account(pool, _OTHER_OWNER, 1)
        # Смерть так же, как её фиксирует продукт: смена acc_status → триггер.
        for acc in dead:
            await pool.execute(
                "UPDATE tg_accounts SET acc_status='spamblock' WHERE id=$1", acc)
        processed = await ie.run_once(pool)
        sigs = [r["signature"] for r in await pool.fetch(
            "SELECT signature FROM account_status_events WHERE acc_id = ANY($1::bigint[])",
            dead)]
        policy = await ie.check_policy(pool, _OWNER, "bulk_join")
        other_type = await ie.check_policy(pool, _OWNER, "broadcast")
        other_owner = await ie.check_policy(pool, _OTHER_OWNER, "bulk_join")
        blocked = None
        try:
            await operation_bus._enforce_immunity(pool, _OWNER, "bulk_join")
        except operation_bus.ImmunityBlockedError as exc:
            blocked = exc
        return processed, sigs, policy, other_type, other_owner, blocked

    processed, sigs, policy, other_type, other_owner, blocked = _run(go())
    assert processed >= 4
    assert sigs and all(s.startswith("bulk_join|") for s in sigs), sigs
    assert policy and policy["action"] == "block", policy
    assert "bulk_join" in policy["reason"]
    assert other_type is None
    assert other_owner is None
    assert blocked is not None, "operation_bus поставил тип операции, который убивает флот"

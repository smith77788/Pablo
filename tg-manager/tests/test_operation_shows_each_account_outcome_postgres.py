"""Экран операции говорит, КАКОЙ аккаунт сколько сделал и почему нет.

Жалоба из опроса владельца: проблемы начинаются на флоте от 15–20 аккаунтов,
и после неудачной операции непонятно, кто из них подвёл. Журнал целей знал
цель и исход, но не исполнителя. Теперь вступление и инвайт пишут в журнал
`acc_id` (schema_v396), а статус операции отдаёт по каждому исполнителю
итог: сделано, ошибок, последняя причина. Проверяется на живой базе: запрос
агрегата с FILTER и array_agg заглушка пула не проверила бы никак.
"""
from __future__ import annotations

import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой PostgreSQL")

OWNER = 990771
OTHER = 990772


async def _scenario(monkeypatch, *, repeat=False):
    from services import mini_app_api
    from services.mini_app_auth import make_token

    secret = "123456:synthetic-acc-outcome"
    monkeypatch.setenv("BOT_TOKEN", secret)
    async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
        await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])",
                           [OWNER, OTHER])
        await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                           [OWNER, OTHER])
        a1 = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, first_name)"
            " VALUES($1,'+70000000001','s','Анна') RETURNING id", OWNER)
        a2 = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, first_name)"
            " VALUES($1,'+70000000002','s','Борис') RETURNING id", OWNER)
        op = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id, op_type, status, total_items, done_items)"
            " VALUES($1,'mass_invite','done',6,6) RETURNING id", OWNER)
        rows = [(op, 1, "u1", "ok", "joined", a1), (op, 1, "u2", "ok", "joined", a1),
                (op, 1, "u3", "error", "PEER_FLOOD", a1),
                (op, 2, "u4", "error", "USER_PRIVACY", a2),
                (op, 2, "u5", "error", "Слишком много попыток", a2),
                # служебная цель не считается
                (op, 2, "promote", "error", "служебная", a2),
                # строка без исполнителя (другой исполнитель) — не в итоге
                (op, 3, "u6", "ok", "", None)]
        if repeat:
            rows += [
                (op, 4, "u3", "ok", "Выполнено во второй попытке", a1),
                (op, 5, "u3", "retry", "Информационная строка о повторе", a1),
                (op, 6, "u2", "error", "Последний подтверждённый отказ", a1),
                (op, 7, "u3", "error", "Другая попытка другим аккаунтом", a2),
                (op, 8, "u5", "success", "Исполнено", a2),
            ]
        await pool.executemany(
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id)"
            " VALUES($1,$2,$3,$4,$5,$6)", rows)
        app = web.Application()
        mini_app_api.setup_routes(app, pool)
        app.on_startup.clear()
        try:
            async with TestClient(TestServer(app)) as client:
                own = await client.get(
                    f"/api/miniapp/operation/{op}",
                    headers={"Authorization": f"Bearer {make_token(OWNER, secret)}"})
                foreign = await client.get(
                    f"/api/miniapp/operation/{op}",
                    headers={"Authorization": f"Bearer {make_token(OTHER, secret)}"})
                hdr = {"Authorization": f"Bearer {make_token(OWNER, secret)}"}
                by_acc = await client.get(
                    f"/api/miniapp/operation/{op}/log?acc={a2}", headers=hdr)
                whole = await client.get(f"/api/miniapp/operation/{op}/log", headers=hdr)
                logs = (await by_acc.json(), await whole.json())
                return a1, a2, own.status, await own.json(), foreign.status, logs
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)


def test_each_executor_has_its_outcome(monkeypatch):
    import asyncio

    loop = asyncio.new_event_loop()
    try:
        a1, a2, status, body, foreign, logs = loop.run_until_complete(_scenario(monkeypatch))
    finally:
        loop.close()
    assert status == 200, body
    ex = {e["id"]: e for e in body["executors"]}
    assert ex[a1]["outcome"] == {"ok": 2, "err": 1, "last_err": "PEER_FLOOD"}
    assert ex[a2]["outcome"]["ok"] == 0 and ex[a2]["outcome"]["err"] == 2, ex[a2]
    assert ex[a2]["outcome"]["last_err"] == "Слишком много попыток"
    # подвёл тот, у кого только ошибки — он первый
    assert body["executors"][0]["id"] == a2
    assert foreign in (403, 404), "чужая операция открылась"


    # Из итога исполнителя — к его строкам: срез журнала по аккаунту.
    by_acc, whole = logs
    assert by_acc["total"] == 3 and by_acc["acc"] == a2, by_acc
    assert {r["target"] for r in by_acc["logs"]} == {"u4", "u5", "promote"}
    assert all(r["acc_name"] == "Борис" for r in by_acc["logs"])
    assert whole["total"] == 7
    assert [r["acc_name"] for r in whole["logs"] if r["target"] == "u6"] == [None]


def test_executor_outcome_counts_latest_conclusive_event_per_account_and_target(monkeypatch):
    import asyncio

    a1, a2, status, body, foreign, (by_acc, whole) = asyncio.run(
        _scenario(monkeypatch, repeat=True))
    assert status == 200 and foreign in (403, 404)
    outcomes = {e["id"]: e["outcome"] for e in body["executors"]}
    assert outcomes[a1] == {"ok": 2, "err": 1, "last_err": "Последний подтверждённый отказ"}
    assert outcomes[a2] == {"ok": 1, "err": 2, "last_err": "Другая попытка другим аккаунтом"}
    # The full history remains available, including superseded evidence.
    assert whole["total"] == 12
    assert by_acc["total"] == 5
    assert sum(row["target"] == "u5" for row in by_acc["logs"]) == 2

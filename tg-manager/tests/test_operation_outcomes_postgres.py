"""R3 на живой базе: сводка и фильтр по коду итога в журнале и в CSV.

Старые строки без outcome получают код из status; сохранённый код сильнее.
"""
from __future__ import annotations

import asyncio
import csv
import io
import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
OWNER, OTHER = 9947891, 9947892
SECRET = "123:outcome-fixture"


async def _scenario(monkeypatch):
    from services.mini_app_api import setup_routes
    from services.mini_app_auth import make_token

    monkeypatch.setenv("BOT_TOKEN", SECRET)
    async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
        app = web.Application()
        setup_routes(app, pool)
        app.on_startup.clear()
        op = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status) "
            "VALUES($1,'mass_invite','done') RETURNING id", OWNER)
        foreign = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status) "
            "VALUES($1,'mass_invite','done') RETURNING id", OTHER)
        await pool.executemany(
            "INSERT INTO operation_log(op_id,step_num,target,status,message,outcome) "
            "VALUES($1,$2,$3,$4,$5,$6)", [
                (op, 1, "@ok1", "ok", "", "ok"),
                (op, 2, "@legacy_ok", "ok", "", None),
                (op, 3, "@gone", "error", "нет такого", "not_found"),
                (op, 4, "@closed", "error", "приватность", "privacy_restricted"),
                (op, 5, "@legacy_err", "error", "сеть", None),
                (op, 6, "@slow", "flood", "FloodWait 30", None),
                (op, 7, "", "info", "старт", None),
                (foreign, 1, "@foreign", "error", "", "not_found"),
            ])
        headers = {"Authorization": f"Bearer {make_token(OWNER, SECRET)}"}
        base = f"/api/miniapp/operation/{op}"
        try:
            async with TestClient(TestServer(app)) as client:
                async def get(path="/log", **params):
                    res = await client.get(base + path, params=params, headers=headers)
                    return res.status, res

                status, res = await get()
                body = await res.json()
                assert status == 200, body
                by_code = {o["code"]: o["n"] for o in body["outcomes"]}
                assert by_code == {"ok": 2, "not_found": 1, "privacy_restricted": 1,
                                   "flood_wait": 1, "error": 1}, body["outcomes"]
                # Порядок — справочника, и у каждого кода есть подпись.
                assert [o["code"] for o in body["outcomes"]][0] == "ok"
                assert all(o["label"] for o in body["outcomes"])
                info = [r for r in body["logs"] if r["status"] == "info"][0]
                assert info["outcome"] is None and info["outcome_label"] == ""
                legacy = [r for r in body["logs"] if r["target"] == "@legacy_err"][0]
                assert legacy["outcome"] == "error" and legacy["outcome_label"]

                status, res = await get(outcome="flood_wait,error")
                body = await res.json()
                assert status == 200
                assert [r["target"] for r in body["logs"]] == ["@legacy_err", "@slow"]
                assert body["outcome"] == ["flood_wait", "error"] and body["total"] == 2
                assert "@foreign" not in str(body)

                assert (await get(outcome="bogus"))[0] == 400

                status, res = await get("/log.csv", outcome="not_found,privacy_restricted")
                rows = list(csv.DictReader(io.StringIO((await res.text()).lstrip("﻿"))))
                assert status == 200
                # CSV защищает ячейки, начинающиеся с @, апострофом.
                assert [(r["Цель"].lstrip("'"), r["Код итога"]) for r in rows] == [
                    ("@gone", "not_found"), ("@closed", "privacy_restricted")]
                assert rows[0]["Итог"]
                assert (await get("/log.csv", outcome="bogus"))[0] == 400

                foreign_res = await client.get(f"/api/miniapp/operation/{foreign}/log",
                                               params={"outcome": "not_found"}, headers=headers)
                assert foreign_res.status == 404
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=ANY($1::bigint[])",
                               [OWNER, OTHER])


def test_outcome_summary_filter_and_csv(monkeypatch):
    asyncio.run(_scenario(monkeypatch))


_AGREEMENT_CASES = [
    ("error", "FloodWaitError: A wait of 30 seconds is required"),
    ("error", "публикация не прошла — Too Many Requests: retry after 7"),
    ("timeout", "не вышло: PEER_FLOOD"),
    ("error", "The user's privacy settings do not allow you to do this"),
    ("failed", "usernotmutualcontacterror"),
    ("error", 'No user has "abc" as username'),
    ("error", "UserDeactivatedError"),
    ("error", "USER_ALREADY_PARTICIPANT"),
    ("error", "UserKickedError"),
    ("error", "сеть"),
    ("error", None),
    ("weird", "FloodWait"),
    ("ok", "FloodWait"),
    ("info", "PEER_FLOOD"),
    ("", "PEER_FLOOD"),
    ("flood", "что угодно"),
]


def test_sql_and_python_read_the_error_text_the_same_way():
    """Регулярные выражения Postgres и Python — разные движки: одна таблица
    шаблонов обязана давать на живой базе тот же код, что и classify_message."""
    from services import outcome_codes as oc

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            out = []
            for status, message in _AGREEMENT_CASES:
                got = await conn.fetchval(
                    f"SELECT {oc.sql_outcome()} FROM (SELECT NULL::text AS outcome, "
                    "$1::text AS status, $2::text AS message) AS t", status, message)
                out.append((status, message, got, oc.infer(status, message)))
            return out
        finally:
            await conn.close()

    for status, message, got, want in asyncio.run(run()):
        assert got == want, (status, message, got, want)

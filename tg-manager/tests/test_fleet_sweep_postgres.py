"""Единое обслуживание флота «сделать всё разом»: параллельно и без лишнего.

Один вызов POST /api/miniapp/fleet/sweep проходит по ботам, аккаунтам и
каналам сразу и возвращает общую сводку. Проверяем на живом Postgres:
  • режим проверки (delete=false) ничего не удаляет;
  • preview (delete=true, preview=true) считает, но не удаляет;
  • очистка скрывает бота с отозванным токеном и удаляет аккаунт с
    терминальным статусом; бот «не ответил» (unknown), живой бот, рабочий
    аккаунт и каналы остаются; чужое не трогается.

Живой Postgres обязателен: заглушка пула не проверит ни связывание
параметров UPDATE и DELETE, ни ограничения по владельцу.
"""
from __future__ import annotations

import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

OWNER = 7770005
OTHER = 8880006


async def _load_schema(conn) -> None:
    for f in ["schema.sql"] + sorted(
        glob.glob("schema_v*.sql"),
        key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1)),
    ):
        try:
            await conn.execute(open(f, encoding="utf-8").read())
        except Exception:
            pass


def test_sweep_checks_and_cleans_all_types(monkeypatch):
    import asyncio

    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import bot_api
    from services import mini_app_api

    monkeypatch.setattr(mini_app_api, "_get_uid",
                        lambda request: int(request.headers["X-Uid"])
                        if request.headers.get("X-Uid") else None)
    from database import db as _db

    async def _noop(*a, **k):
        return None
    monkeypatch.setattr(_db, "record_manual_action", _noop)

    def _status_for(token: str) -> str:
        if "dead" in token:
            return bot_api.BOT_DEAD
        if "unknown" in token:
            return bot_api.BOT_UNKNOWN
        return bot_api.BOT_ALIVE

    rotate = None

    async def _fake_batch(session, tokens):
        if rotate is not None:
            await rotate()
        return [_status_for(t) for t in tokens]
    monkeypatch.setattr(bot_api, "batch_check_alive", _fake_batch)

    async def go():
        nonlocal rotate
        conn = await asyncpg.connect(DSN)
        await _load_schema(conn)
        await conn.close()
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await pool.execute("DELETE FROM managed_bots WHERE added_by = ANY($1::bigint[])", [OWNER, OTHER])
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
            await pool.execute("DELETE FROM managed_channels WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])

            # Номера аккаунтов — вне диапазона, который успевает набрать
            # последовательность tg_accounts.id в общей базе части CI: соседний
            # файл, вставляющий аккаунты без явного id, иначе занимал 501 раньше
            # этого теста (UniqueViolation tg_accounts_pkey).
            # Боты владельца: жив, мёртв, не ответил. Плюс чужой мёртвый.
            for bid, tok, owner in [
                (301, "t_alive_301", OWNER), (302, "t_dead_302", OWNER),
                (303, "t_unknown_303", OWNER), (304, "t_dead_304", OWNER),
                (401, "t_dead_401", OTHER)]:
                await pool.execute(
                    "INSERT INTO managed_bots(bot_id, token, username, is_active, added_by) "
                    "VALUES($1,$2,$3,TRUE,$4)", bid, tok, f"b{bid}", owner)
            await pool.execute("INSERT INTO bot_users(bot_id,user_id) VALUES(302,602)")
            # Аккаунты владельца: рабочий, забанен и деактивирован (LOST —
            # удалять), кулдаун и session_expired (восстановимо — НЕ удалять).
            # Плюс чужой забаненный. Проверяем, что session_expired переживает
            # очистку: сессия переподключается, выбрасывать его нельзя.
            for aid, status, owner in [
                (1900099501, "active", OWNER), (1900099502, "banned", OWNER),
                (1900099503, "deactivated", OWNER), (1900099504, "cooldown", OWNER),
                (1900099505, "session_expired", OWNER), (1900099601, "banned", OTHER)]:
                await pool.execute(
                    "INSERT INTO tg_accounts(id, owner_id, phone, session_str, acc_status) "
                    "VALUES($1,$2,$3,$4,$5)", aid, owner, f"+79{aid}", "sess", status)
            # Каналы владельца — для счёта. Один из них Telegram заблокировал:
            # проход обязан это сказать, а не писать «проверка скоро» рядом с
            # каналом, который уже не участвует ни в автопостинге, ни в
            # рассылках.
            for cid in (701, 702):
                await pool.execute(
                    "INSERT INTO managed_channels(owner_id, acc_id, channel_id) VALUES($1,$2,$3)",
                    OWNER, 1, cid)
            await pool.execute(
                "UPDATE managed_channels SET tg_blocked_at=now() "
                "WHERE owner_id=$1 AND channel_id=$2", OWNER, 702)

            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                hdr = {"X-Uid": str(OWNER)}

                # 1) Проверка: считает, не удаляет.
                r = await client.post("/api/miniapp/fleet/sweep", headers=hdr,
                                      json={"delete": False})
                assert r.status == 200, await r.text()
                d = await r.json()
                assert d["bots"]["total"] == 4 and d["bots"]["dead"] == 2, d["bots"]
                assert d["bots"]["alive"] == 1 and d["bots"]["unknown"] == 1, d["bots"]
                assert d["accounts"]["dead"] == 2, d["accounts"]   # banned + session_expired
                assert d["channels"]["total"] == 2, d["channels"]
                assert d["channels"]["blocked"] == 1, (
                    f"проход молчит о заблокированных каналах: {d['channels']}")
                # Удалять их проход не должен: отметка снимается сама, когда
                # Telegram снимает блокировку.
                assert d["channels"]["dead"] == 0 and not d["channels"]["dead_ids"]
                assert d["deleted"] is False and d["deleted_total"] == 0
                assert await pool.fetchval(
                    "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1", OWNER) == 4

                # 2) Preview: та же сводка, но ничего не удалено.
                r = await client.post("/api/miniapp/fleet/sweep", headers=hdr,
                                      json={"delete": True, "preview": True})
                d = await r.json()
                assert d["preview"] is True and d["deleted"] is False
                assert d["dead_total"] == 4, d   # 2 бота + 2 аккаунта (LOST)
                assert "t_dead" not in str(d)
                assert await pool.fetchval(
                    "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1", OWNER) == 5

                async def rotate_token():
                    assert await _db.replace_bot_token(pool, OWNER, 304, "t_alive_rotated_304")

                # Автоочистка проверяет снимок ещё раз при записи.
                rotate = rotate_token
                r = await client.post("/api/miniapp/fleet/sweep", headers=hdr,
                                      json={"delete": True, "preview": False})
                rotate = None
                d = await r.json()
                assert d["deleted"] is True, d
                assert d["bots"]["deleted"] == 1 and d["accounts"]["deleted"] == 2, d
                assert d["deleted_total"] == 3, d

                assert d["bots"]["changed_since_check"] == 1
                bots_left = {r["bot_id"] for r in await pool.fetch(
                    "SELECT bot_id FROM managed_bots WHERE added_by=$1 AND deleted_at IS NULL", OWNER)}
                assert bots_left == {301, 303, 304}
                assert await pool.fetchval("SELECT count(*) FROM bot_users WHERE bot_id=302") == 1
                assert await pool.fetchval("SELECT NOT is_active FROM managed_bots WHERE bot_id=302")
                accs_left = {r["id"] for r in await pool.fetch(
                    "SELECT id FROM tg_accounts WHERE owner_id=$1", OWNER)}
                # 1900099501 рабочий, 1900099504 кулдаун, 1900099505 session_expired — все восстановимы.
                assert accs_left == {1900099501, 1900099504, 1900099505}, f"удалён не тот аккаунт: {accs_left}"

                # Чужое не тронуто.
                assert await pool.fetchval("SELECT COUNT(*) FROM managed_bots WHERE bot_id=401") == 1
                assert await pool.fetchval("SELECT COUNT(*) FROM tg_accounts WHERE id=1900099601") == 1

                # 4) Повтор удаления идемпотентен: мёртвых больше нет.
                r = await client.post("/api/miniapp/fleet/sweep", headers=hdr,
                                      json={"delete": True, "preview": False})
                d = await r.json()
                assert d["deleted_total"] == 0, d
            finally:
                await client.close()

            await pool.execute("DELETE FROM managed_bots WHERE added_by = ANY($1::bigint[])", [OWNER, OTHER])
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
            await pool.execute("DELETE FROM managed_channels WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
        finally:
            await pool.close()

    asyncio.run(go())


def test_the_card_says_what_is_blocked():
    """Карточка прохода обязана назвать заблокированные каналы числом.

    Строка «📡 Каналы: N · проверка доступности скоро» молчала о каналах,
    про которые ответ уже есть: их заблокировал Telegram, и они не
    участвуют ни в автопостинге, ни в рассылках. Ноль и «не знаю» здесь
    разные вещи: без колонки сервер отдаёт null, и число не выдумывается.
    """
    from tests.miniapp_source import js_function

    src = js_function("_fleetSweepHtml")
    assert "c.blocked" in src, "карточка прохода не показывает блокировки каналов"
    assert "c.blocked === 0" in src, (
        "«не знаю» (null) и «заблокированных нет» (0) слиплись в одну строку")
    assert "очистка их не трогает" in src, (
        "не сказано главное: заблокированные каналы проход не удаляет")

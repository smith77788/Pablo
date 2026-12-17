"""Кнопка «Скачать tdata» — сквозной путь на живой базе.

Настоящие: Postgres, маршрут мини-аппа, код Infragram (owner_guard) и сеанс
владельца, шифрование сессии в tg_accounts, журнал operation_audit, сборка
архива и его разбор нативным читателем tdata. Бот документ не отправляет
(токен в тесте синтетический, сети нет) — значит проверяется запасной путь:
архив приходит в ответе, ровно как увидел бы владелец при сбое бота.
"""
from __future__ import annotations

import base64
import io
import os
import zipfile
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_accounts, mini_app_api
from services.mini_app_auth import make_token

OWNER, STRANGER = 9718901, 9718902
KEY = "synthetic-tdata-export-signing-key"
AUTH_KEY = bytes((i * 7) % 256 for i in range(256))


def _meta():
    from services import owner_sessions as osess
    ua = "Phone tdata"
    return {"ua": ua, "fp": osess.device_fp(ua), "label": osess.device_label(ua),
            "ip": "198.51.100.10", "country": "UA"}


@pytest.mark.asyncio
async def test_export_tdata_is_gated_audited_paused_and_opens(monkeypatch, tmp_path):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import owner_guard as og
    from services import owner_sessions as osess
    from services.tdata_converter import _build_string_session, convert_tdata
    from services.token_vault import encrypt_token

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: KEY)
    session = _build_string_session(2, "149.154.167.51", 443, AUTH_KEY)

    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        async def _clean():
            for t in ("owner_guard", "owner_sessions", "tg_accounts", "operation_audit"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])",
                                   [OWNER, STRANGER])
        await _clean()
        try:
            acc = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id, is_active) "
                "VALUES($1, '+380501112233', $2, 7012345678, TRUE) RETURNING id",
                OWNER, encrypt_token(session))
            foreign = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES($1, '+380509999999', $2, 1) RETURNING id",
                STRANGER, encrypt_token(session))
            sid = await osess.open_session(pool, OWNER, "telegram", _meta(), notify=False)
            hdr = {"Authorization": f"Bearer {make_token(OWNER, KEY, sid=sid)}"}

            app = web.Application()
            mini_app_accounts.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as c:
                url = f"/api/miniapp/account/{acc}/action/export_tdata"
                # 1) Кода нет — отказ и запись в журнал.
                async with c.post(url, headers=hdr, json={}) as r:
                    assert r.status == 403 and (await r.json())["need_pin_setup"]
                # 2) Код есть, сеанс не подтверждён — снова отказ.
                assert (await og.set_pin(pool, OWNER, "4821"))["ok"]
                async with c.post(url, headers=hdr, json={}) as r:
                    assert r.status == 403 and (await r.json())["need_pin"]
                # 3) Чужой аккаунт — «не найден», а не чужой ключ.
                assert (await og.verify_and_confirm(pool, OWNER, sid, "4821"))["ok"]
                async with c.post(f"/api/miniapp/account/{foreign}/action/export_tdata",
                                  headers=hdr, json={}) as r:
                    assert r.status == 404
                # 4) Подтверждённый сеанс — архив.
                async with c.post(url, headers=hdr, json={"pause": True}) as r:
                    assert r.status == 200
                    rep = await r.json()
            assert rep["ok"] and rep["paused"] and rep["sent"] is False
            assert rep["filename"] == "tdata_380501112233.zip"
            zipfile.ZipFile(io.BytesIO(base64.b64decode(rep["zip_b64"]))).extractall(tmp_path)
            got = convert_tdata(str(tmp_path / "tdata"))
            assert [(g["dc_id"], g["user_id"]) for g in got] == [(2, 7012345678)]
            raw = base64.urlsafe_b64decode(got[0]["session_str"][1:] + "==")
            assert raw[7:] == AUTH_KEY, "в архиве не тот ключ авторизации"

            assert await pool.fetchval(
                "SELECT is_active FROM tg_accounts WHERE id=$1", acc) is False, \
                "аккаунт не поставлен на паузу: один ключ с двух адресов будет отозван"
            audit = await pool.fetch(
                "SELECT result FROM operation_audit WHERE owner_id=$1 AND action='tdata_export' "
                "ORDER BY id", OWNER)
            assert [a["result"] for a in audit] == ["denied", "denied", "success"]
        finally:
            await _clean()

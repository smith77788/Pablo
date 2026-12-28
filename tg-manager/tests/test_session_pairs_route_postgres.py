"""ZIP пар «.session + .json» через мини-апп — до строки в tg_accounts.

Настоящие: Postgres, маршрут `/account/add/session_file`, разбор multipart,
сохранение через `upsert_tg_account` с шифрованием. Подменён только Telegram
(клиент-заглушка): сети в тесте нет.
"""
from __future__ import annotations

import io
import json
import os
import zipfile
from urllib.parse import urlsplit

import aiohttp
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import account_manager as am
from services import mini_app_accounts
from services.mini_app_auth import make_token
from tests.test_session_json_pairs import JSON, _FakeClient, pyrogram_session, telethon_session

OWNER = 9718951
KEY = "synthetic-session-pairs-key"


@pytest.mark.asyncio
async def test_zip_of_pairs_lands_with_the_sellers_device_and_2fa(monkeypatch, tmp_path):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import mini_app_api
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: KEY)
    monkeypatch.setenv("TG_API_POOL", "")

    users = iter([(7101, "79990001101"), (7102, "79990001102")])

    def fake_make_client(session_string, device=None, *a, **k):
        uid, phone = next(users)
        client = _FakeClient()

        class Me:
            id, first_name, username = uid, "Тест", ""
        Me.phone = phone

        async def get_me():
            return Me()
        client.get_me = get_me
        return client
    monkeypatch.setattr(am, "_make_client", fake_make_client)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.session", telethon_session(tmp_path))
        z.writestr("a.json", json.dumps(JSON))
        z.writestr("b.session", pyrogram_session(tmp_path))
        z.writestr("b.json", json.dumps({**JSON, "device": "Pixel 7", "twoFA": ""}))

    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
        try:
            app = web.Application()
            mini_app_accounts.setup_routes(app, pool)
            hdr = {"Authorization": f"Bearer {make_token(OWNER, KEY)}"}
            async with TestClient(TestServer(app)) as c:
                form = aiohttp.FormData()
                form.add_field("file", buf.getvalue(), filename="pairs.zip",
                               content_type="application/zip")
                async with c.post("/api/miniapp/account/add/session_file",
                                  headers=hdr, data=form) as r:
                    body = await r.json()
                    assert r.status == 200, body
                assert body["added"] == 2 and body["found"] == 2 and not body["errors"]
                assert body["errors_total"] == 0
            # Мастер добавления ставит метку и проверку по списку — в ответе
            # должны быть ВСЕ добавленные, а не только первый.
            ids = await pool.fetch("SELECT id FROM tg_accounts WHERE owner_id=$1", OWNER)
            assert sorted(body["account_ids"]) == sorted(r["id"] for r in ids)
            assert body["account_id"] == body["account_ids"][0]
            rows = await pool.fetch(
                "SELECT device_model, system_version, app_version, lang_code, "
                "system_lang_code, twofa_enc IS NOT NULL AS has_2fa, tg_user_id "
                "FROM tg_accounts WHERE owner_id=$1 ORDER BY device_model", OWNER)
            got = {r["device_model"]: dict(r) for r in rows}
            assert set(got) == {"Pixel 7", "Samsung SM-G991B"}
            s = got["Samsung SM-G991B"]
            assert (s["system_version"], s["app_version"], s["lang_code"],
                    s["system_lang_code"]) == ("SDK 33", "10.14.5 (4750)", "ru", "ru-ru")
            assert s["has_2fa"] and not got["Pixel 7"]["has_2fa"]
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
            # Подключение аккаунта само ставит синхронизацию контактов и бизнес-бота
            # (services/account_connected): не оставлять их исполнителю чужого теста.
            await pool.execute(
                "DELETE FROM operation_queue WHERE owner_id=$1 AND op_type = ANY($2::text[])",
                OWNER, ["contacts_push", "business_bot_connect"])

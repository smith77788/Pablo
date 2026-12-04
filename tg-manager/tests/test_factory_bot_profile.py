import os
from unittest.mock import AsyncMock

import aiohttp
import asyncpg
import pytest
from services import factory_bot_profile as profile

_BOT_ID = 8001
_OWNER_ID = 9001
_OTHER_OWNER_ID = 9002
_TOKEN = f"{_BOT_ID}:fixture"
_ECOSYSTEM_ID = 4001
_TEST_DSN = os.getenv("INFRAGRAM_TEST_DSN")


class Catalog:
    def __init__(self, token=_TOKEN, link=True):
        self.token = token
        self.link = link
        self.calls = []

    async def fetchval(self, sql, *params):
        if sql.lstrip().startswith("SELECT token"):
            self.calls.append(("bot", params))
            assert "added_by=$1" in sql and "bot_id=$2" in sql
            assert "is_active" in sql and "deleted_at IS NULL" in sql
            return self.token
        self.calls.append(("ecosystem", params))
        assert "e.owner_id=$1" in sql and "b.added_by=e.owner_id" in sql
        assert "b.bot_id=$2" in sql and "e.id=$3" in sql
        return self.link


@pytest.fixture
def api(monkeypatch):
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    description = AsyncMock(return_value={"ok": True})
    short = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(profile.aiohttp, "ClientSession", Session)
    async def call(session, token, method, **values):
        handler = {"setMyDescription": description, "setMyShortDescription": short}[method]
        assert len(values) == 1
        return await handler(session, token, next(iter(values.values())))

    monkeypatch.setattr(profile.bot_api, "_call", call)
    return description, short


@pytest.mark.asyncio
async def test_settings_keep_same_variation_on_retry_and_respect_output_limits(api):
    pool = Catalog()
    settings = {
        "description": "{Альфа|Бета} " + "т" * 520,
        "short_description": "{{Один|Два}} " + "х" * 125,
        "ecosystem_id": str(_ECOSYSTEM_ID),
        "name": "Существующее имя не меняем",
    }
    for _ in range(2):
        assert await profile.apply_factory_bot_profile(pool, _OWNER_ID, _BOT_ID, _TOKEN, settings, 4) == []
    description, short = api
    for calls, limit, variants in (
        (description.await_args_list, 512, {"Альфа", "Бета"}),
        (short.await_args_list, 120, {"Один", "Два"}),
    ):
        first, second = [call.args[2] for call in calls]
        assert first == second and len(first) == limit and first.split()[0] in variants
        assert all(call.args[1] == _TOKEN for call in calls)
        assert description.await_args_list[0].args[0] is short.await_args_list[0].args[0]
    assert pool.calls == [
        ("bot", (_OWNER_ID, _BOT_ID)),
        ("ecosystem", (_OWNER_ID, _BOT_ID, _ECOSYSTEM_ID)),
    ] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, f"{_BOT_ID}:old", "ENC:damaged"])
async def test_missing_foreign_or_unmatched_bot_has_no_side_effects(api, stored, monkeypatch):
    pool = Catalog(token=stored)
    monkeypatch.setattr(profile, "decrypt_token", lambda value: value)
    warnings = await profile.apply_factory_bot_profile(
        pool, _OWNER_ID, _BOT_ID, _TOKEN,
        {"short_description": "Новое", "ecosystem_id": _ECOSYSTEM_ID}, 0,
    )
    assert warnings == ["Настройки не применены: не подтверждён свой активный бот."]
    assert pool.calls == [("bot", (_OWNER_ID, _BOT_ID))]
    for setter in api:
        setter.assert_not_awaited()


@pytest.mark.asyncio
async def test_catalog_token_is_decrypted_but_cannot_be_substituted(api, monkeypatch):
    from services.token_vault import encrypt_token

    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "local-fixture-transport-key")
    pool = Catalog(token=encrypt_token(_TOKEN))
    description, short = api
    warning = await profile.apply_factory_bot_profile(
        pool, _OWNER_ID, _BOT_ID, "7001:fixture", {"description": "Не записывать"}, 0,
    )
    assert warning and not pool.calls
    description.assert_not_awaited()

    assert await profile.apply_factory_bot_profile(
        pool, _OWNER_ID, _BOT_ID, _TOKEN, {"description": "Профиль"}, 0,
    ) == []
    assert description.await_args.args[1:] == (_TOKEN, "Профиль")
    short.assert_not_awaited()


@pytest.mark.asyncio
async def test_warnings_are_partial_and_never_expose_credentials(api):
    pool = Catalog(link=False)
    description, short = api
    description.side_effect = aiohttp.ClientConnectionError(f"https://invalid.example/bot{_TOKEN}/setMyDescription")
    warnings = await profile.apply_factory_bot_profile(
        pool, _OWNER_ID, _BOT_ID, _TOKEN,
        {"description": "Новое", "short_description": "Второе", "ecosystem_id": 42}, 0,
    )
    assert warnings == [
        "Описание не подтверждено Telegram.",
        "Не удалось привязать бота к выбранной экосистеме.",
    ]
    assert _TOKEN not in " ".join(warnings)
    short.assert_awaited_once()
    assert pool.calls[-1] == ("ecosystem", (_OWNER_ID, _BOT_ID, 42))


@pytest.mark.asyncio
async def test_flood_response_stops_profile_requests_but_keeps_safe_database_link(api):
    pool = Catalog()
    description, short = api
    description.return_value = {"ok": False, "error_code": 429}
    warnings = await profile.apply_factory_bot_profile(
        pool, _OWNER_ID, _BOT_ID, _TOKEN,
        {"description": "Новое", "short_description": "Второе", "ecosystem_id": _ECOSYSTEM_ID}, 0,
    )
    assert warnings == [
        "Описание не применено: действует ограничение Telegram.",
        "Краткое описание не отправлено: действует ограничение Telegram.",
    ]
    short.assert_not_awaited()
    assert pool.calls[-1] == ("ecosystem", (_OWNER_ID, _BOT_ID, _ECOSYSTEM_ID))


@pytest.mark.asyncio
async def test_blank_settings_are_a_noop_and_invalid_values_do_not_clear_profile(api):
    pool = Catalog()
    assert await profile.apply_factory_bot_profile(pool, _OWNER_ID, _BOT_ID, _TOKEN, {}, 1) == []
    assert not pool.calls
    warnings = await profile.apply_factory_bot_profile(
        pool, _OWNER_ID, _BOT_ID, _TOKEN,
        {"description": " ", "short_description": 22, "ecosystem_id": 1 << 65}, 0,
    )
    assert warnings == [
        "Краткое описание не применено: неверный шаблон.",
        "Не удалось привязать бота к выбранной экосистеме.",
    ]
    assert pool.calls == [("bot", (_OWNER_ID, _BOT_ID))]
    for setter in api:
        setter.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.skipif(not _TEST_DSN, reason="Нужен тестовый PostgreSQL")
async def test_ownership_and_idempotent_binding_are_enforced_by_real_postgresql(api):
    conn = await asyncpg.connect(_TEST_DSN)
    try:
        async with conn.transaction():
            await conn.execute("""
                CREATE TEMP TABLE managed_bots (bot_id BIGINT PRIMARY KEY,
                    added_by BIGINT NOT NULL, token TEXT NOT NULL, is_active BOOLEAN,
                    deleted_at TIMESTAMPTZ) ON COMMIT DROP;
                CREATE TEMP TABLE ecosystems (id BIGINT PRIMARY KEY, owner_id BIGINT)
                    ON COMMIT DROP;
                CREATE TEMP TABLE ecosystem_members (ecosystem_id BIGINT, owner_id BIGINT,
                    object_type TEXT, object_id BIGINT, role TEXT DEFAULT 'member',
                    PRIMARY KEY (ecosystem_id, object_type, object_id)) ON COMMIT DROP;
            """)
            await conn.execute(
                "INSERT INTO managed_bots VALUES($1,$2,$3,TRUE,NULL)", _BOT_ID, _OWNER_ID, _TOKEN,
            )
            await conn.execute(
                "INSERT INTO ecosystems VALUES ($1,$2),($3,$4)",
                _ECOSYSTEM_ID, _OWNER_ID, _ECOSYSTEM_ID + 1, _OTHER_OWNER_ID,
            )
            for attempt in range(2):
                assert await profile.apply_factory_bot_profile(
                    conn, _OWNER_ID, _BOT_ID, _TOKEN, {"ecosystem_id": _ECOSYSTEM_ID}, 0,
                ) == []
                if not attempt:
                    await conn.execute("UPDATE ecosystem_members SET role='operator'")
            warning = await profile.apply_factory_bot_profile(
                conn, _OWNER_ID, _BOT_ID, _TOKEN, {"ecosystem_id": _ECOSYSTEM_ID + 1}, 0,
            )
            assert warning == ["Не удалось привязать бота к выбранной экосистеме."]
            warning = await profile.apply_factory_bot_profile(
                conn, _OTHER_OWNER_ID, _BOT_ID, _TOKEN, {"ecosystem_id": _ECOSYSTEM_ID + 1}, 0,
            )
            assert warning == ["Настройки не применены: не подтверждён свой активный бот."]
            assert [tuple(row) for row in await conn.fetch(
                "SELECT ecosystem_id,owner_id,object_type,object_id,role FROM ecosystem_members",
            )] == [(_ECOSYSTEM_ID, _OWNER_ID, "bot", _BOT_ID, "operator")]
            for setter in api:
                setter.assert_not_awaited()
    finally:
        await conn.close()

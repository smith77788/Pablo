"""Хранилище «Модератора чатов» по живому Postgres (register/settings/warns)."""
from __future__ import annotations

import asyncio
import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

OWNER = 993401
CHAT = -1001234567890
_LOOP = None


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
        for f in ["schema.sql"] + sorted(
                glob.glob("schema_v*.sql"),
                key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1))):
            try:
                await conn.execute(open(f, encoding="utf-8").read())
            except Exception:
                pass
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_boot())
    except Exception as exc:
        pytest.skip(f"Postgres недоступен: {str(exc)[:120]}")
    yield p
    _run(p.close())
    global _LOOP
    if _LOOP is not None and not _LOOP.is_closed():
        _LOOP.close()


def _clean(pool):
    _run(pool.execute("DELETE FROM guard_chats WHERE owner_id=$1", OWNER))
    _run(pool.execute("DELETE FROM guard_warnings WHERE chat_id=$1", CHAT))


def test_register_activate_and_defaults(pool):
    from services import chat_guard as cg
    _clean(pool)
    rec = _run(cg.register_chat(pool, OWNER, CHAT, title="Мой чат", username="mychat"))
    assert rec["is_active"] is True
    assert rec["settings"]["clean_service"] is True   # дефолты влиты
    # is_guarded возвращает активный чат
    g = _run(cg.is_guarded(pool, CHAT))
    assert g and g["chat_id"] == CHAT
    # список для оператора
    lst = _run(cg.list_chats(pool, OWNER))
    assert any(c["chat_id"] == CHAT for c in lst)


def test_reregister_preserves_settings(pool):
    from services import chat_guard as cg
    _clean(pool)
    _run(cg.register_chat(pool, OWNER, CHAT, title="T"))
    _run(cg.set_setting(pool, CHAT, "antispam_links", True))
    _run(cg.deactivate_chat(pool, CHAT))
    assert _run(cg.is_guarded(pool, CHAT)) is None      # снят с охраны
    # повторная выдача админки: реактивирует, НЕ сбрасывая настройку
    rec = _run(cg.register_chat(pool, OWNER, CHAT, title="T2"))
    assert rec["is_active"] is True
    assert rec["settings"]["antispam_links"] is True
    assert rec["title"] == "T2"


def test_toggle_and_set_setting(pool):
    from services import chat_guard as cg
    _clean(pool)
    _run(cg.register_chat(pool, OWNER, CHAT))
    s = _run(cg.toggle_setting(pool, CHAT, "clean_join"))
    assert s["clean_join"] is False           # был True → инвертирован
    s = _run(cg.toggle_setting(pool, CHAT, "clean_join"))
    assert s["clean_join"] is True            # обратно
    s = _run(cg.set_setting(pool, CHAT, "welcome_text", "Привет, {name}!"))
    assert s["welcome_text"] == "Привет, {name}!"
    # неизвестный ключ — ошибка
    with pytest.raises(ValueError):
        _run(cg.set_setting(pool, CHAT, "nope", 1))


def test_warnings_flow(pool):
    from services import chat_guard as cg
    _clean(pool)
    _run(cg.register_chat(pool, OWNER, CHAT))
    assert _run(cg.get_warnings(pool, CHAT, 555)) == 0
    assert _run(cg.add_warning(pool, CHAT, 555)) == 1
    assert _run(cg.add_warning(pool, CHAT, 555)) == 2
    assert _run(cg.get_warnings(pool, CHAT, 555)) == 2
    _run(cg.reset_warnings(pool, CHAT, 555))
    assert _run(cg.get_warnings(pool, CHAT, 555)) == 0
    # счётчики раздельны по пользователям
    _run(cg.add_warning(pool, CHAT, 777))
    assert _run(cg.get_warnings(pool, CHAT, 777)) == 1
    assert _run(cg.get_warnings(pool, CHAT, 555)) == 0


def test_cleanup_snapshot_is_chat_scoped_and_ignores_stale_warnings(pool):
    from services import chat_guard as cg

    async def check():
        async with pool.acquire() as conn:
            async with conn.transaction():
                exact, other = -1006543212450, -1006543212451
                # Тест САМ СЕБЯ травил: транзакция при успехе коммитится, то
                # есть строки оставались в базе, и ВТОРОЙ прогон на той же
                # базе падал на `guard_warnings_pkey`. Проходил он ровно один
                # раз — на свежей базе, — а дальше выглядел как поломка кода.
                await conn.execute(
                    "DELETE FROM guard_warnings WHERE chat_id = ANY($1::bigint[])",
                    [exact, other],
                )
                await conn.execute(
                    """INSERT INTO guard_warnings(chat_id, user_id, warns, updated_at)
                       VALUES ($1, 10, 1, now()), ($1, 11, 3, now()),
                              ($1, 12, 9, now() - interval '31 days'), ($2, 13, 8, now())""",
                    exact, other,
                )
                assert await cg.cleanup_warning_snapshot(conn, exact) == [
                    {"user_id": 11, "warns": 3},
                ]
    _run(check())


def _drop(pool, *chats):
    for chat in chats:
        _run(pool.execute("DELETE FROM guard_chats WHERE chat_id=$1", chat))


def test_owner_is_filled_once_and_never_taken(pool):
    """Самолечение и анонимный админ заводят чат без владельца; первый же
    известный человек, выдавший админку, становится владельцем, а следующий
    чужой — нет."""
    from services import chat_guard as cg
    _drop(pool, CHAT)
    _run(cg.register_chat(pool, 0, CHAT, title="T"))
    assert _run(cg.get_chat(pool, CHAT))["owner_id"] == 0
    _run(cg.register_chat(pool, OWNER, CHAT))
    assert _run(cg.get_chat(pool, CHAT))["owner_id"] == OWNER
    _run(cg.register_chat(pool, OWNER + 1, CHAT))
    assert _run(cg.get_chat(pool, CHAT))["owner_id"] == OWNER
    _drop(pool, CHAT)
    # Строка, записанная раньше на @GroupAnonymousBot, тоже получает владельца.
    _run(cg.register_chat(pool, cg.ANON_ADMIN_ID, CHAT))
    _run(cg.register_chat(pool, OWNER, CHAT))
    assert _run(cg.get_chat(pool, CHAT))["owner_id"] == OWNER
    _drop(pool, CHAT)


def test_supergroup_migration_keeps_settings_and_owner(pool):
    from services import chat_guard as cg
    old, new = -4001234567, -1004001234567
    _drop(pool, old, new)
    _run(cg.register_chat(pool, OWNER, old, title="Группа"))
    _run(cg.set_setting(pool, old, "captcha", True))
    # Самолечение уже завело новую строку без владельца — её дополняем.
    _run(cg.register_chat(pool, 0, new))
    assert _run(cg.migrate_chat(pool, old, new)) is True
    moved = _run(cg.get_chat(pool, new))
    assert moved["owner_id"] == OWNER and moved["settings"]["captcha"] is True
    assert moved["is_active"] is True and moved["title"]
    assert _run(cg.get_chat(pool, old)) is None       # мёртвой строки в списке нет
    assert _run(cg.migrate_chat(pool, -4009999999, -1004009999999)) is False
    _drop(pool, old, new)


def test_preset_writes_several_keys_at_once(pool):
    from services import chat_guard as cg
    from services import guard_welcome as gw
    _drop(pool, CHAT)
    _run(cg.register_chat(pool, OWNER, CHAT))
    _run(cg.set_setting(pool, CHAT, "stopwords", ["казино"]))
    s = _run(gw.apply_preset(pool, CHAT, "strict"))
    stored = _run(cg.get_chat(pool, CHAT))["settings"]
    assert stored == s and gw.preset_of(stored) == "strict"
    assert stored["stopwords"] == ["казино"]
    _drop(pool, CHAT)

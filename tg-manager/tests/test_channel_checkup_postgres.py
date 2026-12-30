"""Разбор канала по @имени на настоящем Postgres: лимит, повтор, посты, «веди канал сам».

Заглушены только страница Telegram и ИИ. Без INFRAGRAM_TEST_DSN файл пропускается.
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from services import channel_admin as ca
from services import channel_checkup as cc

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

USER, FRIEND, CID = 990543, 990544, 1543001
_LOOP = asyncio.new_event_loop()
_TABLES = (("channel_checkups", "user_id"), ("va_channel_admin", "owner_id"),
           ("managed_channels", "owner_id"), ("operation_queue", "owner_id"),
           ("tg_accounts", "owner_id"), ("platform_users", "user_id"))


def _run(coro):
    return _LOOP.run_until_complete(coro)


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))

    async def me(self):
        return SimpleNamespace(username="infragram_bot")


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def boot():
        conn = await asyncpg.connect(DSN)
        for f in ["schema.sql"] + sorted(glob.glob("schema_v*.sql"),
                                         key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1))):
            try:
                await conn.execute(open(f, encoding="utf-8").read())
            except Exception:
                pass
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    p = _run(boot())
    yield p
    _run(p.close())


@pytest.fixture(autouse=True)
def clean(pool, monkeypatch):
    async def wipe():
        await pool.execute("DELETE FROM platform_referrals WHERE referred_id=$1", FRIEND)
        for table, col in _TABLES:
            await pool.execute(f"DELETE FROM {table} WHERE {col} = ANY($1::bigint[])", [USER, FRIEND])

    _run(wipe())
    reads = []

    async def read(username):
        reads.append(username)
        now = datetime.now(timezone.utc)
        return {"title": "Мебель", "about": "Мебель на заказ @boss", "username": username,
                "members_count": 900, "recent": [
                    {"id": 50 - i, "date": now - timedelta(days=i + 1), "views": 100,
                     "text": f"Как выбрать стол номер {i}?"} for i in range(12)]}

    monkeypatch.setattr(cc, "read", read)
    yield reads
    _run(wipe())


def _ai(result):
    async def complete(system, user):
        if isinstance(result, Exception):
            raise result
        if system == ca._SYSTEM_PROFILE:
            return json.dumps({"topic": "Мебель на заказ", "audience": "семьи", "tone": "спокойный",
                               "pillars": [{"name": "Советы", "weight": 1}]}, ensure_ascii=False)
        return result
    return complete


POSTS = json.dumps({"posts": [
    "Стол из дуба служит дольше, если раз в год пройтись по нему маслом.",
    "Шкаф до потолка вмещает больше и не копит пыль сверху."]}, ensure_ascii=False)


async def _account(pool, uid=USER):
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
        "VALUES($1, 'fixture:checkup', 'synthetic', TRUE) RETURNING id", uid)


async def _channel(pool, acc_id):
    await pool.execute("INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username) "
                       "VALUES($1,$2,$3,'Мебель','Shop_Mebel')", USER, acc_id, CID)


def test_repeat_is_instant_and_daily_limit_is_explained(pool, clean, monkeypatch):
    first = _run(cc.make(pool, USER, "@Shop_Mebel"))
    again = _run(cc.make(pool, USER, "https://t.me/shop_mebel"))
    assert first["id"] == again["id"] and clean == ["Shop_Mebel"]
    monkeypatch.setattr(cc, "DAILY_LIMIT", 1)
    with pytest.raises(cc.CheckupError, match="За сутки"):
        _run(cc.make(pool, USER, "@other_shop"))
    assert _run(cc.make(pool, FRIEND, "@other_shop"))["user_id"] == FRIEND


def test_checkup_is_private_to_its_owner_but_opens_by_link(pool):
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    assert _run(cc.get(pool, c["id"], FRIEND)) is None
    assert _run(cc.shared(pool, c["token"]))["id"] == c["id"]


def test_busy_ai_is_finished_in_background_without_losing_attempts(pool):
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    assert _run(cc.posts(pool, c, complete=_ai(ca.AiBusy("лимит")))) == ("pending", [])
    row = _run(pool.fetchrow("SELECT attempts, next_try_at > now() AS later FROM channel_checkups WHERE id=$1",
                             c["id"]))
    assert (row["attempts"], row["later"]) == (0, True)


def test_tick_sends_posts_once(pool, monkeypatch):
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    _run(pool.execute("UPDATE channel_checkups SET next_try_at=now() - interval '1 minute' WHERE id=$1", c["id"]))
    monkeypatch.setattr(ca, "_default_complete", lambda: _ai(POSTS))
    bot = _Bot()
    _run(cc.tick(pool, bot))
    _run(cc.tick(pool, bot))
    assert len(bot.sent) == 4 and {m[0] for m in bot.sent} == {USER}   # заголовок, 2 поста, что дальше
    assert bot.sent[-1][2]["reply_markup"].inline_keyboard[0][0].callback_data == f"ckp:admin:{c['id']}"
    # Параллельный вызов, начатый раньше, второй раз посты не отправляет.
    assert _run(cc.posts(pool, c, complete=_ai(POSTS))) == ("taken", [])


def test_broken_ai_stops_after_a_few_attempts(pool):
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    results = [_run(cc.posts(pool, c, complete=_ai(ca.ChannelAdminError("сбой"))))[0]
               for _ in range(cc._MAX_ATTEMPTS)]
    assert results == ["pending"] * (cc._MAX_ATTEMPTS - 1) + ["failed"]


def test_admin_starts_at_once_when_the_channel_is_already_here(pool):
    _run(_channel(pool, _run(_account(pool))))
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    assert _run(cc.want_admin(pool, c)) == ("working", CID)
    admin = _run(ca.get_admin(pool, USER, CID))
    assert admin["enabled"] and admin["publish_mode"] == "auto"
    assert _run(cc.want_admin(pool, c)) == ("working", CID)


def test_admin_starts_by_itself_after_the_account_is_connected(pool):
    """Нажал кнопку без аккаунта → подключил аккаунт → дальше всё без человека."""
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    assert _run(cc.want_admin(pool, c)) == ("need_account", None)
    bot = _Bot()
    _run(cc.tick(pool, bot))
    ops = "SELECT count(*) FROM operation_queue WHERE owner_id=$1 AND op_type='channel_import_all'"
    assert _run(pool.fetchval(ops, USER)) == 0 and not bot.sent
    acc_id = _run(_account(pool))
    _run(cc.tick(pool, bot))
    asked = _run(pool.fetchval("SELECT import_asked_at FROM channel_checkups WHERE id=$1", c["id"]))
    assert asked is not None
    _run(_channel(pool, acc_id))
    assert _run(cc.tick(pool, bot))["installed"] == 1
    assert _run(cc.tick(pool, bot))["installed"] == 0
    assert _run(ca.get_admin(pool, USER, CID))["enabled"]
    assert len(bot.sent) == 1 and "Берусь за канал" in bot.sent[0][1]


def test_second_press_does_not_start_a_second_search(pool, monkeypatch):
    from services import operation_bus
    calls = []

    async def submit(*a, **kw):
        calls.append(a[2])

    monkeypatch.setattr(operation_bus, "submit", submit)
    _run(_account(pool))
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    assert [_run(cc.want_admin(pool, c))[0] for _ in range(2)] == ["searching", "searching"]
    assert calls == ["channel_import_all"]


def test_shared_link_shows_the_checkup_and_credits_the_sharer(pool, monkeypatch):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from bot.handlers import admin as admin_handler
    from bot.handlers import channel_checkup as door
    from bot.utils import fresh_step
    from database import db

    async def quiet(*a, **kw):
        return None

    monkeypatch.setattr(admin_handler, "notify_new_platform_user", quiet)
    _run(db.register_or_update_user(pool, USER, "owner", "Владелец"))
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    out = []

    async def answer(text, **kw):
        out.append(text)

    msg = SimpleNamespace(from_user=SimpleNamespace(id=FRIEND, username="friend", first_name="Друг"),
                          answer=answer, bot=_Bot())
    storage = MemoryStorage()
    state = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=FRIEND, user_id=FRIEND))

    def open_link(token):
        # A previous unrelated prompt must be discarded, not carried into this one.
        _run(state.update_data(obsolete=True, **{fresh_step.KEY: 1}))
        _run(door.open_shared(msg, SimpleNamespace(args=token), state, pool))
        assert _run(state.get_state()) == door.CheckupFSM.waiting.state
        data = _run(state.get_data())
        assert "obsolete" not in data and fresh_step.is_fresh(data)

    try:
        for _ in range(2):
            open_link("ck_" + c["token"])
        assert "Разбор канала «Мебель»" in out[0] and "@имя" in out[1]
        assert _run(pool.fetchval("SELECT count(*) FROM platform_referrals WHERE referrer_id=$1 AND referred_id=$2",
                                  USER, FRIEND)) == 1
        open_link("ck_nope")
        assert "уже удалён" in out[-1]
        assert _run(pool.fetchval("SELECT count(*) FROM platform_referrals WHERE referrer_id=$1 AND referred_id=$2",
                                  USER, FRIEND)) == 1
    finally:
        _run(storage.close())

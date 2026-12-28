"""Канал ведёт сам бот, без подключённого аккаунта — на настоящем Postgres.

Заглушены Telegram и страница канала. Без INFRAGRAM_TEST_DSN файл пропускается.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot.handlers import channel_checkup as door
from services import channel_admin as ca
from services import channel_checkup as cc
from services import va_bot_door as vb
from tests.test_channel_checkup_postgres import (  # noqa: F401 — фикстуры базы
    DSN, FRIEND, USER, _run, clean, pool)

pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

CID = 1543777
CHAT = vb.chat_id_of(CID)


class _Bot:
    def __init__(self, *, owner="creator", fail=None):
        self.id, self.owner, self.fail, self.sent = 1, owner, fail, []

    async def me(self):
        return SimpleNamespace(username="infragram_bot")

    async def get_chat(self, chat_id):
        return SimpleNamespace(title="Мебель", username="shop_mebel", description="О мебели")

    async def get_chat_member_count(self, chat_id):
        return 900

    async def get_chat_member(self, chat_id, user_id):
        return SimpleNamespace(status=self.owner)

    async def send_message(self, chat_id, text, **kw):
        if self.fail and chat_id == CHAT:
            raise self.fail
        self.sent.append((chat_id, text, kw))
        return SimpleNamespace(message_id=77)


@pytest.fixture(autouse=True)
def door_clean(pool, clean, monkeypatch):  # noqa: F811
    import config

    monkeypatch.setattr(config, "BOT_TOKEN", "1:test")

    async def wipe():
        for sql in ("DELETE FROM va_bot_channels WHERE channel_id=$1", "DELETE FROM managed_channels WHERE channel_id=$1"):
            await pool.execute(sql, CID)
        for table, col in (("subscription_trials", "owner_id"), ("subscriptions", "user_id")):
            await pool.execute(f"DELETE FROM {table} WHERE {col} = ANY($1::bigint[])", [USER, FRIEND])
        await pool.execute("DELETE FROM va_channel_posts WHERE owner_id=$1", USER)

    from bot.utils import subscription
    for uid in (USER, FRIEND):
        subscription.invalidate_plan_cache(uid)
    _run(wipe())
    yield
    _run(wipe())


def _event(status="administrator", can_post=True, uid=USER):
    return SimpleNamespace(
        chat=SimpleNamespace(id=CHAT, type="channel", title="Мебель", username="Shop_Mebel"),
        from_user=SimpleNamespace(id=uid),
        new_chat_member=SimpleNamespace(status=status, can_post_messages=can_post))


def _join(pool, bot, **kw):  # noqa: F811
    from aiogram.dispatcher.event.bases import SkipHandler
    try:
        _run(door.bot_in_channel(_event(**kw), bot, pool))
        return True
    except SkipHandler:
        return False


async def _op(pool):  # noqa: F811
    return await pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params) "
        "VALUES($1,'mass_publish','running','{}'::jsonb) RETURNING id", USER)


def test_ids_convert_both_ways():
    assert CHAT == -1000000000000 - CID and vb.channel_id_of(CHAT) == CID


def test_button_then_bot_in_channel_is_enough(pool):  # noqa: F811
    """Весь путь новичка: разбор → «Веди канал сам» → добавил бота → канал ведётся."""
    c = _run(cc.make(pool, USER, "@shop_mebel"))
    assert _run(cc.want_admin(pool, c))[0] == "need_account"
    bot = _Bot()
    assert _join(pool, bot)
    admin = _run(ca.get_admin(pool, USER, CID))
    assert admin["enabled"] and admin["publish_mode"] == "auto"
    assert [m[0] for m in bot.sent] == [USER] and "Берусь за канал" in bot.sent[0][1]
    # Пробный период открылся без аккаунта, поэтому публикация дойдёт до очереди.
    op_id = _run(ca.publish(pool, USER, CID, "Стол из дуба служит дольше.", "Советы", select_media=False))
    params = _run(pool.fetchval("SELECT params FROM operation_queue WHERE id=$1", op_id))
    params = json.loads(params) if isinstance(params, str) else params
    assert params["via_bot"] is True and params["channel_ids"] == [CID]


def test_without_request_nothing_is_started(pool):  # noqa: F811
    bot = _Bot()
    assert _join(pool, bot)
    assert _run(ca.get_admin(pool, USER, CID)) is None
    assert bot.sent[0][2]["reply_markup"].inline_keyboard[0][0].callback_data == f"ckp:lead:{CID}"
    assert _join(pool, bot) and len(bot.sent) == 1      # смена других прав молча


def test_bot_removed_or_without_posting_right_loses_the_channel(pool):  # noqa: F811
    bot = _Bot()
    for kw in ({"status": "left"}, {"can_post": False}):
        _join(pool, bot)
        assert _run(vb.ready(pool, USER, CID))
        assert _join(pool, bot, **kw) is False            # дальше решает общий обработчик
        assert not _run(vb.ready(pool, USER, CID))
    with pytest.raises(ca.ChannelAdminError):
        _run(ca.publish(pool, USER, CID, "Текст поста", "Советы", select_media=False))


def _executor(pool, bot, op_id, **extra):  # noqa: F811
    from services.op_drivers.broadcast import _exec_mass_publish
    return _run(_exec_mass_publish(pool, bot, op_id, USER, {
        "text": "Стол из дуба служит дольше.", "channel_ids": [CID], "account_ids": [],
        "via_bot": True, "pillar": "Советы", **extra}))


def test_executor_publishes_once_and_remembers_the_post(pool):  # noqa: F811
    bot = _Bot()
    _run(vb.connect(pool, USER, CHAT, "Мебель", "shop_mebel"))
    _run(vb.lead(pool, USER, CID))
    op_id = _run(_op(pool))
    assert _executor(pool, bot, op_id)["ok"] == 1
    assert _executor(pool, bot, op_id)["ok"] == 1         # повтор операции
    assert [m[0] for m in bot.sent] == [CHAT]
    assert _run(pool.fetchval("SELECT msg_id FROM va_channel_posts WHERE owner_id=$1 AND channel_key=$2",
                              USER, str(CID))) == 77


def test_person_removed_from_the_channel_cannot_publish(pool):  # noqa: F811
    bot = _Bot(owner="left")
    _run(vb.connect(pool, USER, CHAT, "Мебель", "shop_mebel"))
    res = _executor(pool, bot, _run(_op(pool)))
    assert res["ok"] == 0 and "больше не администратор" in res["summary"] and not bot.sent


def test_other_owner_cannot_publish_to_the_channel(pool):  # noqa: F811
    _run(vb.connect(pool, FRIEND, CHAT, "Мебель", "shop_mebel"))
    bot = _Bot()
    assert _executor(pool, bot, _run(_op(pool)))["ok"] == 0 and not bot.sent


def test_lost_connection_is_not_repeated_blindly(pool):  # noqa: F811
    from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
    from aiogram.methods import SendMessage
    m = SendMessage(chat_id=CHAT, text="x")
    _run(vb.connect(pool, USER, CHAT, "Мебель", "shop_mebel"))
    res = _executor(pool, _Bot(fail=TelegramNetworkError(method=m, message="сеть")), _run(_op(pool)))
    assert res["status"] == "done" and "Проверьте канал" in res["summary"]
    res = _executor(pool, _Bot(fail=TelegramRetryAfter(method=m, message="", retry_after=30)), _run(_op(pool)))
    assert (res["status"], res["defer_s"]) == ("requeue", 35)
    res = _executor(pool, _Bot(fail=TelegramForbiddenError(method=m, message="kicked")), _run(_op(pool)))
    assert "Добавьте его снова" in res["summary"] and not _run(vb.ready(pool, USER, CID))


def test_snapshot_reads_the_public_page(pool, monkeypatch):  # noqa: F811
    _run(vb.connect(pool, USER, CHAT, "Мебель", "shop_mebel"))
    snap = _run(vb.snapshot(pool, USER, CID, msg_ids=[50], recent_limit=5, bot=_Bot()))
    assert snap["members_count"] == 900 and len(snap["recent"]) == 5
    assert snap["by_id"] == {50: {"views": 100, "forwards": 0, "reactions": 0}}
    assert _run(vb.snapshot(pool, FRIEND, CID, bot=_Bot())) is None


def test_one_channel_opens_one_trial(pool, monkeypatch):  # noqa: F811
    from services import referral_guard, trial
    for uid in (USER, FRIEND):
        _run(vb.connect(pool, uid, CHAT, "Мебель", "shop_mebel"))
    assert _run(trial.maybe_grant(pool, USER)) is None      # без аккаунта и канала — как раньше
    monkeypatch.setattr(referral_guard, "bonus_allowed", lambda uid: False)
    assert _run(trial.maybe_grant(pool, USER, channel_id=CID)) is None
    monkeypatch.undo()
    assert _run(trial.maybe_grant(pool, USER, channel_id=CID)) > datetime.now(timezone.utc) + timedelta(days=1)
    assert _run(trial.maybe_grant(pool, FRIEND, channel_id=CID)) is None


def test_lead_keeps_the_channel_out_of_the_network_and_its_neighbours(pool):  # noqa: F811
    """«Веди канал сам» ведёт канал по его теме: без стратегии сети и взаимопиара соседей."""
    other = CID + 1
    _run(vb.connect(pool, USER, CHAT, "Мебель", "shop_mebel"))
    _run(vb.connect(pool, USER, vb.chat_id_of(other), "Трафик", "traffic_news"))
    try:
        _run(ca.install(pool, USER, other))             # сосед из сети: роль не выбрана
        _run(vb.lead(pool, USER, CID))
        admin = _run(ca.get_admin(pool, USER, CID))
        assert ca._business_obj(admin)["network_role"] == "independent"
        assert not ca.cross_promote_allowed(admin)
        # Соседу этот канал тоже не советуется, а сосед с невыбранной ролью остаётся в сети.
        assert [s["channel_id"] for s in _run(ca.cross_siblings(pool, USER, other))] == []
        _run(pool.execute("UPDATE va_channel_admin SET business='{}'::jsonb "
                          "WHERE owner_id=$1 AND channel_id=$2", USER, CID))
        assert [s["channel_id"] for s in _run(ca.cross_siblings(pool, USER, other))] == [CID]
    finally:
        for sql in ("DELETE FROM va_bot_channels WHERE channel_id=$1",
                    "DELETE FROM managed_channels WHERE channel_id=$1"):
            _run(pool.execute(sql, other))


# ── Бота добавили в канал до первого /start ──────────────────────────────────
# Прод 27.12.2026: «channel_checkup: сообщение о канале … не доставлено» —
# Forbidden: bot can't initiate conversation with a user. Канал подключался, но
# человек не видел ни сообщения, ни кнопки «Веди канал сам» — никогда.

class _NeverStarted(_Bot):
    async def send_message(self, chat_id, text, **kw):
        if chat_id == USER:
            raise RuntimeError("Forbidden: bot can't initiate conversation with a user")
        return await super().send_message(chat_id, text, **kw)


class _Msg:
    def __init__(self):
        self.from_user = SimpleNamespace(id=USER)
        self.answers = []

    async def answer(self, text, **kw):
        self.answers.append((text, kw))


def test_channel_added_before_start_is_shown_on_first_start(pool):  # noqa: F811
    assert _join(pool, _NeverStarted())
    assert [c["channel_id"] for c in _run(vb.unannounced(pool, USER))] == [CID]
    msg = _Msg()
    assert _run(door.announce_pending(msg, pool)) == 1
    text, kw = msg.answers[0]
    assert "Мебель" in text and "Пригласительные" not in text
    assert kw["reply_markup"].inline_keyboard[0][0].callback_data == f"ckp:lead:{CID}"
    # Показали один раз: следующий /start его не повторяет.
    again = _Msg()
    assert _run(door.announce_pending(again, pool)) == 0 and not again.answers


def test_delivered_note_is_not_repeated_on_start(pool):  # noqa: F811
    bot = _Bot()
    assert _join(pool, bot) and bot.sent
    assert _run(vb.unannounced(pool, USER)) == []


def test_readded_channel_is_announced_again(pool):  # noqa: F811
    _join(pool, _Bot())
    _join(pool, _Bot(), status="left")
    assert _join(pool, _NeverStarted())
    assert [c["channel_id"] for c in _run(vb.unannounced(pool, USER))] == [CID]

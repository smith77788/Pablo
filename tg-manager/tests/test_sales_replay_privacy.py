"""Actual entry points: private data and historical simulations are not real sales."""
import asyncio

from aiogram.types import Chat, Message, User, CallbackQuery
from datetime import datetime, timezone

from services import sales_replay as sr, bot_sales_persona as bsp, ai_gateway, sales_qc


def test_replay_refuses_before_database_history_or_model(monkeypatch):
    class Poison:
        def __getattribute__(self, name):
            raise AssertionError("private input read: " + name)

        def __iter__(self):
            raise AssertionError("private history traversed")

    async def forbidden(*args, **kwargs):
        raise AssertionError("private replay reached data or model")

    monkeypatch.setattr(bsp, "get_persona", forbidden)
    monkeypatch.setattr(bsp, "sandbox_reply", forbidden)
    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    assert asyncio.run(sr.check(Poison(), 1, 2, Poison(), 3, Poison(), Poison())) is None


def test_historical_replay_is_not_a_real_purchase_or_automatic_rejection():
    result = sales_qc.summary_text([
        {"kind":"lost","reason":"synthetic","client":"fixture","replay":"win"},
        {"kind":"lost","reason":"synthetic","client":"fixture","replay":"fail"},
    ], 2, 2)
    assert "симуляц" in result.lower()
    assert "клиент купил в" not in result and "я снял" not in result
    assert "сформировано: 2" in result


def test_knowledge_history_preview_is_private_and_does_not_show_raw_replay(monkeypatch):
    from bot.handlers import sales_knowledge as k
    from services import sales_curator as sc

    async def counts(*args):
        return {"faq":1,"gap":0}

    async def pending(*args, **kw):
        return [{"id":7,"kind":"faq","question":"synthetic question","answer":"synthetic answer",
            "source":"quality","persona":"fixture","replay":"win",
            "replay_before":"SYNTHETIC_PRIVATE_OLD","replay_after":"SYNTHETIC_PRIVATE_NEW"}]

    monkeypatch.setattr(sc, "counts", counts)
    monkeypatch.setattr(sc, "pending", pending)
    text, _ = asyncio.run(k._card(None, 1))
    assert "симуляц" in text.lower() and "не подтвержд" in text.lower()
    assert "SYNTHETIC_PRIVATE" not in text
    assert "купил" not in text


def test_registered_knowledge_router_rejects_group_and_cross_chat_receipts():
    from bot.handlers import sales_knowledge as k

    actor = User(id=1,is_bot=False,first_name="synthetic")
    bot = User(id=2,is_bot=True,first_name="synthetic bot")
    now = datetime.now(timezone.utc)

    def msg(chat_id, typ, sender):
        return Message(message_id=1,date=now,chat=Chat(id=chat_id,type=typ),from_user=sender,
                       text="/knowledge")

    async def check():
        for chat_id, typ, expected in ((1,"private",True),(-1001,"supergroup",False),(3,"private",False)):
            m = msg(chat_id, typ, actor)
            passed, _ = await k.router.message.check_root_filters(m)
            assert passed is expected
            c = CallbackQuery(id="synthetic",from_user=actor,chat_instance="x",
                              message=msg(chat_id,typ,bot),data="kbc:menu:0")
            passed, _ = await k.router.callback_query.check_root_filters(c)
            assert passed is expected

    asyncio.run(check())


def test_curator_notice_only_offers_private_owner_entry(monkeypatch):
    from services import sales_curator as sc, sales_desk, notify_topics
    attempts = []

    async def owners(*args):
        return [{"owner_id":41}]

    async def counts(*args):
        return {"faq":1,"gap":0}

    async def notified(*args):
        return None

    async def send(*args, **kwargs):
        attempts.append((args[3], kwargs.get("private_only")))
        return True

    monkeypatch.setattr(sales_desk, "_main_token", lambda: "synthetic")
    monkeypatch.setattr(sc, "owners_to_notify", owners)
    monkeypatch.setattr(sc, "counts", counts)
    monkeypatch.setattr(sc, "mark_notified", notified)
    monkeypatch.setattr(notify_topics, "send_api", send)
    assert asyncio.run(sc.notify_owners(None,None)) == 1
    assert attempts == [(41, True)]


def test_curator_card_handles_changed_candidate_list_without_preview(monkeypatch):
    from bot.handlers import sales_knowledge as k
    from services import sales_curator as sc
    async def counts(*args):
        return {"faq":1,"gap":0}
    async def pending(*args, **kwargs):
        return []
    monkeypatch.setattr(sc, "counts", counts)
    monkeypatch.setattr(sc, "pending", pending)
    text, markup = asyncio.run(k._card(None, 1))
    assert "обнов" in text.lower() and "новых знаний нет" not in text.lower()
    assert markup.inline_keyboard

"""Подсказка CRM читает переписку основного аккаунта и флота (20.12.2026).

Владелец: «читает диалоги из аккаунтов флота, но не читает диалоги основного
аккаунта, к которому Infragram привязан как бизнес-бот». Три причины:

* в журнал касаний «Стол лидов» пишет сообщения аккаунта-менеджера из флота
  («Ответ: …», «Сообщение: …»), и они уходили модели как касания, без
  пометки, где шёл разговор;

Поправка владельца в тот же день: «он должен читать и чаты флота тоже». Флот
вернулся в ленту — своей долей, чтобы не вытеснять основной аккаунт, и с
пометкой аккаунта у каждой реплики.
* общая лента get_thread обрезалась ПОСЛЕ слияния всех источников: сообщения
  флота вытесняли из неё Хранилище (переписку основного аккаунта);
* строку бизнес-подключения пишет только апдейт business_connection: если бот
  его пропустил, каждое сообщение основного аккаунта выбрасывалось молча.
"""
from __future__ import annotations

import asyncio
import pathlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as N

from services import crm_next_step as ns
from services import unified_inbox, vault_service

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


class _InboxPool:
    """Флот: 150 свежих сообщений; Хранилище: 20 более ранних."""

    def __init__(self):
        self.queries = []

    async def fetch(self, q, *a):
        self.queries.append(q)
        if "FROM inbox_messages" in q:
            return [{"account_id": 5, "msg_date": NOW - timedelta(minutes=i), "text_enc": f"флот {i}",
                     "peer_name": "", "peer_username": ""} for i in range(150)]
        if "FROM vault_messages" in q:
            return [{"direction": "in" if i % 2 else "out", "msg_date": NOW - timedelta(hours=5, minutes=i),
                     "text_enc": f"основной {i}", "peer_name": "Анна", "peer_username": "",
                     "media_type": None} for i in range(20)]
        return []


def _plain(monkeypatch):
    from services import contact_opt_out

    async def known_not_opted_out(*_a):
        return False

    monkeypatch.setattr(contact_opt_out, "is_opted_out", known_not_opted_out)
    monkeypatch.setattr(unified_inbox, "_decrypt", lambda enc: enc or "")


def test_fleet_crowded_the_main_account_out_of_the_shared_feed(monkeypatch):
    _plain(monkeypatch)
    pool = _InboxPool()
    mixed = asyncio.run(unified_inbox.get_thread(pool, 1, 42, limit=120))
    assert not any(m["source"] == "vault" for m in mixed["messages"]), "условие случая: флот вытеснил"
    own = asyncio.run(unified_inbox.get_thread(pool, 1, 42, limit=120,
                                               sources=("bot", "relay", "vault")))
    assert sum(m["source"] == "vault" for m in own["messages"]) == 20
    assert not any(m["source"] == "fleet" for m in own["messages"])


def test_own_sources_do_not_even_query_the_fleet_inbox(monkeypatch):
    _plain(monkeypatch)
    pool = _InboxPool()
    asyncio.run(unified_inbox.get_thread(pool, 1, 42, sources=("vault",)))
    # Лента: ни одного запроса за СООБЩЕНИЯМИ флота. Часы собеседника
    # (services/peer_night) читают из той же таблицы только даты, и лентой это
    # не является: ночь человека от выбора источников не зависит.
    feed = [q for q in pool.queries if "inbox_messages" in q and "text_enc" in q]
    assert not feed, feed
    assert any("vault_messages" in q for q in pool.queries)


def test_lead_desk_logs_are_not_mixed_into_owner_notes():
    acts = [{"activity_type": "message", "activity_label": "Сообщение",
             "description": "Ответ: да, интересно, сколько стоит?", "created_at": "2026-12-19"},
            {"activity_type": "message", "activity_label": "Сообщение",
             "description": "Сообщение: здравствуйте, это менеджер", "created_at": "2026-12-19"},
            {"activity_type": "note", "activity_label": "Заметка",
             "description": "Просил перезвонить после праздников", "created_at": "2026-12-18"}]
    assert [ns.fleet_log(a) for a in acts] == [True, True, False]
    _, user = ns.build_prompt({"name": "Анна", "crm": {"stage": "contact"}, "activity": acts}, NOW)
    assert "сколько стоит" not in user and "это менеджер" not in user
    assert "Просил перезвонить после праздников" in user
    # Переписки нет — модель предупреждена, что о тоне и ценах судить не по чему.
    assert "Переписки с клиентом нет" in user
    # А в ленту записи «Стола лидов» попадают — репликами с пометкой.
    desk = ns.desk_messages(acts)
    assert [(m["direction"], m["text"]) for m in desk] == [
        ("in", "да, интересно, сколько стоит?"), ("out", "здравствуйте, это менеджер")]
    t = ns.transcript(ns._by_time(desk + [{"at": "2026-12-19T10:00:00+00:00", "direction": "in",
                                            "text": "привет", "source": "vault"}]))
    assert "Клиент [Стол лидов]: да, интересно, сколько стоит?" in t
    assert "Клиент [основной аккаунт]: привет" in t
    # Ответ, который уже есть во входящих флота, не повторяется.
    fleet = [{"direction": "in", "text": "да, интересно, сколько стоит?", "source": "fleet"}]
    assert [m["direction"] for m in ns.desk_messages(acts, fleet)] == ["out"]


def test_card_says_what_it_read(monkeypatch):
    from services import ai_gateway, crm_aftercare, crm_promises, crm_repeat
    from services.contacts_hub import crm_engine

    _plain(monkeypatch)

    async def empty(*a, **k):
        return []

    async def none(*a, **k):
        return None

    async def lead(*a, **k):
        return {"stage": "lead"}

    seen = {}

    async def model(user, **kw):
        seen["user"] = user
        return '{"action": "Ответить", "brief": []}'

    class Pool(_InboxPool):
        async def fetchrow(self, q, *a):
            if "unified_contacts" in q and "telegram_user_id" in q and "id = $1" in q:
                return {"id": a[0], "first_name": "Анна", "last_name": None, "username": "anna",
                        "company": None, "notes": None, "telegram_user_id": 42}
            return None

    for name, fn in (("get_crm_data", lead), ("get_crm_activity", empty), ("get_stage_history", empty)):
        monkeypatch.setattr(crm_engine, name, fn)
    monkeypatch.setattr(crm_promises, "list_for_contact", empty)
    monkeypatch.setattr(crm_repeat, "for_contact", none)
    monkeypatch.setattr(crm_aftercare, "for_contact", none)
    async def chat(messages, **kw):          # шлюз: system + user → AiReply
        # Синтетический проверенный локальный маршрут, без внешнего провайдера.
        assert kw.get("local_only") is True
        text = await model(messages[-1]["content"], system=messages[0]["content"], **kw)
        return ai_gateway.AiReply(text=text, provider="local", providers=["local"])

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    monkeypatch.setattr(ns, "_cache", {})
    out = asyncio.run(ns.suggest(Pool(), 1, "00000000-0000-0000-0000-000000000001", now=NOW))
    assert out["read"] == {"bot": 0, "relay": 0, "vault": 20, "fleet": 40, "desk": 0}
    user = seen["user"]
    # Вся переписка основного аккаунта на месте, хотя флот свежее и его больше.
    assert all(f"[основной аккаунт]: основной {i}" in user for i in range(20))
    # Флот — своей долей: последние 12 реплик, с номером аккаунта.
    assert user.count("[аккаунт флота #5]") == ns._TRANSCRIPT_FLEET
    assert "флот 0" in user and "флот 11" in user and "флот 12" not in user
    assert "не путай, кто кому и где писал" in user
    js = (ROOT / "mini_app/screens/crm_clients.js").read_text(encoding="utf-8")
    assert "nextReadLine(s.read)" in js and "флот — " in js and "основной аккаунт — " in js


class _ConnPool:
    def __init__(self, exists=False):
        self.exists, self.written = exists, []

    async def fetchval(self, q, *a):
        return 1 if self.exists else None

    async def execute(self, q, *a):
        self.written.append(a)


def test_missing_connection_row_is_taken_from_telegram():
    calls = []

    async def get_business_connection(business_connection_id):
        calls.append(business_connection_id)
        return N(user=N(id=777), user_chat_id=777, is_enabled=True,
                 rights=N(can_reply=True, model_dump=lambda **k: {"can_reply": True}))

    bot = N(get_business_connection=get_business_connection)
    pool = _ConnPool()
    assert asyncio.run(vault_service.recover_connection(pool, bot, "c1")) is True
    assert calls == ["c1"] and pool.written[0][:5] == ("c1", 777, 777, True, True)
    # Строка есть (в том числе выключенная — это отзыв): Telegram не спрашиваем.
    calls.clear()
    assert asyncio.run(vault_service.recover_connection(_ConnPool(exists=True), bot, "c1")) is False
    assert calls == []


def test_recovery_failure_never_breaks_archiving():
    async def broken(**k):
        raise RuntimeError("Bad Request: business connection not found")

    pool = _ConnPool()
    assert asyncio.run(vault_service.recover_connection(
        pool, N(get_business_connection=broken), "c2")) is False
    assert pool.written == []
    assert asyncio.run(vault_service.recover_connection(pool, None, "c2")) is False


def test_business_handlers_pass_the_bot_for_recovery():
    src = (ROOT / "bot/handlers/business_vault.py").read_text(encoding="utf-8")
    assert src.count("vault.admit_business_event(pool, conn_id, bot)") == 3
    assert "vault.admit_business_event(pool, conn_id)" not in src

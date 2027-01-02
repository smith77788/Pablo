"""Карточка клиента читает переписку целиком (services/crm_next_step.py).

Случай владельца 19.12.2026: в разговоре мы назвали цены («не 26, а 52»,
«на треть», «за 70»), пытались найти вариант, не вышло, тепло попрощались.
Карточка же писала «нет информации о ценах», «клиент отказался» и
«уточнить потребности, предложить звонок». Причины: модели уходили 16
последних реплик без времени, стикер пропадал, а цифры и исход разговора
нигде не были посчитаны. Переписка ниже — синтетическая, по образцу того
разговора.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from services import crm_next_step as ns
from services import unified_inbox

NOW = datetime(2026, 12, 19, 4, 0, tzinfo=timezone.utc)
T0 = datetime(2026, 12, 19, 2, 40, tzinfo=timezone.utc)


def _dialog() -> list[dict]:
    rows = [
        ("in", "Здравствуйте, по вашей услуге вопрос"),
        ("out", "Добрый день, слушаю"),
        ("in", "Сколько выйдет на мой объём?"),
        ("out", "Обычно 26 за единицу"),
        ("in", "А если взять сразу больше?"),
        ("out", "Тогда посчитаю отдельно"),
        ("in", "Будет дешевле?"),
        ("out", "Да, будет не 26, а 52)"),
        ("out", "😂"),
        ("out", "Не очень, но всё же на треть)"),
        ("in", None),                                   # стикер без текста
        ("out", "Ладно, дайте пару минут, узнаю, что можно сделать, если получится — отпишусь"),
        ("in", "Окей"),
        ("out", "Если не отпишусь, значит без результата)"),
        ("in", "Спс"),
        ("out", "Да пока не за что)"),
        ("in", "Ну всё же"),
        ("out", "К сожалению, уже не выйдет( Даже за 70 не получилось бы, человек уже спит"),
        ("out", "В общем, при всём желании, но увы, сейчас никак)"),
        ("in", "Жаль, конечно, но ок"),
        ("out", "Согласен"),
        ("in", "Спасибо за обратную связь"),
        ("out", "Хорошего дня, на связи)"),
    ]
    out = []
    for i, (d, text) in enumerate(rows):
        m = {"at": (T0 + timedelta(minutes=i)).isoformat(), "direction": d,
             "text": text or "", "source": "vault", "channel": "Хранилище"}
        if text is None:
            m["media"] = "sticker"
        out.append(m)
    return out


# Ответ модели, который владелец увидел в карточке.
_BAD = ('{"action": "Уточнить потребности и предложить звонок", '
        '"why": "Клиент не проявил интерес к предложению", '
        '"message": "Привет! Есть вопросы по продукту? Готов обсудить детали.", '
        '"remind_days": 3, "brief": ["Клиент не заинтересован в текущем предложении", '
        '"Он проявил юмор, но отказался от сделки", "Нет информации о ценах или скидках", '
        '"Нужно уточнить его реальные потребности"]}')


def test_transcript_has_both_sides_times_and_the_sticker():
    t = ns.transcript(_dialog())
    assert "Мы: Да, будет не 26, а 52)" in t
    assert "Мы: К сожалению, уже не выйдет( Даже за 70" in t
    assert "Клиент: [стикер]" in t
    assert "19.12 02:46 Клиент: Будет дешевле?" in t
    assert t.rstrip().endswith("Мы: Хорошего дня, на связи)")
    # 23 реплики целиком — раньше уходили только 16 последних.
    assert "Сколько выйдет на мой объём?" in t


def test_long_dialog_is_cut_from_the_start_not_the_end():
    t = ns.transcript(_dialog(), chars=300)
    assert t.rstrip().endswith("Мы: Хорошего дня, на связи)")
    assert "Здравствуйте" not in t and len(t) <= 300


def test_facts_see_our_prices_and_a_warm_goodbye():
    f = ns.dialog_facts(_dialog())
    said = " ".join(p["text"] for p in f["prices"])
    assert "52" in said and "70" in said and "на треть" in said
    assert any(p["who"] == "Мы" for p in f["prices"]), "цены, названные нами, тоже факты"
    assert f["ended"] is True and f["regret"] is True and f["last_who"] == "Мы"


def test_thanks_alone_is_not_a_goodbye():
    msgs = [{"direction": "out", "text": "Счёт на 500"},
            {"direction": "in", "text": "Спасибо, оплачу завтра"}]
    assert ns.dialog_facts(msgs)["ended"] is False
    msgs.append({"direction": "in", "text": "Хорошего дня! А доставка когда?"})
    assert ns.dialog_facts(msgs)["ended"] is False, "клиент последним спросил — разговор открыт"


def test_brief_never_says_no_prices_when_prices_were_said():
    facts = ns.dialog_facts(_dialog())
    out = ns.guard_brief(ns.parse_step(_BAD)["brief"], facts)
    assert not any("Нет информации о ценах" in b for b in out)
    assert "52" in out[0] and "70" in out[0]
    # Строка о скидке как факт — не «цен не было», её не трогаем.
    kept = ns.guard_brief(["Без скидки не берёт", "Просил 52"], facts)
    assert kept == ["Без скидки не берёт", "Просил 52"]
    # В переписке денег не было — фактам модели верим как есть.
    assert ns.guard_brief(["Нет информации о ценах"], {"prices": []}) == ["Нет информации о ценах"]


def test_prompt_gives_the_model_prices_ending_and_outcome_rules():
    msgs = _dialog()
    ctx = {"name": "Анна", "crm": {"stage": "lead"}, "transcript": ns.transcript(msgs),
           "facts": ns.dialog_facts(msgs)}
    system, user = ns.build_prompt(ctx, NOW)
    assert "Цены в переписке" in user and "52" in user
    assert "Попрощались по-хорошему сегодня, сейчас не сложилось" in user
    assert "Мы: Да, будет не 26, а 52)" in user
    assert "никогда не пиши, что информации о ценах нет" in system
    assert "не дави" in system and "уточнить потребности" in system
    assert "чем закончился разговор" in system


def test_rules_without_ai_offer_a_friendly_return_not_clarifying_needs():
    msgs = _dialog()
    ctx = {"name": "Анна", "crm": {"stage": "lead", "last_interaction_at": NOW},
           "facts": ns.dialog_facts(msgs), "waiting": False}
    step = ns.rule_step(ctx, NOW)
    assert step["action"] == "Дружески напомнить о себе позже" and step["remind_days"] == 14
    brief = ns.rule_brief(ctx, NOW)
    assert any("52" in b for b in brief) and any("Попрощались по-хорошему" in b for b in brief)


def test_card_from_the_owner_case_end_to_end(monkeypatch):
    """gather → промпт → ответ модели → карточка, с подменой базы и ИИ."""
    from services import ai_gateway, crm_aftercare, crm_promises, crm_repeat
    from services.contacts_hub import crm_engine

    async def none(*a, **k):
        return None

    async def empty(*a, **k):
        return []

    async def thread(pool, owner_id, peer, limit=200, sources=None):
        assert limit >= 60 or sources == ("fleet",)
        fleet = {"at": T0.isoformat(), "direction": "in", "text": "ответ аккаунту флота",
                 "source": "fleet"}
        return {"messages": [fleet] + _dialog()}

    seen = {}

    async def model(user, **kw):
        seen["user"], seen["system"] = user, kw.get("system")
        return _BAD

    class Pool:
        async def fetchrow(self, q, *a):
            if "unified_contacts" not in q:
                return None                   # шаблонов шагов у владельца нет
            return {"id": a[0], "first_name": "Анна", "last_name": None, "username": "anna",
                    "company": None, "notes": None, "telegram_user_id": 42}

    async def lead(*a, **k):
        return {"stage": "lead"}          # как у клиента в карточке: «Лид»

    monkeypatch.setattr(crm_engine, "get_crm_data", lead)
    monkeypatch.setattr(ns, "_cache", {})
    monkeypatch.setattr(crm_engine, "get_crm_activity", empty)
    monkeypatch.setattr(crm_engine, "get_stage_history", empty)
    monkeypatch.setattr(crm_promises, "list_for_contact", empty)
    monkeypatch.setattr(crm_repeat, "for_contact", none)
    monkeypatch.setattr(crm_aftercare, "for_contact", none)
    monkeypatch.setattr(unified_inbox, "get_thread", thread)
    async def chat(messages, **kw):          # шлюз: system + user → AiReply
        # Синтетический проверенный локальный маршрут; внешнего запроса нет.
        assert kw.get("local_only") is True
        text = await model(messages[-1]["content"], system=messages[0]["content"], **kw)
        return ai_gateway.AiReply(text=text, provider="local", providers=["local"])

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", chat)

    out = asyncio.run(ns.suggest(Pool(), 7, "00000000-0000-0000-0000-000000000001", now=NOW))
    assert out["by"] == "model"
    assert "Сколько выйдет на мой объём?" in seen["user"], "до модели дошла не вся переписка"
    # Чат флота тоже читается (владелец 20.12), с пометкой аккаунта.
    assert "Клиент [аккаунт флота]: ответ аккаунту флота" in seen["user"]
    assert "Мы [основной аккаунт]: Да, будет не 26, а 52)" in seen["user"]
    assert "Попрощались по-хорошему" in seen["user"]
    assert not any("Нет информации о ценах" in b for b in out["brief"])
    assert any("52" in b for b in out["brief"])


def test_thread_feed_keeps_media_type_of_vault_messages():
    msgs = unified_inbox.merge_messages(
        vault=[{"msg_date": T0, "text": "", "direction": "in", "media_type": "sticker"}])
    assert msgs[0]["media"] == "sticker"


# Ещё три разговора, которые владелец прислал 19.12.2026 (синтетические, без
# настоящих адресов и номеров): клиент перевёл деньги и ждёт доставку; заказ с
# адресом, телефоном и реквизитами; новый клиент от друга.

def _msgs(rows):
    return [{"at": (T0 + timedelta(minutes=i)).isoformat(), "direction": d, "text": t,
             "source": "vault"} for i, (d, t) in enumerate(rows)]


def test_client_who_paid_is_not_a_cold_lead():
    msgs = _msgs([
        ("in", "Так. Мне надо в банкомат. Какая сумма?"),
        ("in", "Чтобы я сходил"),
        ("out", "29 вместе с доставкой"),
        ("in", "Перевел"),
        ("in", "Хорошо"),
        ("out", "Хорошо, напишешь"),
        ("out", "Постараюсь пока ускорить"),
        ("in", "Можно уже доставлять )"),
        ("in", "Хочется, конечно, в течение часа"),
        ("in", "Или раньше)"),
    ])
    f = ns.dialog_facts(msgs)
    assert f["paid"]["text"] == "Перевел"
    assert [p["text"] for p in f["prices"]][-1] == "29 вместе с доставкой"
    ctx = {"name": "Саша", "crm": {"stage": "lead"}, "facts": f, "waiting": True,
           "transcript": ns.transcript(msgs)}
    step = ns.rule_step(ctx, NOW)
    assert step["action"] == "Подтвердить оплату и время доставки"
    system, user = ns.build_prompt(ctx, NOW)
    assert "Клиент написал, что оплатил: «Перевел»" in user
    assert "оплатил или перевёл" in system
    # «А я скину» — обещание, а не оплата.
    assert ns.dialog_facts(_msgs([("in", "А я скину")]))["paid"] is None


def test_address_phone_and_requisites_are_not_prices():
    msgs = _msgs([
        ("in", "Привет, на связи?"),
        ("out", "Привет, да"),
        ("in", "Город, Тестовый проезд, 10к2 подъезд 3\n\nНомер: 80000000000\n\n2"),
        ("in", "Сколько по времени примерно?"),
        ("out", "Сейчас уточню по времени и дам карту"),
        ("out", "На протяжении часа +-"),
        ("out", "80000000001 Иван Банк 29 включая доставку"),
        ("in", "Отъеду пока, к этому времени подъеду, напишите если что 🙏"),
    ])
    f = ns.dialog_facts(msgs)
    assert [p["text"] for p in f["prices"]] == ["29 включая доставку"]
    brief = ns.rule_brief({"crm": {}, "facts": f}, NOW)
    joined = " ".join(brief)
    for leak in ("80000000000", "80000000001", "Тестовый", "Иван", "Банк"):
        assert leak not in joined, f"в карточку попало: {leak}"
    assert f["ended"] is False
    # Адрес сразу после вопроса о сумме — тоже не цена.
    f2 = ns.dialog_facts(_msgs([("in", "Какая сумма?"),
                                ("in", "Город, Тестовый проезд, 10к2 подъезд 3, номер 80000000000")]))
    assert [p["who"] for p in f2["prices"]] == ["Клиент"] and "Тестовый" not in str(f2["prices"])


def test_new_client_from_a_friend_gets_no_price_or_goodbye_noise():
    msgs = _msgs([
        ("in", "Здравствуйте, я правильно попал, это доставка?"),
        ("out", "Приветствую, да, правильно"),
        ("in", "Мне друг к вам посоветовал обратиться"),
        ("in", "😍😍, я в центре"),
        ("in", "Так это работает?"),
        ("out", "Буду рад помочь. С меню знакомы?"),
        ("in", "Нет"),
        ("out", "Указываете адрес, номер и количество. Оплата и встреча с курьером через указанное время"),
    ])
    f = ns.dialog_facts(msgs)
    assert f["prices"] == [] and f["paid"] is None and f["ended"] is False
    t = ns.transcript(msgs)
    assert "Клиент: Мне друг к вам посоветовал обратиться" in t and t.count("Мы:") == 3

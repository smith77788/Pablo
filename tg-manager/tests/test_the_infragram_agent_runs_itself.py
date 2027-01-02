"""Агент роста Infragram ведёт новичка сам: отвечает, дожимает не больше двух раз, отчитывается.

До него новичок, написавший в главный бот вопрос словами, не получал ничего, а
посты и дожим делались руками. services/platform_agent.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from services import platform_agent as pa

NOW = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)


# ── дожим ─────────────────────────────────────────────────────────────────────

def test_first_followup_waits_a_day_of_silence():
    assert pa.next_step(None, NOW - timedelta(hours=23), None, NOW) is None
    assert pa.next_step(None, NOW - timedelta(hours=25), None, NOW) == 1


def test_second_followup_only_if_the_first_got_no_answer():
    last_fu = NOW - timedelta(hours=73)
    assert pa.next_step(1, last_fu - timedelta(days=1), last_fu, NOW) == 2
    # Ответил на первое — разговор снова живой, второго нет.
    assert pa.next_step(1, last_fu + timedelta(hours=1), last_fu, NOW) is None
    # Рано: трое суток ещё не прошли.
    recent = NOW - timedelta(hours=10)
    assert pa.next_step(1, recent - timedelta(days=1), recent, NOW) is None


def test_never_more_than_two_and_never_to_old_dialogs():
    assert pa.next_step(2, NOW - timedelta(days=5), NOW - timedelta(days=4), NOW) is None
    assert pa.next_step(None, NOW - timedelta(days=11), None, NOW) is None


def test_variants_split_in_half_and_stay_put():
    assert [pa.variant_of(i) for i in range(4)] == ["a", "b", "a", "b"]
    assert pa.variant_of(7) == pa.variant_of(7)


@pytest.mark.parametrize("step,variant", [(1, "a"), (1, "b"), (2, "a"), (2, "b")])
def test_every_followup_offers_stop_and_true_numbers(step, variant):
    from config import PERIOD_DISCOUNTS
    from services import sales_repeat, tiers
    text, tier, months = pa.followup_text(step, variant)
    assert sales_repeat.STOP_HINT in text
    assert tier in tiers.TIERS and months in PERIOD_DISCOUNTS
    if (step, variant) == (1, "a"):
        assert f"{tiers.price_usd('pro')} $" in text
    if (step, variant) == (2, "b"):
        assert f"−{PERIOD_DISCOUNTS[3]}%" in text


# ── что агент знает и пишет ───────────────────────────────────────────────────

def test_facts_come_from_the_same_place_as_the_invoice(monkeypatch):
    from services import sub_pay_methods, tiers
    monkeypatch.setenv("PRICE_TIER_BUSINESS", "99")
    monkeypatch.setenv("TRIAL_DAYS", "0")
    facts = pa.product_facts()
    assert "99 $" in facts and tiers.cap_label("pro") in facts
    assert sub_pay_methods.label() in facts
    assert "Пробный" not in facts          # триал выключен — не обещаем


def test_manager_is_told_not_to_invent_and_to_hand_off():
    f = pa.persona_fields()
    assert f["can_take_orders"] is False and f["followup_enabled"] is False
    assert "не выдумывай" in f["guardrails"] and "передай человеку" in f["guardrails"]


def test_channel_settings_pass_the_administrators_own_validation():
    from services import channel_admin
    payload = pa.va_payload("MainBot")
    clean, errors = channel_admin.validate_settings(payload)
    assert errors == []
    assert clean["lead_contact"] == "https://t.me/MainBot?start=src-igcchannel"
    assert payload["publish_mode"] == "auto"
    # Владелец: «Посты на русском всегда».
    assert clean["lang"] == "ru"


def test_the_agent_is_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("PLATFORM_AGENT", raising=False)
    assert not pa.enabled()
    monkeypatch.setenv("PLATFORM_AGENT", "on")
    assert pa.enabled()
    monkeypatch.setenv("ADMIN_IDS", " 42, 7")
    assert pa.owner_id() == 42


class _Pool:
    def __init__(self, paid=None):
        self.paid = paid

    async def fetchval(self, *_a):
        return self.paid


def test_only_people_who_never_paid_get_the_salesperson(monkeypatch):
    monkeypatch.setenv("PLATFORM_AGENT", "on")
    monkeypatch.setenv("ADMIN_IDS", "1")
    assert asyncio.run(pa.eligible(_Pool(paid=None), 500))
    assert not asyncio.run(pa.eligible(_Pool(paid=1), 500))
    assert not asyncio.run(pa.eligible(_Pool(paid=None), 1))     # сам администратор
    monkeypatch.setenv("PLATFORM_AGENT", "off")
    assert not asyncio.run(pa.eligible(_Pool(paid=None), 500))


def test_a_customer_of_another_shop_is_left_to_that_shop():
    # Покупатель чужого магазина в главном боте не получает продажу подписки.
    assert asyncio.run(pa.customer_of_another_shop(_Pool(paid=1), 500, 10**15 + 6))
    assert not asyncio.run(pa.customer_of_another_shop(_Pool(paid=None), 500, 10**15 + 6))


# ── сторож и отчёт ────────────────────────────────────────────────────────────

def test_watchdog_sees_failing_and_silent_channels():
    rows = [
        {"channel_id": 1, "username": "Infragram_Info", "fail_streak": 3, "last_error": "нет прав",
         "last_post_at": NOW, "created_at": NOW},
        {"channel_id": 2, "username": "", "title": "Второй", "fail_streak": 0,
         "last_post_at": NOW - timedelta(hours=30), "created_at": NOW - timedelta(days=9)},
        {"channel_id": 3, "username": "ok", "fail_streak": 0,
         "last_post_at": NOW - timedelta(hours=2), "created_at": NOW},
    ]
    alerts = dict(pa.channel_alerts(rows, NOW))
    assert "нет прав" in alerts["va_fail:1"]
    assert "больше суток" in alerts["va_silent:2"]
    assert "va_silent:3" not in alerts and "va_fail:3" not in alerts


def test_ai_alert_only_when_most_calls_fail():
    assert pa.ai_alert(4, 0) is None            # мало данных
    assert pa.ai_alert(10, 6) is None
    assert "из 10" in pa.ai_alert(10, 2)


def test_report_shows_money_sources_and_ab():
    data = {"day": "04.01.2027",
            "funnel": {"paid_people": 2, "paid_usd": 58.0, "rows": [
                {"source": "d5", "kind": "менеджер продаж", "started": 0, "checkout": 3,
                 "paid": 2, "revenue_usd": 58.0},
                {"source": "-", "kind": "без метки", "started": 0, "checkout": 0, "paid": 0,
                 "revenue_usd": 0}]},
            "dialogs": {"new": 9, "handoff": 1},
            "followups": {"a": {"sent": 30, "paid": 3}, "b": {"sent": 30, "paid": 1}},
            "posts": {"count": 2, "views": 340}}
    data["advice"] = pa.advice(data)
    text = pa.render_report(data)
    assert "58.0 $" in text and "d5: 0 → 3 → 2" in text
    assert "вариант A: 30 → 3" in text and "340" in text
    assert "вариант A приносит больше" in text


def test_advice_points_at_the_weak_step():
    rows = [{"source": "cchannel", "kind": "канал", "started": 12, "checkout": 0,
             "paid": 0, "revenue_usd": 0}]
    assert "не доходят до оплаты" in pa.advice({"funnel": {"rows": rows}})
    assert "никто не пришёл" in pa.advice({"funnel": {"rows": []}, "posts": {"count": 3}})


def test_pay_buttons_become_link_rows():
    res = {"pay_buttons": [{"text": "💳 Оплатить «Про»", "url": "https://t.me/B?start=pay_pro_1m"}]}
    assert pa.reply_markup(res) == {"inline_keyboard": [[{"text": "💳 Оплатить «Про»",
                                                          "url": "https://t.me/B?start=pay_pro_1m"}]]}
    assert pa.reply_markup({}) is None


def test_the_tick_does_nothing_when_off(monkeypatch):
    monkeypatch.setenv("PLATFORM_AGENT", "off")
    assert asyncio.run(pa.tick(object(), object())) == {}


# ── путь по продукту и самый слабый шаг ──────────────────────────────────────

def test_weakest_step_is_named_only_with_enough_people():
    life = {"new_users": 40, "trials": 20, "activated": 4, "trials_ended": 3, "trials_paid": 0,
            "subs_ended": 0, "subs_renewed": 0}
    label, tip, rate = pa.weakest_step(life)
    # trial→paid 0/3 — людей мало, вывод по нему не делаем; слабее всех activated 4/20.
    assert label == "пробный период → первый результат" and rate == 0.2
    assert pa.weakest_step({"new_users": 3, "trials": 0}) is None


def test_advice_leads_with_the_weakest_step_of_the_week():
    data = {"lifecycle": {"new_users": 50, "trials": 5, "activated": 4},
            "funnel": {"rows": []}}
    text = pa.advice(data)
    assert text.startswith("Самый слабый шаг недели — «пришли → взяли пробный период» (10%)")
    lines = "\n".join(pa.render_lifecycle(data["lifecycle"]))
    assert "пришли → взяли пробный период: 50 → 5 (10%)" in lines


def test_admin_ids_are_read_in_order(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "5, x, 9 ,")
    assert pa.admin_ids() == [5, 9]


# ── канал платформы подключается сам ──────────────────────────────────────────

class _TgBot:
    def __init__(self, status="administrator", can_post=True, fail=False):
        self.status, self.can_post, self.fail = status, can_post, fail

    async def get_chat(self, ref):
        if self.fail:
            raise RuntimeError("chat not found")
        from types import SimpleNamespace
        return SimpleNamespace(id=-1001234, type="channel", title="Infragram", username="Infragram_Info")

    async def get_me(self):
        from types import SimpleNamespace
        return SimpleNamespace(id=42)

    async def get_chat_member(self, chat_id, user_id):
        from types import SimpleNamespace
        return SimpleNamespace(status=self.status, can_post_messages=self.can_post)


def test_the_agent_connects_its_channel_when_the_bot_is_already_admin(monkeypatch):
    # Прод 02.01.2027: бот стоял админом канала, а записи о канале не было —
    # агент каждые 10 минут писал «канал не подключён» и не публиковал.
    from services import va_bot_door
    connected = []

    async def _connect(pool, owner, chat_id, title, username):
        connected.append((owner, chat_id, username))
        return 1234

    async def _found(pool, owner, username):
        return {"owner_id": owner, "channel_id": 1234} if connected else None

    monkeypatch.setattr(va_bot_door, "connect", _connect)
    monkeypatch.setattr(pa, "_admin_channel", _found)
    ch = asyncio.run(pa._connect_channel_via_bot(None, _TgBot(), 7, "Infragram_Info"))
    assert ch == {"owner_id": 7, "channel_id": 1234}
    assert connected == [(7, -1001234, "Infragram_Info")]


def test_no_connection_without_the_right_to_post(monkeypatch):
    from services import va_bot_door

    async def _never(*a, **kw):
        raise AssertionError("канал без права публикации не подключаем")

    monkeypatch.setattr(va_bot_door, "connect", _never)
    assert asyncio.run(pa._connect_channel_via_bot(None, _TgBot(can_post=False), 7, "x")) is None
    assert asyncio.run(pa._connect_channel_via_bot(None, _TgBot(status="member"), 7, "x")) is None
    assert asyncio.run(pa._connect_channel_via_bot(None, _TgBot(fail=True), 7, "x")) is None
    assert asyncio.run(pa._connect_channel_via_bot(None, None, 7, "x")) is None

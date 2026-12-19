"""Гарантия ответа: напоминание владельцу, когда клиент ждёт дольше срока."""
from __future__ import annotations

import pathlib
from datetime import datetime, timedelta, timezone

from services import crm_reply_timer as T
from services import crm_settings

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def test_waited_reads_like_a_person():
    assert T.waited(NOW - timedelta(minutes=23), NOW) == "23 мин"
    assert T.waited(NOW - timedelta(minutes=65), NOW) == "1 ч 5 мин"
    assert T.waited(NOW - timedelta(hours=2), NOW) == "2 ч"


def test_text_longest_wait_first_and_escaped():
    assert T.nudge_text([], 15, NOW) is None
    items = [{"name": "Олег", "where": "Telegram", "at": NOW - timedelta(minutes=20)},
             {"name": "<Анна>", "where": "@shop", "at": NOW - timedelta(minutes=50)}]
    t = T.nudge_text(items, 15, NOW)
    assert t.startswith("⏱ <b>Ждут ответа: 2, ваш срок — 15 мин</b>")
    assert t.index("&lt;Анна&gt;") < t.index("Олег") and "— 50 мин" in t
    one = T.nudge_text(items[:1], 30, NOW)
    assert "Клиент ждёт ответа, ваш срок — 30 мин" in one


def test_hint_comes_before_the_deadline():
    # Подсказка на 2/3 срока: успеть ответить вовремя, а не узнать об опоздании.
    assert T.warn_after(15) == 10 and T.warn_after(60) == 40 and T.warn_after(1) == 1


def test_rules_are_in_the_sql():
    # Бот-продавец не идёт; передачу, про которую ещё напомнит пульт, — пропускаем.
    assert "d.handed_off AND d.handoff_reminded_at IS NULL" in T._RELAY_SQL
    assert "r.direction = 'in'" in T._RELAY_SQL and "bot_sales_dialogs d" in T._RELAY_SQL
    # Про то же последнее сообщение клиента — один раз.
    assert "crm_reply_nudges.last_in_at < EXCLUDED.last_in_at" in T._CLAIM_SQL
    assert "COALESCE(cs.reply_nudge, TRUE)" in T._OWNERS_SQL


def test_setting_and_switches():
    assert crm_settings.DEFAULTS["reply_nudge"] is True
    vals, err = crm_settings.clean({"reply_nudge": False})
    assert err is None and vals == {"reply_nudge": False}
    plan = (ROOT / "bot/handlers/crm_plan.py").read_text(encoding="utf-8")
    assert '"crmplan:nudgeoff", "crmplan:nudgeon"' in plan
    js = (ROOT / "mini_app/screens/crm_clients.js").read_text(encoding="utf-8")
    assert "reply_nudge: nudge === '1'" in js
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '_resilient("crm_reply_timer", _crm_reply_timer.run, pool, bot)' in main

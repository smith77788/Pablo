"""История жалоб: поиск, срезы, группировка по цели, разбор и повтор.

Опрос владельца 01.12.2026, раздел «История жалоб и управление»: детальный
просмотр по каждой жалобе (цель, аккаунты, причины, результат), фильтры и
поиск, статус по каждому аккаунту, причина, почему жалоба не прошла, повтор
операции по той же цели одним кликом, группировка по цели.

Что было: ручка отдавала последние 30 записей без поиска, строки на экране
не открывались, исход по аккаунтам (accounts_ok/flood/banned/failed) таблица
хранила, но наружу не отдавала. И ложь: «🤖 SpamBot-эскалация» стояла у
КАЖДОЙ записи — колонка текстовая ('sent'/'skipped'/'error'), а сервер
приводил её через bool(), и bool('skipped') — правда.
"""
from __future__ import annotations

from pathlib import Path

from services.mini_app_protection import strike_metrics, strike_why
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "services" / "mini_app_protection.py").read_text(encoding="utf-8")
HTML = miniapp_source()


def test_skipped_spambot_escalation_is_not_reported_as_done():
    for state in ("skipped", "error", None):
        assert strike_metrics({"spambot_escalation": state})["spambot_escalation"] is False
    assert strike_metrics({"spambot_escalation": "sent"})["spambot_escalation"] is True


def test_per_account_outcome_reaches_the_screen():
    m = strike_metrics({"accounts_ok": 3, "accounts_flood": 2,
                        "accounts_banned": 1, "accounts_failed": 4})
    assert (m["accounts_ok"], m["accounts_flood"], m["accounts_banned"],
            m["accounts_failed"]) == (3, 2, 1, 4)


def test_why_explains_a_strike_that_sent_nothing():
    why = strike_why(strike_metrics({"accounts_banned": 2, "accounts_flood": 1,
                                     "verified_down": None}))
    assert "Ни одна жалоба не ушла" in why
    assert "в бане 2" in why and "во флуд-паузе 1" in why


def test_why_is_honest_about_a_target_still_alive():
    why = strike_why(strike_metrics({"peer_reported": 1, "msgs_reported": 9,
                                     "verified_down": False}))
    assert "не заблокирована" in why and "Операция завершена" in why
    assert "10" in why


def test_nothing_to_explain_when_the_target_is_down():
    assert strike_why(strike_metrics({"peer_reported": 1, "verified_down": True})) == ""


def test_history_endpoint_searches_filters_groups_and_pages_by_owner():
    body = SRC[SRC.index("async def strike_history("):SRC.index("async def strike_status(")]
    assert 'request.query.get("q")' in body
    assert 'request.query.get("state")' in body
    assert "GROUP BY target" in body
    assert "OFFSET $5" in body and "has_more" in body
    assert "bool(r[\"spambot_escalation\"])" not in body
    # Каждый запрос — с владельцем.
    assert body.count("owner_id=$1") >= 3


def test_screen_opens_records_filters_groups_and_repeats():
    assert "function openStrikeDetail(" in HTML
    assert "onclick=\"openStrikeDetail(${i})\"" in HTML
    assert "function strikeToggleGroup(" in HTML
    assert "function onStrikeSearch(" in HTML
    rep = HTML[HTML.index("function strikeRepeat("):]
    rep = rep[:rep.index("\n}\n")]
    assert "openStrikeModal()" in rep and "strikeNextStep1()" in rep
    # Повтор только открывает мастер — запуск по-прежнему за подтверждением.
    assert "strike/launch" not in rep


def test_running_strike_opens_its_operation_screen():
    assert "openOpDetail(${Number(op.op_id)})" in HTML

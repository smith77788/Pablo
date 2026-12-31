"""«Вернусь к этому позже» для разговора во «Входящих».

РАЗРЫВ. Разговор без ответа висел в «Ждут ответа» и через сутки получал значок
«ждёт дольше суток». Сказать «вернусь завтра» было нечем: оставались
«прочитано» (неправда — ответа не было) и ответ прямо сейчас. Значок продолжал
звать, и среди таких разговоров терялись те, кто ждёт на самом деле.

Отложенный разговор не исчезает и не считается отвеченным: он уходит из ждущих
до срока и возвращается сам. Замыслы 2, 6, 8 docs/INTENT.md.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from services import inbox_snooze as snz

ROOT = Path(__file__).resolve().parents[1]
CRM = (ROOT / "services" / "mini_app_crm.py").read_text(encoding="utf-8")
UI = (ROOT / "services" / "unified_inbox.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("period,hours", [("3h", 3), ("1d", 24), ("3d", 72), ("7d", 168)])
def test_each_preset_has_its_own_deadline(period: str, hours: int) -> None:
    assert snz.period_until(period, NOW) == NOW + timedelta(hours=hours)


def test_an_unknown_preset_is_not_quietly_now() -> None:
    for bad in ("", None, "вчера", "99y", "0"):
        assert snz.period_until(bad, NOW) is None


@pytest.mark.parametrize("left,words", [
    (timedelta(minutes=-5), "срок прошёл"),
    (timedelta(minutes=0), "срок прошёл"),
    (timedelta(minutes=40), "вернётся через 40 мин"),
    (timedelta(hours=3), "вернётся через 3 ч"),
    (timedelta(hours=30), "вернётся завтра"),
    (timedelta(days=3), "вернётся через 3 дн"),
])
def test_the_deadline_is_said_in_russian(left: timedelta, words: str) -> None:
    assert snz.until_words(NOW + left, NOW) == words


def test_nothing_to_say_about_a_missing_deadline() -> None:
    assert snz.until_words(None) == ""
    assert snz.until_words("завтра") == ""


def test_only_a_future_deadline_hides_a_conversation() -> None:
    threads = [{"peer_user_id": 1}, {"peer_user_id": 2}, {"peer_user_id": 3}]
    snoozed = {
        1: {"until_at": NOW + timedelta(hours=2), "note": ""},   # ещё отложен
        2: {"until_at": NOW - timedelta(hours=2), "note": ""},   # срок прошёл
    }
    left = [t["peer_user_id"] for t in snz.hide_snoozed(threads, snoozed, NOW)]
    assert left == [2, 3], "разговор с прошедшим сроком обязан вернуться сам"
    # Без отложенных список не меняется вовсе.
    assert snz.hide_snoozed(threads, {}, NOW) == threads


def test_the_list_does_not_count_a_snoozed_conversation_as_waiting() -> None:
    body = UI[UI.index("async def list_threads"):UI.index("async def _none")]
    assert "_snz.active(pool, uid)" in body
    assert "if only_waiting and snoozed:" in body, (
        "вне вкладки ждущих отложенный обязан оставаться видимым")
    assert '"waiting": len(_waiting_live)' in body
    assert '"overday": len(overday_only(_waiting_live))' in body
    assert '"snoozed": len(_waiting_all) - len(_waiting_live)' in body
    assert '"snoozed_words"' in body, "экрану не из чего сказать, когда вернётся"


def test_the_deadline_leaves_as_text_not_as_a_datetime() -> None:
    body = UI[UI.index("def _iso(t: dict)"):]
    assert 'out["snoozed_until"] = _iso_v(out["snoozed_until"])' in body


def test_the_routes_exist_and_the_server_decides_the_deadline() -> None:
    assert 'add_post("/api/miniapp/inbox/{peer_user_id}/snooze", inbox_snooze)' in CRM
    assert 'add_post("/api/miniapp/inbox/{peer_user_id}/wake", inbox_wake)' in CRM
    body = CRM[CRM.index("async def inbox_snooze"):CRM.index("async def inbox_make_contact")]
    assert "_snz.period_until(body.get(\"period\"))" in body, (
        "срок берётся от клиента — он уедет в прошлое или на годы вперёд")
    assert '_err("Выберите, на сколько отложить", 400)' in body
    assert '_err("Этот разговор не был отложен", 404)' in body


def test_the_screen_offers_both_ways() -> None:
    assert "async function ibSnooze" in JS and "async function ibWake" in JS
    body = JS[JS.index("function _ibSnoozeHtml"):JS.index("async function ibCopyDraft")]
    assert "вернуть в ждущие" in body
    assert "Вернусь к этому позже" in body
    # Значок виден и в списке, иначе отложенный выглядит забытым.
    assert "_ibSnoozeBadge(t)" in JS and "t.snoozed_until" in JS

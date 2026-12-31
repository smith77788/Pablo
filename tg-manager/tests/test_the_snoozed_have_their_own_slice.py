"""Отложенные разговоры видно отдельным срезом.

РАЗРЫВ. Отложить разговор стало можно (inbox_snooze), но найти отложенный —
только пролистав весь ящик: из «ждут ответа» он ушёл, а среди тысяч отвеченных
ничем не выделялся. «Отложил» значило «потерял из виду», и обещание «вернусь
позже» никто не держал. Замыслы 6, 8 docs/INTENT.md.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from services import inbox_snooze as snz

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "services" / "unified_inbox.py").read_text(encoding="utf-8")
CRM = (ROOT / "services" / "mini_app_crm.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


def test_the_slice_shows_only_the_still_snoozed() -> None:
    threads = [{"peer_user_id": 1}, {"peer_user_id": 2}, {"peer_user_id": 3}]
    snoozed = {
        1: {"until_at": NOW + timedelta(hours=2), "note": ""},
        2: {"until_at": NOW - timedelta(hours=2), "note": ""},   # срок прошёл
    }
    got = [t["peer_user_id"] for t in snz.only_snoozed(threads, snoozed, NOW)]
    assert got == [1], "срез показал того, чей срок уже прошёл"
    assert snz.only_snoozed(threads, {}, NOW) == []


def test_the_slice_and_the_hiding_are_two_sides() -> None:
    threads = [{"peer_user_id": i} for i in range(1, 5)]
    snoozed = {2: {"until_at": NOW + timedelta(days=1), "note": ""},
               4: {"until_at": NOW + timedelta(days=2), "note": ""}}
    shown = {t["peer_user_id"] for t in snz.hide_snoozed(threads, snoozed, NOW)}
    hidden = {t["peer_user_id"] for t in snz.only_snoozed(threads, snoozed, NOW)}
    assert shown | hidden == {1, 2, 3, 4} and not (shown & hidden)


def test_the_server_does_the_picking() -> None:
    body = UI[UI.index("async def list_threads"):UI.index("async def _none")]
    assert "snoozed_only: bool = False" in UI
    assert "picked = _snz.only_snoozed(picked, snoozed)" in body
    assert '"snoozed_only": bool(snoozed_only)' in body, (
        "экран не узнает, что сервер отбирал отложенных — чип останется нажатым")
    assert 'snoozed_only=request.query.get("snoozed")' in CRM


def test_the_chip_appears_only_when_there_is_something_to_show() -> None:
    assert "Number(d.snoozed) > 0 || _ibSnoozedOnly" in JS
    assert "⏰ Отложенные · " in JS
    assert "function inboxSnoozed" in JS
    # На вкладке ждущих отложенных нет — срез там отобрал бы ноль.
    assert "if (waitingOnly) _ibSnoozedOnly = false;" in JS


def test_the_empty_slice_explains_itself() -> None:
    i = JS.index("if (!_ibRows.length && _ibSnoozedOnly)")
    body = JS[i:i + 420]
    assert "Отложенных больше нет" in body
    assert "снова ждут ответа" in body
    assert "inboxSnoozed(false)" in body, "из пустого среза нет выхода"

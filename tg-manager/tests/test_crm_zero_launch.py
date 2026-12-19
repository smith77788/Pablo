"""Нулевой запуск: экспорт Telegram → Хранилище, контакты и «сколько упущено»."""
from __future__ import annotations

import pathlib
from datetime import datetime, timedelta, timezone

import pytest

from services import crm_zero_launch as Z

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
ME = 77


def _m(mid, hours_ago, mine, text):
    at = NOW - timedelta(hours=hours_ago)
    return {"id": mid, "type": "message", "date_unixtime": str(int(at.timestamp())),
            "from_id": f"user{ME}" if mine else "user501", "text": text}


def _export():
    return {"chats": {"list": [
        {"type": "personal_chat", "id": 501, "name": "Анна Ли", "messages": [
            _m(1, 50, True, "Здравствуйте!"), _m(2, 30, False, [{"type": "plain", "text": "Сколько стоит "}, "платье?"])]},
        {"type": "personal_chat", "id": 502, "name": "Боря", "messages": [
            _m(1, 10, False, "Есть ли доставка?"), _m(2, 9, True, "Да, есть")]},
        {"type": "personal_chat", "id": 503, "name": "Только я", "messages": [_m(1, 5, True, "привет")]},
        {"type": "private_group", "id": 9, "name": "Группа", "messages": [_m(1, 5, False, "цена?")]},
        {"type": "personal_chat", "id": 504, "name": "Старый", "messages": [_m(1, 24 * 400, False, "цена?")]},
    ]}}


def test_parse_keeps_own_personal_chats_where_people_wrote():
    chats = Z.parse(_export(), ME, NOW)
    assert [c["peer"] for c in chats] == [501, 502]
    assert chats[0]["messages"][1] == {"msg_id": 2, "direction": "in",
                                       "at": NOW - timedelta(hours=30), "text": "Сколько стоит платье?"}


def test_foreign_export_and_wrong_file_are_refused():
    with pytest.raises(Z.BadExport, match="другого аккаунта"):
        Z.parse(_export(), 12345, NOW)
    with pytest.raises(Z.BadExport):
        Z.parse({"foo": 1}, ME, NOW)
    single = {"type": "personal_chat", "id": 501, "name": "Анна", "messages": [_m(1, 3, True, "а"), _m(2, 2, False, "б")]}
    assert len(Z.parse(single, ME, NOW)) == 1


def test_missed_report():
    r = Z.missed(Z.parse(_export(), ME, NOW), NOW)
    assert r["clients"] == 2 and r["waiting"] == 1 and r["waiting_buy"] == 1
    assert r["unanswered_buy"] == 1 and r["names"] == ["Анна Ли"]
    text = Z.report_text(r)
    assert "Ждут вашего ответа: 1, из них спрашивали о покупке — 1" in text and "Анна Ли" in text
    assert "нет личных переписок" in Z.report_text({**r, "clients": 0})


def test_no_ai_and_handler_scoped_to_result_json():
    assert "ai_gateway" not in (ROOT / "services/crm_zero_launch.py").read_text(encoding="utf-8")
    h = (ROOT / "bot/handlers/crm_zero.py").read_text(encoding="utf-8")
    assert 'StateFilter(None), F.document.file_name == "result.json"' in h
    assert "ON CONFLICT (owner_id, chat_id, msg_id) DO NOTHING" in Z._INSERT_SQL

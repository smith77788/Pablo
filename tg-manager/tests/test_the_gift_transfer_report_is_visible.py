"""Отчёт о переносе подарков виден владельцу — и по-русски.

РАЗРЫВ. services/gift_report.py складывал подробный отчёт в
gift_transfer_reports: сколько подарков ушло, сколько сорвалось, по каким
причинам, сколько потрачено звёзд и что делать дальше. Этот отчёт не читал
НИКТО: ни один маршрут мини-аппа, ни бот — только сам gift_report. Владелец
переносил подарки (это настоящие деньги), часть срывалась, и единственный
разбор оставался в базе. Вдобавок «next_actions» записаны по-английски
(«Retry 3 failed transfers»), а владелец английского не понимает.

Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from services import gift_report as gr
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_prichiny_otkaza_po_russki():
    assert gr.error_words("not_enough_stars") == "не хватило звёзд на перенос"
    assert gr.error_words("privacy_restricted") == "получатель закрыл приём подарков"
    # Незнакомый код не выдаём за понятную причину и не прячем.
    assert gr.error_words("WEIRD_NEW_CODE") == "код Telegram: WEIRD_NEW_CODE"
    assert gr.error_words("") == "причина неизвестна"
    assert all(not v.isascii() for v in gr.ERROR_RU.values()), (
        "владелец не понимает английского")


def test_sleduyushchii_shag_po_russki_s_chislom():
    assert gr.action_words({"action": "retry", "count": 3}) == (
        "Повторить сорвавшиеся переносы: 3")
    assert gr.action_words({"action": "check_external", "count": 2}) == (
        "Подтвердить переносы в приложении Telegram: 2")
    # Английскую строку из базы наружу не отдаём.
    assert gr.action_words({"action": "weird", "count": 5,
                            "description": "Retry 5 failed"}) == (
        "Разобраться вручную: 5")


def test_odna_stroka_nazyvaet_i_sryv_i_tsenu():
    words = gr.report_words({"transferred": 7, "total_selected": 10, "failed": 2,
                             "pending_confirmation": 1, "total_cost": 250})
    assert words == ("перенесено 7 из 10; сорвалось 2; "
                     "ждут подтверждения 1; потрачено звёзд 250")
    # Успешный перенос не обязан перечислять нули.
    assert gr.report_words({"transferred": 3, "total_selected": 3}) == (
        "перенесено 3 из 3")


def test_otchet_dlya_vladeltsa_perevodit_prichiny_i_schitaet():
    row = {
        "id": 5, "plan_id": 9, "operation_id": None, "transferred": 1,
        "total_selected": 4, "failed": 3, "skipped": 0,
        "pending_confirmation": 0, "total_cost": 100, "accounts_used": 2,
        "recipient_username": "friend", "recipient_name": "",
        "created_at": None, "completed_at": None,
        "error_summary": {"flood_wait": [{"gift_id": 1}],
                          "transfer_forbidden": [{"gift_id": 2}, {"gift_id": 3}]},
        "next_actions": [{"action": "retry", "count": 3,
                          "description": "Retry 3 failed transfers"}],
    }
    out = gr.report_for_owner(row)
    assert out["recipient"] == "friend"
    # Причины отсортированы по числу подарков: сперва то, чего больше.
    assert out["errors"] == [
        {"reason": "Telegram запретил перенос этого подарка", "count": 2},
        {"reason": "Telegram попросил подождать", "count": 1},
    ]
    assert out["next_actions"] == ["Повторить сорвавшиеся переносы: 3"]
    assert "Retry" not in str(out), "английский текст из базы наружу не уходит"


def test_polya_jsonb_prinimayutsya_i_strokoi():
    """jsonb приходит то объектом, то строкой — отчёт не должен падать."""
    out = gr.report_for_owner({
        "id": 1, "plan_id": 1, "transferred": 0, "total_selected": 0,
        "error_summary": '{"gift_not_found": [{"gift_id": 1}]}',
        "next_actions": '[{"action": "retry", "count": 1}]',
    })
    assert out["errors"] == [{"reason": "подарка уже нет на аккаунте", "count": 1}]
    assert out["next_actions"] == ["Повторить сорвавшиеся переносы: 1"]


def test_vyborka_tolko_svoikh_i_so_stranitsei():
    src = inspect.getsource(gr.reports_for_owner)
    assert "WHERE owner_id=$1" in src and "LIMIT $2 OFFSET $3" in src
    assert "count(*)" in src, "список без итога снова соврёт о размере"
    assert "min(int(limit or 20), 100)" in src


def test_ruchka_est_i_schitaet_stranitsu():
    fn = api_function("gift_reports")
    assert "Unauthorized" in fn
    assert "_list_limit(request, 20, 100)" in fn and "_list_offset(request)" in fn
    assert "_page_meta(" in fn
    assert "Не удалось прочитать отчёты о переносе." in fn
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/gifts/reports" in snap


def test_ekran_pokazyvaet_prichiny_i_shagi():
    fn = js_function("_giftRepPaint")
    assert "Отчёты о переносе" in fn
    assert "Переносов ещё не было" in fn
    assert "r.errors" in fn and "r.next_actions" in fn, (
        "причины и следующий шаг — главное в отчёте")
    assert "UI.more(" in fn
    scr = (ROOT / "mini_app" / "screens" / "app_bot_people.js").read_text("utf-8")
    assert "loadGiftReports();" in scr, "раздел обязан зваться при открытии экрана"

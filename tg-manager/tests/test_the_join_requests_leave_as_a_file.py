"""Заявки по ссылкам уходят файлом: показать площадке и вернуть деньги.

Доли мусора видны на экране, но спорить с рекламной площадкой словами из
переписки нельзя. Файл собирает СЕРВЕР тем же срезом, что и экран: вторая
сборка разошлась бы с первой, и в споре всплыли бы числа, которых владелец
не видел.
"""
from __future__ import annotations

from pathlib import Path

from services import junk_filter as jf

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_crm.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "money_funnel.js").read_text("utf-8")


def test_доли_которой_нет_нет_и_в_файле():
    rows = jf.csv_rows([
        {"link_name": "Блогер", "total": 100, "junk": 80, "share": 80,
         "last_at": "2026-12-29T10:00:00+00:00"},
        {"link_name": "Тонкая", "total": 5, "junk": 5, "share": None, "last_at": ""},
    ])
    assert rows[0] == ["Блогер", 100, 80, 80, "2026-12-29T10:00:00+00:00"]
    assert rows[1][3] == "", (
        "в таблице ноль и пустая клетка читаются по-разному: «0%» там, где мы "
        "ничего не знаем, — ложь, по которой примут решение")


def test_шапка_называет_то_что_в_столбцах():
    assert len(jf.CSV_HEADER) == len(jf.csv_rows(
        [{"link_name": "x", "total": 1, "junk": 0, "share": None}])[0])
    assert "Доля мусора, %" in jf.CSV_HEADER


def test_пустой_список_даёт_пустой_файл_а_не_падение():
    assert jf.csv_rows([]) == [] and jf.csv_rows(None) == []


def test_ручка_отдаёт_файл_тем_же_срезом_и_не_молчит_об_ошибке():
    i = SRC.index("async def join_junk_csv")
    body = SRC[i:SRC.index("async def money_funnel_spend")]
    assert "_jf.by_campaign(pool, uid, days)" in body, (
        "вторая сборка среза разошлась бы с экраном")
    assert "_jf.csv_rows(" in body and "_jf.CSV_HEADER" in body
    assert "Unauthorized" in body, "файл с чужими заявками отдавать нельзя"
    assert "log.exception" in body, "молчаливая пятисотка — поломка без следа"
    assert "собирать нечего" in body, "пустой файл — это не файл"
    assert 'app.router.add_get("/api/miniapp/join_junk.csv", join_junk_csv)' in SRC


def test_маршрут_записан_в_снимок():
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/join_junk.csv" in snap, (
        "новый маршрут обязан попасть в снимок тем же коммитом")


def test_экран_зовёт_файл_за_тот_же_период():
    assert "function mfJunkCsv()" in JS and "mfJunkCsv()" in JS
    i = JS.index("function mfJunkCsv()")
    body = JS[i:i + 400]
    assert "days=' + _mfDays" in body, (
        "файл за другой срок разошёлся бы с долями на экране")
    assert "openTicketLink(" in body, "скачивание идёт по разовой ссылке"
    # Монолит index.html только худеет: кнопка и вызов живут в модуле.
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "mfJunkCsv" not in html

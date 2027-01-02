"""Журнал действий уходит файлом — с тем же отбором, что на экране.

Журнал без выгрузки — не журнал: разобраться, почему вчера сорвалась
рассылка, листая по двести строк в телефоне, нельзя, а приложить это к
разбору с напарником — тем более (docs/INTENT.md, пункт 7).
"""
import datetime as dt
from pathlib import Path

from services.operation_evidence import AUDIT_EXPORT, audit_csv
from tests.miniapp_source import api_function, api_routes

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "action_log.js").read_text(encoding="utf-8")

ROW = {"created_at": dt.datetime(2026, 12, 28, 10, 0), "label": "Рассылка",
       "op_type": "dm", "step_num": 3, "target": "@ivan", "status": "failed",
       "message": "флуд-контроль"}


def test_дверь_есть_и_она_читающая():
    assert "/api/miniapp/audit.csv" in api_routes()


def test_в_файле_слова_экрана_и_метка_юникода():
    text = audit_csv([ROW]).decode("utf-8-sig")
    head, row = text.splitlines()[:2]
    assert head.split(";") == ["Когда (UTC)", "Операция", "Тип", "Шаг", "Цель",
                               "Исход", "Сообщение"]
    assert "не удалось" in row, "исход теми же словами, что на экране"
    assert "2026-12-28 10:00:00" in row
    # Цель начинается с собаки — её экранирует safe_csv_writer, иначе Excel
    # примет строку за формулу.
    assert ";'@ivan;" in row
    assert audit_csv([ROW]).startswith(b"\xef\xbb\xbf"), "без BOM Excel даст кракозябры"


def test_обрезка_не_молчит_и_число_с_правильным_окончанием():
    assert "… и ещё 4 строки: в файле последние 1" in audit_csv([ROW], 5).decode("utf-8-sig")
    assert "… и ещё 1 строка:" in audit_csv([ROW], 2).decode("utf-8-sig")
    assert "… и ещё 11 строк:" in audit_csv([ROW], 12).decode("utf-8-sig")
    # Всё поместилось — лишней строки нет.
    assert "и ещё" not in audit_csv([ROW], 1).decode("utf-8-sig")


def test_ручка_берёт_тот_же_отбор_и_свой_потолок():
    src = api_function("audit_csv_file")
    assert 'request.query.get("q")' in src and 'request.query.get("verdict", "")' in src
    assert "verdict not in VERDICTS" in src, "чужой исход — ошибка запроса, а не пустой файл"
    assert "audit_page(pool, uid, AUDIT_EXPORT, 0, q, verdict," in src, \
        "потолок назван здесь, а не спрятан в чужой подписи"
    assert "audit_csv(entries, total)" in src, "итог рядом — чтобы сказать об обрезке"
    assert 'log.exception("audit_csv uid=%s", uid)' in src, "пятисотка не молчит"
    assert "По этому отбору записей нет" in src
    assert AUDIT_EXPORT == 5000


def test_кнопка_на_экране_шлёт_отбор_в_том_же_месте():
    assert 'onclick="alCsv()"' in SCREEN
    i = SCREEN.index("function alCsv()")
    body = SCREEN[i:i + 400]
    assert "'/api/miniapp/audit.csv?q=' + encodeURIComponent(AL_QUERY)" in body
    assert "+ '&verdict=' + encodeURIComponent(AL_VERDICT)" in body

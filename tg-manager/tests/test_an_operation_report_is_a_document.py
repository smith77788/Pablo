"""Отчёт по операции документом PDF (замысел, пункт 7).

CSV-журнал был у каждой операции, PDF — ни у одной. PDF собирает
services/operation_report_pdf.py: итог наверху, счётчики целей с карточки,
неудачи и пропуски с причинами, список выполненного. Здесь проверяется, что
документ собирается, читается как PDF, не раздувается на длинных операциях и
не выходит без кириллицы молча.
"""
from __future__ import annotations

import datetime as dt
import io
import os

import pytest

pytest.importorskip("PIL")
from services import operation_report_pdf as rpdf  # noqa: E402

_HAS_FONT = any(os.path.exists(p) for p in rpdf._FONT_PATHS) and any(os.path.exists(p) for p in rpdf._BOLD_PATHS)
needs_font = pytest.mark.skipif(not _HAS_FONT, reason="в окружении нет шрифта с кириллицей")

OP = {"id": 41, "title": "Массовая публикация · каналов: 3", "status_label": "Частичный результат",
      "created_at": dt.datetime(2026, 12, 28, 10, 0, tzinfo=dt.timezone.utc),
      "started_at": None, "finished_at": None}
BREAKDOWN = {"total": 3, "states": [{"label": "Выполнены", "n": 2}, {"label": "Ошибка", "n": 1}]}


def _pages(data: bytes) -> int:
    pypdf = pytest.importorskip("pypdf")
    return len(pypdf.PdfReader(io.BytesIO(data)).pages)


@needs_font
def test_a_report_is_a_readable_pdf():
    events = [{"target": "@one", "state": "done"}, {"target": "@two", "state": "done"},
              {"target": "@three", "state": "failed", "message": "Нет прав на публикацию"}]
    data = rpdf.build(OP, BREAKDOWN, events)
    assert data.startswith(b"%PDF")
    assert _pages(data) == 1


@needs_font
def test_an_operation_without_target_records_still_gets_a_report():
    data = rpdf.build({**OP, "note": "Срок хранения журнала истёк"}, {"total": 0, "states": []}, [])
    assert data.startswith(b"%PDF") and _pages(data) == 1


@needs_font
def test_a_long_operation_is_cut_to_a_readable_document():
    events = [{"target": f"@c{i}", "state": "failed" if i % 2 else "done", "message": "FloodWait"}
              for i in range(20000)]
    data = rpdf.build(OP, {"total": 20000, "states": []}, events)
    # По LIST_CAP строк на группу: документ, а не выгрузка журнала.
    assert _pages(data) < 40
    assert len(data) < 3_000_000


def test_no_cyrillic_font_is_an_honest_refusal(monkeypatch):
    monkeypatch.setattr(rpdf, "_FONT_PATHS", ("/nonexistent/font.ttf",))
    monkeypatch.setattr(rpdf, "_BOLD_PATHS", ("/nonexistent/font-bold.ttf",))
    with pytest.raises(rpdf.FontMissing):
        rpdf.build(OP, BREAKDOWN, [])


def test_the_report_is_reachable_from_the_operation_screen():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    snap = open(os.path.join(root, "tests", "miniapp_routes_snapshot.txt"), encoding="utf-8").read()
    assert "GET /api/miniapp/operation/{op_id}/report.pdf" in snap
    kit = open(os.path.join(root, "mini_app", "screens", "op_detail_kit.js"), encoding="utf-8").read()
    ops = open(os.path.join(root, "mini_app", "screens", "app_operations.js"), encoding="utf-8").read()
    assert "/report.pdf" in kit and "/report.pdf" in ops

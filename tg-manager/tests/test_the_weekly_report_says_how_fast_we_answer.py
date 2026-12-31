"""Отчёт недели говорит, насколько быстро отвечают людям.

Скорость первого ответа считалась (круг 36, улучшение 1), но видно её было
только в «Требует внимания» мини-аппа и только когда медиана перевалила за
порог. Отчёт недели читают целиком — там ей и место.
"""
from __future__ import annotations

from services import reply_speed as rs
from services import weekly_report as wr

_STAT = {"cases": 42, "median_minutes": 37.0, "fast_share": 61.9,
         "slow": 3, "unanswered": 4}


def test_блок_печатает_медиану_и_оговорку_модуля():
    said = "\n".join(wr.speed_block(_STAT))
    assert "Скорость первого ответа" in said
    assert rs.human(37.0) in said, "медиана словами, а не в сырых минутах"
    assert "42" in said and "61.9" in said
    assert "флота" in said, "оговорку про то, чего мы не видим, несёт сам модуль"
    assert "Обращений вне медианы: 4" in said
    assert "остались без ответа дольше" not in said


def test_считать_не_по_чему_значит_молчать():
    assert wr.speed_block(None) == []
    assert wr.speed_block({}) == []
    # Та же граница, что у самой мерки: пара случаев медианой не является.
    assert rs.summarize([{"at": 1, "answered_at": 2}]) is None


def test_блок_стоит_в_отчёте_сразу_за_деньгами():
    text = wr.format_report({"headline": "Итоги"}, speed=_STAT)
    assert "Скорость первого ответа" in text
    # А без чисел — ни заголовка, ни пустого блока.
    assert "Скорость первого ответа" not in wr.format_report({"headline": "Итоги"})
    src = (wr.__file__ and open(wr.__file__, encoding="utf-8").read()) or ""
    assert src.index("lines += speed_block(speed)") < src.index("if scenarios:")


def test_дневная_сводка_медиану_не_повторяет():
    src = open(wr.__file__, encoding="utf-8").read()
    body = src[src.index("async def build_daily"):src.index("async def maybe_send_daily")]
    assert "speed" not in body.split('"""')[2], (
        "окно медианы 14 дней: в ежедневной сводке она повторялась бы каждое утро")
    assert "WINDOW_DAYS" in body, "причина записана там же, где решение"


def test_отчёт_недели_зовёт_мерку_и_переживает_её_сбой():
    src = open(wr.__file__, encoding="utf-8").read()
    body = src[src.index("async def maybe_send("):][:2000]
    assert "_rs.measure(pool, owner_id)" in body
    assert "log.debug" in body, "сбой мерки не отменяет отчёт"
    assert "speed=speed" in body



def test_weekly_report_distinguishes_waiting_and_already_answered_late():
    stat = {**_STAT, "waiting_within_limit": 1, "waiting_overdue": 1,
            "late_answered": 2, "waiting_age_unknown": 0}
    said = wr.format_report({"headline": "Итоги"}, speed=stat)
    assert "ещё ждут ответа до 48 ч: 1" in said
    assert "без ответа более 48 ч: 1" in said
    assert "ответ уже получен позже 48 ч: 2" in said
    assert "давность ожидания неизвестна" not in said
    assert "4 обращений остались без ответа" not in said

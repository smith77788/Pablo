"""Сколько мы заставляем клиента ждать первого ответа.

Продукт знал, кто ждёт ответа прямо сейчас, но не знал, насколько быстро
отвечают вообще. А это то число, которое решает продажу: человек, написавший
«сколько стоит?», через час пишет конкуренту.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from services import reply_speed as rs

ROOT = Path(__file__).resolve().parents[1]

T0 = dt.datetime(2026, 12, 20, 10, 0, tzinfo=dt.timezone.utc)


def _case(minutes, conv="vault:1"):
    """Обращение, на которое ответили через minutes. None — без ответа."""
    return {"conv": conv, "at": T0,
            "answered_at": None if minutes is None else T0 + dt.timedelta(minutes=minutes)}


def test_пара_случаев_медианой_не_является():
    assert rs.summarize([_case(5)] * (rs.MIN_CASES - 1)) is None, (
        "назвать случайность скоростью ответа нельзя")
    assert rs.summarize([]) is None


def test_медиана_и_доля_быстрых_ответов():
    got = rs.summarize([_case(5), _case(10), _case(20), _case(30), _case(120)])
    assert got["cases"] == 5
    assert got["median_minutes"] == 20.0
    assert got["fast_share"] == 40.0, "быстро — это 15 минут, а не «в тот же день»"
    assert got["unanswered"] == 0


def test_чётное_число_обращений_берёт_середину_между_двумя():
    got = rs.summarize([_case(10), _case(20), _case(30), _case(40),
                        _case(50), _case(60)])
    assert got["median_minutes"] == 35.0


def test_ответ_через_трое_суток_это_не_скорость():
    rows = [_case(5)] * 5 + [_case(rs.ANSWER_LIMIT_H * 60 + 1), _case(None)]
    got = rs.summarize(rows)
    assert got["cases"] == 5, "очень поздний ответ в медиану не идёт"
    assert got["unanswered"] == 2, "и он, и оставшееся без ответа — другая беда"


def test_очень_медленные_считаются_отдельно():
    got = rs.summarize([_case(5), _case(10), _case(15), _case(300), _case(600)])
    assert got["slow"] == 2, "дольше четырёх часов — это уже не ожидание, а потеря"


def test_минуты_называются_по_русски():
    assert rs.human(1) == "1 минута"
    assert rs.human(3) == "3 минуты"
    assert rs.human(11) == "11 минут"
    assert rs.human(120) == "2 часа"
    assert rs.human(60 * 5) == "5 часов"
    assert rs.human(60 * 48) == "2 дня"
    assert rs.human(None) == ""


def test_продукт_прямо_говорит_чего_он_не_видит():
    said = rs.note(rs.summarize([_case(5)] * 5))
    assert "Хранилище и релей" in said
    assert "аккаунтом флота" in said and "не видит никто" in said, (
        "считать разговоры флота «без ответа» значило бы соврать в свою пользу")
    assert rs.note({}) == ""


@pytest.mark.asyncio
async def test_сбой_запроса_не_ломает_дашборд():
    class Broken:
        async def fetch(self, *a):
            raise RuntimeError("нет связи")
    assert await rs.measure(Broken(), 1) is None


@pytest.mark.asyncio
async def test_обращением_считается_не_каждое_входящее():
    class Pool:
        async def fetch(self, q, *a):
            self.q, self.args = q, a
            return []
    pool = Pool()
    await rs.measure(pool, 42)
    assert pool.args == (42,)
    assert f"INTERVAL '{rs.GAP_MINUTES} minutes'" in pool.q, (
        "продолжение разговора временем первого ответа не является")
    assert "v.owner_id = $1" in pool.q and "b.added_by = $1" in pool.q, (
        "чужая переписка в наш счёт не идёт")
    assert "inbox_messages" not in pool.q, (
        "у аккаунтов флота исходящих мы не видим вовсе")


def test_дашборд_молчит_пока_отвечают_быстро():
    src = (ROOT / "services" / "mini_app_dashboard.py").read_text("utf-8")
    assert "reply_speed" in src and 'add("reply_slow"' in src
    i = src.index("async def _blk22")
    body = src[i:i + 1400]
    assert "SLOW_MEDIAN_MINUTES" in body and "if not slow:" in body, (
        "хорошая скорость — не беда, и места в «Требует внимания» ей не нужно")
    assert '"screen": "inbox_waiting"' in body
    # Проверяем ИМЕНЕМ, а не соседом: привязка к «_blk22)» падала на каждом
    # новом блоке (так же сделано в test_the_unpaid_invoices_are_counted).
    blocks = src[src.index("_blocks = ("):]
    blocks = blocks[:blocks.index(")")]
    assert "_blk22" in blocks, "блок вне набора не считается никогда"
    js = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text("utf-8")
    assert "'reply_slow'" in js, "скорость ответа — беда про деньги, а не про технику"


def test_report_distinguishes_current_waiting_overdue_and_late_answers():
    observed = T0 + dt.timedelta(hours=rs.ANSWER_LIMIT_H + 1)
    rows = [_case(5)] * 5
    rows += [
        {**_case(None, "fresh"), "at": observed - dt.timedelta(minutes=30), "observed_at": observed},
        {**_case(None, "exact"), "at": observed - dt.timedelta(hours=rs.ANSWER_LIMIT_H), "observed_at": observed},
        {**_case(None, "overdue"), "observed_at": observed},
        {**_case(rs.ANSWER_LIMIT_H * 60 + 1, "late"), "observed_at": observed},
        _case(None, "unknown"),
    ]
    stat = rs.summarize(rows)
    assert stat["cases"] == 5 and stat["median_minutes"] == 5.0
    # Legacy exclusion count is preserved; only the report distinguishes reasons.
    assert stat["unanswered"] == 5
    assert stat["waiting_within_limit"] == 2
    assert stat["waiting_overdue"] == 1
    assert stat["late_answered"] == 1
    assert stat["waiting_age_unknown"] == 1
    said = rs.note(stat)
    assert "ещё ждут ответа до 48 ч: 2" in said
    assert "без ответа более 48 ч: 1" in said
    assert "ответ уже получен позже 48 ч: 1" in said
    assert "давность ожидания неизвестна: 1" in said
    assert "5 обращений остались без ответа" not in said


def test_legacy_aggregate_does_not_claim_every_excluded_case_is_overdue():
    stat = {"cases": 5, "median_minutes": 10, "fast_share": 100, "unanswered": 3}
    said = rs.note(stat)
    assert "Обращений вне медианы: 3" in said
    assert "остались без ответа дольше" not in said


def test_future_inbound_does_not_invent_a_zero_wait():
    observed = T0
    rows = [_case(5)] * 5 + [{
        **_case(None, "future"),
        "at": observed + dt.timedelta(hours=72),
        "observed_at": observed,
    }]
    stat = rs.summarize(rows)
    assert stat["waiting_within_limit"] == 0
    assert stat["waiting_overdue"] == 0
    assert stat["waiting_age_unknown"] == 1
    assert "давность ожидания неизвестна: 1" in rs.note(stat)

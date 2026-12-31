"""Предпросмотр называет выбранные цели, которые сейчас не готовы, и почему.

ТЗ 27.05, раздел 05: перед массовым действием видно, что пойдёт и что будет
пропущено. Подтверждение говорило «Аккаунтов флота: 40», а что часть из них
забанена или на остывании, владелец узнавал уже из отчёта. Тесты держат:
причины берутся из того же условия, что «Активные» (ACTIVE_ACC_SQL), строки
приходят в том же ответе предпросмотра, сбой проверки не ломает предпросмотр,
и проверка только читает.
"""
from __future__ import annotations

import asyncio
import inspect

from services import op_preview


class Pool:
    def __init__(self, acc_rows=(), ch_rows=(), fail=False):
        self.acc_rows, self.ch_rows, self.fail = list(acc_rows), list(ch_rows), fail
        self.queries: list[str] = []

    async def fetch(self, sql, *args):
        self.queries.append(sql)
        if self.fail:
            raise RuntimeError("db down")
        if "FROM managed_channels" in sql:
            return self.ch_rows
        if "FROM tg_accounts" in sql:
            return self.acc_rows
        return []

    async def fetchrow(self, *a, **k):
        return None

    async def fetchval(self, *a, **k):
        return None


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_not_ready_accounts_are_counted_by_reason():
    pool = Pool(acc_rows=[{"id": 1, "why": None}, {"id": 2, "why": "banned"},
                          {"id": 3, "why": "banned"}, {"id": 4, "why": "cooldown"}])
    r = _run(op_preview._readiness(pool, 7, {"account_ids": [1, 2, 3, 4, 5]}))
    assert r["accounts"] == {"total": 5, "not_ready": 4,
                             "reasons": {"забанен": 2, "на остывании": 1, "не найден у вас": 1}}
    assert r["lines"] == ["Не готовы сейчас: 4 из 5 аккаунтов "
                          "(забанен — 2, на остывании — 1, не найден у вас — 1)"]


def test_all_ready_adds_no_line():
    pool = Pool(acc_rows=[{"id": 1, "why": None}, {"id": 2, "why": None}])
    r = _run(op_preview._readiness(pool, 7, {"acc_ids": [1, 2]}))
    assert r["lines"] == [] and r["accounts"]["not_ready"] == 0


def test_channels_report_a_gone_channel_and_a_not_ready_admin():
    pool = Pool(ch_rows=[
        {"channel_id": -1001, "gone": True, "no_admin": False, "why": None},
        {"channel_id": -1002, "gone": False, "no_admin": False, "why": "banned"},
        {"channel_id": -1003, "gone": False, "no_admin": False, "why": None},
    ])
    r = _run(op_preview._readiness(pool, 7, {"channel_ids": [-1001, -1002, -1003, -1009]}))
    # -1009 нет в managed_channels: о нём молчим, а не называем «не найденным».
    assert r["channels"]["reasons"] == {"канал не виден в Telegram": 1, "аккаунт-админ не готов": 1}
    assert r["lines"] == ["Не готовы сейчас: 2 из 4 каналов "
                          "(аккаунт-админ не готов — 1, канал не виден в Telegram — 1)"]


def test_a_failed_check_leaves_the_preview_as_it_was():
    assert _run(op_preview._readiness(Pool(fail=True), 7, {"account_ids": [1]})) is None
    assert _run(op_preview._readiness(Pool(), 7, {"text": "hi"})) is None


def test_the_reasons_follow_the_active_condition_and_only_read():
    from services.mini_app_api import ACTIVE_ACC_SQL

    # Каждая часть условия «Активные» разложена в причину.
    for part in ("is_active", "session_str IS NULL", "cooldown_until", "acc_status"):
        assert part in op_preview._ACC_REASON_SQL
    assert "is_active" in ACTIVE_ACC_SQL and "cooldown_until" in ACTIVE_ACC_SQL
    src = inspect.getsource(op_preview._readiness).upper()
    for word in ("INSERT", "UPDATE ", "DELETE", "EXECUTE("):
        assert word not in src


def test_the_lines_reach_the_same_preview_answer(monkeypatch):
    from services import intelligence_engine

    async def no_forecast(*a, **k):
        raise RuntimeError("no history")

    monkeypatch.setattr(intelligence_engine, "predict_operation", no_forecast)
    pool = Pool(acc_rows=[{"id": 1, "why": "spamblock"}, {"id": 2, "why": None}])
    s = _run(op_preview.summarize(pool, 7, "check_phones", {"account_ids": [1, 2]}, total_items=10))
    assert any(line.startswith("Не готовы сейчас: 1 из 2 аккаунтов") for line in s["lines"])
    assert s["not_ready"]["accounts"]["not_ready"] == 1


def test_the_preview_says_whether_the_action_can_be_undone(monkeypatch):
    from services import intelligence_engine
    from services.operation_bus import IRREVERSIBLE_DEDUP_WINDOW_SEC, OP_REGISTRY

    async def no_forecast(*a, **k):
        raise RuntimeError("no history")

    monkeypatch.setattr(intelligence_engine, "predict_operation", no_forecast)
    irreversible = next(t for t, m in OP_REGISTRY.items()
                        if m.get("dedup_window_sec") == IRREVERSIBLE_DEDUP_WINDOW_SEC)
    plain = next(t for t, m in OP_REGISTRY.items()
                 if m.get("dedup_window_sec") != IRREVERSIBLE_DEDUP_WINDOW_SEC)
    s1 = _run(op_preview.summarize(Pool(), 7, irreversible, {}))
    s2 = _run(op_preview.summarize(Pool(), 7, plain, {}))
    assert s1["undo"] == "irreversible" and any(line.startswith("Отменить нельзя") for line in s1["lines"])
    assert s2["undo"] == "stoppable" and any("само не откатится" in line for line in s2["lines"])
    # Ни одна строка не обещает отката.
    assert not any("отменить можно" in line.lower() for line in s1["lines"] + s2["lines"])

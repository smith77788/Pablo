"""Клиент, которому менеджер на аккаунте не ответил, виден в отчёте о сбоях.

Менеджер продаж на подключённом аккаунте отвечает из слушателя, мимо очереди
операций (ответ на входящее не ждёт слота исполнителя). Несостоявшийся ответ
— нет подключения, пауза Telegram, карантин, потолок ответов в час, отказ
отправки — раньше оставлял только строку в логе процесса. Теперь каждый ход
пишет итог в account_sales_outcomes (счётчик по дню и коду), и отчёт о сбоях
показывает «Менеджер продаж на аккаунтах» в «Фоновой работе».
"""
from __future__ import annotations

from services import account_sales as acs
from services import operation_health
from services import outcome_codes as oc
from tests.test_account_sales import FakeClient, FakeEvent, _clean_state, _run, wired  # noqa: F401


class _Pool:
    def __init__(self):
        self.rows = []

    async def execute(self, sql, *args):
        if "account_sales_outcomes" in sql:
            self.rows.append(args[2:4])
        return "INSERT 0 1"


def test_a_delivered_answer_counts_as_ok(wired):
    pool = _Pool()
    _run(acs.answer(pool, None, 11, 5, FakeEvent(), None, "цена?", is_private=True))
    assert pool.rows == [("ok", oc.OK)]


def test_no_connection_is_an_unanswered_client(wired, monkeypatch):
    from services import audience_listener
    monkeypatch.setattr(audience_listener, "client_for", lambda a: None)
    pool = _Pool()
    _run(acs.answer(pool, None, 11, 5, FakeEvent(), None, "привет", is_private=True))
    assert pool.rows == [("error", oc.ERROR)]


def test_quarantine_and_the_hourly_cap_are_unanswered_clients(wired, monkeypatch):
    pool = _Pool()
    wired["quarantined"] = True
    _run(acs.answer(pool, None, 11, 5, FakeEvent(), None, "привет", is_private=True))
    wired["quarantined"] = False
    monkeypatch.setattr(acs, "REPLIES_PER_HOUR", 0)
    _run(acs.answer(pool, None, 11, 5, FakeEvent(), None, "привет", is_private=True))
    assert pool.rows == [("error", oc.DEFERRED), ("error", oc.DEFERRED)]


def test_a_refused_send_is_an_unanswered_client_with_its_reason(wired):
    class ChatWriteForbiddenError(Exception):
        pass
    wired["client"] = FakeClient(fail=ChatWriteForbiddenError("CHAT_WRITE_FORBIDDEN"))
    pool = _Pool()
    _run(acs.answer(pool, None, 11, 5, FakeEvent(), None, "привет", is_private=True))
    assert pool.rows[0][0] == "error"


def test_a_handed_off_dialog_is_not_a_failure(wired):
    wired["reply"] = {"reply": None, "silent": True, "handoff": True}
    pool = _Pool()
    _run(acs.answer(pool, None, 11, 5, FakeEvent(), None, "алло", is_private=True))
    assert pool.rows == []


def test_the_report_names_the_engine():
    assert operation_health.ENGINE_LABELS["account_sales"] == "Менеджер продаж на аккаунтах"
    assert "account_sales_outcomes" in operation_health.BACKGROUND_SQL

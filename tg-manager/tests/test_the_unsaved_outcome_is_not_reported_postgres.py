"""Исход операции не записался — владельцу об успехе НЕ рапортуют.

РАЗРЫВ. Финал операции (`status`, `result`, `finished_at`) писался одной
попыткой через `_safe_execute`, а тот на сбое БД возвращает строку "ERROR" и
идёт дальше. Проверка ниже ловила только «ноль строк» (кто-то закрыл операцию
раньше нас), а "ERROR" под неё не подходит — поэтому после НЕЗАПИСАННОГО
финала выполнялось всё остальное завершение:

  * владельцу уходило «✅ выполнена» по операции, которая в его списке
    осталась «работает»;
  * исход уходил в метрики и подписанный аудит;
  * а строка так и висела 'running', и через сторож зависших та же операция
    поднималась заново — то есть владелец получал ВТОРОЙ отчёт о той же
    работе, а операция теряла единицу бюджета живучести.

Блип БД на закрытии — это не редкость: именно на закрытии операция делает
больше всего записей, а живёт она часами и переживает деплои.

Теперь финал пишется с одним повтором (как все решения о судьбе операции), а
если не записался и со второго раза — доклад, аудит и расписание
пропускаются: в БД операция честно осталась «работает», её поднимет сторож,
повтор пропустит сделанное по журналу целей и закроется сам. О самом сбое
человек узнаёт из `_watchdog_protective_failures` по счётчику
`infragram_op_close_write_failures_total`.

Нужен живой Postgres: проверяется РЕАЛЬНОЕ состояние строки очереди после
сбоя записи, а заглушка пула состояния не хранит. Рецепт запуска — в docstring
tests/test_account_lease_postgres.py.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 993077

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _mk():
        # Пул создаётся ВНУТРИ того же цикла, в котором будет работать: иначе
        # asyncpg привязывает его к другому циклу и пул не стартует вовсе.
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))
    _run(p.close())


class _FlakyPool:
    """Живой пул, у которого ЗАПИСЬ ФИНАЛА падает заданное число раз.

    Всё остальное идёт в настоящую базу: проверяем не арифметику заглушки, а
    состояние строки очереди после сбоя.
    """

    def __init__(self, real, fail_times: int):
        self._real = real
        self._left = int(fail_times)
        self.attempts = 0

    def _is_close(self, query: str) -> bool:
        # Терминальная запись — та, что ставит finished_at: возвраты в очередь
        # и отложенные повторы его не трогают.
        return "operation_queue" in query and "finished_at" in query

    async def execute(self, query, *args, **kw):
        if self._is_close(query):
            self.attempts += 1
            if self._left > 0:
                self._left -= 1
                raise RuntimeError("БД недоступна на записи финала")
        return await self._real.execute(query, *args, **kw)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _seed(pool, op_type="contacts_sync") -> int:
    op_id = _run(pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, total_items, "
        "                            label, started_at) "
        "VALUES($1,$2,'running',$3,3,'close-write test', now()) RETURNING id",
        OWNER, op_type, json.dumps({})))
    return int(op_id)


def _seed_accounts(pool, *accounts: tuple[int, int]) -> None:
    # Keep the fixture valid with the real NOT NULL columns and owner/phone
    # uniqueness. Neither value represents a real phone or Telegram session.
    _run(pool.executemany(
        "INSERT INTO tg_accounts(id,owner_id,phone,session_str,is_active,acc_status) "
        "VALUES($1,$2,$3,'synthetic-close-outcome',TRUE,'active')",
        [(account_id, owner_id, f"synthetic-close-outcome-{account_id}")
         for account_id, owner_id in accounts],
    ))


def _stand(monkeypatch, result: dict):
    """Исполнитель отработал успешно; доклад владельцу — под наблюдением."""
    from services import op_worker

    announced: list[tuple] = []
    metrics_seen: list[tuple[str, float]] = []

    async def _handler(pool, bot, op_id, owner_id, params):
        return dict(result)

    async def _announce(*a, **kw):
        announced.append(a)

    monkeypatch.setattr(op_worker, "handler_for", lambda op_type: _handler)
    monkeypatch.setattr(op_worker, "_announce_op_outcome", _announce)
    monkeypatch.setattr(
        op_worker, "_reliability_metric",
        lambda name, value=1.0, **lbl: metrics_seen.append((name, float(value))))
    # Повтор не должен удлинять тест на свою паузу.
    monkeypatch.setattr(op_worker, "_JOURNAL_READ_RETRY_DELAY_S", 0.01)
    return announced, metrics_seen


def test_a_blip_on_the_closing_write_does_not_lose_the_outcome(pool, monkeypatch):
    """Один сбой — финал всё равно записан, и отчёт владельцу один."""
    from services import op_worker

    announced, _metrics = _stand(monkeypatch, {"status": "done", "ok": 3, "failed": 0})
    op_id = _seed(pool)
    flaky = _FlakyPool(pool, fail_times=1)
    row = {"id": op_id, "owner_id": OWNER, "op_type": "contacts_sync", "params": "{}"}

    _run(op_worker._run_op_task(flaky, None, row))

    stored = _run(pool.fetchrow(
        "SELECT status, result FROM operation_queue WHERE id=$1", op_id))
    assert stored["status"] == "done", (
        "блип БД на записи финала потерял исход доведённой операции: статус "
        f"{stored['status']!r} (попыток записи: {flaky.attempts})")
    assert len(announced) == 1, f"отчёт владельцу ушёл {len(announced)} раз(а)"


def test_an_unsaved_outcome_is_not_announced_as_done(pool, monkeypatch):
    """Финал не записался даже с повтором — об успехе не рапортуем."""
    from services import op_worker

    announced, metrics_seen = _stand(
        monkeypatch, {"status": "done", "ok": 3, "failed": 0})
    op_id = _seed(pool)
    flaky = _FlakyPool(pool, fail_times=99)
    row = {"id": op_id, "owner_id": OWNER, "op_type": "contacts_sync", "params": "{}"}

    _run(op_worker._run_op_task(flaky, None, row))

    assert flaky.attempts >= 2, (
        f"запись финала не повторили: попыток {flaky.attempts} — решение о "
        "судьбе операции обязано переживать блип БД")
    assert not announced, (
        "владельцу доложили «выполнена» по операции, чей исход в БД не "
        "сохранён: в списке она осталась «работает», её поднимет сторож "
        "зависших, и тот же отчёт придёт второй раз")
    assert _run(pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1", op_id)) == "running", (
        "строка очереди не в том состоянии, которое предполагает сценарий — "
        "тест не показателен")
    assert ("infragram_op_close_write_failures_total", 1.0) in metrics_seen, (
        "незаписанный финал не оставил следа, по которому человека "
        f"предупредит сторож защитных записей: {metrics_seen}")


def test_a_cancellation_that_was_not_saved_is_not_announced(pool, monkeypatch):
    """Та же честность на пути отмены — он результат записи не смотрел вовсе.

    Отмена закрывалась одним UPDATE без проверки: и «строку закрыл кто-то
    другой», и «запись не прошла» уходили владельцу как состоявшаяся отмена с
    цифрами. А операция оставалась 'running', её поднимал сторож зависших — и
    она продолжала работу, про которую владельцу уже сказали «остановлено».
    """
    from services import op_worker

    announced, metrics_seen = _stand(monkeypatch, {})
    op_id = _seed(pool)
    flaky = _FlakyPool(pool, fail_times=99)

    _run(op_worker._finish_cancelled_op(
        flaky, op_id, OWNER, "contacts_sync", {}, {"ok": 2, "failed": 0}, 1.0))

    assert flaky.attempts >= 2, (
        f"запись отмены не повторили: попыток {flaky.attempts}")
    assert not announced, (
        "владельцу доложили об отмене, которой в БД нет: операция осталась "
        "«работает» и продолжит работу после сторожа зависших")
    assert _run(pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1", op_id)) == "running"
    assert ("infragram_op_close_write_failures_total", 1.0) in metrics_seen, (
        f"незаписанная отмена не оставила следа: {metrics_seen}")


def test_a_cancellation_survives_a_blip(pool, monkeypatch):
    """Один сбой записи — отмена всё равно сохранена и доложена один раз."""
    from services import op_worker

    announced, _metrics = _stand(monkeypatch, {})
    op_id = _seed(pool)
    flaky = _FlakyPool(pool, fail_times=1)

    _run(op_worker._finish_cancelled_op(
        flaky, op_id, OWNER, "contacts_sync", {}, {"ok": 2, "failed": 0}, 1.0))

    assert _run(pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1", op_id)) == "cancelled", (
        "блип БД потерял отмену: владелец нажал «Остановить», а операция "
        "осталась в работе")
    assert len(announced) == 1, f"отчёт об отмене ушёл {len(announced)} раз(а)"

def test_a_broken_keyboard_still_delivers_the_saved_result(pool, monkeypatch):
    """An optional callback failure cannot suppress the owner's report or link."""
    from unittest.mock import AsyncMock

    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from services import op_worker

    announced, _metrics = _stand(
        monkeypatch, {"status": "done", "ok": 3, "failed": 0, "summary": "Готово: 3"})
    op_id = _seed(pool)
    row = {"id": op_id, "owner_id": OWNER, "op_type": "contacts_sync", "params": "{}"}
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(op_worker.db, "notify_if_enabled", notify)

    def broken_button(*args, **kwargs):
        raise ValueError("callback_data is too long")

    monkeypatch.setattr(InlineKeyboardBuilder, "button", broken_button)
    _run(op_worker._run_op_task(pool, None, row))

    assert _run(pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1", op_id)) == "done"
    assert len(announced) == 1
    reports = [call for call in notify.await_args_list
               if call.kwargs.get("dedup_key") == f"done:{op_id}"]
    assert len(reports) == 1
    assert "Готово: 3" in reports[0].args[4]
    assert reports[0].kwargs["reply_markup"] is None
    assert reports[0].kwargs["link"] == {"fn": "openOpDetail", "arg": op_id}


@pytest.mark.parametrize("fail_times", [1, 2])
def test_runtime_conclusion_and_queue_ack_are_distinct(pool, monkeypatch, caplog, fail_times):
    import logging

    from services import op_worker
    caplog.set_level(logging.INFO, logger=op_worker.log.name)
    announced, _ = _stand(monkeypatch, {"status":"done","ok":3,"failed":0,
                                       "summary":"private-synthetic-summary"})
    op_id = _seed(pool)
    flaky = _FlakyPool(pool, fail_times)
    row = {"id":op_id,"owner_id":OWNER,"op_type":"contacts_sync","params":"{}"}
    _run(op_worker._run_op_task(flaky, None, row))
    computed = next((i for i,x in enumerate(caplog.messages)
                     if "phase=result_computed" in x and f"op_id={op_id} " in x), None)
    assert computed is not None
    assert "private-synthetic-summary" not in caplog.messages[computed]
    expected = "terminal_write_confirmed" if fail_times==1 else "terminal_write_unconfirmed"
    witnessed = [i for i,x in enumerate(caplog.messages) if expected in x and f"op={op_id}" in x]
    assert len(witnessed)==1 and witnessed[0]>computed
    state = _run(pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id))
    assert state==("done" if fail_times==1 else "running")
    assert len(announced)==(1 if fail_times==1 else 0)


@pytest.mark.parametrize("phase", ["after-ack", "after-ack-status-outage", "closed-elsewhere", "before-close"])
def test_report_error_cannot_disable_an_account_after_a_saved_outcome(
    pool, monkeypatch, caplog, phase,
):
    from urllib.parse import urlsplit
    from unittest.mock import AsyncMock

    from services import infra_memory, op_worker

    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    _, metrics = _stand(monkeypatch, {"status": "done", "ok": 3, "failed": 0})
    account_id = 91039751
    op_id = _seed(pool)
    marker = "synthetic-private-report-detail"
    error = RuntimeError("SESSION_REVOKED: " + marker)
    retry = AsyncMock(return_value=True)
    failed = False
    async def broken_report(*args, **kwargs):
        nonlocal failed
        failed = True
        raise error

    announce = AsyncMock(side_effect=broken_report)
    memory = []
    monkeypatch.setattr(op_worker, "_maybe_requeue", retry)
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(infra_memory, "record_account_op", lambda *a, **kw: memory.append(kw))

    class StatusReader:
        reads = 0

        async def fetchrow(self, query, *args, **kwargs):
            if failed and query == "SELECT status FROM operation_queue WHERE id=$1":
                self.reads += 1
                if phase == "after-ack-status-outage":
                    raise ConnectionError("synthetic status read unavailable")
            return await pool.fetchrow(query, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(pool, name)

    reader = StatusReader()
    if phase in {"before-close", "closed-elsewhere"}:
        async def fail_before_own_close(*args):
            nonlocal failed
            if phase == "closed-elsewhere":
                await pool.execute(
                    "UPDATE operation_queue SET status='cancelled', finished_at=now() WHERE id=$1",
                    op_id,
                )
            failed = True
            raise error
        monkeypatch.setattr(op_worker, "handler_for", lambda _: fail_before_own_close)

    row = {"id": op_id, "owner_id": OWNER, "op_type": "contacts_sync",
           "params": {"account_ids": [account_id]}}
    _seed_accounts(pool, (account_id, OWNER))
    try:
        _run(op_worker._run_op_task(reader, None, row))
        state = _run(pool.fetchrow(
            "SELECT is_active,acc_status,status_reason FROM tg_accounts WHERE id=$1", account_id))
        saved = _run(pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id))
        if phase == "before-close":
            assert (state["is_active"], state["acc_status"], saved) == (True, "active", "running")
            assert state["status_reason"] is None
            retry.assert_awaited_once()
            assert reader.reads == 1
            assert not any(name == "infragram_op_report_after_close_total" for name, _ in metrics)
        else:
            expected = "cancelled" if phase == "closed-elsewhere" else "done"
            assert (state["is_active"], state["acc_status"], saved) == (True, "active", expected)
            assert state["status_reason"] is None
            assert reader.reads == (1 if phase == "closed-elsewhere" else 0)
            assert [m for m in metrics if m[0] == "infragram_op_report_after_close_total"] == [
                ("infragram_op_report_after_close_total", 1.0)]
            assert marker not in caplog.text
            assert not any(item.get("success") is False for item in memory)
            retry.assert_not_awaited()
    finally:
        _run(pool.execute("DELETE FROM tg_accounts WHERE id=$1", account_id))


@pytest.mark.parametrize("mode", ["owned", "transferred", "foreign", "mixed", "same-owner-batch", "collision"])
def test_outer_session_failure_never_infers_failed_account_from_selection(pool, monkeypatch, caplog, mode):
    from urllib.parse import urlsplit
    from unittest.mock import AsyncMock

    from services import infra_memory, op_worker

    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    _stand(monkeypatch, {"status": "done", "ok": 1, "failed": 0})
    own_id, foreign_id = 9601101, 9601102
    foreign_owner = OWNER + 1
    op_id = _seed(pool)
    detail = "synthetic-private-session-detail"

    async def fail(*_):
        if mode == "transferred":
            await pool.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", foreign_owner, own_id)
        kind = "AUTH_KEY_DUPLICATED" if mode == "collision" else "SESSION_REVOKED"
        raise RuntimeError(kind + ": " + detail)

    monkeypatch.setattr(op_worker, "handler_for", lambda _: fail)
    monkeypatch.setattr(op_worker, "_maybe_requeue", AsyncMock(return_value=True))
    monkeypatch.setattr(infra_memory, "record_account_op", lambda *a, **k: None)
    second_owner = OWNER if mode == "same-owner-batch" else foreign_owner
    _seed_accounts(pool, (own_id, OWNER), (foreign_id, second_owner))
    try:
        ids = [own_id, foreign_id] if mode in {"mixed", "same-owner-batch"} else [
            foreign_id if mode == "foreign" else own_id,
        ]
        row = {"id": op_id, "owner_id": OWNER, "op_type": "contacts_sync",
               "params": {"account_ids": ids}}
        _run(op_worker._run_op_task(pool, None, row))
        accounts = _run(pool.fetch(
            "SELECT owner_id, is_active, acc_status, status_reason FROM tg_accounts "
            "WHERE id=ANY($1::bigint[]) ORDER BY id", [own_id, foreign_id]))
        assert tuple(accounts[1]) == (second_owner, True, "active", None)
        expected_owner = foreign_owner if mode == "transferred" else OWNER
        assert tuple(accounts[0]) == (expected_owner, True, "active", None)
        if mode != "collision":
            assert "session_failure_unattributed" in caplog.text
            assert detail not in caplog.text
    finally:
        _run(pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::bigint[])", [own_id, foreign_id]))

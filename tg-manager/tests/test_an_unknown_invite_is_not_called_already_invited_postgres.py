"""Цель, чей исход потерялся при обрыве прогона, — «исход неизвестен», не «уже приглашён».

Находка Q в сквозном сценарии (COORDINATION.md, 22.12 15:40 UTC, п.4):
исполнитель умер на второй цели из трёх. После возврата в очередь эта цель не
приглашается — так и задумано: пачка метится в invite_target_log ДО отправки
(`_premark_invite_targets`), чтобы обрыв не позвал человека дважды. Но итог
говорил «✅ Добавлено 1/1» и «Пропущено уже приглашённых: 2», а в журнале по
этой цели не было ни строки.

Теперь цели, помеченные ЭТОЙ операцией без исхода в журнале, считаются
отдельно («❔ исход неизвестен, повторно не зовём») и получают строку журнала
с кодом outcome_unknown — один раз, на повторном возврате вторая не пишется.
"""
from __future__ import annotations

import asyncio
import os
from urllib.parse import urlsplit

import pytest

from services import op_worker, outcome_codes

OWNER = 2050071190
GROUP = "@unknown_after_revive"


def test_the_code_is_known_and_not_retried():
    assert outcome_codes.label("outcome_unknown").startswith("Исход неизвестен")
    assert not outcome_codes.is_retryable("outcome_unknown")


def test_the_worker_counts_and_journals_them_apart():
    import inspect

    src = inspect.getsource(op_worker._exec_mass_invite)
    assert "if key in _unknown_keys:" in src and "_outcome_unknown += 1" in src
    assert "_outcomes.OUTCOME_UNKNOWN) for t in _unknown_new" in src
    assert "❔ Исход неизвестен" in src


@pytest.fixture()
def dsn():
    value = os.getenv("INFRAGRAM_TEST_DSN", "")
    if not value:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    assert urlsplit(value).hostname in {"127.0.0.1", "::1", "localhost"}
    return value


def test_only_this_operations_unsettled_marks_are_unknown(dsn):
    import asyncpg

    async def go():
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(op_worker._INVITE_LOG_DDL)
            tx = conn.transaction()
            await tx.start()
            try:
                # operation_log ссылается на operation_queue: нужна настоящая операция.
                op_id = await conn.fetchval(
                    "INSERT INTO operation_queue(owner_id, op_type, status) "
                    "VALUES($1, 'mass_invite', 'running') RETURNING id", OWNER)
                for target, op in (("alice", op_id), ("Bob", op_id), ("carol", op_id),
                                   ("dave", op_id + 1)):
                    await conn.execute(
                        "INSERT INTO invite_target_log(owner_id, group_key, target, op_id) "
                        "VALUES($1,$2,$3,$4)", OWNER, GROUP, target, op)
                # alice приглашена (исход есть), carol уже отмечена «неизвестно».
                await conn.execute(
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,1,'alice','ok','joined','ok')", op_id)
                await conn.execute(
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,0,'carol','skip','…','outcome_unknown')", op_id)
                keys, new = await op_worker._load_unsettled_premarks(conn, OWNER, GROUP, op_id)
            finally:
                await tx.rollback()
            return keys, new
        finally:
            await conn.close()

    keys, new = asyncio.run(go())
    from services.contact_opt_out import compare_key

    assert keys == {compare_key("Bob"), compare_key("carol")}, keys
    assert new == ["Bob"], "строку журнала пишем один раз: у carol она уже есть"

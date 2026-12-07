"""Прод-инвариант (Этап 5, «падения операций»): при КРАШЕ операции аккаунты
обязаны освобождаться (in_operation=FALSE), слот параллельности — освобождаться,
статус операции — становиться 'failed'. Иначе аккаунты застревают «занятыми» до
рестарта и все дальнейшие операции с ними молча пропускаются.

Инвариант держится несколькими механизмами; тест сторожит их от регресса при
рефакторинге (op_worker импортирует telethon → проверяем исходником)."""
from __future__ import annotations

import ast
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _function(source, name):
    node = next(
        node for node in ast.parse(source).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )
    return ast.get_source_segment(source, node)


def test_run_op_task_releases_on_crash():
    ow = _read("services/op_worker.py")
    body = ow[ow.index("async def _run_op_task"):ow.index("async def _exec_bulk_bot_edit")]
    # except-ветка закрывает операцию терминальным статусом. Он пишется
    # ПАРАМЕТРОМ, а не литералом: операция, успевшая взять часть целей,
    # называется 'partial' (см. services/op_status.classify_final), и сверка по
    # литералу 'failed' ломалась бы ровно на том, что статус стал честным.
    assert "op_status.classify_final(" in body, (
        "статус при крахе снова решается не по счётчикам"
    )
    assert re.search(r"UPDATE operation_queue SET status=\$\d", body), (
        "крах не закрывает операцию — она навсегда осталась бы 'running'"
    )
    # finally ОБЯЗАН освобождать аккаунты и слот параллельности
    fin = body[body.rindex("finally:"):]
    assert "release_operation_accounts(op_id)" in fin
    assert "_active_op_ids.discard(op_id)" in fin


def test_release_operation_accounts_resets_flag():
    ow = _read("services/op_worker.py")
    release = _function(ow, "release_operation_accounts")
    assert "_operation_account_locks.pop(op_id" in release
    assert "_discard_confirmed_holder_locked(" in release
    assert "_accounts_in_use.discard" in _function(ow, "_discard_confirmed_holder_locked")
    # Release reaches the replica-scoped DB update via the guarded helper.
    assert "await _finish_daily_guarded_release(freed)" in release
    assert "await _db_release(ids)" in _function(ow, "_finish_daily_guarded_release")
    rel = _function(ow, "_db_release")
    assert "in_operation   = FALSE" in rel
    assert "op_lease_owner = $2" in rel, "освобождение должно скоупиться своей репликой"


def test_claim_registers_accounts_per_op():
    """Аккаунты, взятые исполнителем, регистрируются под op_id — иначе finally
    их не освободит."""
    ow = _read("services/op_worker.py")
    batch = _function(ow, "_claim_available_accounts")
    calls = {
        node.func.id for node in ast.walk(ast.parse(batch))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert {"_claim_shared", "_claim_with_provisional"} <= calls
    assert "_operation_account_locks.setdefault(op_id" in batch
    shared = _function(ow, "_claim_shared")
    assert "_claim_with_provisional(" in shared
    assert "_operation_account_locks.setdefault(op_id" in shared
    confirmed = _function(ow, "_claim_with_provisional")
    assert "_operation_account_locks.setdefault(op_id" in confirmed


def test_stale_reset_on_startup_exists():
    """Страховка от жёсткого kill процесса: сброс залипших in_operation на старте.

    Сброс обязан быть ИЗБИРАТЕЛЬНЫМ: освобождать протухшие/бесхозные/свои аренды,
    но НЕ живые аренды другой реплики — иначе рестарт одного контейнера снимал бы
    защиту с сессий, которые прямо сейчас держит другой (AUTH_KEY_DUPLICATED).
    """
    ow = _read("services/op_worker.py")
    i = ow.index("async def reset_stale_in_operation")
    seg = ow[i:i + 1600]
    assert "in_operation   = FALSE" in seg
    assert "op_lease_until < now()" in seg, "протухшая аренда должна освобождаться"
    assert "op_lease_owner = $1" in seg, "своя аренда должна освобождаться"
    assert "WHERE in_operation = TRUE\n                  AND (" in seg, (
        "безусловный сброс всех флагов освобождал бы живые аренды соседних реплик"
    )

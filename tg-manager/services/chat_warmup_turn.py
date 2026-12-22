"""Исполнитель хода прогрева в чатах (S1): один ход сессии — одна операция.

Ход ставит диспетчер прогрева (services/chat_warmup.run) с params
{"session_id": N, "scheduled": True}: уведомлений владельцу у плановых ходов нет,
как у фермы. Сам ход играет chat_warmup.play_turn — тот же, что раньше крутил
фоновый цикл: аккаунт берётся атомарным захватом очереди
(op_worker.try_claim_account) и отпускается в конце хода.

Журнал операции: одна строка на ход — target = чат сессии, acc_id = кто говорил,
status ok / skip / error, код итога из services/outcome_codes. Журнал сессии
(chat_warmup_log) пишется, как раньше: на нём экран сессии в мини-аппе.

Повтора у хода нет (max_retries 0): следующий ход поставит диспетчер, а
повтор упавшего хода мог бы написать в чат второй раз.
"""
from __future__ import annotations

from services import chat_warmup as _cw
from services import outcome_codes as _oc

_SESSION_SQL = "SELECT * FROM chat_warmup_sessions WHERE id=$1 AND owner_id=$2"


def turn_result(turn: dict, target: str) -> dict:
    """Итог операции по итогу хода. Сорванный ход — не провал операции: о нём
    говорят журнал и отчёт о сбоях, а не уведомление на каждый ход."""
    ok = int(turn["status"] == "ok")
    failed = int(turn["status"] == "error")
    label = _oc.label(turn["code"]) or turn["code"]
    summary = (f"Прогрев в чате {target}: " + ("ход сделан" if ok else label)
               + (f" — {turn['reason']}" if turn.get("reason") and not ok else ""))
    return {"status": "done", "ok": ok, "failed": failed,
            "skipped": int(not ok and not failed), "summary": summary[:500],
            "outcome": turn["code"], "notify_owner": False}


async def exec_chat_warmup(pool, bot, op_id: int, owner_id: int, params: dict) -> dict:
    sid = int((params or {}).get("session_id") or 0)
    row = await pool.fetchrow(_SESSION_SQL, sid, int(owner_id)) if sid else None
    if row is None or row["status"] != "active":
        turn = {"status": "skip", "code": _oc.SESSION_STOPPED,
                "reason": "Сессия прогрева остановлена или удалена — ход не нужен",
                "account_id": None, "kind": "turn"}
        target = str(row["chat_ref"]) if row is not None else f"сессия #{sid}"
    else:
        session = dict(row)
        target = str(session.get("chat_ref") or f"сессия #{sid}")
        turn = await _cw.play_turn(pool, session)
    # Громкий писатель журнала: сбой записи виден в логе и на графике. Слово
    # статуса — из словаря читателей (ok / skip / error).
    from services import op_worker
    await op_worker._journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
        "VALUES($1, 1, $2, CASE $3::text WHEN 'ok' THEN 'ok' WHEN 'error' THEN 'error' "
        "ELSE 'skip' END, $4, $5, $6)",
        int(op_id), target, turn["status"], (turn.get("reason") or turn.get("kind") or "")[:500],
        turn.get("account_id"), turn["code"],
        log_ctx=f"[chat_warmup op={op_id}]", where="chat_warmup")
    return turn_result(turn, target)

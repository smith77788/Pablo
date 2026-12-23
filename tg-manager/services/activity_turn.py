"""Исполнитель дня активности в своих ресурсах (S1): один день сессии — одна
операция resource_activity.

День ставит фоновый цикл (activity_engine.run_activity_loop) при включённом
рубильнике ACTIVITY_VIA_QUEUE, с params {"session_id": N, "scheduled": True}:
уведомлений владельцу у плановой операции нет, как у такта фермы. Сам день —
тот же run_resource_activity_session: аккаунты берутся атомарным захватом
очереди и отпускаются после каждого.

Журнал операции: строка на действие — target = ресурс, acc_id = аккаунт,
status ok / error, код итога из services/outcome_codes. Журнал сессии
(resource_activity_log) пишется, как раньше. Повтора у дня нет (max_retries 0):
следующий день поставит цикл, а повтор упавшего мог бы сделать действия дважды.
"""
from __future__ import annotations

from services import activity_engine as _ae
from services import outcome_codes as _oc

_SESSION_SQL = "SELECT * FROM resource_activity_sessions WHERE id=$1 AND owner_id=$2"


def day_result(res: dict) -> dict:
    """Итог операции по итогу дня. Сорванные действия — не провал операции:
    о них говорят журнал и отчёт о сбоях, а не уведомление каждый день."""
    ok, failed = int(res.get("actions_ok") or 0), int(res.get("actions_fail") or 0)
    summary = f"Активность в своих ресурсах: действий {ok + failed}, удачных {ok}"
    if res.get("skipped_reason"):
        summary = f"Активность в своих ресурсах: {res['skipped_reason']}"
    return {"status": "done", "ok": ok, "failed": failed, "summary": summary,
            "completed": bool(res.get("completed")), "notify_owner": False}


async def exec_resource_activity(pool, bot, op_id: int, owner_id: int, params: dict) -> dict:
    sid = int((params or {}).get("session_id") or 0)
    row = await pool.fetchrow(_SESSION_SQL, sid, int(owner_id)) if sid else None
    if row is None or row["status"] != "active":
        return day_result({"skipped_reason": "сессия остановлена или удалена — день не нужен"})
    step = {"n": 0}

    async def journal(acc_id: int, action: str, ref: str, success: bool, error) -> None:
        from services import op_worker
        step["n"] += 1
        await op_worker._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
            "VALUES($1, $2, $3, CASE WHEN $4::bool THEN 'ok' ELSE 'error' END, $5, $6, $7)",
            int(op_id), step["n"], str(ref), bool(success),
            (action if success else f"{action}: {error or 'не удалось'}")[:500], int(acc_id),
            _oc.OK if success else _oc.classify_message(str(error or "")),
            log_ctx=f"[resource_activity op={op_id}]", where="resource_activity")

    return day_result(await _ae.run_resource_activity_session(pool, dict(row), journal=journal))

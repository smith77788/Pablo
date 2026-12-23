"""Исполнитель дня активности в своих ресурсах (S1): один день сессии — одна
операция resource_activity.

День ставит фоновый цикл (activity_engine.run_activity_loop) при включённом
рубильнике ACTIVITY_VIA_QUEUE, с params {"session_id": N, "scheduled": True}:
уведомлений владельцу у плановой операции нет, как у такта фермы. Сам день —
тот же run_resource_activity_session: аккаунты берутся атомарным захватом
очереди и отпускаются после каждого.

Срок операции дня — _DAY_BUDGET_S (35 минут, как такт фермы _TEND_BUDGET_S):
день со многими действиями держал бы слот исполнителя владельца час и
больше, а слотов у владельца три. К сроку операция кончается, остаток дня —
следующей плановой операцией с params.from_acc; она встаёт в очередь позже
ручных операций владельца, поставленных за это время, и они получают слот
первыми. День засчитывается последней операцией.

Журнал операции: строка на действие — target = ресурс, acc_id = аккаунт,
status ok / error, код итога из services/outcome_codes. Журнал сессии
(resource_activity_log) пишется, как раньше. Повтора у дня нет (max_retries 0):
следующий день поставит цикл, а повтор упавшего мог бы сделать действия дважды.
"""
from __future__ import annotations

import logging
import time

from services import activity_engine as _ae
from services import outcome_codes as _oc

log = logging.getLogger(__name__)

_SESSION_SQL = "SELECT * FROM resource_activity_sessions WHERE id=$1 AND owner_id=$2"

# Срок одной операции дня, как у такта фермы (resource_farm_ops._TEND_BUDGET_S).
_DAY_BUDGET_S = 35 * 60


def day_result(res: dict) -> dict:
    """Итог операции по итогу дня. Сорванные действия — не провал операции:
    о них говорят журнал и отчёт о сбоях, а не уведомление каждый день."""
    ok, failed = int(res.get("actions_ok") or 0), int(res.get("actions_fail") or 0)
    summary = f"Активность в своих ресурсах: действий {ok + failed}, удачных {ok}"
    if res.get("skipped_reason"):
        summary = f"Активность в своих ресурсах: {res['skipped_reason']}"
    return {"status": "done", "ok": ok, "failed": failed, "summary": summary,
            "completed": bool(res.get("completed")), "notify_owner": False,
            **({"continued_from_acc": int(res["next_acc"])} if res.get("next_acc") is not None
               else {})}


async def continue_day(pool, owner_id: int, sid: int, next_acc: int, day: int) -> int | None:
    """Остаток дня — следующей плановой операцией. Живая проверка не нужна:
    текущая операция ещё идёт и сама ставит продолжение."""
    from services import operation_bus
    return await operation_bus.submit(
        pool, int(owner_id), "resource_activity",
        {"session_id": int(sid), "scheduled": True, "from_acc": int(next_acc)},
        label=f"Активность в своих ресурсах: день {int(day)}, продолжение")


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

    start_at = max(0, int((params or {}).get("from_acc") or 0))
    res = await _ae.run_resource_activity_session(
        pool, dict(row), journal=journal, deadline=time.monotonic() + _DAY_BUDGET_S,
        start_at=start_at)
    if res.get("next_acc") is not None:
        try:
            await continue_day(pool, owner_id, sid, int(res["next_acc"]),
                               int(row["current_day"] or 0) + 1)
        except Exception:
            # Продолжение не встало — засчитываем день как есть: иначе цикл
            # через час начнёт его заново с первого аккаунта и повторит действия.
            log.warning(
                "resource_activity: продолжение дня сессии %s не поставлено — день засчитан",
                sid, exc_info=True)
            await pool.execute(
                "UPDATE resource_activity_sessions SET current_day=current_day+1, "
                "last_run_at=NOW(), status=CASE WHEN status='active' "
                "AND current_day+1 >= target_days THEN 'completed' ELSE status END "
                "WHERE id=$1", sid)
            res = {**res, "next_acc": None}
    return day_result(res)

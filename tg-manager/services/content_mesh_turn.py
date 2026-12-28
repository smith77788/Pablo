"""Исполнитель доставок сетки контента (S1): созревшие доставки одной сетки —
одна операция content_mesh.

Операцию ставит цикл сетки (content_mesh.run) при включённом рубильнике
MESH_VIA_QUEUE, с params {"mesh_id": N, "scheduled": True}: уведомлений
владельцу у плановой операции нет, как у такта фермы. Опрос источника (чтение
новых постов) остаётся в цикле: он ничего не публикует, а операция на каждый
опрос раз в две минуты засорила бы очередь.

Журнал операции: строка на доставку — target = канал-цель, acc_id = аккаунт
сетки, status ok / skip / error, код итога из services/outcome_codes. Статус
доставки в mesh_queue пишется, как раньше. Повтора у операции нет
(max_retries 0): недоставленное остаётся в mesh_queue и уйдёт в следующей.
"""
from __future__ import annotations

import asyncio

from services import content_mesh as _cm

_DUE_SQL = ("SELECT * FROM mesh_queue WHERE mesh_id=$1 AND status='pending' "
            "AND scheduled_at <= NOW() ORDER BY scheduled_at LIMIT 50")


def batch_result(rows: list[dict]) -> dict:
    """Итог операции по доставкам. Сорванная доставка — не провал операции:
    о ней говорят журнал и отчёт о сбоях, а не уведомление на каждый пост."""
    ok = sum(1 for r in rows if r["status"] == "ok")
    failed = sum(1 for r in rows if r["status"] == "error")
    return {"status": "done", "ok": ok, "failed": failed,
            "skipped": len(rows) - ok - failed,
            "summary": f"Сетка контента: доставок {len(rows)}, удачных {ok}",
            "notify_owner": False}


async def exec_content_mesh(pool, bot, op_id: int, owner_id: int, params: dict) -> dict:
    from services import op_worker
    mid = int((params or {}).get("mesh_id") or 0)
    mesh = (await pool.fetchrow("SELECT id FROM content_meshes WHERE id=$1 AND owner_id=$2",
                                mid, int(owner_id)) if mid else None)
    if mesh is None:
        return batch_result([])
    done: list[dict] = []
    for item in await pool.fetch(_DUE_SQL, mid):
        res = await _cm._process_delivery(pool, item)
        done.append(res)
        await op_worker._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
            "VALUES($1, $2, $3, CASE $4::text WHEN 'ok' THEN 'ok' WHEN 'error' THEN 'error' "
            "ELSE 'skip' END, $5, $6, $7)",
            int(op_id), len(done), str(res["target"]), res["status"], res.get("reason") or "",
            res.get("account_id"), res["code"],
            log_ctx=f"[content_mesh op={op_id}]", where="content_mesh")
        await asyncio.sleep(3)
    return batch_result(done)

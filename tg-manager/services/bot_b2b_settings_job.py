"""Apply one whitelisted setting to an explicitly queued list of owned bots."""
from __future__ import annotations

import asyncio

import aiohttp

from services import bot_settings

CAP = 200
_PACE_S = 8.0


async def plan(pool, owner_id: int, *, limit: int, only_disabled: bool) -> tuple[list[int], int]:
    # COUNT(*) works even when a page is capped, with one scoped projection.
    rows = await pool.fetch("""
        SELECT bot_id, count(*) OVER() AS eligible
          FROM managed_bots
         WHERE added_by=$1 AND is_active AND deleted_at IS NULL
           AND NULLIF(btrim(token), '') IS NOT NULL
           AND (NOT $3::bool OR COALESCE(b2b_enabled, FALSE)=FALSE)
         ORDER BY bot_id LIMIT $2
    """, owner_id, min(CAP, max(1, limit)), only_disabled)
    return ([r["bot_id"] for r in rows], int(rows[0]["eligible"]) if rows else 0)


async def run(pool, op_id: int, owner_id: int, params: dict, *, attempt) -> dict:
    ids = params.get("settings_bot_ids")
    if (not isinstance(ids, list) or not 1 <= len(ids) <= CAP
            or any(type(v) is not int or not 0 < v < 2**52 for v in ids)
            or len(set(ids)) != len(ids)):
        return {"status": "failed", "ok": 0, "failed": 1,
                "summary": "Список ботов не подтверждён. Создайте задачу заново."}
    if attempt is None or (op_id, owner_id) != attempt[:2]:
        return {"status": "failed", "ok": 0, "failed": len(ids),
                "summary": "Исполнение задачи не подтверждено."}

    async def active():
        return await pool.fetchval("""
            SELECT 1 FROM operation_queue
             WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4
               AND status='running' AND pause_requested IS NOT TRUE
               AND requires_approval IS NOT TRUE
        """, *attempt)

    enabled = 0
    processed = 0
    notices = []
    async with aiohttp.ClientSession() as session:
        for index, bot_id in enumerate(ids):
            if index:
                await asyncio.sleep(_PACE_S)
            try:
                if not await active():
                    break
                row = await pool.fetchrow("""
                    SELECT token, username FROM managed_bots
                     WHERE bot_id=$1 AND added_by=$2 AND is_active AND deleted_at IS NULL
                       AND NULLIF(btrim(token), '') IS NOT NULL
                """, bot_id, owner_id)
                label = f"@{row['username']}" if row and row["username"] else "Бот"
                if not row:
                    notices.append("Бот больше не подключён к этому рабочему пространству.")
                else:
                    async def before_write():
                        if not await active():
                            return False
                        return bool(await pool.fetchval("""
                            SELECT 1 FROM managed_bots
                             WHERE bot_id=$1 AND added_by=$2 AND token=$3
                               AND is_active AND deleted_at IS NULL
                        """, bot_id, owner_id, row["token"]))

                    await bot_settings.update_settings(
                        session, row["token"], bot_id, {"can_communicate_with_bots": True},
                        before_write=before_write,
                    )
                    saved = await pool.execute("""
                        UPDATE managed_bots SET b2b_enabled=TRUE, b2b_checked_at=now()
                         WHERE bot_id=$1 AND added_by=$2 AND token=$3
                           AND is_active AND deleted_at IS NULL
                    """, bot_id, owner_id, row["token"])
                    if saved != "UPDATE 1":
                        notices.append(f"{label}: Telegram подтвердил настройку, запись в Infragram не сохранена.")
                    else:
                        enabled += 1
                processed += 1
            except bot_settings.BotSettingsError as exc:
                processed += 1
                notices.append(f"{label}: {exc}")
                if exc.status == 429:
                    retry = f" через {exc.retry_after} с" if exc.retry_after else " позже"
                    notices.append(f"Telegram ограничил частоту. Остальные не отправлены; повторите{retry}.")
                    break
            except Exception:
                # Neither secret transport errors nor an unconfirmed result leave the worker.
                notices.append("Не удалось подтвердить состояние задачи или сохранить результат.")
                break
            try:
                await pool.execute("""
                    UPDATE operation_queue SET done_items=$5
                     WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 AND status='running'
                """, *attempt, processed)
            except Exception:
                notices.append("Журнал прогресса недоступен. Оставшиеся запросы не отправлены.")
                break
    failed = len(ids) - enabled
    summary = f"Bot-to-bot: Telegram подтвердил и Infragram записал {enabled} из {len(ids)}."
    if notices:
        summary += "\n" + "\n".join(notices[:15])
    return {"status": "done" if not failed else "partial" if enabled else "failed",
            "enabled": enabled, "ok": enabled, "failed": failed, "summary": summary}

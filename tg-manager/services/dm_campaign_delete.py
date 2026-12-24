"""Удаление DM-кампании: одна дверь для бота и мини-аппа.

Бот и мини-апп удаляли кампанию своим DELETE и не смотрели на статус. Вместе со
строкой кампании каскадом уходит журнал отправок (dm_campaign_log) — тот, по
которому рассылка не пишет человеку дважды. Удалить идущую кампанию значило
стереть этот журнал на ходу. Теперь идущую кампанию сначала ставят на паузу, а
удаление пишется в журнал ручных действий.
"""
from __future__ import annotations

RUNNING_REFUSAL = "Кампания сейчас рассылает. Поставьте её на паузу, потом удалите."
MISSING_REFUSAL = "Кампания не найдена: её уже удалили."


async def delete_campaign(pool, owner_id: int, campaign_id: int) -> str | None:
    """Удалить свою кампанию, если она не рассылает. → None или текст отказа."""
    deleted = await pool.fetchval(
        "DELETE FROM dm_campaigns WHERE id=$1 AND owner_id=$2 "
        "AND status IS DISTINCT FROM 'running' RETURNING id",
        int(campaign_id), int(owner_id))
    if deleted is None:
        status = await pool.fetchval(
            "SELECT status FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
            int(campaign_id), int(owner_id))
        return RUNNING_REFUSAL if status == "running" else MISSING_REFUSAL
    from database.db import record_manual_action

    await record_manual_action(pool, int(owner_id), "dm_campaign_delete",
                               target=str(int(campaign_id)))
    return None


async def answer_text(pool, owner_id: int, campaign_id: int) -> str:
    """Ответ кнопки «Удалить» в боте: «Удалено» или причина, почему нет."""
    import logging

    try:
        refusal = await delete_campaign(pool, owner_id, campaign_id)
    except Exception as exc:
        logging.getLogger(__name__).warning("dm campaign delete: %s", type(exc).__name__)
        return "Не удалось удалить кампанию, попробуйте ещё раз."
    return refusal or "🗑️ Удалено"

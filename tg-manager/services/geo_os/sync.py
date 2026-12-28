"""Исполнитель операции geo_sync: правки созданных ресурсов и проверка в Telegram.

Одна строка операции — один ресурс проекта. Перед правкой карточка читается, и
если в Telegram уже не то, что видел владелец при подтверждении, ресурс не
трогается. После правки карточка читается снова: доказательством служит ответ
Telegram, а не успех запроса. Повтор безопасен: применяются только поля, которые
ещё отличаются.
"""
from __future__ import annotations

import logging
import random

from services.geo_os import store

log = logging.getLogger(__name__)
# Смена адреса — самое чувствительное к темпу действие (как в gp_bulk_apply).
_PAUSE = {"username": (90, 180), "edit": (8, 20), "read": (2, 4)}
_REFUSED = {"now": None, "drift": [], "sent": False}


def _pace(item: dict, sent: bool) -> tuple[int, int]:
    if not sent:
        return _PAUSE["read"]
    return _PAUSE["username" if "username" in item["want"] else "edit"]


async def execute(pool, op_id: int, owner_id: int, params: dict) -> dict:
    from services import channel_settings, op_worker, resource_selector, session_simulator

    project_id, items = int(params.get("project_id") or 0), params.get("items") or []
    alive = await pool.fetchval(
        "SELECT 1 FROM geo_projects WHERE id=$1 AND owner_id=$2 AND archived_at IS NULL", project_id, owner_id)
    if not alive or not items:
        return {"status": "failed", "reason": "Проект убран в архив или не найден"}
    rows = await resource_selector.select_all_active(
        pool, owner_id, include_ids=sorted({int(i["account_id"]) for i in items}), respect_cooldown=False)
    claimed = await op_worker.try_claim_accounts([int(r["id"]) for r in rows])
    if rows and not claimed:
        return {"status": "requeue", "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    accounts = {int(r["id"]): dict(r) for r in rows if int(r["id"]) in set(claimed)}
    counts = {"ok": 0, "failed": 0}
    try:
        settled, resting = await op_worker.completed_steps(pool, op_id), set()
        await op_worker._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$2, done_items=$3 WHERE id=$1", op_id, len(items), len(settled))
        for step, item in enumerate(items, 1):
            if await op_worker._is_cancelled(pool, op_id):
                return {"status": "cancelled", **counts, "summary": f"Отменено. Готово: {counts['ok']} из {len(items)}"}
            if step in settled:
                counts["ok"] += 1
                continue
            if item["account_id"] in resting:
                result = {**_REFUSED, "error": "Telegram попросил этот аккаунт подождать. Повторите позже"}
            else:
                result = await _one(pool, op_worker, channel_settings, owner_id, accounts, item)
                if "Флуд-лимит" in result["error"]:
                    resting.add(item["account_id"])  # остальные его ресурсы не стучатся в ту же дверь
            stage, text = await store.record_sync(pool, owner_id, project_id, op_id, item, result)
            if stage == "actual":
                counts["ok"] += 1
                await op_worker._journal_done(pool, op_id, step, item["title"], text, item["account_id"])
            else:
                counts["failed"] += 1
                await op_worker._journal_error(pool, op_id, step, item["title"], text, where="geo_sync")
            await op_worker._safe_execute(pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            if step < len(items):
                await op_worker.cancellable_pause(
                    pool, op_id, random.uniform(*_pace(item, result["sent"])) * session_simulator.chaos_factor(), "geo_sync")
    finally:
        await op_worker.release_accounts(claimed)
    what = "Изменено" if params.get("approval_id") else "Проверено"
    tail = f", не вышло: {counts['failed']}" if counts["failed"] else ""
    return {"status": "done", **counts, "summary": f"{what}: {counts['ok']} из {len(items)}{tail}"}


async def _one(pool, op_worker, channel_settings, owner_id: int, accounts: dict, item: dict) -> dict:
    """Один ресурс. Отказ — это результат, а не исключение: остальные идут дальше."""
    account = accounts.get(int(item["account_id"]))
    if not account or not account.get("session_str"):
        return {**_REFUSED, "error": "Аккаунт, который ведёт объект, сейчас недоступен"}
    if await op_worker._infra_mem.is_account_quarantined(pool, account["id"]):
        return {**_REFUSED, "error": "Аккаунт на карантине"}
    row = await pool.fetchrow(
        "SELECT channel_id, access_hash, username FROM managed_channels WHERE owner_id=$1 AND channel_id=$2 AND acc_id=$3",
        owner_id, int(item["object_id"]), int(item["account_id"]))
    if row is None:
        return {**_REFUSED, "error": "Объекта больше нет в каталоге этого аккаунта"}
    try:
        return await channel_settings.sync_card(
            account["session_str"], row["channel_id"], item["have"], item["want"], acc=account,
            access_hash=row["access_hash"] or 0, username=row["username"] or "")
    except Exception as exc:
        log.warning("geo_sync: %s", type(exc).__name__)
        return {**_REFUSED, "error": channel_settings.error_ru(exc) or "Telegram не ответил"}

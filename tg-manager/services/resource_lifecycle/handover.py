"""Подбор ресурсов к выдаче по доказанной готовности.

Срок и регулярность публикаций остаются правилом заказа. Здесь к ним добавляется вопрос, на который срок не
отвечает: доступен ли ресурс сейчас, есть ли на него права и совпадает ли он с заданным. «Неизвестно» — не
отказ: ресурс уходит на сверку и попадёт в заказ после ответа Telegram.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from services.resource_lifecycle import diagnosis, executor, sources, store

VERIFY_AT_ONCE = 40
VERIFY_AGAIN = timedelta(hours=12)


async def pick(pool, owner_id: int, kind: str, cutoff: datetime, need: int) -> list[int]:
    """Готовые ресурсы для заказа, самые молодые первыми. Неизвестные ставятся на сверку."""
    ready: list[int] = []
    unsure: list[int] = []
    async for item in _aged(pool, owner_id, kind, cutoff):
        verdict = item["assessment"]["verdict"]
        if verdict == "ready":
            ready.append(item["ref"])
        elif verdict == "unknown" and item["assessment"]["probes"]:
            unsure.append(item["ref"])
        if len(ready) >= need:
            return ready
    for start in range(0, len(unsure), sources.LIMIT):
        # Уже спрошенные недавно пропускаются, поэтому молчащие ресурсы не загораживают остальных.
        if await executor.verify_many(pool, owner_id, "farm", unsure[start:start + sources.LIMIT],
                                      quiet=VERIFY_AGAIN, limit=min(VERIFY_AT_ONCE, need - len(ready))):
            break
    return ready


async def held(pool, owner_id: int, kind: str, cutoff: datetime) -> dict:
    """Почему ресурсы, выдержавшие срок, не попали в заказ."""
    items = [i async for i in _aged(pool, owner_id, kind, cutoff) if i["assessment"]["verdict"] != "ready"]
    return {"unknown": sum(i["assessment"]["verdict"] == "unknown" for i in items),
            "not_ready": sum(i["assessment"]["verdict"] == "not_ready" for i in items),
            "causes": [{"title": c["title"], "why": c["why"], "count": len(c["resources"])}
                       for c in diagnosis.root_causes(items)[:5]]}


async def _aged(pool, owner_id: int, kind: str, cutoff: datetime):
    refs = [r["id"] for r in await pool.fetch(
        "SELECT id FROM farm_resources WHERE owner_id=$1 AND kind=$2 AND status='ready' AND created_at <= $3 "
        "ORDER BY created_at DESC, id", owner_id, kind, cutoff)]
    for start in range(0, len(refs), sources.LIMIT):
        part = refs[start:start + sources.LIMIT]
        found = {i["ref"]: i for i in await store.assemble(pool, owner_id, "farm", part)}
        for ref in part:
            if ref in found:
                yield found[ref]

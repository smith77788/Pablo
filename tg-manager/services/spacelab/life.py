"""Замысел против жизни: что из задуманного действительно используют.

Двойник отвечает «можно ли дойти», жизнь — «ходят ли». Берутся только счётчики
сообщений по темам, которые бот уже ведёт (cb_activity_daily): ни текстов, ни
имён. Пока данных мало, вывода нет — молчание новой группы ничего не значит.
"""
from __future__ import annotations

import asyncio
from typing import Any

from services import community_builder as cb
from services.spacelab import check, store
from services.spacelab import model as md

DAYS = 30
MIN_DAYS = 14          # раньше раздел мог просто не успеть ожить
MIN_MESSAGES = 50      # меньше — доли разделов случайны
CROWD = 0.7            # столько разговоров в одном разделе — остальные не нужны или не видны


def judge(space: dict[str, Any], threads: dict[str, Any], per_thread: dict[int, int], age: int) -> dict[str, Any]:
    """Чистая часть: счётчики → строки по разделам и находки с правками."""
    total = sum(per_thread.values())
    rows: list[dict[str, Any]] = []
    for i, s in check.live_sections(space):
        if s["key"] not in threads:
            rows.append({"id": i, "title": md.node_title(space, i), "messages": None, "state": "absent"})
            continue
        # В журнале активности общий раздел — это нулевая тема.
        m = per_thread.get(int(threads[s["key"]] or 0), 0)
        rows.append({"id": i, "title": md.node_title(space, i), "messages": m,
                     "state": "reference" if s["closed"] else "alive" if m else "silent"})
    enough = age >= MIN_DAYS and total >= MIN_MESSAGES
    out: list[dict[str, Any]] = []
    if enough:
        general = next((i for i, s in check.live_sections(space) if s["general"]), None)
        for r in rows:
            if r["state"] == "silent" and r["id"] != general:
                fixes = [{"label": "Объединить с общим чатом", "ops": check.join_ops(space, general, r["id"])}] if general else []
                fixes.append({"label": "Выключить раздел", "ops": [{"op": "set", "id": r["id"], "field": "enabled", "value": False}]})
                out.append({"code": "silent", "level": "warn", "title": f"{r['title']}: за {min(age, DAYS)} дн. ни одного сообщения",
                            "why": f"В группе за это время {total} сообщений, а здесь пусто: раздел не нужен или его не находят.",
                            "nodes": [r["id"]], "key": f"silent:{r['id']}", "fixes": fixes})
        top = max((r for r in rows if r["messages"]), key=lambda r: r["messages"], default=None)
        opened = [r for r in rows if r["state"] in ("alive", "silent")]
        if top and top["state"] == "alive" and len(opened) > 2 and top["messages"] / total >= CROWD:
            out.append({"code": "crowded", "level": "warn", "title": f"{top['title']}: здесь {round(100 * top['messages'] / total)} % разговора",
                        "why": "Почти всё общение в одном разделе. Проверьте, понятно ли из навигации, зачем нужны остальные.",
                        "nodes": [top["id"]], "key": f"crowded:{top['id']}", "fixes": []})
    need = "" if enough else (f"Выводы появятся через {MIN_DAYS - age} дн.: раздел ещё мог не успеть ожить." if age < MIN_DAYS else
                              f"Сообщений пока {total}, для выводов нужно хотя бы {MIN_MESSAGES}.")
    return {"rows": rows, "findings": out, "total": total, "enough": enough, "need": need, "days": DAYS}


async def report(pool: Any, owner: int, pid: int) -> dict[str, Any]:
    st = await store.state(pool, owner, pid)
    com = (st["truth"] or {}).get("community")
    if not com:
        return {"rows": [], "findings": [], "total": 0, "enough": False, "days": DAYS, "head": st["head"],
                "need": "Проект ещё не связан с группой."}
    # Сообщество уже проверено на владельца внутри state().
    threads, rows, age = await asyncio.gather(
        cb.section_threads(pool, com["id"]),
        pool.fetch("SELECT thread_id, SUM(messages) AS m FROM cb_activity_daily "
                   "WHERE community_id=$1 AND day > CURRENT_DATE - $2::int GROUP BY thread_id", com["id"], DAYS),
        pool.fetchval("SELECT COALESCE(CURRENT_DATE - MIN(day), 0) FROM cb_activity_daily WHERE community_id=$1", com["id"]))
    return {**judge(st["space"], threads, {int(r["thread_id"] or 0): int(r["m"] or 0) for r in rows}, int(age or 0)),
            "head": st["head"]}

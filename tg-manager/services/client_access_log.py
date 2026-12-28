"""Изобретение №31 «Журнал доступа к клиенту».

Переписка клиента — самое личное, что есть у бизнеса, и обычно её может
открыть любой сотрудник, а владелец об этом не узнает никогда. Здесь каждое
открытие карточки и переписки записывается: кто, когда, какого клиента и что
сделал потом.

Что здесь честно:

* запись идёт **по факту открытия**, а не по намерению: её ставит сама ручка,
  которая отдала переписку, поэтому обойти её, не трогая код, нельзя;
* сотрудники **знают о правиле**: при первом открытии человек получает прямое
  предупреждение, что открытия записываются, и это сказано один раз, а не
  каждый день;
* «смотрел много, не работал» — **сигнал, а не приговор**: экран так и
  говорит, что это повод спросить человека, а не вывод о нём;
* журнал только читается и ничего не блокирует: он не мешает работе и не
  закрывает доступ сам;
* в журнале нет текста переписки — только кто, когда и к какому клиенту;
* свои собственные открытия владелец видит отдельно и в сигнал они не идут.
"""
from __future__ import annotations

import json
import logging
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

EVENT = "client_access"
VIEW = "view"
REPLY = "reply"
TAKE = "take"
DAYS = 14
LIMIT = 50
VIEW_MIN = 10          # со скольких открытий смотрим на долю работы
WORK_SHARE = 0.2       # доля открытий с ответом, ниже которой это сигнал
TOLD_KEY = "client_access_told:%s"

_WHAT = {VIEW: "открыл переписку", REPLY: "ответил клиенту",
         TAKE: "взял диалог в работу"}

NOTICE = ("ℹ️ В этом бизнесе открытия карточек и переписок клиентов "
          "записываются: видно, кто открыл, когда и какого клиента. Текст "
          "переписки в журнал не попадает. Это одно предупреждение, больше "
          "я о нём не напомню.")


async def record(pool, *, owner_id: int, actor_id: int, client: Any,
                 what: str = VIEW, why: str = "") -> bool:
    """Запись об открытии. Текста переписки здесь нет — только факт доступа."""
    if what not in _WHAT:
        what = VIEW
    detail = json.dumps({"actor": int(actor_id), "client": str(client),
                         "why": " ".join(str(why or "").split())[:200]},
                        ensure_ascii=False)
    try:
        await pool.execute(
            "INSERT INTO activity_log(owner_id, event_type, action, detail)"
            " VALUES($1,$2,$3,$4)", int(owner_id), EVENT, what, detail)
    except Exception:
        # Журнал не должен ломать работу: не записалось — работа продолжается.
        log.warning("client_access_log: запись не легла owner=%s", owner_id,
                    exc_info=True)
        return False
    return True


async def record_dialog(pool, actor_id: int, dialog: dict, what: str = VIEW) -> bool:
    """Запись по диалогу: владельца берём из самого диалога, не от клиента."""
    if not dialog:
        return False
    owner_id = int(dialog.get("owner_id") or 0)
    if not owner_id:
        return False
    return await record(pool, owner_id=owner_id, actor_id=int(actor_id),
                        client=dialog.get("customer_chat_id") or "", what=what)


async def record_by_ids(pool, actor_id: int, bot_id: int, chat_id: int,
                        what: str = VIEW) -> bool:
    """Запись по паре «бот + клиент»: владельца читаем из диалога."""
    try:
        row = await pool.fetchrow(
            "SELECT owner_id, customer_chat_id FROM bot_sales_dialogs"
            " WHERE bot_id=$1 AND customer_chat_id=$2", int(bot_id), int(chat_id))
    except Exception:
        log.debug("client_access_log: диалог не прочитан", exc_info=True)
        return False
    if not row:
        return False
    return await record_dialog(pool, int(actor_id), dict(row), what)


async def told(pool, actor_id: int) -> bool:
    from database import db
    return bool(await db.get_platform_setting(pool, TOLD_KEY % int(actor_id)))


async def mark_told(pool, actor_id: int) -> None:
    from database import db
    await db.set_platform_setting(pool, TOLD_KEY % int(actor_id), "1")


async def notice_once(pool, actor_id: int) -> Optional[str]:
    """Предупреждение человеку — один раз за всё время, а не каждый день."""
    try:
        if await told(pool, int(actor_id)):
            return None
        await mark_told(pool, int(actor_id))
    except Exception:
        log.debug("client_access_log: отметка предупреждения не прочитана",
                  exc_info=True)
        return None
    return NOTICE


def _detail(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(str(raw or "{}"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def entries(pool, owner_id: int, days: int = DAYS,
                  limit: int = LIMIT) -> list[dict]:
    """Последние открытия: кто, когда, какой клиент, что сделал."""
    rows = await pool.fetch(
        "SELECT action, detail, occurred_at FROM activity_log"
        " WHERE owner_id=$1 AND event_type=$2"
        f" AND occurred_at > NOW() - ($3 || ' days')::interval"
        " ORDER BY occurred_at DESC LIMIT $4",
        int(owner_id), EVENT, str(int(days)), int(limit))
    out = []
    for row in rows:
        data = dict(row)
        extra = _detail(data.get("detail"))
        out.append({"what": data.get("action") or VIEW,
                    "actor": int(extra.get("actor") or 0),
                    "client": str(extra.get("client") or ""),
                    "why": str(extra.get("why") or ""),
                    "at": data.get("occurred_at")})
    return out


def by_actor(rows: list[dict], owner_id: int) -> list[dict]:
    """Счёт по людям: сколько клиентов открыл и скольким написал. ЧИСТАЯ.

    Свои собственные открытия владельца считаются отдельно и в сигнал не идут.
    """
    people: dict[int, dict] = {}
    for row in rows:
        actor = int(row.get("actor") or 0)
        if not actor:
            continue
        slot = people.setdefault(actor, {"actor": actor, "opened": set(),
                                         "worked": set(), "own": actor == int(owner_id)})
        client = str(row.get("client") or "")
        if not client:
            continue
        slot["opened"].add(client)
        if row.get("what") in (REPLY, TAKE):
            slot["worked"].add(client)
    out = []
    for slot in people.values():
        out.append({"actor": slot["actor"], "own": slot["own"],
                    "opened": len(slot["opened"]), "worked": len(slot["worked"])})
    return sorted(out, key=lambda s: (-s["opened"], s["actor"]))


def worth_asking(stats: list[dict]) -> list[dict]:
    """Кого стоит спросить: много открыл, почти ни с кем не работал. ЧИСТАЯ.

    Это сигнал, а не вывод: человек мог разбирать завал или искать старый заказ.
    """
    out = []
    for row in stats:
        if row.get("own"):
            continue
        if row["opened"] < VIEW_MIN:
            continue
        if row["worked"] <= row["opened"] * WORK_SHARE:
            out.append(row)
    return out


def _name(actor: int, names: dict[int, str] | None = None) -> str:
    name = (names or {}).get(int(actor)) if names else ""
    return str(name or f"id {int(actor)}")


def screen_text(rows: list[dict], stats: list[dict],
                names: dict[int, str] | None = None, owner_id: int = 0) -> str:
    """Экран журнала: сначала люди, потом последние открытия."""
    if not rows:
        return ("<b>🔎 Журнал доступа к клиентам</b>\n\nЗа последние две недели "
                "карточки клиентов никто не открывал.")
    L = ["<b>🔎 Журнал доступа к клиентам</b>", "",
         f"За {DAYS} дней: открытий {len(rows)}.", ""]
    L.append("<b>Кто открывал</b>")
    for row in stats:
        who = "вы" if row.get("own") else _name(row["actor"], names)
        L.append(f"• {escape(who)}: клиентов открыл {row['opened']}, "
                 f"работал с {row['worked']}")
    ask = worth_asking(stats)
    if ask:
        L.append("")
        L.append("<b>Стоит спросить</b>: "
                 + ", ".join(escape(_name(r["actor"], names)) for r in ask)
                 + ". Открытий много, работы по ним почти нет. Это повод "
                   "спросить человека, а не вывод о нём: он мог разбирать завал "
                   "или искать старый заказ.")
    L.append("")
    L.append("<b>Последние открытия</b>")
    for row in rows[:10]:
        when = row["at"].strftime("%d.%m %H:%M") if row.get("at") else ""
        who = "вы" if int(row["actor"]) == int(owner_id) else _name(row["actor"], names)
        L.append(f"• {when} · {escape(who)} · {_WHAT.get(row['what'], 'открыл')}"
                 f" · клиент {escape(row['client'][-6:] or '—')}")
    L.append("")
    L.append("Текста переписки в журнале нет. Журнал только показывает и "
             "никому ничего не закрывает.")
    return "\n".join(L)


async def names_of(pool, owner_id: int) -> dict[int, str]:
    """Имена команды — чтобы в журнале стояли люди, а не голые id."""
    try:
        from services import sales_team as st
        members = await st.list_members(pool, int(owner_id))
    except Exception:
        log.debug("client_access_log: команда не прочитана", exc_info=True)
        return {}
    return {int(m["user_id"]): str(m.get("name") or m.get("username") or "")
            for m in members if m.get("user_id")}

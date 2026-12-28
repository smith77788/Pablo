"""Изобретение №32 «Сторож от увода клиентов».

Менеджер пишет клиенту «наберите меня напрямую, +380…» или зовёт в свой
аккаунт — и клиент уходит вместе с ним. Владелец узнаёт об этом по пустой
воронке через полгода.

Здесь каждый ответ человека клиенту проверяется на чужой контакт, и владелец
видит это в сводке.

Что здесь честно:

* сторож **ничего не блокирует**. Личный номер в ответе бывает и обычной
  работой — курьер, мастер, второй менеджер. Он показывает, а решает владелец;
* **свои контакты не считаются уводом**: боты бизнеса, оператор персоны,
  реквизиты оплаты и уже известные владельцу контакты в сводку не идут;
* сотрудники **знают о правиле**: при первом же таком ответе человек получает
  прямое предупреждение, один раз, а не тайную слежку;
* в сводке — **что написано и кому**, но не вся переписка;
* сводка говорит прямо, что это повод спросить человека, а не доказательство
  увода.
"""
from __future__ import annotations

import json
import logging
import re
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

EVENT = "client_leak"
DAYS = 14
LIMIT = 50
TOLD_KEY = "leak_guard_told:%s"

# Телефон: от 9 цифр подряд, с разделителями или без.
_PHONE = re.compile(r"(?:\+?\d[\s\-()]{0,2}){9,15}")
_USERNAME = re.compile(r"@([A-Za-z][A-Za-z0-9_]{4,31})")
_LINK = re.compile(r"(?:https?://)?t\.me/(?:\+|joinchat/)?([A-Za-z0-9_+\-]{4,40})",
                   re.IGNORECASE)
# «позвоните мне напрямую», «пишите в вайбер» — слова, усиливающие сигнал.
_INVITE = re.compile(
    r"напрямую|лично мне|мой (?:номер|телеграм|вайбер|ватсап)|вайбер|viber|"
    r"whatsapp|ватсап|вне бота|мимо бота|без бота", re.IGNORECASE)

NOTICE = ("ℹ️ В этом бизнесе ответы клиентам проверяются на чужие контакты: "
          "если в ответе личный номер или другой аккаунт, владелец видит это "
          "в сводке. Сообщение всё равно ушло клиенту, никто его не блокирует. "
          "Это одно предупреждение.")


def digits_of(said: str) -> str:
    return re.sub(r"\D", "", str(said or ""))


def findings(text: str, known: set[str] | None = None) -> list[dict]:
    """Чужие контакты в ответе. ЧИСТАЯ. Свои контакты не возвращаются."""
    own = {str(k).lower().lstrip("@") for k in (known or set()) if str(k).strip()}
    own_digits = {digits_of(k)[-9:] for k in own if digits_of(k)}
    out: list[dict] = []
    said = str(text or "")
    for raw in _PHONE.findall(said):
        tail = digits_of(raw)
        if len(tail) < 9 or tail[-9:] in own_digits:
            continue
        out.append({"kind": "phone", "value": tail[-12:]})
    for name in _USERNAME.findall(said):
        if name.lower() in own:
            continue
        out.append({"kind": "username", "value": "@" + name})
    for name in _LINK.findall(said):
        if name.lower().lstrip("+") in own:
            continue
        out.append({"kind": "link", "value": "t.me/" + name})
    seen, uniq = set(), []
    for item in out:
        key = (item["kind"], item["value"].lower())
        if key in seen:
            continue
        seen.add(key)
        uniq.append(item)
    return uniq


def pushy(text: str) -> bool:
    """Зовут ли писать мимо бизнеса. ЧИСТАЯ: это усиливает сигнал, не создаёт его."""
    return bool(_INVITE.search(str(text or "")))


async def known_contacts(pool, owner_id: int) -> set[str]:
    """Контакты самого бизнеса: их в уводе обвинять нельзя."""
    out: set[str] = set()
    try:
        rows = await pool.fetch(
            "SELECT username FROM managed_bots WHERE added_by=$1 AND username <> ''",
            int(owner_id))
        out |= {str(dict(r)["username"]).lower().lstrip("@") for r in rows}
    except Exception:
        log.debug("leak_guard: боты владельца не прочитаны", exc_info=True)
    try:
        rows = await pool.fetch(
            "SELECT operator_username, payment_details FROM bot_sales_personas"
            " WHERE owner_id=$1", int(owner_id))
        for row in rows:
            data = dict(row)
            if data.get("operator_username"):
                out.add(str(data["operator_username"]).lower().lstrip("@"))
            paid = str(data.get("payment_details") or "")
            for raw in _PHONE.findall(paid):
                if len(digits_of(raw)) >= 9:
                    out.add(digits_of(raw))
            for name in _USERNAME.findall(paid):
                out.add(name.lower())
    except Exception:
        log.debug("leak_guard: персоны владельца не прочитаны", exc_info=True)
    return {c for c in out if c}


async def told(pool, actor_id: int) -> bool:
    from database import db
    return bool(await db.get_platform_setting(pool, TOLD_KEY % int(actor_id)))


async def notice_once(pool, actor_id: int) -> Optional[str]:
    """Предупреждение сотруднику — один раз, и только когда повод уже был."""
    from database import db
    try:
        if await told(pool, int(actor_id)):
            return None
        await db.set_platform_setting(pool, TOLD_KEY % int(actor_id), "1")
    except Exception:
        log.debug("leak_guard: отметка предупреждения не прочитана", exc_info=True)
        return None
    return NOTICE


async def scan(pool, *, owner_id: int, actor_id: int, client: Any,
               text: str) -> list[dict]:
    """Проверить ответ человека. Ничего не блокирует: сообщение уже ушло."""
    if not owner_id or not str(text or "").strip():
        return []
    try:
        found = findings(text, await known_contacts(pool, int(owner_id)))
    except Exception:
        log.debug("leak_guard: проверка не вышла", exc_info=True)
        return []
    if not found:
        return []
    detail = json.dumps({"actor": int(actor_id or 0), "client": str(client),
                         "found": found[:5], "pushy": pushy(text)},
                        ensure_ascii=False)
    try:
        await pool.execute(
            "INSERT INTO activity_log(owner_id, event_type, action, detail)"
            " VALUES($1,$2,$3,$4)", int(owner_id), EVENT,
            found[0]["kind"], detail)
    except Exception:
        log.warning("leak_guard: запись не легла owner=%s", owner_id, exc_info=True)
    return found


async def digest(pool, owner_id: int, days: int = DAYS,
                 limit: int = LIMIT) -> list[dict]:
    """Что владелец видит в сводке."""
    rows = await pool.fetch(
        "SELECT action, detail, occurred_at FROM activity_log"
        " WHERE owner_id=$1 AND event_type=$2"
        " AND occurred_at > NOW() - ($3 || ' days')::interval"
        " ORDER BY occurred_at DESC LIMIT $4",
        int(owner_id), EVENT, str(int(days)), int(limit))
    out = []
    for row in rows:
        data = dict(row)
        raw = data.get("detail")
        try:
            extra = json.loads(str(raw or "{}"))
        except ValueError:
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
        out.append({"kind": data.get("action") or "phone",
                    "actor": int(extra.get("actor") or 0),
                    "client": str(extra.get("client") or ""),
                    "found": extra.get("found") or [],
                    "pushy": bool(extra.get("pushy")),
                    "at": data.get("occurred_at")})
    return out


def _name(actor: int, names: dict[int, str] | None = None) -> str:
    name = (names or {}).get(int(actor)) if names else ""
    return str(name or f"id {int(actor)}")


def digest_text(rows: list[dict], names: dict[int, str] | None = None) -> str:
    """Сводка владельцу. Говорит, что это повод спросить, а не доказательство."""
    if not rows:
        return ("<b>🛡 Чужие контакты в ответах</b>\n\nЗа две недели в ответах "
                "клиентам чужих контактов не было.")
    L = ["<b>🛡 Чужие контакты в ответах</b>", "",
         f"За {DAYS} дней таких ответов: {len(rows)}.", ""]
    for row in rows[:10]:
        when = row["at"].strftime("%d.%m %H:%M") if row.get("at") else ""
        what = ", ".join(escape(str(f.get("value"))) for f in row["found"][:3])
        line = (f"• {when} · {escape(_name(row['actor'], names))} · клиент "
                f"{escape(row['client'][-6:] or '—')} · {what}")
        if row.get("pushy"):
            line += " · звал писать напрямую"
        L.append(line)
    L.append("")
    L.append("Это повод спросить человека, а не доказательство увода: личный "
             "номер в ответе бывает и обычной работой — курьер, мастер, второй "
             "менеджер. Сообщения уходили клиентам как обычно, ничего не "
             "блокировалось, и сотрудники о правиле предупреждены.")
    return "\n".join(L)


async def names_of(pool, owner_id: int) -> dict[int, str]:
    try:
        from services import sales_team as st
        members = await st.list_members(pool, int(owner_id))
    except Exception:
        log.debug("leak_guard: команда не прочитана", exc_info=True)
        return {}
    return {int(m["user_id"]): str(m.get("name") or m.get("username") or "")
            for m in members if m.get("user_id")}

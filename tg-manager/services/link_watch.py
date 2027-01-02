"""Изобретение №30 «Сторож подключений».

Связь рвётся тихо: токен бота отозвали, ключ ИИ кончился, аккаунт в карантине.
Продавец при этом не падает — он отвечает каждому клиенту дежурной фразой
(«дайте секунду, уточню и вернусь»), и владелец узнаёт об этом последним, по
пропавшим заказам.

Здесь каждая связь, от которой зависит ответ клиенту, проверяется в одном
месте, и поломка показана **вместе с её ценой прямо сейчас**: сколько клиентов
уже ждут на этой связи.

Что здесь честно:

* сторож не дублирует то, что уже есть: состояние бота он берёт у
  `services/bot_health`, здоровье аккаунтов — у `services/infra_memory`, а не
  считает заново по-своему;
* поломка ИИ находится **по следу в данных**: диалоги, где последним словом
  продавца была дежурная фраза. Это симптом, и экран называет его симптомом;
* настоящая проверка провайдера (`diagnose_generation`) делается **только по
  нажатию**: она стоит запроса и не ходит сама;
* цена поломки — не оценка, а счёт: диалоги, где последним говорил клиент;
* владельцу приходит одно письмо в сутки на связь, и только когда на ней
  **правда кто-то ждёт**: сторож, который будит каждый час, выключают;
* сторож ничего не чинит молча. Он называет связь, причину и кнопку.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger(__name__)

PING_KEY = "link_watch_ping:%s"
PING_EVERY_S = 24 * 3600
SWEEP_EVERY_S = 1800
FALLBACK_MIN = 2            # со скольких отписок подряд считаем ИИ сломанным
LIMIT = 200
CB = "lw:"


def _fallback_of(persona: dict) -> str:
    return " ".join(str((persona or {}).get("fallback")
                        or "Дайте секунду, уточню и вернусь с ответом 🙌").split()).lower()


def last_assistant(history: Any) -> str:
    """Последняя реплика продавца в диалоге. ЧИСТАЯ."""
    import json
    hist = history
    if isinstance(hist, str):
        try:
            hist = json.loads(hist or "[]")
        except ValueError:
            return ""
    if not isinstance(hist, list):
        return ""
    for turn in reversed(hist):
        if str((turn or {}).get("role") or "").lower() == "assistant":
            return " ".join(str((turn or {}).get("content") or "").split())
    return ""


def is_fallback(history: Any, persona: dict) -> bool:
    """Последним словом продавца была дежурная фраза? ЧИСТАЯ.

    Это след сломанного ИИ: модель не ответила, и клиент получил отписку.
    """
    said = last_assistant(history).lower()
    stock = _fallback_of(persona)
    return bool(said) and bool(stock) and said == stock


async def bot_links(pool, owner_id: int) -> list[dict]:
    """Связь с каждым ботом владельца — состоянием из services/bot_health."""
    from services import bot_health
    rows = await pool.fetch(
        "SELECT bot_id, username, first_name, is_active, last_error, last_error_at,"
        "       fail_streak, last_ok_at FROM managed_bots WHERE added_by=$1",
        int(owner_id))
    out = []
    for row in rows:
        data = dict(row)
        state = bot_health.describe(data)
        out.append({"kind": "bot", "id": int(data["bot_id"]),
                    "name": "@" + (data.get("username") or str(data["bot_id"])),
                    "ok": not state["attention"], "label": state["label"],
                    "hint": state["hint"], "fix": "token"})
    return out


async def ai_link(pool, owner_id: int) -> Optional[dict]:
    """Связь с моделью — по следу в диалогах, без запроса к провайдеру."""
    from services import bot_sales_persona as bsp
    personas = [p for p in await bsp.list_personas(pool, int(owner_id))
                if p.get("is_active")]
    if not personas:
        return None
    persona = personas[0]
    rows = await pool.fetch(
        "SELECT history FROM bot_sales_dialogs WHERE owner_id=$1 AND persona_id=$2"
        " ORDER BY last_at DESC LIMIT 20", int(owner_id), int(persona["id"]))
    stock = sum(1 for r in rows if is_fallback(dict(r).get("history"), persona))
    ok = stock < FALLBACK_MIN
    return {"kind": "ai", "id": int(persona["id"]),
            "name": "ИИ-продавец " + str(persona.get("name") or ""),
            "ok": ok,
            "label": "🟢 Отвечает" if ok else "🔴 Отвечает дежурной фразой",
            "hint": "" if ok else
                    (f"В {stock} последних диалогах продавец ответил дежурной "
                     "фразой — так бывает, когда модель не отвечает: кончился "
                     "ключ, лимит или провайдер лежит. Это симптом, а не "
                     "приговор: нажмите «Проверить ИИ», и я спрошу провайдера "
                     "по-настоящему."),
            "fix": "ai"}


async def account_links(pool, owner_id: int) -> list[dict]:
    """Аккаунты владельца — пульсом из services/infra_memory, без своего счёта."""
    from services import infra_memory
    try:
        health = await infra_memory.get_account_health(pool, int(owner_id))
    except Exception:
        log.debug("link_watch: пульс аккаунтов не прочитан", exc_info=True)
        return []
    quarantine = int((health or {}).get("quarantine") or 0)
    total = int((health or {}).get("total") or 0)
    if not total:
        return []
    return [{"kind": "account", "id": 0, "name": f"Аккаунты ({total})",
             "ok": quarantine == 0,
             "label": "🟢 В работе" if not quarantine else
                      f"🔴 В карантине: {quarantine}",
             "hint": "" if not quarantine else
                     ("Telegram ограничил эти аккаунты — с них продавец не "
                      "пишет. Карантин снимается в разделе аккаунтов."),
             "fix": "accounts"}]


async def waiting_count(pool, owner_id: int, bot_id: int | None = None) -> int:
    """Сколько клиентов ждут ответа прямо сейчас: последним говорил клиент."""
    from services import money_queue
    sql = ("SELECT history FROM bot_sales_dialogs WHERE owner_id=$1"
           " AND stage <> 'closed'")
    args: list[Any] = [int(owner_id)]
    if bot_id:
        sql += " AND bot_id=$2"
        args.append(int(bot_id))
    rows = await pool.fetch(sql + f" ORDER BY last_at DESC LIMIT {LIMIT}", *args)
    return sum(1 for r in rows
               if money_queue.client_spoke_last(dict(r).get("history")))


async def links(pool, owner_id: int) -> list[dict]:
    """Все связи владельца, от которых зависит ответ клиенту."""
    out = await bot_links(pool, int(owner_id))
    one = await ai_link(pool, int(owner_id))
    if one:
        out.append(one)
    out.extend(await account_links(pool, int(owner_id)))
    for link in out:
        if not link["ok"]:
            link["waiting"] = await waiting_count(
                pool, int(owner_id), link["id"] if link["kind"] == "bot" else None)
    return out


def screen_text(rows: list[dict]) -> str:
    """Экран сторожа. Поломка — вместе с ценой прямо сейчас."""
    from html import escape
    if not rows:
        return ("<b>🔌 Сторож подключений</b>\n\nПодключений пока нет: добавьте "
                "бота (/bots) и менеджера продаж (/shop).")
    broken = [r for r in rows if not r["ok"]]
    L = ["<b>🔌 Сторож подключений</b>", ""]
    if not broken:
        L.append("Все связи на месте — клиенту есть чем ответить.")
    else:
        L.append(f"Порвано связей: {len(broken)}.")
    L.append("")
    for row in rows:
        line = f"{row['label']} · {escape(str(row['name']))}"
        if not row["ok"] and row.get("waiting"):
            line += f" — ждут {row['waiting']} клиентов"
        L.append(line)
        if not row["ok"] and row.get("hint"):
            L.append("   " + escape(row["hint"]))
    L.append("")
    L.append("Ничего не чиню молча: нажмите кнопку нужной связи.")
    return "\n".join(L)


def buttons(rows: list[dict]) -> list[list[dict]]:
    """Кнопка на каждую порванную связь — своя для каждого вида."""
    out: list[list[dict]] = []
    for row in rows:
        if row["ok"]:
            continue
        if row["fix"] == "ai":
            out.append([{"text": "🧪 Проверить ИИ",
                         "callback_data": f"{CB}ai:{int(row['id'])}"}])
        elif row["fix"] == "token":
            out.append([{"text": f"🔑 Новый токен для {row['name']}",
                         "callback_data": f"{CB}token:{int(row['id'])}"}])
        elif row["fix"] == "accounts":
            out.append([{"text": "👥 Открыть аккаунты",
                         "callback_data": f"{CB}accounts:0"}])
    return out


def parse_cb(data: str) -> tuple[str, int]:
    """'lw:ai:7' → ('ai', 7). ЧИСТАЯ."""
    raw = str(data or "")
    if not raw.startswith(CB):
        return "", 0
    parts = raw[len(CB):].split(":")
    if len(parts) != 2 or parts[0] not in ("ai", "token", "accounts"):
        return "", 0
    try:
        return parts[0], int(parts[1])
    except ValueError:
        return "", 0


async def check_ai(pool, owner_id: int, persona_id: int) -> dict:
    """Настоящая проверка провайдера — тем же failover, что и боевой ответ."""
    from services import bot_sales_persona as bsp
    persona = await bsp.get_persona(pool, int(persona_id))
    if not persona or int(persona.get("owner_id") or 0) != int(owner_id):
        return {"ok": False, "error": "Эта персона не ваша."}
    return await bsp.diagnose_generation(persona, [])


def check_text(result: dict) -> str:
    """Итог проверки ИИ словами владельца."""
    from html import escape
    if result.get("ok"):
        return ("🟢 Провайдер ответил: "
                + escape(str(result.get("provider") or "—"))
                + ". Связь с моделью есть — дежурные фразы были не из-за неё.")
    return ("🔴 Провайдер не ответил.\n"
            + escape(" ".join(str(result.get("error") or "").split())[:400])
            + "\n\nПока это так, продавец отвечает клиентам дежурной фразой.")


def alert_text(row: dict) -> str:
    """Письмо владельцу: связь, причина и цена."""
    from html import escape
    head = {"bot": "🔴 <b>Бот не на связи</b>",
            "ai": "🔴 <b>ИИ-продавец отвечает дежурной фразой</b>",
            "account": "🔴 <b>Аккаунты в карантине</b>"}.get(
                row["kind"], "🔴 <b>Связь порвана</b>")
    L = [head, "", f"{escape(str(row['name']))}: {row['label']}"]
    if row.get("hint"):
        L.append(escape(row["hint"]))
    if row.get("waiting"):
        L.append("")
        L.append(f"Прямо сейчас ответа ждут {row['waiting']} клиентов.")
    L.append("")
    L.append("Что делать — /links")
    return "\n".join(L)


async def may_ping(pool, owner_id: int, kind: str, now: float) -> bool:
    """Одно письмо в сутки на вид связи. Отметка живёт в базе, не в памяти."""
    from database import db
    raw = await db.get_platform_setting(pool, PING_KEY % f"{int(owner_id)}:{kind}")
    if not raw:
        return True
    try:
        return (now - float(raw)) >= PING_EVERY_S
    except ValueError:
        return True


async def mark_pinged(pool, owner_id: int, kind: str, now: float) -> None:
    from database import db
    await db.set_platform_setting(pool, PING_KEY % f"{int(owner_id)}:{kind}",
                                 str(float(now)))


async def owners(pool) -> list[int]:
    """Владельцы, у которых есть живые диалоги: сторожить нечего там, где нет клиентов."""
    rows = await pool.fetch(
        "SELECT DISTINCT owner_id FROM bot_sales_dialogs WHERE stage <> 'closed'"
        " AND last_at > NOW() - INTERVAL '30 days' LIMIT 500")
    return [int(dict(r)["owner_id"]) for r in rows]


async def sweep(pool, bot=None) -> int:
    """Обход: письмо только по порванной связи, на которой правда ждут."""
    import time
    sent = 0
    now = time.time()
    for owner_id in await owners(pool):
        try:
            rows = await links(pool, owner_id)
        except Exception:
            log.debug("link_watch: связи владельца %s не прочитаны", owner_id,
                      exc_info=True)
            continue
        for row in rows:
            if row["ok"] or not row.get("waiting"):
                continue
            if not await may_ping(pool, owner_id, row["kind"], now):
                continue
            text = alert_text(row)
            if bot is None:
                continue
            try:
                await bot.send_message(owner_id, text, parse_mode="HTML")
            except Exception:
                log.info("link_watch: письмо владельцу %s не доставлено", owner_id,
                         exc_info=True)
            await mark_pinged(pool, owner_id, row["kind"], now)
            sent += 1
    return sent


async def run(pool, bot=None) -> None:
    """Фоновый сторож: раз в полчаса смотрит связи владельцев с живыми диалогами."""
    import asyncio
    while True:
        try:
            await sweep(pool, bot)
        except Exception:
            log.warning("link_watch: обход не удался", exc_info=True)
        await asyncio.sleep(SWEEP_EVERY_S)

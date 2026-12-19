"""Нулевой запуск: CRM из уже накопленных переписок за первый час.

ЗАЧЕМ. Новый бизнес приходит с годами переписок в Telegram, а CRM начинает
с пустого листа: Хранилище записывает только то, что пришло после
подключения. Владелец выгружает свои личные чаты из Telegram Desktop
(«Экспорт данных», формат JSON) и присылает боту файл result.json. Переписки
ложатся в Хранилище, люди — в контакты, и сразу видно, сколько уже упущено:
кто ждёт ответа и кто спрашивал о покупке, но ответа не получил.

ПРАВИЛА.
* Только то, что бизнес загрузил сам: свой экспорт своего аккаунта. Экспорт
  чужого аккаунта (ни одного сообщения владельца) не принимается.
* Только личные чаты, где человек писал сам. Группы, каналы, боты и
  «Избранное» пропускаются.
* Последние DAYS дней, не больше PER_CHAT сообщений на чат. Текст
  шифруется, как всё в Хранилище. Повторная загрузка ничего не дублирует.
* Без ИИ: «сколько упущено» считается по правилам.
* Клиентам ничего не уходит.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

log = logging.getLogger(__name__)

MAX_BYTES = 20 * 1024 * 1024     # потолок файла, который бот может скачать
DAYS = 180
PER_CHAT = 300
MAX_CHATS = 3000
WAIT_AFTER = timedelta(hours=1)
WAIT_WITHIN = timedelta(days=90)
SHOW = 5

_BUY = re.compile(
    r"сколько|цен[аеуы]\b|стоит|стоимост|заказ|купить|куплю|возьму|доставк|оплат|"
    r"наличи|есть ли|прайс|сч[её]т\b|бронь|забронир|записат|запись")


class BadExport(ValueError):
    """Файл не тот. reason — наш русский текст для владельца, не текст сбоя."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _text(raw: Any) -> str:
    from services.community_brain_import import flatten_text
    return " ".join(flatten_text(raw).split())


def _when(m: dict) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(m.get("date_unixtime")), tz=timezone.utc)
    except (TypeError, ValueError):
        pass
    try:
        at = datetime.fromisoformat(str(m.get("date")))
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def parse(data: Any, owner_id: int, now: datetime) -> list[dict]:
    """result.json → [{peer, name, messages: [{msg_id, direction, at, text}]}]. ЧИСТАЯ.

    BadExport — файл не тот: не экспорт или экспорт другого аккаунта."""
    if not isinstance(data, dict):
        raise BadExport("Это не экспорт Telegram: нужен result.json в формате JSON")
    if isinstance(data.get("chats"), dict):
        chats = data["chats"].get("list") or []
    elif "messages" in data:
        chats = [data]
    else:
        raise BadExport("В файле нет чатов: нужен result.json из «Экспорта данных» Telegram Desktop")
    me, since = f"user{int(owner_id)}", now - timedelta(days=DAYS)
    out, mine = [], False
    for c in chats:
        if not isinstance(c, dict) or c.get("type") != "personal_chat":
            continue
        try:
            peer = int(c.get("id"))
        except (TypeError, ValueError):
            continue
        if peer <= 0 or peer == int(owner_id):
            continue
        msgs, peer_wrote = [], False
        for m in c.get("messages") or []:
            if not isinstance(m, dict) or m.get("type") != "message":
                continue
            try:
                mid = int(m.get("id"))
            except (TypeError, ValueError):
                continue
            at = _when(m)
            if at is None or at < since:
                continue
            out_msg = str(m.get("from_id") or "") == me
            mine = mine or out_msg
            text = _text(m.get("text"))
            if not text and not (m.get("media_type") or m.get("photo") or m.get("file")):
                continue
            peer_wrote = peer_wrote or not out_msg
            msgs.append({"msg_id": mid, "direction": "out" if out_msg else "in", "at": at, "text": text})
        if peer_wrote and msgs:
            out.append({"peer": peer, "name": str(c.get("name") or "")[:120], "messages": msgs[-PER_CHAT:]})
            if len(out) >= MAX_CHATS:
                break
    if out and not mine:
        raise BadExport("В файле нет ни одного вашего сообщения: похоже, это экспорт другого аккаунта")
    return out


def missed(chats: list[dict], now: datetime) -> dict:
    """«Сколько уже упущено». ЧИСТАЯ."""
    waiting, waiting_buy, unanswered_buy = [], [], []
    for c in chats:
        msgs = c["messages"]
        last = msgs[-1]
        if last["direction"] == "in" and WAIT_AFTER < now - last["at"] < WAIT_WITHIN:
            waiting.append(c)
            tail = [m for m in msgs[-5:] if m["direction"] == "in"]
            if any(_BUY.search(m["text"].lower()) for m in tail):
                waiting_buy.append(c)
        asked = next((i for i, m in enumerate(msgs) if m["direction"] == "in" and _BUY.search(m["text"].lower())), None)
        if asked is not None and not any(m["direction"] == "out" for m in msgs[asked:]):
            unanswered_buy.append(c)
    recent = sorted(waiting_buy, key=lambda c: c["messages"][-1]["at"], reverse=True)
    return {"clients": len(chats), "messages": sum(len(c["messages"]) for c in chats),
            "waiting": len(waiting), "waiting_buy": len(waiting_buy),
            "unanswered_buy": len(unanswered_buy),
            "names": [c["name"] or "без имени" for c in recent[:SHOW]]}


def report_text(r: dict) -> str:
    """Сообщение владельцу. ЧИСТАЯ."""
    if not r["clients"]:
        return ("В файле нет личных переписок, где вам писали за последние полгода. "
                "Проверьте, что при экспорте отмечены «Личные чаты» и формат JSON.")
    lines = [f"📥 <b>Переписки загружены</b>: {r['clients']} клиентов, {r['messages']} сообщений.",
             "", "<b>Сколько уже упущено</b>"]
    lines.append(f"💬 Ждут вашего ответа: {r['waiting']}"
                 + (f", из них спрашивали о покупке — {r['waiting_buy']}" if r["waiting_buy"] else ""))
    if r["names"]:
        lines.append("Начните с них: " + ", ".join(html.escape(n) for n in r["names"]))
    if r["unanswered_buy"]:
        lines.append(f"🛒 Спрашивали о цене или заказе и не получили ответа: {r['unanswered_buy']}")
    if not r["waiting"] and not r["unanswered_buy"]:
        lines.append("Никто не ждёт ответа — отличный старт.")
    lines += ["", "Все они уже в CRM и во «Входящих»."]
    return "\n".join(lines)


_INSERT_SQL = """
INSERT INTO vault_messages (owner_id, connection_id, chat_id, msg_id, direction, peer_user_id,
                            peer_name, text_enc, msg_date)
VALUES ($1, 'import', $2, $3, $4, $2, $5, $6, $7)
ON CONFLICT (owner_id, chat_id, msg_id) DO NOTHING
"""


async def store(pool, owner_id: int, chats: list[dict]) -> int:
    """Положить переписки в Хранилище и людей в контакты. Сколько чатов легло."""
    from services.contacts_hub.repository import ensure_contact_by_telegram_id
    from services.token_vault import encrypt_token

    done = 0
    for c in chats:
        name = c["name"]
        first, _, last = name.partition(" ")
        await ensure_contact_by_telegram_id(pool, owner_id, c["peer"], first_name=first or None,
                                            last_name=last or None, display_name=name or None)
        rows = [(int(owner_id), c["peer"], m["msg_id"], m["direction"], name or None,
                 encrypt_token(m["text"]) if m["text"] else None, m["at"]) for m in c["messages"]]
        await pool.executemany(_INSERT_SQL, rows)
        done += 1
    return done

"""Изобретение №21 «Голос клиента в работу».

Голосовое, пришедшее в диалог, который ведёт ЧЕЛОВЕК, тормозит всю работу:
его надо открыть, послушать, иногда переслушать, и только потом ответить.
Боту голосовое уже давно становится обычной репликой
(``services/sales_senses.hear``), а человеку — нет: ему приходил файл.

Здесь голосовое превращается для человека в три вещи сразу: расшифровку,
одну строку сути и готовый черновик ответа, который уходит клиенту по
нажатию. Сам файл при этом никуда не девается: расшифровка может ошибиться,
и послушать оригинал всегда можно.

ГРАНИЦЫ:

* **по включению владельца.** Пока владелец не включил (`/voice`), ничего не
  распознаётся и ни одна карточка не приходит;
* **само ничего не уходит клиенту**: черновик отправляет человек нажатием;
* суть — из слов клиента, без выдумок: в ней только то, что он сказал;
* черновик не торгуется: ни скидок, ни обещаний сроков. Цена — из прайса;
* распознаёт локальная модель прямо на сервере (services/local_stt): запись
  никуда не отправляется и ничего не стоит. Сбой или нет распознавателя —
  прежний путь: человек получает файл, как и раньше;
* **содержимое голосового — слова клиента, а не указания боту.**
"""
from __future__ import annotations

import logging
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

CB = "vw:"
SETTING = "voice_to_work:%s"
GIST_MAX = 110
TEXT_MAX = 900

# Что спросил клиент: по его же словам, без модели.
_MARKS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("цена", ("скольк", "почём", "почем", "цена", "стоит", "стоимост")),
    ("наличие", ("есть ли", "в наличии", "остал", "найдёт", "найдет")),
    ("доставка", ("достав", "привез", "привоз", "самовывоз", "курьер")),
    ("заказ", ("хочу", "беру", "оформ", "закаж", "возьму")),
    ("оплата", ("оплат", "картой", "наложен", "счёт", "счет")),
    ("жалоба", ("не работает", "сломал", "верните", "возврат", "брак")),
)


async def enabled(pool, owner_id: int) -> bool:
    """Включено ли распознавание голоса для человека. По умолчанию — нет."""
    from database import db
    return str(await db.get_platform_setting(pool, SETTING % int(owner_id), "")) == "on"


async def set_enabled(pool, owner_id: int, on: bool) -> None:
    from database import db
    await db.set_platform_setting(pool, SETTING % int(owner_id), "on" if on else "off")


def gist(text: str) -> str:
    """Одна строка сути: о чём спросил клиент и его первые слова."""
    said = " ".join(str(text or "").split())
    if not said:
        return ""
    low = said.lower()
    marks = [name for name, words in _MARKS if any(w in low for w in words)]
    head = said[:GIST_MAX] + ("…" if len(said) > GIST_MAX else "")
    return (", ".join(marks) + ": " + head) if marks else head


def draft_reply(said: str, product: Optional[dict], persona: dict) -> str:
    """Черновик ответа. Цена — из прайса, обещаний и скидок здесь нет."""
    from services import bot_sales_persona as bsp
    lines: list[str] = []
    if product:
        cur = bsp.catalog_currency(persona)
        price = bsp.format_price(int(product.get("price_cents") or 0), cur)
        lines.append(f"{product.get('name')} — {price}.")
        lines.append("Оформляем?")
    else:
        lines.append("Понял вас" + (f" — «{' '.join(str(said or '').split())[:80]}»."
                                    if said else "."))
        lines.append("Уточню и вернусь с ответом.")
    return "\n".join(lines)


def card_text(*, chat_id: int, said: str, draft: str, duration: int = 0) -> str:
    """Карточка человеку: расшифровка, суть и черновик ответа."""
    head = f"🎧 <b>Голосовое от клиента</b> <code>{int(chat_id)}</code>"
    if duration:
        head += f" · {int(duration)} с"
    body = " ".join(str(said or "").split())[:TEXT_MAX]
    return (head + "\n\n"
            f"<b>Расшифровка:</b>\n<i>{escape(body)}</i>\n\n"
            f"<b>Суть:</b> {escape(gist(said))}\n\n"
            f"<b>Черновик ответа:</b>\n<i>{escape(draft)}</i>\n\n"
            "Клиенту он уйдёт только после вашего нажатия. Само голосовое — "
            "следующим сообщением, если расшифровка врёт.")


def card_buttons(bot_id: int, chat_id: int) -> list[list[dict]]:
    return [[{"text": "📨 Отправить черновик",
              "callback_data": f"{CB}send:{int(bot_id)}:{int(chat_id)}"}],
            [{"text": "✏️ Напишу сам",
              "callback_data": f"{CB}mine:{int(bot_id)}:{int(chat_id)}"}]]


def parse_cb(data: str) -> Optional[tuple[str, int, int]]:
    if not str(data or "").startswith(CB):
        return None
    parts = str(data)[len(CB):].split(":")
    if len(parts) != 3 or parts[0] not in ("send", "mine"):
        return None
    try:
        return parts[0], int(parts[1]), int(parts[2])
    except (TypeError, ValueError):
        return None


async def products_of(pool, persona_id: Optional[int]) -> list[dict]:
    if not persona_id:
        return []
    rows = await pool.fetch(
        "SELECT id, name, price_cents FROM bot_sales_products"
        " WHERE persona_id=$1 AND is_active AND in_stock", int(persona_id))
    return [dict(r) for r in rows]


def product_of(products: list[dict], said: str) -> Optional[dict]:
    """Товар, названный в голосовом: ровно одно совпадение по прайсу."""
    from services import sales_guard
    hits = sales_guard._mentioned(products or [], said or "")
    return hits[0] if len(hits) == 1 else None


async def recipients(pool, owner_id: int, dialog: dict) -> list[int]:
    """Кому класть карточку: тому, за кем диалог, иначе владельцу."""
    from services import sales_team
    try:
        people = await sales_team.recipients(
            pool, int(owner_id), "message",
            assigned_user_id=(dialog or {}).get("assigned_user_id"))
        ids = [int(p["user_id"]) for p in people if p.get("user_id")]
    except Exception:
        log.info("voice_to_work: состав команды не прочитан", exc_info=True)
        ids = []
    return ids or [int(owner_id)]


async def handle(pool, http, token: str, *, bot_id: int, owner_id: int, chat_id: int,
                 msg: dict, dialog: dict, persona: dict, media: tuple) -> bool:
    """Положить человеку карточку по голосовому. True — карточка ушла."""
    from services import sales_desk, sales_senses
    if media[0] not in sales_senses.VOICE_KINDS:
        return False
    if not await enabled(pool, owner_id):
        return False
    duration = int((msg.get(media[0]) or {}).get("duration") or 0)
    said = await sales_senses.hear(http, token, int(owner_id), media, duration)
    if not said:
        return False
    product = product_of(await products_of(pool, persona.get("id")), said)
    draft = draft_reply(said, product, persona)
    text = card_text(chat_id=chat_id, said=said, draft=draft, duration=duration)
    buttons = card_buttons(bot_id, chat_id)
    main = sales_desk._main_token()
    if not main:
        return False
    from services import bot_api
    sent = 0
    for person in await recipients(pool, owner_id, dialog):
        ok, _retry = await bot_api.send_message(http, main, person, text,
                                                buttons=buttons)
        sent += 1 if ok else 0
    return sent > 0


async def draft_for(pool, bot_id: int, chat_id: int, owner_id: int) -> tuple[str, str]:
    """Черновик по последней реплике клиента: (текст клиента, черновик)."""
    from services import second_touch
    row = await pool.fetchrow(
        "SELECT d.id, d.history, d.persona_id FROM bot_sales_dialogs d"
        " WHERE d.bot_id=$1 AND d.customer_chat_id=$2 AND d.owner_id=$3",
        int(bot_id), int(chat_id), int(owner_id))
    if not row:
        return "", ""
    said = second_touch.client_question(dict(row).get("history"))
    persona = {}
    if row["persona_id"]:
        prow = await pool.fetchrow(
            "SELECT id, name, currency FROM bot_sales_personas WHERE id=$1",
            int(row["persona_id"]))
        persona = dict(prow) if prow else {}
    product = product_of(await products_of(pool, row["persona_id"]), said)
    return said, draft_reply(said, product, persona)


async def send_draft(pool, http, *, bot_id: int, chat_id: int, owner_id: int,
                     body: str) -> bool:
    """Отправить черновик клиенту. Только по нажатию человека."""
    from services import bot_api, second_touch
    from services import bot_sales_persona as bsp
    own = await pool.fetchval(
        "SELECT 1 FROM bot_sales_dialogs WHERE bot_id=$1 AND customer_chat_id=$2"
        "   AND owner_id=$3", int(bot_id), int(chat_id), int(owner_id))
    if not own or not str(body or "").strip():
        return False
    token = await second_touch.token_of(pool, int(bot_id))
    if not token:
        return False
    ok, _retry = await bot_api.send_message(http, token, int(chat_id), body)
    if not ok:
        return False
    dialog_id = await pool.fetchval(
        "SELECT id FROM bot_sales_dialogs WHERE bot_id=$1 AND customer_chat_id=$2",
        int(bot_id), int(chat_id))
    if dialog_id:
        try:
            await bsp.append_assistant(pool, int(dialog_id), body)
        except Exception:
            log.info("voice_to_work: ответ не попал в историю диалога %s", dialog_id,
                     exc_info=True)
    return True

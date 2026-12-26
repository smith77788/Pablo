"""Изобретение №23 «Три ответа под пальцем».

Оператор пишет одно и то же по двадцать раз на дню: «цена такая», «сейчас
уточню статус», «да, доставим». Руками это долго, а шаблоны в настройках
никто не заполняет. Здесь под уведомлением о диалоге лежат **три** кнопки с
готовыми ответами — ровно теми, что подходят к последней реплике клиента, —
и нажатие отправляет ответ клиенту от его же бота.

Что здесь честно:

* ответы собираются **из данных владельца**: цена берётся из прайса, а не
  придумывается. Нет совпадения по прайсу — кнопки с ценой не будет;
* **три, а не десять**: больше трёх кнопок никто не читает, и длинный список
  возвращает ту же проблему, от которой уходили;
* ответ **не торгуется**: ни скидок, ни сроков, ни обещаний возврата —
  это решения владельца;
* текст ответа собирается **в момент нажатия**, а не в момент показа: диалог
  мог измениться, и отправлять устаревшую цену нельзя;
* нажать может только владелец точки или человек его команды.
"""
from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)

CB = "qr:"
MAX = 3


def kinds_for(said: str) -> list[str]:
    """Какие из трёх ответов подходят к последней реплике клиента."""
    low = str(said or "").lower()
    out: list[str] = []
    if any(w in low for w in ("скольк", "почём", "почем", "цена", "стоит", "стоимост")):
        out.append("price")
    if any(w in low for w in ("где заказ", "где мой заказ", "когда привез", "когда будет",
                              "статус", "отправил")):
        out.append("status")
    if any(w in low for w in ("достав", "привез", "самовывоз", "курьер")):
        out.append("delivery")
    if "wait" not in out:
        out.append("wait")
    return out[:MAX]


def label_of(kind: str) -> str:
    return {"price": "💬 Назвать цену",
            "status": "📦 Уточню статус",
            "delivery": "🚚 О доставке",
            "wait": "⏳ Сейчас уточню"}.get(kind, "⏳ Сейчас уточню")


def body_of(kind: str, *, product: Optional[dict], persona: dict,
            delivery: str = "") -> str:
    """Текст ответа. Пусто — отвечать этим нечем, и кнопки быть не должно."""
    from services import bot_sales_persona as bsp
    if kind == "price":
        if not product:
            return ""
        cur = bsp.catalog_currency(persona)
        return (f"{product.get('name')} — "
                f"{bsp.format_price(int(product.get('price_cents') or 0), cur)}.")
    if kind == "status":
        return ("Смотрю ваш заказ и возвращаюсь с точным статусом. "
                "Срок назову только тот, который увижу.")
    if kind == "delivery":
        text = str(delivery or "").strip()
        return text[:400] if text else ""
    if kind == "wait":
        return "Принял, уточняю и вернусь с ответом."
    return ""


async def delivery_text(pool, persona_id: Optional[int]) -> str:
    """Условия доставки — строками, которые завёл сам владелец. Пусто — нечем."""
    if not persona_id:
        return ""
    rows = await pool.fetch(
        "SELECT name, price_cents, eta, zones FROM bot_sales_delivery"
        " WHERE persona_id=$1 AND is_active ORDER BY id LIMIT 3", int(persona_id))
    parts: list[str] = []
    for r in rows:
        line = str(r["name"] or "").strip() or "Доставка"
        cents = int(r["price_cents"] or 0)
        line += " — бесплатно" if cents == 0 else f" — {cents // 100}.{cents % 100:02d}"
        if str(r["eta"] or "").strip():
            line += f", {str(r['eta']).strip()}"
        if str(r["zones"] or "").strip():
            line += f" ({str(r['zones']).strip()})"
        parts.append(line)
    return "\n".join(parts)


async def options(pool, *, bot_id: int, chat_id: int, owner_id: int) -> list[dict]:
    """Три ответа под текущую реплику клиента: [{kind,label,body}]."""
    from services import second_touch, voice_to_work
    row = await pool.fetchrow(
        "SELECT id, history, persona_id FROM bot_sales_dialogs"
        " WHERE bot_id=$1 AND customer_chat_id=$2 AND owner_id=$3",
        int(bot_id), int(chat_id), int(owner_id))
    if not row:
        return []
    said = second_touch.client_question(dict(row).get("history"))
    persona = await second_touch.persona_of(pool, row["persona_id"])
    products = await voice_to_work.products_of(pool, row["persona_id"])
    product = voice_to_work.product_of(products, said)
    delivery = await delivery_text(pool, row["persona_id"])
    out = []
    for kind in kinds_for(said):
        body = body_of(kind, product=product, persona=persona, delivery=delivery)
        if body:
            out.append({"kind": kind, "label": label_of(kind), "body": body})
    return out[:MAX]


def buttons(bot_id: int, chat_id: int, opts: list[dict]) -> list[dict]:
    """Ряд кнопок для уведомления. Пустой список — ряда нет вовсе."""
    return [{"text": o["label"],
             "callback_data": f"{CB}{int(bot_id)}:{int(chat_id)}:{o['kind']}"}
            for o in (opts or [])[:MAX]]


def parse_cb(data: str) -> Optional[tuple[int, int, str]]:
    if not str(data or "").startswith(CB):
        return None
    parts = str(data)[len(CB):].split(":")
    if len(parts) != 3:
        return None
    if parts[2] not in ("price", "status", "delivery", "wait"):
        return None
    try:
        return int(parts[0]), int(parts[1]), parts[2]
    except (TypeError, ValueError):
        return None


async def rows_for(pool, *, bot_id: int, chat_id: int, owner_id: int) -> list[dict]:
    """Готовый ряд кнопок под уведомление. Сбой — ряда просто нет."""
    try:
        return buttons(bot_id, chat_id, await options(pool, bot_id=bot_id,
                                                      chat_id=chat_id,
                                                      owner_id=owner_id))
    except Exception:
        log.info("quick_replies: готовые ответы не собраны bot=%s", bot_id, exc_info=True)
        return []


async def send(pool, http, *, bot_id: int, chat_id: int, owner_id: int,
               kind: str) -> str:
    """Отправить готовый ответ клиенту. Возвращает отправленный текст или пусто."""
    from services import bot_api, second_touch
    from services import bot_sales_persona as bsp
    opts = await options(pool, bot_id=bot_id, chat_id=chat_id, owner_id=owner_id)
    body = next((o["body"] for o in opts if o["kind"] == kind), "")
    if not body:
        return ""
    token = await second_touch.token_of(pool, int(bot_id))
    if not token:
        return ""
    ok, _retry = await bot_api.send_message(http, token, int(chat_id), body)
    if not ok:
        return ""
    dialog_id = await pool.fetchval(
        "SELECT id FROM bot_sales_dialogs WHERE bot_id=$1 AND customer_chat_id=$2"
        "   AND owner_id=$3", int(bot_id), int(chat_id), int(owner_id))
    if dialog_id:
        try:
            await bsp.append_assistant(pool, int(dialog_id), body)
        except Exception:
            log.info("quick_replies: ответ не попал в историю диалога %s", dialog_id,
                     exc_info=True)
    return body

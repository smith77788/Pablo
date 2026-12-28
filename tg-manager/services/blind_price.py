"""«Тайная цена»: клиент называет свою цену так, что продавец её не видит.

ЗАЧЕМ. Торг в переписке — «будет дешевле?», «а за сколько отдадите?» —
это угадывание с обеих сторон. Клиент боится назвать свою цену, продавец —
свой минимум, переписка тянется, и часть сделок срывается, хотя цена,
устраивающая обоих, была. Здесь посредник — бот: клиент тайно пишет, сколько
готов заплатить, а бот сверяет с минимумом продавца, которого клиент не видит.

ПРАВИЛА ЧЕСТНОСТИ (видны клиенту в первом сообщении).
* Минимум продавца — цена товара минус «макс. скидка без оператора»
  персоны (discount_max_percent). Ту же скидку бот-продавец и так вправе
  дать сам, поэтому механика не открывает ничего сверх того, что уже
  разрешено. Без этой настройки и без включённого флага
  (bot_sales_personas.blind_price_enabled) кнопки нет вовсе.
* Сошлись (цена клиента не ниже минимума) — сделка по цене клиента, но не
  дороже цены в прайсе. Посередине между ценой и минимумом не делим: из
  середины и своей цены клиент вычислил бы минимум продавца.
* Не сошлись — клиент узнаёт только «пока не сошлись». Его цену владелец
  не видит ни в каком виде; минимум не раскрывается.
* Одна попытка на товар в сутки: иначе минимум нащупывается перебором.
* Сошлись — диалог переходит к человеку (как «просит оператора»), владелец
  получает итоговую цену и оформляет заказ. Деньги бот здесь не берёт.

Текст клиента — данные: из него берётся только число.
"""
from __future__ import annotations

import hashlib
import html
import logging
import re
import secrets
from typing import Optional

log = logging.getLogger(__name__)

CALLBACK_PREFIX = "bp:"
ATTEMPT_WINDOW_H = 24
PENDING_MIN = 30

_HAGGLE = re.compile(
    r"дешевл|скидк|дорого|уступ|торг|подешевле|последн\w*\s+цен|лучш\w*\s+цен|"
    r"можно\s+меньше|за\s+сколько\s+отдад|сбавит|подвинет", re.I)


# ── Чистые помощники ─────────────────────────────────────────────────────────

def wants_offer(text: str) -> bool:
    """Клиент торгуется? ЧИСТАЯ."""
    return bool(_HAGGLE.search(text or ""))


def floor_cents(price_cents, max_pct) -> Optional[int]:
    """Минимум продавца: цена минус макс. скидка. None — механики нет. ЧИСТАЯ."""
    try:
        price, pct = int(price_cents or 0), int(max_pct or 0)
    except (TypeError, ValueError):
        return None
    if price <= 0 or not 0 < pct < 100:
        return None
    # Вверх до цента: минимум не ниже того, что разрешено скидкой.
    return price - (price * pct) // 100


def parse_bid(text: str) -> Optional[int]:
    """Сумма из ответа клиента в центах: «450», «1 500», «99,90», «2к». ЧИСТАЯ."""
    t = (text or "").strip().lower().replace("\u00a0", " ")
    m = re.search(r"(\d{1,3}(?:[ ]\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(к|k|тыс\w*)?", t)
    if not m:
        return None
    whole = int(m.group(1).replace(" ", ""))
    frac = (m.group(2) or "0").ljust(2, "0")
    cents = whole * 100 + int(frac)
    if m.group(3):
        cents *= 1000
    return cents if 0 < cents < 10 ** 13 else None


# ── Честная цена с печатью (bot_sales_personas.blind_price_sealed) ───────────
# Цена сделки выбирается случайно между минимумом и прайсом и запечатывается до
# того, как клиент назовёт сумму. Сделка — по запечатанной цене, если сумма
# клиента не ниже неё. Сумма клиента на цену не влияет: занижать бессмысленно,
# честно назвать свой максимум — лучшее, что клиент может сделать.

def seal_hash(price_cents: int, salt: str) -> str:
    return hashlib.sha256(f"{int(price_cents)}:{salt}".encode()).hexdigest()


def draw_sealed(floor: int, price_cents: int) -> tuple[int, str, str]:
    """(цена, соль, печать). Цена — целые единицы валюты в [минимум, прайс]."""
    lo = -(-int(floor) // 100) * 100
    hi = int(price_cents)
    p = hi if lo >= hi else lo + secrets.randbelow((hi - lo) // 100 + 1) * 100
    p = min(p, hi)
    salt = secrets.token_hex(8)
    return p, salt, seal_hash(p, salt)


def evaluate_sealed(bid_cents: int, sealed_cents: int) -> dict:
    """Сошлись, если сумма клиента не ниже запечатанной цены; цена — запечатанная. ЧИСТАЯ."""
    return {"matched": int(bid_cents) >= int(sealed_cents), "price_cents": int(sealed_cents)}


def sealed_intro_text(name: str, price_cents: int, currency: str, h: str) -> str:
    return (f"Напишите одним числом максимум, который готовы заплатить за «{html.escape(name)}» "
            f"(цена в прайсе {_money(price_cents, currency)}).\n\n"
            f"Цена сделки уже выбрана и запечатана, печать: {h[:16]}. "
            "Если ваш максимум не ниже неё, покупаете по запечатанной цене, а не по своей "
            "сумме. Ваша сумма на цену не влияет, поэтому занижать её нет смысла. "
            "Продавец вашу сумму не увидит. После сделки покажу цену и ключ печати.")


def sealed_match_text(name: str, price_cents: int, currency: str, salt: str) -> str:
    return (f"🤝 Договорились: «{html.escape(name)}» за {_money(price_cents, currency)}.\n"
            f"Проверка печати: SHA-256 от «{int(price_cents)}:{salt}». "
            "Передаю менеджеру, он оформит заказ по этой цене.")


SEALED_MISS_TEXT = ("Пока не сошлись: запечатанная цена выше вашей суммы. Ваша сумма осталась "
                    "между нами. Попробовать снова можно через сутки, цена будет выбрана заново.")


def evaluate(bid_cents: int, floor: int, price_cents: int) -> dict:
    """{matched, price_cents}. Сошлись — по цене клиента, не дороже прайса. ЧИСТАЯ."""
    if bid_cents >= floor:
        return {"matched": True, "price_cents": min(int(bid_cents), int(price_cents))}
    return {"matched": False, "price_cents": None}


def pick_product(texts: list[str], products: list[dict]) -> Optional[dict]:
    """Товар, о котором торгуются: последний названный в реплике клиента. ЧИСТАЯ."""
    from services.bot_sales_persona import match_order_items

    by_name = {(p.get("name") or "").strip(): p for p in products or []}
    for t in reversed([x for x in texts if x]):
        items, _ = match_order_items(t, products)
        if len(items) == 1:
            return by_name.get(items[0].get("product") or items[0]["name"])
    # Один товар в прайсе — о нём и речь.
    live = [p for p in products or [] if p.get("is_active", True) and int(p.get("price_cents") or 0) > 0]
    return live[0] if len(live) == 1 else None


def _money(cents: int, currency: str) -> str:
    from services.bot_sales_persona import format_price
    return format_price(int(cents), currency or "USD")


def offer_markup(product_id: int) -> dict:
    return {"inline_keyboard": [[{"text": "🤝 Назвать свою цену тайно",
                                  "callback_data": f"{CALLBACK_PREFIX}{int(product_id)}"}]]}


def intro_text(name: str, price_cents: int, currency: str) -> str:
    return (f"Напишите одним числом, сколько вы готовы заплатить за «{html.escape(name)}» "
            f"(цена в прайсе {_money(price_cents, currency)}).\n\n"
            "Продавец вашу цену не увидит. Если она не ниже его минимума, сделка "
            "состоится по вашей цене. Если ниже — никто ничего не узнает, а "
            "попробовать снова можно через сутки.")


def match_text(name: str, price_cents: int, currency: str) -> str:
    return (f"🤝 Договорились: «{html.escape(name)}» за {_money(price_cents, currency)}.\n"
            "Передаю менеджеру, он оформит заказ по этой цене.")


MISS_TEXT = ("Пока не сошлись. Ваша цена осталась между нами: продавец её не видит. "
             "Попробовать снова можно через сутки.")
ALREADY_TEXT = "По этому товару вы уже называли цену сегодня. Попробовать снова можно через сутки."
ASK_NUMBER_TEXT = "Напишите сумму одним числом, например 450."


# ── База ─────────────────────────────────────────────────────────────────────

async def _setup(pool, bot_id: int, product_id: int) -> Optional[tuple[dict, dict, int]]:
    """(персона, товар, минимум) или None, если механики для товара нет."""
    from services.bot_sales_persona import get_persona_for_bot

    persona = await get_persona_for_bot(pool, int(bot_id))
    if not persona or not persona.get("is_active") or not persona.get("blind_price_enabled"):
        return None
    row = await pool.fetchrow(
        "SELECT * FROM bot_sales_products WHERE id=$1 AND persona_id=$2 AND owner_id=$3 "
        "AND is_active=TRUE", int(product_id), int(persona["id"]), int(persona["owner_id"]))
    if not row:
        return None
    product = dict(row)
    floor = floor_cents(product.get("price_cents"), persona.get("discount_max_percent"))
    if floor is None:
        return None
    return persona, product, floor


async def offer_for(pool, bot_id: int, persona: dict, texts: list[str]) -> Optional[dict]:
    """Кнопка «Назвать свою цену тайно» под ответом продавца или None."""
    if not persona or not persona.get("blind_price_enabled"):
        return None
    if floor_cents(1000, persona.get("discount_max_percent")) is None:
        return None
    from services.bot_sales_persona import list_products
    product = pick_product(texts, await list_products(pool, int(persona["id"]), active_only=True))
    if not product or floor_cents(product.get("price_cents"), persona.get("discount_max_percent")) is None:
        return None
    return offer_markup(int(product["id"]))


async def start(pool, bot_id: int, chat_id: int, product_id: int) -> Optional[str]:
    """Нажата кнопка: ответ клиенту или None, если механики нет."""
    s = await _setup(pool, bot_id, product_id)
    if not s:
        return None
    persona, product, _floor = s
    # Валюта — одна на менеджера (catalog_currency), как у прайса и заказов.
    from services.bot_sales_persona import catalog_currency
    cur = catalog_currency(persona)
    recent = await pool.fetchval(
        "SELECT 1 FROM blind_price_bids WHERE bot_id=$1 AND chat_id=$2 AND product_id=$3 "
        "AND status <> 'pending' AND created_at > now() - make_interval(hours => $4) LIMIT 1",
        int(bot_id), int(chat_id), int(product_id), ATTEMPT_WINDOW_H)
    if recent:
        return ALREADY_TEXT
    # Одна открытая попытка на чат: новая кнопка заменяет прежнюю.
    await pool.execute(
        "DELETE FROM blind_price_bids WHERE bot_id=$1 AND chat_id=$2 AND status='pending'",
        int(bot_id), int(chat_id))
    if persona.get("blind_price_sealed"):
        sealed, salt, h = draw_sealed(_floor, int(product["price_cents"]))
        await pool.execute(
            "INSERT INTO blind_price_bids(owner_id, bot_id, chat_id, product_id, currency, "
            "sealed_cents, seal_salt, seal_hash) VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
            int(persona["owner_id"]), int(bot_id), int(chat_id), int(product_id),
            cur, sealed, salt, h)
        return sealed_intro_text(product.get("name") or "", int(product["price_cents"]),
                                 cur, h)
    await pool.execute(
        "INSERT INTO blind_price_bids(owner_id, bot_id, chat_id, product_id, currency) "
        "VALUES($1,$2,$3,$4,$5)",
        int(persona["owner_id"]), int(bot_id), int(chat_id), int(product_id),
        cur)
    return intro_text(product.get("name") or "", int(product["price_cents"]), cur)


async def pending(pool, bot_id: int, chat_id: int) -> Optional[dict]:
    r = await pool.fetchrow(
        "SELECT * FROM blind_price_bids WHERE bot_id=$1 AND chat_id=$2 AND status='pending' "
        "AND created_at > now() - make_interval(mins => $3) ORDER BY id DESC LIMIT 1",
        int(bot_id), int(chat_id), PENDING_MIN)
    return dict(r) if r else None


async def submit(pool, bid_row: dict, text: str) -> Optional[dict]:
    """Ответ клиента на открытую попытку.

    {reply, matched, summary?}; None — механика пропала (выключили, товар убрали):
    попытка закрывается, сообщение уходит продавцу как обычно."""
    s = await _setup(pool, bid_row["bot_id"], bid_row["product_id"])
    if not s:
        await pool.execute("DELETE FROM blind_price_bids WHERE id=$1", int(bid_row["id"]))
        return None
    _persona, product, floor = s
    bid = parse_bid(text)
    if bid is None:
        return {"reply": ASK_NUMBER_TEXT, "matched": False, "open": True}
    sealed = bid_row.get("sealed_cents")
    res = (evaluate_sealed(bid, int(sealed)) if sealed is not None
           else evaluate(bid, floor, int(product["price_cents"])))
    # Решение пишется один раз: повторная доставка того же сообщения не
    # превращает «не сошлись» в новую попытку.
    done = await pool.fetchval(
        "UPDATE blind_price_bids SET status=$2, bid_cents=$3, price_cents=$4, decided_at=now() "
        "WHERE id=$1 AND status='pending' RETURNING id",
        int(bid_row["id"]), "matched" if res["matched"] else "missed",
        # Чужую цену при несовпадении не храним: её не должен увидеть никто.
        bid if res["matched"] else None, res["price_cents"])
    if not done:
        return None
    cur = product.get("currency") or "USD"
    if not res["matched"]:
        return {"reply": SEALED_MISS_TEXT if sealed is not None else MISS_TEXT, "matched": False}
    name = product.get("name") or ""
    reply = (sealed_match_text(name, res["price_cents"], cur, bid_row.get("seal_salt") or "")
             if sealed is not None else match_text(name, res["price_cents"], cur))
    return {"reply": reply, "matched": True,
            "summary": (f"🤝 Тайная цена: договорились.\nТовар: {name}\n"
                        f"Цена клиента: {_money(res['price_cents'], cur)} "
                        f"(в прайсе {_money(int(product['price_cents']), cur)}). "
                        "Ваш минимум соблюдён. Оформите заказ по этой цене.")}


async def on_message(pool, http, token, bot_id: int, owner_id: int, chat_id: int,
                     text: str, from_user: dict, bot_row: dict | None) -> bool:
    """Сообщение клиента при открытой попытке. True — обработано здесь."""
    from services import bot_api

    row = await pending(pool, bot_id, chat_id)
    if not row:
        return False
    res = await submit(pool, row, text)
    if res is None:
        return False
    await bot_api.send_message(http, token, int(chat_id), res["reply"])
    if res.get("matched"):
        await _hand_to_owner(pool, http, bot_id, owner_id, chat_id, text, res, from_user, bot_row)
    return True


async def _hand_to_owner(pool, http, bot_id, owner_id, chat_id, text, res, from_user, bot_row):
    """Сошлись: диалог у человека, владельцу — итог. Fail-soft."""
    from services import bot_sales_persona as bsp
    from services import sales_desk
    try:
        persona = await bsp.get_persona_for_bot(pool, int(bot_id))
        dialog = await bsp.get_or_create_dialog(pool, int(bot_id), int(chat_id), int(owner_id),
                                                (persona or {}).get("id"))
        await bsp.append_turn(pool, dialog["id"], text, res["reply"], stage="handoff",
                              handed_off=True)
    except Exception:
        log.warning("blind_price: диалог не передан человеку bot=%s", bot_id, exc_info=True)
    await sales_desk.notify_staff(pool, http, owner_id=int(owner_id), bot_id=int(bot_id),
                                  chat_id=int(chat_id), kind="blind", from_user=from_user,
                                  summary=res.get("summary") or "", bot_row=bot_row)


async def on_button(pool, http, token, bot_id: int, chat_id: int, data: str) -> None:
    from services import bot_api

    try:
        pid = int((data or "")[len(CALLBACK_PREFIX):])
    except ValueError:
        return
    reply = await start(pool, bot_id, chat_id, pid)
    if reply:
        await bot_api.send_message(http, token, int(chat_id), reply)

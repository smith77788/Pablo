"""Посредник сделки: ИИ-агент покупателя договаривается с точкой без торга.

ЗАЧЕМ. ИИ-агенты покупателей уже ходят по магазинам за людьми. Если два ИИ
торгуются друг с другом, выигрывает тот, кто лучше блефует, а не тот, у кого
честнее цена: исследования 2026 года показывают, что сильные переговорщики
делают рынок хуже, и честность надо закладывать в правила площадки, а не в
агентов. Здесь правила такие:

1. Агент берёт прайс точки с печатью (`GET /deal/<бот>/offer`).
2. Агент просит запечатать цену на товар (`POST /deal/<бот>/seal`). Посредник
   случайно выбирает цену сделки между минимумом владельца и прайсом, не зная
   ничего о покупателе, и отдаёт только её отпечаток SHA-256.
3. Агент называет максимум (`POST /deal/<бот>/bid`). Не ниже запечатанной
   цены — сделка по запечатанной цене и ключ печати для проверки. Ниже — сделки
   нет, цена остаётся закрытой. Максимум на цену не влияет, поэтому агенту
   выгодно назвать честный максимум, а блеф ничего не даёт.
4. Сделка ничего не обязывает, пока человек сам не откроет ссылку в Telegram.
   Только тогда точка получает заявку, и менеджер оформляет заказ по этой цене.

ГРАНИЦЫ. Точка включает посредника сама (`agent_deals_enabled`). Посредник
никому не пишет первым: на адрес приходит агент, в бот приходит человек.
Минимум владельца наружу не уходит. Одна печать на товар для одного агента в
сутки, иначе минимум можно было бы выщупать повторами.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import secrets
from typing import Optional

log = logging.getLogger(__name__)

START_PREFIX = "q-"          # /start q-<токен> в боте точки
MAX_QTY = 1000
SEAL_TTL_MIN = 30            # печать живёт полчаса
CLAIM_TTL_H = 48             # ссылку для человека можно открыть двое суток
SEALS_PER_DAY = 1            # печатей на товар от одного агента в сутки

MECHANISM = {
    "name": "sealed-price",
    "steps": [
        "POST seal {product_id, qty}: the price is drawn between the seller's floor and "
        "the list price and committed as sha256('<unit_cents>:<salt>')",
        "POST bid {seal_id, max_unit_cents}: if max >= sealed price, the deal is at the "
        "sealed price and the salt is revealed; otherwise no deal and the price stays sealed",
    ],
    "truthful": "Your max never changes the price. Bidding your true max is optimal.",
    "binding": "Nothing is binding until the human opens confirm_url in Telegram.",
    "limits": f"One seal per product per caller per day; a seal expires in {SEAL_TTL_MIN} min.",
}


# ── Чистые функции ───────────────────────────────────────────────────────────

def price_list_seal(items: list[dict]) -> str:
    """Отпечаток прайса: агент может показать человеку, по какому прайсу шёл. ЧИСТАЯ."""
    rows = sorted((int(i["id"]), str(i["name"]), int(i["price_cents"])) for i in items)
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def caller_key(ip: str, secret: str) -> str:
    """Ключ агента без самого адреса: HMAC адреса с секретом сервера. ЧИСТАЯ."""
    return hmac.new((secret or "deal").encode(), (ip or "").encode(), hashlib.sha256).hexdigest()[:32]


def parse_int(v, lo: int, hi: int) -> Optional[int]:
    """Целое в [lo, hi] или None. ЧИСТАЯ."""
    if isinstance(v, bool):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    if isinstance(v, float) and v != n:
        return None
    return n if lo <= n <= hi else None


def offer_item(p: dict, currency: str) -> dict:
    """Позиция прайса для агента. Валюта — менеджера (catalog_currency), одна на
    весь прайс, как у клиента в чате, а не своя колонка товара."""
    return {"id": int(p["id"]), "name": p.get("name") or "", "unit": p.get("unit") or "",
            "price_cents": int(p["price_cents"]), "currency": currency}


def claim_text(name: str, qty: int, unit_cents: int, currency: str, salt: str) -> str:
    from services.bot_sales_persona import format_price as _money
    total = _money(unit_cents * qty, currency)
    return (f"🤝 Ваш ИИ-помощник договорился через посредника Infragram: "
            f"«{html.escape(name)}» × {qty} по {_money(unit_cents, currency)} за штуку, "
            f"итого {total}.\n"
            f"Проверка печати: SHA-256 от «{int(unit_cents)}:{html.escape(salt)}».\n\n"
            "Передаю менеджеру, он оформит заказ по этой цене. Если передумали, просто "
            "напишите об этом.")


CLAIM_GONE_TEXT = ("Эта ссылка уже использована или устарела. Попросите помощника "
                   "договориться заново или напишите, что хотите заказать.")


# ── База ─────────────────────────────────────────────────────────────────────

async def point(pool, username: str) -> Optional[dict]:
    """Точка по имени бота, если владелец включил посредника. Иначе None."""
    u = (username or "").lstrip("@").strip()
    if not u or len(u) > 64:
        return None
    row = await pool.fetchrow(
        "SELECT p.*, mb.bot_id AS via_bot, mb.username AS bot_username FROM managed_bots mb "
        "JOIN bot_sales_personas p ON p.bot_id = mb.bot_id OR p.id = ("
        "  SELECT e.persona_id FROM sales_persona_extra e "
        "  WHERE e.kind = 'bot' AND e.target_id = mb.bot_id) "
        "WHERE lower(mb.username) = lower($1) AND p.is_active = TRUE "
        "AND p.agent_deals_enabled = TRUE LIMIT 1", u)
    if not row:
        return None
    out = dict(row)
    out["bot_id"] = out.pop("via_bot")   # бот, к которому обратились
    return out


async def offer(pool, p: dict) -> dict:
    from services.bot_sales_persona import catalog_currency, list_products
    cur = catalog_currency(p)
    items = [offer_item(x, cur) for x in await list_products(pool, int(p["id"]), active_only=True)
             if int(x.get("price_cents") or 0) > 0]
    return {"seller": p.get("company_name") or p.get("name") or "",
            "bot": "@" + str(p.get("bot_username") or ""),
            "items": items, "price_list_sha256": price_list_seal(items),
            "mechanism": MECHANISM}


async def seal(pool, p: dict, caller: str, product_id: int, qty: int) -> dict:
    """{seal_id, sha256, expires_min} или {error}."""
    from services.blind_price import draw_sealed, floor_cents
    from services.bot_sales_persona import catalog_currency
    prod = await pool.fetchrow(
        "SELECT * FROM bot_sales_products WHERE id=$1 AND persona_id=$2 AND is_active=TRUE",
        int(product_id), int(p["id"]))
    if not prod or int(prod["price_cents"] or 0) <= 0:
        return {"error": "unknown product_id: take ids from GET offer"}
    used = await pool.fetchval(
        "SELECT count(*) FROM agent_deal_offers WHERE bot_id=$1 AND caller=$2 AND product_id=$3 "
        "AND created_at > now() - interval '1 day'", int(p["bot_id"]), caller, int(product_id))
    if int(used or 0) >= SEALS_PER_DAY:
        return {"error": "one seal per product per day: try again tomorrow"}
    price = int(prod["price_cents"])
    floor = floor_cents(price, p.get("discount_max_percent"))
    unit, salt, h = draw_sealed(price if floor is None else floor, price)
    token = secrets.token_urlsafe(18)
    await pool.execute(
        "INSERT INTO agent_deal_offers(token, owner_id, bot_id, product_id, qty, list_cents, "
        "sealed_cents, seal_salt, seal_hash, currency, caller) "
        "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
        token, int(p["owner_id"]), int(p["bot_id"]), int(product_id), int(qty), price,
        unit, salt, h, catalog_currency(p), caller)
    return {"seal_id": token, "sha256": h, "expires_min": SEAL_TTL_MIN}


async def bid(pool, p: dict, caller: str, seal_id: str, max_unit: int) -> dict:
    """Решение посредника по максимуму агента. Решение пишется один раз."""
    row = await pool.fetchrow(
        "UPDATE agent_deal_offers SET status = CASE WHEN sealed_cents <= $4 THEN 'matched' "
        "ELSE 'missed' END, decided_at = now() "
        "WHERE token=$1 AND bot_id=$2 AND caller=$3 AND status='sealed' "
        "AND created_at > now() - make_interval(mins => $5) RETURNING *",
        str(seal_id), int(p["bot_id"]), caller, int(max_unit), SEAL_TTL_MIN)
    if not row:
        return {"error": "seal not found, already used or expired"}
    if row["status"] != "matched":
        return {"deal": False, "note": "Your max is below the sealed price. The price stays sealed."}
    unit = int(row["sealed_cents"])
    return {"deal": True, "unit_cents": unit, "qty": int(row["qty"]),
            "total_cents": unit * int(row["qty"]), "currency": row["currency"],
            "salt": row["seal_salt"], "sha256": row["seal_hash"],
            "confirm_url": f"https://t.me/{p.get('bot_username')}?start={START_PREFIX}{row['token']}",
            "binding": MECHANISM["binding"]}


async def claim(pool, http, token: str, bot_id: int, chat_id: int, param: str,
                from_user: dict | None = None, bot_row: dict | None = None) -> bool:
    """/start q-<токен>: человек сам подтвердил сделку агента. True — ответили."""
    from services import bot_api, sales_desk
    key = param[len(START_PREFIX):]
    if not key or len(key) > 64:
        return False
    row = await pool.fetchrow(
        "UPDATE agent_deal_offers SET status='claimed', claimed_at=now(), chat_id=$3 "
        "WHERE token=$1 AND bot_id=$2 AND status='matched' "
        "AND decided_at > now() - make_interval(hours => $4) RETURNING *",
        key, int(bot_id), int(chat_id), CLAIM_TTL_H)
    if not row:
        await bot_api.send_message(http, token, int(chat_id), CLAIM_GONE_TEXT)
        return True
    name = await pool.fetchval("SELECT name FROM bot_sales_products WHERE id=$1",
                               int(row["product_id"])) or ""
    text = claim_text(name, int(row["qty"]), int(row["sealed_cents"]), row["currency"],
                      row["seal_salt"])
    await bot_api.send_message(http, token, int(chat_id), text)
    from services.bot_sales_persona import format_price as _money
    summary = (f"Товар: {name} × {int(row['qty'])}\n"
               f"Цена за штуку: {_money(int(row['sealed_cents']), row['currency'])} "
               f"(в прайсе {_money(int(row['list_cents']), row['currency'])}). "
               "Ваш минимум соблюдён. Оформите заказ по этой цене.")
    try:
        from services import bot_sales_persona as bsp
        persona = await bsp.get_persona_for_bot(pool, int(bot_id))
        dialog = await bsp.get_or_create_dialog(pool, int(bot_id), int(chat_id),
                                                int(row["owner_id"]), (persona or {}).get("id"))
        await bsp.append_turn(pool, dialog["id"], "/start", text, stage="handoff", handed_off=True)
    except Exception:
        log.warning("deal_mediator: диалог не передан человеку bot=%s", bot_id, exc_info=True)
    await sales_desk.notify_staff(pool, http, owner_id=int(row["owner_id"]), bot_id=int(bot_id),
                                  chat_id=int(chat_id), kind="agent", from_user=from_user,
                                  summary=summary, bot_row=bot_row)
    return True

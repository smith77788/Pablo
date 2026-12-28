"""Товар-ссылка: любой товар прайса продаётся в любом чате.

ЗАЧЕМ. Чтобы показать товар другу, клиент пересылал скриншот, и продажа на этом
кончалась. Теперь у каждого товара есть ссылка t.me/<бот>?start=p-<товар>-<кто
поделился>: по ней открывается карточка с сегодняшней ценой и остатком, а
«Заказать» сразу кладёт товар в заказ. Ту же карточку можно отправить живой в
любой чат или канал: цена и остаток на ней обновляются сами, а у снятого с
продажи товара кнопка «Заказать» пропадает.

Делать для этого ничего не нужно: ссылка есть у каждого товара. Пришедший
записан за тем, кто поделился (referrals), — на этом стоят «Сарафан» и кошелёк
скидок (services/sales_wallet). Показывается только то, что владелец сам внёс в
прайс; если он не называет цены, их нет и на карточке.

Карточка, которую бот-продавец прислал клиенту в личку по ссылке на товар,
тоже живая (план CRM, 4.1): при смене цены, остатка или снятии с продажи бот
правит своё же сообщение. Новых сообщений клиенту это не шлёт.
"""
from __future__ import annotations

import html
import logging
from typing import Optional
from urllib.parse import quote

log = logging.getLogger(__name__)

START = "p-"             # /start боту продавца — карточка товара
SHARE_START = "ps-"      # /start главному боту — отправить живую карточку
INLINE_PREFIX = "p-"     # «@бот p-…»
CALLBACK_PREFIX = "sp:"  # кнопки у бота продавца
CARD_CALLBACK = "spc:"   # «Обновить» на живой карточке
CARDS_PER_PRODUCT = 200
REFRESH_BATCH = 100
LOW_STOCK = 5


def parse_ref(raw: str) -> Optional[tuple[int, int]]:
    """«<товар>-<кто поделился>» → (товар, человек или 0). ЧИСТАЯ."""
    pid, _, who = (raw or "").partition("-")
    if not (pid.isdecimal() and pid.isascii() and len(pid) < 19):
        return None
    return int(pid), int(who) if who.isdecimal() and who.isascii() and len(who) < 19 else 0


def product_link(bot_username: str, product_id: int, sharer: int = 0) -> str:
    tail = f"-{int(sharer)}" if int(sharer) > 0 else ""
    return f"https://t.me/{bot_username}?start={START}{int(product_id)}{tail}"


def card_text(p: dict) -> str:
    """Карточка товара (HTML). ЧИСТАЯ."""
    from services import sales_cart
    from services.bot_sales_persona import format_price
    head = f"🛍 <b>{html.escape(p['name'])}</b>" + (f" · {html.escape(p['seller'])}" if p.get("seller") else "")
    out = [head]
    if p.get("description"):
        out.append(html.escape(str(p["description"])[:400]))
    if not p["on_sale"]:
        return "\n\n".join([*out, "Сейчас не продаётся."])
    if p.get("disclose_prices", True) and int(p.get("price_cents") or 0) > 0:
        prices = [int(v.get("price_cents") or p["price_cents"]) for v in sales_cart.variants(p)] or [int(p["price_cents"])]
        out.append(("от " if len(set(prices)) > 1 else "") + f"<b>{html.escape(format_price(min(prices), p['currency']))}</b>")
    left = p.get("stock_qty")
    if left is not None and int(left) <= LOW_STOCK:
        out.append(f"🔥 Осталось: {int(left)}")
    return "\n\n".join(out)


def share_url(p: dict, sharer: int) -> str:
    text = f"Смотри: «{p['name']}»" + (f" в «{p['seller']}»" if p.get("seller") else "")
    return (f"https://t.me/share/url?url={quote(product_link(p['bot_username'], p['id'], sharer), safe='')}"
            f"&text={quote(text, safe='')}")


def bot_markup(p: dict, chat_id: int, main_bot: str, group_row: list | None = None) -> dict:
    """Кнопки карточки у бота продавца. ЧИСТАЯ."""
    rows = [[{"text": "🛒 Заказать", "callback_data": f"{CALLBACK_PREFIX}buy:{p['id']}"}]] if p["on_sale"] else []
    rows += group_row or []
    if p["on_sale"]:
        # «Спросить у своих» (services/ask_friends): решение часто принимают вместе.
        rows.append([{"text": "👥 Спросить у своих",
                      "callback_data": f"{CALLBACK_PREFIX}ask:{p['id']}"}])
    rows.append([{"text": "📣 Поделиться", "url": share_url(p, chat_id)}])
    if main_bot and p["on_sale"]:
        rows.append([{"text": "💬 Живая карточка в чат",
                      "url": f"https://t.me/{main_bot}?start={SHARE_START}{p['id']}-{int(chat_id)}"}])
    return {"inline_keyboard": rows}


def live_buttons(p: dict, sharer: int) -> list[list[dict]]:
    """Кнопки живой карточки в чужом чате. ЧИСТАЯ."""
    if not p["on_sale"]:
        return [[{"text": "Что ещё есть", "url": f"https://t.me/{p['bot_username']}"}]]
    return [[{"text": "🛒 Заказать", "url": product_link(p["bot_username"], p["id"], sharer)}],
            [{"text": "🔄 Цена сейчас", "callback": f"{CARD_CALLBACK}{p['id']}-{int(sharer)}"}]]


async def product(pool, product_id: int, bot_id: Optional[int] = None) -> Optional[dict]:
    """Товар действующего бота-продавца. None — такого нет."""
    from services import sales_cart
    from services.bot_sales_persona import catalog_currency
    r = await pool.fetchrow(
        "SELECT pr.*, p.company_name AS seller, p.currency AS persona_currency, p.disclose_prices, "
        "p.can_take_orders, p.is_active AS shop_on, p.bot_id, b.username AS bot_username "
        "FROM bot_sales_products pr JOIN bot_sales_personas p ON p.id = pr.persona_id "
        "JOIN managed_bots b ON b.bot_id = p.bot_id AND b.is_active AND b.username IS NOT NULL "
        "WHERE pr.id=$1 AND ($2::bigint IS NULL OR p.bot_id=$2)", int(product_id), bot_id)
    if not r:
        return None
    p = dict(r)
    p["currency"] = catalog_currency({"currency": p.pop("persona_currency")})
    p["on_sale"] = bool(p["is_active"] and p["shop_on"] and p["can_take_orders"] and sales_cart.available(p))
    return p


async def on_start(pool, http, token: str, bot_id: int, chat_id: int, param: str) -> bool:
    """/start p-<товар>-<кто поделился>. False — ссылка не наша или товара нет."""
    from services import bot_api, sales_group
    from services.bot_sales_persona import get_persona_for_bot
    ref = parse_ref(param[len(START):])
    p = await product(pool, ref[0], int(bot_id)) if ref else None
    if not p:
        return False
    if ref[1] and ref[1] != int(chat_id):
        # Поделиться мог только тот, кто сам у этого бота: номер в ссылке легко поменять.
        from database import db
        if await pool.fetchval("SELECT 1 FROM bot_users WHERE bot_id=$1 AND user_id=$2", int(bot_id), ref[1]) \
                and await sales_group._first_time(pool, bot_id, chat_id):
            await db.record_referral(pool, int(bot_id), ref[1], int(chat_id), None)
    row = sales_group.product_row(await get_persona_for_bot(pool, int(bot_id)), p)
    text = card_text(p)
    d = await bot_api._call(http, token, "sendMessage", chat_id=int(chat_id), text=text, parse_mode="HTML",
                            reply_markup=bot_markup(p, chat_id, sales_group.main_bot_username(), row)) or {}
    mid = (d.get("result") or {}).get("message_id") if d.get("ok") else None
    if mid:
        await remember_bot_card(pool, int(bot_id), int(chat_id), int(mid), p, text)
    return True


async def remember_bot_card(pool, bot_id: int, chat_id: int, message_id: int, p: dict, text: str) -> None:
    """Запомнить карточку в личке, чтобы цена на ней обновлялась (план CRM, 4.1).
    Хранится последняя карточка товара в чате: старую больше не правим."""
    try:
        async with pool.acquire() as con:
            async with con.transaction():
                await con.execute("DELETE FROM sales_bot_cards WHERE bot_id=$1 AND chat_id=$2 AND product_id=$3",
                                  bot_id, chat_id, int(p["id"]))
                await con.execute(
                    "INSERT INTO sales_bot_cards(bot_id, chat_id, message_id, product_id, shown) "
                    "VALUES ($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING",
                    bot_id, chat_id, message_id, int(p["id"]), text)
    except Exception:
        # Ошибка БД может содержать данные карточки; не пишем её текст или traceback.
        log.warning("sales_showcase: карточка в личке не запомнена")


async def _on_ask(pool, http, token: str, bot_id: int, chat_id: int,
                  product_id: int) -> None:
    """«Спросить у своих»: собрать подборку и дать ссылку в чат друзей.

    Сам опрос бот отправит в чате друзей, куда его позовут ссылкой: в чужой чат
    без приглашения он не пишет (services/ask_friends).
    """
    from services import ask_friends, bot_api
    vote = await ask_friends.add_product(pool, chat_id, bot_id, int(product_id))
    picked = await products_of_vote(pool, bot_id, vote)
    names = "\n".join("• " + html.escape(str(p["name"])[:60]) for p in picked) or "— пусто"
    if len(picked) < ask_friends.MIN_OPTIONS:
        await bot_api.send_message(
            http, token, chat_id,
            f"👥 <b>Спросить у своих</b>\n\nВ подборке:\n{names}\n\n"
            "Отметьте ещё хотя бы один вариант — и я соберу опрос для чата друзей. "
            "Повторное нажатие снимает вариант.")
        return
    me = await pool.fetchval(
        "SELECT username FROM managed_bots WHERE bot_id=$1 AND is_active", int(bot_id)) or ""
    link = ask_friends.group_link(me, int(vote["id"])) if me else ""
    kb = {"inline_keyboard": [[{"text": "👥 Спросить в чате друзей", "url": link}]]} if link else None
    await bot_api.send_message(
        http, token, chat_id,
        f"👥 <b>Спросить у своих</b>\n\nВ подборке:\n{names}\n\n"
        "Нажмите кнопку и выберите чат друзей: там появится анонимный опрос. "
        "Итог придёт вам и продавцу — отвечать будут уже по выбранному.",
        reply_markup=kb)


async def products_of_vote(pool, bot_id: int, vote: dict) -> list[dict]:
    """Товары подборки, в порядке вариантов опроса."""
    out = []
    for pid in [int(i) for i in (vote.get("product_ids") or [])]:
        p = await product(pool, pid, int(bot_id))
        if p:
            out.append(p)
    return out


async def on_button(pool, http, token: str, bot_id: int, from_user: dict, data: str) -> None:
    """«Заказать»: товар — в заказ, дальше ведёт продавец."""
    from services import bot_api, sales_cart, sales_orders
    from services import bot_sales_persona as bsp
    action, _, arg = (data or "")[len(CALLBACK_PREFIX):].partition(":")
    ref, chat_id = parse_ref(arg), int(from_user["id"])
    if action == "ask" and ref:
        await _on_ask(pool, http, token, int(bot_id), chat_id, ref[0])
        return
    if action != "buy" or not ref:
        return
    p = await product(pool, ref[0], int(bot_id))
    persona = await bsp.get_persona_for_bot(pool, int(bot_id))
    if not p or not persona or not p["on_sale"]:
        await bot_api.send_message(http, token, chat_id, "Этот товар сейчас не продаётся. Напишите, что вас интересует.")
        return
    kinds = sales_cart.variants(p)
    dialog = await bsp.get_or_create_dialog(pool, int(bot_id), chat_id, int(persona["owner_id"]), persona["id"])
    if kinds:
        reply = f"Какой вариант «{p['name']}» взять? Напишите, например: «беру {p['name']} {kinds[0]['name']}».\n" + \
                "\n".join(f"• {v['name']}" + (
                    f" — {bsp.format_price(int(v.get('price_cents') or p['price_cents']), p['currency'])}"
                    if p.get("disclose_prices", True) else "") for v in kinds[:20])
    else:
        delivery = await bsp.list_delivery(pool, persona["id"], active_only=True)
        async with pool.acquire() as con:
            async with con.transaction():
                oid, miss = await sales_orders.start_draft(
                    con, persona, delivery, bot_id=int(bot_id), chat_id=chat_id,
                    line={"name": p["name"].strip(), "qty": max(1, int(p.get("min_qty") or 1)),
                          "price_cents": int(p["price_cents"]), "_keep": True},
                    username=from_user.get("username") or "", name=from_user.get("first_name") or "")
        reply = (f"«{p['name']}» в заказе №{oid}. "
                 + (sales_orders.ask_text(miss) if miss else "Напишите «оформляйте», и я его подтвержу."))
    await bot_api.send_message(http, token, chat_id, html.escape(reply))
    await bsp.append_turn(pool, dialog["id"], f"Хочу заказать «{p['name']}»", reply, stage="order")


# ── Живая карточка (главный бот) ─────────────────────────────────────────────

async def inline_article(pool, query: str) -> Optional[dict]:
    q = (query or "").strip()
    ref = parse_ref(q[len(INLINE_PREFIX):]) if q.startswith(INLINE_PREFIX) else None
    p = await product(pool, ref[0]) if ref else None
    if not p or not p["on_sale"]:
        return None
    return {"id": q[:64], "title": f"🛍 {p['name']}"[:100],
            "description": "Цена и остаток на карточке обновляются сами",
            "text": card_text(p), "buttons": live_buttons(p, ref[1])}


async def remember_card(pool, p: dict, sharer: int, inline_message_id: str) -> None:
    await pool.execute(
        "INSERT INTO sales_product_cards(inline_message_id, product_id, sharer_chat_id, shown) SELECT $1,$2,$3,$4 "
        "WHERE (SELECT COUNT(*) FROM sales_product_cards WHERE product_id=$2) < $5 "
        "ON CONFLICT (inline_message_id) DO UPDATE SET shown=EXCLUDED.shown",
        inline_message_id, p["id"], int(sharer), card_text(p), CARDS_PER_PRODUCT)


async def run_sweep(pool, http) -> int:
    """Поправить карточки, на которых цена, остаток или описание уже не те."""
    from services import bot_api, sales_desk, sales_group
    token, n = sales_desk._main_token(), 0
    if not token:
        return 0
    rows = await pool.fetch(
        "SELECT c.* FROM sales_product_cards c WHERE c.created_at > now() - INTERVAL '60 days' ORDER BY c.product_id")
    seen: dict[int, Optional[dict]] = {}
    for r in rows:
        if r["product_id"] not in seen:
            seen[r["product_id"]] = await product(pool, r["product_id"])
        p = seen[r["product_id"]]
        if not p or card_text(p) == r["shown"]:
            continue
        if n >= REFRESH_BATCH:
            break
        n += 1
        try:
            d = await bot_api._call(
                http, token, "editMessageText", inline_message_id=r["inline_message_id"], text=card_text(p),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": sales_group.telegram_rows(live_buttons(p, r["sharer_chat_id"]))}) or {}
        except Exception:
            log.warning("sales_showcase: карточка не обновлена")
            continue
        why = str(d.get("description") or "").lower()
        if d.get("ok") or "not modified" in why:
            await pool.execute("UPDATE sales_product_cards SET shown=$2 WHERE inline_message_id=$1",
                               r["inline_message_id"], card_text(p))
        elif "not found" in why or "invalid" in why:
            await pool.execute("DELETE FROM sales_product_cards WHERE inline_message_id=$1", r["inline_message_id"])
    return n + await _sweep_bot_cards(pool, http, seen, REFRESH_BATCH - n)


async def _sweep_bot_cards(pool, http, seen: dict, budget: int) -> int:
    """Карточки в личке бота-продавца: правит сам бот, своим токеном."""
    from services import bot_api, sales_group
    from services.agent_address import _bot_token
    from services.bot_sales_persona import get_persona_for_bot
    if budget <= 0:
        return 0
    rows = await pool.fetch(
        "SELECT * FROM sales_bot_cards WHERE created_at > now() - INTERVAL '60 days' ORDER BY bot_id, product_id")
    tokens: dict[int, Optional[str]] = {}
    rows_of: dict[tuple[int, int], list] = {}
    n = 0
    for r in rows:
        if r["product_id"] not in seen:
            seen[r["product_id"]] = await product(pool, r["product_id"])
        p = seen[r["product_id"]]
        if not p or int(p["bot_id"]) != int(r["bot_id"]) or card_text(p) == r["shown"]:
            continue
        if n >= budget:
            break
        if r["bot_id"] not in tokens:
            tokens[r["bot_id"]] = await _bot_token(pool, r["bot_id"])
        token = tokens[r["bot_id"]]
        if not token:
            continue
        key = (int(r["bot_id"]), int(p["id"]))
        if key not in rows_of:
            rows_of[key] = sales_group.product_row(await get_persona_for_bot(pool, int(r["bot_id"])), p)
        n += 1
        try:
            d = await bot_api._call(
                http, token, "editMessageText", chat_id=int(r["chat_id"]), message_id=int(r["message_id"]),
                text=card_text(p), parse_mode="HTML",
                reply_markup=bot_markup(p, int(r["chat_id"]), sales_group.main_bot_username(), rows_of[key])) or {}
        except Exception:
            log.warning("sales_showcase: карточка в личке не обновлена")
            continue
        why = str(d.get("description") or "").lower()
        where = (r["bot_id"], r["chat_id"], r["message_id"])
        if d.get("ok") or "not modified" in why:
            await pool.execute("UPDATE sales_bot_cards SET shown=$4 WHERE bot_id=$1 AND chat_id=$2 AND message_id=$3",
                               *where, card_text(p))
        elif "not found" in why or "can't be edited" in why or "blocked" in why or "chat not found" in why:
            await pool.execute("DELETE FROM sales_bot_cards WHERE bot_id=$1 AND chat_id=$2 AND message_id=$3", *where)
    return n

"""Магазин внутри Infragram: ссылка на канал → витрина, которая принимает заказы.

ЗАЧЕМ. До первой продажи продавцу нужно было завести бота в @BotFather, перенести
токен, создать менеджера и забить прайс. Теперь он присылает @канал, прайс текстом
или его фото, и через несколько секунд получает ссылку. Покупатель открывает её в
том же Infragram, выбирает товар, отправляет номер кнопкой, и заказ у продавца.
Своего бота, анкеты и регистрации нет ни у кого.

ДАЛЬШЕ САМО. Новые товары из канала попадают в магазин, «продано» их снимает,
цена меняется вслед за постом. Что владелец поправил или убрал сам, канал не
перебивает.

ЧЕЙ КАНАЛ. Назвать можно и чужой канал, поэтому витрина честно пишет, что канал
не подтверждён. Подтверждение ничего не требует: как только ссылка на магазин
появляется в самом канале, проверка видит её там. Выложить её мог только хозяин.

Товары, корзина, заказы, продавец-ИИ, уведомления и CRM — те же, что у бота
продавца (services/sales_points).
"""
from __future__ import annotations

import html
import json
import logging
import re
import secrets
from typing import NoReturn, Optional

from services import sales_catalog, sales_points

log = logging.getLogger(__name__)

START = "s-"              # /start главному боту — витрина
MAKE_START = "sell"       # /start главному боту — открыть свой магазин
INLINE_PREFIX = "shop-"   # «@бот shop-<token>» — пост с кнопкой для канала
PAGE = 8
SHOPS_PER_OWNER = 10
SYNC_HOURS = 3
SYNC_BATCH = 10

_TOKEN = re.compile(r"[0-9a-f]{10}")
_CHANNEL = re.compile(r"^(?:https?://)?(?:(?:www\.)?(?:t|telegram)\.me/(?:s/)?|@)([A-Za-z][A-Za-z0-9_]{3,31})(?:/\d*)?/?(?:\?\S*)?$")


class ShopError(ValueError):
    """Причина для владельца — уже по-русски."""


def channel_of(text: str) -> Optional[str]:
    """@канал или ссылка на него → имя. ЧИСТАЯ."""
    m = _CHANNEL.match((text or "").strip())
    return m.group(1) if m else None


def link(token: str) -> str:
    from services.sales_group import main_bot_username
    return f"https://t.me/{main_bot_username()}?start={START}{token}"


def _attrs(p: dict) -> dict:
    a = p.get("attributes") or {}
    if isinstance(a, str):
        try:
            a = json.loads(a or "{}")
        except ValueError:
            a = {}
    return a if isinstance(a, dict) else {}


def plan_sync(products: list[dict], goods: list[dict]) -> dict:
    """Что изменить в прайсе по свежим постам. ЧИСТАЯ. {add, price, hide, show}.

    Канал правит только своё: цену, пока она совпадает с прошлой из канала, и
    наличие товара, который он же и снял."""
    by_ref, by_name = {}, {}
    for p in products:
        ref = _attrs(p).get("post")
        by_name[(ref or "", p["name"].casefold())] = p
        if ref:
            by_ref.setdefault(ref, []).append(p)
    names = {p["name"].casefold(): p for p in products}
    out: dict = {"add": [], "price": [], "hide": [], "show": []}
    for g in goods:
        p = by_name.get((g["ref"], g["name"].casefold())) or names.get(g["name"].casefold())
        same_post = by_ref.get(g["ref"]) or []
        if p is None and g["ref"] and len(same_post) == 1 and sum(x["ref"] == g["ref"] for x in goods) == 1:
            p = same_post[0]            # пост тот же, название в нём поправили
        if p is None:
            if not g["sold"]:
                out["add"].append(g)
            continue
        a = _attrs(p)
        if g["sold"]:
            if p["is_active"] and a.get("post"):
                out["hide"].append((p, {**a, "sold": True}))
            continue
        if a.get("sold"):
            out["show"].append((p, {k: v for k, v in a.items() if k != "sold"}))
        src = a.get("src_price")
        if src is not None and int(src) != g["price_cents"] and int(p["price_cents"]) == int(src):
            out["price"].append((p, g["price_cents"], {**a, "src_price": g["price_cents"], "post": g["ref"]}))
    return out


async def _sync_products(pool, persona: dict, goods: list[dict]) -> dict:
    from services import bot_sales_persona as bsp
    pid, owner = int(persona["id"]), int(persona["owner_id"])
    todo = plan_sync(await bsp.list_products(pool, pid), goods)
    for g in reversed(todo["add"]):
        await bsp.add_product(pool, pid, owner, g["name"], description=g["description"], price_cents=g["price_cents"],
                              currency=bsp.catalog_currency(persona),
                              attributes={"post": g["ref"], "src_price": g["price_cents"]} if g["ref"] else {})
    for p, cents, a in todo["price"]:
        await bsp.update_product(pool, p["id"], owner, price_cents=cents, attributes=a)
    for p, a in todo["hide"]:
        await bsp.update_product(pool, p["id"], owner, is_active=False, attributes=a)
    for p, a in todo["show"]:
        await bsp.update_product(pool, p["id"], owner, is_active=True, attributes=a)
    return {k: len(v) for k, v in todo.items()}


# ── Открыть магазин ──────────────────────────────────────────────────────────

async def _open(pool, owner_id: int, *, title: str, about: str, channel: str, goods: list[dict]) -> dict:
    from services import bot_sales_persona as bsp
    alive = [g for g in goods if not g["sold"]]
    if not alive:
        raise ShopError("Не нашёл ни одного товара с ценой. Пришлите прайс текстом: каждая строка — название и цена, "
                        "например «Торт медовик 1500»")
    if int(await pool.fetchval("SELECT COUNT(*) FROM sales_shops s JOIN bot_sales_personas p ON p.id=s.persona_id "
                               "WHERE p.owner_id=$1", int(owner_id)) or 0) >= SHOPS_PER_OWNER:
        raise ShopError(f"Магазинов уже {SHOPS_PER_OWNER}. Удалите лишний в разделе «Менеджер продаж»")
    cur = sales_catalog.main_currency(goods)
    persona = await bsp.create_persona(pool, int(owner_id), title, company_name=title, company_about=about,
                                       **({"currency": cur} if cur else {}))
    await pool.execute(
        "INSERT INTO sales_shops(persona_id, token, title, channel, next_sync_at) "
        "VALUES($1,$2,$3,$4, now() + INTERVAL '20 minutes')", persona["id"], secrets.token_hex(5), title, channel)
    await _sync_products(pool, persona, alive)
    return await of_persona(pool, persona["id"])


async def _model_goods(owner_id: int, text: str) -> list[dict]:
    try:
        goods = await sales_catalog.ask_model(owner_id, text)
    except sales_catalog.CatalogModelError as err:
        raise ShopError(str(err)) from None
    if not goods:
        raise ShopError("Не нашёл ни одного товара с ценой. Пришлите прайс текстом: "
                        "название и цена на каждой строке.")
    return goods


async def from_channel(pool, owner_id: int, channel: str) -> dict:
    """@канал → магазин. Уже открытый по этому каналу магазин просто обновляется."""
    from services import sales_source
    try:
        ch = await sales_catalog.read_channel(channel)
    except sales_source.SourceError as e:
        raise ShopError(str(e)) from e
    goods = ch["goods"] or await _model_goods(owner_id, ch["text"])
    mine = await pool.fetchval(
        "SELECT s.persona_id FROM sales_shops s JOIN bot_sales_personas p ON p.id=s.persona_id "
        "WHERE p.owner_id=$1 AND lower(s.channel)=lower($2)", int(owner_id), channel)
    if mine:
        shop = await of_persona(pool, mine)
        await _apply(pool, shop, {**ch, "goods": goods})
        return await of_persona(pool, mine)
    shop = await _open(pool, owner_id, title=ch["title"] or channel, about=ch["about"], channel=channel, goods=goods)
    from services.bg_tasks import spawn
    spawn(_learn(pool, shop, ch["text"]), name="shop_learn")
    return shop


async def from_text(pool, owner_id: int, text: str, title: str) -> dict:
    """Прайс текстом → магазин."""
    goods = sales_catalog.from_text(text) or await _model_goods(owner_id, text)
    return await _open(pool, owner_id, title=title, about="", channel="", goods=goods)


def photo_import_open() -> bool:
    """Читает ли модель фото прайса: решение владельца (ai_gateway.DIALOG_AI_EXTERNAL,
    28.12 «Открыть и их»). Локальной модели со зрением нет, без решения фото не читаем."""
    from services import ai_gateway
    return ai_gateway.DIALOG_AI_EXTERNAL is True


def reject_photo_import() -> NoReturn:
    """Локальное распознавание фото не подтверждено отдельной возможностью."""
    raise ShopError("Распознавание фото недоступно: локальная модель зрения не подтверждена, "
                    "внешняя передача запрещена. Пришлите прайс текстом.")


_PHOTO_ASK = ("это прайс-лист. Перепиши все его строки дословно, каждую с новой строки: "
              "название — цена. Ничего не добавляй")


async def from_photo(pool, owner_id: int, data: bytes, title: str) -> dict:
    """Фото прайса → магазин. Модель со зрением переписывает строки, цены берутся
    правилами, а смешанный текст разбирает модель с проверкой цифр по самой записи."""
    if not photo_import_open():
        reject_photo_import()
    from services import ai_gateway
    r = await ai_gateway.describe_image(data, owner_id=int(owner_id), timeout=60.0, hint=_PHOTO_ASK)
    if r.privacy_blocked:
        reject_photo_import()
    if r.limited:
        raise ShopError("Лимит ИИ на сегодня исчерпан. Пришлите прайс текстом: название и цена на каждой строке")
    seen = (r.text or "").strip()
    if not seen:
        raise ShopError("Не получилось прочитать фото. Пришлите фото чётче, прайс текстом или ссылку на канал")
    goods = sales_catalog.from_text(seen) or await _model_goods(owner_id, seen)
    return await _open(pool, owner_id, title=title, about="", channel="", goods=goods)


async def add_goods(pool, shop: dict, text: str) -> dict:
    """Строки «название — цена» от владельца: новое добавить, цену поправить."""
    from services import bot_sales_persona as bsp
    from services import sales_setup
    persona = await bsp.get_persona(pool, shop["persona_id"])
    goods = [g for g in sales_catalog.from_text(text) if not g["sold"]]
    if not goods:
        raise ShopError("Не вижу названия и цены. Напишите, например: «Торт медовик 1500»")
    return await sales_setup.apply_price(
        pool, persona, int(persona["owner_id"]),
        "\n".join(f"{g['name']}\t{g['price_cents'] / 100:.2f}" for g in goods))


async def _learn(pool, shop: dict, text: str) -> None:
    """Условия и ответы из канала — продавцу-ИИ, без участия владельца."""
    from services import bot_sales_persona as bsp
    from services import sales_source
    try:
        got = await sales_source.learn(pool, shop["owner_id"], shop["persona_id"], text, rival=False)
        fresh = {k: v for k, v in got["fields"].items()
                 if k in ("product_knowledge", "order_rules", "pricing_policy") and not (shop["persona"].get(k) or "").strip()}
        if fresh:
            await bsp.update_persona(pool, shop["persona_id"], shop["owner_id"], **fresh)
    except Exception:
        log.info("sales_shop: условия из канала не разобраны shop=%s", shop["persona_id"], exc_info=True)


# ── Чтение ───────────────────────────────────────────────────────────────────

async def _shop(pool, row) -> Optional[dict]:
    from services import bot_sales_persona as bsp
    if not row:
        return None
    persona = await bsp.get_persona(pool, row["persona_id"])
    return {**dict(row), "persona": persona, "owner_id": int(persona["owner_id"]),
            "bot_id": sales_points.shop_key(row["persona_id"])}


async def by_token(pool, token: str) -> Optional[dict]:
    if not _TOKEN.fullmatch(token or ""):
        return None
    return await _shop(pool, await pool.fetchrow("SELECT * FROM sales_shops WHERE token=$1", token))


async def of_persona(pool, persona_id: int) -> Optional[dict]:
    return await _shop(pool, await pool.fetchrow("SELECT * FROM sales_shops WHERE persona_id=$1", int(persona_id)))


async def of_owner(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        "SELECT s.*, (SELECT COUNT(*) FROM bot_sales_products pr WHERE pr.persona_id=s.persona_id AND pr.is_active) AS goods, "
        "(SELECT COUNT(*) FROM bot_sales_orders o WHERE o.persona_id=s.persona_id AND o.status NOT IN ('new','cancelled')) AS orders "
        "FROM sales_shops s JOIN bot_sales_personas p ON p.id=s.persona_id WHERE p.owner_id=$1 ORDER BY s.created_at",
        int(owner_id))
    return [dict(r) for r in rows]


async def goods(pool, shop: dict) -> list[dict]:
    """Что продаётся сейчас, новое первым."""
    from services import bot_sales_persona as bsp
    from services import sales_cart
    cur = bsp.catalog_currency(shop["persona"])
    return [{**p, "currency": cur} for p in reversed(await bsp.list_products(pool, shop["persona_id"], active_only=True))
            if sales_cart.available(p)]


async def item(pool, shop: dict, product_id: int) -> Optional[dict]:
    p = next((x for x in await goods(pool, shop) if int(x["id"]) == int(product_id)), None)
    if not p:
        return None
    return {**p, "seller": shop["title"], "on_sale": bool(shop["persona"]["is_active"]),
            "disclose_prices": shop["persona"].get("disclose_prices", True), "post": _attrs(p).get("post") or "",
            "photo": _photo(p)}


def _photo(p: dict) -> str:
    """Фото, которое владелец поставил товару сам (ссылка или файл), или ''."""
    from services import sales_photos
    try:
        return sales_photos.buyer_url(p, sales_photos.server_base())
    except Exception:  # noqa: BLE001 — без фото карточка всё равно открывается
        log.debug("sales_shop: фото товара не собрано", exc_info=True)
        return ""


# ── Витрина покупателя ───────────────────────────────────────────────────────

def _btn_price(p: dict, show: bool) -> str:
    from services.bot_sales_persona import format_price
    return f" · {format_price(int(p['price_cents']), p['currency'])}" if show and int(p["price_cents"] or 0) > 0 else ""


def front(shop: dict, items: list[dict], page: int = 0) -> tuple[str, list[list[dict]]]:
    """Витрина: (текст, кнопки). ЧИСТАЯ."""
    tok, show = shop["token"], shop["persona"].get("disclose_prices", True)
    pages = max(1, -(-len(items) // PAGE))
    page = min(max(0, page), pages - 1)
    about = (shop["persona"].get("company_about") or "").strip()
    text = f"🛍 <b>{html.escape(shop['title'])}</b>" + (f"\n{html.escape(about[:300])}" if about else "")
    if shop["channel"]:
        text += (f"\n\n📢 @{shop['channel']}" if shop["channel_ok"] else
                 f"\n\n⚠️ Товары взяты из @{shop['channel']}. Хозяин канала этот магазин пока не подтвердил: "
                 "не переводите предоплату, пока не убедитесь, что это он.")
    text += ("\n\nВыберите товар или просто напишите, что ищете: отвечу сразу." if items
             else "\n\nСейчас в продаже ничего нет. Напишите, что ищете, и я передам продавцу.")
    rows = [[{"text": f"{p['name'][:40]}{_btn_price(p, show)}", "callback": f"sh:p:{tok}:{p['id']}"}]
            for p in items[page * PAGE:(page + 1) * PAGE]]
    if pages > 1:
        rows.append([{"text": "‹", "callback": f"sh:f:{tok}:{(page - 1) % pages}"},
                     {"text": f"{page + 1} из {pages}", "callback": f"sh:f:{tok}:{page}"},
                     {"text": "›", "callback": f"sh:f:{tok}:{(page + 1) % pages}"}])
    rows.append([{"text": "🧾 Мои заказы", "callback": f"sh:o:{tok}"},
                 {"text": "👤 Позвать продавца", "callback": f"sh:h:{tok}"}])
    rows.append([{"text": "🏪 Открыть такой же магазин", "callback": "sh:new"}])
    return text, rows


def product_view(shop: dict, p: dict) -> tuple[str, list[list[dict]]]:
    """Карточка товара: (текст, кнопки). ЧИСТАЯ."""
    from services import sales_cart
    from services.sales_showcase import card_text
    tok, kinds = shop["token"], sales_cart.variants(p)
    if kinds:
        rows = [[{"text": f"🛒 {v['name']}"[:40] + _btn_price({**p, "price_cents": v.get("price_cents") or p["price_cents"]},
                                                              p["disclose_prices"]),
                  "callback": f"sh:b:{tok}:{p['id']}:{i}"}] for i, v in enumerate(kinds[:20])]
    else:
        rows = [[{"text": "🛒 Заказать", "callback": f"sh:b:{tok}:{p['id']}"}]]
    return card_text(p), rows + [[{"text": "← Витрина", "callback": f"sh:f:{tok}:0"}]]


async def seen(pool, shop: dict) -> None:
    await pool.execute("UPDATE sales_shops SET opens=opens+1 WHERE persona_id=$1", shop["persona_id"])


def _variant(p: dict, index: Optional[int]) -> dict:
    from services import sales_cart
    kinds = sales_cart.variants(p)
    if not kinds or index is None or not 0 <= index < len(kinds):
        return {"name": p["name"].strip(), "price_cents": int(p["price_cents"])}
    v = kinds[index]
    return {"name": f"{p['name'].strip()} ({v['name']})", "product": p["name"], "price_cents": int(v.get("price_cents") or p["price_cents"])}


async def _finish(pool, shop: dict, user: dict, *, text: str = "") -> dict:
    """Заказ собран — подтвердить, не собран — спросить недостающее. Без ИИ."""
    from services import bot_sales_persona as bsp
    from services import sales_orders
    delivery = await bsp.list_delivery(pool, shop["persona_id"], active_only=True)
    fin = await sales_orders.finalize(
        pool, shop["persona"], owner_id=shop["owner_id"], bot_id=shop["bot_id"], chat_id=user["id"], delivery=delivery,
        tg_name=user.get("first_name") or "", model_actions={}, reply="", text=text,
        products=await bsp.list_products(pool, shop["persona_id"], active_only=True))
    pay = (shop["persona"].get("payment_details") or "").strip()
    note = fin.get("note") or ""
    if fin.get("confirmed") and pay and not shop["persona"].get("payment_via_operator"):
        note += f"\n\nОплата: {pay}"
    return {"reply": note, "order_id": fin.get("order_id"), "order_confirmed": bool(fin.get("confirmed")),
            "order_changed": bool(fin.get("changed")), "order_summary": fin.get("summary") or "", "handoff": False}


async def buy(pool, shop: dict, user: dict, product_id: int, variant: Optional[int] = None) -> Optional[dict]:
    """Кнопка «Заказать». None — товара уже нет. ask_phone — показать кнопку с номером."""
    from services import bot_sales_persona as bsp
    from services import sales_orders
    p = await item(pool, shop, product_id)
    if not p or not p["on_sale"] or not shop["persona"].get("can_take_orders", True):
        return None
    dialog = await bsp.get_or_create_dialog(pool, shop["bot_id"], user["id"], shop["owner_id"], shop["persona_id"])
    delivery = await bsp.list_delivery(pool, shop["persona_id"], active_only=True)
    line = _variant(p, variant)
    # Постоянный покупатель: номер и адрес уже известны этому магазину.
    known = await pool.fetchval(
        "SELECT contact FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 AND status <> 'new' "
        "AND contact ? 'phone' ORDER BY created_at DESC LIMIT 1", shop["bot_id"], user["id"])
    known = json.loads(known) if isinstance(known, str) else (known or {})
    async with pool.acquire() as con:
        async with con.transaction():
            oid, miss = await sales_orders.start_draft(
                con, shop["persona"], delivery, bot_id=shop["bot_id"], chat_id=user["id"],
                line={**line, "qty": max(1, int(p.get("min_qty") or 1)), "_keep": True},
                username=user.get("username") or "", name=user.get("first_name") or "")
            have: dict = {}
            if known or not miss:
                row = await con.fetchrow("SELECT contact FROM bot_sales_orders WHERE id=$1", oid)
                have = sales_orders._contact(row)
                have.pop(sales_orders.AWAIT_KEY, None)
                have = {**{k: v for k, v in known.items() if k in ("phone", "name", "address")}, **have}
                miss = sales_orders.missing(sales_orders.required_fields(shop["persona"], delivery), have,
                                            user.get("first_name") or "")
                if miss:
                    have[sales_orders.AWAIT_KEY] = miss[0]
                await bsp.update_order(con, oid, shop["owner_id"], contact=have)
    if miss:
        res = {"order_id": oid, "order_confirmed": False, "handoff": False,
               "reply": f"«{line['name']}» в заказе №{oid}.\n\n" + sales_orders.ask_text(miss),
               "ask_phone": sales_orders.field_key(miss[0]) == "phone"}
    else:
        # Всё известно: одно подтверждение вместо случайного заказа в один тап.
        cart = await sales_orders.cart_context(pool, shop["persona"], shop["bot_id"], user["id"], shop["owner_id"])
        total = (f" Сумма: {bsp.format_price(cart['amounts'][1], p['currency'])}."
                 if p["disclose_prices"] and len(cart["amounts"]) > 1 else "")
        res = {"order_id": oid, "order_confirmed": False, "handoff": False, "ask_confirm": True,
               "reply": f"«{line['name']}» в заказе №{oid}.{total} Телефон: {have['phone']}.\n\nОформить?"}
    await bsp.append_turn(pool, dialog["id"], f"Хочу заказать «{line['name']}»", res["reply"], stage="order")
    return res


async def confirm(pool, shop: dict, user: dict) -> dict:
    """«Оформить» под собранным заказом."""
    return await _finish(pool, shop, user)


async def repeat(pool, shop: dict, user: dict) -> dict:
    """Прошлый заказ по сегодняшним ценам одной кнопкой."""
    from services import bot_sales_persona as bsp
    from services import crm_reorder, sales_orders
    last = await crm_reorder.last_order(pool, shop["owner_id"], shop["bot_id"], user["id"])
    if last is None:
        return {"reply": "У вас уже есть открытый заказ. Чтобы изменить его, просто напишите, что добавить или убрать.",
                "handoff": False, "order_id": None}
    items, gone = crm_reorder.rebuild(last, await goods(pool, shop))
    if not items:
        return {"reply": "Товаров из прошлого заказа сейчас нет в продаже.", "handoff": False, "order_id": None}
    row = await pool.fetchrow(
        "SELECT contact FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 AND status NOT IN ('new','cancelled') "
        "ORDER BY created_at DESC LIMIT 1", shop["bot_id"], user["id"])
    contact = sales_orders._contact(row)
    order = await bsp.open_order_for_dialog(
        pool, shop["owner_id"], shop["bot_id"], shop["persona_id"], user["id"],
        customer_username=user.get("username") or "", customer_name=user.get("first_name") or "")
    total = sum(i["qty"] * i["price_cents"] for i in items)
    await bsp.update_order(pool, order["id"], shop["owner_id"], items=items, total_cents=total,
                           contact={k: v for k, v in contact.items() if k in ("phone", "name", "address")})
    lines = "\n".join(f"• {i['name']} ×{i['qty']}" for i in items)
    return {"reply": f"Повторяю:\n{lines}\n" + (f"Сейчас нет: {', '.join(gone)}\n" if gone else "")
            + f"\nСумма: {bsp.format_price(total, bsp.catalog_currency(shop['persona']))}. Оформить?",
            "handoff": False, "order_id": order["id"], "ask_confirm": True}


async def of_product(pool, product_id: int) -> Optional[dict]:
    return await _shop(pool, await pool.fetchrow(
        "SELECT s.* FROM sales_shops s JOIN bot_sales_products pr ON pr.persona_id=s.persona_id WHERE pr.id=$1",
        int(product_id)))


async def say(pool, shop: dict, user: dict, text: str) -> Optional[dict]:
    """Реплика покупателя. Ответ на вопрос о заказе ведут правила, остальное — продавец-ИИ."""
    from services import bot_sales_persona as bsp
    from services import sales_contact, sales_orders
    row = await sales_orders._open_new(pool, shop["bot_id"], user["id"], shop["owner_id"])
    contact = sales_orders._contact(row) if row and row["status"] == "new" else {}
    dialog = await bsp.get_or_create_dialog(pool, shop["bot_id"], user["id"], shop["owner_id"], shop["persona_id"])
    if contact and "?" not in text and not dialog.get("handed_off"):
        phone, _bad = sales_contact.find_phone(text)
        # Кроме номера в реплике что-то есть («телефон и ещё два торта») — это продавцу.
        only_phone = phone and len(re.findall(r"[^\W\d_]", text)) <= 14
        took = False
        if only_phone and not contact.get("phone"):
            contact["phone"], took = phone, True
        elif not phone:
            took = sales_orders.take_answer(contact, text)
        if took:
            await bsp.update_order(pool, row["id"], shop["owner_id"], contact=contact)
            res = await _finish(pool, shop, user)
            if not res["reply"]:
                delivery = await bsp.list_delivery(pool, shop["persona_id"], active_only=True)
                miss = sales_orders.missing(sales_orders.required_fields(shop["persona"], delivery), contact,
                                            user.get("first_name") or "")
                res["reply"] = sales_orders.ask_text(miss) if miss else "Записал."
                res["ask_phone"] = bool(miss) and sales_orders.field_key(miss[0]) == "phone"
            await bsp.append_turn(pool, dialog["id"], text, res["reply"], stage="order")
            return res
    return await bsp.handle_incoming(pool, shop["bot_id"], shop["owner_id"], user["id"], text,
                                     username=user.get("username") or "", name=user.get("first_name") or "",
                                     persona=shop["persona"])


async def after(pool, http, shop: dict, user: dict, text: str, res: dict) -> None:
    """Продавцу — заказ или просьба позвать человека, заказ — в сделки."""
    from services import sales_desk
    await sales_desk.after_persona_turn(pool, http, res, owner_id=shop["owner_id"], bot_id=shop["bot_id"],
                                        chat_id=user["id"], from_user=user, text=text,
                                        bot_row={"first_name": shop["title"]})


async def call_human(pool, http, shop: dict, user: dict) -> str:
    from services import bot_sales_persona as bsp
    dialog = await bsp.get_or_create_dialog(pool, shop["bot_id"], user["id"], shop["owner_id"], shop["persona_id"])
    reply = shop["persona"].get("handoff_message") or "Секунду, подключаю специалиста 🙌"
    if not dialog.get("handed_off"):
        await bsp.append_turn(pool, dialog["id"], "Позовите продавца", reply, stage="handoff", handed_off=True)
        await after(pool, http, shop, user, "Позовите продавца", {"handoff": True, "handoff_by": "words"})
    return reply


async def orders_text(pool, shop: dict, user_id: int) -> tuple[str, bool]:
    """(заказы покупателя здесь, есть ли что повторить)."""
    from services import sales_orders
    from services.bot_sales_persona import format_price
    rows = await pool.fetch("SELECT * FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 "
                            "ORDER BY created_at DESC LIMIT 5", shop["bot_id"], int(user_id))
    if not rows:
        return "Здесь вы ещё ничего не заказывали.", False
    out = []
    for r in rows:
        what = ", ".join(f"{i.get('name')} ×{i.get('qty') or 1}" for i in sales_orders._items(r)) or "состав уточняется"
        out.append(f"<b>№{r['id']}</b> · {sales_orders.STATUS_LABEL.get(r['status'], r['status'])}\n{html.escape(what)}"
                   + (f" — {html.escape(format_price(int(r['total_cents']), r['currency']))}" if r["total_cents"] else ""))
    return "🧾 <b>Ваши заказы</b>\n\n" + "\n\n".join(out), any(r["status"] in ("done", "shipping", "confirmed") for r in rows)


async def note_target(pool, person_id: int, message_id: int) -> Optional[dict]:
    """На чьё сообщение отвечает продавец: {bot_id, customer_chat_id, owner_id}."""
    r = await pool.fetchrow(
        f"SELECT n.bot_id, n.customer_chat_id, mb.added_by AS owner_id FROM sales_shop_notes n "
        f"JOIN {sales_points.SQL} mb ON mb.bot_id=n.bot_id WHERE n.person_id=$1 AND n.message_id=$2",
        int(person_id), int(message_id))
    return dict(r) if r else None


# ── Продавцу ─────────────────────────────────────────────────────────────────

def ready_text(shop: dict, items: list[dict]) -> str:
    """«Магазин открыт» с тем, что бот понял. ЧИСТАЯ."""
    show = [f"• {html.escape(p['name'][:60])}{html.escape(_btn_price(p, True))}" for p in items[:6]]
    more = f"\n…и ещё {len(items) - 6}" if len(items) > 6 else ""
    tail = ("\n\nВыложите ссылку в канал: покупатели смогут заказывать, а новые посты с ценой сами станут товарами."
            if shop["channel"] else "\n\nОтправьте ссылку своим покупателям.")
    return (f"✅ <b>Магазин «{html.escape(shop['title'])}» открыт</b>\nТоваров: {len(items)}\n\n" + "\n".join(show) + more
            + f"\n\n🔗 {link(shop['token'])}" + tail + " Заказы и вопросы, на которые бот не ответил, придут сюда.")


def owner_buttons(shop: dict) -> list[list[dict]]:
    tok = shop["token"]
    return [[{"text": "📢 Выложить в канал или чат", "share": f"{INLINE_PREFIX}{tok}"}],
            [{"text": "💸 Кто спрашивал и не получил ответа", "callback": "fm:o"}],
            [{"text": "👀 Посмотреть как покупатель", "callback": f"sh:f:{tok}:0"}],
            [{"text": "🎭 Проверить трудным покупателем", "callback": f"sh:t:{tok}"}],
            [{"text": "✏️ Поправить цены, добавить товар", "callback": f"sh:e:{tok}"}],
            [{"text": "🗑 Убрать лишнее", "callback": f"sh:l:{tok}:0"}]]


async def inline_article(pool, query: str) -> Optional[dict]:
    """Пост с кнопкой «Открыть магазин» для канала или чата."""
    q = (query or "").strip()
    shop = await by_token(pool, q[len(INLINE_PREFIX):]) if q.startswith(INLINE_PREFIX) else None
    if not shop or not shop["persona"]["is_active"]:
        return None
    items, url = await goods(pool, shop), link(shop["token"])
    show = shop["persona"].get("disclose_prices", True)
    lines = "\n".join(f"• {html.escape(p['name'][:60])}{html.escape(_btn_price(p, show))}" for p in items[:5])
    return {"id": q[:64], "title": f"🛍 {shop['title']}"[:100], "description": "Пост с кнопкой: заказ прямо в Telegram",
            "text": f"🛍 <b>{html.escape(shop['title'])}</b>\n\n{lines}\n\nЗаказать прямо в Telegram: {url}",
            "buttons": [[{"text": "🛒 Открыть магазин", "url": url}]]}


async def toggle(pool, shop: dict, product_id: int) -> None:
    await pool.execute("UPDATE bot_sales_products SET is_active = NOT is_active, attributes = attributes - 'sold', "
                       "updated_at=now() WHERE id=$1 AND persona_id=$2", int(product_id), shop["persona_id"])


# ── Канал ведёт магазин ──────────────────────────────────────────────────────

async def _apply(pool, shop: dict, ch: dict) -> dict:
    done = await _sync_products(pool, shop["persona"], ch["goods"])
    if not shop["channel_ok"] and f"{START}{shop['token']}" in ch["raw"]:
        await pool.execute("UPDATE sales_shops SET channel_ok=TRUE WHERE persona_id=$1", shop["persona_id"])
        done["verified"] = True
    return done


async def recheck(pool, shop: dict) -> dict:
    """Прочитать канал магазина ПРЯМО СЕЙЧАС и применить, что в нём есть.

    Подтверждение канала и подхват новых товаров случались только в обходе раз
    в SYNC_HOURS часов: владелец ставил ссылку в канал и ждал часами, а витрина
    всё это время писала покупателю «канал не подтверждён». Отдельного правила
    здесь нет — тот же `_apply`, что и в обходе; разница только в том, что
    время выбирает владелец.

    `sales_source.SourceError` не глотается: причину («канал закрыт», «нет
    такого канала») обязан увидеть владелец.
    """
    if not (shop.get("channel") or "").strip():
        from services import sales_source
        raise sales_source.SourceError("У магазина не указан канал")
    done = await _apply(pool, shop, await sales_catalog.read_channel(shop["channel"], pages=1))
    fresh = await of_persona(pool, shop["persona_id"])
    done["channel_ok"] = bool(fresh and fresh["channel_ok"])
    return done


async def run_sweep(pool, http) -> int:
    """Свежие посты — в магазины. Очередь берётся заранее: сбой не повторяется кругом."""
    from services import bot_api, sales_desk
    rows = await pool.fetch(
        "UPDATE sales_shops SET next_sync_at = now() + make_interval(hours => $1) WHERE persona_id IN ("
        "SELECT s.persona_id FROM sales_shops s JOIN bot_sales_personas p ON p.id=s.persona_id AND p.is_active "
        "WHERE s.channel <> '' AND s.next_sync_at <= now() ORDER BY s.next_sync_at LIMIT $2 FOR UPDATE OF s SKIP LOCKED) "
        "RETURNING persona_id", SYNC_HOURS, SYNC_BATCH)
    n = 0
    for r in rows:
        try:
            shop = await of_persona(pool, r["persona_id"])
            done = await _apply(pool, shop, await sales_catalog.read_channel(shop["channel"], pages=1))
            n += 1
            token = sales_desk._main_token()
            if done.get("verified") and token:
                await bot_api.send_message(http, token, shop["owner_id"], (
                    f"✅ Канал @{shop['channel']} подтверждён: ссылка на магазин найдена в нём. "
                    "Предупреждение с витрины снято."))
        except Exception:
            log.warning("sales_shop: канал не прочитан shop=%s", r["persona_id"], exc_info=True)
    from services import sales_forgotten
    await sales_forgotten.cleanup(pool)
    await pool.execute("DELETE FROM sales_shop_notes WHERE created_at < now() - INTERVAL '30 days'")
    return n

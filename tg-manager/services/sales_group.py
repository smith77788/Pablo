"""«Вместе дешевле»: цена падает для всех, пока клиент зовёт друзей.

ЗАЧЕМ. Скидка, которую продавец даёт одному, приводит одного. Здесь скидку
зарабатывает сам клиент: открывает компанию на товар, отправляет её в любой
чат, и с каждым, кто присоединился, цена снижается у всех сразу. Карточка в
чужом чате живая: цена на ней падает на глазах у тех, кто ещё не вошёл. Когда
компания собралась, каждый её участник получает свой заказ и кнопку «Собрать
свою компанию» — и следующая компания начинается с него.

ПРАВИЛА.
* Включает владелец (bot_sales_personas.group_buy_enabled). Дешевле потолка,
  который он задал (group_buy_percent, иначе «Макс. скидка без оператора»),
  товар не станет, сколько бы людей ни пришло.
* Один аккаунт Telegram — один участник. Присоединяются только кнопкой у бота
  продавца: открыть ссылку мало, и писать боту первым всё равно должен человек.
* Цена, потолок, размер и срок записаны в группу при создании: правка прайса
  или выключение механики не отнимает обещанного у тех, кто уже собрался.
* Собралась вся компания или вышел срок — группа закрывается. Двое и больше —
  каждому черновик заказа по общей цене, дальше его ведёт обычный продавец.
  Один — скидки нет, и об этом сказано прямо.
* В чужих чатах видно только число участников: ни имён, ни аккаунтов.
"""
from __future__ import annotations

import html
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

log = logging.getLogger(__name__)

CALLBACK_PREFIX = "gb:"        # кнопки у бота продавца
CARD_CALLBACK = "gbc:"         # «Обновить» на живой карточке (главный бот)
JOIN_START = "g-"              # /start боту продавца: приглашение в компанию
NEW_START = "gn-"              # /start боту продавца: собрать компанию на товар
SHARE_START = "gs-"            # /start главному боту: отправить живую карточку
INLINE_PREFIX = "g-"           # запрос «@бот g-…» — сама живая карточка

SIZE_MIN, SIZE_MAX = 2, 50
HOURS_MAX = 168
PERCENT_MAX = 90
OPEN_PER_PERSON = 3
CARDS_MAX = 20
NOTIFY_UP_TO = 10              # дальше о каждом новом участнике не пишем
REMIND_BEFORE_H = 3
LINE_SUFFIX = " (цена компании)"


# ── Цена: ЧИСТЫЕ функции ─────────────────────────────────────────────────────

def _int(v, default: int = 0) -> int:
    try:
        return int(v if v is not None else default)
    except (TypeError, ValueError):
        return default


def terms(persona: dict) -> dict:
    """{percent, size, hours} из настроек, в разумных границах. ЧИСТАЯ."""
    pct = _int(persona.get("group_buy_percent")) or _int(persona.get("discount_max_percent"))
    return {"percent": max(0, min(PERCENT_MAX, pct)),
            "size": max(SIZE_MIN, min(SIZE_MAX, _int(persona.get("group_buy_size"), 5) or 5)),
            "hours": max(1, min(HOURS_MAX, _int(persona.get("group_buy_hours"), 24) or 24))}


def price_at(price_cents: int, percent: int, size: int, n: int) -> int:
    """Цена, когда в компании n человек. Один — прайс, вся компания — потолок скидки.

    Копейки округляются вверх: дешевле потолка владельца цена не бывает. ЧИСТАЯ."""
    n = max(1, min(int(size), int(n)))
    p = int(price_cents) - int(price_cents) * int(percent) * (n - 1) // ((int(size) - 1) * 100)
    if price_cents >= 10000:
        p = -(-p // 100) * 100
    return min(p, int(price_cents))


def eligible(product: Optional[dict]) -> bool:
    """На товар можно собрать компанию. ЧИСТАЯ.

    С вариантами и с минимальным количеством — нет: цена на карточке должна
    быть ценой того, что человек получит."""
    from services import sales_cart
    if not product or not product.get("is_active", True) or _int(product.get("price_cents")) <= 0:
        return False
    if sales_cart.variants(product) or _int(product.get("min_qty"), 1) > 1:
        return False
    left = product.get("stock_qty")
    return sales_cart.available(product) and (left is None or _int(left) >= 2)


def enabled(persona: Optional[dict]) -> bool:
    return bool(persona and persona.get("is_active") and persona.get("group_buy_enabled")
                and persona.get("can_take_orders", True) and terms(persona)["percent"] > 0)


def people(n: int) -> str:
    """«1 человек», «3 человека», «5 человек». ЧИСТАЯ."""
    few = 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14
    return f"{n} {'человека' if few else 'человек'}"


def _money(cents: int, currency: str) -> str:
    from services.bot_sales_persona import format_price
    return format_price(int(cents), currency or "USD")


def group_price(g: dict, n: Optional[int] = None) -> int:
    return price_at(g["price_cents"], g["max_percent"], g["size"], g["members"] if n is None else n)


def bar(n: int, size: int) -> str:
    """Полоса «сколько собралось», не длиннее десяти делений. ЧИСТАЯ."""
    cells = min(int(size), 10)
    full = min(cells, max(1, int(n) * cells // int(size)))
    return "▰" * full + "▱" * (cells - full)


def until(closes_at: datetime, tz_offset: int) -> str:
    """«25.12 14:00 (UTC+3)»: карточку читают в разных поясах. ЧИСТАЯ."""
    off = max(-12, min(14, _int(tz_offset)))
    local = closes_at.astimezone(timezone(timedelta(hours=off)))
    return local.strftime("%d.%m %H:%M") + (f" (UTC{off:+d})" if off else " (UTC)")


def card_text(g: dict) -> str:
    """Карточка компании (HTML): и у бота, и в чужом чате. ЧИСТАЯ."""
    n, cur, full = int(g["members"]), g["currency"], _money(g["price_cents"], g["currency"])
    shop = f" · {html.escape(g['seller'])}" if g.get("seller") else ""
    head = f"👥 <b>Вместе дешевле</b>{shop}\n<b>{html.escape(g['product_name'])}</b>\n\n"
    if g["status"] == "won":
        return (f"{head}✅ Компания собралась: {people(n)}.\nЦена для каждого — "
                f"<b>{html.escape(_money(group_price(g), cur))}</b> вместо {html.escape(full)}.")
    if g["status"] == "expired":
        return f"{head}⏳ Время вышло, компания не собралась. Можно собрать новую."
    price = _money(group_price(g), cur)
    line = (f"💸 Сейчас <b>{html.escape(price)}</b> вместо {html.escape(full)}" if n > 1
            else f"💸 Сейчас <b>{html.escape(full)}</b>")
    nxt = _money(group_price(g, n + 1), cur)
    low = _money(group_price(g, g["size"]), cur)
    out = (f"{head}{line}\n{bar(n, g['size'])} {n} из {g['size']}\n\n"
           f"Ещё один человек — и для всех будет <b>{html.escape(nxt)}</b>.")
    if n + 1 < g["size"]:
        out += f"\nСоберёмся все — <b>{html.escape(low)}</b>."
    return out + f"\n⏳ До {until(g['closes_at'], g.get('tz_offset') or 0)}"


def invite_link(g: dict, member_id: int = 0) -> str:
    """Личная ссылка участника: видно, кто кого привёл. ЧИСТАЯ."""
    return f"https://t.me/{g['bot_username']}?start={JOIN_START}{g['token']}-{int(member_id)}"


def new_link(bot_username: str, product_id: int) -> str:
    return f"https://t.me/{bot_username}?start={NEW_START}{int(product_id)}"


def share_url(g: dict, member_id: int) -> str:
    """Системное «Отправить в чат»: работает у любого бота без настройки. ЧИСТАЯ."""
    low = _money(group_price(g, g["size"]), g["currency"])
    text = (f"Беру «{g['product_name']}». Чем больше нас, тем дешевле каждому: "
            f"соберёмся {people(g['size'])} — будет {low}. Присоединяйся!")
    return f"https://t.me/share/url?url={quote(invite_link(g, member_id), safe='')}&text={quote(text, safe='')}"


def parse_ref(raw: str) -> Optional[tuple[str, int]]:
    """«<токен>-<участник>» → (токен, участник). ЧИСТАЯ."""
    token, _, member = (raw or "").partition("-")
    if len(token) != 12 or not all(c in "0123456789abcdef" for c in token):
        return None
    return token, int(member) if member.isdigit() and len(member) < 19 else 0


def member_markup(g: dict, member: dict, main_bot: str = "") -> dict:
    """Кнопки участника. ЧИСТАЯ."""
    if g["status"] != "open":
        return again_markup(g)
    rows = [[{"text": "📣 Позвать друзей", "url": share_url(g, member["id"])}]]
    if main_bot:
        rows.append([{"text": "💬 Живая карточка в чат",
                      "url": f"https://t.me/{main_bot}?start={SHARE_START}{g['token']}-{member['id']}"}])
    if int(member["chat_id"]) == int(g["creator_chat_id"]) and int(g["members"]) >= 2:
        rows.append([{"text": f"🛒 Не ждать, взять за {_money(group_price(g), g['currency'])}",
                      "callback_data": f"{CALLBACK_PREFIX}now:{g['token']}"}])
    return {"inline_keyboard": rows}


def again_markup(g: dict) -> dict:
    return {"inline_keyboard": [[{"text": "👥 Собрать свою компанию",
                                  "callback_data": f"{CALLBACK_PREFIX}new:{g['product_id']}"}]]}


def join_markup(g: dict, ref: int) -> dict:
    return {"inline_keyboard": [[{"text": "🙋 Беру вместе со всеми",
                                  "callback_data": f"{CALLBACK_PREFIX}join:{g['token']}-{int(ref)}"}]]}


def live_buttons(g: dict, ref: int = 0) -> list[list[dict]]:
    """Кнопки живой карточки в чужом чате. ЧИСТАЯ."""
    if g["status"] != "open":
        return [[{"text": "👥 Собрать свою компанию", "url": new_link(g["bot_username"], g["product_id"])}]]
    return [[{"text": "🙋 Присоединиться", "url": invite_link(g, ref)}],
            [{"text": "🔄 Обновить цену", "callback": f"{CARD_CALLBACK}{g['token']}-{int(ref)}"}]]


def order_line(g: dict, price_cents: int) -> dict:
    """Строка заказа по цене компании: промокод поверх неё не действует. ЧИСТАЯ."""
    return {"name": g["product_name"] + LINE_SUFFIX, "product": g["product_name"], "qty": 1,
            "price_cents": int(price_cents), "group": int(g["id"])}


# ── База ─────────────────────────────────────────────────────────────────────

_GROUP_SQL = """
SELECT g.*, p.currency AS persona_currency, p.tz_offset, p.company_name AS seller,
       b.username AS bot_username,
       (SELECT COUNT(*) FROM sales_group_members m WHERE m.group_id = g.id) AS members
  FROM sales_groups g
  JOIN bot_sales_personas p ON p.id = g.persona_id
  JOIN managed_bots b ON b.bot_id = g.bot_id
"""


def _out(row) -> Optional[dict]:
    if not row:
        return None
    from services.bot_sales_persona import catalog_currency
    g = dict(row)
    g["members"] = int(g["members"] or 0)
    g["currency"] = catalog_currency({"currency": g.pop("persona_currency", None)})
    return g


async def by_token(pool, token: str) -> Optional[dict]:
    return _out(await pool.fetchrow(_GROUP_SQL + " WHERE g.token = $1", token))


async def by_id(pool, group_id: int) -> Optional[dict]:
    return _out(await pool.fetchrow(_GROUP_SQL + " WHERE g.id = $1", int(group_id)))


async def member_of(pool, group_id: int, chat_id: int) -> Optional[dict]:
    r = await pool.fetchrow("SELECT * FROM sales_group_members WHERE group_id=$1 AND chat_id=$2",
                            int(group_id), int(chat_id))
    return dict(r) if r else None


async def create(pool, bot_id: int, chat_id: int, product_id: int, *,
                 username: str = "", name: str = "") -> dict:
    """Открыть компанию на товар. {group, member} или {error}. Своя открытая — та же."""
    from services.bot_sales_persona import get_persona_for_bot
    persona = await get_persona_for_bot(pool, int(bot_id))
    if not enabled(persona):
        return {"error": "Сейчас собрать компанию нельзя. Напишите, что вас интересует, — помогу с заказом."}
    row = await pool.fetchrow(
        "SELECT * FROM bot_sales_products WHERE id=$1 AND persona_id=$2 AND owner_id=$3",
        int(product_id), int(persona["id"]), int(persona["owner_id"]))
    if not eligible(dict(row) if row else None):
        return {"error": "На этот товар собрать компанию сейчас нельзя: он закончился или снят с продажи."}
    t = terms(persona)
    async with pool.acquire() as con:
        async with con.transaction():
            # Два нажатия подряд не должны открыть две компании.
            await con.execute("SELECT pg_advisory_xact_lock(hashtext($1))",
                              f"sales_group:{int(bot_id)}:{int(chat_id)}")
            mine = await con.fetch(
                "SELECT id, product_id FROM sales_groups WHERE bot_id=$1 AND creator_chat_id=$2 "
                "AND status='open' AND closes_at > now()", int(bot_id), int(chat_id))
            gid = next((r["id"] for r in mine if r["product_id"] == int(product_id)), None)
            if gid is None:
                if len(mine) >= OPEN_PER_PERSON:
                    return {"error": "У вас уже открыто несколько компаний. Соберите их или дождитесь срока."}
                gid = await con.fetchval(
                    "INSERT INTO sales_groups(token, owner_id, bot_id, persona_id, product_id, product_name, "
                    "creator_chat_id, price_cents, max_percent, size, closes_at) "
                    "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10, now() + make_interval(hours => $11)) RETURNING id",
                    secrets.token_hex(6), int(persona["owner_id"]), int(bot_id), int(persona["id"]),
                    int(product_id), (row["name"] or "").strip(), int(chat_id), int(row["price_cents"]),
                    t["percent"], t["size"], t["hours"])
                await con.execute(
                    "INSERT INTO sales_group_members(group_id, chat_id, username, name) VALUES($1,$2,$3,$4)",
                    gid, int(chat_id), (username or "")[:64], (name or "")[:128])
    return {"group": await by_id(pool, gid), "member": await member_of(pool, gid, chat_id)}


async def join(pool, bot_id: int, chat_id: int, token: str, ref: int = 0, *,
               username: str = "", name: str = "") -> dict:
    """Присоединиться. {group, member, new} или {error, group?}."""
    async with pool.acquire() as con:
        async with con.transaction():
            # Строка группы — замок: последнее место достаётся одному.
            g = await con.fetchrow("SELECT *, closes_at <= now() AS late FROM sales_groups "
                                   "WHERE token=$1 AND bot_id=$2 FOR UPDATE", token, int(bot_id))
            if not g:
                return {"error": "Приглашение не найдено. Попросите прислать ссылку заново."}
            here = await con.fetchval("SELECT 1 FROM sales_group_members WHERE group_id=$1 AND chat_id=$2",
                                      g["id"], int(chat_id))
            fresh = False
            if not here:
                if g["status"] != "open" or g["late"]:
                    return {"error": "Эта компания уже закрыта. Соберите свою — цена упадёт так же.",
                            "product_id": g["product_id"]}
                n = await con.fetchval("SELECT COUNT(*) FROM sales_group_members WHERE group_id=$1", g["id"])
                p = await con.fetchrow("SELECT is_active, in_stock, stock_qty FROM bot_sales_products "
                                       "WHERE id=$1", g["product_id"])
                if not p or not p["is_active"] or not p["in_stock"] or (
                        p["stock_qty"] is not None and p["stock_qty"] <= n):
                    return {"error": "Товара на всех уже не хватает, присоединиться нельзя."}
                inviter = await con.fetchrow(
                    "SELECT id, chat_id FROM sales_group_members WHERE group_id=$1 AND (id=$2 OR chat_id=$3) "
                    "ORDER BY (id=$2) DESC LIMIT 1", g["id"], int(ref), g["creator_chat_id"])
                await con.execute(
                    "INSERT INTO sales_group_members(group_id, chat_id, username, name, invited_by) "
                    "VALUES($1,$2,$3,$4,$5)", g["id"], int(chat_id), (username or "")[:64],
                    (name or "")[:128], inviter["id"] if inviter else None)
                fresh = True
                if n + 1 >= g["size"]:
                    await con.execute("UPDATE sales_groups SET status='won', closed_at=now() WHERE id=$1", g["id"])
    return {"group": await by_id(pool, g["id"]), "member": await member_of(pool, g["id"], chat_id), "new": fresh}


async def close(pool, group_id: int) -> bool:
    """Закрыть открытую компанию: двое и больше — собралась. True — закрыли мы."""
    return bool(await pool.fetchval(
        "UPDATE sales_groups g SET closed_at=now(), status = CASE WHEN "
        "(SELECT COUNT(*) FROM sales_group_members m WHERE m.group_id=g.id) >= 2 THEN 'won' ELSE 'expired' END "
        "WHERE g.id=$1 AND g.status='open' RETURNING g.id", int(group_id)))


async def _take_member(pool, g: dict, persona: dict, delivery: list[dict], price: int) -> Optional[dict]:
    """Черновик заказа следующему участнику без заказа. None — такие кончились.

    Заказ и отметка о нём — одной транзакцией: повтор после сбоя не создаст второй."""
    from services import bot_sales_persona as bsp
    from services import sales_orders
    async with pool.acquire() as con:
        async with con.transaction():
            m = await con.fetchrow("SELECT * FROM sales_group_members WHERE group_id=$1 AND order_id IS NULL "
                                   "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED", g["id"])
            if not m:
                return None
            line = order_line(g, price)
            row = await con.fetchrow(
                "SELECT id, contact FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 "
                "AND owner_id=$3 AND status='new' AND paid_at IS NULL ORDER BY created_at DESC LIMIT 1 FOR UPDATE",
                g["bot_id"], m["chat_id"], g["owner_id"])
            contact = sales_orders._contact(row) if row else {}
            fields = sales_orders.required_fields(persona, delivery)
            miss = sales_orders.missing(fields, contact, m["name"])
            if miss:
                contact[sales_orders.AWAIT_KEY] = miss[0]
            if row:
                oid = int(row["id"])
                await sales_orders.put(con, oid, g["owner_id"], add=[line])
                await bsp.update_order(con, oid, g["owner_id"], contact=contact)
            else:
                oid = int((await bsp.create_order(
                    con, g["owner_id"], g["bot_id"], g["persona_id"], m["chat_id"],
                    customer_username=m["username"], customer_name=m["name"], items=[line],
                    total_cents=price, contact=contact, note="Вместе дешевле"))["id"])
            await con.execute("UPDATE sales_group_members SET order_id=$2 WHERE id=$1", m["id"], oid)
    return {**dict(m), "order_id": oid, "missing": miss}


async def new_people(pool, g: dict) -> int:
    """Сколько участников узнали о продавце из этой компании."""
    return int(await pool.fetchval(
        "SELECT COUNT(*) FROM sales_group_members m JOIN referrals r "
        "ON r.bot_id=$2 AND r.referred_user_id=m.chat_id WHERE m.group_id=$1 AND r.created_at >= $3",
        g["id"], g["bot_id"], g["created_at"]) or 0)


async def stats(pool, owner_id: int) -> dict:
    """Итог механики за 30 дней для экрана владельца."""
    r = await pool.fetchrow(
        "SELECT COUNT(DISTINCT g.id) AS groups, COUNT(m.id) AS people, "
        "COUNT(DISTINCT r.referred_user_id) AS fresh "
        "FROM sales_groups g JOIN sales_group_members m ON m.group_id = g.id "
        "LEFT JOIN referrals r ON r.bot_id = g.bot_id AND r.referred_user_id = m.chat_id "
        " AND r.created_at >= g.created_at "
        "WHERE g.owner_id=$1 AND g.created_at > now() - INTERVAL '30 days'", int(owner_id))
    return {k: int(r[k] or 0) for k in ("groups", "people", "fresh")} if r else {}


def stats_line(s: dict) -> Optional[str]:
    """Строка под переключателем. None — компаний ещё не было. ЧИСТАЯ."""
    if not (s or {}).get("groups"):
        return None
    return f"За 30 дней: компаний {s['groups']}, участников {s['people']}, новых людей {s['fresh']}"


# ── Telegram ─────────────────────────────────────────────────────────────────

def main_bot_username() -> str:
    from config import env_text
    return env_text("BOT_USERNAME", "").lstrip("@").strip()


async def _send(http, token: str, chat_id: int, text: str, markup: Optional[dict] = None) -> bool:
    from services import bot_api
    try:
        ok, _ = await bot_api.send_message(http, token, int(chat_id), text, reply_markup=markup)
        return bool(ok)
    except Exception:
        log.warning("sales_group: сообщение не ушло", exc_info=True)
        return False


async def _remember(pool, g: dict, chat_id: int, text: str) -> None:
    """Сказанное — в историю диалога: продавец должен знать, о чём речь."""
    from services import bot_sales_persona as bsp
    try:
        d = await bsp.get_or_create_dialog(pool, g["bot_id"], int(chat_id), g["owner_id"], g["persona_id"])
        await bsp.append_assistant(pool, d["id"], text)
    except Exception:
        log.warning("sales_group: история диалога не дополнена", exc_info=True)


async def refresh_cards(pool, http, g: dict) -> None:
    """Обновить цену на живых карточках во всех чатах, куда их отправили."""
    from services import bot_api, sales_desk
    token = sales_desk._main_token()
    if not token:
        return
    for r in await pool.fetch("SELECT inline_message_id FROM sales_group_cards WHERE group_id=$1", g["id"]):
        try:
            d = await bot_api._call(
                http, token, "editMessageText", inline_message_id=r["inline_message_id"],
                text=card_text(g), parse_mode="HTML",
                reply_markup={"inline_keyboard": telegram_rows(live_buttons(g))})
        except Exception:
            log.warning("sales_group: карточка не обновлена", exc_info=True)
            continue
        why = str((d or {}).get("description") or "").lower()
        if not (d or {}).get("ok") and ("not found" in why or "invalid" in why):
            await pool.execute("DELETE FROM sales_group_cards WHERE inline_message_id=$1", r["inline_message_id"])


def telegram_rows(rows: list[list[dict]]) -> list[list[dict]]:
    """Кнопки карточки в виде Bot API. ЧИСТАЯ."""
    return [[{"text": b["text"], "callback_data": b["callback"]} if b.get("callback")
             else {"text": b["text"], "url": b["url"]} for b in row] for row in rows]


async def remember_card(pool, group_id: int, inline_message_id: str) -> None:
    await pool.execute(
        "INSERT INTO sales_group_cards(inline_message_id, group_id) SELECT $1, $2 "
        "WHERE (SELECT COUNT(*) FROM sales_group_cards WHERE group_id=$2) < $3 ON CONFLICT DO NOTHING",
        inline_message_id, int(group_id), CARDS_MAX)


async def _tell_others(pool, http, token: str, g: dict, joined_chat: int) -> None:
    """Остальным участникам: цена упала. Кто просил не писать — не тревожим."""
    from services import contact_opt_out
    if g["members"] > NOTIFY_UP_TO:
        return
    quiet = await contact_opt_out.load_opted_out(pool, g["owner_id"], strict=True)
    price, left = _money(group_price(g), g["currency"]), g["size"] - g["members"]
    for m in await pool.fetch("SELECT * FROM sales_group_members WHERE group_id=$1 AND chat_id<>$2",
                              g["id"], int(joined_chat)):
        if str(m["chat_id"]) not in quiet:
            await _send(http, token, m["chat_id"],
                        f"📉 К вам присоединились! «{html.escape(g['product_name'])}» теперь за "
                        f"<b>{html.escape(price)}</b> для каждого. До лучшей цены не хватает: {people(left)}.",
                        member_markup(g, dict(m), main_bot_username()))


async def settle(pool, http, group_id: int) -> None:
    """Закрытая компания: заказы участникам, итог владельцу, карточки в чатах.

    Повторный запуск продолжает с места сбоя: заказ каждому ровно один."""
    from services import bot_sales_persona as bsp
    from services import sales_orders
    g = await by_id(pool, group_id)
    if not g or g["status"] == "open" or g["settled_at"]:
        return
    token = await pool.fetchval("SELECT token FROM managed_bots WHERE bot_id=$1", g["bot_id"])
    if not token:
        return
    full = _money(g["price_cents"], g["currency"])
    if g["status"] == "expired":
        if await _mark_settled(pool, g):
            await refresh_cards(pool, http, g)
            await _send(http, token, g["creator_chat_id"],
                        f"⏳ Время вышло: к компании на «{html.escape(g['product_name'])}» никто не присоединился, "
                        f"поэтому цена обычная — {html.escape(full)}. Напишите «беру», если всё равно нужен, "
                        "или соберите новую компанию.", again_markup(g))
        return
    persona = await bsp.get_persona(pool, g["persona_id"]) or {}
    delivery = await bsp.list_delivery(pool, g["persona_id"], active_only=True)
    price = group_price(g)
    while True:
        m = await _take_member(pool, g, persona, delivery, price)
        if m is None:
            break
        text = (f"🎉 Компания собралась: {people(g['members'])}. «{html.escape(g['product_name'])}» — "
                f"<b>{html.escape(_money(price, g['currency']))}</b> вместо {html.escape(full)}.\n"
                f"Ваш заказ №{m['order_id']} по этой цене готов.\n\n"
                + (html.escape(sales_orders.ask_text(m["missing"])) if m["missing"]
                   else "Напишите «оформляйте», и я его подтвержу."))
        await _send(http, token, m["chat_id"], text, again_markup(g))
        await _remember(pool, g, m["chat_id"], html.unescape(text.replace("<b>", "").replace("</b>", "")))
    if await _mark_settled(pool, g):
        await refresh_cards(pool, http, g)
        await _tell_owner(pool, http, g, price)


async def _mark_settled(pool, g: dict) -> bool:
    return bool(await pool.fetchval("UPDATE sales_groups SET settled_at=now() WHERE id=$1 AND settled_at IS NULL "
                                    "RETURNING id", g["id"]))


async def _tell_owner(pool, http, g: dict, price: int) -> None:
    from services import sales_desk
    try:
        who = await member_of(pool, g["id"], g["creator_chat_id"]) or {}
        await sales_desk.notify_staff(
            pool, http, owner_id=g["owner_id"], bot_id=g["bot_id"], chat_id=g["creator_chat_id"], kind="group",
            from_user={"username": who.get("username"), "first_name": who.get("name")},
            summary=(f"«{g['product_name']}»: {people(g['members'])} по {_money(price, g['currency'])} "
                     f"(в прайсе {_money(g['price_cents'], g['currency'])}).\n"
                     f"Новых людей по приглашениям: {await new_people(pool, g)}.\n"
                     "Черновики заказов готовы, бот собирает у каждого данные для оформления."),
            bot_row={"username": g["bot_username"]})
    except Exception:
        log.warning("sales_group: владелец не узнал о компании", exc_info=True)


async def _show(pool, http, token: str, res: dict, chat_id: int) -> None:
    if res.get("error"):
        pid = res.get("product_id")
        await _send(http, token, chat_id, html.escape(res["error"]), again_markup({"product_id": pid}) if pid else None)
        return
    g, m = res["group"], res["member"]
    tail = "\n\nОтправьте приглашение друзьям или в любой чат." if g["status"] == "open" else ""
    await _send(http, token, chat_id, card_text(g) + tail, member_markup(g, m, main_bot_username()))


async def on_start(pool, http, token: str, bot_id: int, chat_id: int, param: str,
                   from_user: Optional[dict] = None) -> bool:
    """/start g-<приглашение> и /start gn-<товар>. False — ссылка не наша."""
    u = from_user or {}
    who = {"username": u.get("username") or "", "name": u.get("first_name") or ""}
    if param.startswith(NEW_START) and param[len(NEW_START):].isdigit():
        await _show(pool, http, token, await create(pool, bot_id, chat_id, int(param[len(NEW_START):][:18]), **who),
                    chat_id)
        return True
    ref = parse_ref(param[len(JOIN_START):]) if param.startswith(JOIN_START) else None
    if not ref:
        return False
    g = await by_token(pool, ref[0])
    if not g or int(g["bot_id"]) != int(bot_id):
        await _send(http, token, chat_id, "Приглашение не найдено. Попросите прислать ссылку заново.")
        return True
    mine = await member_of(pool, g["id"], chat_id)
    if mine or g["status"] != "open":
        await _show(pool, http, token, {"group": g, "member": mine or {"id": 0, "chat_id": chat_id}}, chat_id)
        return True
    # Человек пришёл по приглашению: сарафан владельца это видит (crm_word_of_mouth).
    inviter = await pool.fetchval("SELECT chat_id FROM sales_group_members WHERE group_id=$1 AND id=$2",
                                  g["id"], ref[1]) or g["creator_chat_id"]
    from database import db
    if await _first_time(pool, bot_id, chat_id):
        await db.record_referral(pool, int(bot_id), int(inviter), int(chat_id), None)
    await _send(http, token, chat_id, card_text(g) + "\n\nНажмите кнопку — и цена снизится для всех. "
                "Платить сейчас не нужно: заказ оформим, когда компания соберётся.", join_markup(g, ref[1]))
    return True


async def _first_time(pool, bot_id: int, chat_id: int) -> bool:
    """Человек у этого бота впервые: давний клиент — не новый, кто бы его ни позвал."""
    return not await pool.fetchval(
        "SELECT 1 FROM bot_sales_dialogs WHERE bot_id=$1 AND customer_chat_id=$2 "
        "UNION ALL SELECT 1 FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 LIMIT 1",
        int(bot_id), int(chat_id))


async def on_button(pool, http, token: str, bot_id: int, from_user: dict, data: str) -> None:
    """Кнопка у бота продавца. Действует только за того, кто нажал."""
    chat_id = int(from_user["id"])
    who = {"username": from_user.get("username") or "", "name": from_user.get("first_name") or ""}
    action, _, arg = (data or "")[len(CALLBACK_PREFIX):].partition(":")
    if action == "new" and arg.isdigit():
        await _show(pool, http, token, await create(pool, bot_id, chat_id, int(arg[:18]), **who), chat_id)
        return
    ref = parse_ref(arg)
    if not ref:
        return
    if action == "join":
        res = await join(pool, bot_id, chat_id, *ref, **who)
        g = res.get("group")
        if not g or g["status"] == "open" or not res.get("new"):
            await _show(pool, http, token, res, chat_id)
        if g and res.get("new"):
            if g["status"] == "open":
                await refresh_cards(pool, http, g)
                await _tell_others(pool, http, token, g, chat_id)
            else:
                await settle(pool, http, g["id"])
    elif action == "now":
        g = await by_token(pool, ref[0])
        # Закрыть раньше срока может только тот, кто собирал, и только не один.
        if g and int(g["bot_id"]) == int(bot_id) and int(g["creator_chat_id"]) == chat_id and g["members"] >= 2:
            await close(pool, g["id"])
            await settle(pool, http, g["id"])


async def offer_rows(pool, bot_id: int, text: str) -> list:
    """Кнопка «Дешевле с друзьями» под ответом продавца: клиент назвал товар."""
    from services import blind_price, sales_cart
    from services.bot_sales_persona import get_persona_for_bot, list_products
    persona = await get_persona_for_bot(pool, int(bot_id))
    if not enabled(persona):
        return []
    products = await list_products(pool, int(persona["id"]), active_only=True)
    named = [p for p in sales_cart.parse(text, products) if not p["remove"]]
    product = next((p for p in products if (p.get("name") or "").strip() == named[0]["product"]), None) \
        if len(named) == 1 else None
    if product is None and not named and blind_price.wants_offer(text):
        product = blind_price.pick_product([], products)
    if not eligible(product):
        return []
    t = terms(persona)
    if price_at(product["price_cents"], t["percent"], t["size"], t["size"]) >= int(product["price_cents"]):
        return []
    from services.bot_sales_persona import catalog_currency
    low = _money(price_at(product["price_cents"], t["percent"], t["size"], t["size"]), catalog_currency(persona))
    return [[{"text": f"👥 С друзьями — до {low}", "callback_data": f"{CALLBACK_PREFIX}new:{product['id']}"}]]


async def run_sweep(pool, http) -> int:
    """Закрыть просроченные, довести закрытые, напомнить тем, кому не хватает людей."""
    done = 0
    for r in await pool.fetch("SELECT id, status FROM sales_groups WHERE settled_at IS NULL "
                              "AND (status <> 'open' OR closes_at <= now()) ORDER BY closes_at LIMIT 100"):
        try:
            if r["status"] == "open":
                await close(pool, r["id"])
            await settle(pool, http, r["id"])
            done += 1
        except Exception:
            log.warning("sales_group: компания %s не доведена", r["id"], exc_info=True)
    for r in await pool.fetch(
            "UPDATE sales_groups SET reminded_at=now() WHERE id IN (SELECT id FROM sales_groups "
            "WHERE status='open' AND reminded_at IS NULL AND closes_at > now() "
            "AND closes_at <= now() + make_interval(hours => $1) "
            # Короткой компании напоминание пришло бы сразу после создания.
            "AND created_at <= now() - make_interval(hours => $1) LIMIT 100) RETURNING id", REMIND_BEFORE_H):
        try:
            await _remind(pool, http, r["id"])
        except Exception:
            log.warning("sales_group: напоминание компании %s не ушло", r["id"], exc_info=True)
    return done


async def _remind(pool, http, group_id: int) -> None:
    from services import contact_opt_out
    g = await by_id(pool, group_id)
    token = await pool.fetchval("SELECT token FROM managed_bots WHERE bot_id=$1", g["bot_id"]) if g else None
    if not token:
        return
    quiet = await contact_opt_out.load_opted_out(pool, g["owner_id"], strict=True)
    for m in await pool.fetch("SELECT * FROM sales_group_members WHERE group_id=$1", g["id"]):
        if str(m["chat_id"]) not in quiet:
            await _send(http, token, m["chat_id"], "⏳ Компания скоро закроется.\n\n" + card_text(g),
                        member_markup(g, dict(m), main_bot_username()))


# ── Главный бот: живая карточка в любом чате ─────────────────────────────────

async def inline_article(pool, query: str) -> Optional[dict]:
    """Карточка для «@бот g-…». Её отправляет сам участник, в любой чат."""
    q = (query or "").strip()
    ref = parse_ref(q[len(INLINE_PREFIX):]) if q.startswith(INLINE_PREFIX) else None
    g = await by_token(pool, ref[0]) if ref else None
    if not g or g["status"] != "open":
        return None
    low = _money(group_price(g, g["size"]), g["currency"])
    return {"id": q[:64], "title": f"👥 {g['product_name']}: вместе дешевле"[:100],
            "description": f"Соберёмся {people(g['size'])} — будет {low}. Цена на карточке обновляется сама"[:150],
            "text": card_text(g), "buttons": live_buttons(g, ref[1])}

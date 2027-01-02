"""Заказ продавца: собрать все данные до подтверждения и вести клиента по статусам.

ЗАЧЕМ. Раньше заказ подтверждался в ту же секунду, как клиент присылал
телефон: владелец получал «новый заказ» без адреса и имени и сам дописывал
клиенту. А когда заказ ехал или был готов, клиент ничего не слышал — пока не
спросит сам.

Теперь:
  • поля заказа — те, что владелец задал в персоне («Имя, Телефон, Адрес
    доставки»); адрес спрашиваем, только если у продавца есть доставка, имя
    берём из Telegram, если клиент его не назвал;
  • заказ подтверждается, когда есть телефон и все нужные поля. Пока чего-то
    нет, продавец спрашивает недостающее, а ответ клиента на этот вопрос
    ложится в заказ даже без модели (поле «ждём»);
  • смена статуса (в пути, выполнен, отменён) приходит клиенту сообщением от
    того же бота.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

DEFAULT_FIELDS = ["Имя", "Телефон", "Адрес доставки"]
AWAIT_KEY = "_awaiting"
ANSWER_MAX = 300

# Статус → что слышит клиент. new и confirmed ведёт сам продавец.
STATUS_TEXT = {
    "shipping": "🚚 Ваш заказ №{id} в пути.",
    "done": "✅ Заказ №{id} выполнен. Спасибо, что выбрали нас!",
    "cancelled": "Заказ №{id} отменён. Если это ошибка — просто напишите нам.",
}
STATUS_LABEL = {"new": "черновик", "confirmed": "подтверждён", "shipping": "в пути",
                "done": "выполнен", "cancelled": "отменён", "handoff": "у человека"}
STAFF_STATUSES = ("shipping", "done", "cancelled")

_PICKUP = re.compile(r"самовывоз|забрать|pickup", re.I)
_STEMS = {"phone": ("телефон", "номер"), "name": ("имя", "имени", "зовут", "фио"),
          "address": ("адрес", "куда", "доставить", "доставка")}


def field_key(label: str) -> str:
    """Ключ поля в contact заказа. ЧИСТАЯ."""
    low = (label or "").strip().lower()
    if "тел" in low or "phone" in low:
        return "phone"
    if "имя" in low or "фио" in low or "name" in low:
        return "name"
    if "адрес" in low or "address" in low:
        return "address"
    return low


def required_fields(persona: dict, delivery: list[dict] | None) -> list[str]:
    """Поля, без которых заказ не подтверждаем. ЧИСТАЯ.

    Адрес нужен, только если у продавца есть доставка не самовывозом: у
    услуги или цифрового товара адреса нет, и спрашивать его — терять клиента."""
    fields = persona.get("order_fields")
    if isinstance(fields, str):
        try:
            fields = json.loads(fields or "[]")
        except ValueError:
            fields = []
    fields = [str(f).strip() for f in (fields or DEFAULT_FIELDS) if str(f).strip()]
    ships = any(not _PICKUP.search(str(d.get("name") or "")) for d in delivery or [])
    out = [f for f in fields if field_key(f) != "address" or ships]
    if not any(field_key(f) == "phone" for f in out):
        out.insert(0, "Телефон")  # без телефона владелец не свяжется
    return out


def missing(fields: list[str], contact: dict, tg_name: str = "") -> list[str]:
    """Какие поля ещё не собраны. ЧИСТАЯ."""
    out = []
    for f in fields:
        k = field_key(f)
        val = str(contact.get(k) or "").strip()
        if not val and k == "name" and (tg_name or "").strip():
            continue
        if not val:
            out.append(f)
    return out


def ask_text(fields: list[str]) -> str:
    """Вопрос о недостающем. ЧИСТАЯ."""
    names = ", ".join(f.strip().lower() for f in fields)
    return f"Чтобы оформить заказ, напишите, пожалуйста: {names}."


def already_asks(reply: str, fields: list[str]) -> bool:
    """Модель сама уже спросила недостающее — второй вопрос не дописываем. ЧИСТАЯ."""
    low = (reply or "").lower()
    if "?" not in low and "напишите" not in low and "подскажите" not in low:
        return False
    for f in fields:
        stems = _STEMS.get(field_key(f)) or (f.strip().lower()[:5],)
        if any(s in low for s in stems):
            return True
    return False


def take_answer(contact: dict, text: str) -> bool:
    """Ответ клиента на наш вопрос — в поле, которого ждём. ЧИСТАЯ (меняет contact).

    Телефон так не берём: его проверяет разбор номера. Вопрос в ответ
    («а доставка платная?») — не ответ."""
    label = contact.get(AWAIT_KEY)
    t = (text or "").strip()
    if not label or field_key(label) == "phone" or not t:
        return False
    if len(t) > ANSWER_MAX or t.endswith("?") or len(t) < 2:
        return False
    if field_key(label) == "address":
        from services import sales_contact
        if not sales_contact.plausible_address(t):
            return False
    contact[field_key(label)] = t
    contact.pop(AWAIT_KEY, None)
    return True


def _named_address(actions: dict) -> bool:
    """Модель передала адрес, но проверка его не приняла. ЧИСТАЯ."""
    raw = (actions or {}).get("данные")
    return isinstance(raw, dict) and any(field_key(str(k)) == "address" and str(v or "").strip()
                                         for k, v in raw.items())


def from_model(actions: dict, fields: list[str]) -> dict:
    """Данные клиента из служебного блока модели («данные»). ЧИСТАЯ.

    Берём только поля заказа и не телефон (номер сверяет разбор текста
    клиента: модель не должна его придумать). Строки обрезаются."""
    raw = (actions or {}).get("данные")
    if not isinstance(raw, dict):
        return {}
    wanted = {field_key(f) for f in fields} - {"phone"}
    out = {}
    for label, val in raw.items():
        k = field_key(str(label))
        v = str(val or "").strip()
        if k == "address":
            from services import sales_contact
            if not sales_contact.plausible_address(v):
                continue
        if k in wanted and v:
            out[k] = v[:200]
    return out


def summary(items: list[dict], total_cents: int, currency: str, contact: dict,
            tg_name: str, fmt) -> str:
    """Сводка заказа для людей. ЧИСТАЯ (fmt — форматтер цены)."""
    lines = [f"{it.get('name')} ×{it.get('qty')}" for it in items or [] if it.get("name")]
    out = ("; ".join(lines) if lines else "состав уточняется")
    if total_cents:
        out += f" — {fmt(total_cents, currency)}"
    out += f"\nТелефон: {contact.get('phone')}"
    name = contact.get("name") or tg_name
    if name:
        out += f"\nИмя: {name}"
    if contact.get("address"):
        out += f"\nАдрес: {contact['address']}"
    for k, v in contact.items():
        if k not in ("phone", "name", "address") and not k.startswith("_") and v:
            out += f"\n{k.capitalize()}: {v}"
    return out


def handoff_summary(items: list[dict], total_cents: int, currency: str, contact: dict,
                    fmt) -> str:
    """Что уже в заказе — в карточку «клиент просит человека». ЧИСТАЯ.

    Человек подхватывает разговор и сразу видит, о чём он: товары, сумму и
    данные, которые клиент успел назвать. Пустой заказ — пустая строка."""
    lines = [f"{it.get('name')} ×{it.get('qty')}" for it in items or [] if it.get("name")]
    if not lines and not any(v for k, v in (contact or {}).items() if not k.startswith("_")):
        return ""
    out = "🛒 В заказе: " + ("; ".join(lines) if lines else "состав ещё не выбран")
    if total_cents:
        out += f" — {fmt(total_cents, currency)}"
    labels = {"phone": "Телефон", "name": "Имя", "address": "Адрес"}
    for k, v in (contact or {}).items():
        if v and not k.startswith("_"):
            out += f"\n{labels.get(k, k.capitalize())}: {v}"
    return out


async def open_order_summary(pool, persona: dict | None, owner_id: int, bot_id: int,
                             chat_id: int) -> str:
    """handoff_summary по открытому заказу этого чата или пустая строка."""
    row = await _open_new(pool, bot_id, chat_id, owner_id)
    if not row:
        return ""
    from services.bot_sales_persona import catalog_currency, format_price, get_persona_for_bot
    if persona is None:
        persona = await get_persona_for_bot(pool, int(bot_id)) or {}
    items = row["items"]
    if isinstance(items, str):
        items = json.loads(items or "[]")
    return handoff_summary(items or [], int(row["total_cents"] or 0),
                           catalog_currency(persona or {}), _contact(row), format_price)


def status_message(status: str, order_id: int) -> str | None:
    tpl = STATUS_TEXT.get(status)
    return tpl.format(id=int(order_id)) if tpl else None


REMIND_EVERY_S = 24 * 3600      # чаще одного раза в сутки это уже давление


def payment_reminder_text(order: dict) -> str | None:
    """Напоминание об оплате словами. None — напоминать не о чем.

    Напоминают ТОЛЬКО по выставленному и неоплаченному счёту: по отменённому
    или уже выполненному заказу такое письмо выглядит как ошибка в учёте и
    стоит доверия дороже, чем сам счёт.
    """
    if not order:
        return None
    if order.get("paid_at") or not order.get("invoice_sent_at"):
        return None
    if (order.get("status") or "") in ("cancelled", "done"):
        return None
    cents = int(order.get("invoice_amount") or order.get("total_cents") or 0)
    currency = (order.get("invoice_currency") or order.get("currency") or "").strip()
    sum_part = ""
    if cents:
        from services.weekly_report import money_text
        sum_part = f" на {money_text(cents, currency)}"
    return (f"Напоминаем об оплате заказа №{int(order['id'])}{sum_part}. "
            "Если уже оплатили — напишите, пожалуйста, мы проверим. "
            "Если передумали или что-то мешает — тоже напишите: "
            "отменим или поможем.")


class PaymentReminderUncertain(RuntimeError):
    """The delivery receipt is not confirmed; do not retry the send."""


class PaymentReminderDeferred(RuntimeError):
    """Telegram explicitly requested a pause; keep the existing claim."""


async def remind_payment(pool, http, order: dict) -> bool:
    """Одно напоминание об оплате от того же бота, что вёл заказ.

    False — нет отправки или получен явный отказ. Потерянная квитанция —
    отдельное исключение: повторять такое сообщение нельзя.
    """
    msg = payment_reminder_text(order)
    if not msg:
        return False
    return await _send_to_customer(pool, http, order, msg, strict_delivery=True)


async def notify_customer(pool, http, order: dict) -> bool:
    """Сообщение клиенту о новом статусе — от того же бота, что вёл заказ."""
    msg = status_message(order.get("status") or "", order["id"])
    if not msg:
        return False
    return await _send_to_customer(pool, http, order, msg,
                                   wallet=order.get("status") == "done")


async def _send_to_customer(pool, http, order: dict, msg: str, *,
                            wallet: bool = False, strict_delivery: bool = False) -> bool:
    extra: dict = {}
    if int(order["bot_id"]) < 0:
        # Заказ с подключённого аккаунта: своего бота у него нет, поэтому клиент
        # о «в пути» не узнавал. Пишем через бизнес-бота от имени аккаунта.
        from services import sales_desk
        route = await sales_desk.account_reply_route(
            pool, int(order["owner_id"]), -int(order["bot_id"]))
        token = sales_desk._main_token() if route else None
        extra = {"business_connection_id": route["connection_id"]} if route else {}
    else:
        from services import sales_points
        token = sales_points.token_of(order["bot_id"], await pool.fetchval(
            "SELECT token FROM managed_bots WHERE bot_id=$1", int(order["bot_id"])))
    if not token:
        return False
    if wallet and int(order["bot_id"]) > 0:
        # Лучший момент позвать друзей — сразу после удачной покупки.
        from services import sales_wallet
        more, kb = await sales_wallet.after_done(pool, http, token, order)
        msg += more
        if kb:
            extra["reply_markup"] = kb
    try:
        from services import bot_api
        options = {"retry_ambiguous": False} if strict_delivery else {}
        data = await bot_api._call(http, token, "sendMessage",
                                   chat_id=int(order["customer_chat_id"]), text=msg, **extra, **options)
    except Exception:
        if strict_delivery:
            raise PaymentReminderUncertain("delivery receipt unavailable") from None
        log.warning("sales_orders: клиенту не ушёл статус заказа %s", order.get("id"))
        return False
    if strict_delivery:
        if not isinstance(data, dict) or data.get("outcome_unknown"):
            raise PaymentReminderUncertain("delivery receipt unavailable")
        if data.get("error_code") == 429:
            raise PaymentReminderDeferred("Telegram requested a pause")
    ok = bool((data or {}).get("ok"))
    if ok:
        # В историю: спросит клиент «где заказ?» — продавец знает, что сказано.
        try:
            from services.bot_sales_persona import _MAX_HISTORY
            row = await pool.fetchrow(
                "SELECT id, history FROM bot_sales_dialogs WHERE bot_id=$1 "
                "AND customer_chat_id=$2", int(order["bot_id"]),
                int(order["customer_chat_id"]))
            if row:
                hist = row["history"] or []
                if isinstance(hist, str):
                    hist = json.loads(hist or "[]")
                hist = (hist + [{"role": "assistant", "content": msg}])[-2 * _MAX_HISTORY:]
                await pool.execute("UPDATE bot_sales_dialogs SET history=$2::jsonb "
                                   "WHERE id=$1", row["id"], json.dumps(hist))
        except Exception:
            log.debug("sales_orders: статус не записан в историю", exc_info=True)
    return ok


async def set_status(pool, http, actor_id: int, order_id: int, status: str) -> dict | None:
    """Смена статуса человеком (владелец или команда продавца) + сообщение клиенту.

    None — заказа нет или у человека нет прав на этого бота."""
    if status not in STAFF_STATUSES:
        raise ValueError("неизвестный статус")
    from services import bot_sales_persona as bsp
    from services import sales_desk
    row = await pool.fetchrow(
        "SELECT o.id, o.owner_id, o.bot_id, o.status FROM bot_sales_orders o "
        "WHERE o.id=$1", int(order_id))
    if not row or not await sales_desk.can_act(pool, actor_id, int(row["bot_id"])):
        return None
    if row["status"] == status:
        return dict(row)
    order = await bsp.update_order(pool, int(order_id), int(row["owner_id"]), status=status)
    if order:
        order["customer_notified"] = await notify_customer(pool, http, order)
    return order


async def _open_new(pool, bot_id: int, chat_id: int, owner_id: int):
    return await pool.fetchrow(
        "SELECT * FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 "
        "AND owner_id=$3 AND status IN ('new','confirmed') AND paid_at IS NULL "
        "ORDER BY created_at DESC LIMIT 1", int(bot_id), int(chat_id), int(owner_id))


def _contact(row) -> dict:
    c = (row or {}).get("contact") if isinstance(row, dict) else (row["contact"] if row else None)
    if isinstance(c, str):
        try:
            c = json.loads(c or "{}")
        except ValueError:
            c = {}
    return dict(c or {})


async def capture_answer(pool, bot_id: int, chat_id: int, owner_id: int,
                         text: str) -> int | None:
    """Клиент ответил на наш вопрос о заказе — ответ в заказ. id заказа или None."""
    row = await _open_new(pool, bot_id, chat_id, owner_id)
    if not row or row["status"] != "new":
        return None
    contact = _contact(row)
    if not take_answer(contact, text):
        return int(row["id"]) if contact.get(AWAIT_KEY) else None
    await pool.execute("UPDATE bot_sales_orders SET contact=$2::jsonb, updated_at=now() "
                       "WHERE id=$1", row["id"], json.dumps(contact))
    return int(row["id"])


def _items(row) -> list[dict]:
    items = row["items"] if row else None
    if isinstance(items, str):
        items = json.loads(items or "[]")
    return [i for i in items or [] if isinstance(i, dict)]


async def snapshot(pool, bot_id: int, chat_id: int, owner_id: int) -> dict | None:
    """Открытый заказ до хода клиента: с чем сравнить, что изменилось."""
    row = await _open_new(pool, bot_id, chat_id, owner_id)
    if not row:
        return None
    return {"id": int(row["id"]), "status": row["status"], "items": _items(row),
            "total": int(row["total_cents"] or 0)}


async def put(pool, order_id: int, owner_id: int, *, add: list[dict] | None = None,
              drop: list[dict] | None = None, phone: str | None = None,
              promo: dict | None = None) -> None:
    """Правка заказа по словам клиента: строки, телефон, промокод. Сумму считает
    finalize — после всех правок хода, одним местом (services/sales_cart)."""
    from services import bot_sales_persona as bsp
    from services import sales_cart
    row = await pool.fetchrow("SELECT * FROM bot_sales_orders WHERE id=$1 AND owner_id=$2",
                              int(order_id), int(owner_id))
    if not row:
        return
    fields: dict = {}
    if add or drop:
        items, total = sales_cart.merge(sales_cart.remove(_items(row), drop or []), add or [])
        if items != _items(row):
            fields.update(items=items, total_cents=total)
    if phone:
        fields["contact"] = {**_contact(row), "phone": phone}
    if promo and not (row["promo_code"] or ""):
        goods = sales_cart.goods_total(fields.get("items", _items(row)))
        if bsp.find_promo_in_text(promo["code"], [promo], goods) and goods:
            fields["promo_code"] = promo["code"]
    if fields:
        await bsp.update_order(pool, int(order_id), int(owner_id), **fields)


async def start_draft(con, persona: dict, delivery: list[dict], *, bot_id: int, chat_id: int,
                      line: dict, username: str = "", name: str = "",
                      note: str = "") -> tuple[int, list[str]]:
    """Положить строку в черновик клиента (или открыть его) и ждать недостающее.

    Для входов без реплики: кнопка «Заказать», собравшаяся компания. `con` —
    соединение внутри транзакции. Возвращает (номер заказа, чего не хватает)."""
    from services import bot_sales_persona as bsp
    owner_id = int(persona["owner_id"])
    row = await con.fetchrow(
        "SELECT id, contact FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 AND owner_id=$3 "
        "AND status='new' AND paid_at IS NULL ORDER BY created_at DESC LIMIT 1 FOR UPDATE",
        int(bot_id), int(chat_id), owner_id)
    contact = _contact(row) if row else {}
    miss = missing(required_fields(persona, delivery), contact, name)
    if miss:
        contact[AWAIT_KEY] = miss[0]
    if row:
        await put(con, row["id"], owner_id, add=[line])
        await bsp.update_order(con, row["id"], owner_id, contact=contact)
        return int(row["id"]), miss
    clean = {k: v for k, v in line.items() if not k.startswith("_")}
    o = await bsp.create_order(con, owner_id, int(bot_id), int(persona["id"]), int(chat_id),
                               customer_username=username, customer_name=name, items=[clean],
                               total_cents=int(clean["qty"]) * int(clean["price_cents"]),
                               contact=contact, note=note)
    return int(o["id"]), miss


async def cart_context(pool, persona: dict, bot_id: int, chat_id: int, owner_id: int) -> dict:
    """Что модель должна знать о заказе: строка промпта и законные суммы.

    Раньше модель не видела корзину и пересказывала её по памяти разговора."""
    from services import sales_cart, sales_wallet
    from services.bot_sales_persona import catalog_currency, format_price
    row = await _open_new(pool, bot_id, chat_id, owner_id)
    items = _items(row)
    if not items:
        return {"line": "", "amounts": []}
    contact, cur = _contact(row), catalog_currency(persona)
    ship = contact.get(sales_cart.DELIVERY_KEY)
    t = sales_cart.totals(items, persona, promo=await sales_cart.promo_of(pool, dict(row)),
                          delivery=ship if isinstance(ship, dict) else None,
                          wallet=await sales_wallet.available(pool, dict(row), persona))
    rows = "; ".join(f"{i['name']} ×{i.get('qty') or 1}" for i in items if i.get("name"))
    line = (f"СЕЙЧАС В ЗАКАЗЕ №{row['id']} ({STATUS_LABEL.get(row['status'], row['status'])}): "
            f"{rows}. Это точный состав: не пересчитывай его по памяти.")
    if persona.get("disclose_prices", True):
        line += f" Сумма: {format_price(t['total'], cur)}."
    return {"line": line, "amounts": [t["goods"], t["total"], t["goods"] - t["discount"],
                                      *(int(i["price_cents"]) for i in items if i.get("group"))]}


async def cancel_by_customer(pool, owner_id: int, bot_id: int, chat_id: int) -> dict | None:
    """Клиент отменил заказ. {order_id, paid, was_confirmed, reply, summary} или None."""
    from services import bot_sales_persona as bsp
    row = await _open_new(pool, bot_id, chat_id, owner_id)
    if not row:
        paid = await pool.fetchval(
            "SELECT id FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 "
            "AND owner_id=$3 AND status IN ('confirmed','shipping') ORDER BY created_at DESC LIMIT 1",
            int(bot_id), int(chat_id), int(owner_id))
        return {"order_id": int(paid), "paid": True} if paid else None
    await bsp.update_order(pool, int(row["id"]), int(owner_id), status="cancelled")
    lines = ", ".join(f"{i.get('name')} ×{i.get('qty')}" for i in _items(row) if i.get("name"))
    return {"order_id": int(row["id"]), "paid": False, "was_confirmed": row["status"] == "confirmed",
            "reply": f"Хорошо, заказ №{row['id']} отменён. Если передумаете — просто напишите.",
            "summary": f"Клиент отменил заказ №{row['id']}" + (f": {lines}" if lines else "") + "."}


async def finalize(pool, persona: dict, *, owner_id: int, bot_id: int, chat_id: int,
                   delivery: list[dict] | None, tg_name: str, model_actions: dict,
                   reply: str, text: str = "", products: list[dict] | None = None,
                   before: dict | None = None) -> dict:
    """После хода продавца: посчитать сумму, подтвердить заказ, если всё собрано,
    или спросить недостающее.

    {order_id, confirmed, changed, cancelled, note, summary}; {} — открытого
    заказа нет. changed — клиент поправил уже подтверждённый заказ: людям нужно
    об этом сказать, иначе соберут старый состав."""
    from services import sales_cart
    from services.bot_sales_persona import catalog_currency, format_price
    if (model_actions or {}).get("отмена") is True and before:
        done = await cancel_by_customer(pool, owner_id, bot_id, chat_id)
        if done and not done["paid"]:
            return {"order_id": done["order_id"], "cancelled": done["was_confirmed"],
                    "note": f"Заказ №{done['order_id']} отменён.", "summary": done["summary"]}
    row = await _open_new(pool, bot_id, chat_id, owner_id)
    if not row:
        return {}
    row, oid = dict(row), int(row["id"])
    cur = catalog_currency(persona)
    contact = _contact(row)
    contact_was = json.dumps(contact, sort_keys=True)
    was = before if before and before["id"] == oid else None
    notes: list[str] = []

    items, short = sales_cart.fit_stock(_items(row), products or [],
                                        sales_cart._json(row.get("stock_taken"), {}))
    if short:
        notes += [x for x in short if x not in reply]
        await pool.execute("UPDATE bot_sales_orders SET items=$2::jsonb WHERE id=$1",
                           oid, json.dumps(items))
    row["items"] = items

    said = f"{text}\n{(model_actions or {}).get('доставка') or ''}"
    ship = sales_cart.choose_delivery(delivery, said, contact)
    if ship:
        contact[sales_cart.DELIVERY_KEY] = {"name": ship["name"],
                                            "price_cents": int(ship.get("price_cents") or 0)}
    fields = required_fields(persona, [ship] if ship else delivery)
    contact.update(from_model(model_actions, fields))

    # Подтверждённый заказ без правок не трогаем: сумму мог назначить человек.
    touched = not was or was["status"] == "new" or was["items"] != items
    if touched and items:
        t = await sales_cart.reprice(pool, row, persona, ship)
        row["total_cents"] = t["total"]
    else:
        t = sales_cart.totals(items, persona, delivery=ship)

    out: dict = {"order_id": oid}
    miss = missing(fields, contact, tg_name)
    lack = sales_cart.below_minimum(items, persona)
    status = None
    if row["status"] == "new" and contact.get("phone"):
        if miss:
            contact[AWAIT_KEY] = miss[0]
            ask = "" if already_asks(reply, miss) else ask_text(miss)
            if field_key(miss[0]) == "address" and _named_address(model_actions):
                from services import sales_contact
                ask = sales_contact.BAD_ADDRESS_NOTE
            if [field_key(m) for m in miss] == ["address"] and not lack:
                # «Это подарок»: адрес укажет получатель по своей ссылке. Получатель
                # заказ сразу подтверждает, поэтому минимальная сумма уже набрана.
                from services import sales_gift
                if sales_gift.is_gift(text):
                    ask = await sales_gift.offer(pool, bot_id, oid) or ask
                elif ask and int(bot_id) > 0:   # модель спросила сама — не дописываем
                    ask = (ask + sales_gift.HINT).strip()
            notes.append(ask)
        elif lack:
            notes.append("Минимальная сумма заказа — "
                         f"{format_price(int(persona['min_order_total']), cur)}, не хватает "
                         f"{format_price(lack, cur)}. Что добавить?")
        elif delivery and not ship and not contact.get(sales_cart.ASK_DELIVERY_KEY):
            # Спрашиваем один раз: не выбрал — заказ всё равно уходит людям.
            contact[sales_cart.ASK_DELIVERY_KEY] = True
            contact.pop(AWAIT_KEY, None)
            notes.append(sales_cart.ask_delivery(delivery, cur, format_price))
        else:
            contact.pop(AWAIT_KEY, None)
            status = "confirmed"
    if status or json.dumps(contact, sort_keys=True) != contact_was:
        await pool.execute(
            "UPDATE bot_sales_orders SET contact=$2::jsonb, status=COALESCE($3, status), "
            "updated_at=now() WHERE id=$1", oid, json.dumps(contact), status)
    changed = bool(was and was["status"] == "confirmed" and was["items"] != items)
    if changed and not items:
        done = await cancel_by_customer(pool, owner_id, bot_id, chat_id)
        return {"order_id": oid, "cancelled": True, "summary": done["summary"],
                "note": f"Заказ №{oid} отменён: в нём ничего не осталось."}
    if status or changed:
        await sales_cart.follow(pool, oid)
        total = int(row["total_cents"] or 0)
        body = summary(items, total, cur, contact, tg_name, format_price)
        if ship:
            body += f"\nДоставка: {ship['name']}"
        elif delivery:
            body += "\nДоставка: клиент не выбрал способ"
        # Записанные телефон и адрес клиент видит сразу: ошибку в цифре он поправит сам.
        head = ((persona.get("order_confirm_message") or "Заказ принят ✅") + readback(contact)
                if status else "Заказ обновлён ✅")
        if items and persona.get("disclose_prices", True):
            head += "\n\n" + sales_cart.receipt(oid, items, t, ship, cur, format_price)
        notes.append(head)
        out.update(phone=contact.get("phone"), items_total=sales_cart.goods_total(items),
                   confirmed=bool(status), changed=changed, summary=body)
    out["note"] = "\n\n".join(n for n in notes if n)
    return out


def readback(contact: dict) -> str:
    """Телефон и адрес заказа клиенту для сверки: ничего не принимаем молча. ЧИСТАЯ.

    Выдуманный, но правдоподобный адрес («ул. Выдуманная 5») по тексту не
    отличить от настоящего, поэтому клиент видит, что именно записано, и может
    поправить одним сообщением."""
    lines = [f"{label}: {contact[key]}" for key, label in (("phone", "Телефон"), ("address", "Адрес"))
             if str(contact.get(key) or "").strip()]
    if not lines:
        return ""
    return "\n\nЗаписал так:\n" + "\n".join(lines) + "\nЕсли что-то не так, напишите, и я поправлю."


# ── Зависшие заказы (Менеджер заказов) ──────────────────────────────────────
STUCK_HOURS = 24


async def remind_stuck(pool, http, *, hours: int = STUCK_HOURS, limit: int = 50) -> int:
    """Подтверждённый заказ сутки без движения → людям напоминание с кнопками
    статуса. Один раз на заказ: помечаем и при неудаче отправки, иначе шум."""
    from services import sales_desk, sales_points
    from services.bot_sales_persona import format_price
    rows = await pool.fetch(
        "SELECT o.*, mb.username AS bot_username, mb.first_name AS bot_first_name "
        f"FROM bot_sales_orders o JOIN {sales_points.SQL} mb ON mb.bot_id = o.bot_id "
        "WHERE o.status='confirmed' AND o.stuck_reminded_at IS NULL "
        "AND o.updated_at < now() - make_interval(hours => $1) "
        "ORDER BY o.updated_at LIMIT $2", int(hours), int(limit))
    sent = 0
    for r in rows:
        o = dict(r)
        items = o.get("items") or []
        if isinstance(items, str):
            items = json.loads(items or "[]")
        text = summary(items, int(o.get("total_cents") or 0), o.get("currency") or "USD",
                       _contact(o), o.get("customer_name") or "", format_price)
        ok = await sales_desk.notify_staff(
            pool, http, owner_id=int(o["owner_id"]), bot_id=int(o["bot_id"]),
            chat_id=int(o["customer_chat_id"]), kind="stuck",
            from_user={"username": o.get("customer_username"),
                       "first_name": o.get("customer_name")},
            summary=f"Заказ №{o['id']} подтверждён и не отмечен «В пути».\n{text}",
            bot_row={"username": o.get("bot_username"), "first_name": o.get("bot_first_name")},
            order_id=int(o["id"]))
        await pool.execute("UPDATE bot_sales_orders SET stuck_reminded_at=now() WHERE id=$1",
                           o["id"])
        sent += 1 if ok else 0
    return sent

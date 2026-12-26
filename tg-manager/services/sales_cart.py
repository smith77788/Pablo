"""Корзина продавца: что клиент выбрал, сколько, на какую сумму и что осталось на складе.

ЗАЧЕМ. Заказ собирался по словам клиента слишком грубо, и ошибки стоили денег:
«закажу маргариту 89001234567» давало 8900 пицц (количеством считались первые
цифры телефона), «кола 250 мл» — 250 бутылок, «маргариту 40 см» — 40 пицц по
цене маленькой. «Уберите колу» колу добавляло. Промокод терялся, как только
клиент добавлял ещё товар, минимальная сумма и доставка жили только в тексте
промпта, а остаток на складе не уменьшался никогда.

Здесь одно место, где это считается:
  • parse / removals / wants_cancel — слова клиента → товар, вариант, количество;
  • totals — сумма заказа: товары − скидка + доставка;
  • choose_delivery — способ доставки, выбранный клиентом;
  • sync_stock — остаток уменьшается при подтверждении и возвращается при отмене.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

MAX_QTY = 9999
DELIVERY_KEY = "_delivery"          # выбранный способ доставки в contact заказа
ASK_DELIVERY_KEY = "_ask_delivery"  # уже спрашивали, как доставить

_W = "0-9a-zа-яё"
# Число — количество, а не кусок телефона, времени, цены или размера.
_NUM = r"(?<![\d.,:+№#-])(?<!\d )(\d{1,4})"
_PIECES = r"(?:шт(?:ук[аи]?|\.)?|порци[яюий]|упаков\w*|уп\.?|пач\w*|x|х|\*|×)"
_ADJ = r"(?:[а-яё]{3,}(?:ые|ие|ых|их|ую|юю|ая|яя|ой|ый|ий|ое|ее)\s+)?"
_NUMBER_WORDS = {
    "один": 1, "одна": 1, "одну": 1, "одно": 1, "два": 2, "две": 2, "пару": 2,
    "пара": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
    "восемь": 8, "девять": 9, "десять": 10,
}
_WORD_BEFORE = re.compile(rf"(?<![{_W}])({'|'.join(_NUMBER_WORDS)})\s+{_ADJ}$")
_CLAUSE = re.compile(r"[,;.!?\n]|(?<![а-яё])(?:а|но|и)(?![а-яё])")
_REMOVE = re.compile(
    r"(?<![а-яё])(?:убер(?:и|ите)|убрать|удал(?:и|ите|ить)|исключ(?:и|ите|ить)|"
    r"вычеркн\w*|без|минус|не\s+(?:надо|нужн\w*|хочу|хотим|буду|будем|бер[уё]м?|"
    r"клад\w+|добавляй\w*))(?![а-яё])")
_MORE = re.compile(r"(?<![а-яё])(?:ещё|еще|добав\w*|плюс)(?![а-яё])")
_CANCEL = re.compile(
    r"(?<!не )(?<![а-яё])(?:отмен(?:и|ите|ить|яй|яйте|яю|яем|а)|аннулир\w+)[,\s]+(?:\w+[,\s]+){0,2}?заказ\w*|"
    r"(?<![а-яё])заказ\w*\s+(?:\w+\s+){0,2}?(?:отмен(?:и|ите|ить|яй|яйте|яю|яем)|"
    r"не\s+(?:нужен|надо|актуал\w*))(?![а-яё])|"
    r"(?<![а-яё])не\s+буд(?:у|ем)\s+(?:ничего\s+)?заказывать")
_PICKUP = re.compile(r"самовывоз|забер[уёе]|забрать|pickup", re.I)


def _norm(text: str) -> str:
    return (text or "").lower()


def variants(product: dict) -> list[dict]:
    """Варианты товара с названием. ЧИСТАЯ."""
    from services import sales_guard
    return [v for v in sales_guard._variants(product) if str(v.get("name") or "").strip()]


def _squash(s: str) -> str:
    return re.sub(r"[^0-9a-zа-яё]+", "", _norm(s))


def pick_variant(product: dict, text: str) -> dict | None:
    """Вариант, который назвал клиент: «40 см», «большую». None — не назвал. ЧИСТАЯ."""
    from services import sales_guard
    low, best = _norm(text), None
    words = re.findall(rf"[{_W}]+", low)
    for v in variants(product):
        name = _norm(str(v["name"])).strip()
        m = re.search(rf"(?<![{_W}]){r'[^0-9a-zа-яё]*'.join(map(re.escape, re.findall(r'[0-9]+|[a-zа-яё]+', name)))}(?![{_W}])", low)
        hit = bool(m and _squash(name))
        if not hit and not re.search(r"\d", name) and len(name) >= 4 and " " not in name:
            hit = any(len(w) >= 4 and sales_guard._same_word(w, name) for w in words)
        if hit and (best is None or len(name) > len(str(best["name"]))):
            best = v
    return best


def _find(product: dict, by_word: set, products: list[dict], low: str) -> tuple[int, int] | None:
    """Где в тексте назван товар: (начало, конец слова). ЧИСТАЯ."""
    from services.bot_sales_persona import _word_in_text
    name = _norm(product.get("name") or "").strip()
    if not name:
        return None
    cands = [name] + ([name[:-1]] if len(name) > 5 else []) + ([name[:-2]] if len(name) > 6 else [])
    for c in cands:
        # С начала слова: «чай» не живёт внутри «случайно».
        m = re.search(rf"(?<![{_W}]){re.escape(c)}[a-zа-яё]*", low)
        if m:
            return m.span()
    if id(product) in by_word:
        w = _word_in_text(product, products, low)
        m = re.search(rf"(?<![{_W}]){re.escape(w)}", low.replace("ё", "е")) if w else None
        if m:
            return m.span()
    return None


def quantity(low: str, start: int, end: int, unit: str = "") -> int | None:
    """Количество рядом с названием товара или None, если его не назвали. ЧИСТАЯ.

    Число должно стоять вплотную: «2 маргариты», «2 большие маргариты»,
    «маргарита x3», «маргариту 2 шт», «эспрессо 2». Телефон, время, цена,
    граммы и сантиметры количеством не считаются — кроме единицы самого
    товара (чай, который продают на «г»)."""
    u = re.escape(_norm(unit).strip().rstrip("."))
    piece = rf"(?:{_PIECES}|{u}\.?)" if u else _PIECES
    before, after = low[max(0, start - 40):start], low[end:end + 30]
    m = re.search(rf"{_NUM}\s*(?:{piece}\s*)?(?:\s{_ADJ})?$", before)
    if not m:
        m = re.match(rf"\s*[:—-]?\s*(?:в\s+количестве\s+)?(?:[xх*×]\s*(\d{{1,4}})(?![\d.,:]*\d)|"
                     rf"(\d{{1,4}})\s*{piece}(?![{_W}])|"
                     rf"(\d{{1,4}})(?=\s*(?:$|[;!?\n]|[.,](?!\d)|и\s|по\s*\d)))", after)
    if m:
        q = int(next(g for g in m.groups() if g))
        return q if 1 <= q <= MAX_QTY else None
    w = _WORD_BEFORE.search(before)
    return _NUMBER_WORDS[w.group(1)] if w else None


def _clause(low: str, start: int, end: int) -> tuple[str, str]:
    """Слова той же части фразы до товара и сразу после него. ЧИСТАЯ."""
    cut = [m.end() for m in _CLAUSE.finditer(low, 0, start)]
    nxt = _CLAUSE.search(low, end)
    return low[(cut[-1] if cut else 0):start], low[end:nxt.start() if nxt else len(low)]


def parse(text: str, products: list[dict]) -> list[dict]:
    """Товары прайса, названные в реплике. ЧИСТАЯ.

    [{product, variant, name, price_cents, qty (None — не назвали), remove, more}].
    Имя с вариантом — «Пицца (40 см)»: две пиццы разного размера — две строки."""
    from services import sales_guard
    low, out = _norm(text), []
    by_word = {id(p) for p in sales_guard._mentioned(products or [], text or "")}
    for p in products or []:
        span = _find(p, by_word, products, low)
        if not span:
            continue
        before, after = _clause(low, *span)
        v = pick_variant(p, before + " " + low[span[0]:span[1]] + " " + after)
        base = (p.get("name") or "").strip()
        price = int((v or p).get("price_cents") or p.get("price_cents") or 0)
        remove = bool(_REMOVE.search(before)) or bool(
            re.match(r"\s*(?:не\s+(?:надо|нужн\w*)|убер(?:и|ите)|удал(?:и|ите))(?![а-яё])", after))
        out.append({"product": base, "variant": (v or {}).get("name"),
                    "name": f"{base} ({v['name']})" if v else base, "price_cents": price,
                    "qty": quantity(low, *span, str(p.get("unit") or "")),
                    "min_qty": max(1, _int(p.get("min_qty"), 1)),
                    "remove": remove, "more": not remove and bool(_MORE.search(before))})
    return out


def _int(v, default: int = 0) -> int:
    try:
        return int(v if v is not None else default)
    except (TypeError, ValueError):
        return default


def line(p: dict, qty: int) -> dict:
    """Строка заказа. `product` — имя в прайсе, когда выбран вариант. ЧИСТАЯ."""
    out = {"name": p["name"], "qty": qty, "price_cents": p["price_cents"]}
    if p.get("variant"):
        out["product"] = p["product"]
    return out


def additions(parsed: list[dict]) -> list[dict]:
    """Строки, которые клиент просит положить в заказ. ЧИСТАЯ."""
    out = []
    for p in parsed:
        if not p["remove"]:
            it = line(p, max(p["qty"] or 1, p["min_qty"]))
            if p["more"]:
                it["_add"] = p["qty"] or 1
            elif p["qty"] is None:
                it["_keep"] = True  # количество не назвали — прежнее в силе
            out.append(it)
    return out


def merge(existing: list[dict], new: list[dict]) -> tuple[list[dict], int]:
    """Слияние строк: последнее названное количество, «ещё одну» — прибавляет. ЧИСТАЯ."""
    by: dict[str, dict] = {}
    # Товар по цене компании (services/sales_group) уже в заказе: «беру кофе»
    # говорит о нём же, а «два кофе» — об одном сверх него.
    grouped = {i.get("product"): _int(i.get("qty"), 1) for i in existing or [] if i.get("group")}
    for it in (existing or []) + (new or []):
        if not it.get("name"):
            continue
        if it["name"] in grouped and not it.get("_add") and not it.get("group") and it["name"] not in by:
            rest = 0 if it.get("_keep") else _int(it.get("qty"), 1) - grouped[it["name"]]
            if rest <= 0:
                continue
            it = {**it, "qty": rest}
        name, old = it["name"], by.get(it["name"])
        qty = _int(it.get("qty"), 1) or 1
        if old and it.get("_add"):
            qty = min(MAX_QTY, old["qty"] + int(it["_add"]))
        elif old and it.get("_keep"):
            qty = old["qty"]
        by[name] = {"name": name, "qty": qty, "price_cents": _int(it.get("price_cents"))}
        if it.get("product"):
            by[name]["product"] = it["product"]
        if it.get("group"):
            by[name]["group"] = it["group"]
    items = list(by.values())
    return items, goods_total(items)


def remove(items: list[dict], removals: list[dict]) -> list[dict]:
    """Убрать названное. С числом («уберите одну колу») — уменьшить. ЧИСТАЯ."""
    out = []
    for it in items or []:
        r = next((r for r in removals if r["name"] == it.get("name") or (
            not r.get("variant") and r["product"] == (it.get("product") or it.get("name")))), None)
        if r is None:
            out.append(it)
        elif r.get("qty") and _int(it.get("qty"), 1) > r["qty"]:
            out.append({**it, "qty": _int(it.get("qty"), 1) - r["qty"]})
    return out


def wants_cancel(text: str) -> bool:
    """Клиент просит отменить заказ. Вопрос («можно отменить?») — модели. ЧИСТАЯ."""
    low = _norm(text)
    if "?" in low or re.search(r"(?<![а-яё])(?:если|почему|зачем|как)(?![а-яё])", low):
        return False
    return bool(_CANCEL.search(low))


def available(product: dict) -> bool:
    """Товар можно продать сейчас. ЧИСТАЯ."""
    if not product.get("in_stock", True):
        return False
    sq = product.get("stock_qty")
    return sq is None or _int(sq) > 0


def fit_stock(items: list[dict], products: list[dict], taken: dict | None = None
              ) -> tuple[list[dict], list[str]]:
    """(строки не больше остатка, что сказать клиенту). ЧИСТАЯ.

    `taken` — что этот заказ уже снял со склада: своё он может держать."""
    left = {str(p.get("name") or "").strip(): _int(p["stock_qty"]) + _int((taken or {}).get(
        str(p.get("name") or "").strip())) for p in products or [] if p.get("stock_qty") is not None}
    out, notes = [], []
    for it in items or []:
        key = it.get("product") or it.get("name")
        qty = _int(it.get("qty"), 1)
        if key in left and qty > left[key]:
            notes.append(f"«{key}» сейчас в наличии только {left[key]}." if left[key] > 0
                         else f"«{key}» сейчас закончился.")
            qty = left[key]
        if key in left:
            left[key] -= max(qty, 0)
        if qty > 0:
            out.append({**it, "qty": qty})
    return out, notes


# ── Деньги ───────────────────────────────────────────────────────────────────

def goods_total(items: list[dict]) -> int:
    return sum(_int(i.get("qty")) * _int(i.get("price_cents")) for i in items or [])


def totals(items: list[dict], persona: dict, *, promo: dict | None = None,
           delivery: dict | None = None, wallet: int = 0) -> dict:
    """{goods, discount, wallet, delivery, total} в центах. ЧИСТАЯ.

    discount — вся скидка вместе с балансом клиента (services/sales_wallet),
    wallet — сколько из неё закрыто балансом.

    Порог промокода сверяется с суммой товаров каждый раз: добавили товар —
    скидка пересчитана, убрали ниже порога — снята. Бесплатная доставка — от
    суммы товаров после скидки."""
    goods = goods_total(items)
    disc = 0
    # Цена компании — уже цена со скидкой до потолка владельца: ни код, ни
    # баланс её не трогают.
    base = goods_total([i for i in items or [] if not i.get("group")])
    if promo and goods >= _int(promo.get("min_total_cents")):
        disc = base * max(0, min(100, _int(promo.get("percent")))) // 100
    from services import sales_wallet
    own = sales_wallet.spendable(wallet, base - disc, persona) if wallet else 0
    disc += own
    ship = _int((delivery or {}).get("price_cents")) if goods else 0
    free = _int(persona.get("free_delivery_threshold"))
    if free > 0 and goods - disc >= free:
        ship = 0
    return {"goods": goods, "discount": disc, "wallet": own, "delivery": ship, "total": goods - disc + ship}


def below_minimum(items: list[dict], persona: dict) -> int:
    """Сколько не хватает до минимальной суммы заказа, 0 — хватает. ЧИСТАЯ."""
    goods = goods_total(items)
    if any(i.get("group") for i in items or []):
        return 0  # цену и условия человеку уже пообещали, когда он вступал в компанию
    return max(0, _int(persona.get("min_order_total")) - goods) if goods else 0


# ── Доставка ─────────────────────────────────────────────────────────────────

def is_pickup(method: dict | None) -> bool:
    return bool(_PICKUP.search(str((method or {}).get("name") or "")))


def choose_delivery(methods: list[dict] | None, text: str, contact: dict) -> dict | None:
    """Способ доставки: названный сейчас, выбранный раньше или единственный. ЧИСТАЯ."""
    from services import sales_guard
    act = [m for m in methods or [] if m.get("is_active", True) and (m.get("name") or "").strip()]
    if not act:
        return None
    named = sales_guard._mentioned(act, text or "")
    if not named and _PICKUP.search(text or ""):
        named = [m for m in act if is_pickup(m)]
    if len(named) == 1:
        return named[0]
    old = (contact.get(DELIVERY_KEY) or {}).get("name") if isinstance(
        contact.get(DELIVERY_KEY), dict) else None
    return next((m for m in act if m["name"] == old), None) or (act[0] if len(act) == 1 else None)


def ask_delivery(methods: list[dict], currency: str, fmt) -> str:
    """Вопрос о способе доставки. ЧИСТАЯ."""
    rows = [f"• {m['name']} — " + (fmt(_int(m.get("price_cents")), currency)
                                   if _int(m.get("price_cents")) else "бесплатно")
            for m in methods or [] if m.get("is_active", True) and m.get("name")]
    return "Как удобнее получить заказ?\n" + "\n".join(rows)


def receipt(order_id: int, items: list[dict], t: dict, delivery: dict | None,
            currency: str, fmt) -> str:
    """Чек клиенту: состав, скидка, доставка, итог. ЧИСТАЯ."""
    rows = [f"Заказ №{int(order_id)}"]
    rows += [f"• {i['name']} ×{_int(i.get('qty'), 1)} — "
             f"{fmt(_int(i.get('qty'), 1) * _int(i.get('price_cents')), currency)}"
             for i in items or [] if i.get("name")]
    own = t.get("wallet") or 0
    if t["discount"] > own:
        rows.append(f"Скидка: −{fmt(t['discount'] - own, currency)}")
    if own:
        rows.append(f"С вашего баланса: −{fmt(own, currency)}")
    if delivery:
        rows.append(f"Доставка ({delivery['name']}): "
                    + (fmt(t["delivery"], currency) if t["delivery"] else "бесплатно"))
    rows.append(f"Итого: {fmt(t['total'], currency)}")
    return "\n".join(rows)


# ── Склад ────────────────────────────────────────────────────────────────────

def _json(v, empty):
    if isinstance(v, str):
        try:
            v = json.loads(v or "null")
        except ValueError:
            v = None
    return v if isinstance(v, type(empty)) else empty


async def sync_stock(pool, order_id: int) -> None:
    """Привести склад к заказу: подтверждён — товар снят, отменён — возвращён.

    Сколько заказ уже снял, помнит он сам (stock_taken), поэтому повтор или
    смена статуса туда-обратно не снимает товар дважды. Меняются только товары,
    у которых владелец указал остаток."""
    async with pool.acquire() as con:
        async with con.transaction():
            o = await con.fetchrow("SELECT persona_id, status, items, stock_taken "
                                   "FROM bot_sales_orders WHERE id=$1 FOR UPDATE", int(order_id))
            if not o or o["persona_id"] is None:
                return
            taken = {k: _int(v) for k, v in _json(o["stock_taken"], {}).items()}
            want: dict[str, int] = {}
            if o["status"] in ("confirmed", "shipping", "done"):
                for it in _json(o["items"], []):
                    key = it.get("product") or it.get("name")
                    if key:
                        want[key] = want.get(key, 0) + _int(it.get("qty"), 1)
            now = {}
            for key in sorted(set(want) | set(taken)):
                cur = await con.fetchrow(
                    "SELECT id, stock_qty FROM bot_sales_products WHERE persona_id=$1 AND name=$2 "
                    "AND stock_qty IS NOT NULL ORDER BY id LIMIT 1 FOR UPDATE", o["persona_id"], key)
                if cur is None:
                    continue
                left = cur["stock_qty"] + taken.get(key, 0)
                now[key] = min(left, want.get(key, 0))
                if now[key] != taken.get(key, 0):
                    await con.execute("UPDATE bot_sales_products SET stock_qty=$2, updated_at=now() "
                                      "WHERE id=$1", cur["id"], left - now[key])
            now = {k: v for k, v in now.items() if v}
            if now != taken:
                await con.execute("UPDATE bot_sales_orders SET stock_taken=$2::jsonb WHERE id=$1",
                                  int(order_id), json.dumps(now, ensure_ascii=False))


async def follow(pool, order_id: int) -> None:
    """Всё, что следует за статусом заказа: склад и кошельки клиентов.

    Порознь: сбой одного не должен оставить без пересчёта другое."""
    from services import sales_wallet
    for step in (sync_stock, sales_wallet.sync):
        try:
            await step(pool, order_id)
        except Exception:
            log.warning("sales_cart: %s не прошёл order=%s", step.__module__, order_id, exc_info=True)


async def promo_of(pool, order: dict) -> dict | None:
    """Промокод заказа. Уже применённый действует, даже если его срок вышел потом."""
    code = (order.get("promo_code") or "").strip()
    if not code or order.get("persona_id") is None:
        return None
    r = await pool.fetchrow("SELECT percent, min_total_cents FROM bot_sales_promos "
                            "WHERE persona_id=$1 AND lower(code)=lower($2) LIMIT 1",
                            order["persona_id"], code)
    return dict(r) if r else None


async def reprice(pool, order: dict, persona: dict, delivery: dict | None) -> dict:
    """Пересчитать сумму заказа по его строкам и записать. Возвращает totals()."""
    items = _json(order.get("items"), [])
    from services import sales_wallet
    t = totals(items, persona, promo=await promo_of(pool, order), delivery=delivery,
               wallet=await sales_wallet.available(pool, order, persona))
    if (t["total"], t["discount"], t["wallet"]) != (
            _int(order.get("total_cents")), _int(order.get("discount_cents")), _int(order.get("wallet_cents"))):
        await pool.execute("UPDATE bot_sales_orders SET total_cents=$2, discount_cents=$3, wallet_cents=$4, "
                           # Прежний счёт больше не годится: по нему заплатили бы старую сумму.
                           "invoice_amount=NULL, updated_at=now() WHERE id=$1", order["id"], t["total"], t["discount"], t["wallet"])
    return t

"""Карта несостоявшегося спроса: чего у владельца просят, а в прайсе нет.

ЗАЧЕМ. Магазин видит только то, что купили. То, что хотели купить и не
смогли, терялось, хотя это самое точное исследование рынка: кто, что, за какую
цену. Здесь просьба клиента, которой нет в прайсе, записывается правилами (без
ИИ). Владелец видит на главном экране продаж «Чего у вас просят» с числом людей
и названной ценой. Клиенту бот предлагает: «напишите «сообщите» — напишу, когда
появится». Пишем потом только тем, кто сам об этом попросил, и один раз.
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

OPT_IN_HOURS = 24
NOTIFY_DAYS = 60
TOP_DAYS = 30

_ASK = re.compile(
    r"(?:\bесть\s+(?:ли\s+)?(?:у\s+вас\s+)?|\bу\s+вас\s+есть\s+|\bпрода[её]те\s+|"
    r"\bхочу\s+(?:заказать\s+|купить\s+)?|\bможно\s+(?:заказать\s+|купить\s+)?|"
    r"\bнужн[аоы]?\s+|\bнужен\s+|\bбудет\s+ли\s+)([^?.!,\n]{3,60})", re.I)
_STOP = {"у", "вас", "есть", "ли", "а", "и", "мне", "пожалуйста", "плиз", "еще", "ещё",
         "какой", "какая", "какие", "нибудь", "что", "то", "в", "на", "для", "с", "по",
         "заказ", "заказать", "купить", "сегодня", "завтра", "сейчас", "доставка", "доставку",
         "оплата", "оплату", "скидка", "скидку", "оператор", "оператора", "человек"}
# Не товар, а действие или условие: «хочу оформить заказ», «можно оплатить картой».
_NOT_GOODS = {"оформ", "узнат", "спрос", "верну", "оплат", "погов", "отмен", "связа", "уточн",
              "получ", "забра", "приех", "прийт", "позво", "перез", "измен", "добав", "карто",
              "карта", "налич", "курье", "самов", "адрес", "время", "време", "скидк", "промо",
              "чек", "счет", "счёт", "помощ", "консу", "менед", "доста", "вас", "тебя", "зака"}
_PRICE = re.compile(r"(?:до|за|около|примерно|максимум)\s*(\d{2,6})(?:[.,]\d{1,2})?\s*"
                    r"(?:грн|₴|руб|₽|\$|usd|eur|€|тг|₸)?", re.I)
_OPT_IN = re.compile(r"^\s*(?:да[,!\s]*)?(?:сообщите|сообщи|напишите|напиши|оповестите|"
                     r"дайте знать|жду)\b", re.I)


def _stems(text: str) -> set[str]:
    words = re.findall(r"[a-zа-яё0-9]+", (text or "").lower())
    return {w[:5] for w in words if len(w) >= 3 and w not in _STOP}


def asked_item(text: str) -> str | None:
    """«А есть овсяный раф?» → «овсяный раф». ЧИСТАЯ."""
    m = _ASK.search(text or "")
    if not m:
        return None
    phrase = re.sub(r"\s+", " ", m.group(1)).strip(" -—:;")
    phrase = re.sub(r"\s+(?:до|за|около|примерно|максимум)\s*\d.*$", "", phrase, flags=re.I)
    st = _stems(phrase)
    if not st or st & _NOT_GOODS:
        return None
    return phrase


def known(phrase: str, products: list[dict]) -> bool:
    """Есть ли такое в прайсе (по основам слов названия). ЧИСТАЯ."""
    want = _stems(phrase)
    for p in products or []:
        if want & _stems(p.get("name") or ""):
            return True
    return False


def norm(phrase: str) -> str:
    return " ".join(sorted(_stems(phrase)))


def price_cents(text: str) -> int | None:
    m = _PRICE.search(text or "")
    return int(m.group(1)) * 100 if m else None


def is_opt_in(text: str) -> bool:
    return bool(_OPT_IN.match(text or "")) and len((text or "").strip()) <= 40


def offer_line(phrase: str) -> str:
    return f"Если хотите, напишите «сообщите», и я напишу вам, когда «{phrase}» появится."


async def note(pool, persona: dict, bot_id: int, chat_id: int, text: str,
               products: list[dict]) -> str | None:
    """Просьба не из прайса → запись и строка-предложение для ответа (или None)."""
    phrase = asked_item(text)
    if not phrase or known(phrase, products):
        return None
    # Маршрут по сети: у владельца есть другая точка, где это есть, — ведём туда.
    try:
        sib = await sibling_offer(pool, persona, phrase)
    except Exception:
        log.debug("sales_demand: соседние точки не прочитаны", exc_info=True)
        sib = None
    if sib:
        return sib
    try:
        await pool.execute(
            "INSERT INTO bot_sales_demand(owner_id, persona_id, bot_id, chat_id, phrase, norm, "
            "price_cents) VALUES($1,$2,$3,$4,$5,$6,$7)",
            int(persona["owner_id"]), int(persona["id"]), int(bot_id), int(chat_id),
            phrase[:120], norm(phrase)[:200], price_cents(text))
    except Exception:
        log.warning("sales_demand: просьба не записана bot=%s", bot_id, exc_info=True)
        return None
    return offer_line(phrase)


def sibling_line(phrase: str, hit: dict) -> str:
    """Строка «это есть в соседней точке». ЧИСТАЯ."""
    price = ""
    if hit.get("price_cents"):
        v = int(hit["price_cents"]) / 100
        price = f" за {v:.0f}" if v == int(v) else f" за {v:.2f}"
        price += f" {hit.get('currency') or ''}".rstrip()
    where = f"«{hit['outlet']}»" + (f": https://t.me/{hit['bot']}" if hit.get("bot") else "")
    return f"«{hit['name']}»{price} есть в нашей точке {where}. Можно оформить там."


async def sibling_offer(pool, persona: dict, phrase: str) -> str | None:
    """Товар есть в другой активной точке того же владельца → строка-переход."""
    rows = await pool.fetch(
        "SELECT pr.name, pr.price_cents, pr.currency, p.name AS outlet, mb.username AS bot "
        "FROM bot_sales_products pr JOIN bot_sales_personas p ON p.id = pr.persona_id "
        "JOIN managed_bots mb ON mb.bot_id = p.bot_id AND mb.is_active "
        "WHERE p.owner_id=$1 AND p.id <> $2 AND p.is_active AND pr.is_active "
        "ORDER BY pr.id LIMIT 500", int(persona["owner_id"]), int(persona["id"]))
    want = _stems(phrase)
    for r in rows:
        if want & _stems(r["name"]):
            return sibling_line(phrase, dict(r))
    return None


async def opt_in(pool, bot_id: int, chat_id: int, text: str) -> str | None:
    """«Сообщите» после нашего предложения → лист ожидания и ответ (или None)."""
    if not is_opt_in(text):
        return None
    phrase = await pool.fetchval(
        "UPDATE bot_sales_demand SET wants_notify=TRUE WHERE id = ("
        " SELECT id FROM bot_sales_demand WHERE bot_id=$1 AND chat_id=$2 AND NOT wants_notify"
        " AND created_at > now() - make_interval(hours => $3) ORDER BY created_at DESC LIMIT 1)"
        " RETURNING phrase", int(bot_id), int(chat_id), OPT_IN_HOURS)
    if not phrase:
        return None
    return f"Записал. Напишу один раз, как только «{phrase}» появится."


async def top(pool, owner_id: int, *, days: int = TOP_DAYS, limit: int = 10) -> list[dict]:
    rows = await pool.fetch(
        "SELECT norm, (array_agg(phrase ORDER BY created_at DESC))[1] AS phrase, "
        "count(DISTINCT chat_id) AS people, "
        "count(DISTINCT chat_id) FILTER (WHERE wants_notify AND notified_at IS NULL) AS waiting, "
        "max(price_cents) AS price_cents FROM bot_sales_demand "
        "WHERE owner_id=$1 AND created_at > now() - make_interval(days => $2) "
        "GROUP BY norm ORDER BY count(DISTINCT chat_id) DESC, max(created_at) DESC LIMIT $3",
        int(owner_id), int(days), int(limit))
    return [{"phrase": r["phrase"], "people": int(r["people"]), "waiting": int(r["waiting"]),
             "price_cents": int(r["price_cents"]) if r["price_cents"] else None} for r in rows]


async def sweep(pool, http, *, limit: int = 200) -> int:
    """Товар появился в прайсе → одно сообщение тем, кто просил сообщить."""
    from services import sales_points
    from services.auto_responder import _deliver_sales_reply
    rows = await pool.fetch(
        "SELECT d.id, d.bot_id, d.persona_id, d.chat_id, d.phrase, mb.token FROM bot_sales_demand d "
        f"JOIN {sales_points.SQL} mb ON mb.bot_id = d.bot_id AND mb.is_active "
        "JOIN bot_sales_personas p ON p.id = d.persona_id AND p.is_active "
        "WHERE d.wants_notify AND d.notified_at IS NULL "
        "AND d.created_at > now() - make_interval(days => $1) ORDER BY d.id LIMIT $2",
        NOTIFY_DAYS, int(limit))
    sent = 0
    cache: dict[int, list[dict]] = {}
    for r in rows:
        pid = int(r["persona_id"])
        if pid not in cache:
            cache[pid] = [dict(x) for x in await pool.fetch(
                "SELECT name FROM bot_sales_products WHERE persona_id=$1 AND is_active", pid)]
        hit = next((p for p in cache[pid] if _stems(r["phrase"]) & _stems(p["name"])), None)
        if not hit:
            continue
        await pool.execute("UPDATE bot_sales_demand SET notified_at=now() WHERE id=$1", r["id"])
        try:
            ok = await _deliver_sales_reply(
                http, sales_points.token_of(r["bot_id"], r["token"]), r["chat_id"],
                f"Появилось: {hit['name']}. Вы просили сообщить. Хотите заказать?")
        except Exception:
            log.warning("sales_demand: сообщение о поступлении %s не ушло", r["id"])
            ok = False
        sent += 1 if ok else 0
    return sent

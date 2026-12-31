"""Поручение покупателя: спрос сам находит продавца (изобретение №4).

Боль. Покупатель не хочет искать — он хочет получить. «Нужен iPhone 15 до
25 000 до пятницы» в маркетплейсе превращается в десяток вкладок и обход
продавцов руками; в мессенджере — в вопрос десяти продавцам и ожидание.

Что делает. Человек один раз говорит боту, что ему нужно, по какому потолку
цены и до какого срока. Дальше сеть сама следит за товарами продавцов,
открывших показ в поиске, и присылает ПЕРВОЕ предложение, которое укладывается
в рамки. Купить или нет, решает человек: мы приносим предложение, а не
оформляем заказ.

Границы, намеренно узкие:
  * пишем ТОЛЬКО тому, кто сам оставил поручение, и только в том боте, где он
    его оставил. Это не рассылка и не поиск покупателей;
  * одно поручение — одно сообщение: нашли и закрыли. Второй раз по тому же
    поручению человека не трогаем, пока он не создаст новое;
  * у поручения есть срок и потолок числа поручений на человека;
  * показываются только товары продавцов, которые сами включили показ в поиске
    (`seller_public.in_search`), активные и в наличии — те же правила, что у
    поиска из любого чата (`services/net_search`).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

#: Сколько живых поручений держит один человек.
MAX_PER_BUYER = 5
#: Как часто обходим поручения.
SWEEP_EVERY_S = 300
#: Сколько поручений берём за один обход.
BATCH = 200
#: Поручение без срока живёт столько дней, потом само гаснет.
DEFAULT_DAYS = 30
#: Сколько слов запроса достаточно, чтобы поручение имело смысл.
MIN_WORDS = 1

ACTIVE, DONE, EXPIRED, CANCELLED = "active", "done", "expired", "cancelled"

STATUS_RU = {
    ACTIVE: "ищем",
    DONE: "нашли",
    EXPIRED: "срок вышел",
    CANCELLED: "снято",
}


def status_ru(code: str) -> str:
    """Состояние поручения по-русски. ЧИСТАЯ."""
    return STATUS_RU.get(str(code or "").strip().lower(), str(code or ""))


def parse_deadline(text: str, *, now: datetime | None = None) -> datetime | None:
    """«до пятницы», «до 20.01», «на неделю» → срок. ЧИСТАЯ, без внешних дат.

    Ничего не поняли — None: поручение проживёт DEFAULT_DAYS и погаснет само.
    Срок понимается щедро: лучше поискать лишний день, чем замолчать раньше,
    чем человек ждал.
    """
    import re
    t = (text or "").lower()
    base = now or datetime.now(timezone.utc)
    days = {"понедельник": 0, "вторник": 1, "сред": 2, "четверг": 3,
            "пятниц": 4, "суббот": 5, "воскресень": 6}
    for name, idx in days.items():
        if "до " + name in t or "к " + name in t:
            ahead = (idx - base.weekday()) % 7 or 7
            return (base + timedelta(days=ahead)).replace(
                hour=23, minute=59, second=0, microsecond=0)
    m = re.search(r"до\s+(\d{1,2})[.\s/](\d{1,2})", t)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        if 1 <= day <= 31 and 1 <= month <= 12:
            year = base.year + (1 if month < base.month else 0)
            try:
                return datetime(year, month, day, 23, 59, tzinfo=timezone.utc)
            except ValueError:
                return None
    m = re.search(r"на\s+(недел|месяц|\d{1,2}\s*дн)", t)
    if m:
        got = m.group(1)
        if got.startswith("недел"):
            return base + timedelta(days=7)
        if got.startswith("месяц"):
            return base + timedelta(days=30)
        num = re.search(r"\d{1,2}", got)
        if num:
            return base + timedelta(days=min(90, int(num.group(0))))
    return None


def understand(text: str, *, now: datetime | None = None) -> dict | None:
    """Слова человека → поручение. ЧИСТАЯ. None — понимать нечего.

    Разбор слов и потолка цены общий с поиском из любого чата, чтобы
    поручение искало ровно то же, что человек нашёл бы сам.
    """
    from services import net_search
    q = net_search.parse(text or "")
    if len(q.get("words") or []) < MIN_WORDS:
        return None
    return {"words": q["words"], "max_price": q.get("max_price"),
            "deadline": parse_deadline(text, now=now),
            "query_text": (text or "").strip()[:300]}


def describe(errand: dict) -> str:
    """Поручение словами человека и его рамками. ЧИСТАЯ."""
    import html
    parts = [html.escape(str(errand.get("query_text") or "").strip()[:200]) or "товар"]
    if errand.get("max_price"):
        parts.append(f"до {int(errand['max_price'])}")
    dl = errand.get("deadline")
    if dl:
        parts.append("до " + dl.strftime("%d.%m"))
    return " · ".join(parts)


async def create(pool, buyer_chat_id: int, text: str, *, bot_id: int | None = None,
                 now: datetime | None = None) -> dict | None:
    """Завести поручение. None — не поняли, что искать, или их уже слишком много."""
    parsed = understand(text, now=now)
    if not parsed:
        return None
    live = await pool.fetchval(
        "SELECT COUNT(*) FROM buyer_errands WHERE buyer_chat_id=$1 AND status=$2",
        int(buyer_chat_id), ACTIVE)
    if int(live or 0) >= MAX_PER_BUYER:
        return None
    row = await pool.fetchrow(
        """INSERT INTO buyer_errands(buyer_chat_id, bot_id, query_text, max_price, deadline)
           VALUES($1,$2,$3,$4,$5)
           RETURNING id, buyer_chat_id, bot_id, query_text, max_price, deadline, status""",
        int(buyer_chat_id), int(bot_id) if bot_id else None,
        parsed["query_text"], parsed["max_price"], parsed["deadline"])
    return dict(row) if row else None


async def mine(pool, buyer_chat_id: int, limit: int = 20) -> list[dict]:
    """Поручения одного человека, свежие сверху."""
    rows = await pool.fetch(
        """SELECT id, query_text, max_price, deadline, status, found_at
             FROM buyer_errands WHERE buyer_chat_id=$1
            ORDER BY id DESC LIMIT $2""", int(buyer_chat_id), int(limit))
    return [dict(r) for r in rows]


async def cancel(pool, errand_id: int, buyer_chat_id: int) -> bool:
    """Снять поручение. Чужое снять нельзя: условие по тому же chat_id."""
    row = await pool.fetchrow(
        """UPDATE buyer_errands SET status=$3, updated_at=now()
            WHERE id=$1 AND buyer_chat_id=$2 AND status=$4 RETURNING id""",
        int(errand_id), int(buyer_chat_id), CANCELLED, ACTIVE)
    return row is not None


async def expire_due(pool, *, now: datetime | None = None) -> int:
    """Погасить поручения, у которых вышел срок. Возвращает число погашенных."""
    moment = now or datetime.now(timezone.utc)
    rows = await pool.fetch(
        """UPDATE buyer_errands SET status=$2, updated_at=now()
            WHERE status=$1
              AND COALESCE(deadline, created_at + ($3 || ' days')::interval) < $4
            RETURNING id""",
        ACTIVE, EXPIRED, str(DEFAULT_DAYS), moment)
    return len(rows or [])


async def due(pool, limit: int = BATCH) -> list[dict]:
    """Живые поручения, которые дольше всех не проверяли."""
    rows = await pool.fetch(
        """SELECT id, buyer_chat_id, bot_id, query_text, max_price, deadline
             FROM buyer_errands WHERE status=$1
            ORDER BY checked_at NULLS FIRST, id LIMIT $2""", ACTIVE, int(limit))
    return [dict(r) for r in rows]


async def match(pool, errand: dict) -> dict | None:
    """Первое предложение сети, которое укладывается в рамки поручения."""
    from services import net_search
    q = net_search.parse(errand.get("query_text") or "")
    if errand.get("max_price") is not None:
        q["max_price"] = int(errand["max_price"])
    if not q.get("words"):
        return None
    found = await net_search.search(pool, q, limit=1)
    return found[0] if found else None


async def mark_checked(pool, errand_id: int) -> None:
    await pool.execute(
        "UPDATE buyer_errands SET checked_at=now() WHERE id=$1", int(errand_id))


async def mark_found(pool, errand_id: int, product_id: int) -> bool:
    """Закрыть поручение найденным предложением. False — его уже закрыли.

    Условие на статус в самой записи: обход может идти в двух процессах, и
    человек не должен получить одно и то же предложение дважды.
    """
    row = await pool.fetchrow(
        """UPDATE buyer_errands
              SET status=$3, found_product=$2, found_at=now(), checked_at=now(),
                  updated_at=now()
            WHERE id=$1 AND status=$4 RETURNING id""",
        int(errand_id), int(product_id), DONE, ACTIVE)
    return row is not None


def offer_text(errand: dict, item: dict) -> str:
    """Сообщение покупателю о находке (HTML). ЧИСТАЯ."""
    import html
    from services.bot_sales_persona import format_price
    price = format_price(int(item.get("price_cents") or 0), item.get("currency") or "USD")
    shop = str(item.get("shop") or item.get("bot_username") or "продавец")
    city = f", {html.escape(str(item['city']))}" if item.get("city") else ""
    return ("🎯 <b>Нашлось по вашему поручению</b>\n"
            f"<i>{describe(errand)}</i>\n\n"
            f"• <b>{html.escape(str(item.get('name') or '')[:60])}</b> — {price}\n"
            f"  {html.escape(shop[:30])}{city}\n\n"
            "Решение за вами: это предложение сети, а не заказ. "
            "Поручение снято — если нужно искать дальше, оставьте новое.")


def offer_buttons(item: dict) -> list[list[dict]]:
    """Кнопка к продавцу. ЧИСТАЯ. Без бота продавца кнопки нет — врать нечем."""
    user = str(item.get("bot_username") or "")
    if not user:
        return []
    shop = str(item.get("shop") or user)[:24]
    return [[{"text": f"Написать: {shop}",
              "url": f"https://t.me/{user}?start=net{item.get('id')}"}]]


async def token_for(pool, bot_id, default: str = "") -> str:
    """Токен бота, в котором человек оставил поручение. Пусто — писать нечем.

    Отвечать должен тот же бот, которому человек написал: ответ из чужого бота
    выглядит как рассылка, даже если человек сам просил найти.
    """
    if not bot_id:
        return default or ""
    try:
        from services.token_vault import decrypt_token
        raw = await pool.fetchval(
            "SELECT token FROM managed_bots "
            " WHERE bot_id=$1 AND is_active AND deleted_at IS NULL", int(bot_id))
        return (decrypt_token(raw) if raw else "") or default or ""
    except Exception:
        log.debug("buyer_errand: токен бота не прочитался bot=%s", bot_id, exc_info=True)
        return default or ""


async def notify(http, token: str, errand: dict, item: dict) -> bool:
    """Отправить находку тому, кто поручение оставил. Никогда не кидает."""
    from services import bot_api
    if not token:
        return False
    buttons = offer_buttons(item)
    try:
        ok, _ = await bot_api.send_message(
            http, token, int(errand["buyer_chat_id"]), offer_text(errand, item),
            reply_markup={"inline_keyboard": buttons} if buttons else None)
        return bool(ok)
    except Exception:
        log.debug("buyer_errand: находка не ушла chat=%s", errand.get("buyer_chat_id"),
                  exc_info=True)
        return False


async def sweep(pool, http, token: str = "", *, now: datetime | None = None) -> dict:
    """Один обход: погасить просроченные, поискать по живым, отправить находки."""
    expired = await expire_due(pool, now=now)
    sent = checked = 0
    for errand in await due(pool):
        checked += 1
        try:
            item = await match(pool, errand)
        except Exception:
            log.warning("buyer_errand: поиск не удался errand=%s", errand.get("id"),
                        exc_info=True)
            continue
        if not item:
            await mark_checked(pool, int(errand["id"]))
            # Поручение без находки — незакрытый спрос сети (services/demand_map).
            try:
                from services import demand_map, net_search
                await demand_map.record_miss(
                    pool, net_search.parse(errand.get("query_text") or "").get("words") or [],
                    errand.get("query_text") or "", source=demand_map.SOURCE_ERRAND)
            except Exception:
                log.debug("buyer_errand: спрос не записан", exc_info=True)
            continue
        # Сначала закрываем поручение, и только закрыв — пишем человеку:
        # потерянная отправка молчалива, а вот второе письмо по одному
        # поручению человек точно заметит.
        if not await mark_found(pool, int(errand["id"]), int(item["id"])):
            continue
        who = await token_for(pool, errand.get("bot_id"), token)
        if await notify(http, who, errand, item):
            sent += 1
    return {"expired": expired, "checked": checked, "sent": sent}


async def run(pool, bot=None) -> None:
    """Фоновый обход поручений."""
    import aiohttp
    log.info("buyer_errand: starting")
    token = str(getattr(bot, "token", "") or "")
    session = None
    try:
        while True:
            try:
                if session is None:
                    session = aiohttp.ClientSession()
                await sweep(pool, session, token)
            except Exception:
                log.exception("buyer_errand: обход не удался")
            await asyncio.sleep(SWEEP_EVERY_S)
    finally:
        if session is not None:
            await session.close()

"""Карта спроса сети: первая продажа в первый день (изобретение №12).

Боль. Новому продавцу нечем зацепиться: прайс есть, покупателей нет. На
маркетплейсах трафик идёт к тем, у кого уже есть история, и новичок уходит,
не дождавшись первой продажи.

Что делает. Сеть каждый день слышит спрос, который НИКТО не закрыл: запросы из
чатов, под которые не нашлось товара, и поручения покупателей без находки.
Такой спрос не принадлежит никому — товара-то нет ни у кого. Раз в сутки
новый продавец получает короткую сводку: что в сети искали и сколько раз.
Сначала — новые продавцы: у старых уже есть входящие.

Границы, намеренно узкие:
  * в карту пишем ТОЛЬКО сам запрос: слова, время, источник. Кто спрашивал — не
    пишем никогда: продавцу незачем знать человека, которому он пока ничем не
    помог, а человек не оставлял свой контакт продавцам;
  * сводка уходит не чаще раза в сутки и только тем, кто сам включил показ
    товаров в поиске сети;
  * счётчик честный: сколько раз искали, столько и пишем, без «лидов» и
    обещаний продаж;
  * сводка — это не заявка: в ней нет ни одного человека, которому надо
    написать. Хочет продавец — добавляет товар, и его найдут обычным поиском.
"""
from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

NEW_SELLER_DAYS = 21     # «новый продавец»: первые три недели
WINDOW_DAYS = 7          # спрос за последнюю неделю
TOP = 7                  # сколько строк в сводке
MIN_ASKS = 2             # о чём спросили однажды — ещё не спрос
SWEEP_EVERY_S = 6 * 3600
SOURCE_SEARCH, SOURCE_ERRAND = "search", "errand"


async def record_miss(pool, words: list[str], query_text: str = "",
                      source: str = SOURCE_SEARCH) -> bool:
    """Запомнить незакрытый спрос. False — записывать нечего."""
    clean = [str(w)[:40] for w in (words or []) if str(w).strip()][:6]
    if not clean:
        return False
    try:
        await pool.execute(
            "INSERT INTO net_demand(words, query_text, source) VALUES($1,$2,$3)",
            clean, str(query_text or "")[:200],
            SOURCE_ERRAND if source == SOURCE_ERRAND else SOURCE_SEARCH)
        return True
    except Exception:
        # Карта спроса — побочная польза: её сбой не должен ломать сам поиск.
        log.debug("demand_map: спрос не записался", exc_info=True)
        return False


async def top_demand(pool, *, days: int = WINDOW_DAYS, limit: int = TOP,
                     min_asks: int = MIN_ASKS) -> list[dict]:
    """Что в сети искали чаще всего и не нашли."""
    rows = await pool.fetch(
        """SELECT w AS word, COUNT(*) AS asks
             FROM net_demand, unnest(words) AS w
            WHERE created_at > now() - ($1 || ' days')::interval
            GROUP BY w HAVING COUNT(*) >= $2
            ORDER BY COUNT(*) DESC, w LIMIT $3""",
        str(int(days)), int(min_asks), int(limit))
    return [{"word": r["word"], "asks": int(r["asks"])} for r in rows]


def digest_text(rows: list[dict], *, days: int = WINDOW_DAYS) -> str:
    """Сводка спроса (HTML). ЧИСТАЯ. Пусто — сводки нет."""
    if not rows:
        return ""
    out = [f"📈 <b>Что искали в сети за {int(days)} дн. и не нашли</b>", ""]
    for r in rows:
        out.append(f"• {html.escape(str(r['word'])[:40])} — {int(r['asks'])} раз")
    out += ["",
            "Это запросы людей, под которые в сети нет товара ни у кого. "
            "Есть такое у вас? Добавьте в прайс — и вас найдут обычным поиском.",
            "",
            "Людей здесь нет намеренно: они не оставляли свои контакты продавцам."]
    return "\n".join(out)


async def new_sellers(pool, limit: int = 200) -> list[dict]:
    """Продавцы первых недель, сами включившие показ в поиске."""
    rows = await pool.fetch(
        """SELECT s.owner_id, MIN(b.bot_id) AS bot_id
             FROM seller_public s
             JOIN bot_sales_personas p ON p.owner_id = s.owner_id AND p.bot_id IS NOT NULL
             JOIN managed_bots b ON b.bot_id = p.bot_id AND b.is_active
            WHERE s.in_search
              AND p.created_at > now() - ($1 || ' days')::interval
            GROUP BY s.owner_id LIMIT $2""",
        str(int(NEW_SELLER_DAYS)), int(limit))
    return [dict(r) for r in rows]


async def due_for_digest(pool, owner_id: int) -> bool:
    last = await pool.fetchval(
        "SELECT sent_at FROM net_demand_digests WHERE owner_id=$1", int(owner_id))
    if last is None:
        return True
    gap = await pool.fetchval(
        "SELECT $1::timestamptz < now() - interval '1 day'", last)
    return bool(gap)


async def mark_sent(pool, owner_id: int) -> None:
    await pool.execute(
        """INSERT INTO net_demand_digests(owner_id, sent_at, sent_count)
           VALUES($1, now(), 1)
           ON CONFLICT (owner_id) DO UPDATE SET sent_at=now(),
                sent_count=net_demand_digests.sent_count + 1""",
        int(owner_id))


async def sweep(pool, http, token: str = "") -> dict:
    """Разослать сводку спроса новым продавцам — не чаще раза в сутки."""
    from services import bot_api
    rows = await top_demand(pool)
    text = digest_text(rows)
    if not text:
        return {"sellers": 0, "sent": 0}
    sellers = await new_sellers(pool)
    sent = 0
    for s in sellers:
        owner = int(s["owner_id"])
        if not await due_for_digest(pool, owner):
            continue
        who = token
        try:
            from services.token_vault import decrypt_token
            raw = await pool.fetchval(
                "SELECT token FROM managed_bots WHERE bot_id=$1 AND is_active", s.get("bot_id"))
            who = (decrypt_token(raw) if raw else "") or token
        except Exception:
            log.debug("demand_map: токен бота не прочитался owner=%s", owner, exc_info=True)
        if not who:
            continue
        try:
            ok, _ = await bot_api.send_message(http, who, owner, text)
        except Exception:
            log.debug("demand_map: сводка не ушла owner=%s", owner, exc_info=True)
            ok = False
        if ok:
            await mark_sent(pool, owner)
            sent += 1
    return {"sellers": len(sellers), "sent": sent}


async def run(pool, bot=None) -> None:
    """Фоновая рассылка сводки спроса новым продавцам."""
    import asyncio

    import aiohttp
    log.info("demand_map: starting")
    token = str(getattr(bot, "token", "") or "")
    session = None
    try:
        while True:
            try:
                if session is None:
                    session = aiohttp.ClientSession()
                await sweep(pool, session, token)
            except Exception:
                log.exception("demand_map: обход не удался")
            await asyncio.sleep(SWEEP_EVERY_S)
    finally:
        if session is not None:
            await session.close()

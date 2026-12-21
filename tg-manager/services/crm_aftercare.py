"""После покупки: спросить, как покупка, попросить отзыв у всех и вовремя
заметить недовольного клиента.

ЗАЧЕМ. После выигрыша сделки CRM замолкала. А первые дни после покупки
решают, будет ли второй заказ и какой отзыв появится: вопрос «всё ли
подошло?» на третий день и просьба об отзыве через неделю стоят минуту,
а недовольный клиент, которому ответили в тот же час, часто остаётся.

ПРАВИЛА.
* Покупки — те же, что у повторных продаж (services/crm_repeat): заказы
  бота-продавца и настоящие выигрыши в CRM. Считается последняя покупка.
* «Спросить, как покупка» — с 3-го по 10-й день, «Попросить отзыв» —
  с 7-го по 21-й. Каждое — одной строкой утреннего плана, один раз на
  покупку (crm_aftercare_marks), и только если после покупки бизнес клиенту
  ещё не писал (релей и Хранилище).
* Отзыв просим у ВСЕХ покупателей, без отбора по настроению: отбирать только
  довольных нечестно. Недовольному сначала — разобраться.
* Недовольный тон — по словам в сообщениях клиента (без ИИ: «не работает»,
  «брак», «верните деньги»…), в течение 45 дней после покупки. Владельцу —
  одно сообщение на сообщение клиента, с учётом тихих часов, и строка в
  утреннем плане. Выключить — кнопкой в сообщении.
* ИИ здесь не вызывается: только правила и SQL.
* Клиенту отсюда не уходит ничего: черновики в карточке, отправляет человек.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from services.crm_repeat import PURCHASES_SQL

log = logging.getLogger(__name__)

CHECK_FROM, CHECK_TO = 3, 10
REVIEW_FROM, REVIEW_TO = 7, 21
UNHAPPY_DAYS = 45
SWEEP_EVERY_S = 300.0
FRESH_MIN = 30          # сообщения клиента свежее этого проверяет фоновый обход
PREF = "lead_reminder"
QUOTE_MAX = 160
_OWN_SOURCES = ("bot", "relay", "vault")

_UNHAPPY = re.compile(
    r"не работает\b|не включается|сломал|слома[лн]|\bбрак|испорч|верните|вернуть деньги|"
    r"возврат|жалоб|разочаров|недовол|ужасн|кошмар|отвратит|обман|\bразвод\b|мошенн|"
    r"не пришл|не доставил|так и не\b|до сих пор не|где мой заказ|где заказ|"
    r"не тот (размер|цвет|товар)|не подош|плохое качеств|некачеств|не рекоменд|"
    r"больше не (буду|закаж|куплю)|хамств|нагруб|грубо\b")

_NAME = ("COALESCE(NULLIF(TRIM(COALESCE(uc.first_name,'') || ' ' || COALESCE(uc.last_name,'')), ''), "
         "'@' || NULLIF(uc.username, ''), 'без имени')")

# Последняя покупка каждого клиента владельца за 3 недели.
_RECENT_BUYERS_SQL = (
    "SELECT p.contact_id::text AS contact_id, MAX(p.at) AS at, uc.telegram_user_id, "
    + _NAME + " AS name FROM (" + PURCHASES_SQL + ") p "
    "JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = $1 "
    "GROUP BY p.contact_id, uc.telegram_user_id, uc.first_name, uc.last_name, uc.username "
    "HAVING MAX(p.at) > NOW() - INTERVAL '22 days' AND MAX(p.at) < NOW() - INTERVAL '3 days' "
    "ORDER BY MAX(p.at) LIMIT 200")

# Последняя покупка одного клиента (по Telegram или по карточке) за 45 дней.
_BUYER_SQL = (
    "SELECT p.contact_id::text AS contact_id, MAX(p.at) AS at, " + _NAME + " AS name "
    "FROM (" + PURCHASES_SQL + ") p "
    "JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = $1 "
    "WHERE uc.telegram_user_id = $2 OR uc.id::text = $3 "
    "GROUP BY p.contact_id, uc.first_name, uc.last_name, uc.username "
    "HAVING MAX(p.at) > NOW() - INTERVAL '45 days' ORDER BY MAX(p.at) DESC LIMIT 1")

# Кому бизнес писал сам (релей бота, Хранилище) позже заданного времени.
_WROTE_SQL = """
SELECT u.tg FROM unnest($2::bigint[], $3::timestamptz[]) AS u(tg, since)
 WHERE EXISTS (SELECT 1 FROM relay_messages m
                 JOIN relay_sessions s ON s.id = m.session_id
                 JOIN managed_bots b ON b.bot_id = s.bot_id
                WHERE b.added_by = $1 AND s.user_id = u.tg AND m.direction = 'out'
                  AND m.created_at > u.since)
    OR EXISTS (SELECT 1 FROM vault_messages v
                WHERE v.owner_id = $1 AND v.chat_id = u.tg AND v.direction = 'out'
                  AND NOT v.is_deleted AND COALESCE(v.msg_date, v.created_at) > u.since)
"""

# Кто из людей писал бизнесу за последние FRESH_MIN минут.
_FRESH_SQL = """
SELECT DISTINCT x.owner_id, x.tg FROM (
    SELECT b.added_by AS owner_id, s.user_id AS tg
      FROM relay_messages m
      JOIN relay_sessions s ON s.id = m.session_id
      JOIN managed_bots b ON b.bot_id = s.bot_id
     WHERE m.direction = 'in' AND m.created_at > NOW() - INTERVAL '30 minutes'
    UNION
    SELECT v.owner_id, v.chat_id FROM vault_messages v
     WHERE v.direction = 'in' AND v.chat_id > 0 AND NOT v.is_deleted
       AND COALESCE(v.msg_date, v.created_at) > NOW() - INTERVAL '30 minutes'
    UNION
    SELECT d.owner_id, d.customer_chat_id FROM bot_sales_dialogs d
     WHERE d.last_at > NOW() - INTERVAL '30 minutes'
) x
WHERE x.owner_id IS NOT NULL AND x.tg > 0
LIMIT 300
"""

_CLAIM_SQL = (
    "INSERT INTO crm_aftercare_marks (owner_id, contact_id, kind, ref, quote) "
    "VALUES ($1, $2::uuid, $3, $4, $5) ON CONFLICT DO NOTHING RETURNING 1")


def _utc(at) -> Optional[datetime]:
    if at is None:
        return None
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError:
            return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def unhappy(text: Optional[str]) -> Optional[str]:
    """Цитата из сообщения, если клиент похоже недоволен; None — нет. ЧИСТАЯ."""
    t = " ".join(str(text or "").split())
    if not t or not _UNHAPPY.search(t.lower().replace("ё", "е")):
        return None
    return t if len(t) <= QUOTE_MAX else t[:QUOTE_MAX - 1].rstrip() + "…"


def days_since(at, now: datetime) -> Optional[int]:
    t = _utc(at)
    return None if t is None else int((now - t).total_seconds() // 86400)


def phase(days: Optional[int]) -> Optional[str]:
    """Что уместно по возрасту покупки для карточки: 'check', 'review' или None. ЧИСТАЯ."""
    if days is None:
        return None
    if CHECK_FROM <= days < REVIEW_FROM:
        return "check"
    if REVIEW_FROM <= days <= REVIEW_TO:
        return "review"
    return None


def _hello(name: str) -> str:
    return f"{name}, здравствуйте!" if name else "Здравствуйте!"


def draft(kind: str, name: str = "", link: str = "") -> str:
    """Черновик клиенту. ЧИСТАЯ: отправляет человек.

    link — личная ссылка клиента для друзей (services/crm_word_of_mouth),
    только в просьбе об отзыве."""
    if kind == "unhappy":
        return (f"{_hello(name)} Вижу, что что-то пошло не так, мне очень жаль. "
                "Расскажите, пожалуйста, подробнее — разберусь лично и предложу решение.")
    if kind == "review":
        text = (f"{_hello(name)} Если найдётся минута, напишите пару слов о покупке. "
                "Нам важно любое мнение — и хорошее, и критика.")
        if link:
            text += f" А если захотите посоветовать нас друзьям, вот ссылка: {link}"
        return text
    return (f"{_hello(name)} Как вам покупка, всё подошло? "
            "Если нужна помощь или что-то не так — напишите, разберусь.")


def unhappy_text(name: str, quote: str) -> str:
    """Сообщение владельцу. ЧИСТАЯ."""
    return ("😟 <b>Похоже, клиент недоволен</b>\n"
            f"{html.escape(name or 'Клиент')} после покупки пишет: «{html.escape(quote)}»\n"
            "Лучше ответить лично и сегодня: так недовольство чаще заканчивается вторым заказом, "
            "а не плохим отзывом.")


async def _wrote_after(pool, owner_id: int, pairs: list[tuple[int, datetime]]) -> set[int]:
    if not pairs:
        return set()
    rows = await pool.fetch(_WROTE_SQL, int(owner_id), [tg for tg, _ in pairs],
                            [since for _, since in pairs])
    return {int(r["tg"]) for r in rows}


async def due(pool, owner_id: int, now: Optional[datetime] = None) -> dict:
    """Для утреннего плана: {'check': [...], 'review': [...], 'unhappy': [...]}.

    Элемент: {contact_id, name, ref}. Отметить показанное — mark_shown()
    после того, как план принят в доставку."""
    now = now or datetime.now(timezone.utc)
    out: dict = {"check": [], "review": [], "unhappy": []}
    rows = [dict(r) for r in await pool.fetch(_RECENT_BUYERS_SQL, int(owner_id))]
    if rows:
        shown = {(r["contact_id"], r["kind"], r["ref"]) for r in await pool.fetch(
            "SELECT contact_id::text AS contact_id, kind, ref FROM crm_aftercare_marks "
            "WHERE owner_id = $1 AND kind IN ('check', 'review') AND contact_id = ANY($2::uuid[])",
            int(owner_id), [r["contact_id"] for r in rows])}
        for kind, lo, hi, quiet in (("check", CHECK_FROM, CHECK_TO, 2), ("review", REVIEW_FROM, REVIEW_TO, 6)):
            cand = []
            for r in rows:
                d = days_since(r["at"], now)
                ref = _utc(r["at"]).date().isoformat()
                if d is not None and lo <= d <= hi and (r["contact_id"], kind, ref) not in shown:
                    cand.append({**r, "ref": ref})
            wrote = await _wrote_after(pool, owner_id, [
                (int(c["telegram_user_id"]), _utc(c["at"]) + timedelta(days=quiet))
                for c in cand if c.get("telegram_user_id")])
            out[kind] = [{"contact_id": c["contact_id"], "name": c["name"], "ref": c["ref"]}
                         for c in cand if int(c.get("telegram_user_id") or 0) not in wrote]
    out["unhappy"] = [{"contact_id": str(r["contact_id"]), "name": r["name"]} for r in await pool.fetch(
        "SELECT DISTINCT ON (m.contact_id) m.contact_id, " + _NAME + " AS name "
        "FROM crm_aftercare_marks m JOIN unified_contacts uc ON uc.id = m.contact_id AND uc.owner_id = m.owner_id "
        "WHERE m.owner_id = $1 AND m.kind = 'unhappy' AND m.created_at > NOW() - INTERVAL '1 day' "
        "ORDER BY m.contact_id, m.created_at DESC LIMIT 50", int(owner_id))]
    return out


async def mark_shown(pool, owner_id: int, data: dict) -> None:
    """Отметить показанные в плане «спросить» и «отзыв»: второй раз не покажем."""
    for kind in ("check", "review"):
        for x in data.get(kind) or []:
            try:
                await pool.execute(_CLAIM_SQL, int(owner_id), x["contact_id"], kind, x["ref"], None)
            except Exception:
                log.warning("crm_aftercare: отметку owner=%s не поставить", owner_id, exc_info=True)


def for_messages(purchase_at, msgs: list[dict], now: datetime) -> Optional[dict]:
    """Шаг после покупки по переписке клиента. ЧИСТАЯ.

    {'kind': 'unhappy'|'check'|'review', 'days', 'quote'?}; None — нечего."""
    bought = _utc(purchase_at)
    if bought is None:
        return None
    days = days_since(bought, now)
    own = [m for m in msgs if m.get("source") in _OWN_SOURCES and (_utc(m.get("at")) or bought) >= bought]
    last_out = max((_utc(m.get("at")) for m in own if m.get("direction") == "out"
                    and m.get("source") != "bot"), default=None)
    if days is not None and days <= UNHAPPY_DAYS:
        for m in reversed(own):
            if m.get("direction") != "in":
                continue
            at = _utc(m.get("at"))
            if last_out and at and at <= last_out:
                break
            q = unhappy(m.get("text"))
            if q:
                return {"kind": "unhappy", "days": days, "quote": q}
    kind = phase(days)
    if not kind:
        return None
    since = bought + timedelta(days=2 if kind == "check" else 6)
    if last_out and last_out > since:
        return None
    return {"kind": kind, "days": days}


async def for_contact(pool, owner_id: int, contact_id: str, telegram_user_id: Optional[int],
                      msgs: list[dict], now: Optional[datetime] = None) -> Optional[dict]:
    """Шаг после покупки для карточки клиента (services/crm_next_step)."""
    now = now or datetime.now(timezone.utc)
    row = await pool.fetchrow(_BUYER_SQL, int(owner_id), int(telegram_user_id or 0), str(contact_id))
    if not row:
        return None
    out = for_messages(row["at"], msgs, now)
    if out and out.get("kind") == "review" and telegram_user_id:
        try:
            from services import crm_word_of_mouth
            out["link"] = await crm_word_of_mouth.link_for(pool, owner_id, telegram_user_id)
        except Exception:
            log.debug("crm_aftercare: ссылка для друзей недоступна", exc_info=True)
    return out


def _markup():
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    rows = []
    try:
        from config import MINI_APP_URL
        from bot.handlers.botmother_menu import _valid_mini_app_url
        url = _valid_mini_app_url((MINI_APP_URL or "").split("#")[0])
        if url:
            rows.append([InlineKeyboardButton(text="📥 Открыть входящие",
                                              web_app=WebAppInfo(url=url + "#inbox"))])
    except Exception:
        log.debug("crm_aftercare: кнопка входящих недоступна", exc_info=True)
    rows.append([InlineKeyboardButton(text="Не присылать такие", callback_data="crmplan:sadoff")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _alert_on(pool, owner_id: int) -> bool:
    try:
        v = await pool.fetchval("SELECT unhappy_alert FROM crm_settings WHERE owner_id = $1", int(owner_id))
    except Exception:
        return True
    return v is None or bool(v)


async def check_client(pool, owner_id: int, tg: int, now: Optional[datetime] = None) -> bool:
    """Свежие сообщения одного клиента: недоволен ли после покупки. True — владельцу ушло сообщение."""
    from services import notify_outbox, quiet_hours, unified_inbox

    now = now or datetime.now(timezone.utc)
    buyer = await pool.fetchrow(_BUYER_SQL, int(owner_id), int(tg), "")
    if not buyer:
        return False
    bought = _utc(buyer["at"])
    fresh_from = max(bought, now - timedelta(minutes=FRESH_MIN))
    thread = await unified_inbox.get_thread(pool, owner_id, int(tg), limit=30)
    found = None
    for m in thread.get("messages") or []:
        at = _utc(m.get("at"))
        if (m.get("source") in _OWN_SOURCES and m.get("direction") == "in"
                and at and at >= fresh_from):
            q = unhappy(m.get("text"))
            if q:
                found = (at, q)
    if not found:
        return False
    at, quote = found
    claimed = await pool.fetchval(_CLAIM_SQL, int(owner_id), buyer["contact_id"], "unhappy",
                                  at.isoformat(), quote)
    if not claimed or not await _alert_on(pool, owner_id):
        return False
    # Тихие часы: не будим. Клиент всё равно попадёт в утренний план.
    if await quiet_hours.should_hold(pool, int(owner_id), PREF):
        return False
    return bool(await notify_outbox.enqueue(pool, int(owner_id), PREF,
                                            unhappy_text(buyer["name"], quote), _markup()))


async def sweep(pool) -> int:
    """Один фоновый обход: сколько сообщений о недовольных ушло."""
    sent = 0
    for r in await pool.fetch(_FRESH_SQL):
        try:
            if await check_client(pool, int(r["owner_id"]), int(r["tg"])):
                sent += 1
        except Exception:
            log.warning("crm_aftercare: клиента owner=%s не проверить", r["owner_id"], exc_info=True)
    if sent:
        log.info("crm_aftercare: сообщений о недовольных %s", sent)
    return sent


async def set_alert(pool, owner_id: int, enabled: bool) -> None:
    await pool.execute(
        "INSERT INTO crm_settings (owner_id, unhappy_alert) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET unhappy_alert = EXCLUDED.unhappy_alert",
        int(owner_id), bool(enabled))


async def run(pool, bot=None) -> None:
    log.info("crm_aftercare: starting")
    while True:
        try:
            await sweep(pool)
        except Exception:
            log.exception("crm_aftercare: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)

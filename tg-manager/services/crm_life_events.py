"""Жизненные поводы: день рождения или годовщина, которые клиент назвал сам.

ЗАЧЕМ. Клиент пишет «у меня день рождения 12 марта, хочу себе подарок», и
через год об этом никто не помнит. Здесь такие даты из сообщений клиента
записываются, а за несколько дней до даты утренний план предлагает
поздравить его, с черновиком в карточке.

ПРАВИЛА.
* Только то, что клиент сказал о себе сам, в своей переписке с бизнесом
  (бот, релей, Хранилище): «у меня», «мой», «я родился» рядом с датой.
  О других людях и догадки — нет.
* Без ИИ: слова и дата в одном сообщении.
* Утренний план — за DAYS_BEFORE дней и до самой даты, один раз в год.
* Клиенту ничего не уходит: черновик отправляет человек.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger(__name__)

DAYS_BEFORE = 3
SWEEP_EVERY_S = 600.0
QUOTE_MAX = 160
_OWN = ("bot", "relay", "vault")
_MONTHS = ("январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август",
           "сентябр", "октябр", "ноябр", "декабр")
_MONTH_RE = r"(январ[яь]|феврал[яь]|марта?|апрел[яь]|ма[яй]|июн[яь]|июл[яь]|августа?|сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])"
_DATE_WORDS = re.compile(r"\b(\d{1,2})\s+" + _MONTH_RE + r"\b")
_DATE_NUM = re.compile(r"\b(\d{1,2})[./](\d{1,2})(?![./]?\d{3,})")
_SELF = re.compile(r"\bу меня\b|\bмой\b|\bмоя\b|\bмоё\b|\bмое\b|\bя родил|\bнаш[аеи]? (годовщин|свадьб)")
_OTHERS = re.compile(r"\bу (мам|пап|муж|жен|сын|доч|друг|подруг|брат|сестр|бабушк|дедушк|коллег|"
                     r"начальни|ребенк|детей|внук|внучк|свекр|тещ|тест)")
_KINDS = (("birthday", re.compile(r"день рождени|днюх|\bдр\b|родил(ся|ась)")),
          ("anniversary", re.compile(r"годовщин|годовщина свадьбы|юбилей свадьбы")))


def _month(word: str) -> int:
    w = word.lower()
    if w.startswith("ма") and not w.startswith("март"):
        return 5
    for i, stem in enumerate(_MONTHS, 1):
        if stem != "ма" and w.startswith(stem):
            return i
    return 0


def parse(text: Optional[str]) -> list[dict]:
    """[{kind, month, day, quote}] из сообщения клиента о себе. ЧИСТАЯ."""
    t = " ".join(str(text or "").split())
    low = t.lower().replace("ё", "е")
    if not _SELF.search(low) or _OTHERS.search(low):
        return []
    m = _DATE_WORDS.search(low)
    if m:
        day, month = int(m.group(1)), _month(m.group(2))
    else:
        n = _DATE_NUM.search(low)
        if not n:
            return []
        day, month = int(n.group(1)), int(n.group(2))
    try:
        date(2024, month, day)  # високосный год: 29 февраля допустимо
    except ValueError:
        return []
    quote = t if len(t) <= QUOTE_MAX else t[:QUOTE_MAX - 1].rstrip() + "…"
    return [{"kind": k, "month": month, "day": day, "quote": quote}
            for k, rx in _KINDS if rx.search(low)][:1]


def next_date(month: int, day: int, today: date) -> date:
    """Ближайшая дата повода не раньше сегодня. ЧИСТАЯ."""
    for year in (today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:          # 29 февраля в невисокосный год — 28-е
            d = date(year, month, 28)
        if d >= today:
            return d
    return date(today.year + 1, month, min(day, 28))


def draft(kind: str, name: str) -> str:
    """Черновик поздравления. ЧИСТАЯ: отправляет человек."""
    who = f"{name}, " if name else ""
    if kind == "anniversary":
        return f"{who}поздравляем с годовщиной! Пусть всё у вас будет хорошо."
    return f"{who}с днём рождения! Желаем радости и всего самого доброго."


def label(kind: str) -> str:
    return "годовщина" if kind == "anniversary" else "день рождения"


async def due(pool, owner_id: int, today: date) -> list[dict]:
    """Поводы на ближайшие дни, ещё не показанные в этом году."""
    rows = await pool.fetch(
        "SELECT e.contact_id::text AS contact_id, e.kind, e.month, e.day, e.noted_year, "
        "COALESCE(NULLIF(TRIM(COALESCE(uc.first_name,'') || ' ' || COALESCE(uc.last_name,'')), ''), "
        "'@' || NULLIF(uc.username, ''), 'без имени') AS name "
        "FROM crm_life_events e JOIN unified_contacts uc ON uc.id = e.contact_id AND uc.owner_id = e.owner_id "
        "WHERE e.owner_id = $1", int(owner_id))
    out = []
    for r in rows:
        d = next_date(int(r["month"]), int(r["day"]), today)
        if (d - today).days <= DAYS_BEFORE and (r["noted_year"] or 0) < d.year:
            out.append({**dict(r), "date": d})
    return sorted(out, key=lambda x: x["date"])


async def mark_noted(pool, owner_id: int, items: list[dict]) -> None:
    for x in items:
        await pool.execute(
            "UPDATE crm_life_events SET noted_year = $4 WHERE owner_id = $1 AND contact_id = $2::uuid AND kind = $3",
            int(owner_id), x["contact_id"], x["kind"], x["date"].year)


async def for_contact(pool, owner_id: int, contact_id: str, today: date) -> Optional[dict]:
    """Ближайший повод клиента в окне DAYS_BEFORE дней — для карточки."""
    for r in await pool.fetch(
            "SELECT kind, month, day FROM crm_life_events WHERE owner_id = $1 AND contact_id = $2::uuid",
            int(owner_id), str(contact_id)):
        d = next_date(int(r["month"]), int(r["day"]), today)
        if (d - today).days <= DAYS_BEFORE:
            return {"kind": r["kind"], "date": d, "days": (d - today).days}
    return None


_UPSERT_SQL = (
    "INSERT INTO crm_life_events (owner_id, contact_id, kind, month, day, quote) "
    "VALUES ($1, $2::uuid, $3, $4, $5, $6) ON CONFLICT (owner_id, contact_id, kind) DO UPDATE "
    "SET month = EXCLUDED.month, day = EXCLUDED.day, quote = EXCLUDED.quote")


async def sweep(pool) -> int:
    """Свежие сообщения клиентов: записать названные даты. Сколько записано."""
    from services import unified_inbox
    from services.crm_aftercare import _FRESH_SQL

    since = datetime.now(timezone.utc) - timedelta(minutes=30)
    found = 0
    for r in await pool.fetch(_FRESH_SQL):
        owner, tg = int(r["owner_id"]), int(r["tg"])
        try:
            cid = await pool.fetchval(
                "SELECT id::text FROM unified_contacts WHERE owner_id = $1 AND telegram_user_id = $2 LIMIT 1",
                owner, tg)
            if not cid:
                continue
            thread = await unified_inbox.get_thread(pool, owner, tg, limit=15)
            for m in thread.get("messages") or []:
                if m.get("source") not in _OWN or m.get("direction") != "in":
                    continue
                at = m.get("at")
                try:
                    at = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
                except ValueError:
                    continue
                if (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) < since:
                    continue
                for e in parse(m.get("text")):
                    await pool.execute(_UPSERT_SQL, owner, cid, e["kind"], e["month"], e["day"], e["quote"])
                    found += 1
        except Exception:
            log.warning("crm_life_events: клиента owner=%s не разобрать", owner, exc_info=True)
    return found


async def run(pool, bot=None) -> None:
    import asyncio
    log.info("crm_life_events: starting")
    while True:
        try:
            await sweep(pool)
        except Exception:
            log.exception("crm_life_events: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)

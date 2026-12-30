"""Изобретение №19 «Сначала самые дорогие минуты».

Очередь диалогов, которые ждут человека, идёт НЕ по времени прихода, а по
деньгам, которые сгорают с каждой следующей минутой ожидания:

    сгорит за минуту = оценка заказа × (шанс сейчас − шанс через минуту)

Шанс — доля клиентов, которые ещё отвечают после ожидания t минут. Кривая
``_CHANCE`` опирается на общий факт отрасли: ответ в первые минуты закрывает
кратно больше заявок, чем ответ через час, а после суток кривая почти ровная.
Это ОЦЕНКА, и текст очереди говорит об этом прямо: «оценка», а не «прогноз».

Честность важнее красоты числа:

* сумма берётся из живой заявки клиента (``bot_sales_orders``), если она есть;
  иначе — средний заказ этого владельца за 90 дней, и в строке стоит «по
  среднему заказу»; если нет и его — строка говорит «сумма неизвестна» и
  уходит в конец своей валюты, а не придумывает число;
* **суммы складываются по валютам**: диалоги в разных валютах не сравниваются
  между собой и выводятся отдельными блоками. Общего «итого» нет;
* в очередь попадает только диалог, где последним говорил клиент. Если человек
  уже ответил, деньги не горят и строки нет.

Очередь ничего не пишет в базу и никому не пишет сама: это экран для человека
(`/queue`). Напоминание владельцу шлёт ``sweep`` — не чаще одного раза в час на
владельца; когда напомнили, помнит база (``platform_settings``, ключ
``money_queue_ping:<owner_id>``), а не процесс, поэтому перезапуск и вторая
реплика лишнего напоминания не присылают.
"""
from __future__ import annotations

import logging
import math
import time
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

# Кривая «шанс, что клиент ещё купит» по минутам ожидания.
_CHANCE: tuple[tuple[float, float], ...] = (
    (0.0, 1.00),
    (1.0, 0.97),
    (5.0, 0.85),
    (15.0, 0.62),
    (30.0, 0.45),
    (60.0, 0.30),
    (180.0, 0.17),
    (720.0, 0.10),
    (1440.0, 0.06),
)
CHANCE_FLOOR = 0.05          # ниже не опускаемся: клиент может вернуться сам
MIN_MINUTES = 2.0            # первые две минуты — это не очередь, это работа
TOP = 10                     # столько строк показываем человеку
AVG_DAYS = 90                # по скольким дням считаем средний заказ
PING_EVERY_S = 3600          # не чаще раза в час на владельца
PING_MIN_CENTS = 1000        # меньше 10 единиц валюты за минуту — не будим
SWEEP_EVERY_S = 300

PING_KEY = "money_queue_ping:%s"


def chance_left(minutes: float) -> float:
    """Доля клиентов, которые ещё отвечают после ``minutes`` ожидания."""
    m = max(0.0, float(minutes or 0.0))
    if m >= _CHANCE[-1][0]:
        return CHANCE_FLOOR + (_CHANCE[-1][1] - CHANCE_FLOOR) * 0.5 ** ((m - _CHANCE[-1][0]) / 1440.0)
    prev_x, prev_y = _CHANCE[0]
    for x, y in _CHANCE[1:]:
        if m <= x:
            # линейно по log(1+минуты): в первые минуты кривая падает резче
            lo, hi = math.log1p(prev_x), math.log1p(x)
            k = 0.0 if hi <= lo else (math.log1p(m) - lo) / (hi - lo)
            return prev_y + (y - prev_y) * k
        prev_x, prev_y = x, y
    return CHANCE_FLOOR


def burn_cents(value_cents: int, minutes: float, span: float = 1.0) -> int:
    """Сколько сгорит за следующие ``span`` минут при оценке заказа ``value_cents``."""
    v = max(0, int(value_cents or 0))
    if not v:
        return 0
    drop = chance_left(minutes) - chance_left(minutes + max(0.0, float(span)))
    return max(0, int(round(v * max(0.0, drop))))


def minutes_waiting(last_at: Any, now: Any) -> float:
    """Сколько минут клиент ждёт. Без даты — ноль, а не выдуманное число."""
    try:
        return max(0.0, (now - last_at).total_seconds() / 60.0)
    except (TypeError, AttributeError):
        return 0.0


def client_spoke_last(history: Any) -> bool:
    """Последним в диалоге говорил клиент (роль ``user``)?"""
    hist = history
    if isinstance(hist, str):
        import json
        try:
            hist = json.loads(hist)
        except ValueError:
            return False
    if not isinstance(hist, list) or not hist:
        return False
    for turn in reversed(hist):
        role = str((turn or {}).get("role") or "").strip().lower()
        if role in ("user", "assistant"):
            return role == "user"
    return False


async def waiting_dialogs(pool, owner_id: int) -> list[dict]:
    """Диалоги владельца, которые ждут человека."""
    rows = await pool.fetch(
        "SELECT id, bot_id, customer_chat_id, stage, summary, history, last_at,"
        "       assigned_user_id, persona_id"
        "  FROM bot_sales_dialogs"
        " WHERE owner_id=$1 AND handed_off AND stage <> 'closed'"
        " ORDER BY last_at LIMIT 100", int(owner_id))
    return [dict(r) for r in rows]


async def live_order(pool, bot_id: int, chat_id: int) -> Optional[dict]:
    """Живая заявка клиента: по ней сумма известна точно."""
    row = await pool.fetchrow(
        "SELECT total_cents, currency FROM bot_sales_orders"
        " WHERE bot_id=$1 AND customer_chat_id=$2"
        "   AND status IN ('new','confirmed','handoff')"
        " ORDER BY id DESC LIMIT 1", int(bot_id), int(chat_id))
    if row and int(row["total_cents"] or 0) > 0:
        return {"cents": int(row["total_cents"]), "currency": str(row["currency"] or "USD")}
    return None


async def average_order(pool, owner_id: int) -> dict[str, int]:
    """Средний выполненный заказ владельца — отдельно по каждой валюте."""
    rows = await pool.fetch(
        "SELECT currency, AVG(total_cents)::bigint AS avg_cents FROM bot_sales_orders"
        " WHERE owner_id=$1 AND status IN ('confirmed','done') AND total_cents > 0"
        f"   AND created_at > now() - interval '{AVG_DAYS} days'"
        " GROUP BY currency", int(owner_id))
    return {str(r["currency"] or "USD"): int(r["avg_cents"] or 0) for r in rows
            if int(r["avg_cents"] or 0) > 0}


async def persona_currency(pool, persona_id: Optional[int]) -> str:
    if not persona_id:
        return ""
    cur = await pool.fetchval(
        "SELECT currency FROM bot_sales_personas WHERE id=$1", int(persona_id))
    return str(cur or "").strip().upper()[:8]


async def queue(pool, owner_id: int, now=None) -> list[dict]:
    """Очередь по сгорающим деньгам. Сортировка — внутри каждой валюты."""
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    avg = await average_order(pool, owner_id)
    out: list[dict] = []
    for d in await waiting_dialogs(pool, owner_id):
        if not client_spoke_last(d.get("history")):
            continue
        mins = minutes_waiting(d.get("last_at"), now)
        if mins < MIN_MINUTES:
            continue
        order = await live_order(pool, int(d["bot_id"]), int(d["customer_chat_id"]))
        if order:
            cents, currency, source = order["cents"], order["currency"], "order"
        else:
            currency = (await persona_currency(pool, d.get("persona_id"))) or ""
            cents = avg.get(currency, 0) if currency else 0
            if not cents and len(avg) == 1 and not currency:
                currency, cents = next(iter(avg.items()))
            source = "average" if cents else "unknown"
        out.append({
            "bot_id": int(d["bot_id"]),
            "chat_id": int(d["customer_chat_id"]),
            "stage": str(d.get("stage") or ""),
            "summary": str(d.get("summary") or ""),
            "assigned_user_id": d.get("assigned_user_id"),
            "minutes": mins,
            "value_cents": int(cents),
            "currency": (currency or "").upper(),
            "source": source,
            "burn_cents": burn_cents(int(cents), mins),
            "chance": chance_left(mins),
        })
    # По валютам: сначала валюта с самой горячей строкой, внутри — по сгоранию.
    by_cur: dict[str, list[dict]] = {}
    for row in out:
        by_cur.setdefault(row["currency"], []).append(row)
    for rows in by_cur.values():
        rows.sort(key=lambda r: (-r["burn_cents"], -r["minutes"]))
    order_cur = sorted(by_cur, key=lambda c: -(by_cur[c][0]["burn_cents"] if by_cur[c] else 0))
    ranked: list[dict] = []
    for cur in order_cur:
        ranked.extend(by_cur[cur])
    return ranked


def _money(cents: int, currency: str) -> str:
    cents = max(0, int(cents or 0))
    return f"{cents // 100}.{cents % 100:02d} {currency or ''}".strip()


def _wait_ru(minutes: float) -> str:
    m = int(round(minutes))
    if m < 60:
        return f"{m} мин"
    if m < 1440:
        return f"{m // 60} ч {m % 60:02d} мин"
    return f"{m // 1440} дн {(m % 1440) // 60} ч"


def _source_ru(source: str) -> str:
    return {"order": "по заявке",
            "average": "оценка по среднему заказу",
            "unknown": "сумма неизвестна"}.get(source, "")


def labels(row: dict) -> dict:
    """Подписи строки очереди: деньги, ожидание, откуда сумма. ЧИСТАЯ.

    Нужна, чтобы мини-апп НЕ собирал эти подписи сам: соберёт экран — и на
    новой валюте или новом источнике суммы бот и мини-апп скажут разное, а
    «оценка по среднему заказу» легко превратится в обещание.
    """
    unknown = row.get("source") == "unknown"
    return {
        "wait": _wait_ru(float(row.get("minutes") or 0)),
        "source": _source_ru(str(row.get("source") or "")),
        # У неизвестной суммы денег не печатаем вовсе: число придумывать нельзя.
        "burn": "" if unknown else _money(int(row.get("burn_cents") or 0),
                                          str(row.get("currency") or "")),
        "value": "" if unknown else _money(int(row.get("value_cents") or 0),
                                           str(row.get("currency") or "")),
    }


def row_text(row: dict, n: int) -> str:
    who = f"<code>{int(row['chat_id'])}</code>"
    head = f"{n}. {who} · ждёт {_wait_ru(row['minutes'])}"
    if row["source"] == "unknown":
        return head + "\n   сумма неизвестна — ставлю в конец, не придумываю число"
    burn = _money(row["burn_cents"], row["currency"])
    val = _money(row["value_cents"], row["currency"])
    line = (head + f"\n   сгорает ≈ {escape(burn)} за минуту · заказ {escape(val)}"
                   f" ({_source_ru(row['source'])})")
    summary = (row.get("summary") or "").strip()
    if summary:
        line += f"\n   <i>{escape(summary[:120])}</i>"
    return line


def queue_text(rows: list[dict], top: int = TOP) -> str:
    """Экран очереди. Валюты — отдельными блоками, общего «итого» нет."""
    if not rows:
        return ("⏱ <b>Самые дорогие минуты</b>\n\n"
                "Никто не ждёт ответа человека. Как только клиент напишет в диалог, "
                "который взят у бота, он появится здесь.")
    out = ["⏱ <b>Самые дорогие минуты</b>\n",
           "Очередь идёт не по времени, а по деньгам, которые сгорают "
           "с каждой минутой ожидания. Суммы — <b>оценка</b>.\n"]
    shown = rows[:max(1, int(top))]
    by_cur: dict[str, list[dict]] = {}
    for row in shown:
        by_cur.setdefault(row["currency"], []).append(row)
    for cur, part in by_cur.items():
        known = [r for r in part if r["source"] != "unknown"]
        head = f"<b>{escape(cur)}</b>" if cur else "<b>Без валюты</b>"
        if known:
            head += (" · сгорает за минуту ≈ "
                     + escape(_money(sum(r["burn_cents"] for r in known), cur)))
        out.append("\n" + head)
        for i, row in enumerate(part, 1):
            out.append(row_text(row, i))
    if len(rows) > len(shown):
        out.append(f"\nЕщё {len(rows) - len(shown)} в очереди.")
    return "\n".join(out)


def buttons(rows: list[dict], top: int = 3) -> list[list[dict]]:
    """Кнопки на верхние строки: открыть переписку с клиентом."""
    kb: list[list[dict]] = []
    for row in rows[:max(0, int(top))]:
        kb.append([{"text": f"✍️ Ответить {row['chat_id']}",
                    "url": f"tg://user?id={int(row['chat_id'])}"}])
    return kb


def ping_text(rows: list[dict]) -> str:
    """Короткое напоминание владельцу: только верхняя строка и её цена минуты."""
    if not rows:
        return ""
    top = rows[0]
    if top["source"] == "unknown" or top["burn_cents"] <= 0:
        return ""
    return ("⏱ <b>Клиент ждёт</b>\n\n"
            f"<code>{int(top['chat_id'])}</code> ждёт {_wait_ru(top['minutes'])}. "
            f"По оценке сгорает ≈ {escape(_money(top['burn_cents'], top['currency']))} "
            f"за минуту.\n\nВся очередь — /queue")


async def may_ping(pool, owner_id: int, now: Optional[float] = None) -> bool:
    """Можно ли напомнить владельцу: прошёл ли час с прошлого напоминания."""
    from database import db
    now = time.time() if now is None else float(now)
    raw = await db.get_platform_setting(pool, PING_KEY % int(owner_id), "")
    try:
        was = float(raw)
    except (TypeError, ValueError):
        return True
    return (now - was) >= PING_EVERY_S


async def mark_pinged(pool, owner_id: int, now: Optional[float] = None) -> None:
    from database import db
    now = time.time() if now is None else float(now)
    await db.set_platform_setting(pool, PING_KEY % int(owner_id), f"{now:.0f}")


async def owners_with_waiting(pool) -> list[int]:
    rows = await pool.fetch(
        "SELECT DISTINCT owner_id FROM bot_sales_dialogs"
        " WHERE handed_off AND stage <> 'closed'"
        "   AND last_at > now() - interval '2 days'")
    return [int(r["owner_id"]) for r in rows]


async def sweep(pool, bot=None) -> int:
    """Напомнить владельцам, у кого минута ожидания стоит заметных денег."""
    sent = 0
    for owner_id in await owners_with_waiting(pool):
        if not await may_ping(pool, owner_id):
            continue
        try:
            rows = await queue(pool, owner_id)
        except Exception:
            log.warning("money_queue: очередь владельца %s не собрана", owner_id, exc_info=True)
            continue
        if not rows or rows[0]["burn_cents"] < PING_MIN_CENTS:
            continue
        text = ping_text(rows)
        if not text or bot is None:
            continue
        try:
            await bot.send_message(owner_id, text, parse_mode="HTML")
            await mark_pinged(pool, owner_id)
            sent += 1
        except Exception:
            log.info("money_queue: напоминание владельцу %s не доставлено", owner_id,
                     exc_info=True)
            await mark_pinged(pool, owner_id)
    return sent


async def run(pool, bot=None) -> None:
    import asyncio
    while True:
        try:
            await sweep(pool, bot)
        except Exception:
            log.warning("money_queue: обход упал", exc_info=True)
        await asyncio.sleep(SWEEP_EVERY_S)

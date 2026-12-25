"""«Итоги»: результат владельца за период — деньги, лиды, ответы, охват.

Главный экран показывал состояние флота (аккаунты, давление, операции), а
владелец приходит с другим вопросом: «что мне это принесло за неделю». Здесь
собраны четыре числа результата и до трёх карточек «требует внимания» — тех
же, что на дашборде (`mini_app_dashboard.attention_items`), чтобы бот и
мини-апп не расходились в том, что считать проблемой.

Что считается:

* **Деньги** — заказы ИИ-менеджера продаж (`bot_sales_orders`) в статусах
  «подтверждён» и «выполнен», по валютам, плюс выигранные сделки CRM
  (`crm_deals`, этап `won`; валюты у сделки нет, поэтому отдельной суммой).
* **Лиды** — новые подписчики ботов владельца (`bot_users.first_seen`).
* **Ответы** — входящие сообщения людей в диалогах с ботами
  (`relay_messages.direction = 'in'`).
* **Охват** — доставленные сообщения рассылок ботов владельца
  (`broadcasts.sent_count`).

Каждое число считается отдельным запросом и отдельно глушится: упавшая
выборка даёт `None` («нет данных»), а не пустой экран. Ноль и «нет данных» —
разные ответы, и экран показывает их по-разному.

Скоуп — строго владелец: боты через `managed_bots.added_by`, заказы и сделки
через `owner_id`.
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)

MAX_DAYS = 90
ATTENTION_LIMIT = 3


def _clamp_days(days) -> int:
    try:
        d = int(days)
    except (TypeError, ValueError):
        d = 7
    return max(1, min(MAX_DAYS, d))


def _delta(cur, prev):
    """Изменение к прошлому периоду в процентах; None — сравнивать не с чем."""
    if cur is None or prev is None or not prev:
        return None
    return round((cur - prev) * 100.0 / prev)


async def _scalar_pair(pool, sql: str, uid: int, days: int, what: str):
    """(текущий период, прошлый период) одним запросом; (None, None) при сбое."""
    try:
        row = await pool.fetchrow(sql, uid, days)
    except Exception:
        log.warning("итоги: не удалось посчитать «%s»", what, exc_info=True)
        return None, None
    if not row:
        return 0, 0
    return int(row["cur"] or 0), int(row["prev"] or 0)


# Окно — `$2` дней от текущего момента; прошлый период — столько же дней до
# него. Интервал собирается make_interval, чтобы asyncpg биндил целое число,
# а не строку.
#
# ОДНО определение лида с лентой «Новые пользователи» (mini_app_api.new_users).
# Плитка показывала 250, а список при нажатии — 20-30: плитка считала СТРОКИ
# bot_users (один человек на N ботах — N «лидов») и брала в счёт собственный
# флот владельца, подписанный на боты доставки. Теперь ровно как в ленте:
#   • COUNT(DISTINCT user_id) — человек, а не пара (человек, бот);
#   • user_id > 0;
#   • без аккаунтов флота владельца (NOT EXISTS tg_accounts) — это не лиды.
# Окно по first_seen остаётся: плитка — «за 7/30 дней» с трендом.
_LEADS_SQL = """
SELECT
  COUNT(DISTINCT bu.user_id)
    FILTER (WHERE bu.first_seen >= now() - make_interval(days => $2)) AS cur,
  COUNT(DISTINCT bu.user_id)
    FILTER (WHERE bu.first_seen <  now() - make_interval(days => $2)
                 AND bu.first_seen >= now() - make_interval(days => $2 * 2)) AS prev
FROM bot_users bu
WHERE bu.bot_id = ANY(ARRAY(SELECT bot_id FROM managed_bots WHERE added_by = $1))
  AND bu.user_id > 0
  AND NOT EXISTS (SELECT 1 FROM tg_accounts ta
                  WHERE ta.owner_id = $1 AND ta.tg_user_id = bu.user_id)
  AND bu.first_seen >= now() - make_interval(days => $2 * 2)
"""

_REPLIES_SQL = """
SELECT
  COUNT(*) FILTER (WHERE rm.created_at >= now() - make_interval(days => $2)) AS cur,
  COUNT(*) FILTER (WHERE rm.created_at <  now() - make_interval(days => $2)
                     AND rm.created_at >= now() - make_interval(days => $2 * 2)) AS prev
FROM relay_messages rm
JOIN relay_sessions rs ON rs.id = rm.session_id
JOIN managed_bots mb ON mb.bot_id = rs.bot_id
WHERE mb.added_by = $1
  AND rm.direction = 'in'
  AND rm.created_at >= now() - make_interval(days => $2 * 2)
"""

_REACH_SQL = """
SELECT
  COALESCE(SUM(b.sent_count) FILTER (
      WHERE b.created_at >= now() - make_interval(days => $2)), 0) AS cur,
  COALESCE(SUM(b.sent_count) FILTER (
      WHERE b.created_at <  now() - make_interval(days => $2)
        AND b.created_at >= now() - make_interval(days => $2 * 2)), 0) AS prev
FROM broadcasts b
JOIN managed_bots mb ON mb.bot_id = b.bot_id
WHERE mb.added_by = $1
  AND b.created_at >= now() - make_interval(days => $2 * 2)
"""

_ORDERS_SQL = """
SELECT currency,
  COALESCE(SUM(total_cents) FILTER (
      WHERE created_at >= now() - make_interval(days => $2)), 0) AS cur,
  COALESCE(SUM(total_cents) FILTER (
      WHERE created_at <  now() - make_interval(days => $2)), 0) AS prev,
  COUNT(*) FILTER (WHERE created_at >= now() - make_interval(days => $2)) AS n
FROM bot_sales_orders
WHERE owner_id = $1
  AND status IN ('confirmed', 'shipping', 'done')
  AND created_at >= now() - make_interval(days => $2 * 2)
GROUP BY currency
"""

# Суммы сделок складываются ПО ВАЛЮТАМ. Один итог по всем валютам сразу —
# это рубли, сложенные с долларами: красиво и неверно. Заказы строкой выше
# всегда считались по валютам, а сделки — одним числом: в одном и том же
# итоге жили две разные правды.
_DEALS_SQL = """
SELECT COALESCE(NULLIF(currency, ''), 'RUB') AS currency,
       COUNT(*) AS n, COALESCE(SUM(value), 0) AS total
FROM crm_deals
WHERE owner_id = $1 AND stage = 'won'
  AND updated_at >= now() - make_interval(days => $2)
GROUP BY 1
"""


async def _money(pool, uid: int, days: int) -> dict | None:
    out: dict = {"orders": 0, "by_currency": {}, "prev_by_currency": {},
                 "deals_won": 0, "deals_by_currency": {}}
    ok = False
    # Заказы и сделки — два независимых запроса: разом, не подряд.
    rows, deal_rows = await asyncio.gather(
        pool.fetch(_ORDERS_SQL, uid, days),
        pool.fetch(_DEALS_SQL, uid, days),
        return_exceptions=True,
    )
    if isinstance(rows, BaseException):
        log.warning("итоги: не удалось посчитать заказы", exc_info=rows)
    else:
        ok = True
        for r in rows or []:
            cur = str(r["currency"] or "USD").upper()
            out["by_currency"][cur] = int(r["cur"] or 0)
            out["prev_by_currency"][cur] = int(r["prev"] or 0)
            out["orders"] += int(r["n"] or 0)
    if isinstance(deal_rows, BaseException):
        log.warning("итоги: не удалось посчитать сделки", exc_info=deal_rows)
    else:
        ok = True
        for r in deal_rows or []:
            cur = str(r["currency"] or "RUB").upper()
            out["deals_by_currency"][cur] = float(r["total"] or 0)
            out["deals_won"] += int(r["n"] or 0)
    out["complete"] = not isinstance(rows, BaseException) and not isinstance(deal_rows, BaseException)
    return out if ok else None


_HAS_RESOURCES_SQL = """
SELECT EXISTS(SELECT 1 FROM managed_bots WHERE added_by = $1)
    OR EXISTS(SELECT 1 FROM tg_accounts WHERE owner_id = $1)
"""


async def _has_resources(pool, uid: int) -> bool | None:
    """Есть ли у владельца хоть один бот или аккаунт.

    Пустой «Требует внимания» у пустого проекта — не «всё в порядке»: раньше
    новичок без единого бота читал «прокси и боты живы». None — не смогли
    спросить базу; тогда экран ведёт себя как раньше.
    """
    try:
        return bool(await pool.fetchval(_HAS_RESOURCES_SQL, uid))
    except Exception:
        log.warning("итоги: не удалось проверить наличие ресурсов", exc_info=True)
        return None


async def compute(pool, uid: int, days: int = 7, *, with_attention: bool = True) -> dict:
    """Итоги владельца за `days` дней (1..90) и сравнение с прошлым периодом."""
    days = _clamp_days(days)
    # Все выборки независимы и каждая глушит свой сбой сама — идут разом, а
    # не друг за другом: шесть походов в базу подряд были главной частью
    # времени /start и экрана «Итоги». «Требует внимания» — тоже в общей
    # пачке, а не после неё.
    att_task = None
    if with_attention:
        att_task = asyncio.ensure_future(_attention(pool, uid))
    try:
        leads, replies, reach, money, has_res = await asyncio.gather(
            _scalar_pair(pool, _LEADS_SQL, uid, days, "лиды"),
            _scalar_pair(pool, _REPLIES_SQL, uid, days, "ответы"),
            _scalar_pair(pool, _REACH_SQL, uid, days, "охват"),
            _money(pool, uid, days),
            _has_resources(pool, uid),
        )
    except BaseException:
        if att_task is not None:
            att_task.cancel()
        raise

    def _metric(pair):
        cur, prev = pair
        return {"value": cur, "prev": prev, "delta_pct": _delta(cur, prev)}

    out = {
        "days": days,
        "money": money,
        "leads": _metric(leads),
        "replies": _metric(replies),
        "reach": _metric(reach),
        "attention": [],
        "attention_total": 0,
        "has_resources": has_res,
    }
    if att_task is not None:
        items = await att_task
        if items is not None:
            out["attention"] = items[:ATTENTION_LIMIT]
            out["attention_total"] = len(items)
    return out


async def _attention(pool, uid: int) -> list | None:
    """Карточки «требует внимания»; None — не удалось собрать."""
    try:
        from services.mini_app_dashboard import attention_items

        att = await attention_items(pool, uid)
        return list(att.get("items") or [])
    except Exception:
        log.warning("итоги: не удалось собрать «требует внимания»", exc_info=True)
        return None


# ── Текст для бота ─────────────────────────────────────────────────────────

_CUR_SIGN = {"USD": "$", "EUR": "€", "RUB": "₽", "USDT": "USDT", "TON": "TON",
             "XTR": "⭐"}


def fmt_num(n) -> str:
    """12345 → «12 345» (узкий неразрывный пробел не нужен: это Telegram)."""
    try:
        return f"{int(n):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def fmt_money(money: dict | None) -> str:
    if money is None:
        return "нет данных"
    parts = []
    for cur, cents in sorted((money.get("by_currency") or {}).items(),
                             key=lambda kv: -kv[1]):
        if not cents:
            continue
        sign = _CUR_SIGN.get(cur, cur)
        val = fmt_num(round(cents / 100))
        parts.append(f"{val} {sign}" if len(sign) > 1 else f"{sign}{val}")
    if money.get("deals_won"):
        # Каждая валюта сделок — своя строка: складывать их между собой нельзя.
        won = [(cur, val) for cur, val in
               sorted((money.get("deals_by_currency") or {}).items(), key=lambda kv: -kv[1])
               if val]
        if won:
            parts.append("сделки: " + " · ".join(
                f"{fmt_num(round(val))} {_CUR_SIGN.get(cur, cur)}" for cur, val in won))
        else:
            parts.append(f"сделки: {fmt_num(money['deals_won'])} выигранных")
    if money.get("complete") is False:
        parts.append("нет полных данных")
    return " · ".join(parts) if parts else "0"


def _fmt_metric(m: dict) -> str:
    if m.get("value") is None:
        return "нет данных"
    s = fmt_num(m["value"])
    d = m.get("delta_pct")
    if d is not None:
        s += f" ({'+' if d >= 0 else ''}{d}%)"
    return s


def bot_text(summary: dict) -> str:
    """Сводка «Итоги» для сообщения бота (HTML)."""
    days = summary.get("days", 7)
    lines = [
        f"📊 <b>Итоги за {days} дн.</b>",
        "",
        f"💰 Деньги: <b>{fmt_money(summary.get('money'))}</b>",
        f"🧲 Лиды: <b>{_fmt_metric(summary.get('leads') or {})}</b>",
        f"💬 Ответы: <b>{_fmt_metric(summary.get('replies') or {})}</b>",
        f"📣 Охват: <b>{_fmt_metric(summary.get('reach') or {})}</b>",
    ]
    att = summary.get("attention") or []
    if att:
        lines += ["", "<b>Требует внимания</b>"]
        ico = {"high": "🔴", "medium": "🟠", "info": "🔵"}
        from html import escape
        for it in att:
            lines.append(f"{ico.get(it.get('severity'), '•')} {escape(str(it.get('title') or ''))}")
        more = int(summary.get("attention_total") or 0) - len(att)
        if more > 0:
            lines.append(f"<i>и ещё {more} — в приложении</i>")
    elif summary.get("has_resources") is False:
        lines += ["", "🚀 Подключите бота или аккаунт — здесь появятся итоги и то, "
                      "что требует вашего внимания."]
    else:
        lines += ["", "Подтверждённых предупреждений нет. Сводка не подтверждает полную проверку."]
    return "\n".join(lines)


def one_line(summary: dict) -> str:
    """Одна строка для /start вернувшегося владельца."""
    return (
        f"За {summary.get('days', 7)} дн.: 💰 {fmt_money(summary.get('money'))}"
        f" · 🧲 {_fmt_metric(summary.get('leads') or {})}"
        f" · 💬 {_fmt_metric(summary.get('replies') or {})}"
        f" · 📣 {_fmt_metric(summary.get('reach') or {})}"
    )

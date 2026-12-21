"""Директор точки: недельные цифры продавца и 1–3 шага роста — без ИИ.

ЗАЧЕМ. Владелец видел выручку бота, но не видел, ведёт ли бот клиентов сам:
сколько диалогов ушло людям, сколько написавших дошли до заказа, сколько
заказов оплачено, сколько раз ИИ не справился и сколько вопросов бот уже
отвечает из базы знаний без модели. Эти цифры — ответ на вопрос «работает ли
точка без меня». Шаги роста выбираются правилами по тем же цифрам: токены на
отчёт не тратятся.

Раздел дописывается к еженедельному отчёту (services/weekly_report.py), а не
приходит отдельным сообщением.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

TARGET_SELF = 0.8      # бот сам ведёт больше 80% диалогов
TARGET_PAID = 0.7      # больше 70% заказов оплачено
TARGET_STUBS = 0.02    # заглушек ИИ меньше 2%

_SQL = """
WITH d AS (
  SELECT id, handed_off_at FROM bot_sales_dialogs
   WHERE owner_id=$1 AND last_at > now() - make_interval(days => $2)
), o AS (
  SELECT status, paid_at FROM bot_sales_orders
   WHERE owner_id=$1 AND created_at > now() - make_interval(days => $2)
), a AS (
  SELECT provider, guard FROM ai_reply_log
   WHERE owner_id=$1 AND source='sales' AND created_at > now() - make_interval(days => $2)
), k AS (
  SELECT kind, status, created_at, decided_at FROM bot_sales_kb_candidates
   WHERE owner_id=$1 AND (created_at > now() - make_interval(days => $2)
                          OR decided_at > now() - make_interval(days => $2))
)
SELECT
  (SELECT count(*) FROM d) AS dialogs,
  (SELECT count(*) FROM d WHERE handed_off_at > now() - make_interval(days => $2)) AS handed,
  (SELECT count(*) FROM o WHERE status IN ('confirmed','shipping','done')) AS orders,
  (SELECT count(*) FROM o WHERE paid_at IS NOT NULL OR status='done') AS paid,
  (SELECT count(*) FROM a) AS replies,
  (SELECT count(*) FROM a WHERE provider IS NULL OR guard IS NOT NULL) AS stubs,
  (SELECT count(*) FROM a WHERE provider IN ('faq','template')) AS free_replies,
  (SELECT count(*) FROM k WHERE kind='gap'
                            AND created_at > now() - make_interval(days => $2)) AS gaps_new,
  (SELECT count(*) FROM k WHERE status='approved'
                            AND decided_at > now() - make_interval(days => $2)) AS kb_added,
  (SELECT count(*) FROM bot_sales_kb_candidates
    WHERE owner_id=$1 AND status='proposed') AS kb_pending
"""


def _pct(part: int, whole: int) -> float | None:
    return (part / whole) if whole else None


def derive(raw: dict) -> dict:
    """Сырые счётчики → метрики. ЧИСТАЯ."""
    m = {k: int(raw.get(k) or 0) for k in (
        "dialogs", "handed", "orders", "paid", "replies", "stubs", "free_replies",
        "gaps_new", "kb_added", "kb_pending")}
    m["self_share"] = _pct(m["dialogs"] - m["handed"], m["dialogs"])
    m["conversion"] = _pct(m["orders"], m["dialogs"])
    m["paid_share"] = _pct(m["paid"], m["orders"])
    m["stub_share"] = _pct(m["stubs"], m["replies"])
    m["free_share"] = _pct(m["free_replies"], m["replies"])
    return m


def steps(m: dict) -> list[str]:
    """1–3 шага роста по цифрам, самое важное первым. ЧИСТАЯ."""
    out = []
    if m["stub_share"] is not None and m["stub_share"] > TARGET_STUBS and m["stubs"] >= 3:
        out.append(f"ИИ не справился в {m['stubs']} ответах: проверьте ключи ИИ и пробелы "
                   "в базе знаний")
    if m["kb_pending"]:
        out.append(f"Разберите {m['kb_pending']} предложений Куратора знаний (/knowledge): "
                   "каждое одобренное бот дальше отвечает сам и без затрат на ИИ")
    if m["self_share"] is not None and m["self_share"] < TARGET_SELF and m["dialogs"] >= 5:
        out.append(f"Бот сам ведёт {round(m['self_share'] * 100)}% диалогов при цели 80%: "
                   "посмотрите, о чём просят людей, и добавьте это в базу знаний")
    if m["paid_share"] is not None and m["paid_share"] < TARGET_PAID and m["orders"] >= 3:
        out.append(f"Оплачено {round(m['paid_share'] * 100)}% заказов при цели 70%: "
                   "включите оплату прямо в чате в настройках продавца")
    return out[:3]


def format_section(m: dict) -> str:
    """Раздел отчёта (HTML). ЧИСТАЯ; пустая строка — продавец неделю молчал."""
    if not m["dialogs"] and not m["orders"]:
        return ""

    def pct(v):
        return "—" if v is None else f"{round(v * 100)}%"
    lines = ["", "🏪 <b>Директор точки</b>",
             f"Диалогов: <b>{m['dialogs']}</b>, бот довёл сам: <b>{pct(m['self_share'])}</b>",
             f"Диалог → заказ: <b>{pct(m['conversion'])}</b>, заказ → оплата: "
             f"<b>{pct(m['paid_share'])}</b>"]
    if m["replies"]:
        lines.append(f"Ответов без ИИ (база знаний и шаблоны): <b>{pct(m['free_share'])}</b>, "
                     f"сбоев ИИ: <b>{pct(m['stub_share'])}</b>")
    if m["gaps_new"] or m["kb_added"]:
        lines.append(f"Новых вопросов без ответа: <b>{m['gaps_new']}</b>, "
                     f"добавлено в базу: <b>{m['kb_added']}</b>")
    st = steps(m)
    if st:
        lines += ["", "👉 <b>Шаги роста</b>"] + [f"{i}. {s}" for i, s in enumerate(st, 1)]
    return "\n".join(lines)


async def section(pool, owner_id: int, days: int = 7) -> str:
    """Раздел для еженедельного отчёта. Сбой — пустая строка, отчёт уходит без него."""
    try:
        row = await pool.fetchrow(_SQL, int(owner_id), int(days))
    except Exception:
        log.debug("sales_director: цифры не прочитаны owner=%s", owner_id, exc_info=True)
        return ""
    return format_section(derive(dict(row or {})))

"""Деньги по вариантам текста: какой вариант принёс покупки, а не ответы.

ЧТО БЫЛО. A/B сравнивал варианты по доле ОТВЕТОВ, и это лучшее, что у нас
было: ответ виден по инбоксу. Но продают не ответы. Текст, на который охотно
отвечают «сколько стоит?» и никто не покупает, выигрывал A/B и проигрывал
кассе — а увидеть это было негде: воронка денег считает по кампаниям целиком
и про варианты внутри кампании не знает.

КАК ТЕПЕРЬ. Журнал отправок знает номер варианта (``dm_campaign_log.variant``),
заказы знают покупателя и сумму (``bot_sales_orders``). Покупка засчитывается
варианту, если человек купил ПОСЛЕ нашей отправки и в окне WINDOW_DAYS — то же
правило последнего касания, что в воронке денег.

ЧЕСТНОСТЬ. Суммы складываются ПО ВАЛЮТАМ и никогда между ними: курс продукту
неизвестен. Покупатель считается по людям, а не по заказам: три заказа одного
человека — один покупатель, а выручка — сумма всех трёх. Поэтому покупателей
считает отдельная строка итога по варианту (GROUPING SETS): сложи мы их по
валютам, человек, купивший и в рублях, и в евро, стал бы двумя покупателями.
"""
from __future__ import annotations

import logging

from services.order_status import IN_SQL as _PAID_IN_SQL

log = logging.getLogger(__name__)

WINDOW_DAYS = 30          # то же окно атрибуции, что в money_funnel

_SQL = f"""
WITH s AS (
    SELECT l.tg_user_id, COALESCE(l.variant, 0) AS variant, MIN(l.sent_at) AS sent_at
      FROM dm_campaign_log l
      JOIN dm_campaigns c ON c.id = l.campaign_id AND c.owner_id = $1
     WHERE l.campaign_id = $2 AND l.status = 'sent'
     GROUP BY l.tg_user_id, COALESCE(l.variant, 0)
)
SELECT s.variant,
       o.currency,
       GROUPING(o.currency) AS variant_total,
       COUNT(DISTINCT o.customer_chat_id) AS buyers,
       COUNT(*) AS orders,
       SUM(o.total_cents) AS total_cents
  FROM s
  JOIN bot_sales_orders o
    ON o.owner_id = $1
   AND o.customer_chat_id = s.tg_user_id
   AND o.status IN {_PAID_IN_SQL}
   AND o.created_at > s.sent_at
   AND o.created_at < s.sent_at + INTERVAL '{WINDOW_DAYS} days'
 GROUP BY GROUPING SETS ((s.variant, o.currency), (s.variant))
"""


def shape(rows) -> list[dict]:
    """Строки запроса → по варианту: покупатели, заказы, выручка по валютам.

    Чистая функция: её проверяют тесты без базы.
    """
    acc: dict[int, dict] = {}
    for r in rows or []:
        i = int(r.get("variant") or 0)
        cur = acc.setdefault(i, {"variant": i, "buyers": 0, "orders": 0,
                                 "revenue": []})
        if int(r.get("variant_total") or 0):
            # Строка итога по варианту: человек, купивший в двух валютах, —
            # один покупатель, и складывать его по валютам нельзя.
            cur["buyers"] += int(r.get("buyers") or 0)
            cur["orders"] += int(r.get("orders") or 0)
            continue
        currency = (r.get("currency") or "").strip().upper()
        cents = int(r.get("total_cents") or 0)
        if not currency or not cents:
            continue
        # Складываем ПО ВАЛЮТАМ: 100 рублей и 100 евро — это не 200.
        same = [x for x in cur["revenue"] if x["currency"] == currency]
        if same:
            same[0]["total_cents"] += cents
        else:
            cur["revenue"].append({"currency": currency, "total_cents": cents})
    for cur in acc.values():
        cur["revenue"].sort(key=lambda x: x["currency"])
    return sorted(acc.values(), key=lambda x: x["variant"])


async def by_variant(pool, owner_id: int, campaign_id: int) -> list[dict] | None:
    """Деньги по вариантам этой кампании. None — посчитать не удалось."""
    try:
        rows = await pool.fetch(_SQL, int(owner_id), int(campaign_id))
    except Exception:
        log.exception("campaign_money.by_variant owner=%s campaign=%s",
                      owner_id, campaign_id)
        return None
    return shape([dict(r) for r in (rows or [])])


def verdict(items, sent_by_variant=None) -> str:
    """Словами: какой вариант принёс деньги. Пусто — сказать нечего.

    Деньги сильнее ответов как довод, поэтому сказать «вариант B продаёт» по
    одной покупке нельзя: один заказ — это один человек, а не свойство текста.
    """
    from services.dm_variants import label

    paying = [x for x in (items or []) if x.get("buyers")]
    if len(paying) < 1:
        return ""
    best = max(paying, key=lambda x: (sum(r["total_cents"] for r in x["revenue"]),
                                      x["buyers"]))
    if int(best.get("buyers") or 0) < 2:
        return ("Покупка пока одна — на неё текст не выбирают: "
                f"её принёс вариант {label(int(best['variant']))}.")
    money = " · ".join(f"{r['total_cents'] / 100:.2f} {r['currency']}".replace(".00", "")
                       for r in best["revenue"])
    tail = f": {money}" if money else ""
    return (f"Деньги принёс вариант {label(int(best['variant']))} — "
            f"{best['buyers']} " + ("покупатель" if best["buyers"] == 1 else "покупателей")
            + tail + ". Ответы и покупки могут расходиться: решает касса.")

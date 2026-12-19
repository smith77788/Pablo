"""Что закрыл бот: выигранные сделки, которые довёл бот-продавец без человека.

ЗАЧЕМ. Владелец видел «Выиграно N», но не знал, сколько из этого принёс
виртуальный менеджер. Без этого ни окупаемость бота не посчитать, ни понять,
где нужен человек.

ПРАВИЛО (видно владельцу в подписи и одинаково везде). Сделка контакта
перешла в «Выиграно» за последние 30 дней (настоящий переход, не
восстановленный при накате истории). Дальше по окну 14 дней до выигрыша:
* бот — у клиента был диалог с ботом-продавцом владельца, начатый до
  выигрыша и живой в этом окне;
* человек — в окне есть ответ владельца или команды клиенту: в релее бота
  (direction='out') или из Хранилища (бизнес-аккаунт).
«Закрыл бот» = бот и не человек. «Бот помог» = бот и человек.

Это отчёт: деньги здесь не считаются к оплате и никуда не уходят.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

WINDOW_DAYS = 30
LOOKBACK_DAYS = 14

ATTR_SQL = f"""
WITH won AS (
    SELECT DISTINCT ON (h.deal_key) h.deal_key AS key, h.changed_at AS won_at
      FROM crm_stage_history h
     WHERE h.owner_id = $1 AND h.deal_kind = 'contact' AND h.to_stage = 'won'
       AND NOT COALESCE(h.backfilled, FALSE)
       AND h.changed_at > NOW() - INTERVAL '{WINDOW_DAYS} days'
     ORDER BY h.deal_key, h.changed_at DESC
)
SELECT cc.deal_value, cc.currency,
       EXISTS (SELECT 1 FROM bot_sales_dialogs d
                WHERE d.owner_id = $1 AND d.customer_chat_id = uc.telegram_user_id
                  AND d.created_at <= w.won_at
                  AND d.last_at >= w.won_at - INTERVAL '{LOOKBACK_DAYS} days') AS bot,
       (EXISTS (SELECT 1 FROM relay_messages m
                  JOIN relay_sessions s ON s.id = m.session_id
                  JOIN managed_bots b ON b.bot_id = s.bot_id
                 WHERE b.added_by = $1 AND s.user_id = uc.telegram_user_id
                   AND m.direction = 'out'
                   AND m.created_at BETWEEN w.won_at - INTERVAL '{LOOKBACK_DAYS} days' AND w.won_at)
        OR EXISTS (SELECT 1 FROM vault_messages v
                    WHERE v.owner_id = $1 AND v.chat_id = uc.telegram_user_id
                      AND v.direction = 'out' AND NOT v.is_deleted
                      AND COALESCE(v.msg_date, v.created_at)
                          BETWEEN w.won_at - INTERVAL '{LOOKBACK_DAYS} days' AND w.won_at)) AS human
  FROM won w
  JOIN contact_crm cc ON cc.owner_id = $1 AND cc.contact_id::text = w.key AND cc.stage = 'won'
  JOIN unified_contacts uc ON uc.id = cc.contact_id AND uc.owner_id = $1
"""


def summarize(rows: list[dict]) -> dict:
    """{won, bot, helped, bot_value_by_currency}. ЧИСТАЯ."""
    out = {"won": 0, "bot": 0, "helped": 0, "bot_value_by_currency": {},
           "window_days": WINDOW_DAYS}
    for r in rows:
        out["won"] += 1
        if not r.get("bot"):
            continue
        if r.get("human"):
            out["helped"] += 1
            continue
        out["bot"] += 1
        cur = (r.get("currency") or "USD").upper()
        val = float(r.get("deal_value") or 0)
        if val:
            out["bot_value_by_currency"][cur] = round(
                out["bot_value_by_currency"].get(cur, 0.0) + val, 2)
    return out


async def report(pool, owner_id: int) -> dict:
    rows = await pool.fetch(ATTR_SQL, owner_id)
    return summarize([dict(r) for r in rows])

"""«Совет директоров»: недельная сводка CRM владельцу, в понедельник утром.

ЗАЧЕМ. Утренний план говорит, что сделать сегодня. Раз в неделю владельцу
нужно другое: сколько заработали, где теряем, что закупить и что из
подсказок CRM реально приносит деньги. Одно сообщение, без новых экранов.

СОСТАВ (пустые строки не пишутся):
* выиграно за неделю — число и суммы по валютам, против прошлой недели;
* сколько из выигранного закрыл бот без человека (services/crm_bot_attribution);
* проиграно и главные причины (колонка lost_reason, та же, что у разбора
  на доске; заметки «Проиграно: …» — только для потерь до её появления);
* повторяющиеся жалобы за месяц по товару и теме (services/crm_complaints);
* деньги под угрозой — открытые сделки, которые остывают;
* наши обещания: выполнено за неделю и просрочено сейчас;
* что закупить — товары, которые просили двое и больше (реестр желаний);
* кто в команде чаще доводит до заказа (services/crm_talent);
* что скоро закончится и сколько докупить на месяц (services/crm_stock);
* сарафан: кто пришёл по ссылкам клиентов (services/crm_word_of_mouth);
* темп месяца против прошлого (services/crm_pace);
* радар кризиса и сезонная подсказка (services/crm_radar);
* кому продать наперёд — пакет или регулярная доставка (services/crm_future);
* польза подсказок CRM по контрольной группе (services/crm_holdout).

ПРАВИЛА. Понедельник 9:00–11:59 по поясу владельца, одна сводка на неделю
(отметка ставится атомарно до отправки). Пустая неделя — без сводки.
Отключить — кнопкой в сообщении. Клиентам не уходит ничего.
"""
from __future__ import annotations

import asyncio
import html
import logging

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 900.0
PREF = "lead_reminder"
HOUR_FROM, HOUR_TO = 9, 12

# Владельцы, у кого сейчас понедельник 9–12 и сводка за эту неделю не уходила.
_CLAIM_SQL = f"""
WITH due AS (
    SELECT o.owner_id, date_trunc('week', NOW() AT TIME ZONE o.tz)::date AS week
      FROM (SELECT x.owner_id, COALESCE(ns.tz, 'Europe/Moscow') AS tz
              FROM (SELECT DISTINCT owner_id FROM contact_crm) x
              LEFT JOIN notification_settings ns ON ns.user_id = x.owner_id) o
      LEFT JOIN crm_weekly_digests wd ON wd.owner_id = o.owner_id
     WHERE COALESCE(wd.enabled, TRUE)
       AND EXTRACT(ISODOW FROM NOW() AT TIME ZONE o.tz) = 1
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE o.tz) >= {HOUR_FROM}
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE o.tz) < {HOUR_TO}
       AND (wd.sent_week IS NULL OR wd.sent_week < date_trunc('week', NOW() AT TIME ZONE o.tz)::date)
     LIMIT 200
)
INSERT INTO crm_weekly_digests (owner_id, sent_week)
SELECT owner_id, week FROM due
ON CONFLICT (owner_id) DO UPDATE SET sent_week = EXCLUDED.sent_week, updated_at = NOW()
 WHERE crm_weekly_digests.enabled
   AND (crm_weekly_digests.sent_week IS NULL OR crm_weekly_digests.sent_week < EXCLUDED.sent_week)
RETURNING owner_id
"""

# Выигрыши и проигрыши за эту и прошлую неделю: настоящие переходы этапа.
_MOVES_SQL = """
SELECT h.to_stage, h.changed_at > NOW() - INTERVAL '7 days' AS this_week,
       COALESCE(h.deal_value, cc.deal_value) AS value, COALESCE(h.currency, cc.currency) AS currency
  FROM crm_stage_history h
  LEFT JOIN contact_crm cc ON cc.owner_id = h.owner_id AND cc.contact_id::text = h.deal_key
 WHERE h.owner_id = $1 AND h.deal_kind = 'contact' AND h.to_stage IN ('won', 'lost')
   AND NOT COALESCE(h.backfilled, FALSE) AND h.changed_at > NOW() - INTERVAL '14 days'
"""

_PROMISES_SQL = """
SELECT COUNT(*) FILTER (WHERE p.status = 'done' AND p.updated_at > NOW() - INTERVAL '7 days') AS kept,
       COUNT(*) FILTER (WHERE p.status = 'open' AND p.due_at IS NOT NULL AND p.due_at < NOW()) AS broken
  FROM crm_promises p WHERE p.owner_id = $1 AND p.who = 'us'
"""


def _money(by: dict) -> str:
    return ", ".join(f"{round(v):,} {c}".replace(",", " ") for c, v in sorted(by.items()) if v)


def summarize_moves(rows: list[dict]) -> dict:
    """Счёт выигрышей и проигрышей по неделям. ЧИСТАЯ."""
    out = {"won": 0, "won_prev": 0, "lost": 0, "won_value": {}}
    for r in rows:
        if r["to_stage"] == "won":
            if r["this_week"]:
                out["won"] += 1
                if r.get("value") and r.get("currency"):
                    out["won_value"][r["currency"]] = out["won_value"].get(r["currency"], 0) + float(r["value"])
            else:
                out["won_prev"] += 1
        elif r["to_stage"] == "lost" and r["this_week"]:
            out["lost"] += 1
    return out


def digest_text(d: dict) -> str | None:
    """Текст сводки; None — за неделю сказать нечего. ЧИСТАЯ."""
    m = d.get("moves") or {}
    lines = []
    if m.get("won") or m.get("won_prev"):
        money = _money(m.get("won_value") or {})
        trend = ""
        if m.get("won_prev") is not None:
            diff = m["won"] - m["won_prev"]
            trend = f" ({diff:+} к прошлой неделе)" if diff else " (как на прошлой неделе)"
        lines.append(f"🏆 Выиграно: {m['won']}" + (f" на {money}" if money else "") + trend)
    if d.get("pace"):
        lines.append(d["pace"])
    bot = d.get("bot") or {}
    if bot.get("bot"):
        lines.append(f"🤖 Бот закрыл сам: {bot['bot']} из выигранных за 30 дней")
    if m.get("lost"):
        why = d.get("lost_why") or []
        top = ", ".join(f"{html.escape(w)} ({n})" for w, n in why[:3])
        named = sum(n for _, n in why)
        unnamed = max(0, int(m["lost"]) - named)
        tail = f". Причины: {top}" if top else ""
        # «У троих причина не указана» — не упрёк, а подсказка: разбор врёт
        # ровно настолько, насколько причин не спросили.
        if unnamed and top:
            tail += f"; без причины {unnamed}"
        elif unnamed:
            tail = f". Причину не указали ни у одной — доска спросит при закрытии"
        lines.append(f"📉 Проиграно: {m['lost']}" + tail)
    if d.get("lost_review"):
        lines.append(d["lost_review"])
    if d.get("complaints"):
        lines.append(d["complaints"])
    cold = _money(d.get("cold") or {})
    if cold:
        lines.append(f"🧊 Под угрозой: {cold} в остывающих сделках")
    pr = d.get("promises") or {}
    # Строка «Обещания за месяц» (crm_promise_rate) подробнее — тогда короткую не дублируем.
    if (pr.get("kept") or pr.get("broken")) and not d.get("promise_rate"):
        lines.append(f"🤝 Наши обещания: выполнено {pr.get('kept', 0)}, просрочено сейчас {pr.get('broken', 0)}")
    wishes = d.get("wishes") or []
    # «Спрос голосами клиентов» (crm_demand) с черновиком поставщику заменяет «Закупить».
    if wishes and not d.get("demand"):
        lines.append("🛍 Закупить: " + ", ".join(f"«{html.escape(w['item'])}» — просили {w['n']}"
                                               for w in wishes[:3]))
    if d.get("radar"):
        lines.append(d["radar"])
    if d.get("demand"):
        lines.append(d["demand"])
    if d.get("sources"):
        lines.append(d["sources"])
    if d.get("word_of_mouth"):
        lines.append(d["word_of_mouth"])
    if d.get("promo"):
        lines.append(d["promo"])
    if d.get("objections"):
        lines.append(d["objections"])
    if d.get("load"):
        lines.append(d["load"])
    if d.get("talent"):
        lines.append(d["talent"])
    if d.get("stock"):
        lines.append(d["stock"])
    if d.get("promise_rate"):
        lines.append(d["promise_rate"])
    if d.get("price"):
        lines.append(d["price"])
    if d.get("wholesale"):
        lines.append(d["wholesale"])
    if d.get("points"):
        lines.append(d["points"])
    if d.get("future"):
        lines.append(d["future"])
    for e in d.get("effect") or []:
        lines.append("📊 " + html.escape(e))
    if not lines:
        return None
    return "<b>Неделя в CRM</b>\n" + "\n".join(lines)


async def gather(pool, owner_id: int) -> dict:
    """Всё для сводки. Каждая часть — fail-soft: без неё сводка короче."""
    out: dict = {}
    try:
        out["moves"] = summarize_moves([dict(r) for r in await pool.fetch(_MOVES_SQL, owner_id)])
    except Exception:
        log.warning("crm_weekly: сделки owner=%s", owner_id, exc_info=True)
    try:
        # Причины берутся из колонки сделки — той же, по которой считает разбор
        # на доске. Заметка журнала осталась источником только для потерь,
        # закрытых до появления колонки: два места не имеют права отвечать на
        # один вопрос по-разному.
        from services import crm_loss_reasons as _loss
        out["lost_why"] = (await _loss.weekly_reasons(pool, owner_id, 7))[:3]
    except Exception:
        log.debug("crm_weekly: причины owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_bot_attribution
        out["bot"] = await crm_bot_attribution.report(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: бот owner=%s", owner_id, exc_info=True)
    try:
        from services.contacts_hub.crm_engine import COLD_SQL
        rows = await pool.fetch(
            f"SELECT cc.currency, SUM(cc.deal_value) AS v FROM contact_crm cc "
            f"WHERE cc.owner_id = $1 AND cc.deal_value > 0 AND cc.currency IS NOT NULL AND {COLD_SQL} "
            f"GROUP BY cc.currency", owner_id)
        out["cold"] = {r["currency"]: float(r["v"]) for r in rows if r["v"]}
    except Exception:
        log.debug("crm_weekly: остывают owner=%s", owner_id, exc_info=True)
    try:
        out["promises"] = dict(await pool.fetchrow(_PROMISES_SQL, owner_id) or {})
    except Exception:
        log.debug("crm_weekly: обещания owner=%s", owner_id, exc_info=True)
    try:
        from services.crm_promises import wish_groups
        out["wishes"] = await wish_groups(pool, owner_id, limit=3)
    except Exception:
        log.debug("crm_weekly: желания owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_demand
        out["demand"] = await crm_demand.demand_line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: спрос owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_lost_review
        out["lost_review"] = await crm_lost_review.review(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: разбор проигрышей owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_pace
        out["pace"] = await crm_pace.weekly_line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: темп месяца owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_radar
        out["radar"] = await crm_radar.line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: радар owner=%s", owner_id, exc_info=True)
        from services import crm_complaints
        out["complaints"] = await crm_complaints.weekly_line(pool, owner_id)
        log.debug("crm_weekly: жалобы owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_sources
        out["sources"] = crm_sources.line(await crm_sources.report(pool, owner_id))
    except Exception:
        log.debug("crm_weekly: источники owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_word_of_mouth
        out["word_of_mouth"] = await crm_word_of_mouth.weekly_line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: сарафан owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_promo
        out["promo"] = crm_promo.line(await crm_promo.idea(pool, owner_id))
    except Exception:
        log.debug("crm_weekly: акция owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_stock
        out["stock"] = await crm_stock.weekly_line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: остатки owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_talent
        out["talent"] = await crm_talent.weekly_line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: кто лучше закрывает owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_price_signal
        out["price"] = crm_price_signal.line(await crm_price_signal.report(pool, owner_id))
    except Exception:
        log.debug("crm_weekly: цена по ответам owner=%s", owner_id, exc_info=True)
        from services import crm_objections
        out["objections"] = crm_objections.line(await crm_objections.report(pool, owner_id))
        log.debug("crm_weekly: возражения owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_promise_rate
        out["promise_rate"] = await crm_promise_rate.weekly_line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: обещания owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_team_load
        out["load"] = await crm_team_load.load_line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: нагрузка owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_wholesale
        out["wholesale"] = await crm_wholesale.weekly_line(pool, owner_id)
    except Exception:
        log.debug("crm_weekly: оптовики owner=%s", owner_id, exc_info=True)
        from services import crm_holding
        out["points"] = crm_holding.line(await crm_holding.report(pool, owner_id))
        log.debug("crm_weekly: точки owner=%s", owner_id, exc_info=True)
        from services import crm_future
        out["future"] = await crm_future.offers(pool, owner_id)
        log.debug("crm_weekly: продажа наперёд owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_holdout
        out["effect"] = [crm_holdout.report_line(v) for v in await crm_holdout.report(pool, owner_id)
                         if v.get("enough")]
    except Exception:
        log.debug("crm_weekly: польза owner=%s", owner_id, exc_info=True)
    return out


def _markup(mentor_on: bool = False):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    rows = []
    try:
        from config import MINI_APP_URL
        from bot.handlers.botmother_menu import _valid_mini_app_url
        url = _valid_mini_app_url((MINI_APP_URL or "").split("#")[0])
        if url:
            rows.append([InlineKeyboardButton(text="💼 Открыть CRM", web_app=WebAppInfo(url=url + "#crm"))])
    except Exception:
        log.debug("crm_weekly: кнопка CRM недоступна", exc_info=True)
    if mentor_on:
        # Совет ИИ-наставника (services/crm_mentor) — выключается здесь же.
        rows.append([InlineKeyboardButton(text="Без советов ИИ", callback_data="crmplan:mentoroff")])
    rows.append([InlineKeyboardButton(text="Не присылать сводку", callback_data="crmplan:weekoff")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_due(pool) -> int:
    from services import notify_outbox

    sent = 0
    for r in await pool.fetch(_CLAIM_SQL):
        owner = int(r["owner_id"])
        try:
            text = digest_text(await gather(pool, owner))
        except Exception:
            log.warning("crm_weekly: сводку owner=%s не собрать", owner, exc_info=True)
            continue
        if not text:
            continue
        tip = None
        try:
            from services import crm_mentor
            tip = await crm_mentor.advice(pool, owner, text)
        except Exception:
            log.debug("crm_weekly: совет наставника owner=%s", owner, exc_info=True)
        if tip:
            text = text + "\n\n" + tip
        if await notify_outbox.enqueue(pool, owner, PREF, text, _markup(bool(tip))):
            sent += 1
            continue
        try:
            await pool.execute("UPDATE crm_weekly_digests SET sent_week = NULL WHERE owner_id = $1", owner)
        except Exception:
            log.warning("crm_weekly: отметку owner=%s не снять", owner, exc_info=True)
    if sent:
        log.info("crm_weekly: сводок отправлено %s", sent)
    return sent


async def set_enabled(pool, owner_id: int, enabled: bool) -> None:
    await pool.execute(
        "INSERT INTO crm_weekly_digests (owner_id, enabled) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()",
        int(owner_id), bool(enabled))


async def run(pool, bot=None) -> None:
    log.info("crm_weekly: starting")
    while True:
        try:
            await send_due(pool)
        except Exception:
            log.exception("crm_weekly: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)

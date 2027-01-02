"""Утренний план продавца: одно сообщение в 9 утра, что сделать в CRM сегодня.

ЗАЧЕМ. Срезы «Просрочено», «Остывают», «Обещания» видны, только если открыть
«Клиентов». План приходит сам, в начале рабочего дня владельца: что горит,
с кем, и кнопка в CRM. Новых экранов и кнопок в мини-аппе нет.

ПРАВИЛА.
* 9:00–11:59 по поясу владельца (тот же пояс, что у тихих часов,
  notification_settings.tz); позже план не досылается — день уже начался.
* Один план в день: местная дата в crm_morning_plans.sent_on, отметка
  ставится атомарно до отправки.
* Пустой план не присылается. Владельцы без открытых сделок, открытых
  обещаний и недавних покупок не перебираются вовсе.
* Отключить — кнопкой в сообщении (bot/handlers/crm.py, crmplan:off).
* Только переписка владельца с его клиентами: клиентам не уходит ничего.
"""
from __future__ import annotations

import asyncio
import html
import logging

log = logging.getLogger(__name__)

from services.unpaid_invoices import OLD_DAYS as UNPAID_OLD_DAYS

SWEEP_EVERY_S = 600.0
HOUR_FROM, HOUR_TO = 9, 12
PREF = "lead_reminder"
NAMES = 3
WAIT_MIN_DEFAULT, WAIT_MAX = 15, "3 days"

_NAME = ("COALESCE(NULLIF(TRIM(COALESCE(uc.first_name,'') || ' ' || COALESCE(uc.last_name,'')), ''), "
         "'@' || NULLIF(uc.username, ''), 'без имени')")

# Владельцы, у кого сейчас 9–12 утра, план сегодня ещё не уходил и есть с чем
# работать. Отметка ставится здесь же: второй процесс владельца не возьмёт.
_CLAIM_SQL = f"""
WITH due AS (
    SELECT o.owner_id, (NOW() AT TIME ZONE o.tz)::date AS today
      FROM (SELECT x.owner_id, COALESCE(ns.tz, 'Europe/Moscow') AS tz
              FROM (SELECT DISTINCT owner_id FROM contact_crm
                     WHERE stage IN ('lead','contact','proposal','negotiation')
                    UNION
                    SELECT DISTINCT owner_id FROM crm_promises WHERE status = 'open'
                    UNION
                    SELECT DISTINCT owner_id FROM bot_sales_orders
                     WHERE created_at > NOW() - INTERVAL '22 days'
                    UNION
                    -- Забытый счёт — ровно тот случай, когда другой работы у
                    -- владельца может не быть вовсе: заказ старше 22 дней, и
                    -- без этой ветки план про него молчал бы навсегда. Условие
                    -- то же, что в services/unpaid_invoices.
                    SELECT DISTINCT owner_id FROM bot_sales_orders
                     WHERE invoice_sent_at IS NOT NULL AND paid_at IS NULL
                       AND status <> 'cancelled'
                       AND invoice_sent_at > NOW() - INTERVAL '{UNPAID_OLD_DAYS} days'
                    UNION
                    SELECT DISTINCT owner_id FROM crm_aftercare_marks
                     WHERE kind = 'unhappy' AND created_at > NOW() - INTERVAL '1 day') x
              LEFT JOIN notification_settings ns ON ns.user_id = x.owner_id) o
      LEFT JOIN crm_morning_plans mp ON mp.owner_id = o.owner_id
     WHERE COALESCE(mp.enabled, TRUE)
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE o.tz) >= {HOUR_FROM}
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE o.tz) < {HOUR_TO}
       AND (mp.sent_on IS NULL OR mp.sent_on < (NOW() AT TIME ZONE o.tz)::date)
     LIMIT 200
)
INSERT INTO crm_morning_plans (owner_id, sent_on)
SELECT owner_id, today FROM due
ON CONFLICT (owner_id) DO UPDATE SET sent_on = EXCLUDED.sent_on, updated_at = NOW()
 WHERE crm_morning_plans.enabled
   AND (crm_morning_plans.sent_on IS NULL OR crm_morning_plans.sent_on < EXCLUDED.sent_on)
RETURNING owner_id
"""


async def gather(pool, owner_id: int) -> dict:
    """Числа и имена для плана владельца."""
    from services.contacts_hub.crm_engine import COLD_SQL
    from services.crm_promises import BROKEN_SQL

    async def names(sql: str, *extra) -> tuple[int, list[str]]:
        rows = await pool.fetch(sql, owner_id, *extra)
        return len(rows), [str(r["name"]) for r in rows[:NAMES]]

    # «Ждут ответа» — дольше срока ответа из настроек CRM (по умолчанию 15 мин).
    try:
        from services.crm_settings import get as _settings
        wait_min = int((await _settings(pool, owner_id))["reply_target_min"])
    except Exception:
        wait_min = WAIT_MIN_DEFAULT
    out = {}
    out["ours"] = await names(
        f"SELECT DISTINCT ON (uc.id) {_NAME} AS name FROM crm_promises p "
        f"JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = p.owner_id "
        f"WHERE p.owner_id = $1 AND p.who = 'us' AND {BROKEN_SQL} LIMIT 50")
    out["overdue"] = await names(
        f"SELECT {_NAME} AS name FROM contact_crm cc "
        f"JOIN unified_contacts uc ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id "
        f"WHERE cc.owner_id = $1 AND cc.next_reminder_at < NOW() "
        f"ORDER BY cc.next_reminder_at LIMIT 50")
    out["today"] = await names(
        f"SELECT {_NAME} AS name FROM contact_crm cc "
        f"JOIN unified_contacts uc ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id "
        f"WHERE cc.owner_id = $1 AND cc.next_reminder_at >= NOW() "
        f"AND cc.next_reminder_at < NOW() + INTERVAL '14 hours' "
        f"ORDER BY cc.next_reminder_at LIMIT 50")
    # Ждут ответа человека: последнее сообщение разговора в релее бота или в
    # Хранилище — от клиента, старше срока ответа и не старше 3 дней (что старше —
    # уже не «ждёт», а потерян; это видно во «Входящих»). Бот-продавец сюда не
    # идёт: он отвечает сам. Ответы аккаунтам флота — тоже.
    out["waiting"] = await names(f"""
        SELECT name FROM (
            SELECT DISTINCT ON (s.id) COALESCE(NULLIF(s.first_name, ''), '@' || NULLIF(s.username, ''),
                   'без имени') AS name, m.direction, m.created_at AS at
              FROM relay_sessions s
              JOIN managed_bots b ON b.bot_id = s.bot_id
              JOIN relay_messages m ON m.session_id = s.id
             WHERE b.added_by = $1 AND m.created_at > NOW() - INTERVAL '{WAIT_MAX}'
             ORDER BY s.id, m.created_at DESC) r
         WHERE r.direction = 'in' AND r.at < NOW() - make_interval(mins => $2)
        UNION ALL
        SELECT name FROM (
            SELECT DISTINCT ON (v.chat_id) COALESCE(NULLIF(v.peer_name, ''), '@' || NULLIF(v.peer_username, ''),
                   'без имени') AS name, v.direction, COALESCE(v.msg_date, v.created_at) AS at
              FROM vault_messages v
             WHERE v.owner_id = $1 AND v.chat_id > 0 AND NOT v.is_deleted
               AND COALESCE(v.msg_date, v.created_at) > NOW() - INTERVAL '{WAIT_MAX}'
             ORDER BY v.chat_id, COALESCE(v.msg_date, v.created_at) DESC) v
         WHERE v.direction = 'in' AND v.at < NOW() - make_interval(mins => $2)
        LIMIT 50""", wait_min)
    out["theirs"] = await names(
        f"SELECT DISTINCT ON (uc.id) {_NAME} AS name FROM crm_promises p "
        f"JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = p.owner_id "
        f"WHERE p.owner_id = $1 AND p.who = 'client' AND {BROKEN_SQL} LIMIT 50")
    try:
        from services.crm_promises import wish_groups
        out["wish_groups"] = await wish_groups(pool, owner_id, limit=3)
    except Exception:
        log.debug("crm_morning_plan: желания недоступны", exc_info=True)
    # Повторные продажи (services/crm_repeat): «пора повторить» — с
    # контрольной группой, чтобы было видно, приносит ли строка деньги.
    try:
        from services import crm_holdout, crm_repeat
        rep = await crm_repeat.scan(pool, owner_id)
        due = rep["due"]
        if due:
            # У покупателя бота карточки может не быть вовсе: его номер лежит
            # прямо в строке, и в контрольную группу он входит по нему, а не
            # по карточке, которой нет (services/crm_repeat).
            cids = [d["contact_id"] for d in due if d.get("contact_id")]
            tg = {str(r["id"]): r["telegram_user_id"] for r in await pool.fetch(
                "SELECT id, telegram_user_id FROM unified_contacts WHERE owner_id = $1 "
                "AND id = ANY($2::uuid[]) AND telegram_user_id IS NOT NULL",
                owner_id, cids)} if cids else {}
            no_card = {int(d["tg_user_id"]) for d in due
                       if not d.get("contact_id") and int(d.get("tg_user_id") or 0)}
            pct = int((await _settings(pool, owner_id)).get("holdout_pct", 10))
            on = await crm_holdout.split(pool, owner_id, "repeat_due",
                                         list(tg.values()) + sorted(no_card), pct)
            def _on(d):
                cid = d.get("contact_id")
                if cid:
                    return cid not in tg or tg[cid] in on
                num = int(d.get("tg_user_id") or 0)
                return not num or num in on
            due = [d for d in due if _on(d)]
        out["repeat"] = (len(due), [d["name"] for d in due[:NAMES]])
        out["comeback"] = (len(rep["comeback"]), [d["name"] for d in rep["comeback"][:NAMES]])
    except Exception:
        log.debug("crm_morning_plan: повторные продажи недоступны", exc_info=True)
    # После покупки (services/crm_aftercare): недовольные, «спросить, как
    # покупка» и просьба об отзыве у всех покупателей. Без ИИ.
    try:
        from services import crm_aftercare
        ac = await crm_aftercare.due(pool, owner_id)
        for key, src in (("unhappy", "unhappy"), ("aftercheck", "check"), ("review", "review")):
            out[key] = (len(ac[src]), [x["name"] for x in ac[src][:NAMES]])
        out["_aftercare"] = ac
    except Exception:
        log.debug("crm_morning_plan: после покупки недоступно", exc_info=True)
    # Жизненные поводы (services/crm_life_events): дата, которую клиент назвал сам.
    try:
        from services import crm_life_events
        from services.crm_promises import owner_tz
        from datetime import datetime as _dt
        ev = await crm_life_events.due(pool, owner_id, _dt.now(await owner_tz(pool, owner_id)).date())
        out["occasion"] = (len(ev), [f"{x['name']} ({crm_life_events.label(x['kind'])} {x['date']:%d.%m})"
                                     for x in ev[:NAMES]])
        out["_occasions"] = ev
    except Exception:
        log.debug("crm_morning_plan: поводы недоступны", exc_info=True)
    # Риск возврата (services/crm_return_risk): открытый заказ, а клиент в
    # переписке с ботом сомневался или спрашивал про возврат. Без ИИ.
    try:
        from services import crm_return_risk
        rr = await crm_return_risk.for_owner(pool, owner_id)
        out["return_risk"] = (len(rr), [x["name"] for x in rr[:NAMES]])
    except Exception:
        log.debug("crm_morning_plan: риск возврата недоступен", exc_info=True)
    # Цена стала как просили (services/crm_wait_price): только тем, кто просил сообщить.
    try:
        from services import crm_wait_price
        wp = await crm_wait_price.for_owner(pool, owner_id)
        out["wait_price"] = (len(wp), [crm_wait_price.label(x) for x in wp[:NAMES]])
    except Exception:
        log.debug("crm_morning_plan: цена ожидания недоступна", exc_info=True)
    # Счета без оплаты (services/unpaid_invoices): деньги уже обещаны и ещё не
    # пришли — дороже этого в плане нет ничего. Суммы ПО ВАЛЮТАМ.
    try:
        from services import unpaid_invoices as _ui
        got = await _ui.waiting(pool, owner_id)
        if got:
            out["unpaid"] = got
    except Exception:
        log.debug("crm_morning_plan: счета без оплаты недоступны", exc_info=True)
    out["cold"] = await names(
        f"SELECT {_NAME} AS name FROM contact_crm cc "
        f"JOIN unified_contacts uc ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id "
        f"WHERE cc.owner_id = $1 AND {COLD_SQL} "
        f"ORDER BY cc.deal_value DESC NULLS LAST LIMIT 50")
    return out


def _who(names: list[str], n: int) -> str:
    shown = ", ".join(html.escape(x) for x in names)
    return shown + (f" и ещё {n - len(names)}" if n > len(names) else "")


def plan_text(data: dict) -> str | None:
    """Текст плана; None — сегодня нечего сказать. ЧИСТАЯ.

    Порядок — что дороже стоит: наши нарушенные обещания, недовольные после
    покупки, клиенты, которые ждут ответа в релее и Хранилище, просроченные
    напоминания, напоминания на сегодня, клиенты, не выполнившие обещание,
    открытые заказы с риском возврата (успокоить насчёт возврата до отправки),
    остывающие сделки (самые крупные первыми)."""
    rows = []
    # Счёт без оплаты — деньги, которые уже обещаны и ещё не пришли, поэтому
    # строка идёт первой. Дату ставим ТОЛЬКО когда она есть: «самый старый с —»
    # хуже, чем строка без даты.
    unpaid = data.get("unpaid") or None
    if unpaid and int(unpaid.get("count") or 0):
        from services import unpaid_invoices as _ui
        money = _ui.money_text(unpaid.get("money"))
        old_at = unpaid.get("oldest")
        rows.append("💳 Счета без оплаты — " + str(int(unpaid["count"]))
                    + (f" на {html.escape(money)}" if money else "")
                    + (f"; самый старый с {old_at:%d.%m}"
                       if hasattr(old_at, "strftime") else ""))
    spec = (("ours", "🔴 Наши обещания, срок прошёл"),
            ("unhappy", "😟 Недовольны после покупки"),
            ("waiting", "💬 Ждут вашего ответа"),
            ("overdue", "⏰ Просроченные напоминания"),
            ("today", "📅 Напоминания на сегодня"),
            ("theirs", "🤝 Клиент не выполнил обещание"),
            ("return_risk", "↩️ Могут вернуть заказ"),
            ("cold", "🧊 Остывают, неделю без касаний"),
            ("repeat", "🔁 Пора повторить покупку"),
            ("comeback", "↩️ Есть повод вернуть"),
            ("occasion", "🎉 Повод поздравить"),
            ("wait_price", "💸 Цена стала как просили (ждут сообщения)"),
            ("aftercheck", "🙂 Спросить, как покупка"),
            ("review", "⭐ Попросить отзыв у всех покупателей"))
    for key, label in spec:
        n, names = data.get(key) or (0, [])
        if n:
            rows.append(f"{label} — {n}: {_who(names, n)}")
    groups = data.get("wish_groups") or []
    if groups:
        # Что просят, а нет: повод для закупки или предзаказа. Писать можно
        # только тем, кто сам просил сообщить, — их число в скобках.
        rows.append("🛍 Просили, а у вас нет: " + "; ".join(
            f"{html.escape(g['item'])} — {g['n']}"
            + (f" (ждут сообщения {g['waiting']})" if g.get("waiting") else "")
            for g in groups))
    if not rows:
        return None
    return "☀️ <b>План на сегодня в CRM</b>\n\n" + "\n".join(rows)


def plan_door(data: dict) -> tuple[str, str]:
    """Куда ведёт кнопка плана: (метка, якорь). ЧИСТАЯ.

    Кнопка вела в общую CRM, хотя первая же строка плана говорит, где горит:
    владелец читал «наши обещания, срок прошёл — 3», нажимал «Открыть CRM» и
    искал эти три штуки сам. Дверь выбирается по тому, что план и сказал.
    """
    ours = (data.get("ours") or (0, []))[0]
    theirs = (data.get("theirs") or (0, []))[0]
    if ours or theirs:
        return "🤝 Открыть обещания", "#promises"
    # Неоплаченный счёт чинят в «Менеджере продаж»: там у заказа и напоминание
    # об оплате, и переписка с покупателем. Дверь ведёт в раздел «Продажи», где
    # этот экран и стоит: отдельного маршрута к нему из бота нет, и обещать
    # его мы не вправе.
    if int((data.get("unpaid") or {}).get("count") or 0):
        return "💳 Открыть продажи", "#section:sales"
    groups = data.get("wish_groups") or []
    if any(int(g.get("waiting") or 0) for g in groups):
        return "🧾 Кому сообщить о товаре", "#wishes:waiting"
    if groups:
        return "🧾 Открыть желания", "#wishes"
    return "💼 Открыть CRM", "#crm"


def _markup(data: dict | None = None):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    rows = []
    label, anchor = plan_door(data or {})
    try:
        from config import MINI_APP_URL
        from bot.handlers.botmother_menu import _valid_mini_app_url
        url = _valid_mini_app_url((MINI_APP_URL or "").split("#")[0])
        if url:
            rows.append([InlineKeyboardButton(text=label, web_app=WebAppInfo(url=url + anchor))])
    except Exception:
        log.debug("crm_morning_plan: кнопка CRM недоступна", exc_info=True)
    rows.append([InlineKeyboardButton(text="Не присылать план", callback_data="crmplan:off")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_due(pool) -> int:
    """Один обход: сколько планов поставлено в доставку."""
    from services import notify_outbox

    sent = 0
    for r in await pool.fetch(_CLAIM_SQL):
        owner = int(r["owner_id"])
        try:
            data = await gather(pool, owner)
            text = plan_text(data)
        except Exception:
            log.warning("crm_morning_plan: план owner=%s не собрать", owner, exc_info=True)
            continue
        if not text:
            continue
        if await notify_outbox.enqueue(pool, owner, PREF, text, _markup(data)):
            sent += 1
            if data.get("_aftercare"):
                from services.crm_aftercare import mark_shown
                await mark_shown(pool, owner, data["_aftercare"])
            if data.get("_occasions"):
                from services.crm_life_events import mark_noted
                await mark_noted(pool, owner, data["_occasions"])
            continue
        # Очередь не взяла — снять отметку: следующий обход в окне 9–12 повторит.
        try:
            await pool.execute("UPDATE crm_morning_plans SET sent_on = NULL WHERE owner_id = $1", owner)
        except Exception:
            log.warning("crm_morning_plan: отметку owner=%s не снять", owner, exc_info=True)
    if sent:
        log.info("crm_morning_plan: планов отправлено %s", sent)
    return sent


async def set_enabled(pool, owner_id: int, enabled: bool) -> None:
    await pool.execute(
        "INSERT INTO crm_morning_plans (owner_id, enabled) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()",
        int(owner_id), bool(enabled))


async def run(pool, bot=None) -> None:
    log.info("crm_morning_plan: starting")
    while True:
        try:
            await send_due(pool)
        except Exception:
            log.exception("crm_morning_plan: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)

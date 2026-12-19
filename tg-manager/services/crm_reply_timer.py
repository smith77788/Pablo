"""Гарантия ответа: подсказка владельцу, пока клиент ещё ждёт ответа в срок.

ЗАЧЕМ. Срок ответа бизнес задаёт в настройках CRM (crm_settings,
reply_target_min, по умолчанию 15 минут). Утренний план показывает, кто ждёт
со вчера, но клиент, написавший днём, остывает за час. Здесь — живой таймер:
клиент написал и ждёт уже 2/3 срока (10 минут из 15) — владельцу одно
сообщение со всеми, кто ждёт, и кнопкой во «Входящие». Подсказка приходит до
срока, чтобы успеть ответить вовремя, а не после него.

ПРАВИЛА.
* Только разговоры самого бизнеса: релей ботов (relay_sessions) и Хранилище
  (vault_messages, то же решение «ждёт ответа», что у списка в Хранилище:
  services/vault_dialogs.waiting_chats). Бот-продавец отвечает сам и сюда не
  идёт. Аккаунты флота — тоже.
* Передачу от бота-продавца, по которой пульт продаж (services/sales_desk)
  ещё не напомнил, пропускаем: про неё напоминает пульт, дважды не надо.
* Одно напоминание на последнее сообщение клиента (crm_reply_nudges).
  Клиент написал снова — новое напоминание.
* Не дольше WINDOW_H: что старше, уже в утреннем плане.
* Тихие часы владельца — молчим (не копим: к утру это уже план).
* Выключить — кнопкой в сообщении или в настройках CRM.
* Клиентам не уходит ничего.
"""
from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timezone

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 180.0
WINDOW_H = 6  # в SQL ниже — тем же числом: '6 hours'
PREF = "lead_reminder"
SHOW = 5


def warn_after(target_min: int) -> int:
    """Через сколько минут ожидания подсказывать: 2/3 срока, не меньше минуты. ЧИСТАЯ."""
    return max(1, int(target_min) * 2 // 3)

# Владельцы, кому клиент писал за окно, и кто напоминания не выключил.
_OWNERS_SQL = """
SELECT DISTINCT o.owner_id FROM (
    SELECT b.added_by AS owner_id
      FROM relay_messages m
      JOIN relay_sessions s ON s.id = m.session_id
      JOIN managed_bots b ON b.bot_id = s.bot_id
     WHERE m.direction = 'in' AND m.created_at > NOW() - INTERVAL '6 hours'
    UNION
    SELECT v.owner_id FROM vault_messages v
     WHERE v.direction = 'in' AND v.chat_id > 0 AND NOT v.is_deleted
       AND COALESCE(v.msg_date, v.created_at) > NOW() - INTERVAL '6 hours'
) o
LEFT JOIN crm_settings cs ON cs.owner_id = o.owner_id
WHERE o.owner_id IS NOT NULL AND COALESCE(cs.reply_nudge, TRUE)
LIMIT 500
"""

# Разговоры релея, где последнее сообщение — от клиента и старше срока.
_RELAY_SQL = """
SELECT r.id AS conv_id, r.user_id, r.name, r.at, r.bot FROM (
    SELECT DISTINCT ON (s.id) s.id, s.bot_id, s.user_id,
           COALESCE(NULLIF(s.first_name, ''), '@' || NULLIF(s.username, ''), 'без имени') AS name,
           COALESCE('@' || NULLIF(b.username, ''), NULLIF(b.first_name, ''), 'бот') AS bot,
           m.direction, m.created_at AS at
      FROM relay_sessions s
      JOIN managed_bots b ON b.bot_id = s.bot_id
      JOIN relay_messages m ON m.session_id = s.id
     WHERE b.added_by = $1 AND m.created_at > NOW() - INTERVAL '6 hours'
     ORDER BY s.id, m.created_at DESC) r
 WHERE r.direction = 'in' AND r.at < NOW() - make_interval(mins => $2)
   AND NOT EXISTS (
       SELECT 1 FROM bot_sales_dialogs d
        WHERE d.bot_id = r.bot_id AND d.customer_chat_id = r.user_id
          AND d.handed_off AND d.handoff_reminded_at IS NULL)
 ORDER BY r.at
 LIMIT 50
"""

# Отметить, про какие сообщения напоминаем. Возвращает только новые: про то же
# последнее входящее второй раз не напоминаем.
_CLAIM_SQL = """
INSERT INTO crm_reply_nudges (owner_id, source, conv_id, last_in_at)
SELECT $1, x.source, x.conv_id, x.at
  FROM unnest($2::text[], $3::bigint[], $4::timestamptz[]) AS x(source, conv_id, at)
ON CONFLICT (owner_id, source, conv_id) DO UPDATE
   SET last_in_at = EXCLUDED.last_in_at, sent_at = NOW()
 WHERE crm_reply_nudges.last_in_at < EXCLUDED.last_in_at
RETURNING source, conv_id
"""


def _aware(at):
    if isinstance(at, str):
        at = datetime.fromisoformat(at.replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def waited(at, now: datetime) -> str:
    """«23 мин», «1 ч 5 мин». ЧИСТАЯ."""
    mins = max(0, int((now - _aware(at)).total_seconds() // 60))
    if mins < 60:
        return f"{mins} мин"
    h, m = divmod(mins, 60)
    return f"{h} ч" + (f" {m} мин" if m else "")


def nudge_text(items: list[dict], target_min: int, now: datetime) -> str | None:
    """Текст напоминания; None — некого. ЧИСТАЯ. Дольше всех ждёт — первым."""
    if not items:
        return None
    items = sorted(items, key=lambda x: _aware(x["at"]))
    head = (f"⏱ <b>Клиент ждёт ответа, ваш срок — {int(target_min)} мин</b>" if len(items) == 1
            else f"⏱ <b>Ждут ответа: {len(items)}, ваш срок — {int(target_min)} мин</b>")
    lines = [head]
    for x in items[:SHOW]:
        where = f" ({html.escape(str(x['where']))})" if x.get("where") else ""
        lines.append(f"• {html.escape(str(x['name']))}{where} — {waited(x['at'], now)}")
    if len(items) > SHOW:
        lines.append(f"и ещё {len(items) - SHOW}")
    return "\n".join(lines)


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
        log.debug("crm_reply_timer: кнопка входящих недоступна", exc_info=True)
    rows.append([InlineKeyboardButton(text="Не напоминать", callback_data="crmplan:nudgeoff")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def waiting(pool, owner_id: int, after_min: int) -> list[dict]:
    """Кто ждёт ответа дольше after_min минут, не дольше окна."""
    out = [{"source": "relay", "conv_id": int(r["conv_id"]), "user_id": int(r["user_id"]), "name": r["name"],
            "at": _aware(r["at"]), "where": r["bot"]}
           for r in await pool.fetch(_RELAY_SQL, int(owner_id), int(after_min))]
    try:
        from services import vault_dialogs
        now = datetime.now(timezone.utc)
        for w in await vault_dialogs.waiting_chats(pool, owner_id, days=1):
            at = _aware(w["since"])
            age = (now - at).total_seconds() / 60
            if after_min <= age <= WINDOW_H * 60:
                out.append({"source": "vault", "conv_id": int(w["chat_id"]), "user_id": int(w["chat_id"]),
                            "name": w["peer_name"], "at": at, "where": "Telegram"})
    except Exception:
        log.debug("crm_reply_timer: Хранилище недоступно owner=%s", owner_id, exc_info=True)
    return out


async def nudge_owner(pool, owner_id: int) -> bool:
    """Одно напоминание владельцу, если есть новые ждущие. True — отправлено."""
    from services import crm_settings, notify_outbox, quiet_hours

    st = await crm_settings.get(pool, owner_id)
    if not st.get("reply_nudge", True):
        return False
    target = int(st["reply_target_min"])
    items = await waiting(pool, owner_id, warn_after(target))
    if not items:
        return False
    if await quiet_hours.should_hold(pool, int(owner_id), PREF):
        return False
    # Контрольная группа (services/crm_holdout): по части клиентов подсказки
    # нет, чтобы было видно, приносит ли она деньги.
    from services import crm_holdout
    on = await crm_holdout.split(pool, owner_id, "reply_timer", [x["user_id"] for x in items],
                                 int(st.get("holdout_pct", 10)))
    items = [x for x in items if x["user_id"] in on]
    if not items:
        return False
    claimed = await pool.fetch(
        _CLAIM_SQL, int(owner_id), [x["source"] for x in items],
        [x["conv_id"] for x in items], [x["at"] for x in items])
    fresh = {(r["source"], int(r["conv_id"])) for r in claimed}
    if not fresh:
        return False
    # В сообщении — все, кто ждёт сейчас: новый ждущий напоминает и про старых.
    text = nudge_text(items, target, datetime.now(timezone.utc))
    if text and await notify_outbox.enqueue(pool, int(owner_id), PREF, text, _markup()):
        return True
    # Очередь не взяла — снять отметки, следующий обход повторит.
    try:
        await pool.execute(
            "DELETE FROM crm_reply_nudges WHERE owner_id = $1 "
            "AND (source, conv_id) IN (SELECT * FROM unnest($2::text[], $3::bigint[]))",
            int(owner_id), [s for s, _ in fresh], [c for _, c in fresh])
    except Exception:
        log.warning("crm_reply_timer: отметки owner=%s не снять", owner_id, exc_info=True)
    return False


async def sweep(pool) -> int:
    sent = 0
    for r in await pool.fetch(_OWNERS_SQL):
        try:
            sent += bool(await nudge_owner(pool, int(r["owner_id"])))
        except Exception:
            log.warning("crm_reply_timer: owner=%s не обработан", r["owner_id"], exc_info=True)
    try:
        await pool.execute("DELETE FROM crm_reply_nudges WHERE sent_at < NOW() - INTERVAL '7 days'")
    except Exception:
        log.debug("crm_reply_timer: уборка не удалась", exc_info=True)
    if sent:
        log.info("crm_reply_timer: напоминаний %s", sent)
    return sent


async def set_enabled(pool, owner_id: int, enabled: bool) -> None:
    await pool.execute(
        "INSERT INTO crm_settings (owner_id, reply_nudge) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET reply_nudge = EXCLUDED.reply_nudge, updated_at = NOW()",
        int(owner_id), bool(enabled))


async def run(pool, bot=None) -> None:
    log.info("crm_reply_timer: starting")
    while True:
        try:
            await sweep(pool)
        except Exception:
            log.exception("crm_reply_timer: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)

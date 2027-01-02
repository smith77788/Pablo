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
from datetime import datetime, timedelta, timezone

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
RETURNING source, conv_id, last_in_at, sent_at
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


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def receipt_stamp(at) -> int:
    delta = _aware(at) - _EPOCH
    return delta.days * 86400_000000 + delta.seconds * 1_000000 + delta.microseconds


def parse_receipt_stamp(value: str) -> datetime:
    return _EPOCH + timedelta(microseconds=int(value))


def _markup(items=(), *, batch_at=None):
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
    # A timestamp watermark is not a unique Telegram message identity.
    # Keep individual resolution in the existing inbox; never expose a stale
    # one-click mutation, especially when routed to a group notification topic.
    stop_data = ("crmplan:nudgeoff" if batch_at is None
                 else f"crmplan:nudgeoff:{receipt_stamp(batch_at)}")
    rows.append([InlineKeyboardButton(text="Не напоминать", callback_data=stop_data)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def waiting(pool, owner_id: int, after_min: int, *, bot_id: int | None = None, strict_vault: bool = False) -> list[dict]:
    """Кто ждёт ответа дольше after_min минут, не дольше окна."""
    non_clients = {int(owner_id)}
    if type(bot_id) is int and bot_id > 0:
        non_clients.add(bot_id)
    owned_bots = await pool.fetch("SELECT bot_id FROM managed_bots WHERE added_by=$1", int(owner_id))
    non_clients.update(int(r["bot_id"]) for r in owned_bots if r["bot_id"] is not None)
    out = [{"source": "relay", "conv_id": int(r["conv_id"]), "user_id": int(r["user_id"]), "name": r["name"],
            "at": _aware(r["at"]), "where": r["bot"]}
           for r in await pool.fetch(_RELAY_SQL, int(owner_id), int(after_min))
           if int(r["user_id"]) > 0 and int(r["user_id"]) not in non_clients]
    try:
        from services import vault_dialogs
        now = datetime.now(timezone.utc)
        for w in await vault_dialogs.waiting_chats(pool, owner_id, days=1):
            at = _aware(w["since"])
            age = (now - at).total_seconds() / 60
            if (after_min <= age <= WINDOW_H * 60 and int(w["chat_id"]) > 0
                    and int(w["chat_id"]) not in non_clients):
                out.append({"source": "vault", "conv_id": int(w["chat_id"]), "user_id": int(w["chat_id"]),
                            "name": w["peer_name"], "at": at, "where": "Telegram"})
    except Exception:
        if strict_vault:
            raise
        log.debug("crm_reply_timer: Хранилище недоступно owner=%s", owner_id, exc_info=True)
    return out


def _receipt_key(item):
    return item["source"], int(item["conv_id"]), _aware(item["at"])


async def _release_receipts(pool, owner_id: int, batch_at, keys) -> None:
    """Release omitted exact receipts, never another owner or newer batch."""
    if not keys:
        return
    keys = list(keys)
    await pool.execute(
        """DELETE FROM crm_reply_nudges n USING
           unnest($2::text[], $3::bigint[], $4::timestamptz[]) AS x(source,conv_id,at)
           WHERE n.owner_id=$1 AND n.source=x.source AND n.conv_id=x.conv_id
             AND n.last_in_at=x.at AND n.sent_at=$5""",
        int(owner_id), [v[0] for v in keys], [v[1] for v in keys], [v[2] for v in keys], _aware(batch_at))


async def nudge_owner(pool, owner_id: int, *, bot_id: int | None = None) -> bool:
    """Одно напоминание владельцу, если есть новые ждущие. True — отправлено."""
    from services import crm_settings, notify_outbox, quiet_hours

    st = await crm_settings.get(pool, owner_id)
    if not st.get("reply_nudge", True):
        return False
    target = int(st["reply_target_min"])
    items = await waiting(pool, owner_id, warn_after(target), bot_id=bot_id)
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
    # An answer may have arrived during the preferences/holdout queries.
    # Do not claim a stale version or replace it by a new, unreviewed one.
    current = {_receipt_key(x) for x in await waiting(pool, owner_id, warn_after(target), bot_id=bot_id)}
    items = [x for x in items if _receipt_key(x) in current]
    if not items:
        return False
    claimed = await pool.fetch(
        _CLAIM_SQL, int(owner_id), [x["source"] for x in items],
        [x["conv_id"] for x in items], [x["at"] for x in items])
    fresh = {(r["source"], int(r["conv_id"]), _aware(r["last_in_at"])) for r in claimed}
    if not fresh:
        return False
    # Only freshly claimed versions can be mentioned; an older reminder must
    # never ride along with another client's new incoming message.
    batch_at = _aware(claimed[0]["sent_at"])
    enqueued = False
    try:
        current = {_receipt_key(x) for x in await waiting(pool, owner_id, warn_after(target),
                                                 bot_id=bot_id, strict_vault=True)}
        items = [x for x in items if _receipt_key(x) in fresh and _receipt_key(x) in current]
        # Do not consume an unsent receipt when a temporarily hidden
        # conversation is omitted from the final batch.
        await _release_receipts(pool, owner_id, batch_at, fresh - {_receipt_key(x) for x in items})
        text = nudge_text(items, target, datetime.now(timezone.utc))
        if text:
            enqueued = await notify_outbox.enqueue(pool, int(owner_id), PREF, text,
                                                   _markup(items, batch_at=batch_at))
        return enqueued
    finally:
        if not enqueued:
            # Roll back only these exact receipts, never a newer concurrent claim.
            try:
                await _release_receipts(pool, owner_id, batch_at, fresh)
            except Exception:
                log.warning("crm_reply_timer: отметки owner=%s не снять", owner_id, exc_info=True)


def queued_batch(markup):
    """Read the timer's own durable batch marker, not other lead reminders."""
    for row in getattr(markup, "inline_keyboard", []) or []:
        for button in row:
            data = getattr(button, "callback_data", None) or ""
            if data.startswith("crmplan:nudgeoff:"):
                return parse_receipt_stamp(data.split(":", 2)[2])
    return None


async def refresh_queued_batch(pool, owner_id: int, at: datetime, *, bot_id: int | None = None):
    """Re-read only the exact pending versions before a deferred delivery."""
    from services import crm_settings
    st = await crm_settings.get(pool, owner_id)
    receipts = await pool.fetch(
        "SELECT source, conv_id, last_in_at FROM crm_reply_nudges WHERE owner_id=$1 AND sent_at=$2",
        int(owner_id), _aware(at))
    expected = {(r["source"], int(r["conv_id"]), _aware(r["last_in_at"])) for r in receipts}
    if not expected:
        return None
    if not st.get("reply_nudge", True):
        await _release_receipts(pool, owner_id, at, expected)
        return None
    target = int(st["reply_target_min"])
    current = await waiting(pool, owner_id, warn_after(target), bot_id=bot_id, strict_vault=True)
    items = [x for x in current if _receipt_key(x) in expected]
    # This can be retried after a transient database error; do not send a
    # partial batch while the outcome of a required release is unknown.
    await _release_receipts(pool, owner_id, at, expected - {_receipt_key(x) for x in items})
    text = nudge_text(items, target, datetime.now(timezone.utc))
    return (text, _markup(items, batch_at=at)) if text else None


async def sweep(pool, *, bot_id: int | None = None) -> int:
    sent = 0
    for r in await pool.fetch(_OWNERS_SQL):
        try:
            sent += bool(await nudge_owner(pool, int(r["owner_id"]), bot_id=bot_id))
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
            await sweep(pool, bot_id=getattr(bot, "id", None))
        except Exception:
            log.exception("crm_reply_timer: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)

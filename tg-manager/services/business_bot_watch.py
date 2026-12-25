"""Присмотр за бизнес-ботом Infragram на аккаунтах флота (24.12.2026).

Подключение ставит services/account_business_bot; здесь — то, что держит его
живым и честным, когда оно уже стоит:

  • СВЕРКА С TELEGRAM. Апдейт business_connection бот может пропустить (выкладка,
    простой больше суток), и тогда карточка говорит «Подключён», а клиенту никто
    не отвечает. Раз в RECONCILE_EVERY_S сторож спрашивает у Telegram каждое
    подключение (getBusinessConnection) и пишет правду: снятое, урезанные права.
  • ТРЕВОГА ВЛАДЕЛЬЦУ. Бота убрали из «Чат-ботов» на самом аккаунте или сняли
    право отвечать — владелец узнаёт в течение минуты, с кнопкой на аккаунт.
    Тревога лежит строкой в account_business_bot.alert: не теряется на сбое
    доставки и не уходит дважды при нескольких процессах (FOR UPDATE SKIP LOCKED).
  • СВОИ — НЕ КЛИЕНТЫ. Аккаунты одного владельца переписываются между собой
    (прогрев, проверки). Менеджер продаж отвечал бы на это как клиенту, а два
    аккаунта с менеджером — друг другу без конца. Такие сообщения бот
    принимает и молчит (bot/handlers/fleet_business).
"""
from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

from services import account_business_bot as bb

log = logging.getLogger(__name__)

RECONCILE_EVERY_S = 6 * 3600
_RECONCILE_BATCH = 100
_ALERT_BATCH = 50
_RECONCILE_GAP_S = 0.3  # между запросами к Telegram — без залпа

# Ответы Telegram, после которых подключения больше нет.
_GONE_MARKERS = ("BUSINESS_CONNECTION_INVALID", "BUSINESS_CONNECTION_NOT_ALLOWED",
                 "NOT FOUND", "CONNECTION_ID_INVALID")


def rights_of(bc: Any) -> dict:
    """Снимок прав BusinessConnection (Bot API 9: rights; раньше — can_reply)."""
    rights = getattr(bc, "rights", None)
    if rights is not None:
        try:
            return {k: v for k, v in rights.model_dump(exclude_none=True).items()
                    if isinstance(v, bool)}
        except Exception:
            return {k: v for k, v in vars(rights).items() if isinstance(v, bool)}
    can_reply = getattr(bc, "can_reply", None)
    return {"can_reply": bool(can_reply)} if can_reply is not None else {}


def can_reply_of(bc: Any) -> bool:
    rights = getattr(bc, "rights", None)
    if rights is not None and getattr(rights, "can_reply", None) is not None:
        return bool(rights.can_reply)
    return bool(getattr(bc, "can_reply", False))


def is_gone_error(exc: BaseException) -> bool:
    """Telegram ответил, что подключения нет (а не временный сбой). ЧИСТАЯ."""
    text = str(exc).upper()
    return any(m in text for m in _GONE_MARKERS)


async def reconcile_once(pool, bot) -> int:
    """Сверить с Telegram подключения, которые давно не сверяли.
    → сколько аккаунтов поменяли состояние."""
    rows = await pool.fetch(
        """SELECT b.account_id, b.connection_id, b.can_reply
             FROM account_business_bot b
             JOIN tg_accounts a ON a.id = b.account_id
            WHERE b.status=$1 AND b.connection_id IS NOT NULL
              AND (b.checked_at IS NULL
                   OR b.checked_at < now() - make_interval(secs => $2::int))
            ORDER BY b.checked_at NULLS FIRST
            LIMIT $3""", bb.CONNECTED, RECONCILE_EVERY_S, _RECONCILE_BATCH)
    changed = 0
    for i, r in enumerate(rows):
        if i:
            await asyncio.sleep(_RECONCILE_GAP_S)
        acc_id = int(r["account_id"])
        try:
            bc = await bot.get_business_connection(business_connection_id=r["connection_id"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not is_gone_error(exc):
                log.debug("business_bot_watch: сверка acc=%s не удалась (%s)",
                          acc_id, type(exc).__name__)
                await pool.execute(
                    "UPDATE account_business_bot SET checked_at=now() WHERE account_id=$1",
                    acc_id)
                continue
            await bb.apply_truth(pool, acc_id, enabled=False, can_reply=False)
            changed += 1
            continue
        enabled = bool(getattr(bc, "is_enabled", True))
        reply = can_reply_of(bc)
        if not enabled or reply != bool(r["can_reply"]):
            changed += 1
        await bb.apply_truth(pool, acc_id, enabled=enabled, can_reply=reply,
                             rights=rights_of(bc))
    return changed


def alert_text(kind: str, label: str) -> str:
    """Текст тревоги владельцу. ЧИСТАЯ."""
    who = html.escape(label or "без имени")
    if kind == "off":
        return (f"🔕 <b>Бизнес-бот отключён на аккаунте {who}</b>\n\n"
                "Бота Infragram убрали из «Чат-ботов» в настройках Telegram для "
                "бизнеса на самом аккаунте. Менеджер продаж больше не отвечает его "
                "клиентам. Если это сделали не вы, откройте аккаунт и нажмите "
                "«Подключить снова».")
    return (f"⚠️ <b>Бизнес-боту на аккаунте {who} сняли право отвечать</b>\n\n"
            "Сообщения клиентов бот видит, но ответить не может, и менеджер продаж "
            "молчит. Верните право отвечать в настройках Telegram для бизнеса "
            "или нажмите в карточке аккаунта «Подключить снова».")


def alert_still_true(kind: str, status: str | None, can_reply: bool) -> bool:
    """Пока тревога ждала отправки, подключение могли вернуть. ЧИСТАЯ."""
    if kind == "off":
        return status == bb.DISABLED
    if kind == "no_reply":
        return status == bb.CONNECTED and not can_reply
    return False


async def drain_alerts(pool, bot) -> int:
    """Отправить владельцам тревоги из очереди. → сколько отправлено."""
    rows = await pool.fetch(
        """WITH picked AS (
               SELECT account_id, alert FROM account_business_bot
                WHERE alert IS NOT NULL
                ORDER BY updated_at LIMIT $1
                FOR UPDATE SKIP LOCKED)
           UPDATE account_business_bot b SET alert=NULL
             FROM picked
            WHERE b.account_id = picked.account_id
        RETURNING b.account_id, picked.alert, b.status, b.can_reply""", _ALERT_BATCH)
    if not rows:
        return 0
    from database import db as _db
    sent = 0
    for r in rows:
        acc_id, kind = int(r["account_id"]), str(r["alert"])
        if not alert_still_true(kind, r["status"], bool(r["can_reply"])):
            continue
        acc = await pool.fetchrow(
            "SELECT owner_id, username, first_name, phone FROM tg_accounts WHERE id=$1",
            acc_id)
        if not acc:
            continue
        label = (f"@{acc['username']}" if acc["username"]
                 else acc["first_name"] or acc["phone"] or f"#{acc_id}")
        ok = await _db.notify_if_enabled(
            pool, bot, int(acc["owner_id"]), "restriction", alert_text(kind, label),
            dedup_key=f"business_bot_{kind}:{acc_id}",
            link={"fn": "openAccount", "arg": acc_id},
            project={"account_id": acc_id})
        if ok is False:
            # Временный сбой доставки: вернуть тревогу в очередь до следующей минуты.
            await pool.execute(
                "UPDATE account_business_bot SET alert=$2 WHERE account_id=$1 AND alert IS NULL",
                acc_id, kind)
            continue
        sent += 1
    return sent


async def is_fleet_peer(pool, connection_id: str | None, user_id: int | None) -> bool:
    """Отправитель — другой аккаунт флота того же владельца, что и аккаунт этого
    бизнес-подключения. Такому менеджер продаж не отвечает. Сам владелец (его
    личный аккаунт) — не «свой»: так он проверяет, как отвечает менеджер."""
    if not connection_id or not user_id:
        return False
    return bool(await pool.fetchval(
        """SELECT 1
             FROM account_business_bot b
             JOIN tg_accounts a ON a.id = b.account_id
             JOIN tg_accounts o ON o.owner_id = a.owner_id
            WHERE b.connection_id=$1 AND o.tg_user_id=$2
              AND o.tg_user_id IS DISTINCT FROM a.tg_user_id
              AND o.tg_user_id <> a.owner_id
            LIMIT 1""", str(connection_id), int(user_id)))

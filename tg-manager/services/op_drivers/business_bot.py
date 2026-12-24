"""Исполнитель «Подключение бота Infragram как бизнес-бота» (services/account_business_bot).

Ставится сам при подключении аккаунта и кнопкой «Подключить ещё раз» в карточке
аккаунта. По каждому аккаунту — строка журнала операции и статус в
account_business_bot; отказ Telegram (в том числе «нужен Premium») не роняет
операцию, а становится понятной причиной в карточке. Общие помощники ядра — как _w.<имя> во время вызова.
"""
from __future__ import annotations

import asyncio
import random

import asyncpg

async def _business_bot_pause() -> None:
    """Между аккаунтами флота — пауза: подключения подряд без зазора выглядят как скрипт."""
    await asyncio.sleep(random.uniform(1.5, 4.0))


async def _exec_business_bot_connect(
    pool: asyncpg.Pool, bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Поставить бота Infragram в «Чат-боты» Telegram Business каждого аккаунта.

    Повтор безопасен (account.updateConnectedBot ставит заданное состояние), но
    уже подключённые в этой операции аккаунты повтор всё равно пропускает —
    по журналу (`completed_targets`), чтобы не тратить подключение сессии.
    """
    from database import db as _db
    from services import account_business_bot as bb

    acc_ids = [int(i) for i in (params.get("account_ids") or [])]
    off = params.get("action") == bb.ACTION_OFF  # кнопка «Отключить» в карточке
    if not acc_ids:
        return {"status": "done", "ok": 0, "failed": 0,
                "summary": "🤖 Аккаунтов для подключения нет."}
    try:
        ident = await bb.bot_identity(bot)
    except Exception as exc:
        why = f"Бот Infragram не ответил Telegram на запрос о себе ({type(exc).__name__})"
        return {"status": "requeue", "reason": why, "summary": f"⏳ {why} — повторим"}
    if not off and (not ident["username"] or not ident["business"]):
        reason = bb._DEFAULT_REASON[bb.BOT_NOT_BUSINESS]
        for acc_id in acc_ids:
            await bb.set_status(pool, acc_id, bb.BOT_NOT_BUSINESS, reason)
            await _w._journal_error(pool, op_id, 1, f"account:{acc_id}",
                                    f"{bb.TITLES[bb.BOT_NOT_BUSINESS]}: {reason}")
        return {"status": "failed", "ok": 0, "failed": len(acc_ids),
                "summary": f"🤖 {reason} Включите Business Mode у бота и повторите."}

    done = await _w.completed_targets(pool, op_id)
    ok = failed = skipped = 0
    errors_in_row = 0
    touched = 0
    lines: list[str] = []
    for idx, acc_id in enumerate(acc_ids, 1):
        if await _w._is_cancelled(pool, op_id):
            await bb.release_pending(pool, acc_ids[idx - 1:],
                                     "Подключение остановлено до этого аккаунта.")
            return {"status": "cancelled", "ok": ok, "failed": failed,
                    "summary": f"⏹ Остановлено: подключено {ok} из {len(acc_ids)}\n"
                               + "\n".join(lines[:20])}
        target = f"account:{acc_id}"
        if target in done:
            ok += 1
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2", idx, op_id)
            continue
        acc = await _db.get_account_for_telethon(pool, acc_id, owner_id)
        label = (acc or {}).get("phone") or f"#{acc_id}"
        if not acc or not acc.get("session_str"):
            failed += 1
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2", idx, op_id)
            if not off:
                await bb.set_status(pool, acc_id, bb.ERROR, "Сессия аккаунта недоступна.")
            await _w._journal_error(pool, op_id, idx, target, "Сессия аккаунта недоступна")
            lines.append(f"• {label}: сессия недоступна")
            continue
        if await _w._infra_mem.is_account_quarantined(pool, acc_id):
            skipped += 1
            if not off:
                await bb.set_status(pool, acc_id, bb.DEFERRED,
                                    "Аккаунт в карантине — подключим, когда он оправится.")
            await _w._journal_error(pool, op_id, idx, target,
                                    "Аккаунт в карантине — подключение отложено")
            lines.append(f"• {label}: в карантине, отложено")
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2", idx, op_id)
            continue
        if touched:
            await _business_bot_pause()
        touched += 1
        if not await _w.try_claim_account(acc_id):
            return {"status": "requeue",
                    "summary": "⏳ Аккаунт занят другой операцией — подключим позже"}
        try:
            scope = await pool.fetchval(
                "SELECT scope FROM account_business_bot WHERE account_id=$1", acc_id)
        except Exception:  # без выбора — все чаты, как было до выбора
            scope = None
        if off:
            # До запроса: Telegram пришлёт «отключено» раньше, чем мы запишем
            # итог, и это не должно стать тревогой «бота сняли на аккаунте».
            await bb.set_status(pool, acc_id, bb.OFF, None, can_reply=False)
        try:
            r = await bb.connect(acc["session_str"], dict(acc), ident["username"],
                                 scope=scope, deleted=off)
        finally:
            await _w.release_accounts([acc_id])
        status = r["status"]
        if r.get("flood_wait"):
            try:
                from services.flood_engine import record_flood
                await record_flood(pool, acc_id, int(r["flood_wait"]), "business_bot", op_id)
            except Exception:
                _w.log_exc_swallow(_w.log, f"business_bot: пауза не записана acc={acc_id}")
        if off:
            if status == bb.OFF:
                await _w._journal_done(pool, op_id, idx, target,
                                       "Бот Infragram снят с аккаунта", acc_id=acc_id)
                ok += 1
                lines.append(f"• {label}: отключён")
            else:
                failed += 1
                await bb.set_status(pool, acc_id, bb.CONNECTED,
                                    f"Отключить не вышло: {r.get('reason') or bb.TITLES[status]}")
                await _w._journal_error(pool, op_id, idx, target,
                                        f"Отключить не вышло: {r.get('reason') or ''}".strip(": "))
                lines.append(f"• {label}: отключить не вышло")
        elif status == bb.CONNECTED:
            # Право отвечать подтвердит апдейт business_connection — тогда же
            # статус станет окончательным (note_connection).
            await bb.set_status(pool, acc_id, bb.CONNECTED, "")
            try:
                await bb.remember_identity(pool, await pool.fetchval(
                    "SELECT tg_user_id FROM tg_accounts WHERE id=$1", acc_id))
            except Exception:
                _w.log_exc_swallow(_w.log, f"business_bot: личность не записана acc={acc_id}")
            await _w._journal_done(pool, op_id, idx, target,
                                   "Бот Infragram подключён как бизнес-бот", acc_id=acc_id)
            ok += 1
            errors_in_row = 0
            lines.append(f"• {label}: подключён")
        else:
            failed += 1
            await bb.set_status(pool, acc_id, status, r.get("reason"),
                                flood_wait=int(r.get("flood_wait") or 0))
            await _w._journal_error(pool, op_id, idx, target,
                                    f"{bb.TITLES[status]}: {r.get('reason') or ''}".strip(": "))
            lines.append(f"• {label}: {bb.TITLES[status].lower()}")
            errors_in_row = errors_in_row + 1 if status == bb.ERROR else 0
            if errors_in_row >= bb.CANARY_ERRORS and idx < len(acc_ids):
                await bb.release_pending(
                    pool, acc_ids[idx:],
                    "Подключение остановлено после серии ошибок на других аккаунтах.")
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2", idx, op_id)
                return {"status": "partial" if ok else "failed", "ok": ok, "failed": failed,
                        "summary": (f"🛑 Остановлено после {bb.CANARY_ERRORS} ошибок подряд: "
                                    f"подключено {ok} из {len(acc_ids)}, остальные не "
                                    "тронуты. Проверьте причину в карточке аккаунта.\n"
                                    + "\n".join(lines[:20]))}
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2", idx, op_id)
    verb = "отключён" if off else "подключён"
    summary = (f"🤖 Бизнес-бот Infragram: {verb} на {ok} из {len(acc_ids)}"
               + (f", отложено {skipped}" if skipped else "") + "\n" + "\n".join(lines[:20]))
    if ok == len(acc_ids):
        state = "done"
    elif ok:
        state = "partial"
    else:
        state = "failed"
    return {"status": state, "ok": ok, "failed": failed + skipped, "summary": summary}


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего.
from services import op_worker as _w  # noqa: E402

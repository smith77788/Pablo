"""Рассылка по существующим диалогам Instagram через общую очередь операций.

Допуск проверяется при предпросмотре и непосредственно перед отправкой.
Неопределённая доставка не повторяется: устойчивый request_id передаётся
сервису Direct, который сохраняет намерение ДО запроса к Meta.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from datetime import UTC, datetime, timedelta

from services import outcome_codes as _outcomes

MAX_RECIPIENTS = 100
MAX_TEXT_LENGTH = 1000
_UNCERTAIN = "Доставка не подтверждена: "


def campaign_recipient_limit():
    """До живой канарейки — максимум три получателя; ошибка настройки не расширяет пул."""
    configured = os.getenv("INSTAGRAM_CAMPAIGN_MAX_RECIPIENTS", "3")
    if not re.fullmatch(r"[1-9][0-9]{0,2}", configured):
        return 3
    value = int(configured)
    return value if 1 <= value <= MAX_RECIPIENTS else 3


def _input(thread_ids, text):
    from services.instagram import InstagramError

    limit = campaign_recipient_limit()
    if not isinstance(thread_ids, list) or not 1 <= len(thread_ids) <= limit:
        raise InstagramError(f"Выберите от 1 до {limit} диалогов")
    if any(type(value) is not int or not 0 < value < 2**63 for value in thread_ids):
        raise InstagramError("Неверный список диалогов")
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > MAX_TEXT_LENGTH:
        raise InstagramError("Введите сообщение от 1 до 1000 знаков")
    return sorted(set(thread_ids)), text.strip()


def _request_id(value):
    from services.instagram import InstagramError

    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", value):
        raise InstagramError("Не удалось определить запрос: обновите экран")
    return value


def _target_request(owner_id, request_id, thread_id):
    identity = f"instagram-campaign:{owner_id}:{request_id}:{thread_id}"
    return hashlib.sha256(identity.encode()).hexdigest()


def _schedule(value):
    from services.instagram import InstagramError

    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise InstagramError("Укажите дату и время отправки с часовым поясом") from None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InstagramError("Укажите дату и время отправки с часовым поясом")
    value = value.astimezone(UTC)
    now = datetime.now(UTC)
    if not now < value <= now + timedelta(days=30):
        raise InstagramError("Отправку можно запланировать на ближайшие 30 дней")
    return value


async def _prepare_campaign(pool, owner_id, thread_ids, text, *, template_id=None, scheduled_for=None):
    """Показать точный состав без записи и без обращения к отправке Meta."""
    from services import instagram

    template = None
    if template_id is not None:
        from services.instagram_templates import get_template

        template = await get_template(pool, owner_id, template_id)
        text = template["text"]
    ids, text = _input(thread_ids, text)
    schedule = _schedule(scheduled_for)
    eligible, skipped = [], []
    for thread_id in ids:
        try:
            thread = await instagram.get_thread(pool, owner_id, thread_id)
        except instagram.InstagramError as exc:
            if exc.status != 404:
                raise
            skipped.append({"thread_id": thread_id, "reason": "Диалог недоступен"})
            continue
        rendered_text = text
        if template:
            from services.instagram_templates import render_template

            try:
                rendered_text = render_template(text, thread)
            except instagram.InstagramError as exc:
                skipped.append({"thread_id": thread_id, "reason": exc.message})
                continue
        if thread.get("can_reply"):
            eligible.append({"thread_id": thread_id,
                             "username": thread.get("peer_username") or "",
                             "name": thread.get("peer_name") or "",
                             "rendered_text": rendered_text})
        else:
            skipped.append({"thread_id": thread_id,
                            "reason": thread.get("reply_reason") or "Отправка недоступна",
                            "rendered_text": rendered_text})
    preview = {"eligible": eligible, "skipped": skipped, "total": len(ids),
            "max_recipients": campaign_recipient_limit(),
            "scheduled_for": schedule.isoformat() if schedule else None,
            "scheduling_notice": ("Перед отправкой доступность ответа проверится заново. "
                                  "К этому времени окно Instagram может закрыться.") if schedule else ""}
    identity = {"owner_id": owner_id, "thread_ids": ids, "text": text,
                "template_id": template_id, "eligible": eligible, "skipped": skipped,
                "scheduled_for": preview["scheduled_for"]}
    preview["preview_hash"] = hashlib.sha256(json.dumps(
        identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return preview, text


async def preview_campaign(pool, owner_id, thread_ids, text, *, template_id=None, scheduled_for=None):
    preview, _ = await _prepare_campaign(pool, owner_id, thread_ids, text,
                                          template_id=template_id, scheduled_for=scheduled_for)
    return preview


async def submit_campaign(pool, owner_id, thread_ids, text, request_id, *, template_id=None, scheduled_for=None,
                          preview_hash=None):
    """Поставить подтверждённый человеком список в единую очередь."""
    from services import operation_bus
    from services.instagram import InstagramError

    request_id = _request_id(request_id)
    preview, text = await _prepare_campaign(pool, owner_id, thread_ids, text,
                                            template_id=template_id, scheduled_for=scheduled_for)
    if preview_hash is not None and (not isinstance(preview_hash, str)
            or not re.fullmatch(r"[a-f0-9]{64}", preview_hash)
            or not hmac.compare_digest(preview_hash, preview["preview_hash"])):
        raise InstagramError("Состав или текст рассылки изменился. Обновите предпросмотр", 409)
    ids, text = _input(thread_ids, text)
    if not preview["eligible"]:
        raise InstagramError("Среди выбранных диалогов нет доступных для отправки")
    params = {"thread_ids": ids, "text": text, "request_id": request_id}
    if preview["skipped"]:
        params["frozen_skips"] = {str(row["thread_id"]): row["reason"] for row in preview["skipped"]}
    if template_id is not None:
        params["template_id"] = template_id
        params["rendered_messages"] = {
            str(row["thread_id"]): row["rendered_text"]
            for row in preview["eligible"] + preview["skipped"] if "rendered_text" in row}
    options = {"total_items": len(ids), "max_retries": 0}
    if preview["scheduled_for"]:
        options["scheduled_for"] = datetime.fromisoformat(preview["scheduled_for"])
    return await operation_bus.submit(
        pool, owner_id, "instagram_campaign",
        params, **options,
    )


def _outcome(status, message):
    if status == "ok":
        return "sent"
    if status == "skip":
        return "skipped"
    if (message or "").startswith(_UNCERTAIN):
        return "uncertain"
    return "failed"


def campaign_actions(status, pause_requested=False):
    if status == "pending":
        return ["pause", "cancel"]
    if status == "running":
        return ["resume" if pause_requested else "pause", "cancel"]
    if status == "paused":
        return ["resume", "cancel"]
    return []


async def _guard_campaign_resume(conn, owner_id, op_id, params):
    from services.instagram import InstagramError
    from services.operation_bus import REAL_TARGET_SQL

    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            raise InstagramError("Не удалось прочитать сохранённую рассылку", 409) from None
    if not isinstance(params, dict):
        raise InstagramError("Не удалось прочитать сохранённую рассылку", 409)
    try:
        request_id = _request_id(params.get("request_id"))
        ids, _ = _input(params.get("thread_ids"), params.get("text"))
    except InstagramError:
        raise InstagramError("Проверьте сохранённые настройки рассылки перед продолжением", 409) from None
    request_ids = [_target_request(owner_id, request_id, thread_id) for thread_id in ids]
    uncertain = await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM instagram_messages WHERE owner_id=$1 "
        "AND request_id=ANY($2::text[]) AND status IN ('sending','unknown'))", owner_id, request_ids)
    if uncertain:
        raise InstagramError("Доставка части сообщений не подтверждена. Проверьте Direct перед продолжением", 409)
    if await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM operation_log WHERE op_id=$1 AND status='error' "
            f"AND message LIKE $2 {REAL_TARGET_SQL})", op_id, _UNCERTAIN + "%"):
        raise InstagramError("В журнале есть неподтверждённая доставка. Проверьте Direct перед продолжением", 409)


async def control_campaign(pool, owner_id, op_id, action, expected_status, expected_pause_requested=False):
    """Управлять исходной операцией, атомарно проверив владельца, тип и состояние.

Отмена использует переход общей шины и завершает отчёт после коммита. Для pause/resume общего
сервиса нет: повторяем контракт общей очереди, не трогая её params и время.
Идущий проход не прерываем: пауза заказывается для следующего запуска.
"""
    import asyncio
    import logging

    from services import operation_bus
    from services.instagram import InstagramError

    if action not in ("pause", "resume", "cancel"):
        raise InstagramError("Неизвестное действие с рассылкой")
    if not isinstance(expected_status, str) or type(expected_pause_requested) is not bool:
        raise InstagramError("Обновите состояние рассылки перед действием")
    committed_cancel = None
    async with asyncio.timeout(10.0), pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT id,status,pause_requested,params FROM operation_queue "
            "WHERE owner_id=$1 AND id=$2 AND op_type='instagram_campaign' FOR UPDATE", owner_id, op_id)
        if not row:
            raise InstagramError("Рассылка не найдена", 404)
        status = str(row["status"])
        requested = bool(row["pause_requested"])
        if status != expected_status or requested != expected_pause_requested:
            raise InstagramError("Состояние рассылки изменилось. Обновите экран", 409)
        if action not in campaign_actions(status, requested):
            raise InstagramError("Это действие недоступно для текущего состояния рассылки", 409)
        if action == "resume":
            await _guard_campaign_resume(conn, owner_id, op_id, row["params"])
        if action == "cancel":
            committed_cancel = await operation_bus.transition_cancel(conn, op_id, owner_id, (status,))
            if committed_cancel is None:
                raise InstagramError("Рассылка уже завершена или её состояние изменилось", 409)
            status = "cancelled"
            message = "Рассылка отменена. Уже отправленные сообщения сохранятся в отчёте"
        else:
            next_status = "paused" if action == "pause" and status == "pending" else (
                "pending" if action == "resume" and status == "paused" else status)
            next_requested = action == "pause" and status == "running"
            changed = await conn.fetchrow(
                "UPDATE operation_queue SET status=$4,pause_requested=$5,acct_wait_since=NULL "
                "WHERE owner_id=$1 AND id=$2 AND op_type='instagram_campaign' "
                "AND status=$3 AND pause_requested IS NOT DISTINCT FROM $6 RETURNING id",
                owner_id, op_id, status, next_status, next_requested, row["pause_requested"])
            if not changed:
                raise InstagramError("Состояние рассылки изменилось. Обновите экран", 409)
            status, requested = next_status, next_requested
            if action == "pause":
                message = ("Пауза запрошена. Текущий проход завершится; следующий встанет на паузу"
                           if requested else "Рассылка поставлена на паузу")
            else:
                message = ("Запрос паузы снят. Текущий проход продолжается" if status == "running"
                           else "Рассылка продолжится по сохранённому расписанию с прежними текстами")
    if committed_cancel is not None:
        # A failed optional statement cannot abort the already committed stop.
        # Bound the reply; existing recovery can finish a pending outcome.
        try:
            async with asyncio.timeout(5.0):
                await operation_bus.finalize_committed_cancel(pool, op_id, owner_id, committed_cancel)
        except TimeoutError:
            logging.getLogger(__name__).warning(
                "Instagram campaign stop committed, outcome finalization delayed op=%d", op_id)
    return {"ok": True, "message": message,
            "campaign": {"id": op_id, "status": status, "pause_requested": requested,
                         "allowed_actions": campaign_actions(status, requested)}}


async def execute_campaign(pool, bot, op_id, owner_id, params):
    """Один worker: отмена, журнал каждой цели, пауза и честный итог."""
    from services import instagram, op_worker

    ids, text = _input(params.get("thread_ids"), params.get("text"))
    request_id = _request_id(params.get("request_id"))
    rendered = params.get("rendered_messages")
    frozen_skips = params.get("frozen_skips", {})
    if (not isinstance(frozen_skips, dict) or any(
            key not in {str(value) for value in ids} or not isinstance(value, str) or len(value) > 1000
            for key, value in frozen_skips.items())):
        raise instagram.InstagramError("Не удалось прочитать сохранённые пропуски рассылки")
    if rendered is not None and (not isinstance(rendered, dict) or any(
            key not in {str(value) for value in ids} or not isinstance(value, str)
            or not value.strip() or len(value) > MAX_TEXT_LENGTH
            for key, value in rendered.items())):
        raise instagram.InstagramError("Не удалось прочитать сохранённые тексты рассылки")
    # Если журнал недоступен, не начинаем рассылку вслепую.
    rows = await pool.fetch(
        "SELECT DISTINCT ON (target) target, status, message FROM operation_log "
        "WHERE op_id=$1 ORDER BY target, id DESC", op_id)
    settled = {str(row["target"]): (row["status"], row["message"]) for row in rows}
    counts = {"sent": 0, "failed": 0, "skipped": 0, "uncertain": 0}
    cancelled = False
    blocked_reason = None
    attempted = False
    for step, thread_id in enumerate(ids, 1):
        if await op_worker._is_cancelled(pool, op_id):
            cancelled = True
            break
        target = f"instagram:{thread_id}"
        if target in settled:
            status, message = settled[target]
            if status == "error":
                blocked_reason = ("Рассылка остановлена после неподтверждённой доставки"
                                  if _outcome(status, message) == "uncertain"
                                  else "Рассылка остановлена после ошибки доставки")
        elif blocked_reason:
            status, message = "skip", blocked_reason
        elif str(thread_id) in frozen_skips:
            status, message = "skip", frozen_skips[str(thread_id)]
        elif rendered is not None and str(thread_id) not in rendered:
            status, message = "skip", "Диалог был недоступен при подготовке рассылки"
        else:
            if attempted:
                await op_worker._pause_watching_for_cancel(pool, op_id, 1.0)
                if await op_worker._is_cancelled(pool, op_id):
                    cancelled = True
                    break
            try:
                # send_reply сначала воспроизводит сохранённый request_id,
                # затем проверяет актуальное окно ответа перед новым запросом.
                # Это сохраняет успех при рестарте после закрытия окна Meta.
                attempted = True
                result = await instagram.send_reply(
                    pool, owner_id, thread_id, rendered[str(thread_id)] if rendered is not None else text,
                    _target_request(owner_id, request_id, thread_id))
                if result.get("status") == "sent":
                    status, message = "ok", "Сообщение отправлено"
                elif result.get("status") in ("pending", "sending", "uncertain", "unknown"):
                    status, message = "error", _UNCERTAIN + "проверьте переписку в Instagram"
                    blocked_reason = "Рассылка остановлена после неподтверждённой доставки"
                else:
                    status, message = "error", "Сообщение не отправлено"
                    blocked_reason = "Рассылка остановлена после ошибки доставки"
            except instagram.InstagramError as exc:
                if exc.uncertain:
                    status, message = "error", _UNCERTAIN + "проверьте переписку в Instagram"
                    blocked_reason = "Рассылка остановлена после неподтверждённой доставки"
                elif exc.status in (400, 404, 409):
                    status, message = "skip", str(exc)
                else:
                    status, message = "error", str(exc)
                if exc.status in (401, 403, 429, 503):
                    blocked_reason = "Рассылка остановлена: проверьте подключение и ограничения Instagram"
        if target not in settled:
            # Не теряем исход: сбой записи завершает этот запуск; повторная
            # доставка защищена отдельным долговечным request_id в Direct.
            await pool.execute(
                "INSERT INTO operation_log (op_id, step_num, target, status, message, outcome) "
                "SELECT $1,$2,$3,$4,$5,$6 WHERE NOT EXISTS "
                "(SELECT 1 FROM operation_log WHERE op_id=$1 AND target=$3)",
                op_id, step, target, status, message[:1000],
                _outcomes.infer(status, message[:1000]))
        counts[_outcome(status, message)] += 1
        await pool.execute(
            "UPDATE operation_queue SET done_items=$2 WHERE id=$1 AND owner_id=$3",
            op_id, sum(counts.values()), owner_id)
    summary = (f"Instagram: отправлено {counts['sent']}, ошибок {counts['failed']}, "
               f"пропущено {counts['skipped']}, доставка не подтверждена {counts['uncertain']} "
               f"из {len(ids)}")
    if cancelled:
        summary += "; остановлено владельцем"
    elif blocked_reason:
        summary += "; " + blocked_reason.lower()
    return {"status": "cancelled" if cancelled else "done",
            "ok": counts["sent"], "failed": counts["failed"] + counts["uncertain"],
            "skipped": counts["skipped"], "uncertain": counts["uncertain"],
            "total": len(ids), "summary": summary}

"""Сторис аккаунта, метки и предупреждения — в мини-аппе (S3, модуль «аккаунты»).

В боте у карточки аккаунта были «📖 Сторис» (список активных историй, выгрузка
метаданных, удаление всех) и в CRM аккаунта — метки и предупреждения
(tg_accounts.labels и tg_accounts.warnings). В мини-аппе их не было: владелец
видел аккаунт без своих пометок и не мог убрать истории, не открывая бота.

Сессию и транспорт берём каноническим загрузчиком db.get_account_for_telethon
(как консоль аккаунта): свой SELECT уводил бы сессию другим выходом, а одна
сессия с двух адресов — это AUTH_KEY_DUPLICATED. Выключенный аккаунт сюда не
попадает. session_str наружу не отдаём.
"""
from __future__ import annotations

import asyncio
import json as _json

from aiohttp import web

MAX_MARKS = 20
LABEL_LEN = 50
WARNING_LEN = 100


def clean_marks(raw, limit_len: int) -> list[str] | None:
    """Список пометок из тела запроса: строки без пустых и повторов, обрезка по
    длине и по количеству. Не список — None (неверный запрос)."""
    if not isinstance(raw, list):
        return None
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        s = " ".join(item.split())[:limit_len]
        if s and s not in out:
            out.append(s)
        if len(out) >= MAX_MARKS:
            break
    return out


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, _safe_fetchval, log

    def _acc_id(request: web.Request) -> int | None:
        try:
            return int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return None

    async def _live_account(uid: int, acc_id: int):
        """Сессия и транспорт аккаунта владельца; выключенный — None."""
        alive = await _safe_fetchval(
            pool,
            "SELECT 1 FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE",
            acc_id, uid)
        if not alive:
            return None
        from database import db as _db
        return await _db.get_account_for_telethon(pool, acc_id, uid)

    def _telegram_refused(where: str, uid: int, acc_id: int, res: dict, what: str):
        """Отказ Telegram: текст исключения — в журнал, человеку — русская фраза."""
        raw = str(res.get("error") or "")
        log.warning("%s: отказ uid=%d acc=%d: %s", where, uid, acc_id, raw[:200])
        if "сессия истекла" in raw or "нет сессии" in raw:
            return _err(what + ": сессия аккаунта истекла — переавторизуйте его", 400)
        return _err(what + ": Telegram не ответил — проверьте прокси и повторите", 400)

    async def account_stories(request: web.Request) -> web.Response:
        """Активные истории аккаунта (метаданные: номер, тип, подпись, дата)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        acc_id = _acc_id(request)
        if acc_id is None:
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _live_account(uid, acc_id)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт выключен или без сессии", 400)
        from services import story_manager
        try:
            res = await asyncio.wait_for(
                story_manager.fetch_stories(acc["session_str"], _acc=dict(acc)), timeout=90)
        except asyncio.TimeoutError:
            log.warning("account_stories: таймаут uid=%d acc=%d", uid, acc_id)
            return _err("Аккаунт не ответил за 90 секунд — проверьте прокси и сессию", 400)
        if not res.get("ok"):
            return _telegram_refused("account_stories", uid, acc_id, res,
                                     "Не удалось прочитать истории")
        return _json_resp({"ok": True, "stories": res.get("stories") or []})

    async def account_stories_export(request: web.Request) -> web.Response:
        """Метаданные историй файлом JSON в чат с ботом, как в боте."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        acc_id = _acc_id(request)
        if acc_id is None:
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _live_account(uid, acc_id)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт выключен или без сессии", 400)
        from services import story_manager
        try:
            res = await asyncio.wait_for(
                story_manager.fetch_stories(acc["session_str"], _acc=dict(acc)), timeout=90)
        except asyncio.TimeoutError:
            log.warning("account_stories: таймаут uid=%d acc=%d", uid, acc_id)
            return _err("Аккаунт не ответил за 90 секунд — проверьте прокси и сессию", 400)
        if not res.get("ok"):
            return _telegram_refused("account_stories", uid, acc_id, res,
                                     "Не удалось прочитать истории")
        stories = res.get("stories") or []
        if not stories:
            return _err("Активных историй нет — выгружать нечего", 404)
        payload = _json.dumps(stories, ensure_ascii=False, indent=2)
        filename = f"stories_{acc_id}.json"
        sent = False
        try:
            from aiogram import Bot
            from aiogram.types import BufferedInputFile
            from services import mini_app_api as _mapi
            token = _mapi._bot_token()
            if token:
                bot = Bot(token)
                try:
                    await bot.send_document(
                        uid, BufferedInputFile(payload.encode("utf-8"), filename=filename),
                        caption=f"📥 Сторис аккаунта: {len(stories)} шт. (метаданные)",
                        request_timeout=60)
                    sent = True
                finally:
                    await bot.session.close()
        except Exception:
            log.warning("stories_export: файл не отправлен uid=%d acc=%d", uid, acc_id,
                        exc_info=True)
        if not sent:
            return _err("Не удалось отправить файл в чат с ботом — откройте бота, "
                        "нажмите «Старт» и повторите", 400)
        return _json_resp({"ok": True, "sent": True, "count": len(stories),
                           "filename": filename})

    async def account_stories_delete_all(request: web.Request) -> web.Response:
        """Удалить все активные истории аккаунта. Необратимо: экран спрашивает
        подтверждение, сюда приходит только после него."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        acc_id = _acc_id(request)
        if acc_id is None:
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _live_account(uid, acc_id)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт выключен или без сессии", 400)
        from services import story_manager
        try:
            res = await asyncio.wait_for(
                story_manager.delete_stories(acc["session_str"], ids=None, _acc=dict(acc)),
                timeout=120)
        except asyncio.TimeoutError:
            log.warning("stories_delete_all: таймаут uid=%d acc=%d", uid, acc_id)
            return _err("Аккаунт не ответил за 2 минуты — часть историй могла "
                        "удалиться, откройте список заново", 400)
        if not res.get("ok"):
            return _telegram_refused("stories_delete_all", uid, acc_id, res,
                                     "Не удалось удалить истории")
        log.info("stories_delete_all uid=%d acc=%d deleted=%s", uid, acc_id, res.get("deleted"))
        return _json_resp({"ok": True, "deleted": int(res.get("deleted") or 0)})

    async def account_marks_get(request: web.Request) -> web.Response:
        """Метки и предупреждения аккаунта (как в CRM аккаунта в боте)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        acc_id = _acc_id(request)
        if acc_id is None:
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            row = await pool.fetchrow(
                "SELECT COALESCE(labels, '{}') AS labels, COALESCE(warnings, '{}') AS warnings "
                "FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
        except Exception as exc:
            log.exception("account_marks_get uid=%d acc=%d", uid, acc_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Аккаунт не найден", 404)
        return _json_resp({"labels": list(row["labels"]), "warnings": list(row["warnings"])})

    async def account_marks_set(request: web.Request) -> web.Response:
        """Заменить метки и предупреждения аккаунта целиком.
        body: {labels: [..], warnings: [..]}; поле, которого нет, не меняется."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        acc_id = _acc_id(request)
        if acc_id is None:
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        labels = warnings = None
        if "labels" in body:
            labels = clean_marks(body["labels"], LABEL_LEN)
            if labels is None:
                return _err("Метки — список строк", 400)
        if "warnings" in body:
            warnings = clean_marks(body["warnings"], WARNING_LEN)
            if warnings is None:
                return _err("Предупреждения — список строк", 400)
        if labels is None and warnings is None:
            return _err("Нечего сохранять", 400)
        try:
            row = await pool.fetchrow(
                "UPDATE tg_accounts SET labels=COALESCE($3::text[], labels), "
                "warnings=COALESCE($4::text[], warnings) "
                "WHERE id=$1 AND owner_id=$2 "
                "RETURNING COALESCE(labels, '{}') AS labels, COALESCE(warnings, '{}') AS warnings",
                acc_id, uid, labels, warnings)
        except Exception as exc:
            log.exception("account_marks_set uid=%d acc=%d", uid, acc_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Аккаунт не найден", 404)
        return _json_resp({"ok": True, "labels": list(row["labels"]),
                           "warnings": list(row["warnings"])})

    app.router.add_get("/api/miniapp/account/{acc_id}/stories", account_stories)
    app.router.add_post("/api/miniapp/account/{acc_id}/stories/export", account_stories_export)
    app.router.add_post("/api/miniapp/account/{acc_id}/stories/delete_all",
                        account_stories_delete_all)
    app.router.add_get("/api/miniapp/account/{acc_id}/marks", account_marks_get)
    app.router.add_post("/api/miniapp/account/{acc_id}/marks", account_marks_set)

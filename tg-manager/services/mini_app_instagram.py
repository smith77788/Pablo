"""Instagram: аккаунты, Direct, CRM и постановка рассылки в общую очередь."""
from __future__ import annotations

import hmac
import json
import logging
import os
from functools import wraps

from aiohttp import web

log = logging.getLogger(__name__)
_MAX_BODY = 128 * 1024


def _positive_id(value, label="Запись") -> int:
    if isinstance(value, bool) or not str(value).isascii() or not str(value).isdigit():
        raise ValueError(f"{label}: неверный номер")
    number = int(value)
    if not 0 < number <= 2**63 - 1:
        raise ValueError(f"{label}: неверный номер")
    return number


async def _body(request) -> dict:
    raw = await request.read()
    if len(raw) > _MAX_BODY:
        raise ValueError("Слишком большой запрос")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ValueError("Не удалось разобрать запрос") from None
    if not isinstance(body, dict):
        raise ValueError("Ожидается объект с полями запроса")  # noqa: TRY004 — ошибка входного JSON
    return body


def setup_routes(app: web.Application, pool) -> None:
    from services import instagram as ig
    from services import instagram_campaign as campaigns
    from services.mini_app_api import _err, _get_uid, _json_resp, _owner_ru

    def authenticated(handler):
        @wraps(handler)
        async def wrapped(request):
            uid = _get_uid(request)
            if not uid:
                return _err("Войдите в Infragram", 401)
            try:
                return _json_resp(await handler(request, uid))
            except ig.InstagramError as exc:
                return _json_resp({"error": _owner_ru(exc.message), "uncertain": exc.uncertain}, status=exc.status)
            except ValueError as exc:
                return _err(str(exc), 400)
            except PermissionError as exc:
                return _err(str(exc), 403)
            except Exception as exc:  # noqa: BLE001 — граница HTTP, без утечки секретов
                # Не печатаем exception/traceback: HTTP-клиент может включить
                # секрет в URL или тело ошибки. Типа достаточно для диагностики.
                log.error("Instagram %s: %s", handler.__name__, type(exc).__name__)
                return _err("Не удалось выполнить действие Instagram. Повторите позже.", 500)
        return wrapped

    @authenticated
    async def instagram_accounts(request, uid):
        return {"accounts": await ig.list_accounts(pool, uid), "capabilities": ig.capabilities()}

    @authenticated
    async def instagram_connect(request, uid):
        data = await _body(request)
        for field in ("kind", "username", "token"):
            if field in data and not isinstance(data[field], str):
                raise ValueError("Тип аккаунта, имя и токен должны быть строками")
        return {"account": await ig.connect_account(
            pool, uid, data.get("kind", ""), data.get("username", ""), data.get("token"))}

    @authenticated
    async def instagram_disconnect(request, uid):
        data = await _body(request)
        await ig.disconnect_account(pool, uid, _positive_id(data.get("account_id"), "Аккаунт"))
        return {"ok": True}

    @authenticated
    async def instagram_threads(request, uid):
        account_id = request.query.get("account_id")
        return {"threads": await ig.list_threads(
            pool, uid, account_id=_positive_id(account_id, "Аккаунт") if account_id else None,
            stage=request.query.get("stage") or None,
            search=request.query.get("search", "")[:100], limit=100)}

    @authenticated
    async def instagram_messages(request, uid):
        thread_id = _positive_id(request.query.get("thread_id"), "Диалог")
        before = request.query.get("before_id")
        before_id = _positive_id(before, "Сообщение") if before else None
        thread = await ig.get_thread(pool, uid, thread_id)
        messages = await ig.list_messages(pool, uid, thread_id, limit=200, before_id=before_id)
        total = await pool.fetchval(
            "SELECT count(*) FROM instagram_messages WHERE owner_id=$1 AND thread_id=$2", uid, thread_id)
        first_id = messages[0]["id"] if messages else None
        has_older = first_id and await pool.fetchval(
            "SELECT EXISTS(SELECT 1 FROM instagram_messages "
            "WHERE owner_id=$1 AND thread_id=$2 AND (created_at,id)<("
            "SELECT created_at,id FROM instagram_messages WHERE owner_id=$1 AND thread_id=$2 AND id=$3))",
            uid, thread_id, first_id)
        return {"thread": thread, "messages": messages, "total": total,
                "next_before_id": first_id if has_older else None}

    @authenticated
    async def instagram_read(request, uid):
        data = await _body(request)
        await ig.mark_read(pool, uid, _positive_id(data.get("thread_id"), "Диалог"))
        return {"ok": True}

    @authenticated
    async def instagram_contact(request, uid):
        data = await _body(request)
        if "thread_id" in data:
            thread_id = _positive_id(data["thread_id"], "Диалог")
            fields = {k: data[k] for k in ("stage", "tags", "note", "opted_out") if k in data}
            await ig.update_contact(pool, uid, thread_id, **fields)
            return {"thread": await ig.get_thread(pool, uid, thread_id)}
        return {"thread": await ig.upsert_contact(
            pool, uid, _positive_id(data.get("account_id"), "Аккаунт"),
            data.get("username", ""), name=data.get("name", ""),
            note=data.get("note", ""), stage=data.get("stage", "lead"), tags=data.get("tags"))}

    @authenticated
    async def instagram_reply(request, uid):
        data = await _body(request)
        options = {"attachment": data["attachment"]} if "attachment" in data else {}
        return {"message": await ig.send_reply(
            pool, uid, _positive_id(data.get("thread_id"), "Диалог"),
            data.get("text", ""), data.get("request_id", ""), **options)}

    @authenticated
    async def instagram_campaign_preview(request, uid):
        data = await _body(request)
        options = {k: data[k] for k in ("template_id", "scheduled_for") if k in data}
        return await campaigns.preview_campaign(pool, uid, data.get("thread_ids"), data.get("text"), **options)

    @authenticated
    async def instagram_campaign_create(request, uid):
        data = await _body(request)
        options = {k: data[k] for k in ("template_id", "scheduled_for", "preview_hash") if k in data}
        return {"op_id": await campaigns.submit_campaign(
            pool, uid, data.get("thread_ids"), data.get("text"), data.get("request_id"), **options)}

    async def instagram_webhook_verify(request):
        secret = os.getenv("INSTAGRAM_VERIFY_TOKEN", "")
        token = request.query.get("hub.verify_token", "")
        if (not secret or request.query.get("hub.mode") != "subscribe"
                or not hmac.compare_digest(token.encode(), secret.encode())):
            return _err("Проверка вебхука не пройдена", 403)
        challenge = request.query.get("hub.challenge", "")
        if not challenge or len(challenge) > 1024:
            return _err("Нет проверочного кода", 400)
        return web.Response(text=challenge)

    async def instagram_webhook_receive(request):
        raw = await request.read()
        if len(raw) > _MAX_BODY:
            return _err("Слишком большой запрос", 413)
        if not ig.verify_signature(raw, request.headers.get("X-Hub-Signature-256", "")):
            return _err("Неверная подпись вебхука", 403)
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("object") != "instagram":
                return _err("Ожидается событие Instagram", 400)
            count = await ig.ingest_webhook(pool, data)
            return _json_resp({"ok": True, "recorded": count})
        except (ValueError, UnicodeDecodeError):
            return _err("Не удалось разобрать событие Instagram", 400)
        except Exception as exc:  # noqa: BLE001 — просим повторить доставку при сбое записи
            log.error("Instagram webhook: %s", type(exc).__name__)
            # Meta повторит доставку; успешный ответ при сбое БД потерял бы сообщение.
            return _err("Не удалось сохранить событие Instagram", 503)

    app.router.add_get("/api/miniapp/instagram/accounts", instagram_accounts)
    app.router.add_post("/api/miniapp/instagram/accounts", instagram_connect)
    app.router.add_post("/api/miniapp/instagram/disconnect", instagram_disconnect)
    app.router.add_get("/api/miniapp/instagram/threads", instagram_threads)
    app.router.add_get("/api/miniapp/instagram/messages", instagram_messages)
    app.router.add_post("/api/miniapp/instagram/read", instagram_read)
    app.router.add_post("/api/miniapp/instagram/contact", instagram_contact)
    app.router.add_post("/api/miniapp/instagram/reply", instagram_reply)
    app.router.add_post("/api/miniapp/instagram/campaign_preview", instagram_campaign_preview)
    app.router.add_post("/api/miniapp/instagram/campaign", instagram_campaign_create)
    app.router.add_get("/webhooks/instagram", instagram_webhook_verify)
    app.router.add_post("/webhooks/instagram", instagram_webhook_receive)

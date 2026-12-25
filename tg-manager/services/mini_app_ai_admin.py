"""ИИ платформы — маршруты мини-аппа для администратора.

Раньше ключи провайдеров меняли только в боте, а паузы шлюза по лимиту не
снимались вовсе. Решение владельца 21.12.2026: всё сначала доступно в
мини-аппе. Экран — «Настройки» → «🧠 ИИ платформы» (screens/app_settings.js).

Все ручки лежат под /api/miniapp/admin/ — изменяющие запросы туда пишутся в
журнал админ-действий (без тела: в теле ключ). Не администратору — общий отказ
с записью в журнал безопасности (deny_admin). Значения ключей наружу не
отдаются и в лог не пишутся.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import ai_keys, llm_gate
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err,
        _get_uid,
        _is_admin,
        _json_resp,
        deny_admin,
        log,
    )

    async def _admin(request):
        """(uid, None) для администратора, иначе (uid, ответ-отказ)."""
        uid = _get_uid(request)
        if not uid:
            return uid, _err("Unauthorized", 401)
        if not _is_admin(uid):
            return uid, await deny_admin(pool, request, uid, "ai_admin")
        return uid, None

    async def _body(request) -> dict:
        try:
            data = await request.json()
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    async def _state_resp(uid, **extra):
        try:
            from services.ai_gateway import PRIVACY_MESSAGE
            return _json_resp({**await ai_keys.state(pool), **extra,
                               "inference_available": False, "hint": PRIVACY_MESSAGE})
        except Exception as exc:
            log.exception("ai_admin state uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать состояние ИИ.")

    async def ai_admin_state(request):
        uid, denied = await _admin(request)
        if denied is not None:
            return denied
        return await _state_resp(uid)

    async def ai_admin_key(request):
        uid, denied = await _admin(request)
        if denied is not None:
            return denied
        d = await _body(request)
        provider = str(d.get("provider") or "")
        try:
            cleared = await ai_keys.save_key(pool, provider, d.get("key"))
        except ai_keys.AiKeyRefused as e:
            return _err(str(e), 400)
        except Exception:
            # Без текста исключения: в нём может оказаться сам ключ.
            log.error("ai_admin key save failed uid=%s provider=%s", uid, provider)
            return _err("Не удалось сохранить ключ", 500)
        return await _state_resp(uid, saved=provider, cleared=cleared)

    async def ai_admin_key_delete(request):
        uid, denied = await _admin(request)
        if denied is not None:
            return denied
        provider = str((await _body(request)).get("provider") or "")
        try:
            await ai_keys.delete_key(pool, provider)
        except ai_keys.AiKeyRefused as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("ai_admin key delete uid=%s provider=%s", uid, provider)
            return _owner_reason.response(
                exc, fallback="Ключ не удалён.")
        return await _state_resp(uid, deleted=provider)

    async def ai_admin_pauses_clear(request):
        uid, denied = await _admin(request)
        if denied is not None:
            return denied
        provider = str((await _body(request)).get("provider") or "")
        if provider:
            try:
                ai_keys.meta(provider)
            except ai_keys.AiKeyRefused as e:
                return _err(str(e), 400)
        try:
            cleared = await llm_gate.clear_pauses(provider, pool=pool)
        except Exception as exc:
            log.exception("ai_admin pauses clear uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Паузы не сняты.")
        return await _state_resp(uid, cleared=cleared)

    async def ai_admin_ambient(request):
        uid, denied = await _admin(request)
        if denied is not None:
            return denied
        on = (await _body(request)).get("on") is True
        try:
            await ai_keys.set_ambient(pool, on)
        except Exception as exc:
            log.exception("ai_admin ambient uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Фоновый режим ИИ не переключён.")
        return await _state_resp(uid)

    app.router.add_get("/api/miniapp/admin/ai", ai_admin_state)
    app.router.add_post("/api/miniapp/admin/ai/key", ai_admin_key)
    app.router.add_post("/api/miniapp/admin/ai/key/delete", ai_admin_key_delete)
    app.router.add_post("/api/miniapp/admin/ai/pauses/clear", ai_admin_pauses_clear)
    app.router.add_post("/api/miniapp/admin/ai/ambient", ai_admin_ambient)

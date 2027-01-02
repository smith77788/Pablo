"""POST /api/miniapp/template/ai — ИИ пишет текст шаблона по описанию.

Окно «📝 Новый шаблон» мини-аппа: кнопка «✨ Написать с ИИ» спрашивает, что
должно быть в шаблоне, и кладёт готовый текст в поле. Сохраняет шаблон сам
владелец, той же кнопкой «Сохранить». Тариф — Starter, как в боте.
"""
from __future__ import annotations

from aiohttp import web

from services import template_ai


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def template_ai_draft(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — граница маршрута
            return _err("Не удалось разобрать запрос", 400)
        description = str((body or {}).get("prompt") or "").strip()
        if not description:
            return _err("Опишите, что должно быть в шаблоне", 400)
        if len(description) > template_ai.PROMPT_MAX:
            return _err(f"Описание длиннее {template_ai.PROMPT_MAX} символов", 400)
        from bot.utils.subscription import require_plan
        if not await require_plan(pool, uid, template_ai.MIN_PLAN):
            return _err("ИИ-генерация шаблонов — с тарифа Starter", 402)
        try:
            text = await template_ai.generate(description, uid)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("template_ai uid=%s", uid)
            text = None
        if not text:
            return _err("ИИ сейчас не ответил. Попробуйте ещё раз чуть позже.", 503)
        return _json_resp({"ok": True, "text": text})

    app.router.add_post("/api/miniapp/template/ai", template_ai_draft)

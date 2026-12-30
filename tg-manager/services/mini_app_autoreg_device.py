"""Параметры устройства для авторега — маршруты мини-аппа.

Закрепление производителя и версии Telegram за авторегом жило только в боте
(`bot/handlers/auto_registrar.py`, кнопка «🧬 Параметры устройства»). В
мини-аппе — ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3) — экран авторега
показывал итог регистраций, но настроить то, КАК эмулируется устройство,
было нельзя: настройка есть, места у неё нет (замысел 8).

Это не косметика: случайный пул устройств на каждую регистрацию выглядит для
Telegram иначе, чем один производитель на весь флот, и выживаемость
аккаунтов зависит от того, может ли владелец этим управлять.

* `GET  /api/miniapp/autoreg/device` — что закреплено и из чего выбирать.
* `POST /api/miniapp/autoreg/device` — закрепить или вернуть на «авто».
"""
from __future__ import annotations

from aiohttp import web

AUTO = ""   # пустое значение экрана = «🎲 Авто», в базе это NULL


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты параметров устройства."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def _choices() -> tuple[list[str], list[str]]:
        from services.account_manager import app_versions, device_manufacturers
        return list(device_manufacturers()), list(app_versions())

    def _pick(raw, allowed: list[str]) -> tuple[str | None, bool]:
        """Выбранное значение или None («авто»); второе — годится ли оно.

        Чужая строка здесь опаснее пустого поля: закреплённое устройство,
        которого Telegram не выпускал, видно на той стороне сразу, а
        владелец увидел бы у себя «сохранено». Поэтому неизвестное значение
        не сохраняется, а честно отвергается.
        """
        if raw is None:
            return None, True
        if not isinstance(raw, str):
            return None, False
        val = raw.strip()
        if val in ("", AUTO):
            return None, True
        return (val, True) if val in allowed else (None, False)

    async def device_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from database import db as _db
        try:
            profile = await _db.get_autoreg_device_profile(pool, uid) or {}
        except Exception as exc:
            log.exception("autoreg device_get uid=%d", uid)
            return _owner_reason.response(exc)
        manufacturers, versions = _choices()
        return _json_resp({
            "manufacturer": profile.get("manufacturer") or None,
            "app_version": profile.get("app_version") or None,
            "manufacturers": manufacturers,
            "app_versions": versions,
        })

    async def device_set(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return _err("Ожидается объект с полями производителя и версии", 400)
        manufacturers, versions = _choices()
        manuf, ok_m = _pick(body.get("manufacturer"), manufacturers)
        appver, ok_v = _pick(body.get("app_version"), versions)
        if not ok_m:
            return _err("Такого производителя нет в списке устройств", 400)
        if not ok_v:
            return _err("Такой версии приложения нет в списке", 400)
        from database import db as _db
        try:
            await _db.set_autoreg_device_profile(pool, uid, manuf, appver)
            saved = await _db.get_autoreg_device_profile(pool, uid) or {}
        except Exception as exc:
            log.exception("autoreg device_set uid=%d", uid)
            return _owner_reason.response(exc)
        now_m = saved.get("manufacturer") or None
        now_v = saved.get("app_version") or None
        if (now_m, now_v) != (manuf, appver):
            return _err("База не подтвердила сохранение параметров устройства", 503)
        return _json_resp({
            "manufacturer": now_m,
            "app_version": now_v,
            "manufacturers": manufacturers,
            "app_versions": versions,
        })

    app.router.add_get("/api/miniapp/autoreg/device", device_get)
    app.router.add_post("/api/miniapp/autoreg/device", device_set)

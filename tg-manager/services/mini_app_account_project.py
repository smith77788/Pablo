"""Проект аккаунта в мини-аппе (эпик S3, паритет с ботом).

В боте у аккаунта есть поле «Проект» (Аккаунт → CRM → Проект): свободная
подпись до 100 символов, по которой владелец группирует аккаунты под
разные задачи. Мини-апп его не показывал и не менял. Здесь — смена проекта
своего аккаунта; пустое значение снимает проект, как «нет» в боте.
"""
from __future__ import annotations

import json

from aiohttp import web

MAX_LEN = 100


def clean_project(raw) -> tuple[bool, str | None]:
    """(годится ли, значение для записи). Пустое или «нет» — снять проект."""
    if raw is None:
        return True, None
    if not isinstance(raw, str):
        return False, None
    value = " ".join(raw.split())
    if value.lower() in ("", "нет", "no", "-"):
        return True, None
    if len(value) > MAX_LEN:
        return False, None
    return True, value


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def account_project(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, TypeError, ValueError):
            acc_id = 0
        if not 0 < acc_id <= 2147483647:
            return _err("Неверный номер аккаунта", 400)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict) or "project" not in body:
            return _err("Укажите проект", 400)
        ok, project = clean_project(body.get("project"))
        if not ok:
            return _err(f"Проект — текст до {MAX_LEN} символов", 400)
        try:
            row = await pool.fetchval(
                "UPDATE tg_accounts SET project=$1 WHERE id=$2 AND owner_id=$3 RETURNING id",
                project, acc_id, uid)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("account_project uid=%s acc=%s", uid, acc_id)
            return _err("Не удалось сохранить проект. Повторите позже.", 503)
        if not row:
            return _err("Аккаунт не найден", 404)
        return _json_resp({"ok": True, "project": project})

    app.router.add_post("/api/miniapp/account/{acc_id}/project", account_project)

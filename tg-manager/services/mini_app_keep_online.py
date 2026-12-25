"""«Держать в сети» в мини-аппе: режимы аккаунта и выбор для флота.

  • GET  /api/miniapp/account/{acc_id}/keep_online — режимы и состояние
    аккаунта для карточки;
  • POST /api/miniapp/account/{acc_id}/keep_online {"modes": [...]} — выбрать
    режимы одному аккаунту (пустой список — выключить);
  • GET  /api/miniapp/accounts/keep_online — пулы и проекты владельца с числом
    аккаунтов: из них выбирают «кому включить»;
  • POST /api/miniapp/accounts/keep_online {"modes": [...], "scope": "all" |
    "pool" | "project", "value": имя} — весь флот, пул или проект разом.
Выбранные в списке аккаунты и «весь срез» идут общей массовой дверью
(/api/miniapp/accounts/mass, op=keep_online). Сам держатель — services/keep_online.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import keep_online as ko
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def _acc_id(request: web.Request) -> int | None:
        raw = request.match_info.get("acc_id", "")
        if not raw.isdigit():
            return None
        acc_id = int(raw)
        return acc_id if 0 < acc_id <= 2147483647 else None

    async def _row(uid: int, acc_id: int):
        return await pool.fetchrow(
            "SELECT keep_online_modes, keep_online_state, keep_online_note, keep_online_seen_at "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)

    async def account_keep_online(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        acc_id = _acc_id(request)
        if not acc_id:
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            row = await _row(uid, acc_id)
        except Exception:
            log.exception("keep_online read uid=%s acc=%s", uid, acc_id)
            return _err("Не удалось прочитать режим", 503)
        if not row:
            return _err("Аккаунт не найден", 404)
        return _json_resp({"ok": True, "account_id": acc_id, "keep_online": ko.describe(row)})

    async def account_keep_online_set(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        acc_id = _acc_id(request)
        if not acc_id:
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            body = await request.json()
        except Exception:
            body = None
        modes = ko.normalize_modes(body.get("modes") if isinstance(body, dict) else None)
        if modes is None or not isinstance(body, dict) or "modes" not in body:
            return _err("Выберите режимы: круглосуточно, днём, вечером или смешанный", 400)
        try:
            changed = await ko.set_modes(pool, uid, [acc_id], modes)
            row = await _row(uid, acc_id)
        except Exception:
            log.exception("keep_online set uid=%s acc=%s", uid, acc_id)
            return _err("Не удалось сохранить режим", 503)
        if not changed or not row:
            return _err("Аккаунт не найден", 404)
        return _json_resp({"ok": True, "account_id": acc_id, "keep_online": ko.describe(row)})

    async def fleet_keep_online_groups(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await ko.groups(pool, uid)
            on = await pool.fetchval(
                "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND keep_online_modes <> '{}'",
                uid)
        except Exception:
            log.exception("keep_online groups uid=%s", uid)
            return _err("Не удалось прочитать пулы и проекты", 503)
        return _json_resp({"ok": True, "enabled_count": int(on or 0),
                           "choices": ko.describe({})["choices"], **data})

    async def fleet_keep_online_set(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = None
        if not isinstance(body, dict) or "modes" not in body:
            return _err("Неверный запрос", 400)
        modes = ko.normalize_modes(body.get("modes"))
        if modes is None:
            return _err("Выберите режимы: круглосуточно, днём, вечером или смешанный", 400)
        scope = body.get("scope")
        if scope not in ("all", "pool", "project"):
            return _err("Выберите, кому: всему флоту, пулу или проекту", 400)
        value = body.get("value")
        if scope != "all" and (not isinstance(value, str) or not value.strip()):
            return _err("Выберите пул или проект", 400)
        try:
            ids = await ko.resolve_scope(pool, uid, scope, value)
            if not ids:
                return _err("Под выбор не попал ни один рабочий аккаунт", 404)
            changed = await ko.set_modes(pool, uid, ids, modes)
        except Exception:
            log.exception("keep_online fleet uid=%s scope=%s", uid, scope)
            return _err("Не удалось сохранить режим", 503)
        return _json_resp({"ok": True, "count": changed, "label": ko.modes_label(modes),
                           "over_cap": max(0, changed - ko.max_per_owner()) if modes else 0})

    app.router.add_get("/api/miniapp/account/{acc_id}/keep_online", account_keep_online)
    app.router.add_post("/api/miniapp/account/{acc_id}/keep_online", account_keep_online_set)
    app.router.add_get("/api/miniapp/accounts/keep_online", fleet_keep_online_groups)
    app.router.add_post("/api/miniapp/accounts/keep_online", fleet_keep_online_set)

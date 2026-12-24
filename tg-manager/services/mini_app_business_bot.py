"""Бизнес-бот аккаунта в мини-аппе: кого видит бот и «Отключить» (24.12.2026).

Подключение и «Подключить ещё раз» — в services/mini_app_accounts. Здесь —
управление уже подключённым ботом из карточки аккаунта:

  • POST /api/miniapp/account/{acc_id}/business_bot/scope {"scope": …} — кого
    видит бот: все личные чаты, только не из контактов или только новые чаты.
    Выбор применяет сам Telegram (получатели account.updateConnectedBot), поэтому
    у подключённого бота подключение ставится заново операцией в общей очереди.
  • POST /api/miniapp/account/{acc_id}/business_bot/off — снять бота с аккаунта.
    Статус «Отключён в Infragram»: сам он не вернётся (ни повтором, ни кнопкой
    «Подключить ко всем»), только «Подключить снова» в карточке.
"""
from __future__ import annotations

from aiohttp import web


def parse_scope(body) -> str | None:
    """Выбор «кого видит бот» из тела запроса. None — неверный. ЧИСТАЯ."""
    from services import account_business_bot as bb
    raw = body.get("scope") if isinstance(body, dict) else None
    return raw if isinstance(raw, str) and raw in bb.SCOPES else None


def setup_routes(app: web.Application, pool) -> None:
    from services import account_business_bot as bb
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _account(request: web.Request, uid: int) -> int | None:
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return None
        if not 0 < acc_id <= 2147483647:
            return None
        row = await pool.fetchval(
            "SELECT id FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE",
            acc_id, uid)
        return int(row) if row else None

    async def business_bot_scope(request: web.Request) -> web.Response:
        """Кого видит бот на аккаунте."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = None
        scope = parse_scope(body)
        if not scope:
            return _err("Выберите, кого видит бот", 400)
        acc_id = await _account(request, uid)
        if not acc_id:
            return _err("Аккаунт не найден", 404)
        try:
            saved = await pool.fetchval(
                """UPDATE account_business_bot b SET scope=$2
                     FROM tg_accounts a
                    WHERE b.account_id=$1 AND a.id=b.account_id AND a.owner_id=$3
                RETURNING 1""", acc_id, scope, uid)
            st = await bb.get_status(pool, uid, acc_id)
        except Exception:
            log.exception("business_bot_scope uid=%s acc=%s", uid, acc_id)
            return _err("Не удалось сохранить выбор", 503)
        if not saved:
            return _err("Бот на этом аккаунте ещё не подключался", 409)
        op_id = None
        if st and st.get("status") == bb.CONNECTED:
            op_id = await bb.schedule(pool, uid, [acc_id],
                                      label=f"Бизнес-бот: {bb.SCOPES[scope].lower()}")
            if not op_id:
                return _err("Выбор сохранён, но применить его не вышло — попробуйте ещё раз", 503)
            st = await bb.get_status(pool, uid, acc_id)
        return _json_resp({"ok": True, "op_id": op_id, "business_bot": bb.describe(st)})

    async def business_bot_off(request: web.Request) -> web.Response:
        """Снять бота Infragram с аккаунта."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        acc_id = await _account(request, uid)
        if not acc_id:
            return _err("Аккаунт не найден", 404)
        st = await bb.get_status(pool, uid, acc_id)
        if not st or st.get("status") != bb.CONNECTED:
            return _err("Бот на этом аккаунте сейчас не подключён", 409)
        op_id = await bb.schedule(pool, uid, [acc_id], action=bb.ACTION_OFF,
                                  label="Отключение бизнес-бота")
        if not op_id:
            return _err("Не удалось поставить отключение в очередь", 503)
        return _json_resp({"ok": True, "op_id": op_id, "business_bot": bb.describe(st)})

    app.router.add_post("/api/miniapp/account/{acc_id}/business_bot/scope", business_bot_scope)
    app.router.add_post("/api/miniapp/account/{acc_id}/business_bot/off", business_bot_off)

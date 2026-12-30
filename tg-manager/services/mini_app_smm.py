"""SMM-панели владельца — маршруты мини-аппа.

Экран продвижения в мини-аппе ТРЕБУЕТ панель: без активной панели заказ
создаётся, но запустить накрутку нечем — форма прямо так и пишет, «их
добавляют в боте командой /promo». Добавить, включить, проверить или убрать
панель в главном интерфейсе (docs/INTENT.md, замысел 3) было нельзя: тупик
посреди собственного экрана (замысел 8).

API-ключ панели — секрет: он шифруется `token_vault` при записи и НИКОГДА
не возвращается наружу, даже в маскированном виде.

* `GET    /api/miniapp/smm/panels` — панели владельца (без ключей).
* `POST   /api/miniapp/smm/panel` — добавить панель.
* `POST   /api/miniapp/smm/panel/{pid}/toggle` — включить или выключить.
* `POST   /api/miniapp/smm/panel/{pid}/check` — спросить баланс у панели.
* `DELETE /api/miniapp/smm/panel/{pid}` — убрать панель.
"""
from __future__ import annotations

from aiohttp import web

NAME_MAX = 64
SERVICE_MAX = 32
URL_MAX = 300


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты SMM-панелей."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def _out(row: dict) -> dict:
        """Панель наружу. Ключа здесь нет и быть не может."""
        return {
            "id": int(row["id"]),
            "name": row.get("name") or "",
            "api_url": row.get("api_url") or "",
            "service_id": row.get("service_id") or "",
            "is_active": bool(row.get("is_active")),
            "balance": float(row.get("balance") or 0),
            "last_checked": (row["last_checked"].isoformat()
                             if row.get("last_checked") else None),
            "created_at": (row["created_at"].isoformat()
                           if row.get("created_at") else None),
        }

    async def _mine(uid: int, request: web.Request):
        try:
            pid = int(request.match_info["pid"])
        except (KeyError, ValueError):
            return None, _err("Неверный идентификатор панели", 400)
        row = await pool.fetchrow(
            "SELECT id, name, api_url, api_key_enc, service_id, is_active, "
            "balance, last_checked, created_at FROM smm_panels "
            "WHERE id=$1 AND owner_id=$2", pid, uid)
        if not row:
            return None, _err("Панель не найдена", 404)
        return row, None

    async def panels(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await pool.fetch(
                "SELECT id, name, api_url, service_id, is_active, balance, "
                "last_checked, created_at FROM smm_panels WHERE owner_id=$1 "
                "ORDER BY created_at DESC, id DESC", uid)
        except Exception as exc:
            log.exception("smm panels uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({"panels": [_out(dict(r)) for r in rows]})

    async def panel_add(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос", 400)
        name = str(body.get("name") or "").strip()[:NAME_MAX]
        api_url = str(body.get("api_url") or "").strip()[:URL_MAX]
        api_key = str(body.get("api_key") or "").strip()
        service_id = str(body.get("service_id") or "").strip()[:SERVICE_MAX]
        if not name:
            return _err("Введите название панели", 400)
        # Адрес проверяем ЗДЕСЬ: иначе ключ уедет в базу, а первый же заказ
        # упадёт на запросе, и владелец увидит сбой вместо опечатки.
        if not api_url.startswith("https://"):
            return _err("Адрес панели должен начинаться с https://", 400)
        if not api_key:
            return _err("Введите API-ключ панели", 400)
        from services.token_vault import encrypt_token
        try:
            pid = await pool.fetchval(
                "INSERT INTO smm_panels(owner_id, name, api_url, api_key_enc, "
                "service_id) VALUES($1,$2,$3,$4,$5) RETURNING id",
                uid, name, api_url, encrypt_token(api_key), service_id)
        except Exception as exc:
            log.exception("smm panel_add uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "panel_id": pid,
                           "message": "Панель добавлена. Проверьте баланс, "
                                      "чтобы убедиться, что ключ рабочий."})

    async def panel_toggle(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        row, err = await _mine(uid, request)
        if err:
            return err
        want = not bool(row["is_active"])
        try:
            await pool.execute(
                "UPDATE smm_panels SET is_active=$1 WHERE id=$2 AND owner_id=$3",
                want, row["id"], uid)
            fresh = await pool.fetchval(
                "SELECT is_active FROM smm_panels WHERE id=$1 AND owner_id=$2",
                row["id"], uid)
        except Exception as exc:
            log.exception("smm panel_toggle uid=%d panel=%s", uid, row["id"])
            return _owner_reason.response(exc)
        if bool(fresh) is not want:
            return _err("База не подтвердила новое состояние панели", 503)
        return _json_resp({
            "ok": True, "is_active": want,
            "message": "Панель включена — по ней можно запускать накрутку."
                       if want else "Панель выключена. Заказы по ней не пойдут.",
        })

    async def panel_check(request: web.Request) -> web.Response:
        """Спросить у панели её баланс: рабочий ли ключ и есть ли деньги."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        row, err = await _mine(uid, request)
        if err:
            return err
        from services import smm_panel as _smm
        try:
            client = _smm.make_client(row["api_url"], row["api_key_enc"])
            data = await client.get_balance()
        except Exception as exc:
            log.exception("smm panel_check uid=%d panel=%s", uid, row["id"])
            return _owner_reason.response(exc)
        if not isinstance(data, dict) or data.get("error") or "balance" not in data:
            # Ответ панели — ДАННЫЕ. Наружу идёт короткая причина, а не
            # сырой текст чужого сервера.
            why = str((data or {}).get("error") or "")[:120] if isinstance(data, dict) else ""
            return _json_resp({
                "ok": False,
                "reason": ("Панель не ответила балансом"
                           + (f": {why}" if why else "")
                           + ". Проверьте адрес и ключ."),
            })
        try:
            balance = float(str(data.get("balance")).replace(",", "."))
        except (TypeError, ValueError):
            return _json_resp({"ok": False,
                               "reason": "Панель вернула баланс, который не "
                                         "похож на число."})
        try:
            await pool.execute(
                "UPDATE smm_panels SET balance=$1, last_checked=NOW() "
                "WHERE id=$2 AND owner_id=$3", balance, row["id"], uid)
        except Exception as exc:
            log.exception("smm panel_check save uid=%d", uid)
            return _owner_reason.response(exc)
        currency = str(data.get("currency") or "")[:8]
        return _json_resp({
            "ok": True, "balance": balance, "currency": currency,
            "message": f"Ключ рабочий. Баланс: {balance} {currency}".strip(),
        })

    async def panel_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        row, err = await _mine(uid, request)
        if err:
            return err
        try:
            busy = await pool.fetchval(
                "SELECT COUNT(*) FROM promo_orders WHERE owner_id=$1 "
                "AND smm_panel_id=$2 AND COALESCE(status,'waiting') "
                "NOT IN ('cancelled','transferred')", uid, row["id"])
            if int(busy or 0):
                return _err("По этой панели есть незакрытый заказ — сначала "
                            "отмените или завершите его", 409)
            gone = await pool.fetchval(
                "DELETE FROM smm_panels WHERE id=$1 AND owner_id=$2 RETURNING id",
                row["id"], uid)
        except Exception as exc:
            log.exception("smm panel_delete uid=%d panel=%s", uid, row["id"])
            return _owner_reason.response(exc)
        if gone is None:
            return _err("Панель не найдена", 404)
        return _json_resp({"ok": True, "message": "Панель убрана."})

    app.router.add_get("/api/miniapp/smm/panels", panels)
    app.router.add_post("/api/miniapp/smm/panel", panel_add)
    app.router.add_post("/api/miniapp/smm/panel/{pid}/toggle", panel_toggle)
    app.router.add_post("/api/miniapp/smm/panel/{pid}/check", panel_check)
    app.router.add_delete("/api/miniapp/smm/panel/{pid}", panel_delete)

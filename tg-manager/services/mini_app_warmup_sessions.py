"""Сессии прогрева из бота — управление в мини-аппе (эпик S3, паритет).

Сессия прогрева (таблица warmup_sessions) — это несколько аккаунтов и список
целей, которые account_warmer обходит раз в сутки, день за днём. Заводится
она в боте (Прогрев → Новая сессия), и там же была единственная дверь к
ней: список, журнал, пауза, возврат в работу и удаление. Владелец, который
живёт в мини-аппе, не видел, что такие сессии у него работают, и не мог их
остановить.

Здесь — управление уже созданными сессиями. Двух вещей сознательно нет:
* Создания: в мини-аппе прогрев заводится планами по аккаунту
  (account_warmup_plans), и второй способ завести то же самое только запутал бы.
* «Запустить сейчас»: в боте эта кнопка запускает обход прямо из обработчика,
  мимо очереди операций и её журнала (эпик S1 переводит такие пути на
  очередь). Сессия и так идёт сама по расписанию раз в сутки.
"""
from __future__ import annotations

from aiohttp import web

PLAN_LABELS = {"gentle": "Мягкий", "standard": "Обычный", "aggressive": "Интенсивный"}
STATUS_LABELS = {"active": "Идёт", "paused": "На паузе", "completed": "Завершена",
                 "cancelled": "Отменена"}
_COLS = """SELECT id, name, cardinality(account_ids) AS accounts, cardinality(target_refs) AS targets,
                  plan_type, status, current_day, target_days, daily_actions,
                  last_run_at, created_at
             FROM warmup_sessions"""
_OPEN = "owner_id=$1 AND status IN ('active','paused')"
LIST_CAP = 50
LOG_CAP = 15


def _iso(v):
    return v.isoformat() if v else None


def _session(r) -> dict:
    return {"id": int(r["id"]), "name": r["name"] or "", "accounts": int(r["accounts"] or 0),
            "targets": int(r["targets"] or 0), "plan_type": r["plan_type"],
            "plan_label": PLAN_LABELS.get(r["plan_type"], r["plan_type"] or "—"),
            "status": r["status"], "status_label": STATUS_LABELS.get(r["status"], r["status"]),
            "current_day": int(r["current_day"] or 0), "target_days": int(r["target_days"] or 0),
            "daily_actions": int(r["daily_actions"] or 0),
            "last_run_at": _iso(r["last_run_at"]), "created_at": _iso(r["created_at"])}


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def _sid(request) -> int | None:
        try:
            sid = int(request.match_info["sid"])
        except (KeyError, TypeError, ValueError):
            return None
        return sid if 0 < sid < 2**31 else None

    async def sessions_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        try:
            rows = await pool.fetch(
                f"{_COLS} WHERE {_OPEN} ORDER BY created_at DESC, id DESC LIMIT $2", uid, LIST_CAP)
            total = await pool.fetchval(f"SELECT COUNT(*) FROM warmup_sessions WHERE {_OPEN}", uid)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("warmup_sessions list uid=%s", uid)
            return _err("Не удалось загрузить сессии прогрева", 503)
        total = int(total or 0)
        return _json_resp({"sessions": [_session(r) for r in rows],
                           "total": total, "has_more": total > len(rows)})

    async def session_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        sid = _sid(request)
        if sid is None:
            return _err("Сессия не найдена", 404)
        from services import account_warmer
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow(f"{_COLS} WHERE owner_id=$1 AND id=$2", uid, sid)
                if not row:
                    return _err("Сессия не найдена", 404)
                logs = await conn.fetch(
                    """SELECT l.account_id, l.action_type, l.target, l.success, l.performed_at,
                              COALESCE(NULLIF(a.first_name,''), a.phone, '') AS account_name
                         FROM warmup_session_log l
                         LEFT JOIN tg_accounts a ON a.id=l.account_id AND a.owner_id=$2
                        WHERE l.session_id=$1
                        ORDER BY l.performed_at DESC LIMIT 16""", sid, uid)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("warmup_sessions detail uid=%s sid=%s", uid, sid)
            return _err("Не удалось загрузить сессию", 503)
        return _json_resp({"session": _session(row), "truncated": len(logs) > LOG_CAP, "log": [
            {"account_id": l["account_id"], "account_name": l["account_name"],
             "action": account_warmer.action_label(l["action_type"]) if l["action_type"] else "",
             "target": (l["target"] or "")[:80], "success": bool(l["success"]),
             "performed_at": _iso(l["performed_at"])} for l in logs[:LOG_CAP]]})

    async def session_status(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        sid = _sid(request)
        if sid is None:
            return _err("Сессия не найдена", 404)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            body = None
        status = body.get("status") if isinstance(body, dict) else None
        if status not in ("active", "paused"):
            return _err("Укажите: поставить на паузу или вернуть в работу", 400)
        try:
            # Только между «идёт» и «на паузе»: завершённую или отменённую
            # сессию это не воскрешает.
            row = await pool.fetchrow(
                "UPDATE warmup_sessions SET status=$3 WHERE id=$1 AND owner_id=$2 "
                "AND status IN ('active','paused') RETURNING status", sid, uid, status)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("warmup_sessions status uid=%s sid=%s", uid, sid)
            return _err("Не удалось изменить сессию", 503)
        if not row:
            return _err("Сессия не найдена", 404)
        return _json_resp({"ok": True, "status": row["status"],
                           "status_label": STATUS_LABELS[row["status"]]})

    async def session_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        sid = _sid(request)
        if sid is None:
            return _err("Сессия не найдена", 404)
        try:
            row = await pool.fetchrow(
                "DELETE FROM warmup_sessions WHERE id=$1 AND owner_id=$2 RETURNING id", sid, uid)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("warmup_sessions delete uid=%s sid=%s", uid, sid)
            return _err("Не удалось удалить сессию", 503)
        if not row:
            return _err("Сессия не найдена", 404)
        return _json_resp({"ok": True, "id": sid})

    app.router.add_get("/api/miniapp/warmup/sessions", sessions_list)
    app.router.add_get("/api/miniapp/warmup/sessions/{sid}", session_detail)
    app.router.add_post("/api/miniapp/warmup/sessions/{sid}/status", session_status)
    app.router.add_delete("/api/miniapp/warmup/sessions/{sid}", session_delete)

"""Раскладка после проверки аккаунтов (R8).

  • GET /api/miniapp/operation/{op_id}/check_groups — аккаунты, которые взяла
    проверка `check_accounts_health`, разложенные по группам их статуса
    сейчас: живые, ждут после флуда, спам-блок, заморожены, сессия отозвана,
    потеряны, без сессии, выключены. У каждой группы — id аккаунтов, чтобы
    экран мог «выбрать всех в этой группе» и пустить по ним массовое действие.

Читает только своё: и операцию, и аккаунты — по owner_id владельца. Проверка
по чужому срезу (админская, `cross_owner`) сюда не раскладывается: в ней
аккаунты других владельцев.

Группа — по статусу в базе, а не по строке журнала: сбой связи статус
не меняет (см. fleet_checks — «Без подтверждения»), и такой аккаунт остаётся
в прежней группе. Это ровно тот же статус, по которому работают срезы списка
и массовые операции, поэтому «выбрать группу» не разойдётся со списком.
"""
from __future__ import annotations

import json

from aiohttp import web

from services import account_status as _acc_status
from services import op_status as _op_status

# Порядок важности: сначала то, что требует решения, живые — первыми,
# потому что по ним владелец обычно продолжает работу.
GROUPS = (
    ("live", "✅ Живые"),
    ("cooldown", "⏳ Ждут после флуда"),
    ("spamblock", "🚫 Спам-блок"),
    ("frozen", "🧊 Заморожены"),
    ("session_expired", "🔑 Сессия отозвана"),
    ("lost", "💀 Потеряны"),
    ("no_session", "⚪ Без сессии"),
    ("off", "⏸ Выключены"),
)
_LABEL = dict(GROUPS)
_MAX_IDS = 2000


def group_of(row) -> str:
    """Группа одного аккаунта; потеря важнее ограничения, ограничение — флуда."""
    status = str(row["acc_status"] or "active").strip().lower()
    if status in _acc_status.LOST_STATUSES:
        return "lost"
    # Ограничения и отозванная сессия — свои группы, по словарю статусов.
    # Новый статус в словаре без своей группы не пропадает из раскладки.
    if status in _acc_status.RESTRICTED_STATUSES | _acc_status.SESSION_STATUSES:
        return status if status in _LABEL else "lost"
    if not row["has_session"]:
        return "no_session"
    if not row["is_active"]:
        return "off"
    if row["in_cooldown"]:
        return "cooldown"
    return "live"


def _ids(params) -> list[int] | None:
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            return []
    if not isinstance(params, dict):
        return []
    raw = params.get("account_ids")
    if raw is None:
        return None
    out = []
    for x in raw if isinstance(raw, list) else []:
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if 0 < v <= 2**63 - 1:
            out.append(v)
    return out[:_MAX_IDS]


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def check_groups(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        raw = request.match_info.get("op_id", "")
        if not raw.isdigit() or not 0 < int(raw) <= 2147483647:
            return _err("Неверный идентификатор операции", 400)
        op_id = int(raw)
        try:
            op = await pool.fetchrow(
                "SELECT op_type, status, params, total_items, done_items "
                "FROM operation_queue WHERE id=$1 AND owner_id=$2", op_id, uid)
        except Exception:
            log.exception("check_groups op uid=%s op=%s", uid, op_id)
            return _err("Не удалось прочитать проверку. Повторите попытку.", 503)
        if not op:
            return _err("Проверка не найдена", 404)
        if op["op_type"] != "check_accounts_health":
            return _err("Это не проверка аккаунтов", 400)
        params = op["params"]
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except ValueError:
                params = {}
        if isinstance(params, dict) and params.get("cross_owner"):
            return _err("Раскладка показывается только по своим аккаунтам", 400)
        ids = _ids(params)
        where, args = "owner_id=$1", [uid]
        if ids is not None:
            args.append(ids)
            where += " AND id = ANY($2::bigint[])"
        try:
            rows = await pool.fetch(
                "SELECT id, acc_status, is_active, session_str IS DISTINCT FROM '' AS has_session, "
                "(cooldown_until IS NOT NULL AND cooldown_until > now()) AS in_cooldown "
                f"FROM tg_accounts WHERE {where} ORDER BY id LIMIT {_MAX_IDS}", *args)
        except Exception:
            log.exception("check_groups accounts uid=%s op=%s", uid, op_id)
            return _err("Не удалось прочитать аккаунты. Повторите попытку.", 503)
        by: dict[str, list[int]] = {}
        for r in rows:
            by.setdefault(group_of(r), []).append(int(r["id"]))
        status = str(op["status"] or "")
        return _json_resp({
            "ok": True,
            "op_id": op_id,
            "status": status,
            "done": status in _op_status.TERMINAL,
            "total": int(op["total_items"] or 0),
            "checked": int(op["done_items"] or 0),
            # Аккаунты, удалённые после запуска, в раскладку не попадают:
            # их нет, и выбирать их нечего. Число говорит, сколько осталось.
            "accounts": len(rows),
            "groups": [{"code": c, "label": _LABEL[c], "n": len(by[c]), "ids": by[c]}
                       for c, _ in GROUPS if by.get(c)],
        })

    app.router.add_get("/api/miniapp/operation/{op_id}/check_groups", check_groups)

"""Мини-апп: «Темп и состояние» — вкладка модуля «Защита аккаунтов».

Две вещи на одном экране, обе из опроса владельца (01.12.2026):

  • СОСТОЯНИЕ каждого аккаунта прямо сейчас: в строю / пауза (до какого
    времени и почему — флуд Telegram или наш предохранитель) / спам-блок /
    бан / слетела сессия / занят операцией, плюс сколько действий каждого
    вида он сделал за час и за сутки против своего лимита;
  • НАСТРОЙКИ предохранителя темпа (`services/pace_guard`): профиль и ручные
    лимиты по видам действий.

Жалобы и Strike сюда не входят (решение владельца 07.12.2026).
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

from aiohttp import web

from services import account_status as _st
from services import pace_guard as _pg

_PAUSE_LABELS = {
    "pace": "⏸ Лимит темпа",
    "flood": "⏳ Пауза Telegram",
    "rest": "😴 Отдых",
}
_FLOOD_WORDS = ("floodwait", "flood_wait", "flood", "пауза telegram")


def classify(row: dict, now: _dt.datetime) -> dict:
    """Состояние аккаунта одной меткой: код, подпись, срок и причина.

    Порядок важен: потерянный аккаунт «на паузе» — всё равно потерянный, а
    пауза важнее занятости (занятый аккаунт на паузе ничего не делает)."""
    status = str(row.get("acc_status") or "active").strip().lower()
    reason = (row.get("status_reason") or "").strip()
    cd = row.get("cooldown_until")
    shield = row.get("shield_paused_until")
    if status in _st.LOST_STATUSES:
        return {"state": "lost", "label": "⛔ " + _st.ru_label(status),
                "reason": reason}
    if status in _st.RESTRICTED_STATUSES:
        return {"state": "restricted", "label": "🚫 " + _st.ru_label(status),
                "reason": reason, "until": cd if cd and cd > now else None}
    if status in _st.SESSION_STATUSES:
        return {"state": "session", "label": "🔌 " + _st.ru_label(status),
                "reason": reason}
    if cd and cd > now:
        low = reason.lower()
        if low.startswith("предохранитель темпа"):
            kind = "pace"
        elif any(w in low for w in _FLOOD_WORDS):
            kind = "flood"
        else:
            kind = "rest"
        return {"state": kind, "label": _PAUSE_LABELS[kind], "until": cd,
                "reason": reason}
    if shield and shield > now:
        return {"state": "shield", "label": "🛡 Пауза щита", "until": shield,
                "reason": reason}
    if not row.get("is_active"):
        return {"state": "off", "label": "⚪ Выключен", "reason": ""}
    lease = row.get("op_lease_until")
    if row.get("in_operation") and (lease is None or lease > now):
        return {"state": "busy", "label": "⚙️ Работает в операции", "reason": ""}
    return {"state": "ok", "label": "✅ В строю", "reason": ""}


def _usage_rows(usage: dict, limits: dict) -> list[dict]:
    out = []
    for kind in _pg.KINDS:
        u = usage.get(kind)
        if not u:
            continue
        lim = limits.get(kind) or {}
        ph, pd = int(lim.get("per_hour") or 0), int(lim.get("per_day") or 0)
        near = (ph and u["hour"] >= ph * 0.8) or (pd and u["day"] >= pd * 0.8)
        full = (ph and u["hour"] >= ph) or (pd and u["day"] >= pd)
        out.append({"kind": kind, "label": _pg.KIND_LABELS[kind],
                    "hour": u["hour"], "day": u["day"],
                    "per_hour": ph, "per_day": pd,
                    "level": "full" if full else "near" if near else "ok"})
    return out


async def snapshot(pool, owner_id: int) -> dict:
    policy = await _pg.get_policy(pool, owner_id)
    rows = await pool.fetch(
        """SELECT id, phone, first_name, username, is_active, acc_status,
                  status_reason, cooldown_until, shield_paused_until,
                  in_operation, op_lease_until, last_flood_at,
                  COALESCE(flood_count_7d, 0) AS flood_count_7d
             FROM tg_accounts
            WHERE owner_id = $1
            ORDER BY id""", int(owner_id))
    usage = await _pg.usage_from_db(pool, owner_id)
    now = _dt.datetime.now(_dt.timezone.utc)
    accounts, counts = [], {}
    for r in rows:
        d = dict(r)
        st = classify(d, now)
        counts[st["state"]] = counts.get(st["state"], 0) + 1
        until = st.get("until")
        phone = str(d.get("phone") or "")
        accounts.append({
            "id": int(d["id"]),
            "name": (d.get("first_name") or "").strip()
                    or (("@" + d["username"]) if d.get("username") else "")
                    or (("…" + phone[-4:]) if phone else f"#{d['id']}"),
            "state": st["state"], "label": st["label"],
            "reason": st.get("reason") or "",
            "until": until.isoformat() if until else None,
            "left_s": int((until - now).total_seconds()) if until else 0,
            "floods_7d": int(d["flood_count_7d"]),
            "usage": _usage_rows(usage.get(int(d["id"]), {}), policy["limits"]),
        })
    return {
        "preset": policy["preset"],
        "presets": [{"key": k, "label": v} for k, v in _pg.PRESET_LABELS.items()],
        "kinds": [{"key": k, "label": _pg.KIND_LABELS[k]} for k in _pg.KINDS],
        "limits": policy["limits"],
        "overrides": policy["overrides"],
        "counts": counts,
        "accounts": accounts,
    }


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def pace_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await snapshot(pool, uid))
        except Exception:
            log.exception("pace_guard snapshot uid=%s", uid)
            return _err("Не удалось загрузить состояние аккаунтов", 500)

    async def pace_save(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data: Any = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        if not isinstance(data, dict):
            return _err("Не удалось разобрать запрос")
        preset = data.get("preset")
        if preset is not None and preset not in _pg.PRESET_LABELS:
            return _err("Неизвестный профиль темпа")
        overrides = data.get("overrides")
        if overrides is not None and not isinstance(overrides, dict):
            return _err("Лимиты должны быть списком по видам действий")
        try:
            await _pg.save_policy(pool, uid, preset=preset, overrides=overrides,
                                  reset_overrides=bool(data.get("reset")))
            return _json_resp(await snapshot(pool, uid))
        except ValueError as exc:
            return _err(str(exc))
        except Exception:
            log.exception("pace_guard save uid=%s", uid)
            return _err("Не удалось сохранить настройки темпа", 500)

    app.router.add_get("/api/miniapp/pace_guard", pace_get)
    app.router.add_post("/api/miniapp/pace_guard", pace_save)

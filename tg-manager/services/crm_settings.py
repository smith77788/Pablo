"""Настройки CRM владельца: срок ответа, цена минуты команды, утренний план.

Одно место для всего, что CRM не может угадать сама (правило «не кладбище
кнопок»: настройки не живут на рабочих экранах). Без строки в crm_settings —
значения по умолчанию; цена минуты по умолчанию не задана, и тогда
«убыточные клиенты» не считаются вовсе, а не считаются с выдуманной ценой.
"""
from __future__ import annotations

from typing import Optional

DEFAULTS = {"reply_target_min": 15, "minute_cost": None, "minute_cost_currency": None,
            "minutes_per_reply": 2.0, "morning_plan": True, "reply_nudge": True,
            "holdout_pct": 10}


async def get(pool, owner_id: int) -> dict:
    row = await pool.fetchrow(
        "SELECT reply_target_min, minute_cost, minute_cost_currency, minutes_per_reply, reply_nudge, holdout_pct "
        "FROM crm_settings WHERE owner_id = $1", int(owner_id))
    out = dict(DEFAULTS)
    if row:
        out.update({"reply_target_min": int(row["reply_target_min"]),
                    "minute_cost": float(row["minute_cost"]) if row["minute_cost"] is not None else None,
                    "minute_cost_currency": row["minute_cost_currency"],
                    "minutes_per_reply": float(row["minutes_per_reply"]),
                    "reply_nudge": bool(row["reply_nudge"]),
                    "holdout_pct": int(row["holdout_pct"])})
    plan = await pool.fetchval("SELECT enabled FROM crm_morning_plans WHERE owner_id = $1", int(owner_id))
    out["morning_plan"] = True if plan is None else bool(plan)
    return out


def clean(data: dict) -> tuple[dict, Optional[str]]:
    """Проверка ввода с экрана → (значения, ошибка по-русски). ЧИСТАЯ."""
    out = {}
    if "reply_target_min" in data:
        try:
            v = int(data["reply_target_min"])
        except (TypeError, ValueError):
            return {}, "Срок ответа — целое число минут"
        if not 1 <= v <= 1440:
            return {}, "Срок ответа — от 1 минуты до суток"
        out["reply_target_min"] = v
    if "minute_cost" in data:
        raw = data["minute_cost"]
        if raw in (None, ""):
            out["minute_cost"] = None
        else:
            try:
                v = float(raw)
            except (TypeError, ValueError):
                return {}, "Цена минуты — число"
            if not 0 <= v <= 1_000_000:
                return {}, "Цена минуты вне разумных пределов"
            out["minute_cost"] = v
    if "minute_cost_currency" in data:
        cur = str(data.get("minute_cost_currency") or "").strip().upper()
        if cur and (len(cur) != 3 or not cur.isalpha()):
            return {}, "Валюта — трёхбуквенный код, например UAH"
        out["minute_cost_currency"] = cur or None
    if "minutes_per_reply" in data:
        try:
            v = float(data["minutes_per_reply"])
        except (TypeError, ValueError):
            return {}, "Минут на ответ — число"
        if not 0 < v <= 120:
            return {}, "Минут на ответ — от 0 до 120"
        out["minutes_per_reply"] = v
    if "morning_plan" in data:
        out["morning_plan"] = bool(data["morning_plan"])
    if "reply_nudge" in data:
        out["reply_nudge"] = bool(data["reply_nudge"])
    if "holdout_pct" in data:
        try:
            v = int(data["holdout_pct"])
        except (TypeError, ValueError):
            return {}, "Контрольная группа — целое число процентов"
        if not 0 <= v <= 30:
            return {}, "Контрольная группа — от 0 до 30%"
        out["holdout_pct"] = v
    return out, None


_SAVE_SQL = """
UPDATE crm_settings SET
    reply_target_min     = CASE WHEN $2 THEN $3::int ELSE reply_target_min END,
    minute_cost          = CASE WHEN $4 THEN $5::numeric ELSE minute_cost END,
    minute_cost_currency = CASE WHEN $6 THEN $7::text ELSE minute_cost_currency END,
    minutes_per_reply    = CASE WHEN $8 THEN $9::numeric ELSE minutes_per_reply END,
    holdout_pct          = CASE WHEN $10 THEN $11::int ELSE holdout_pct END,
    updated_at = NOW()
WHERE owner_id = $1
"""


async def save(pool, owner_id: int, values: dict) -> dict:
    cols = ("reply_target_min", "minute_cost", "minute_cost_currency", "minutes_per_reply",
            "holdout_pct")
    if any(k in values for k in cols):
        await pool.execute(
            "INSERT INTO crm_settings (owner_id) VALUES ($1) ON CONFLICT (owner_id) DO NOTHING",
            int(owner_id))
        args = [int(owner_id)]
        for k in cols:
            args += [k in values, values.get(k)]
        await pool.execute(_SAVE_SQL, *args)
    if "morning_plan" in values:
        from services.crm_morning_plan import set_enabled
        await set_enabled(pool, owner_id, values["morning_plan"])
    if "reply_nudge" in values:
        from services.crm_reply_timer import set_enabled as _nudge
        await _nudge(pool, owner_id, values["reply_nudge"])
    return await get(pool, owner_id)

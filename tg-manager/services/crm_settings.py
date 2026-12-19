"""Настройки CRM владельца: срок ответа, цена минуты команды, утренний план.

Одно место для всего, что CRM не может угадать сама (правило «не кладбище
кнопок»: настройки не живут на рабочих экранах). Без строки в crm_settings —
значения по умолчанию; цена минуты по умолчанию не задана, и тогда
«убыточные клиенты» не считаются вовсе, а не считаются с выдуманной ценой.
"""
from __future__ import annotations

from typing import Optional

DEFAULTS = {"reply_target_min": 15, "minute_cost": None, "minute_cost_currency": None,
            "minutes_per_reply": 2.0, "morning_plan": True}


async def get(pool, owner_id: int) -> dict:
    row = await pool.fetchrow(
        "SELECT reply_target_min, minute_cost, minute_cost_currency, minutes_per_reply "
        "FROM crm_settings WHERE owner_id = $1", int(owner_id))
    out = dict(DEFAULTS)
    if row:
        out.update({"reply_target_min": int(row["reply_target_min"]),
                    "minute_cost": float(row["minute_cost"]) if row["minute_cost"] is not None else None,
                    "minute_cost_currency": row["minute_cost_currency"],
                    "minutes_per_reply": float(row["minutes_per_reply"])})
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
    return out, None


async def save(pool, owner_id: int, values: dict) -> dict:
    cols = [k for k in ("reply_target_min", "minute_cost", "minute_cost_currency", "minutes_per_reply")
            if k in values]
    if cols:
        args = [int(owner_id)] + [values[k] for k in cols]
        sets = ", ".join(f"{k} = EXCLUDED.{k}" for k in cols)
        await pool.execute(
            f"INSERT INTO crm_settings (owner_id, {', '.join(cols)}) "
            f"VALUES ($1, {', '.join(f'${i + 2}' for i in range(len(cols)))}) "
            f"ON CONFLICT (owner_id) DO UPDATE SET {sets}, updated_at = NOW()", *args)
    if "morning_plan" in values:
        from services.crm_morning_plan import set_enabled
        await set_enabled(pool, owner_id, values["morning_plan"])
    return await get(pool, owner_id)

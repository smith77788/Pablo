"""Хранилище: подписи времени в списке диалогов.

Вынесено из bot/handlers/business_vault.py (хендлер заморожен по размеру,
deploy/scripts/code_quality_gate.py).
"""
from __future__ import annotations


def ago(iso: str | None) -> str:
    """«5 мин», «3 ч», «2 дн» — без часового пояса, который бот не знает."""
    if not iso:
        return ""
    import datetime as _dt
    try:
        ts = _dt.datetime.fromisoformat(iso)
    except ValueError:
        return ""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=_dt.timezone.utc)
    secs = max(0, (_dt.datetime.now(_dt.timezone.utc) - ts).total_seconds())
    if secs < 60:
        return "сейчас"
    if secs < 3600:
        return f"{int(secs // 60)} мин"
    if secs < 86400:
        return f"{int(secs // 3600)} ч"
    if secs < 86400 * 30:
        return f"{int(secs // 86400)} дн"
    return ts.strftime("%d.%m.%y")

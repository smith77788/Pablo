"""Паспорт: состояние каждого свойства ресурса по доказательствам.

Состояния те же, что у Гео-сети (services/geo_os/twin.py):
    planned   — есть только замысел;
    exists    — запись есть, свежего подтверждения Telegram нет;
    confirmed — Telegram подтвердил недавно;
    missing   — Telegram отказал или ответил, что этого нет;
    unknown   — попытка была, исход не подтверждён: повторять вслепую нельзя.

Факт — последнее известное о свойстве: value (последнее подтверждённое значение), outcome, source,
reason, at. Отказ и потеря ответа НЕ стирают прежнее подтверждённое значение.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from services.resource_lifecycle import genome

STATES = {"planned": "Предусмотрено", "exists": "Существует", "confirmed": "Подтверждено",
          "missing": "Отсутствует", "unknown": "Неизвестно"}
OUTCOMES = ("attempting", "confirmed", "recorded", "refused", "unknown")
_WITH_VALUE = ("confirmed", "recorded")
FRESH = timedelta(days=3)
ATTEMPT_LIMIT = timedelta(minutes=15)
# Свойства, которые не задаются человеком, но наблюдаются.
OBSERVED_RU = {"alive": "Доступен в Telegram", "control": "Права владельца",
               "backup": "Резервный администратор", "content": "Есть публикации"}


def label(key: str) -> str:
    return OBSERVED_RU.get(key) or genome.FIELDS[key].label


def state_of(fact: dict | None, now: datetime) -> tuple[str, str]:
    """(состояние, причина) одного факта."""
    if fact is None:
        return "planned", "Проверок и попыток не было"
    outcome, reason, age = fact["outcome"], fact.get("reason") or "", now - fact["at"]
    if outcome == "attempting":
        if age <= ATTEMPT_LIMIT:
            return "planned", "Выполняется"
        return "unknown", "Действие началось и оборвалось; ответа Telegram нет"
    if outcome == "refused":
        return "missing", reason or "Telegram отказал"
    if outcome == "unknown":
        return "unknown", reason or "Исход не подтверждён"
    if outcome == "recorded":
        return "exists", reason or "Записано при создании, в Telegram не проверялось"
    if age > FRESH:
        return "exists", f"Последнее подтверждение старше {FRESH.days} дн."
    return "confirmed", reason or "Telegram подтвердил"


def _same(key: str, want, have) -> bool:
    if key == "username":
        return str(want).lower() == str(have or "").lower()
    if isinstance(want, bool):
        return want == bool(have)
    return want == have or (not want and not have)


def verdict(key: str, want, fact: dict | None, now: datetime) -> bool | None:
    """Совпадает ли факт с замыслом: да, нет или неизвестно.

    «Да» — только по свежему подтверждению. «Нет» — по отказу или по подтверждённому другому значению.
    """
    state, _ = state_of(fact, now)
    if state == "missing":
        return False if want not in (False, "", None) else True
    if state != "confirmed":
        return None
    return _same(key, want, fact["value"])


def card(kind: str, resolved: dict[str, dict], facts: dict[str, dict], now: datetime) -> list[dict]:
    """Строки паспорта: замысел, факт, состояние и доказательство каждого наблюдаемого свойства."""
    rows = []
    keys = [k for k, f in genome.FIELDS.items() if f.observed and kind in f.kinds]
    for key in ["alive", "control", *keys, "content"]:
        item, fact = resolved.get(key), facts.get(key)
        if item is None and fact is None and key not in ("alive", "control"):
            continue
        state, why = state_of(fact, now)
        want = item["value"] if item else None
        known = fact is not None and fact["value"] is not None
        fits = verdict(key, want, fact, now) if item else None
        rows.append({
            "field": key, "label": label(key), "state": state, "state_label": STATES[state], "reason": why,
            "want": genome.show(key, want) if item else None,
            "layer": genome.LAYER_RU[item["layer"]] if item else None,
            "have": genome.show(key, fact["value"]) if known else None, "matches": fits,
            "source": fact["source"] if fact else None, "at": fact["at"].isoformat() if fact else None,
        })
    return rows


def newer(old: dict | None, new: dict) -> dict | None:
    """Каким станет факт после наблюдения; None — наблюдение ничего не меняет.

    Порядок прихода не важен: побеждает более позднее время, а не последняя запись. Подтверждение Telegram
    всегда сильнее записи из нашей базы. Значение меняет только ответ с содержанием, поэтому отказ и
    потерянный ответ не стирают последнее подтверждённое значение, даже если оно пришло позже них.
    """
    if old is None:
        return new if new["outcome"] in _WITH_VALUE else {**new, "value": None}
    upgrade = old["outcome"] == "recorded" and new["outcome"] == "confirmed"
    if new["outcome"] == "recorded" and old["outcome"] == "confirmed":
        return None
    if new["at"] < old["at"] and not upgrade:
        if new["outcome"] == "confirmed" and old["outcome"] not in _WITH_VALUE and old["value"] is None:
            return {**old, "value": new["value"]}
        return None
    return new if new["outcome"] in _WITH_VALUE else {**new, "value": old["value"]}

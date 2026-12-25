"""Цифровая модель сети: состояние каждого ресурса и доказательство к нему.

Пять состояний, и ни одно не угадывается:

    planned   предусмотрено — есть в проекте, в Telegram не создавалось
    exists    существует    — есть запись об объекте, но свежей проверки нет
    confirmed подтверждено  — Telegram отвечал про этот объект недавно
    missing   отсутствует   — создать отказались или объект заблокирован/удалён
    unknown   неизвестно    — исход не подтверждён; повторять вслепую нельзя

Вход — снимок фактов (`store.load_facts`), выход — чистая функция от него:
одинаковый снимок всегда даёт одинаковую модель.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from services.geo_os import model

STATES = {
    "planned": "Предусмотрено", "exists": "Существует", "confirmed": "Подтверждено",
    "missing": "Отсутствует", "unknown": "Неизвестно",
}
# Отказ связи — не отказ Telegram: объект мог быть создан, а ответ потерян.
_AMBIGUOUS = ("timeout", "timed out", "connection", "disconnected", "таймаут", "не подтвердил")


def _when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _evidence(state: str, stage: str, source: str, at: str | None, reason: str) -> dict:
    return {"state": state, "stage": stage, "source": source, "at": at, "reason": reason}


def _object_evidence(binding: dict, observed: datetime, days: int) -> dict:
    obj, removed = binding.get("object"), binding.get("removed")
    if obj is None:
        if removed and removed["reason"] == "gone":
            return _evidence("missing", "lost", "Журнал удалённых ресурсов", removed["at"],
                             "Telegram перестал отдавать этот объект")
        if removed:
            return _evidence("unknown", "unlisted", "Журнал удалённых ресурсов", removed["at"],
                             "Вы убрали объект из каталога; есть ли он в Telegram, не проверялось")
        return _evidence("unknown", "unlisted", "Каталог ресурсов", None,
                         "Id объекта сохранён, но в каталоге его нет. Обновите список своих ресурсов")
    if obj["blocked"]:
        return _evidence("missing", "blocked", "Каталог ресурсов", obj["blocked_at"],
                         obj["block_reason"] or "Telegram заблокировал объект")
    if obj["deleted"]:
        return _evidence("missing", "lost", "Каталог ресурсов", obj["blocked_at"], "Объект удалён")
    seen = _when(obj["seen_at"])
    if obj["doubt"]:
        return _evidence("exists", "doubt", "Каталог ресурсов", obj["seen_at"], obj["doubt"])
    if seen is None:
        return _evidence("exists", "unchecked", "Каталог ресурсов", None,
                         "Запись есть, но проверок в Telegram не было")
    if observed - seen > timedelta(days=days):
        return _evidence("exists", "stale", "Проверка в Telegram", obj["seen_at"],
                         f"Последнее подтверждение старше {days} дн.")
    return _evidence("confirmed", "actual", "Проверка в Telegram", obj["seen_at"],
                     "Telegram отвечал про этот объект")


def observe(binding: dict | None, observed_at: str, days: int) -> dict:
    """Состояние одного ресурса по его привязке к журналу и каталогу."""
    if not binding:
        return _evidence("planned", "intent", "Проект", None, "Есть только в проекте")
    observed = datetime.fromisoformat(observed_at)
    target, op = binding.get("target"), binding.get("op")
    if target is None:
        return _object_evidence(binding, observed, days)
    source = f"Цель №{target['id']}" + (f", операция №{op['id']}" if op else "")
    at = op["finished_at"] if op else None
    status = target["status"]
    if target["result_id"]:
        # Id объекта сильнее статуса цели: ресурс уже создан, что бы ни было дальше.
        return _object_evidence(binding, observed, days)
    if status == "done":
        return _evidence("unknown", "unproven", source, at,
                         "Операция отчиталась о готовности, но id объекта не сохранён")
    in_flight = bool(op and op["in_flight"])
    if status == "running":
        if in_flight:
            return _evidence("planned", "running", source, None, "Создаётся прямо сейчас")
        return _evidence("unknown", "interrupted", source, at,
                         "Создание началось и оборвалось; ответа Telegram нет")
    if status == "failed":
        error = target["error"] or "Причина не записана"
        # NULL в retryable и «сетевые» ошибки ботов трактуются одинаково строго.
        ambiguous = any(mark in error.lower() for mark in _AMBIGUOUS)
        if ambiguous:
            return _evidence("unknown", "ambiguous", source, at, error)
        return _evidence("missing", "refused", source, at, error)
    if status == "pending" and in_flight:
        return _evidence("planned", "queued", source, None, "Стоит в очереди на создание")
    if status == "pending" and op is None and not target["cancelled"]:
        return _evidence("planned", "prepared", source, None,
                         "Подготовлено, но в очередь операций не попало")
    return _evidence("planned", "stopped", source, at, "Операция остановлена до создания этого ресурса")


def mismatches(resource: model.Resource, binding: dict | None) -> list[dict]:
    """Где факт расходится с проектом. Неизвестное поле — не расхождение."""
    obj = (binding or {}).get("object")
    if not obj:
        return []
    pairs = [("name", resource.name, obj["title"]),
             ("username", resource.username.lower(), (obj["username"] or "").lower())]
    if obj["about"] is not None and resource.about:
        pairs.append(("about", resource.about, obj["about"]))
    out = [{"field": key, "label": model.SETTING_RU[key], "want": want, "have": have or ""}
           for key, want, have in pairs
           if want != (have or "") and (want or key == "username")
           and not (key == "username" and resource.username_wanted and not want)]
    wanted = resource.settings.get("right")
    if wanted and obj["right"] and obj["right"] != wanted and obj["right"] != "creator":
        out.append({"field": "right", "label": model.SETTING_RU["right"],
                    "want": model.RIGHTS[wanted], "have": model.RIGHTS.get(obj["right"], "нет прав")})
    return out


def _empty() -> dict:
    return dict.fromkeys(STATES, 0)


def build(design: dict, facts: dict, resources: list[model.Resource] | None = None) -> dict:
    """Граф проект → страны → регионы → города → ресурсы с состояниями."""
    resources = model.expand(design) if resources is None else resources
    days, bindings = model.fresh_days(design), facts["bindings"]
    nodes: dict[str, dict] = {"project": {"address": "project", "parent": None, "level": "project",
                                          "title": "Проект", "counts": _empty(), "drift": 0}}

    def group(address: str, parent: str, level: str, title: str) -> None:
        nodes.setdefault(address, {"address": address, "parent": parent, "level": level,
                                   "title": title, "counts": _empty(), "drift": 0})

    from services.geo_data import country_display_name

    for r in resources:
        place = r.place
        chain = [model.country_address(place), model.region_address(place), model.city_address(place)]
        group(chain[0], "project", "country", country_display_name(place) or "Страна не указана")
        group(chain[1], chain[0], "region", place["region"] or "Регион не указан")
        group(chain[2], chain[1], "city", place["city_native"] or place["city"])
        binding = bindings.get(r.address)
        evidence = observe(binding, facts["observed_at"], days)
        drift = mismatches(r, binding)
        obj = (binding or {}).get("object") or {}
        nodes[r.address] = {
            "address": r.address, "parent": chain[2], "level": "resource", "title": r.name or r.title,
            "kind": r.kind, "component": r.component, "component_title": r.title,
            "username": r.username, "evidence": evidence, "drift": drift,
            "needs": list(r.needs), "actual": {
                "title": obj.get("title"), "username": obj.get("username"),
                "account": obj.get("acc_id"), "right": obj.get("right"),
                "managed_id": obj.get("id"), "object_id": obj.get("object_id"),
            } if obj else None,
        }
        for address in ("project", *chain):
            nodes[address]["counts"][evidence["state"]] += 1
            nodes[address]["drift"] += bool(drift)
    known = {r.address for r in resources}
    orphans = [{"address": a, "title": (b.get("object") or {}).get("title") or a,
                "evidence": observe(b, facts["observed_at"], days)}
               for a, b in sorted(bindings.items()) if a not in known]
    total = len(resources)
    counts = nodes["project"]["counts"]
    return {"nodes": list(nodes.values()), "orphans": orphans, "total": total, "counts": counts,
            "observed_at": facts["observed_at"], "fresh_days": days,
            # Доля сети, про которую есть свежий ответ Telegram, а не запись в базе.
            "proven_share": round(100 * counts["confirmed"] / total) if total else None}

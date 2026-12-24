"""Готовность к работе: вывод из требований, а не балл.

Каждое требование имеет одно из трёх значений: выполнено, нарушено, неизвестно. Итог — трёхзначное «И»
(логика Клини): одно нарушение решает «не готов», без нарушений одно неизвестное решает «неизвестно».
Возраст, просмотры и реакции в требования не входят: они не доказывают, что ресурс настроен и доступен.
"""
from __future__ import annotations

from datetime import datetime

from services.resource_lifecycle import genome, passport

VERDICTS = {"ready": "Готов к работе", "not_ready": "Не готов", "unknown": "Неизвестно"}
# Проверка, которая снимает неизвестность. «card» — одно чтение карточки в Telegram сразу по всем полям.
PROBES = {"card": "Сверить с Telegram"}
_REPAIRABLE = ("title", "about", "username", "avatar")


def _req(key: str, title: str, ok: bool | None, why: str, *, probe: str | None = None,
         cause: str | None = None, fix: str | None = None) -> dict:
    return {"key": key, "title": title, "ok": ok, "why": why, "cause": cause or key,
            "probe": probe if ok is None else None, "fix": fix if ok is False else None}


def _fact_req(key: str, title: str, want, facts: dict, now: datetime, kind: str) -> dict:
    fact = facts.get(key)
    state, why = passport.state_of(fact, now)
    ok = passport.verdict(key, want, fact, now)
    if ok is False and state == "confirmed":
        why = f"Задано «{genome.show(key, want)}», в Telegram «{genome.show(key, fact['value'])}»"
    can_fix = key in _REPAIRABLE and kind != "bot" and want not in (False, "")
    return _req(key, title, ok, why, probe="card", cause=f"field:{key}", fix="repair" if can_fix else None)


def requirements(kind: str, values: dict, facts: dict[str, dict], runtime: dict, now: datetime) -> list[dict]:
    """Требования именно к этому ресурсу: вид, назначение и заданные свойства определяют список."""
    out = [_fact_req("alive", "Доступен в Telegram", True, facts, now, kind),
           _fact_req("control", "Права владельца подтверждены", True, facts, now, kind)]
    purpose = values.get("purpose")
    creator, backup = runtime.get("creator"), runtime.get("backup")
    if kind != "bot" and purpose != "archive":
        able = [a for a in (creator, backup) if a and a["ok"]]
        why = (f"Публикует аккаунт #{able[0]['id']}" if able else
               "; ".join(a["why"] for a in (creator, backup) if a) or "Аккаунт-исполнитель не назначен")
        out.append(_req("executor", "Есть кому работать", bool(able), why, fix="account",
                        cause=f"account:{creator['id']}" if creator else "account:none"))
    if values.get("backup_admin"):
        out.append(_req("backup", "Назначен резервный администратор", backup is not None,
                        f"Аккаунт #{backup['id']}" if backup else "Резервный администратор не назначен"))
    for key, f in genome.FIELDS.items():
        if not f.observed or kind not in f.kinds or key not in values:
            continue
        if key == "public" and values.get("username"):
            continue  # точный адрес строже: он уже требует публичности
        out.append(_fact_req(key, f.label, values[key], facts, now, kind))
    if purpose in ("community", "service") and not values.get("about"):
        have = facts.get("about")
        state, why = passport.state_of(have, now)
        ok = bool(have["value"]) if state == "confirmed" else (False if state == "missing" else None)
        out.append(_req("about", "Есть описание для людей", ok,
                        why if ok is not False else "Описание пустое: человеку не понять, куда он попал",
                        probe="card", cause="field:about", fix="override"))
    if purpose == "publish" and kind != "bot":
        content, seen = runtime["content"], facts.get("content")
        looked = passport.state_of(seen, now)[0] == "confirmed"
        source = bool(values.get("templates") or values.get("ai_share") or content["approved"])
        out.append(_req("source", "Есть что публиковать", source,
                        f"Одобренных черновиков: {content['approved']}" if content["approved"] else
                        "Источник текстов задан" if source else
                        "ИИ выключен, заготовок и одобренных черновиков нет",
                        cause="content:none", fix="draft"))
        # Журнал фермы сильнее взгляда со стороны, но пустой журнал не спорит с тем, что видно в Telegram.
        first = True if content["published"] else bool(seen["value"]) if looked else (
            None if content["unconfirmed"] else False)
        out.append(_req("content", "Читателю есть что прочитать", first,
                        f"Подтверждённых публикаций: {content['published']}" if content["published"] else
                        "Публикации видны в Telegram" if first else
                        "Выход публикаций не подтверждён" if first is None else
                        "Публикаций ещё не было", probe="card", cause="content:empty", fix="draft"))
    for c in genome.conflicts(kind, values):
        if c["code"] != "no_content":  # то же говорит требование «Есть что публиковать»
            out.append(_req("conflict:" + c["code"], "Настройки совместимы", False, c["text"], fix="override",
                            cause="conflict:" + c["code"]))
    return out


def conclude(reqs: list[dict]) -> str:
    if any(r["ok"] is False for r in reqs):
        return "not_ready"
    return "unknown" if any(r["ok"] is None for r in reqs) else "ready"


def assess(kind: str, values: dict, facts: dict[str, dict], runtime: dict, now: datetime) -> dict:
    reqs = requirements(kind, values, facts, runtime, now)
    result = conclude(reqs)
    return {"verdict": result, "label": VERDICTS[result], "requirements": reqs,
            "met": sum(r["ok"] is True for r in reqs), "total": len(reqs),
            "probes": plan_probes(reqs)}


def plan_probes(reqs: list[dict]) -> list[str]:
    """Наименьший набор проверок, который может изменить вывод.

    При доказанном нарушении проверка неизвестного вывод не изменит, поэтому обращаться в Telegram незачем.
    """
    if any(r["ok"] is False for r in reqs):
        return []
    return sorted({r["probe"] for r in reqs if r["ok"] is None and r["probe"]})

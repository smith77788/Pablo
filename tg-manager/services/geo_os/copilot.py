"""Помощник инженера: находит противоречия и предлагает ДОКАЗАННЫЕ правки.

Совет без проверки — это мнение. Здесь каждый вариант сначала применяется к
копии проекта, план собирается заново, и вариант показывается, только если
проблем стало меньше. Рядом стоит измеренный результат: было → станет.

Текстовый помощник (`ask`) отвечает фактами проекта, посчитанными на своём сервере:
вопросы владельца и данные проекта не передаются внешним моделям.
"""
from __future__ import annotations

import json
import re

from services.geo_os import compiler, model, resilience, twin

_MAX_TRIES = 24
_CITY_TOKENS = ("{{CITY", "{{SCOPE")


def _set(design: dict, address: str, **settings) -> dict:
    """Копия проекта, где слой `address` получил новые значения настроек."""
    if address == "project":
        return {**design, "defaults": {**design["defaults"], **settings}}
    if address.startswith("component:"):
        key = address.partition(":")[2]
        return {**design, "components": [
            {**c, "settings": {**c["settings"], **settings}} if c["key"] == key else c
            for c in design["components"]]}
    row = design["overrides"].get(address, {})
    return {**design, "overrides": {**design["overrides"],
                                    address: {**row, "settings": {**row.get("settings", {}), **settings}}}}


def _unset(design: dict, address: str, name: str) -> dict:
    def drop(settings: dict) -> dict:
        return {k: v for k, v in settings.items() if k != name}

    if address == "project":
        return {**design, "defaults": drop(design["defaults"])}
    if address.startswith("component:"):
        key = address.partition(":")[2]
        return {**design, "components": [{**c, "settings": drop(c["settings"])} if c["key"] == key else c
                                         for c in design["components"]]}
    row = design["overrides"].get(address)
    if not row:
        return design
    return {**design, "overrides": {**design["overrides"], address: {**row, "settings": drop(row.get("settings", {}))}}}


def _law(design: dict, key: str, value: int) -> dict:
    return {**design, "laws": {**design["laws"], key: value}}


def _candidates(design: dict, facts: dict, plan: dict, conflict: dict, r: model.Resource | None):
    """Варианты правки для одного конфликта: (что сделать, новый проект)."""
    code = conflict["code"]
    if code.startswith("law_max"):
        better = resilience.rebalance(design, facts, plan)
        if better:
            yield "Распределить новые ресурсы по аккаунтам ровнее", better["design"]
    if code.startswith("law_"):
        key = code.removeprefix("law_")
        low, high = model.LAWS[key]
        yield f"Ослабить правило сети до {conflict['need']}", _law(design, key, min(high, max(low, conflict["need"])))
        return
    if r is None:
        return
    component = f"component:{r.component}"
    if code in ("username_duplicate", "username_invalid", "username_taken"):
        source, now = r.origin.get("username", component), r.settings.get("username") or ""
        base = now.strip().removeprefix("@")
        if "{{CITY_SLUG}}" not in base:
            yield "Добавить город в шаблон адреса", _set(design, source, username=f"{base}_{{{{CITY_SLUG}}}}".strip("_"))
        yield (f"Дать компоненту «{r.title}» свой адрес",
               _set(design, component, username="_".join(filter(None, (
                   base.replace("_{{CITY_SLUG}}", ""), r.component.replace("-", "_"), "{{CITY_SLUG}}")))))
        yield "Добавить код страны в шаблон адреса", _set(design, source, username=f"{base}_{{{{COUNTRY_CODE}}}}".strip("_"))
        if r.kind != "bot":
            yield "Сделать только этот ресурс закрытым, без адреса", _set(design, r.address, username="")
    elif code == "bot_username":
        yield "Задать адрес бота по городу", _set(design, component, username="{{CITY_SLUG}}_" + r.component.replace("-", "_"))
    elif code in ("name_duplicate", "name_empty"):
        source, now = r.origin.get("name", component), r.settings.get("name") or ""
        if not any(t in now for t in _CITY_TOKENS):
            yield "Добавить город в шаблон названия", _set(design, source, name=f"{now} {{{{CITY_NAME}}}}".strip())
        yield (f"Дать компоненту «{r.title}» своё название",
               _set(design, component, name=f"{r.title} {{{{CITY_NAME}}}}"))
        if r.place["region"]:
            yield "Добавить регион в название этого ресурса", _set(design, r.address, name=f"{r.name} ({r.place['region']})".strip())
    elif code == "name_long":
        yield "Сократить название этого ресурса", _set(design, r.address, name=r.name[:compiler.TITLE_LIMIT[r.kind]].rstrip())
    elif code == "timezone_unknown":
        yield "Вернуть часовой пояс города", _unset(design, r.origin.get("timezone", component), "timezone")
    elif code == "account_unavailable":
        yield "Снять закрепление аккаунта", _unset(design, r.origin.get("account", r.address), "account")
    elif code in ("role_missing", "role_empty"):
        for role in design["roles"]:
            if any(facts["accounts"].get(str(a), {}).get("usable") for a in role["accounts"]):
                yield f"Поручить создание роли «{role['title']}»", _set(design, r.origin.get("role", "project"), role=role["key"])
        ready = sorted(int(a) for a, row in facts["accounts"].items() if row["usable"])
        key = conflict.get("role")
        if ready and key:
            yield (f"Добавить в роль готовые аккаунты ({len(ready)})",
                   {**design, "roles": [{**x, "accounts": sorted({*x["accounts"], *ready})} if x["key"] == key else x
                                        for x in design["roles"]]})
    elif code == "dependency_excluded":
        for address in conflict["addresses"][1:]:
            row = design["overrides"].get(address, {})
            yield "Вернуть нужный ресурс в проект", {
                **design, "overrides": {**design["overrides"], address: {**row, "skip": False}}}


def _codes(plan: dict) -> set:
    return {(c["address"], x["code"]) for c in plan["changes"] for x in c["conflicts"]} | {
        ("project", v["code"]) for v in plan["violations"]}


def advise(design: dict, facts: dict) -> dict:
    """Проблемы, сгруппированные по причине, и проверенные варианты решения."""
    plan = compiler.compile_plan(design, facts)
    resources = {r.address: r for r in model.expand(design)}
    before = _codes(plan)
    groups: dict[tuple, dict] = {}
    for change in plan["changes"]:
        r = resources.get(change["address"])
        for conflict in change["conflicts"]:
            # Один шаблон ломает сразу сотню ресурсов: это одна причина, а не сто.
            setting = {"name": "name", "username": "username", "bot": "username", "timezone": "timezone",
                       "account": "account", "role": "role"}.get(conflict["code"].split("_")[0], "")
            origin = r.origin.get(setting, "") if r and setting else change["address"]
            group = groups.setdefault((conflict["code"], origin), {
                "code": conflict["code"], "text": conflict["text"], "origin": origin,
                "addresses": [], "conflict": conflict, "resource": r})
            group["addresses"].append(change["address"])
    for violation in plan["violations"]:
        groups[(violation["code"], "project")] = {
            "code": violation["code"], "text": violation["text"], "origin": "project", "addresses": [],
            "conflict": violation, "resource": None}

    tries, findings = 0, []
    for group in sorted(groups.values(), key=lambda g: -len(g["addresses"])):
        fixes = []
        for title, candidate in _candidates(design, facts, plan, group["conflict"], group["resource"]):
            if tries >= _MAX_TRIES:
                break
            tries += 1
            try:
                candidate = model.normalize(candidate)
            except model.DesignError:
                continue
            after_plan = compiler.compile_plan(candidate, facts)
            after = _codes(after_plan)
            if len(after) >= len(before) or after - before:
                continue  # не помогло или сломало другое — такой совет не показываем
            fixes.append({"title": title, "weakens": candidate["laws"] != design["laws"], "before": len(before), "after": len(after),
                          "ready_before": plan["counts"]["ready"], "ready_after": after_plan["counts"]["ready"],
                          "touched": len(model.diff(design, candidate)["changed"]), "design": candidate})
        # Ослабить собственное правило — последний вариант, а не первый: оно
        # «решает» задачу тем, что перестаёт её ставить.
        fixes.sort(key=lambda f: (f["weakens"], f["after"], f["touched"]))
        findings.append({"code": group["code"], "text": group["text"], "origin": group["origin"],
                         "addresses": group["addresses"][:50], "count": max(1, len(group["addresses"])),
                         "fixes": fixes[:3]})

    state = twin.build(design, facts)
    gaps = []
    if state["counts"]["unknown"]:
        gaps.append(f"Неизвестен исход у {state['counts']['unknown']} ресурсов: о них нельзя сказать, есть ли они в Telegram.")
    if state["counts"]["exists"]:
        gaps.append(f"Нет свежей проверки у {state['counts']['exists']} ресурсов.")
    down = [compiler.account_label(facts, a) + ": " + facts["accounts"][str(a)]["reason"]
            for role in design["roles"] for a in role["accounts"]
            if str(a) in facts["accounts"] and not facts["accounts"][str(a)]["usable"]]
    if down:
        gaps.append("Не готовы к работе: " + "; ".join(down[:5]) + ("…" if len(down) > 5 else ""))
    better = resilience.rebalance(design, facts, plan)
    return {"findings": findings, "gaps": gaps, "checked": tries, "problems": len(before),
            "rebalance": better, "blast": resilience.blast(design, facts, plan)}


# ── Вопрос своими словами ───────────────────────────────────────────────────

def brief(design: dict, facts: dict, journal: list[dict]) -> dict:
    """Факты для потенциальной локальной обработки. Названия, причины и журнал
    могут содержать чувствительный текст; этот объект нельзя отправлять внешней модели."""
    plan, state = compiler.compile_plan(design, facts), twin.build(design, facts)
    nodes = [n for n in state["nodes"] if n["level"] == "resource"]
    nodes.sort(key=lambda n: n["evidence"]["state"] in ("planned", "confirmed"))
    return {
        "counts": state["counts"], "plan": plan["counts"], "laws": design["laws"],
        "violations": [v["text"] for v in plan["violations"]],
        "resources": [{"address": n["address"], "title": n["title"], "state": n["evidence"]["state"],
                       "reason": n["evidence"]["reason"][:200]} for n in nodes[:60]],
        "resources_total": len(nodes),
        "conflicts": [{"address": c["address"], "text": x["text"]}
                      for c in plan["changes"] for x in c["conflicts"]][:40],
        "journal": [{"at": e["at"], "stage": e["stage"], "address": e["address"], "text": e["text"][:200]}
                    for e in journal[:30]],
    }


def parse_answer(text: str, known: set[str]) -> dict:
    match = re.search(r"\{.*\}", text or "", re.S)
    try:
        data = json.loads(match.group(0)) if match else {}
    except ValueError:
        data = {}
    answer = data.get("answer") if isinstance(data, dict) else None
    if not isinstance(answer, str) or not answer.strip():
        answer, data = (text or "").strip(), {}
    refs = data.get("refs") if isinstance(data.get("refs"), list) else []
    return {"answer": answer.strip()[:3000],
            "refs": [r for r in dict.fromkeys(map(str, refs)) if r in known][:10],
            "dropped_refs": sum(str(r) not in known for r in refs)}


async def ask(owner_id: int, question: str, design: dict, facts: dict, journal: list[dict]) -> dict:
    """Ответ по фактам проекта, посчитанный на своём сервере.

    Вопрос и данные проекта не уходят внешним моделям: провайдеров здесь нет
    вовсе. По ключевым словам выбирается, какие факты показать; вопрос не по
    ним честно получает общую картину и перечень того, о чём можно спросить.
    """
    return answer(question, brief(design, facts, journal), advise(design, facts))


def _says(question: str, *stems: str) -> bool:
    return any(re.search(rf"(?<![а-яa-z]){s}", question) for s in stems)


def answer(question: str, b: dict, advice: dict) -> dict:
    """Вопрос словами → факты проекта. ЧИСТАЯ."""
    q = question.lower().replace("ё", "е")
    plan, counts, lines, refs = b["plan"], b["counts"], [], []

    words = {w[:5] for w in re.findall(r"[a-zа-я0-9]{4,}", q)}
    named = [r for r in b["resources"]
             if (t := {w[:5] for w in re.findall(r"[a-zа-я0-9]{4,}", r["title"].lower().replace("ё", "е"))}) and t <= words]
    for r in named[:5]:
        lines.append(f"{r['title']}: {r['reason'] or 'замечаний нет'}.")
        refs.append(r["address"])
    if _says(q, "проблем", "ошиб", "почему", "меша", "конфликт", "не так", "исправ", "наруш"):
        for f in advice["findings"][:5]:
            fix = f" Что поможет: {f['fixes'][0]['title'].lower()}." if f["fixes"] else ""
            lines.append(f"{f['text']} (ресурсов: {f['count']}).{fix}")
            refs += f["addresses"][:2]
        if not advice["findings"]:
            lines.append("Противоречий в проекте проверка не нашла.")
    if _says(q, "аккаунт", "кто созда", "исполнит"):
        lines += advice["gaps"] or ["Все назначенные аккаунты готовы к работе."]
    if _says(q, "журнал", "истори", "последн", "что было", "происходил") and b["journal"]:
        lines += [f"{str(e['at'])[:10]}: {e['text']}" for e in b["journal"][:5]]
    if _says(q, "сколько", "готов", "можно запус", "запустит", "статус", "состоян", "ждет", "ждут"):
        lines.append(f"Готовы к созданию: {plan['ready']}, ждут другие ресурсы: {plan['waits']}, "
                     f"заблокированы: {plan['blocked']}, нужно ваше решение: {plan['manual']}. "
                     f"Уже подтверждены в Telegram: {counts['confirmed']} из {b['resources_total']}.")
    if not lines:
        lines = [f"В проекте ресурсов: {b['resources_total']}, готовы к созданию: {plan['ready']}, "
                 f"заблокированы: {plan['blocked']}.",
                 "Я отвечаю по данным проекта. Спросите, что готово, какие есть проблемы, "
                 "готовы ли аккаунты, что было в журнале, или назовите ресурс."]
    return {"ok": True, "answer": "\n".join(dict.fromkeys(lines))[:3000],
            "refs": list(dict.fromkeys(refs))[:10], "dropped_refs": 0}

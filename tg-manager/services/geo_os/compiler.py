"""Сборка плана: разница между проектом и цифровой моделью.

План воспроизводим: отпечаток считается от проекта и содержания изменений, без
времени сборки. Подтверждение хранит отпечаток, поэтому любое изменение проекта
ИЛИ фактов (аккаунт ушёл в карантин, адрес заняли) его аннулирует само.

Готовность изменения:
    ready    можно выполнить, если владелец подтвердит
    waits    ждёт другой ресурс или идущую операцию
    blocked  есть конфликт — выполнять нельзя
    manual   продукт сам этого не делает: нужна проверка или действие владельца
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services.geo_os import model, twin

READINESS = ("ready", "waits", "blocked", "manual")
_PRESENT = ("exists", "confirmed")
_IN_FLIGHT = ("queued", "running")
# Что продукт меняет сам у каналов и групп. Права и боты остаются за владельцем.
EDITABLE = ("name", "about", "username")
_CARD = {"name": "title", "about": "about", "username": "username"}
TITLE_LIMIT = {"channel": 128, "group": 128, "bot": 64}


def _conflict(code: str, text: str, addresses: list[str], **extra) -> dict:
    return {"code": code, "text": text, "addresses": addresses, **extra}


@lru_cache(maxsize=512)
def _zone_exists(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def account_label(facts: dict, account: int | None) -> str:
    row = facts["accounts"].get(str(account))
    return row["label"] if row else f"№{account}"


class _Assigner:
    """Кто создаёт ресурс: роль → живые → своя страна → наименее загруженный."""

    def __init__(self, design: dict, facts: dict, load: Counter) -> None:
        self.roles = {r["key"]: r["accounts"] for r in design["roles"]}
        self.accounts = facts["accounts"]
        self.load = load

    def pick(self, resource: model.Resource) -> tuple[int | None, dict | None]:
        pinned = resource.settings.get("account")
        if pinned:
            row = self.accounts.get(str(pinned))
            if not row or not row["usable"]:
                why = row["reason"] if row else "его нет среди ваших аккаунтов"
                return None, _conflict("account_unavailable",
                                       f"Закреплённый аккаунт недоступен: {why}", [resource.address])
            self.load[pinned] += 1
            return pinned, None
        role = resource.settings.get("role") or ""
        if not role and len(self.roles) == 1:
            role = next(iter(self.roles))
        if not role:
            return None, _conflict("role_missing", "Не выбрано, какие аккаунты создают ресурс", [resource.address])
        usable = [a for a in self.roles.get(role, []) if self.accounts.get(str(a), {}).get("usable")]
        if not usable:
            return None, _conflict("role_empty", f"В роли «{role}» нет готовых к работе аккаунтов",
                                   [resource.address], role=role)
        code = resource.place["country_code"].upper()
        local = [a for a in usable if code and self.accounts[str(a)]["country"] == code]
        chosen = min(local or usable, key=lambda a: (self.load[a], a))
        self.load[chosen] += 1
        return chosen, None


def _content_conflicts(r: model.Resource, taken: dict) -> list[dict]:
    out = []
    if not r.name:
        out.append(_conflict("name_empty", "Название пустое", [r.address]))
    elif len(r.name) > TITLE_LIMIT[r.kind]:
        out.append(_conflict("name_long", f"Название длиннее {TITLE_LIMIT[r.kind]} знаков", [r.address]))
    if r.username_wanted and not r.username:
        out.append(_conflict("username_invalid", "Из шаблона не получается допустимый адрес @", [r.address]))
    if r.kind == "bot" and not r.username_wanted:
        out.append(_conflict("bot_username", "Боту обязательно нужен адрес @", [r.address]))
    where = taken.get(r.username.lower()) if r.username else None
    if where and where["address"] != r.address:
        out.append(_conflict("username_taken", f"Адрес @{r.username} уже занят у вас: {where['title']}", [r.address]))
    zone = r.settings.get("timezone")
    if zone and not _zone_exists(zone):
        out.append(_conflict("timezone_unknown", f"Часовой пояс «{zone}» не существует", [r.address]))
    return out


def _duplicates(resources: list[model.Resource]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for code, field, text in (("username_duplicate", "username", "Адрес @{} повторяется в проекте"),
                              ("name_duplicate", "name", "Название «{}» повторяется в проекте")):
        groups: dict[str, list[str]] = {}
        for r in resources:
            value = getattr(r, field)
            if value:
                groups.setdefault(value.casefold(), []).append(r.address)
        for value, addresses in groups.items():
            if len(addresses) > 1:
                for address in addresses:
                    out.setdefault(address, []).append(_conflict(code, text.format(value), addresses))
    return out


def _law_violations(design: dict, facts: dict, load: Counter) -> list[dict]:
    laws, total, out = design["laws"], sum(load.values()), []
    worst = max(load.items(), key=lambda kv: (kv[1], -kv[0]), default=None)
    if worst and laws.get("max_per_account") and worst[1] > laws["max_per_account"]:
        out.append(_conflict("law_max_per_account",
                             f"Правило: не больше {laws['max_per_account']} ресурсов на аккаунт. "
                             f"На «{account_label(facts, worst[0])}» приходится {worst[1]}", [],
                             account=worst[0], need=worst[1]))
    if worst and laws.get("max_share"):
        share = 100 * worst[1] / total
        if share > laws["max_share"]:
            out.append(_conflict("law_max_share",
                                 f"Правило: не больше {laws['max_share']}% сети на одном аккаунте. "
                                 f"На «{account_label(facts, worst[0])}» — {share:.0f}%", [],
                                 account=worst[0], need=min(100, int(share) + (share % 1 > 0))))
    if total and laws.get("min_accounts") and len(load) < laws["min_accounts"]:
        out.append(_conflict("law_min_accounts",
                             f"Правило: сеть держат не меньше {laws['min_accounts']} аккаунтов. "
                             f"Сейчас {len(load)}", [], need=len(load)))
    return out


def _consequence(r: model.Resource) -> str:
    """Что именно произойдёт. Аватар и первый пост исполнитель делает всегда."""
    extra = "" if r.kind == "bot" else (
        " Сразу поставится аватар и выйдет " + ("ваш первый пост." if r.first_post else "первый пост с названием."))
    return f"Появится новый объект.{extra} Отмена плана его не удалит: только вручную в Telegram."


def _edit(r: model.Resource, obj: dict, drift: list[dict], facts: dict, duplicates: list[dict]) -> dict:
    """Правка существующего объекта: что изменится, кем и чем это грозит."""
    fields = [f for f in drift if f["field"] in EDITABLE] if r.kind != "bot" else []
    own = {f["field"] for f in fields}
    out = {"action": "update", "fields": drift, "reason": "Объект отличается от проекта", "reversible": "username" not in own,
           "rights": "Право менять данные объекта"}
    if not fields:
        return {**out, "readiness": "manual", "reversible": True,
                "consequence": "Продукт этого не меняет: права и данные ботов правятся в Telegram.",
                "status": "Измените в Telegram или обновите проект под факт"}
    account = facts["accounts"].get(str(obj["acc_id"])) if obj["acc_id"] else None
    # Мешает только то, что относится к меняемым полям: повтор названия не
    # запрещает поправить описание.
    conflicts = [c for c in _content_conflicts(r, facts["taken"]) + duplicates if c["code"].split("_")[0] in own]
    if not account or not account["usable"]:
        why = account["reason"] if account else "не найден"
        conflicts.append(_conflict("editor_unavailable", f"Аккаунт, который ведёт объект, недоступен: {why}", [r.address]))
    elif obj["right"] == "none":
        conflicts.append(_conflict("editor_rights", "У аккаунта нет прав администратора в этом объекте", [r.address]))
    busy = facts.get("syncing", {}).get(r.address)
    old = next((f["have"] for f in fields if f["field"] == "username"), "")
    return {
        **out, "account": obj["acc_id"], "conflicts": conflicts,
        "readiness": "blocked" if conflicts else "waits" if busy else "ready",
        "consequence": "Подписчики сразу увидят новое оформление; прежние значения сохранятся в журнале."
                       + (f" Старая ссылка @{old} перестанет работать, и её сможет занять кто угодно." if old else ""),
        "status": "Есть конфликт" if conflicts else f"Меняется операцией №{busy}" if busy
        else "; ".join(f"{f['label']}: «{f['have'] or 'пусто'}» → «{f['want'] or 'пусто'}»" for f in fields)[:300],
        "edit": {"have": {_CARD[f["field"]]: f["have"] for f in fields}, "want": {_CARD[f["field"]]: f["want"] for f in fields}},
    }


def compile_plan(design: dict, facts: dict) -> dict:
    resources = model.expand(design)
    by_address = {r.address: r for r in resources}
    days, bindings = model.fresh_days(design), facts["bindings"]
    evidence = {r.address: twin.observe(bindings.get(r.address), facts["observed_at"], days) for r in resources}
    duplicates = _duplicates(resources)

    load: Counter = Counter()
    for address in by_address:
        binding = bindings.get(address) or {}
        obj, target = binding.get("object"), binding.get("target")
        if obj and evidence[address]["state"] in _PRESENT and obj["acc_id"]:
            load[obj["acc_id"]] += 1
        elif evidence[address]["stage"] in _IN_FLIGHT and target and target["account_id"]:
            load[target["account_id"]] += 1
    assigner = _Assigner(design, facts, load)

    changes, kept, edits = [], 0, 0
    ready: set[str] = set()
    for r in resources:
        ev, binding = evidence[r.address], bindings.get(r.address)
        base = {"address": r.address, "title": r.name or r.title, "kind": r.kind, "component": r.component,
                "city": r.place["city_native"] or r.place["city"], "country": model.country_of(r.place),
                "language": r.settings.get("language") or "", "depends_on": list(r.needs), "conflicts": [],
                "account": None, "evidence_state": ev["state"]}
        if ev["state"] in _PRESENT:
            drift = twin.mismatches(r, binding)
            if not drift:
                kept += 1
                continue
            changes.append({**base, **_edit(r, binding["object"], drift, facts, duplicates.get(r.address, []))})
            if changes[-1]["readiness"] == "ready":
                edits += 1
            continue
        if ev["state"] == "unknown" or ev["stage"] in ("lost", "blocked"):
            changes.append({**base, "action": "verify", "readiness": "manual", "reason": ev["reason"],
                            "rights": "Доступ аккаунта-создателя",
                            "consequence": "Пока исход неизвестен, повторное создание закрыто: "
                                           "оно могло бы сделать второй такой же объект.",
                            "reversible": True,
                            "status": "Проверьте объект. Если его нет — снимите привязку, и он вернётся в план"})
            continue
        if ev["stage"] in _IN_FLIGHT:
            changes.append({**base, "action": "create", "readiness": "waits", "reason": ev["reason"],
                            "rights": "", "consequence": "", "reversible": False, "payload": {},
                            "status": "Уже выполняется другим запуском"})
            continue

        conflicts = _content_conflicts(r, facts["taken"]) + duplicates.get(r.address, [])
        account, problem = assigner.pick(r)
        if problem:
            conflicts.append(problem)
        pending = [a for a in r.needs if a in by_address and evidence[a]["state"] not in _PRESENT]
        absent = [a for a in r.needs if a not in by_address]
        if absent:
            conflicts.append(_conflict("dependency_excluded",
                                       "Нужный ресурс исключён из проекта", [r.address, *absent]))
        readiness = "blocked" if conflicts else "waits" if pending else "ready"
        if readiness == "ready":
            ready.add(r.address)
        place = r.place
        changes.append({
            **base, "action": "create", "readiness": readiness, "account": account, "conflicts": conflicts,
            "reason": ("Прошлая попытка не удалась: " + ev["reason"]) if ev["state"] == "missing"
            else "Есть в проекте, в Telegram ещё нет",
            "rights": "Аккаунт станет создателем", "reversible": False,
            "consequence": _consequence(r),
            "status": {"ready": "Готово к подтверждению", "blocked": "Есть конфликт",
                       "waits": "Ждёт: " + ", ".join(by_address[a].name or a for a in pending[:3])}[readiness],
            "payload": {
                "country": place["country"], "country_code": place["country_code"], "region": place["region"],
                "city": place["city_native"] or place["city"], "city_slug": place["city_slug"],
                "language": r.settings.get("language") or "", "timezone": r.settings.get("timezone") or "",
                "planned_name": r.name, "planned_username": r.username, "planned_about": r.about,
                "first_post": r.first_post, "avatar_seed": int(model.digest(r.address)[:7], 16),
            },
        })
    # Правила считаются и для остановленных ресурсов: иначе нарушение всплыло бы
    # только после того, как владелец разберёт остальные конфликты.
    violations = _law_violations(design, facts, load)
    counts = Counter(c["readiness"] for c in changes)
    body = {"design": model.digest(design), "changes": changes, "violations": violations}
    return {
        **body, "digest": model.digest(body), "kept": kept, "total": len(resources),
        "counts": {k: counts.get(k, 0) for k in READINESS},
        "load": {str(a): n for a, n in sorted(load.items())},
        "problems": sum(len(c["conflicts"]) for c in changes) + len(violations),
        # Правила сети ограничивают новые ресурсы; переименовать созданный они не мешают.
        "creates": len(ready), "edits": edits, "can_approve": bool(ready) and not violations,
    }


def ready_changes(plan: dict, addresses: list[str] | None = None, action: str | None = None) -> list[dict]:
    wanted = None if addresses is None else set(addresses)
    return [c for c in plan["changes"] if c["readiness"] == "ready" and (action is None or c["action"] == action)
            and (wanted is None or c["address"] in wanted)]

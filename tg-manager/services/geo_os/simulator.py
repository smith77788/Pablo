"""Проверка сценариев на копии модели: ни базы, ни сети, ни Telegram.

Симулятор НЕ изображает результат: он гоняет настоящие `compile_plan` и
`observe` над копией снимка, а выдуман только исполнитель — вместо Telegram он
меняет привязки в копии. Поэтому найденная здесь ошибка — ошибка тех же правил,
по которым собирается настоящий план. Чего симулятор не знает: лимитов и
решений самого Telegram; это написано в ответе.
"""
from __future__ import annotations

import copy
from collections import Counter

from services.geo_os import compiler, twin

SCENARIOS = {
    "clean": "Всё идёт по плану",
    "failure": "Сбой посреди запуска и восстановление",
    "account_loss": "Пропал главный аккаунт",
    "incomplete": "Часть данных о сети потеряна",
    "concurrent": "Проект изменили после подтверждения",
    "conflict": "Две настройки спорят за один адрес",
    "edit": "Сеть уже создана, и шаблон изменили",
}
LIMITS = ("Проверяются правила плана и восстановления. Лимиты и решения самого "
          "Telegram симулятор не предсказывает.")
_MAX_ROUNDS = 12


class World:
    """Копия снимка фактов и выдуманный исполнитель поверх неё."""

    def __init__(self, design: dict, facts: dict) -> None:
        self.design, self.facts = copy.deepcopy(design), copy.deepcopy(facts)
        self.created: Counter = Counter()    # сколько раз объект реально появился
        self.edited = 0
        self.steps: list[dict] = []
        self._next = 0

    def note(self, text: str, ok: bool = True) -> None:
        self.steps.append({"text": text, "ok": ok})

    def plan(self) -> dict:
        return compiler.compile_plan(self.design, self.facts)

    def _bind(self, change: dict, status: str, *, created: bool = False, error: str | None = None) -> None:
        self._next += 1
        address, payload = change["address"], change["payload"]
        obj = None
        if created:
            self.created[address] += 1
            obj = {"id": -self._next, "object_id": str(-self._next), "title": payload["planned_name"],
                   "username": payload["planned_username"], "about": None, "acc_id": change["account"],
                   "right": "creator", "blocked": False, "blocked_at": None, "block_reason": None,
                   "deleted": False, "doubt": None, "seen_at": self.facts["observed_at"]}
        self.facts["bindings"][address] = {
            "source": "launch", "object": obj, "removed": None,
            "op": {"id": -1, "status": "done", "finished_at": self.facts["observed_at"], "in_flight": False},
            "target": {"id": -self._next, "status": status, "error": error, "cancelled": False,
                       "result_id": obj["object_id"] if obj else None,
                       "planned_username": payload["planned_username"], "account_id": change["account"]},
        }

    def execute(self, changes: list[dict], *, fail_at: int | None = None) -> str:
        """Выполнить изменения. На шаге fail_at Telegram объект создаёт, но ответ теряется."""
        for i, change in enumerate(changes):
            if change["action"] == "update":
                self.facts["bindings"][change["address"]]["object"].update(change["edit"]["want"])
                self.edited += 1
                continue
            if fail_at is not None and i == fail_at:
                self.created[change["address"]] += 1
                self._bind(change, "running")
                for rest in changes[i + 1:]:
                    self._bind(rest, "pending")
                return "interrupted"
            self._bind(change, "done", created=True)
        return "done"

    def converge(self) -> int:
        """Собирать и выполнять план, пока он не иссякнет. → число кругов."""
        for rounds in range(_MAX_ROUNDS):
            todo = compiler.ready_changes(self.plan())
            if not todo:
                return rounds
            self.execute(todo)
        return _MAX_ROUNDS


def _check(title: str, ok: bool, detail: str) -> dict:
    return {"title": title, "ok": bool(ok), "detail": detail}


def _no_doubles(world: World) -> dict:
    doubles = [a for a, n in world.created.items() if n > 1]
    return _check("Ни один ресурс не создан дважды", not doubles,
                  f"Дважды: {len(doubles)}" if doubles else f"Созданий: {sum(world.created.values())}")


def _clean(world: World, plan: dict) -> list[dict]:
    world.note(f"К выполнению готово: {plan['counts']['ready']}, с конфликтом: {plan['counts']['blocked']}")
    rounds = world.converge()
    left = world.plan()
    world.note(f"Запусков понадобилось: {rounds}. Осталось изменений: {len(left['changes'])}",
               not left["changes"])
    return [_check("Правила сети соблюдены", not plan["violations"],
                   "; ".join(v["text"] for v in plan["violations"]) or "Нарушений нет"),
            _check("Сеть собирается полностью", not left["changes"],
                   "Факт совпал с проектом" if not left["changes"]
                   else f"Не дойдут: {len(left['changes'])}. Причины — на вкладке «План»")]


def _failure(world: World, plan: dict) -> list[dict]:
    todo = compiler.ready_changes(plan, action="create")
    middle = len(todo) // 2
    lost = todo[middle]["address"]
    world.execute(todo, fail_at=middle)
    world.note(f"Создано {middle}, на следующем ответ Telegram потерян, ещё {len(todo) - middle - 1} не начаты", False)
    after = world.plan()
    row = next(c for c in after["changes"] if c["address"] == lost)
    held = row["readiness"] == "manual"
    world.note("Повторный план: потерянный ресурс отправлен на проверку, а не на создание"
               if held else "Повторный план создаёт потерянный ресурс ещё раз", held)
    world.converge()
    world.note(f"После восстановления осталось проверить вручную: {world.plan()['counts']['manual']}")
    states, final = twin.build(world.design, world.facts)["counts"], world.plan()
    manual = {c["address"] for c in final["changes"] if c["readiness"] == "manual"}
    stuck = [c for c in final["changes"] if c["readiness"] == "ready"
             or c["readiness"] == "waits" and not manual & set(c["depends_on"])]
    return [_check("Неизвестный исход не повторяется вслепую", held, todo[middle]["title"]),
            _check("Всё, что не зависит от потерянного, доделано", not stuck,
                   f"Подтверждено {states['confirmed']}, не начато {states['planned']}, "
                   f"неизвестно {states['unknown']}")]


def _account_loss(world: World, plan: dict) -> list[dict]:
    if not plan["load"]:
        return [_check("Есть кого терять", False, "Ни один ресурс не закреплён за аккаунтом")]
    victim, held = max(plan["load"].items(), key=lambda kv: (kv[1], kv[0]))
    label, total = compiler.account_label(world.facts, int(victim)), sum(plan["load"].values())
    world.facts["accounts"].setdefault(victim, {"label": label, "country": "", "proxy": None})
    world.facts["accounts"][victim].update(usable=False, reason="отключён в сценарии")
    after = world.plan()
    world.note(f"Отключён «{label}»: на нём {held} из {total} ресурсов", False)
    moved = after["counts"]["ready"] + after["counts"]["waits"]
    stuck = max(0, after["counts"]["blocked"] - plan["counts"]["blocked"])
    world.note(f"Ещё не созданные ресурсы: перейдут другим аккаунтам или ждут — {moved}, остались без исполнителя — {stuck}",
               not stuck)
    share = round(100 * held / total)
    return [_check("Новые ресурсы есть кому создать", not stuck, f"Без исполнителя: {stuck}"),
            _check("На одном аккаунте не больше половины сети", share <= 50, f"Доля потери: {share}%"),
            _check("Старое подтверждение не сработает", after["digest"] != plan["digest"],
                   "Состав исполнителей изменился, план нужно подтвердить заново")]


def _incomplete(world: World, plan: dict) -> list[dict]:
    world.converge()
    bindings = world.facts["bindings"]
    hidden = sorted(a for a, b in bindings.items() if b.get("object"))[::3]
    for address in hidden:
        bindings[address]["object"] = None
    world.note(f"Из каталога пропали сведения о {len(hidden)} ресурсах", False)
    counts = twin.build(world.design, world.facts)["counts"]
    again = {c["address"] for c in compiler.ready_changes(world.plan(), action="create")} & set(hidden)
    world.note(f"Модель показывает неизвестных: {counts['unknown']}")
    return [_check("Пропавшие данные показаны как неизвестные", counts["unknown"] >= len(hidden),
                   f"{counts['unknown']} из {len(hidden)}"),
            _check("План не создаёт их заново", not again, f"Попыток повторного создания: {len(again)}")]


def _concurrent(world: World, plan: dict) -> list[dict]:
    todo = compiler.ready_changes(plan, action="create")
    address = todo[-1]["address"]
    row = world.design["overrides"].get(address, {})
    world.design["overrides"][address] = {
        **row, "settings": {**row.get("settings", {}), "name": todo[-1]["title"] + " (правка)"}}
    after = world.plan()
    world.note(f"Подтверждён план из {len(todo)} изменений; затем в другой вкладке переименован «{todo[-1]['title']}»")
    voided = after["digest"] != plan["digest"]
    world.note("Отпечаток плана изменился: запуск по старому подтверждению отклонён" if voided
               else "Старое подтверждение осталось в силе", voided)
    return [_check("Правка аннулирует подтверждение", voided, "Нужно подтвердить новый план")]


def _conflict(world: World, plan: dict) -> list[dict]:
    todo = compiler.ready_changes(plan, action="create")
    if len(todo) < 2:
        return [_check("Есть что столкнуть", False, "Нужно хотя бы два готовых изменения")]
    pair = [todo[0]["address"], todo[1]["address"]]
    for address in pair:
        row = world.design["overrides"].get(address, {})
        world.design["overrides"][address] = {
            **row, "settings": {**row.get("settings", {}), "username": "geo_conflict_check"}}
    after = world.plan()
    rows = [c for c in after["changes"] if c["address"] in pair]
    caught = all(any(x["code"] == "username_duplicate" for x in c["conflicts"]) for c in rows)
    world.note("Двум ресурсам задан один и тот же адрес @geo_conflict_check")
    world.note("Оба остановлены до запуска" if caught else "Конфликт прошёл незамеченным", caught)
    others = after["counts"]["ready"] >= plan["counts"]["ready"] - 2
    return [_check("Конфликт пойман до Telegram", caught, "Одинаковый адрес у двух ресурсов"),
            _check("Остальные ресурсы не пострадали", others, f"Готовы: {after['counts']['ready']}")]


def _edit(world: World, plan: dict) -> list[dict]:
    world.converge()
    made = sum(world.created.values())
    part = next((c for c in world.design["components"] if c["kind"] != "bot"), None)
    built = {a for a, b in world.facts["bindings"].items() if b.get("object")}
    if part is None or not any(a.endswith("/" + part["key"]) for a in built):
        return [_check("Есть что менять", False, "В сети нет созданных каналов или групп")]
    part["settings"]["about"] = "Проверка правки: {{CITY_NAME}}"
    # В копии описание известно: у настоящих объектов его приносит проверка.
    for a in built:
        world.facts["bindings"][a]["object"]["about"] = world.facts["bindings"][a]["object"]["about"] or ""
    todo = compiler.ready_changes(world.plan(), action="update")
    world.note(f"В шаблоне «{part['title']}» сменили описание: к правке готово {len(todo)}", bool(todo))
    world.execute(todo)
    left = [c for c in world.plan()["changes"] if c["action"] == "update" and c["readiness"] == "ready"]
    world.note(f"После правки осталось расхождений: {len(left)}", not left)
    return [_check("Правка меняет готовое, а не создаёт новое", sum(world.created.values()) == made and bool(todo),
                   f"Изменено: {world.edited}, новых объектов: {sum(world.created.values()) - made}"),
            _check("Факт снова совпал с проектом", not left, f"Расхождений: {len(left)}")]


_RUN = {"clean": _clean, "failure": _failure, "account_loss": _account_loss,
        "incomplete": _incomplete, "concurrent": _concurrent, "conflict": _conflict, "edit": _edit}


def run(design: dict, facts: dict, scenario: str) -> dict:
    world = World(design, facts)
    plan = world.plan()
    if not compiler.ready_changes(plan, action="create") and scenario in ("failure", "concurrent", "conflict"):
        checks = [_check("Есть что проверять", False, "В плане нет готовых изменений")]
    else:
        checks = _RUN[scenario](world, plan)
        checks.append(_no_doubles(world))
    return {"scenario": scenario, "title": SCENARIOS[scenario], "steps": world.steps, "checks": checks,
            "ok": all(c["ok"] for c in checks), "limits": LIMITS}


def run_all(design: dict, facts: dict) -> list[dict]:
    return [run(design, facts, name) for name in SCENARIOS]

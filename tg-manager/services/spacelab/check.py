"""Проверка договоров компонентов ДО применения. Чистые функции.

Находка объясняет последствие для людей и несёт готовые правки. Уровни:
error — применять нельзя; warn — работать будет, но хуже задуманного.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from services import community_templates as ct
from services.spacelab import facts as fc
from services.spacelab import model as md
from services.spacelab import registry as rg


def _set(nid: str, field: str, value: Any) -> dict[str, Any]:
    return {"op": "set", "id": nid, "field": field, "value": value}


def live_sections(space: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [(i, n) for i, n in md.children(space, "section") if n["enabled"]]


def providers(space: dict[str, Any], cap: str) -> list[str]:
    """Кто даёт возможность. Правила и навигация — ещё и отдельные компоненты."""
    out = [i for i, n in live_sections(space) if cap in rg.FUNCS[n["func"]].gives]
    n = space["nodes"]
    if cap == "rules" and n["rules"]["text"]:
        out.insert(0, "rules")
    if cap == "orient" and n["nav"]["enabled"]:
        out.insert(0, "nav")
    return out


def edges(space: dict[str, Any]) -> list[dict[str, str]]:
    """Смысловой граф: связи вычисляются из договоров, руками их не ведут."""
    out: list[dict[str, str]] = []
    if space["kind"] != "community":
        return [{"from": i, "to": n["parent"], "rel": "лежит в"} for i, n in space["nodes"].items() if n["parent"]]
    for i, n in md.children(space, "persona"):
        for cap in rg.PERSONAS[n["role"]].goals:
            out += [{"from": i, "to": x, "rel": rg.CAPS[cap]} for x in providers(space, cap)]
    for i, n in live_sections(space):
        for cap in rg.FUNCS[n["func"]].needs:
            out += [{"from": i, "to": x, "rel": "нужно: " + rg.CAPS[cap]} for x in providers(space, cap) if x != i]
        if n["listing"]:
            out.append({"from": i, "to": "commands", "rel": "заявки подают командой"})
    out += [{"from": i, "to": n["parent"], "rel": "лежит в"} for i, n in md.children(space, "post")]
    return out


def section_node(func: str, key: str, pos: float, src: str, text: str) -> dict[str, Any]:
    f = rg.FUNCS[func]
    return md.make_node("section", key=key, pos=pos, why={"src": src, "text": text}, title=f.title, emoji=f.emoji,
                        func=func, purpose=f.purpose, rules=list(f.rules), closed=f.closed, general=f.general,
                        listing=f.listing)


def add_section_op(space: dict[str, Any], func: str, src: str, text: str) -> dict[str, Any]:
    used = {n["key"] for n in space["nodes"].values() if n["type"] == "section"}
    base = "hq" if func == "rules" else func
    key, i = base, 2
    while key in used or f"s:{key}" in space["nodes"]:
        key, i = f"{base}_{i}", i + 1
    return {"op": "add", "id": f"s:{key}",
            "node": section_node(func, key, md.next_pos(space, "section"), src, text)}


def giver(cap: str) -> str | None:
    return next((k for k, f in rg.FUNCS.items() if cap in f.gives and k != "topic"), None)


def run(space: dict[str, Any], facts: dict[str, dict[str, Any]] | None = None,
        today: date | None = None, known_refs: set[str] | None = None) -> list[dict[str, Any]]:
    if space["kind"] == "workbench":
        return _workbench(space, known_refs)
    out: list[dict[str, Any]] = []

    def add(code: str, level: str, title: str, why: str, nodes: list[str], *fixes: tuple[str, list[dict[str, Any]]]):
        out.append({"code": code, "level": level, "title": title, "why": why, "nodes": nodes,
                    "key": code + ":" + ",".join(sorted(nodes)),
                    "fixes": [{"label": a, "ops": b} for a, b in fixes]})

    n, secs = space["nodes"], live_sections(space)
    guard, access = n["guard"], n["access"]
    name = lambda i: md.node_title(space, i)  # noqa: E731
    if not secs:
        add("no_sections", "error", "Нет ни одного включённого раздела", "Участнику некуда писать и нечего читать.", [],
            ("Добавить общий чат", [add_section_op(space, "chat", "derived", "без разделов сообщество пустое")]))
    if len(md.children(space, "section")) > ct.MAX_SECTIONS:
        add("too_many", "error", f"Разделов больше {ct.MAX_SECTIONS}", "Конструктор сообществ столько не принимает.", [])
    gens = [i for i, s in secs if s["general"]]
    if len(gens) > 1:
        add("two_generals", "error", "Два общих чата: " + ", ".join(map(name, gens)),
            "В Telegram общий раздел один, второй не создастся.", gens,
            *[(f"Оставить общим «{name(g)}»", [_set(x, "general", False) for x in gens if x != g]) for g in gens[:3]])
    if secs and not gens:
        # Telegram всегда держит «General»: без него в проекте он останется безымянным.
        first = next((i for i, s in secs if not s["closed"]), None)
        fixes = [("Добавить общий чат", [add_section_op(space, "chat", "derived", "общий раздел в Telegram есть всегда")])]
        if first:
            fixes.append((f"Сделать общим «{name(first)}»", [_set(first, "general", True)]))
        add("no_general", "warn", "Нет общего чата", "Telegram всё равно покажет раздел General, но без правил и названия.",
            [], *fixes)
    if secs and (not access["can_send_messages"] or all(s["closed"] for _, s in secs)):
        muted = not access["can_send_messages"]
        opened = [i for i, s in secs if not s["closed"]]
        if muted and opened:
            add("nobody_can_write", "error", "Участникам запрещено писать, а разделы открыты",
                "Права группы сильнее настроек раздела: в открытых разделах никто не сможет написать.", ["access"],
                ("Разрешить писать", [_set("access", "can_send_messages", True)]),
                ("Сделать разделы только для чтения", [_set(i, "closed", True) for i in opened]))
        elif not muted:
            add("all_closed", "warn", "Писать могут только администраторы",
                "Все разделы закрыты: участник не сможет ни спросить, ни подать заявку командой.", [i for i, _ in secs],
                ("Добавить общий чат", [add_section_op(space, "chat", "derived", "нужно место, где можно писать")]))
    listing = [i for i, s in secs if s["listing"]]
    if listing and not n["commands"]["enabled"]:
        add("hidden_commands", "error", "Заявки подают командами, а меню команд выключено",
            "Участник не узнает, как подать заявку в " + ", ".join(map(name, listing[:4])) + ".", ["commands"] + listing,
            ("Показать меню команд", [_set("commands", "enabled", True)]))
    if guard["antispam_links"]:
        hit = [i for i, s in secs if s["listing"] or s["func"] in ("cases", "reviews")]
        if hit:
            add("links_deleted", "warn", "Защита удалит полезные сообщения со ссылками",
                "Включено удаление любых ссылок и упоминаний (@имя): заявка или кейс со ссылкой исчезнет. Касается: " + ", ".join(map(name, hit[:4])) + ".",
                ["guard"] + hit,
                ("Разрешить ссылки, новичкам 10 минут без вложений",
                 [_set("guard", "antispam_links", False), _set("guard", "newbie_restrict", True),
                  _set("guard", "newbie_minutes", 10)]))
    for i, s in secs:
        for cap in rg.FUNCS[s["func"]].needs:
            if not providers(space, cap):
                g = giver(cap)
                add("unmet_need", "warn", f"{name(i)}: не хватает — {rg.CAPS[cap]}",
                    "Этому разделу нужна такая возможность, но её никто не даёт.", [i],
                    *([(f"Добавить раздел «{rg.FUNCS[g].title}»",
                        [add_section_op(space, g, "derived", f"нужен разделу «{s['title']}»")])] if g else []))
        if s["func"] in ("news", "events", "kb", "faq", "rules") and not s["closed"] and not s["general"]:
            add("open_reference", "warn", f"{name(i)}: справочный раздел открыт для всех",
                "Объявления и материалы утонут в переписке.", [i], ("Писать только администраторам", [_set(i, "closed", True)]))
        if s["func"] in ("help", "intro", "homework", "reviews", "ideas", "cases") and s["closed"]:
            add("closed_dialog", "error", f"{name(i)}: раздел для участников закрыт",
                f"Смысл раздела — «{rg.CAPS[rg.FUNCS[s['func']].gives[0]]}», но писать в него могут только администраторы.",
                [i], ("Открыть для участников", [_set(i, "closed", False)]))
        if s["func"] in ("kb", "faq") and s["closed"] and not md.children(space, "post", i):
            add("no_materials", "warn", f"{name(i)}: пока нечего читать",
                "Писать сюда может только администратор, а материалов в проекте нет. Добавьте первый материал или откройте раздел.",
                [i], ("Открыть раздел для участников", [_set(i, "closed", False), _set(i, "func", "topic")]))
        if not (s["description"] or s["purpose"] or s["welcome"]):
            add("no_purpose", "warn", f"{name(i)}: непонятно, зачем раздел", "Первое сообщение раздела будет пустым.", [i],
                ("Подставить назначение", [_set(i, "purpose", rg.FUNCS[s["func"]].purpose)]))
    for i, p in md.children(space, "persona"):
        for cap in rg.PERSONAS[p["role"]].goals:
            if not providers(space, cap):
                g = giver(cap)
                add("goal_unreachable", "error", f"{name(i)} не сможет {rg.CAPS[cap]}",
                    "В проекте есть такая роль, но нет раздела для её задачи.", [i, "cap-" + cap],
                    *([(f"Добавить раздел «{rg.FUNCS[g].title}»",
                        [add_section_op(space, g, "derived", f"нужен роли «{rg.PERSONAS[p['role']].title}»")])] if g else []),
                    ("Убрать роль", [{"op": "del", "id": i}]))
    seen: dict[str, str] = {}
    by_func: dict[str, str] = {}
    for i, s in secs:
        t = re.sub(r"[^\w]+", " ", s["title"].lower()).strip()
        twin_id = seen.get(t) or (by_func.get(s["func"]) if s["func"] != "topic" else None)
        same = t in seen
        if twin_id:
            add("duplicate", "warn", f"{name(twin_id)} и {name(i)} — об одном и том же",
                "Разделы называются одинаково." if same else "У разделов одно назначение: люди не поймут, куда писать.",
                [twin_id, i], (f"Объединить в «{name(twin_id)}»", join_ops(space, twin_id, i)),
                *([] if same else [("Это разные темы", [_set(i, "func", "topic")])]))
        seen.setdefault(t, i)
        by_func.setdefault(s["func"], i)
    cap_n = space["meta"]["max_sections"]
    if cap_n and len(secs) > cap_n:
        add("over_limit", "warn", f"Разделов {len(secs)}, а вы просили не больше {cap_n}",
            "Лишние добавлены, потому что нужны другим компонентам, или перечислены в описании.", [])
    if n["welcome"]["enabled"] and not n["welcome"]["text"]:
        add("empty_welcome", "warn", "Приветствие включено, но пустое", "Новичок ничего не получит при входе.", ["welcome"],
            ("Написать приветствие", [_set("welcome", "text", default_welcome(space))]))
    if not n["rules"]["text"] and not any(s["func"] == "rules" for _, s in secs):
        add("no_rules", "warn", "Нет правил", "Нечем объяснить удаление сообщения или блокировку.", ["rules"],
            ("Добавить короткие правила", [_set("rules", "text", default_rules(space))]))
    if facts is not None:
        for key, places in fc.uses(space).items():
            st = fc.status(facts.get(key), today or date.today())
            ids = list(dict.fromkeys(i for i, _ in places))
            where = ", ".join(map(name, ids[:4]))
            if st == "missing":
                add("fact_missing", "error", f"Нет данных: «{key}»", f"В тексте стоит {{{{{key}}}}}, но значение не задано. Где: {where}.",
                    ["fact-" + key] + ids)
            elif st != "known":
                add("fact_" + st, "warn", f"Факт «{key}» — {fc.STATUS[st]}", f"На нём держатся: {where}.", ["fact-" + key] + ids)
    return sorted(out, key=lambda x: x["level"] != "error")


def join_ops(space: dict[str, Any], keep: str, drop: str) -> list[dict[str, Any]]:
    """Объединить разделы, не потеряв ни материалов, ни правил."""
    a, b = space["nodes"][keep], space["nodes"][drop]
    ops: list[dict[str, Any]] = []
    keys = {p["key"] for _, p in md.children(space, "post", keep)}
    pos = md.next_pos(space, "post", keep)
    for pid, p in md.children(space, "post", drop):
        if p["key"] in keys:
            key, i = p["key"][:36], 2
            while f"{key}_{i}" in keys:
                i += 1
            node = {**p, "key": f"{key}_{i}", "parent": keep, "pos": pos}
            ops.append({"op": "add", "id": f"p:{a['key']}:{key}_{i}", "node": node})
            keys.add(node["key"])
        else:
            ops += [_set(pid, "parent", keep), _set(pid, "pos", pos)]
            keys.add(p["key"])
        pos += 1
    rules = a["rules"] + [r for r in b["rules"] if r not in a["rules"]]
    if rules != a["rules"]:
        ops.append(_set(keep, "rules", rules))
    if b["description"] and b["description"] not in a["description"]:
        ops.append(_set(keep, "description", (a["description"] + "\n" + b["description"]).strip()[:1000]))
    if b["general"] and not a["general"]:
        ops.append(_set(keep, "general", True))
    return ops + [{"op": "del", "id": drop}]


def default_welcome(space: dict[str, Any]) -> str:
    t = space["nodes"]["group"]["title"] or space["meta"]["title"]
    return f"👋 {{name}}, добро пожаловать в «{t}»!\n\nНачните с закреплённой навигации: там все разделы и правила."


def default_rules(space: dict[str, Any]) -> str:
    t = space["nodes"]["group"]["title"] or space["meta"]["title"]
    return (f"Правила «{t}»\n\n1. Пишите по теме раздела.\n2. Уважайте собеседника: спорьте с тезисом, а не с человеком.\n"
            "3. Без спама и массовых личных сообщений участникам.\n4. Решение администратора можно обжаловать у владельца.")


def _workbench(space: dict[str, Any], known_refs: set[str] | None) -> list[dict[str, Any]]:
    out = []
    pages = md.children(space, "page")
    if not pages:
        out.append({"code": "no_pages", "level": "error", "title": "Нет ни одной страницы", "why": "Нечего показывать.",
                    "nodes": [], "key": "no_pages:", "fixes": []})
    for pid, p in pages:
        seen: set[str] = set()
        tiles = md.children(space, "tile", pid)
        if not tiles:
            out.append({"code": "empty_page", "level": "warn", "title": f"Страница «{p['title']}» пустая",
                        "why": "Добавьте модули или удалите её.", "nodes": [pid], "key": "empty_page:" + pid,
                        "fixes": [{"label": "Удалить страницу", "ops": [{"op": "del", "id": pid}]}]})
        for tid, t in tiles:
            code = ("unknown_module" if known_refs is not None and t["ref"] not in known_refs else
                    "duplicate" if t["ref"] in seen else "")
            seen.add(t["ref"])
            if code:
                out.append({"code": code, "level": "error" if code == "unknown_module" else "warn",
                            "title": f"«{md.node_title(space, tid)}»: " + ("такого модуля нет" if code == "unknown_module"
                                                                           else "уже есть на этой странице"),
                            "why": "Открыть его не получится." if code == "unknown_module" else "Вторая кнопка ведёт туда же.",
                            "nodes": [tid], "key": code + ":" + tid,
                            "fixes": [{"label": "Убрать", "ops": [{"op": "del", "id": tid}]}]})
    return sorted(out, key=lambda x: x["level"] != "error")

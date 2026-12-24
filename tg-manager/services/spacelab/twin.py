"""Цифровой двойник: роли проходят сообщество к своим целям до его создания.

Это не прогноз поведения людей и не выдуманная переписка, а проверка
ПРОХОДИМОСТИ: можно ли с такими разделами, правами и защитой сделать то, ради
чего человек пришёл, за сколько действий и что именно мешает. Порядок проверок
повторяет «Охрану чатов» (bot/handlers/chat_guard.on_group_message): капча →
права → стоп-слова → частые сообщения → пересылки и ссылки.
"""
from __future__ import annotations

from typing import Any

from services.chat_guard import find_stopword
from services.spacelab import check
from services.spacelab import model as md
from services.spacelab import registry as rg

# Как выглядит обычное сообщение человека с такой целью. Ссылка и вложение —
# потому что без них заявку или кейс обычно не публикуют.
_SAY: dict[str, tuple[str, bool, bool]] = {   # цель → (текст, ссылка, вложение)
    "greet": ("Всем привет! Меня зовут Анна, занимаюсь дизайном", False, False),
    "talk": ("Согласен, у нас было похоже", False, False),
    "ask": ("Подскажите, как это настроить?", False, False),
    "practice": ("Сдаю домашнее задание", False, True),
    "case": ("Кейс: запустили за месяц, вот цифры и ссылка", True, True),
    "trust": ("Отзыв: работал с @anna, всё в срок", True, False),
    "feedback": ("Предлагаю добавить раздел", False, False),
    "place_offer": ("/offer Продам логотип за 5000, пример по ссылке", True, False),
    "place_request": ("/request Ищу дизайнера, бюджет 5000", False, False),
    "place_job": ("/job Нужен дизайнер, оплата 50000", False, False),
    "project": ("/project Собираю команду на проект", False, False),
    "partner": ("/partner Ищу партнёра на рекламу", False, False),
}


def _moderate(space: dict[str, Any], text: str, link: bool, media: bool, fresh: bool) -> tuple[str, str]:
    """(чем остановлено, почему) — пусто, если сообщение останется в чате."""
    g, a = space["nodes"]["guard"], space["nodes"]["access"]
    if not a["can_send_messages"]:
        return "access", "участникам запрещено писать в группе"
    if media and not (a["can_send_photos"] or a["can_send_documents"]):
        return "access", "участникам запрещены фото и файлы"
    if media and fresh and g["newbie_restrict"]:
        return "wait", f"новичку {g['newbie_minutes']} мин нельзя прикладывать файлы"
    word = find_stopword(text, [w.lower() for w in g["stopwords"]])
    if word:
        return "guard", f"сообщение удалит стоп-слово «{word}»"
    if g["antiflood"] and g["flood_count"] <= 1:
        return "guard", "защита от частых сообщений срабатывает на первом же сообщении"
    if link and g["antispam_links"]:
        return "guard", "сообщение со ссылкой или @упоминанием удалит защита"
    return "", ""


def _enter(space: dict[str, Any]) -> tuple[list[str], str]:
    g, w = space["nodes"]["guard"], space["nodes"]["welcome"]
    trace = ["вступил в группу"]
    if g["captcha"]:
        if g["captcha_timeout"] < 15:
            return trace, f"на проверку «я не бот» даётся {g['captcha_timeout']} сек — человек не успеет нажать кнопку"
        trace.append("нажал «я не бот»")
    if w["enabled"] and w["text"] and not 0 < w["ttl"] < 30:
        trace.append("прочитал приветствие")
    return trace, ""


def _reach(space: dict[str, Any], sid: str) -> list[str]:
    """Как человек находит раздел: по навигации или листая список тем."""
    name = md.node_title(space, sid)
    if space["nodes"]["nav"]["enabled"]:
        return ["открыл навигацию", f"перешёл в {name}"]
    order = [i for i, _ in check.live_sections(space)]
    screens = order.index(sid) // 7
    return ["открыл список тем"] + ["пролистал список"] * screens + [f"перешёл в {name}"]


def walk(space: dict[str, Any], cap: str, *, media: bool = False) -> dict[str, Any]:
    """Один человек — одна цель. Берётся самый короткий рабочий путь."""
    trace, stop = _enter(space)
    if stop:
        return {"ok": False, "trace": trace, "why": stop, "node": "guard", "wait": 0}
    n = space["nodes"]
    fails: list[tuple[str, str, list[str]]] = []
    best: dict[str, Any] | None = None
    for sid in check.providers(space, cap):
        if sid == "nav":
            res = {"ok": True, "trace": trace + ["открыл навигацию"], "why": "", "node": "nav", "wait": 0}
        elif sid == "rules":
            res = {"ok": True, "trace": trace + ["открыл правила"], "why": "", "node": "rules", "wait": 0}
        else:
            s, path = n[sid], trace + _reach(space, sid)
            if cap not in _SAY:
                res = {"ok": True, "trace": path + ["прочитал"], "why": "", "node": sid, "wait": 0}
            else:
                text, link, attach = _SAY[cap]
                by, why = _moderate(space, text, link, attach or (media and cap == "case"), True)
                command = text.startswith("/")
                if command and not s["listing"]:
                    fails.append((sid, "раздел не принимает заявки", path))
                    continue
                if command and not n["commands"]["enabled"]:
                    fails.append(("commands", "меню команд выключено — человек не знает, как подать заявку", path))
                    continue
                if command and not any(not x["closed"] for _, x in check.live_sections(space)):
                    fails.append((sid, "нет ни одного открытого раздела, чтобы отправить команду", path))
                    continue
                if not command and s["closed"]:
                    fails.append((sid, "писать могут только администраторы", path))
                    continue
                if by and by != "wait":
                    fails.append((by, why, path))
                    continue
                res = {"ok": True, "why": "", "node": sid, "wait": n["guard"]["newbie_minutes"] if by == "wait" else 0,
                       "trace": path + ([f"подождал: {why}"] if by == "wait" else [])
                       + ([f"отправил {text.split()[0]}", "дождался проверки администратором"] if command else ["написал"])}
        if best is None or len(res["trace"]) < len(best["trace"]):
            best = res
    if best:
        return best
    if fails:
        node, why, path = fails[0]
        return {"ok": False, "trace": path, "why": why, "node": node, "wait": 0}
    return {"ok": False, "trace": trace, "why": "нет раздела для этого", "node": "", "wait": 0}


def findings(space: dict[str, Any], runs: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Непроходимые цели, причина которых — настройка: одна находка на причину,
    с правкой, если её можно назвать точно."""
    if space["kind"] != "community":
        return []
    out: dict[str, dict[str, Any]] = {}
    g = space["nodes"]["guard"]
    for r in simulate(space)["runs"] if runs is None else runs:
        if r["ok"] or r["node"] not in ("guard", "access"):
            continue
        fixes: list[dict[str, Any]] = []

        def fix(label: str, field: str, value: Any, node: str = "guard") -> None:
            fixes.append({"label": label, "ops": [{"op": "set", "id": node, "field": field, "value": value}]})

        text = _SAY.get(r["cap"], ("", False, False))[0]
        word = find_stopword(text, [w.lower() for w in g["stopwords"]]) if "стоп-слово" in r["why"] else None
        if word:
            fix(f"Убрать стоп-слово «{word}»", "stopwords", [w for w in g["stopwords"] if w.lower() != word])
        elif "первом же" in r["why"]:
            fix("Считать частыми 7 сообщений", "flood_count", 7)
        elif "не успеет" in r["why"]:
            fix("Дать 3 минуты на проверку", "captcha_timeout", 180)
        elif "фото и файлы" in r["why"]:
            fix("Разрешить фото", "can_send_photos", True, "access")
        who = f"{r['who']}: {r['goal']}"
        f = out.setdefault(r["why"], {"code": "blocked_path", "level": "error", "title": r["why"][0].upper() + r["why"][1:],
                                      "nodes": [r["node"]], "key": "blocked_path:" + r["why"][:120], "fixes": fixes, "who": []})
        f["who"].append(who)
    for f in out.values():
        who = f.pop("who")
        f["why"] = "Из-за этого не получится — " + "; ".join(who[:3]) + (f" и ещё {len(who) - 3}" if len(who) > 3 else "") + "."
    return list(out.values())


def _attacks(space: dict[str, Any]) -> list[dict[str, Any]]:
    g = space["nodes"]["guard"]
    return [
        {"title": "Бот вступает и пишет рекламу", "ok": g["captcha"], "by": "проверка «я не бот»", "field": "captcha"},
        {"title": "Человек вставляет рекламную ссылку", "ok": g["antispam_links"], "by": "удаление ссылок",
         "field": "antispam_links"},
        {"title": "Пересылка рекламного поста", "ok": g["antispam_forward"], "by": "удаление пересылок",
         "field": "antispam_forward"},
        {"title": "20 сообщений подряд", "ok": g["antiflood"] and g["flood_count"] <= 20,
         "by": "защита от частых сообщений", "field": "antiflood"},
    ]


def simulate(space: dict[str, Any]) -> dict[str, Any]:
    """Все роли проекта и всё, что обещают его разделы."""
    runs: list[dict[str, Any]] = []
    done: set[str] = set()
    for pid, p in md.children(space, "persona"):
        per = rg.PERSONAS[p["role"]]
        for cap in per.goals:
            done.add(cap)
            runs.append({"who": f"{per.emoji} {per.title}", "persona": pid, "goal": rg.CAPS[cap], "cap": cap,
                         **walk(space, cap, media=per.media)})
    offered = dict.fromkeys(c for _, s in check.live_sections(space) for c in rg.FUNCS[s["func"]].gives)
    for cap in offered:
        if cap not in done:
            runs.append({"who": "🙂 Любой участник", "persona": "", "goal": rg.CAPS[cap], "cap": cap, **walk(space, cap)})
    ok = [r for r in runs if r["ok"]]
    steps = [len(r["trace"]) for r in ok]
    attacks = _attacks(space)
    return {"runs": runs, "attacks": attacks,
            "summary": {"goals": len(runs), "reached": len(ok),
                        "steps": round(sum(steps) / len(steps), 1) if steps else None,
                        "wait": max((r["wait"] for r in ok), default=0),
                        "sections": len(check.live_sections(space)),
                        "stopped": sum(bool(a["ok"]) for a in attacks), "attacks": len(attacks)},
            "note": "Проверена проходимость структуры на синтетических ролях. Это не прогноз активности людей."}


def compare(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Последствие изменения для людей: кто что потерял, приобрёл, стал делать дольше."""
    a = {(r["who"], r["cap"]): r for r in before["runs"]}
    b = {(r["who"], r["cap"]): r for r in after["runs"]}
    out = []
    for k in list(dict.fromkeys([*a, *b])):
        x, y = a.get(k), b.get(k)
        r = y or x
        assert r is not None
        head = f"{r['who']}: {r['goal']}"
        if y and not y["ok"] and (x is None or x["ok"]):
            out.append({"kind": "lost", "text": f"{head} — больше не получится: {y['why']}" if x else f"{head} — не получится: {y['why']}"})
        elif x and x["ok"] and y is None:
            out.append({"kind": "lost", "text": f"{head} — такой возможности больше нет"})
        elif y and y["ok"] and (x is None or not x["ok"]):
            out.append({"kind": "won", "text": f"{head} — теперь получится"})
        elif x and y and x["ok"] and y["ok"] and len(x["trace"]) != len(y["trace"]):
            out.append({"kind": "steps", "text": f"{head} — действий {len(x['trace'])} → {len(y['trace'])}"})
    for x, y in zip(before["attacks"], after["attacks"]):
        if bool(x["ok"]) != bool(y["ok"]):
            out.append({"kind": "won" if y["ok"] else "lost", "spam": True,
                        "text": f"{x['title']} — " + ("теперь остановит " + y["by"] if y["ok"] else "больше не остановит защита")})
    return sorted(out, key=lambda x: ("lost", "won", "steps").index(x["kind"]))

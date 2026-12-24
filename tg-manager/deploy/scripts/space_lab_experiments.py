#!/usr/bin/env python3
"""Эксперименты проектов пространств (services/spacelab) на синтетических данных.

    python deploy/scripts/space_lab_experiments.py [--json]

Без базы, сети, ИИ и Telegram; зерно фиксировано, прогон повторяется один в
один. Числа переносятся в docs/SPACE_LAB.md, пороги держит
tests/test_spacelab_experiments.py.
"""
from __future__ import annotations

import copy
import json
import os
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MANAGER_BOT_TOKEN", "1:experiment")
os.environ.setdefault("DATABASE_URL", "postgres://none")

from services import community_builder as cb  # noqa: E402
from services import community_templates as ct  # noqa: E402
from services.spacelab import advisor, bridge, check, facts, intent, script, twin  # noqa: E402
from services.spacelab import model as md  # noqa: E402
from services.spacelab import registry as rg  # noqa: E402


def configs() -> list[dict[str, Any]]:
    return [ct.validate_config(t) for t in ct.builtin_templates()]


def random_ops(rnd: random.Random, space: dict[str, Any], n: int) -> dict[str, Any]:
    """n случайных осмысленных правок: поля, порядок, добавление, удаление, перенос."""
    for _ in range(n):
        secs = [i for i, _ in md.children(space, "section")]
        posts = [i for i, _ in md.children(space, "post")]
        r = rnd.random()
        if r < .15 or not secs:
            key = f"x{rnd.randrange(10**6)}"
            op = {"op": "add", "id": f"s:{key}", "node": md.make_node("section", key=key, title=f"Раздел {key}",
                                                                   pos=rnd.uniform(0, 20), purpose="проверка")}
        elif r < .25 and len(secs) > 2:
            op = {"op": "del", "id": rnd.choice(secs)}
        elif r < .4:
            op = {"op": "set", "id": rnd.choice(secs), "field": "pos", "value": rnd.uniform(0, 20)}
        elif r < .5 and posts:
            pid, to = rnd.choice(posts), rnd.choice(secs)
            if any(space["nodes"][x]["key"] == space["nodes"][pid]["key"] for x, _ in md.children(space, "post", to)):
                continue
            op = {"op": "set", "id": pid, "field": "parent", "value": to}
        else:
            nid = rnd.choice(secs + posts + ["guard", "access", "rules", "welcome", "nav"])
            f = rnd.choice([f for f in rg.TYPES[space["nodes"][nid]["type"]]["fields"] if f.key not in ("lang", "color", "general")])
            val: Any = {"bool": rnd.random() < .5, "int": rnd.randrange(1, 100), "list": [f"п{rnd.randrange(99)}", "| черта"],
                        "enum": rnd.choice(f.options)[0] if f.options else ""}.get(f.kind, f"Текст: {rnd.randrange(10**5)}\n\n  отступ [k]" if f.kind == "long" else f"Имя {rnd.randrange(10**5)}")
            if f.key in ("title", "body", "emoji"):
                val = "🔥" if f.key == "emoji" else f"Имя {rnd.randrange(10**5)}"
            op = {"op": "set", "id": nid, "field": f.key, "value": val}
        space = md.apply(space, [op])
    return space


def views(runs: int = 200) -> dict[str, Any]:
    """Законы представлений: текст и конфигурация не теряют и не выдумывают ничего."""
    rnd, bad_text, bad_cfg, bad_diff = random.Random(7), 0, 0, 0
    lossless = sum(bridge.to_config(bridge.from_config(c)) == c for c in configs())
    base = [bridge.from_config(c) for c in configs()]
    for _ in range(runs):
        a = rnd.choice(base)
        b = random_ops(rnd, a, 6)
        bad_text += script.put(b, script.get(b)) != b
        bad_diff += md.apply(a, md.diff(a, b)) != b
        cfg = bridge.to_config(b)
        bad_cfg += bridge.to_config(bridge.pull(b, cfg, cfg)) != cfg or bridge.pull(b, cfg, cfg) != b
    return {"templates": len(base), "lossless": lossless, "random": runs, "text_fail": bad_text,
            "diff_fail": bad_diff, "config_fail": bad_cfg}


def intents(name: str = "space_intents") -> dict[str, Any]:
    cases = json.loads((ROOT / f"tests/fixtures/{name}.json").read_text(encoding="utf-8"))
    tp = fn = fp = broke = invalid = untraced = 0
    miss = []
    for c in cases:
        r = intent.compile_text(c["t"])
        nodes = r["space"]["nodes"].values()
        got = {n["func"] for n in nodes if n["type"] == "section" and n["why"]["src"] == "intent"}
        every = {n["func"] for n in nodes if n["type"] == "section"}
        want = set(c["want"])
        tp, fn, fp = tp + len(got & want), fn + len(want - got), fp + len(got - want)
        broke += len(every & set(c["no"]))
        invalid += any(f["level"] == "error" for f in check.run(r["space"], {})) and not r["conflicts"]
        untraced += sum(not n["why"]["text"] for n in nodes)
        if want - got or got - want or every & set(c["no"]):
            miss.append({"t": c["t"][:50], "нет": sorted(want - got), "лишнее": sorted(got - want),
                         "нарушен запрет": sorted(every & set(c["no"]))})
    return {"cases": len(cases), "precision": round(tp / (tp + fp), 3), "recall": round(tp / (tp + fn), 3),
            "ban_broken": broke, "invalid": invalid, "without_reason": untraced, "misses": miss}


def _sec(c: dict[str, Any], pred: Any) -> dict[str, Any] | None:
    return next((s for s in c["sections"] if pred(s)), None)


def _dup(c: dict[str, Any]) -> bool:
    s = copy.deepcopy(_sec(c, lambda s: not s["general"]))
    s["key"] += "_copy"
    c["sections"].append(s)
    return True


def _on(path: str, val: Any, need: Any = None) -> Any:
    def go(c: dict[str, Any]) -> bool:
        if need and not _sec(c, need):
            return False
        a, b = path.split(".") if "." in path else ("", path)
        (c[a] if a else c)[b] = val
        return True
    return go


def _on_sec(pred: Any, key: str, val: Any) -> Any:
    def go(c: dict[str, Any]) -> bool:
        s = _sec(c, pred)
        if s:
            s[key] = val
        return bool(s)
    return go


_LIST = lambda s: bool(s["listing_kind"])  # noqa: E731
DEFECTS: dict[str, Any] = {
    "меню команд выключено при приёме заявок": _on("commands", False, _LIST),
    "участникам запрещено писать": _on("permissions.can_send_messages", False),
    "удаление ссылок при разделе заявок": _on("moderation.antispam_links", True, _LIST),
    "раздел знакомств закрыт": _on_sec(lambda s: s["key"] == "intro", "closed", True),
    "нет общего чата": _on_sec(lambda s: s["general"], "enabled", False),
    "раздел продублирован": _dup,
    "стоп-слово «подскажите» глушит вопросы": _on("moderation.stopwords", ["подскажите"]),
    "3 секунды на проверку новичка": _on("moderation.captcha_timeout", 3),
    "наказание за первое же сообщение": _on("moderation.flood_count", 1),
    "приветствие включено, но пустое": _on("welcome", {"enabled": True, "text": "", "ttl": 0}),
}


def defects() -> dict[str, Any]:
    """Сколько поломок ловит действующая проверка, договоры и двойник."""
    rows, clean = {}, 0
    for c in configs():
        clean += any(f["level"] == "error" for f in check.run(bridge.from_config(c), {}))
    total = {"now": 0, "check": 0, "twin": 0, "both": 0, "n": 0, "healed": 0}
    for name, make in DEFECTS.items():
        r = {"n": 0, "now": 0, "check": 0, "twin": 0, "both": 0}
        for c in configs():
            broken = copy.deepcopy(c)
            if not make(broken):
                continue
            r["n"] += 1
            try:
                ct.validate_config(broken)
            except ct.ConfigError:
                r["now"] += 1
                continue
            a, b = bridge.from_config(c), bridge.from_config(broken)
            old = {f["code"] for f in check.run(a, {})}
            by_check = bool({f["code"] for f in check.run(b, {})} - old)
            by_twin = any(x["kind"] == "lost" for x in twin.compare(twin.simulate(a), twin.simulate(b)))
            r["check"] += by_check
            r["twin"] += by_twin
            r["both"] += by_check or by_twin
            best = [o["score"] for o in advisor.advise(b, {})["options"]]
            s0 = advisor.score(b, {})
            total["healed"] += any((o["errors"], o["lost"], o["warns"]) < (s0["errors"], s0["lost"], s0["warns"]) for o in best)
        rows[name] = r
        for k in ("n", "now", "check", "twin", "both"):
            total[k] += r[k]
    return {"false_alarms": clean, "total": total, "rows": rows}


def merges(runs: int = 300) -> dict[str, Any]:
    """Двое правят одну версию. Сейчас сохраняется конфигурация целиком — последний затирает."""
    rnd = random.Random(11)
    base = [bridge.from_config(c) for c in configs()]
    edits = lww = lost = conflicts = clash = 0
    for _ in range(runs):
        b = rnd.choice(base)
        o, t = random_ops(rnd, b, 3), random_ops(rnd, b, 3)
        mine = [x for x in md.diff(b, o) if x.get("field") != "why"]
        edits += len(mine)
        after_lww = md.diff(b, t)
        lww += sum(x not in after_lww for x in mine)
        try:
            m, cf = md.merge(b, o, t)
        except md.SpaceError:
            clash += 1                 # два материала с одним ключом: слияние отказалось, ничего не потеряв
            continue
        conflicts += len(cf)
        have = md.diff(b, m)
        named = {c["ref"].rsplit(".", 1)[0] for c in cf}
        lost += sum(x not in have and x["id"] not in named for x in mine if x["op"] != "meta")
    return {"runs": runs, "edits": edits, "lost_last_write_wins": lww, "lost_silently_merge": lost,
            "conflicts_shown": conflicts, "refused": clash}


def fact_impact(runs: int = 100) -> dict[str, Any]:
    """Предсказанные материалы против настоящих изменений плана развёртывания."""
    rnd = random.Random(5)
    today = date(2026, 12, 24)
    exact = 0
    for _ in range(runs):
        s = bridge.from_config(rnd.choice(configs()))
        picks = rnd.sample([i for i, n in s["nodes"].items() if n["type"] == "section" and n["enabled"]], 2)
        for i in picks:
            s = md.apply(s, [{"op": "set", "id": i, "field": "purpose", "value": "Цена {{цена}} рублей"}])
        f = {"цена": {**facts.clean({"key": "цена", "value": "100", "valid_days": 30}), "checked_on": today}}
        g = {"цена": {**f["цена"], "value": "200"}}
        a = {i.key: i.hash for i in cb.build_items(bridge.to_config(s, f))}
        b = {i.key: i.hash for i in cb.build_items(bridge.to_config(s, g))}
        real = {k for k in b if a.get(k) != b[k] and k != "navigation"}
        said = {f"intro:{s['nodes'][u['id']]['key']}" for u in facts.report(s, f, today)[0]["used_in"]}
        exact += real == said
    old = {"цена": {**f["цена"], "checked_on": today - timedelta(days=31)}}
    return {"runs": runs, "exact": exact, "stale_seen": facts.report(s, old, today)[0]["status"] == "stale"}


def speed() -> dict[str, float]:
    s = bridge.from_config(configs()[0])
    text = json.loads((ROOT / "tests/fixtures/space_intents.json").read_text(encoding="utf-8"))[2]["t"]
    out = {}
    for name, fn in {"сборка по описанию": lambda: intent.compile_text(text), "проверка": lambda: check.run(s, {}),
                     "двойник": lambda: twin.simulate(s), "советы": lambda: advisor.advise(s, {}),
                     "слияние": lambda: md.merge(s, s, s)}.items():
        t = []
        for _ in range(15):
            a = time.perf_counter()
            fn()
            t.append((time.perf_counter() - a) * 1000)
        out[name] = round(sorted(t)[7], 1)
    return out


def main() -> None:
    res = {"представления": views(), "описания (по ним правили словарь)": intents(), "описания (новые)": intents("space_intents_fresh"), "поломки": defects(), "совместная правка": merges(),
           "факты": fact_impact(), "время, мс (медиана)": speed()}
    if "--json" in sys.argv:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return
    for k, v in res.items():
        print(f"\n== {k}")
        for a, b in v.items():
            if isinstance(b, dict):
                print(f"  {a}:")
                for x, y in b.items():
                    print(f"    {x}: {y}")
            elif isinstance(b, list):
                print(f"  {a}:")
                for x in b:
                    print(f"    {x}")
            else:
                print(f"  {a}: {b}")


if __name__ == "__main__":
    main()

"""Проект ⇄ конфигурация Конструктора сообществ, без потерь в обе стороны.

Смысл разделов, роли и происхождение в конфигурацию не входят, поэтому правки,
сделанные в старом редакторе, переносятся РАЗНИЦЕЙ (`pull`): всё, чего
редактор не знает, в проекте сохраняется.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from typing import Any

from services import community_templates as ct
from services.spacelab import facts as fc
from services.spacelab import model as md
from services.spacelab import registry as rg

_LISTING_FUNC = {"offer": "offers", "service": "offers", "request": "requests", "job": "jobs",
                 "project": "projects", "partnership": "partners"}
_GUARD_KEYS = tuple(f.key for f in rg.TYPES["guard"]["fields"])


def guess_func(s: dict[str, Any]) -> str:
    """Назначение раздела по его признакам: точный признак важнее названия."""
    if s.get("general"):
        return "chat"
    if s.get("listing_kind"):
        return _LISTING_FUNC[s["listing_kind"]]
    if s["key"] == "hq":
        return "rules"
    title = s["title"].lower()
    for k, f in rg.FUNCS.items():
        if f.stems and k != "chat" and re.search(rf"\b(?:{f.stems})\b", title):
            return k
    return "topic"


def _positions(ids: list[str], known: dict[str, float]) -> dict[str, float]:
    """Порядок ids, меняя как можно меньше прежних мест (по наибольшей
    возрастающей цепочке): перестановка одного раздела — правка одного раздела."""
    tails: list[tuple[float, str]] = []
    tail_ids: list[str] = []
    prev: dict[str, str] = {}
    for i in ids:
        if i not in known:
            continue
        mark = (known[i], i)              # при равных местах порядок задаёт id, как в children()
        j = bisect_left(tails, mark)
        if j:
            prev[i] = tail_ids[j - 1]
        if j == len(tails):
            tails.append(mark)
            tail_ids.append(i)
        else:
            tails[j], tail_ids[j] = mark, i
    keep, cur = set(), tail_ids[-1] if tail_ids else None
    while cur:
        keep.add(cur)
        cur = prev.get(cur)
    out: dict[str, float] = {}
    last = 0.0
    for n, i in enumerate(ids):
        if i in keep:
            last = known[i]
        else:
            after = next((known[x] for x in ids[n + 1:] if x in keep), None)
            last = last + 1.0 if after is None else (last + after) / 2
        out[i] = last
    if any((out[a], a) >= (out[b], b) for a, b in zip(ids, ids[1:])):
        return {i: float(n) for n, i in enumerate(ids, 1)}     # между равными местами не вставить
    return out


def from_config(cfg_raw: dict[str, Any], base: dict[str, Any] | None = None, *, why: str = "import",
                why_text: str = "") -> dict[str, Any]:
    """Конфигурация → проект. `base` даёт прежние id и места, не содержание."""
    cfg = ct.validate_config(cfg_raw)
    space = md.blank("community", cfg["group"]["title"] or cfg.get("title") or "Сообщество")
    w = {"src": why, "text": why_text}
    meta = space["meta"]
    meta["lang"] = cfg["lang"]
    for k in ("kind", "description", "title", "key"):
        meta["tpl_" + k] = cfg.get(k, "")
    av = cfg["group"]["avatar"]
    singles = {
        "group": {"title": cfg["group"]["title"], "description": cfg["group"]["description"],
                  "avatar_mode": av["mode"], "avatar_url": av["url"]},
        "rules": {"text": cfg["rules"], "pin": cfg["pin_rules"]},
        "welcome": {**cfg["welcome"], "buttons": [f"{b['text']}|{b['target']}"
                                                  for b in cfg["welcome"].get("buttons") or []]},
        "guard": cfg["moderation"], "access": cfg["permissions"],
        "nav": cfg["navigation"], "commands": {"enabled": cfg["commands"]},
    }
    for t, vals in singles.items():
        space["nodes"][t] = md.make_node(t, why=w, **vals)
    old_nodes = (base or {"nodes": {}})["nodes"]
    sec_ids = {n["key"]: i for i, n in old_nodes.items() if n["type"] == "section"}
    post_ids = {(old_nodes[n["parent"]]["key"], n["key"]): i for i, n in old_nodes.items() if n["type"] == "post"}
    ids = [sec_ids.get(s["key"], f"s:{s['key']}") for s in cfg["sections"]]
    pos = _positions(ids, {i: n["pos"] for i, n in old_nodes.items() if n["type"] == "section"})
    for sid, s in zip(ids, cfg["sections"]):
        space["nodes"][sid] = md.make_node(
            "section", key=s["key"], pos=pos[sid], why=w, title=s["title"], emoji=s["emoji"], func=guess_func(s),
            purpose=s["purpose"], description=s["description"], rules=s["rules"], welcome=s["welcome"],
            closed=s["closed"], general=s["general"], listing=s["listing_kind"], enabled=s["enabled"],
            lang=s["lang"], color=s["icon_color"])
        pids = []
        for p in s["posts"]:
            pid = post_ids.get((s["key"], p["key"]), f"p:{s['key']}:{p['key']}")
            pids.append(pid if pid not in space["nodes"] else f"p:{s['key']}:{p['key']}")
        ppos = _positions(pids, {i: old_nodes[i]["pos"] for i in pids if i in old_nodes})
        for pid, p in zip(pids, s["posts"]):
            space["nodes"][pid] = md.make_node("post", key=p["key"], parent=sid, pos=ppos[pid], why=w,
                                               title=p["title"], body=p["body"], pin=p["pin"])
    return md.validate(space)


def to_config(space: dict[str, Any], facts: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Проект → проверенная конфигурация (та же дверь, что у редактора)."""
    if space["kind"] != "community":
        raise md.SpaceError("Рабочее пространство не разворачивается в Telegram")
    n = space["nodes"]
    known = facts or {}

    def r(v: str) -> str:
        return fc.render(v, known)

    secs = []
    for sid, s in md.children(space, "section"):
        secs.append({
            "key": s["key"], "emoji": s["emoji"], "title": r(s["title"]), "purpose": r(s["purpose"]),
            "description": r(s["description"]), "rules": [r(x) for x in s["rules"]], "welcome": r(s["welcome"]),
            "closed": s["closed"], "general": s["general"], "listing_kind": s["listing"], "enabled": s["enabled"],
            "lang": s["lang"], "icon_color": s["color"] or None,
            "posts": [{"key": p["key"], "title": r(p["title"]), "body": r(p["body"]), "pin": p["pin"]}
                      for _, p in md.children(space, "post", sid)]})
    cfg = {
        "group": {"title": r(n["group"]["title"]), "description": r(n["group"]["description"]),
                  "avatar": {"mode": n["group"]["avatar_mode"], "url": n["group"]["avatar_url"]}},
        "permissions": {k: n["access"][k] for k in ct.PERMISSION_KEYS},
        "rules": r(n["rules"]["text"]), "pin_rules": n["rules"]["pin"], "commands": n["commands"]["enabled"],
        "welcome": _welcome_out(n["welcome"], r),
        "moderation": {k: n["guard"][k] for k in _GUARD_KEYS},
        "navigation": {k: n["nav"][k] for k in ("enabled", "pin", "title")},
        "lang": space["meta"]["lang"], "sections": secs,
        "kind": space["meta"]["tpl_kind"] or "custom", "description": space["meta"]["tpl_description"],
        "title": space["meta"]["tpl_title"], "key": space["meta"]["tpl_key"],
    }
    try:
        return ct.validate_config(cfg)
    except ct.ConfigError as e:
        raise md.SpaceError(str(e)) from None


def pull(base: dict[str, Any], synced_cfg: dict[str, Any], live_cfg: dict[str, Any]) -> dict[str, Any]:
    """Правки, сделанные в сообществе мимо проекта, — поверх версии последней
    синхронизации. Ссылки на факты и смысл разделов остаются целы."""
    was = from_config(synced_cfg, base)
    now = from_config(live_cfg, was)
    return md.apply(base, md.diff(was, now))


def _welcome_out(w: dict[str, Any], r: Any) -> dict[str, Any]:
    """Приветствие узла → конфигурация (services/community_welcome.normalize)."""
    buttons = []
    for line in w.get("buttons") or []:
        text, _, target = str(line).partition("|")
        buttons.append({"text": text.strip(), "target": target.strip()})
    return {"enabled": w["enabled"], "text": r(w["text"]), "steps_title": r(w.get("steps_title") or ""),
            "steps": [r(x) for x in w.get("steps") or []], "footer": r(w.get("footer") or ""),
            "buttons": buttons, "ttl": w["ttl"]}

"""Проект текстом: тот же проект, который можно читать, править и вставлять целиком.

Закон представления: разобрать только что напечатанный текст — получить ту же
модель (`put(m, get(m)) == m`). Поля, которых в тексте нет (цвет значка,
происхождение), берутся из прежней модели и не теряются.
"""
from __future__ import annotations

import re
from typing import Any

from services.spacelab import model as md
from services.spacelab import registry as rg

_HEAD = re.compile(r"^(Раздел|Материал|Роль)\s+(.*?)\s*\[([a-z0-9_]{1,40})\]\s*$")
_LINE = re.compile(r"^([^:\n]{1,80}):\s?(.*)$")
_NEW = re.compile(r"^(Раздел|Материал|Роль)\s+(.+)$")
_TYPE = {"Раздел": "section", "Материал": "post", "Роль": "persona"}
_SINGLE_ORDER = ("group", "rules", "welcome", "nav", "commands", "guard", "access")
_HIDDEN = {"section": {"color", "title", "emoji"}, "post": {"title"}, "persona": {"role"}, "group": {"avatar_url"}}
_META = ("title", "goal", "lang", "max_sections")


def _shown(t: str) -> list[rg.Field]:
    return [f for f in rg.TYPES[t]["fields"] if f.key not in _HIDDEN.get(t, set())]


def _dump(f: rg.Field, v: Any, pad: str) -> list[str]:
    if f.kind == "bool":
        return [f"{pad}{f.label}: {'да' if v else 'нет'}"]
    if f.kind == "enum":
        return [f"{pad}{f.label}: {dict(f.options)[v]}"]
    if f.kind == "list" or (f.kind == "long" and "\n" in v):
        rows = v if f.kind == "list" else v.split("\n")
        return [f"{pad}{f.label}:"] + [f"{pad}  | {r}" for r in rows]
    return [f"{pad}{f.label}: {v}".rstrip()]


def _short(f: rg.Field, v: Any) -> bool:
    """Значение по умолчанию не печатаем: текст остаётся читаемым."""
    return v == f.default


def get(space: dict[str, Any]) -> str:
    if space["kind"] != "community":
        raise md.SpaceError("Текстом показывается только проект сообщества")
    out: list[str] = []
    for k in _META:
        f = rg.META_FIELDS[k]
        out += _dump(f, space["meta"][k], "")
    for pid, p in md.children(space, "persona"):
        out += ["", f"Роль {rg.PERSONAS[p['role']].title} [{p['key']}]"]
    for sid, s in md.children(space, "section"):
        out += ["", f"Раздел {(s['emoji'] + ' ') if s['emoji'] else ''}{s['title']} [{s['key']}]"]
        for f in _shown("section"):
            if not _short(f, s[f.key]):
                out += _dump(f, s[f.key], "  ")
        for _, p in md.children(space, "post", sid):
            out += [f"  Материал {p['title']} [{p['key']}]"]
            for f in _shown("post"):
                if not _short(f, p[f.key]):
                    out += _dump(f, p[f.key], "    ")
    for t in _SINGLE_ORDER:
        out += ["", f"== {rg.TYPES[t]['title']} =="]
        for f in _shown(t):
            if not _short(f, space["nodes"][t][f.key]):
                out += _dump(f, space["nodes"][t][f.key], "  ")
    return "\n".join(out) + "\n"


def _parse_value(f: rg.Field, first: str, block: list[str] | None, n: int) -> Any:
    if block is not None and f.kind in ("list", "long"):
        return block if f.kind == "list" else "\n".join(block)
    if f.kind == "bool":
        v = first.strip().lower()
        if v not in ("да", "нет"):
            raise md.SpaceError(f"Строка {n}: «{f.label}» — «да» или «нет»")
        return v == "да"
    if f.kind == "enum":
        want = first.strip().lower()
        for key, label in f.options:
            if want in (label.lower(), re.sub(r"^\W+", "", label.lower())):
                return key
        raise md.SpaceError(f"Строка {n}: «{f.label}» — нет варианта «{first.strip()}»")
    if f.kind == "list":
        return [first] if first.strip() else []
    return first


def _split_emoji(s: str) -> tuple[str, str]:
    head, _, rest = s.partition(" ")
    if rest and len(head) <= 8 and not re.search(r"\w", re.sub(r"[\ufe0f\u20e30-9#*]", "", head)):
        return head, rest.strip()
    return "", s


def _slug(taken: set[str], prefix: str) -> str:
    i = 1
    while f"{prefix}_{i}" in taken:
        i += 1
    return f"{prefix}_{i}"


def put(space: dict[str, Any], text: str) -> dict[str, Any]:
    """Текст → модель поверх прежней. Ошибка называет строку."""
    if len(text) > 400_000:
        raise md.SpaceError("Текст проекта слишком большой")
    out = md.blank("community")
    out["meta"] = dict(space["meta"])
    old = space["nodes"]
    index = {(n["type"], n["parent"], n["key"]): i for i, n in old.items() if not rg.TYPES[n["type"]]["single"]}
    by_key = {(n["type"], n["key"]): i for i, n in old.items() if n["type"] == "post"}
    lines = text.replace("\r\n", "\n").split("\n")
    order: dict[str, list[str]] = {"section": [], "persona": []}
    cur: dict[str, Any] | None = None
    cur_fields: list[rg.Field] = [rg.META_FIELDS[k] for k in _META]
    target: dict[str, Any] = out["meta"]
    section_id = ""
    seen: set[str] = set()
    i = 0
    while i < len(lines):
        raw, n = lines[i], i + 1
        line = raw.strip()
        i += 1
        if not line:
            continue
        if line.startswith("== ") and line.endswith(" =="):
            name = line[3:-3].strip()
            t = next((t for t in _SINGLE_ORDER if rg.TYPES[t]["title"] == name), None)
            if not t:
                raise md.SpaceError(f"Строка {n}: нет компонента «{name}»")
            cur = out["nodes"][t]
            for f in rg.TYPES[t]["fields"]:
                if f.key in _HIDDEN.get(t, set()):
                    cur[f.key] = old[t][f.key]
            cur["why"], cur["pos"] = old[t]["why"], old[t]["pos"]
            target, cur_fields, section_id = cur, _shown(t), ""
            continue
        m = _HEAD.match(line) or _NEW.match(line)
        if m and not _is_field(line, cur_fields):
            t = _TYPE[m.group(1)]
            title = m.group(2).strip()
            if t == "post" and not section_id:
                raise md.SpaceError(f"Строка {n}: материал стоит вне раздела")
            parent = section_id if t == "post" else ""
            taken = {x["key"] for x in [*old.values(), *out["nodes"].values()] if x["type"] == t}
            key = m.group(3) if m.lastindex == 3 else _slug(taken, {"section": "razdel", "post": "material"}.get(t, "rol"))
            nid = index.get((t, parent, key)) or (by_key.get((t, key)) if t == "post" else None)
            if not nid or nid in seen:
                nid = {"section": f"s:{key}", "persona": f"r:{key}"}.get(t, f"p:{out['nodes'][parent]['key']}:{key}" if parent else "")
            if nid in seen or nid in out["nodes"]:
                raise md.SpaceError(f"Строка {n}: [{key}] уже есть выше")
            seen.add(nid)
            node = md.make_node(t, key=key, parent=parent)
            prev = old.get(nid)
            if prev:
                node["why"], node["pos"] = prev["why"], prev["pos"]
                for h in _HIDDEN[t]:
                    node[h] = prev[h]
            if t == "section":
                node["emoji"], node["title"] = _split_emoji(title)
                section_id = nid
            elif t == "post":
                node["title"] = "" if title == "—" else title
            else:
                role = next((k for k, p in rg.PERSONAS.items() if p.title.lower() == title.lower()), None)
                if not role:
                    raise md.SpaceError(f"Строка {n}: нет роли «{title}»")
                node["role"] = role
            out["nodes"][nid] = node
            order.setdefault(t if t != "post" else parent, []).append(nid)
            cur, target, cur_fields = node, node, _shown(t)
            continue
        fm = _LINE.match(line)
        fld = next((f for f in cur_fields if fm and f.label == fm.group(1).strip()), None)
        if not fm or not fld:
            raise md.SpaceError(f"Строка {n}: не понимаю «{line[:60]}»")
        block = None
        if fld.kind in ("list", "long") and not fm.group(2):
            block = []
            while i < len(lines) and re.match(r"^\s*\|", lines[i]):
                block.append(re.sub(r"^\s*\| ?", "", lines[i]))
                i += 1
        target[fld.key] = md.clean_value(fld, _parse_value(fld, fm.group(2), block, n))
    from services.spacelab.bridge import _positions
    for ids in order.values():
        pos = _positions(ids, {x: old[x]["pos"] for x in ids if x in old})
        for x in ids:
            out["nodes"][x]["pos"] = pos[x]
    return md.validate(out)


def _is_field(line: str, fields: list[rg.Field]) -> bool:
    m = _LINE.match(line)
    return bool(m and any(f.label == m.group(1).strip() for f in fields))

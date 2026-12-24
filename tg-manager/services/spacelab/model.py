"""Каноническая модель пространства: узлы со стабильными id, смысловые правки,
сравнение и трёхстороннее слияние по полям. Чистые функции.

Все представления (дерево, граф, карточки, телефон, текст, настройки) читают
эту модель и меняют её только правками `apply`. Второй копии данных нет,
поэтому рассинхронизироваться нечему.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from services import community_i18n as ci
from services.spacelab import registry as rg

MAX_NODES = 400
MAX_OPS = 400
_ID_RE = re.compile(r"^[a-z0-9_:\-]{1,96}$")
_KEY_RE = re.compile(r"^[a-z0-9_]{1,40}$")
# Кто поставил компонент: слова владельца, вывод системы, ИИ, импорт, правка.
WHY_SRC = {"intent": "по вашему описанию", "derived": "добавлено системой", "ai": "предложил ИИ",
           "import": "из сообщества", "owner": "добавили вы", "advisor": "по совету"}


class SpaceError(ValueError):
    """Правка или модель неверны; текст — по-русски для экрана."""


def clean_value(f: rg.Field, v: Any) -> Any:
    if f.kind == "bool":
        return bool(v)
    if f.kind == "int":
        try:
            return max(0, min(int(v or 0), f.limit))
        except (TypeError, ValueError, OverflowError):
            raise SpaceError(f"«{f.label}»: нужно число") from None
    if f.kind == "list":
        if isinstance(v, str):
            v = v.splitlines()
        if not isinstance(v, (list, tuple)):
            raise SpaceError(f"«{f.label}»: нужен список")
        return [str(x).strip()[:f.limit] for x in v if str(x).strip()][:200]
    s = str(v if v is not None else "").replace("\x00", "").replace("\r\n", "\n").strip()
    if f.kind == "enum":
        if s not in {o[0] for o in f.options}:
            raise SpaceError(f"«{f.label}»: нет такого варианта")
        return s
    if len(s) > f.limit:
        raise SpaceError(f"«{f.label}»: длиннее {f.limit} знаков")
    return " ".join(s.split()) if f.kind == "text" else s


def _clean_why(w: Any) -> dict[str, str]:
    if not isinstance(w, dict) or w.get("src") not in WHY_SRC:
        return {"src": "owner", "text": ""}
    return {"src": w["src"], "text": str(w.get("text") or "")[:300]}


def make_node(node_type: str, *, key: str = "", parent: str = "", pos: float = 0.0,
              why: dict[str, str] | None = None, **fields: Any) -> dict[str, Any]:
    if node_type not in rg.TYPES:
        raise SpaceError("Неизвестный вид компонента")
    out: dict[str, Any] = {"type": node_type, "key": key, "parent": parent}
    try:
        out["pos"] = float(pos)
    except (TypeError, ValueError):
        raise SpaceError("Порядок компонента — не число") from None
    if out["pos"] != out["pos"] or abs(out["pos"]) > 1e9:
        raise SpaceError("Порядок компонента вне пределов")
    for f in rg.TYPES[node_type]["fields"]:
        out[f.key] = clean_value(f, fields[f.key]) if f.key in fields else copy.copy(f.default)
    out["why"] = _clean_why(why)
    return out


def blank(kind: str = "community", title: str = "") -> dict[str, Any]:
    if kind not in rg.KINDS:
        raise SpaceError("Неизвестный вид проекта")
    meta = {k: f.default for k, f in rg.META_FIELDS.items()}
    meta["title"] = title[:128]
    nodes = {t: make_node(t) for t in rg.KIND_TYPES[kind] if rg.TYPES[t]["single"]}
    return {"v": 1, "kind": kind, "meta": meta, "nodes": nodes}


def children(space: dict[str, Any], node_type: str, parent: str | None = None) -> list[tuple[str, dict[str, Any]]]:
    """Узлы вида в порядке показа. При равном порядке — по id, чтобы он был одинаков везде."""
    rows = [(i, n) for i, n in space["nodes"].items()
            if n["type"] == node_type and (parent is None or n["parent"] == parent)]
    return sorted(rows, key=lambda x: (x[1]["pos"], x[0]))


def next_pos(space: dict[str, Any], node_type: str, parent: str = "") -> float:
    rows = children(space, node_type, parent)
    return (rows[-1][1]["pos"] + 1.0) if rows else 1.0


def node_title(space: dict[str, Any], nid: str) -> str:
    n = space["nodes"].get(nid)
    if not n:
        return nid
    if n["type"] == "persona":
        p = rg.PERSONAS[n["role"]]
        return f"{p.emoji} {p.title}"
    if n["type"] == "tile":
        return n["label"] or n["ref"]
    if rg.TYPES[n["type"]]["single"]:
        return rg.TYPES[n["type"]]["title"]
    return f"{n.get('emoji') or ''} {n.get('title') or n['key']}".strip()


def validate(raw: Any) -> dict[str, Any]:
    """Проверить форму модели целиком — единственная дверь перед записью."""
    if not isinstance(raw, dict) or raw.get("kind") not in rg.KINDS or not isinstance(raw.get("nodes"), dict):
        raise SpaceError("Это не проект пространства")
    kind = raw["kind"]
    if len(raw["nodes"]) > MAX_NODES:
        raise SpaceError(f"В проекте больше {MAX_NODES} компонентов")
    meta_in = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    meta = {k: clean_value(f, meta_in.get(k, f.default)) for k, f in rg.META_FIELDS.items()}
    meta["lang"] = ci.norm_lang(meta["lang"], ci.DEFAULT_LANG)
    nodes: dict[str, Any] = {}
    for nid, n in raw["nodes"].items():
        if not isinstance(nid, str) or not _ID_RE.match(nid) or not isinstance(n, dict):
            raise SpaceError("Неверный идентификатор компонента")
        t = n.get("type")
        if t not in rg.KIND_TYPES[kind]:
            raise SpaceError("Такой компонент сюда не подходит")
        fields = {f.key: n[f.key] for f in rg.TYPES[t]["fields"] if f.key in n}
        nodes[nid] = make_node(t, key=str(n.get("key") or ""), parent=str(n.get("parent") or ""),
                               pos=n.get("pos") or 0, why=n.get("why"), **fields)
    seen: set[tuple[str, str, str]] = set()
    for nid, n in nodes.items():
        spec = rg.TYPES[n["type"]]
        if spec["single"]:
            if nid != n["type"]:
                raise SpaceError(f"«{spec['title']}» в проекте может быть только одна")
            continue
        if not _KEY_RE.match(n["key"]):
            raise SpaceError(f"{spec['title']}: ключ — только латиница, цифры и _")
        mark = (n["type"], n["parent"], n["key"])
        if mark in seen:
            raise SpaceError(f"{spec['title']} «{n['key']}» повторяется")
        seen.add(mark)
        want = spec.get("parent")
        if want and nodes.get(n["parent"], {}).get("type") != want:
            raise SpaceError(f"{spec['title']} «{n.get('title') or n['key']}» потерял свой раздел")
        if not want and n["parent"]:
            raise SpaceError(f"{spec['title']} не может лежать внутри другого компонента")
    for t in rg.KIND_TYPES[kind]:
        if rg.TYPES[t]["single"] and t not in nodes:
            nodes[t] = make_node(t)
    return {"v": 1, "kind": kind, "meta": meta, "nodes": nodes}


def digest(space: dict[str, Any]) -> str:
    raw = json.dumps(space, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


# ── Правки ──────────────────────────────────────────────────────────────────

def apply(space: dict[str, Any], ops: Any) -> dict[str, Any]:
    """Применить правки и вернуть НОВУЮ модель; исходная не меняется.

    set {id, field, value} · add {id, node} · del {id} (вместе с вложенными) ·
    meta {field, value}. Неверная правка отменяет весь набор."""
    if not isinstance(ops, list) or len(ops) > MAX_OPS:
        raise SpaceError("Правки переданы неверно")
    out = copy.deepcopy(space)
    nodes = out["nodes"]
    for op in ops:
        if not isinstance(op, dict):
            raise SpaceError("Правка — не объект")
        kind, nid = op.get("op"), str(op.get("id") or "")
        if kind == "meta":
            f = rg.META_FIELDS.get(str(op.get("field")))
            if not f:
                raise SpaceError("Нет такого поля проекта")
            out["meta"][f.key] = clean_value(f, op.get("value"))
        elif kind == "add":
            if nid in nodes:
                raise SpaceError("Такой компонент уже есть")
            if not isinstance(op.get("node"), dict):
                raise SpaceError("Компонент не описан")
            nodes[nid] = op["node"]
        elif kind == "del":
            if nid not in nodes:
                raise SpaceError("Компонент уже удалён")
            if rg.TYPES[nodes[nid]["type"]]["single"]:
                raise SpaceError("Этот компонент нельзя удалить, его можно только выключить")
            for x in [i for i, n in nodes.items() if n["parent"] == nid]:
                del nodes[x]
            del nodes[nid]
        elif kind == "set":
            n = nodes.get(nid)
            if not n:
                raise SpaceError("Компонент уже удалён — обновите проект")
            key = str(op.get("field"))
            if key == "pos":
                n["pos"] = op.get("value")
            elif key == "parent":
                n["parent"] = str(op.get("value") or "")
            elif key == "why":
                n["why"] = _clean_why(op.get("value"))
            else:
                f = rg.field_of(n["type"], key)
                if not f:
                    raise SpaceError("Нет такого поля у компонента")
                n[key] = clean_value(f, op.get("value"))
        else:
            raise SpaceError("Неизвестная правка")
    return validate(out)


def _keys(n: dict[str, Any]) -> list[str]:
    return [k for k in n if k not in ("type", "key")]


def diff(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    """Наименьший набор правок a → b: apply(a, diff(a, b)) == b."""
    ops: list[dict[str, Any]] = []
    for k in rg.META_FIELDS:
        if a["meta"][k] != b["meta"][k]:
            ops.append({"op": "meta", "field": k, "value": b["meta"][k]})
    na, nb = a["nodes"], b["nodes"]
    added = [i for i in nb if i not in na]
    # Раздел раньше его материалов; перенос — раньше удаления старого раздела.
    for i in sorted(added, key=lambda x: (bool(nb[x]["parent"]), nb[x]["pos"], x)):
        ops.append({"op": "add", "id": i, "node": copy.deepcopy(nb[i])})
    for i in nb:
        if i in na:
            ops += [{"op": "set", "id": i, "field": k, "value": nb[i][k]}
                    for k in _keys(nb[i]) if na[i].get(k) != nb[i][k]]
    gone = {i for i in na if i not in nb}
    ops += [{"op": "del", "id": i} for i in na if i in gone and na[i]["parent"] not in gone]
    return ops


def describe(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, str]]:
    """Разница словами — для истории и предпросмотра."""
    def show(v: Any) -> str:
        if isinstance(v, bool):
            return "да" if v else "нет"
        s = "; ".join(map(str, v)) if isinstance(v, list) else str(v)
        return s if len(s) <= 90 else s[:87] + "…"

    out = []
    for op in diff(a, b):
        if op["op"] == "meta":
            f = rg.META_FIELDS[op["field"]]
            out.append({"kind": "set", "text": f"{f.label}: {show(a['meta'][f.key]) or '—'} → {show(op['value']) or '—'}"})
        elif op["op"] == "add":
            out.append({"kind": "add", "text": f"{rg.TYPES[op['node']['type']]['title']}: {node_title(b, op['id'])}"})
        elif op["op"] == "del":
            out.append({"kind": "del", "id": op["id"], "text": f"{rg.TYPES[a['nodes'][op['id']]['type']]['title']}: {node_title(a, op['id'])}"})
        elif op["field"] == "pos":
            out.append({"kind": "move", "text": f"{node_title(b, op['id'])}: другое место в списке"})
        elif op["field"] == "parent":
            out.append({"kind": "move", "text": f"{node_title(b, op['id'])}: перенесён в «{node_title(b, op['value'])}»"})
        elif op["field"] != "why":
            n = b["nodes"][op["id"]]
            f = rg.field_of(n["type"], op["field"])
            assert f is not None
            opts = dict(f.options)
            old, new = a["nodes"][op["id"]].get(f.key), op["value"]
            if opts:
                old, new = opts.get(old, old), opts.get(new, new)
            out.append({"kind": "set", "text": f"{node_title(b, op['id'])} · {f.label}: {show(old) or '—'} → {show(new) or '—'}"})
    return out


# ── Слияние ─────────────────────────────────────────────────────────────────

def merge(base: dict[str, Any], ours: dict[str, Any], theirs: dict[str, Any],
          choose: dict[str, str] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Свести две правки одной основы ПО ПОЛЯМ компонентов.

    Конфликт — только когда обе стороны по-разному изменили одно поле или одна
    удалила компонент, который другая правила. `choose` — решения владельца:
    {ключ конфликта: 'ours' | 'theirs'}; нерешённый остаётся в списке, а в
    модели стоит наша сторона. Слияние не выбирает молча."""
    choose = choose or {}
    conflicts: list[dict[str, Any]] = []

    def pick(ref: str, label: str, b: Any, o: Any, t: Any) -> Any:
        if o == t or t == b:
            return o
        if o == b:
            return t
        side = choose.get(ref)
        if side == "theirs":
            return t
        if side != "ours":
            conflicts.append({"ref": ref, "label": label, "base": b, "ours": o, "theirs": t})
        return o

    out = {"v": 1, "kind": ours["kind"], "meta": {}, "nodes": {}}
    for k, f in rg.META_FIELDS.items():
        out["meta"][k] = pick(f"meta.{k}", f.label, base["meta"][k], ours["meta"][k], theirs["meta"][k])
    nb, no, nt = base["nodes"], ours["nodes"], theirs["nodes"]
    for i in list(no) + [x for x in nt if x not in no]:
        b, o, t = nb.get(i), no.get(i), nt.get(i)
        side_space = ours if o else theirs
        name = node_title(side_space, i)
        if o and t:
            if o["type"] != t["type"]:
                raise SpaceError("Версии несовместимы: под одним именем разные компоненты")
            n = {"type": o["type"], "key": o["key"]}
            for k in _keys(o):
                f = rg.field_of(o["type"], k)
                if k == "why":            # происхождение — пояснение, спорить о нём незачем
                    n[k] = o[k]
                    continue
                label = f"{name} · {f.label if f else 'место' if k == 'pos' else 'раздел'}"
                n[k] = pick(f"{i}.{k}", label, (b or {}).get(k), o[k], t[k])
            out["nodes"][i] = n
        elif b is None:
            out["nodes"][i] = copy.deepcopy(o or t)
        else:
            left = o or t
            if left != b:                 # одна сторона удалила, другая правила
                if _del_choice(choose, conflicts, i, name, bool(o)):
                    out["nodes"][i] = copy.deepcopy(left)
    # Материал, чей раздел удалён другой стороной, не теряем молча.
    for i, n in list(out["nodes"].items()):
        if n["parent"] and n["parent"] not in out["nodes"]:
            src = no.get(n["parent"]) or nt.get(n["parent"])
            if not src:
                del out["nodes"][i]
                continue
            ref = n["parent"]
            side = choose.get(f"{ref}.*")
            keep = side is None or (side == "ours") == (ref in no)
            if side is None and not any(c["ref"] == f"{ref}.*" for c in conflicts):
                conflicts.append({"ref": f"{ref}.*", "base": "есть",
                                  "label": f"{node_title(ours if ref in no else theirs, ref)}: удалён, но в нём появились правки",
                                  "ours": "оставить" if ref in no else "удалить",
                                  "theirs": "оставить" if ref in nt else "удалить"})
            if keep:
                out["nodes"][ref] = copy.deepcopy(src)
            else:
                del out["nodes"][i]
    return validate(out), conflicts


def _del_choice(choose: dict[str, str], conflicts: list[dict[str, Any]], nid: str, name: str, ours_has: bool) -> bool:
    """Удаление против правки: решает владелец, до решения компонент остаётся."""
    side = choose.get(f"{nid}.*")
    if side in ("ours", "theirs"):
        return (side == "ours") == ours_has
    conflicts.append({"ref": f"{nid}.*", "label": f"{name}: изменён в одной версии и удалён в другой", "base": "есть",
                      "ours": "оставить" if ours_has else "удалить",
                      "theirs": "удалить" if ours_has else "оставить"})
    return True

"""Проект сети: проверка, наследование настроек, раскрытие в ресурсы.

Настройка ресурса складывается слоями, от общего к частному:

    проект → компонент → страна → регион → город → сам ресурс

На каждом географическом уровне исключение можно задать для всех компонентов
(`country:ru`) или для одного (`country:ru#news`); второе сильнее. Для каждого
значения запоминается слой, который его дал, — иначе на вопрос «почему канал
называется так» ответить нечем.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass
from typing import Any

SCHEMA = 1
MAX_RESOURCES = 500
MAX_PLACES = 500
MAX_COMPONENTS = 12
MAX_ROLES = 12
MAX_OVERRIDES = 1000
KINDS = {"channel": "Канал", "group": "Группа", "bot": "Бот"}
RIGHTS = {"creator": "создатель", "admin": "администратор"}

# Настройка → предел длины. Всё, что здесь перечислено, доходит до исполнителя
# (цели и план Global Presence) или до сверки модели; декоративных полей нет.
TEXT_SETTINGS = {
    "name": 256, "username": 128, "about": 1000, "first_post": 4000,
    "language": 16, "timezone": 64, "role": 40, "right": 16,
}
SETTINGS = (*TEXT_SETTINGS, "account")
SETTING_RU = {
    "name": "Название", "username": "Адрес @", "about": "Описание",
    "first_post": "Первый пост", "language": "Язык", "timezone": "Часовой пояс",
    "role": "Кто создаёт", "right": "Нужные права", "account": "Аккаунт",
}
LAWS = {
    "max_per_account": (1, MAX_RESOURCES), "max_share": (1, 100),
    "min_accounts": (1, 100), "fresh_days": (1, 365),
}
_KEY = re.compile(r"[a-z0-9_-]{1,40}")
_PLACE_ID = re.compile(r"[\w:.-]{1,80}")


class DesignError(ValueError):
    """Проект нельзя сохранить: причина — текстом для владельца."""


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _text(value: Any, limit: int, what: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise DesignError(f"{what}: нужен текст")
    value = value.replace("\x00", "").strip()
    if len(value) > limit:
        raise DesignError(f"{what}: не длиннее {limit} знаков")
    return value


def _key(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise DesignError(f"{what}: допустимы латиница, цифры, «_» и «-»")
    return value


def _mapping(value: Any, what: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise DesignError(f"{what}: неверный формат")
    return value


def _rows(value: Any, limit: int, what: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise DesignError(f"{what}: нужен список")
    if len(value) > limit:
        raise DesignError(f"{what}: не больше {limit}")
    return value


def _account_id(value: Any) -> int:
    if type(value) not in (int, str) or not str(value).isascii() or not str(value).isdigit():
        raise DesignError("Не удалось прочитать выбранный аккаунт")
    number = int(value)
    if not 0 < number < 2**31:
        raise DesignError("Не удалось прочитать выбранный аккаунт")
    return number


def _settings(raw: Any, what: str) -> dict:
    out: dict[str, Any] = {}
    for key, value in _mapping(raw, what).items():
        if key not in SETTINGS:
            raise DesignError(f"{what}: неизвестная настройка «{str(key)[:40]}»")
        if key == "account":
            if value not in (None, ""):
                out[key] = _account_id(value)
            continue
        # Пустая строка — осмысленное исключение («здесь без адреса»), поэтому
        # она сохраняется. «Наследовать» — это отсутствие ключа.
        out[key] = _text(value, TEXT_SETTINGS[key], f"{what}, «{SETTING_RU[key]}»")
    if out.get("right") and out["right"] not in RIGHTS:
        raise DesignError(f"{what}: права — создатель или администратор")
    return out


def country_of(place: dict) -> str:
    """Код страны, а у города из списка, где кода нет, — её название."""
    return (place["country_code"] or place["country"] or "-").replace("#", " ")


def country_address(place: dict) -> str:
    return "country:" + country_of(place)


def region_address(place: dict) -> str:
    return f"region:{country_of(place)}/{(place['region'] or '-').replace('#', ' ')}"


def city_address(place: dict) -> str:
    return "city:" + place["id"]


def resource_address(place_id: str, component: str) -> str:
    return f"res:{place_id}/{component}"


def _unique(items: list[dict], field: str, what: str) -> None:
    seen = set()
    for item in items:
        if item[field] in seen:
            raise DesignError(f"{what} «{item[field]}» повторяется")
        seen.add(item[field])


def normalize(raw: Any) -> dict:
    """Проверить проект с экрана и привести к одной записи (отпечаток стабилен)."""
    raw = _mapping(raw, "Проект")
    roles = []
    for row in _rows(raw.get("roles"), MAX_ROLES, "Роли"):
        accounts = row.get("accounts") or []
        if not isinstance(accounts, list) or len(accounts) > 500:
            raise DesignError("Роль: не больше 500 аккаунтов")
        key = _key(row.get("key"), "Ключ роли")
        roles.append({"key": key, "title": _text(row.get("title"), 80, "Роль") or key,
                      "accounts": sorted({_account_id(a) for a in accounts})})
    _unique(roles, "key", "Роль")

    components = []
    for row in _rows(raw.get("components"), MAX_COMPONENTS, "Компоненты"):
        if row.get("kind") not in KINDS:
            raise DesignError("Компонент: канал, группа или бот")
        needs = row.get("needs") or []
        if not isinstance(needs, list):
            raise DesignError("Зависимости компонента: нужен список")
        key = _key(row.get("key"), "Ключ компонента")
        components.append({
            "key": key, "kind": row["kind"],
            "title": _text(row.get("title"), 80, "Компонент") or KINDS[row["kind"]],
            "needs": sorted({_key(n, "Зависимость") for n in needs}),
            "settings": _settings(row.get("settings"), f"Компонент «{key}»"),
        })
    _unique(components, "key", "Компонент")
    component_order(components)

    places = []
    for row in _rows(raw.get("places"), MAX_PLACES, "Города"):
        place_id = row.get("id")
        if not isinstance(place_id, str) or not _PLACE_ID.fullmatch(place_id):
            raise DesignError("Город без корректного идентификатора: добавьте его заново")
        place = {"id": place_id}
        for field in ("city", "city_native", "city_slug", "country", "country_code",
                      "region", "language", "timezone"):
            place[field] = _text(row.get(field), 120, "Город")
        place["country_code"] = place["country_code"].lower()
        if not place["city"]:
            raise DesignError("У города нет названия")
        places.append(place)
    _unique(places, "id", "Город")
    places.sort(key=lambda p: (p["country_code"], p["region"], p["city"], p["id"]))
    if len(places) * len(components) > MAX_RESOURCES:
        raise DesignError(f"В проекте не больше {MAX_RESOURCES} ресурсов: городов {len(places)} × "
                          f"компонентов {len(components)} = {len(places) * len(components)}")

    component_keys = {c["key"] for c in components}
    nodes = {a(p) for p in places for a in (country_address, region_address, city_address)}
    resources = {resource_address(p["id"], c) for p in places for c in component_keys}
    overrides = {}
    source = _mapping(raw.get("overrides"), "Исключения")
    if len(source) > MAX_OVERRIDES:
        raise DesignError(f"Исключений не больше {MAX_OVERRIDES}")
    for address, row in source.items():
        node, _, component = str(address).partition("#")
        # Город или компонент убрали из проекта — его исключения уходят вместе с
        # ним: висящая запись позже молча применилась бы к вернувшемуся городу.
        if not (address in resources or node in nodes and (not component or component in component_keys)):
            continue
        row = _mapping(row, "Исключение")
        item: dict[str, Any] = {}
        settings = _settings(row.get("settings"), "Исключение")
        if settings:
            item["settings"] = settings
        if type(row.get("skip")) is bool:
            item["skip"] = row["skip"]
        if item:
            overrides[address] = item

    laws = {}
    for key, value in _mapping(raw.get("laws"), "Правила сети").items():
        if key not in LAWS:
            raise DesignError("Неизвестное правило сети")
        if value in (None, ""):
            continue
        low, high = LAWS[key]
        if type(value) is not int or not low <= value <= high:
            raise DesignError(f"Правило сети: число от {low} до {high}")
        laws[key] = value

    design = {"schema": SCHEMA, "defaults": _settings(raw.get("defaults"), "Общие настройки"),
              "roles": roles, "components": components, "places": places,
              "overrides": overrides, "laws": laws}
    role_keys = {r["key"] for r in roles}
    layers = [design["defaults"], *(c["settings"] for c in components),
              *(o.get("settings", {}) for o in overrides.values())]
    for layer in layers:
        if layer.get("role") and layer["role"] not in role_keys:
            raise DesignError(f"Роль «{layer['role']}» не описана в проекте")
    return design


def component_order(components: list[dict]) -> list[str]:
    """Ключи компонентов так, что зависимость идёт раньше зависимого."""
    needs = {c["key"]: set(c["needs"]) for c in components}
    for key, wanted in needs.items():
        if key in wanted or wanted - needs.keys():
            raise DesignError(f"Компонент «{key}» зависит от несуществующего или от самого себя")
    order: list[str] = []
    while len(order) < len(needs):
        free = [c["key"] for c in components
                if c["key"] not in order and needs[c["key"]] <= set(order)]
        if not free:
            raise DesignError("Компоненты зависят друг от друга по кругу")
        order.extend(free)
    return order


@dataclass(frozen=True)
class Resource:
    address: str
    place: dict
    component: str
    kind: str
    title: str
    needs: tuple[str, ...]
    settings: dict
    origin: dict          # настройка → адрес слоя, который её дал
    name: str
    username: str         # '' — без адреса
    username_wanted: bool  # адрес задан шаблоном, но мог не получиться
    about: str
    first_post: str


def _username(raw: str | None, bot: bool) -> str:
    """Годный адрес берётся как есть, негодный приводится к правилам Telegram."""
    from services.presence_planner import fit_username
    from services.username_engine import is_valid_username

    if raw and is_valid_username(raw) and (not bot or raw.endswith("bot")):
        return raw
    return fit_username(raw, bot=bot, taken=set(), numbered=False) or ""


def _render(place: dict, index: int, component: str, kind: str, settings: dict) -> dict:
    from services.infra_generator import render_text
    from services.presence_planner import plan_target

    geo = {**place, "language": settings.get("language") or place["language"],
           "timezone": settings.get("timezone") or place["timezone"], "index": index}
    name, raw = plan_target(geo, index, settings.get("name") or "", settings.get("username") or None)
    seed = random.Random(digest([place["id"], component, "about"]))
    return {
        "name": (name or "").strip(),
        "username": _username(raw, kind == "bot"),
        "username_wanted": bool((settings.get("username") or "").strip()),
        "about": render_text(settings.get("about") or "", geo, seed).strip()[:255],
        "first_post": settings.get("first_post") or "",
    }


def layers_for(design: dict, place: dict, component: dict) -> list[tuple[str, dict]]:
    """Слои настроек ресурса от общего к частному: (адрес слоя, исключение)."""
    key, overrides = component["key"], design["overrides"]
    out = [("project", {"settings": design["defaults"]}),
           (f"component:{key}", {"settings": component["settings"]})]
    for address in (country_address(place), region_address(place), city_address(place)):
        out += [(a, overrides[a]) for a in (address, f"{address}#{key}") if a in overrides]
    own = resource_address(place["id"], key)
    if own in overrides:
        out.append((own, overrides[own]))
    return out


def expand(design: dict) -> list[Resource]:
    """Все ресурсы проекта с готовыми именами. Порядок стабилен."""
    by_key = {c["key"]: c for c in design["components"]}
    order = component_order(design["components"])
    index = {c["key"]: i for i, c in enumerate(design["components"], 1)}
    out = []
    for place in design["places"]:
        for key in order:
            component = by_key[key]
            settings: dict[str, Any] = {}
            origin: dict[str, str] = {}
            skip = False
            for address, layer in layers_for(design, place, component):
                for name, value in layer.get("settings", {}).items():
                    settings[name], origin[name] = value, address
                skip = layer.get("skip", skip)
            if skip:
                continue
            for name in ("language", "timezone"):
                if not settings.get(name):
                    settings[name], origin[name] = place[name], "catalog"
            out.append(Resource(
                resource_address(place["id"], key), place, key, component["kind"], component["title"],
                tuple(resource_address(place["id"], n) for n in component["needs"]),
                settings, origin, **_render(place, index[key], key, component["kind"], settings),
            ))
    return out


def fresh_days(design: dict) -> int:
    return design["laws"].get("fresh_days", 14)


def diff(old: dict, new: dict) -> dict:
    """Что изменится для РЕСУРСОВ между двумя версиями, а не какие поля правили."""
    before = {r.address: r for r in expand(old)}
    after = {r.address: r for r in expand(new)}

    def brief(r: Resource) -> dict:
        return {"address": r.address, "title": r.name or r.title, "city": r.place["city_native"] or r.place["city"]}

    changed = []
    for address in after:
        if address not in before:
            continue
        a, b = before[address], after[address]
        fields = [{"field": label, "was": x, "now": y} for label, x, y in (
            ("Название", a.name, b.name), ("Адрес @", a.username, b.username),
            ("Описание", a.about, b.about), ("Первый пост", a.first_post, b.first_post),
            *((SETTING_RU[k], str(a.settings.get(k) or ""), str(b.settings.get(k) or ""))
              for k in ("language", "timezone", "role", "right", "account")),
        ) if x != y]
        if fields:
            changed.append({**brief(b), "fields": fields})
    return {
        "added": [brief(r) for a, r in after.items() if a not in before],
        "removed": [brief(r) for a, r in before.items() if a not in after],
        "changed": changed,
        "rules_changed": old["laws"] != new["laws"] or old["roles"] != new["roles"],
    }

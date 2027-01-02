"""Конфигурация ресурса: поля, слои наследования и проверка совместимости.

Слои идут от общего к частному: умолчания вида → профиль → задание на создание → сам ресурс.
Слой хранит ТОЛЬКО то, что в нём задано. Отсутствующее поле наследуется, поэтому частичное сохранение
не может стереть остальное. Для каждого итогового значения известно, из какого слоя оно пришло.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable

KINDS = ("channel", "group", "bot")
PURPOSES = {"publish": "Публикации для читателей", "community": "Общение участников",
            "service": "Бот-сервис", "archive": "Хранение без публикаций"}
LANGUAGES = {"ru": "Русский", "uk": "Украинский", "en": "Английский", "de": "Немецкий",
             "es": "Испанский", "tr": "Турецкий"}
PRESETS = {"slow": "Медленный", "medium": "Средний", "fast": "Быстрый"}
ACTIVITY = {"off": "Выключена", "low": "Низкая", "normal": "Обычная", "high": "Высокая"}

LAYERS = ("default", "profile", "job", "resource")
LAYER_RU = {"default": "Умолчание", "profile": "Профиль", "job": "Задание на создание",
            "resource": "Настройка ресурса"}


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    type: str                      # text | int | bool | enum | list
    kinds: tuple[str, ...] = KINDS
    limit: int = 0                 # предел длины текста или числа строк списка
    low: int = 0
    high: int = 0
    choices: Any = None
    default: Any = None
    observed: bool = False         # значение видно в самом Telegram
    layers: tuple[str, ...] = ("profile", "resource")


_CHAT = ("channel", "group")
FIELDS: dict[str, Field] = {f.key: f for f in (
    Field("purpose", "Назначение", "enum", choices=PURPOSES),
    Field("title", "Название", "text", limit=128, observed=True, layers=("resource",)),
    Field("about", "Описание", "text", limit=512, observed=True, layers=("job", "resource")),
    Field("short_info", "Краткая информация", "text", ("bot",), limit=120, observed=True,
          layers=("job", "resource")),
    Field("public", "Публичный адрес", "bool", _CHAT, observed=True, layers=("job", "resource")),
    Field("username", "Адрес @", "text", _CHAT, limit=32, observed=True, layers=("resource",)),
    Field("avatar", "Аватар", "bool", observed=True, layers=("job", "resource")),
    Field("discussion", "Группа обсуждения", "bool", ("channel",), observed=True, layers=("job", "resource")),
    Field("backup_admin", "Резервный администратор", "bool", _CHAT),
    Field("language", "Язык", "enum", choices=LANGUAGES, default="ru"),
    Field("topic", "Тема", "text", limit=300),
    Field("ai_prompt", "Пожелания к текстам", "text", limit=2000),
    Field("ai_share", "Доля текстов от ИИ, %", "int", low=0, high=100, default=50),
    Field("preset", "Частота публикаций", "enum", choices=PRESETS, default="medium"),
    Field("schedule_days", "Отложенные публикации, дней", "int", _CHAT, low=0, high=60, default=0),
    Field("templates", "Заготовки", "list", limit=300),
    Field("activity", "Живость", "enum", _CHAT, choices=ACTIVITY, default="normal", layers=("profile",)),
)}
_PURPOSE_BY_KIND = {"channel": "publish", "group": "community", "bot": "service"}
_USERNAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")
_TEMPLATE_MAX = 3500


def about_limit(kind: str) -> int:
    return 512 if kind == "bot" else 255


def defaults(kind: str) -> dict:
    out = {f.key: f.default for f in FIELDS.values() if f.default is not None and kind in f.kinds}
    out["purpose"] = _PURPOSE_BY_KIND[kind]
    return out


def clean(values: dict, *, layer: str, kind: str = "") -> tuple[dict, dict[str, str]]:
    """Проверить значения слоя. Ничего не подправляет молча: неверное — это ошибка с причиной.

    None означает «не задано в этом слое» и возвращается как None: вызывающий снимает переопределение.
    """
    out: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for key, raw in values.items():
        f = FIELDS.get(key)
        if f is None or layer not in f.layers:
            errors[key] = "Это поле здесь не задаётся"
            continue
        if raw is None:
            out[key] = None
            continue
        if kind and kind not in f.kinds:
            errors[key] = f"{f.label}: не применяется к этому виду ресурса"
            continue
        value, error = _clean_one(f, raw, kind)
        if error:
            errors[key] = f"{f.label}: {error}"
        else:
            out[key] = value
    return out, errors


def _clean_one(f: Field, raw: Any, kind: str) -> tuple[Any, str]:
    if f.type == "bool":
        return (raw, "") if type(raw) is bool else (None, "ожидается да или нет")
    if f.type == "int":
        if type(raw) is not int:
            return None, "ожидается целое число"
        return (raw, "") if f.low <= raw <= f.high else (None, f"от {f.low} до {f.high}")
    if f.type == "enum":
        return (raw, "") if isinstance(raw, str) and raw in f.choices else (None, "такого варианта нет")
    if f.type == "list":
        if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
            return None, "ожидается список текстов"
        rows = [x.strip() for x in raw if x.strip()]
        if len(rows) > f.limit:
            return None, f"не больше {f.limit}"
        long = next((i for i, x in enumerate(rows, 1) if len(x) > _TEMPLATE_MAX), 0)
        return (None, f"№{long} длиннее {_TEMPLATE_MAX} символов") if long else (rows, "")
    if not isinstance(raw, str):
        return None, "ожидается текст"
    text = raw.strip()
    if f.key == "username":
        text = text.lstrip("@")
        if text and not _USERNAME.fullmatch(text):
            return None, "от 4 до 32 символов: латиница, цифры и _, первой идёт буква"
    limit = about_limit(kind) if f.key == "about" and kind else f.limit
    return (text, "") if len(text) <= limit else (None, f"не длиннее {limit} символов, сейчас {len(text)}")


def apply(base: dict, changes: dict) -> dict:
    """Слой после правки: None снимает поле, остальные ключи не трогаются."""
    out = {**base, **changes}
    return {k: v for k, v in out.items() if v is not None}


def resolve(kind: str, layers: Iterable[tuple[str, dict]]) -> dict[str, dict]:
    """Итоговая конфигурация: {поле: {value, layer, shadowed}}."""
    out: dict[str, dict] = {}
    for name, values in [("default", defaults(kind)), *layers]:
        for key, value in values.items():
            f = FIELDS.get(key)
            if f is None or value is None or kind not in f.kinds:
                continue
            before = out.get(key)
            shadowed = [*before["shadowed"], {"layer": before["layer"], "value": before["value"]}] if before else []
            out[key] = {"value": value, "layer": name, "shadowed": shadowed}
    return out


def values_of(resolved: dict[str, dict]) -> dict:
    return {k: v["value"] for k, v in resolved.items()}


def digest(values: dict) -> str:
    raw = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def conflicts(kind: str, values: dict) -> list[dict]:
    """Настройки, которые не могут выполниться вместе. У каждого — поля и проверяемая правка."""
    out: list[dict] = []

    def add(code: str, fields: tuple[str, ...], text: str, **fix: Any) -> None:
        out.append({"code": code, "fields": list(fields), "text": text, "fix": fix or None})

    v = values
    if v.get("username") and v.get("public") is False:
        add("address_private", ("username", "public"),
            "Адрес задан, но публичный адрес выключен", public=True)
    writes = v.get("purpose") in ("publish", "community") and kind != "bot"
    if writes and v.get("ai_share") == 0 and not v.get("templates"):
        add("no_content", ("ai_share", "templates"),
            "ИИ выключен, заготовок нет: публиковать можно только одобренные черновики")
    if v.get("purpose") == "community" and kind == "channel" and v.get("discussion") is not True:
        add("no_place_to_talk", ("purpose", "discussion"),
            "Для общения в канале нужна группа обсуждения", discussion=True)
    if v.get("purpose") == "service" and kind != "bot":
        add("purpose_kind", ("purpose",), "«Бот-сервис» подходит только боту", purpose=_PURPOSE_BY_KIND[kind])
    if v.get("purpose") == "archive" and v.get("schedule_days"):
        add("archive_posts", ("purpose", "schedule_days"),
            "Ресурс на хранении не публикует, а отложенные публикации включены", schedule_days=0)
    if len(v.get("about") or "") > about_limit(kind):
        add("about_long", ("about",), f"Описание длиннее {about_limit(kind)} символов")
    return out


def describe() -> list[dict]:
    """Описание полей для экрана: подписи и варианты приходят с сервера."""
    return [{"key": f.key, "label": f.label, "type": f.type, "kinds": list(f.kinds), "limit": f.limit,
             "low": f.low, "high": f.high, "choices": f.choices, "layers": list(f.layers)}
            for f in FIELDS.values()]


def show(key: str, value: Any) -> str:
    """Значение поля по-русски — для истории и паспорта."""
    f = FIELDS.get(key)
    if value is None:
        return "не задано"
    if isinstance(value, bool):
        return "да" if value else "нет"
    if f and f.type == "enum":
        return f.choices.get(value, str(value))
    if f and f.type == "list":
        return f"{len(value)} шт." if value else "пусто"
    return str(value) if str(value) else "пусто"

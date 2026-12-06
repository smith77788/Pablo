"""Offline @username format contract. No availability checks or fallback names."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import re

from services.username_engine import is_valid_username

_PART = re.compile(r"([A-Za-z0-9_]+)|\{\{(CITY_SLUG|COUNTRY_CODE|INDEX)(?::0([1-9]))?\}\}")
_VALUE = re.compile(r"[A-Za-z0-9_]+")


class UsernameFormatError(ValueError):
    def __init__(self, code: str, message: str, *, row: int | None = None,
                 other_row: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.row = row
        self.other_row = other_row


def compile_exact_username(pattern: str) -> tuple[tuple[str, str | None, int], ...]:
    """Parse literal ASCII and the explicitly supported placeholder tokens."""
    if not isinstance(pattern, str) or len(pattern) > 128:
        raise UsernameFormatError("template", "Шаблон @ должен содержать не более 128 символов")
    mask = pattern.strip().removeprefix("@")
    if not mask:
        raise UsernameFormatError("template", "Укажите точный шаблон @")
    i = 0
    chunks = []
    while i < len(mask):
        token = _PART.match(mask, i)
        if not token or (token[3] and token[2] != "INDEX"):
            raise UsernameFormatError("template",
                                      "Допустимы латиница, цифры, _ и поля {{CITY_SLUG}}, {{COUNTRY_CODE}}, {{INDEX}}")
        chunks.append((token[1] or "", token[2], int(token[3] or 0)))
        i = token.end()
    return tuple(chunks)


def exact_username_plan(pattern: str, rows: Iterable[Mapping[str, str | int]], *,
                        for_bot: bool = False) -> list[str]:
    """Render exactly, reject missing fields and case-insensitive in-plan collisions."""
    parts = compile_exact_username(pattern)
    out: list[str] = []
    used: dict[str, int] = {}
    for i, values in enumerate(rows, start=1):
        def fail(kind, text):
            return UsernameFormatError(kind, f"Строка {i}: {text}", row=i)

        rendered = []
        for literal, key, width in parts:
            if key is None:
                rendered.append(literal)
                continue
            value = values.get(key)
            if key == "INDEX":
                if type(value) is not int or value < 1 or value >= 10**32:
                    raise fail("field", "нет корректного положительного индекса")
                rendered.append(str(value).zfill(width))
                continue
            if not isinstance(value, str) or not _VALUE.fullmatch(value):
                raise fail("field", f"не задано подходящее значение для {{{{{key}}}}}")
            rendered.append(value)

        name = "".join(rendered)
        folded = name.lower()
        if not is_valid_username(folded):
            raise fail("invalid", "@ должен содержать 5–32 символа, начинаться с латинской буквы и заканчиваться буквой или цифрой; без __")
        if for_bot and not folded.endswith("bot"):
            raise fail("bot_suffix", "для бота шаблон должен явно заканчиваться на bot")
        previous = used.get(folded)
        if previous is not None:
            raise UsernameFormatError("duplicate",
                                      f"Строки {previous} и {i} образуют одинаковый @. Уточните шаблон.",
                                      row=i, other_row=previous)
        used[folded] = i
        out.append(name)
    return out

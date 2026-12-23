"""Ссылка или имя чата из того, что вставил человек, — без отказа «Неверный формат».

ЗАЧЕМ. Боты принимали только `@name` или `https://t.me/...` и отклоняли
весь список из-за одной строки вида `t.me/name` или просто `name`. Человек
переписывал то, что система может понять сама. Здесь — один разбор для всех
входов: публичное имя (`@name`, `name`, `t.me/name`, `https://t.me/s/name/12`),
приглашение (`t.me/+hash`, `t.me/joinchat/hash`) и числовой ID.

Модуль ЧИСТЫЙ.
"""
from __future__ import annotations

import re

from services.ad_intelligence import channel_username_from

_INVITE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.(?:me|dog)/(?:\+|joinchat/)([\w-]{8,})",
    re.I)
_NUMERIC = re.compile(r"^-?\d{5,}$")


def public_username(text) -> str:
    """Публичное имя без «@» или пустая строка."""
    return channel_username_from(text)


def join_ref(text) -> str | None:
    """Ссылка для вступления: «@name», «https://t.me/+hash» или ID. None — не понять."""
    s = str(text or "").strip()
    if not s:
        return None
    m = _INVITE.match(s)
    if m:
        return "https://t.me/+" + m.group(1)
    if _NUMERIC.match(s):
        return s
    name = channel_username_from(s)
    return "@" + name if name else None


def chat_ref(text) -> "str | int | None":
    """Чат для отправки сообщения: числовой ID (int) или «@name». None — не понять."""
    s = str(text or "").strip()
    if s.lstrip("-").isdigit():
        return int(s)
    name = channel_username_from(s)
    return "@" + name if name else None


def split_refs(lines) -> tuple[list[str], list[str]]:
    """(понятые ссылки без повторов, строки, которые понять нельзя)."""
    ok: list[str] = []
    bad: list[str] = []
    for ln in lines:
        ref = join_ref(ln)
        if ref is None:
            bad.append(str(ln))
        elif ref not in ok:
            ok.append(ref)
    return ok, bad

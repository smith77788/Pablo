"""Основные ручки мини-аппа говорят причину сбоя, а не «Повторите позже»
(A6, пачка 8).

services/mini_app_api.py — самый большой модуль ручек: каталог, CRM,
рассылки, аналитика, аккаунты. Его ветки исключений теперь, как и в мастерах
(пачки 1–7), отвечают через services/owner_reason: понятный сбой — русской
причиной с кодом, неизвестное — фразой экрана или общей.
"""
from __future__ import annotations

import inspect

from services import mini_app_api


def test_no_exception_branch_answers_the_bare_generic_error():
    src = inspect.getsource(mini_app_api)
    lines = src.splitlines()
    bare = []
    for i, ln in enumerate(lines):
        if "except Exception" not in ln:
            continue
        ind = len(ln) - len(ln.lstrip())
        for j, nxt in enumerate(lines[i + 1:i + 12], i + 2):
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= ind:
                break
            if "return _err(_INTERNAL_ERROR, 500)" in nxt:
                bare.append(j)
    assert not bare, bare
    assert src.count("_owner_reason.response(") >= 130

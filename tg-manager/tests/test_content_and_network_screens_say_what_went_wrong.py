"""Экраны контента, сетей, воронок, присутствия, роста и сценариев говорят
причину сбоя, а не «Повторите позже» (A6, пачка 6).

Как и мастера ботов (пачка 5): понятный сбой — такая запись уже есть, текст
длиннее поля, связанная запись удалена, база не ответила — приходит русской
причиной с кодом через services/owner_reason; неизвестное оставляет фразу
экрана («Не удалось удалить воронку») или общую.
"""
from __future__ import annotations

import inspect

import pytest

from services import (
    mini_app_content, mini_app_funnels, mini_app_growth, mini_app_networks,
    mini_app_presence, mini_app_workflows, mini_app_workspace,
)

MODS = (mini_app_content, mini_app_funnels, mini_app_growth, mini_app_networks,
        mini_app_presence, mini_app_workflows, mini_app_workspace)


@pytest.mark.parametrize("mod", MODS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_an_exception_comes_back_with_its_reason(mod):
    src = inspect.getsource(mod)
    assert "_owner_reason.response(" in src
    lines = src.splitlines()
    for i, ln in enumerate(lines):
        if "except Exception" not in ln:
            continue
        # Ответ внутри ветки исключения — не голая общая фраза.
        for nxt in lines[i + 1:i + 12]:
            if nxt.strip().startswith("return _err(") and ", 500)" in nxt:
                assert "_INTERNAL_ERROR" not in nxt, (mod.__name__, i + 1)
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= len(ln) - len(ln.lstrip()):
                break


def test_the_screen_phrase_stays_for_an_unknown_failure():
    src = inspect.getsource(mini_app_funnels)
    assert 'fallback="Не удалось удалить воронку"' in src
    assert 'fallback="Не удалось сдвинуть шаг"' in src

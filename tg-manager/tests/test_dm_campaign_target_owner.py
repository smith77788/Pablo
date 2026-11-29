"""Выбор бота для ЛС-кампании проверяет владельца (регресс).

Было: кнопки target_bot_id / target_cohort_pick брали bot_id из callback как
есть. Подделанная кнопка с чужим bot_id показывала размер и когорты чужой
аудитории.
"""
from __future__ import annotations

import inspect

from bot.handlers import dm_campaigns as dc


def test_target_handlers_check_bot_ownership():
    for fn in (dc.cb_dm_target_bot_selected, dc.cb_dm_target_cohort_pick):
        src = inspect.getsource(fn)
        i = src.index("_owns_bot(")
        assert i < src.index("state.update_data"), fn.__name__


def test_owns_bot_scopes_by_owner():
    src = inspect.getsource(dc._owns_bot)
    assert "added_by=$2" in src

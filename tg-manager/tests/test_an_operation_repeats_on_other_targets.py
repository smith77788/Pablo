"""Повторить операцию на других целях: другой экосистеме (ТЗ 27.05, раздел 05).

ТЗ: у каждой операции — «повторить», «применить к другой экосистеме»,
«масштабировать». Копия («Повторить с правками») умела только те же цели.
Теперь копия с общим выбором целей (channel_select / account_select) идёт
по целям, которые решил services/target_sets.py. Тесты держат правила:
цели меняются только у операций, где они — список id; число целей
пересчитывается, только когда список и был целями; копия не растёт шире
исходной сверх потолка, потому что идёт мимо экрана запуска с его лимитами.
"""
from __future__ import annotations

import re

from services import op_params_view as opv

SRC = open("services/mini_app_operations.py", encoding="utf-8").read()


def test_retarget_field_is_the_list_of_ids_channels_first():
    assert opv.retarget_field({"channel_ids": [-1], "account_ids": [3]}) == ("channel_ids", "channel")
    assert opv.retarget_field({"account_ids": [3]}) == ("account_ids", "account")
    assert opv.retarget_field({"channel_ids": [], "text": "x"}) is None
    assert opv.retarget_field({"channel_ids": "-1,-2"}) is None
    assert opv.retarget_field(None) is None


def test_targets_are_not_dropped_when_a_copy_is_made():
    for field, _ in opv.RETARGET_FIELDS:
        assert field not in opv.CLONE_DROP


def _clone_body():
    m = re.search(r"async def clone_operation\(.*?\n    async def ", SRC, re.S)
    assert m
    return m.group(0)


def test_the_copy_takes_new_targets_only_where_targets_are_a_list():
    body = _clone_body()
    assert "_opv.retarget_field(params)" in body
    assert "цели задаются по-другому" in body


def test_the_copy_does_not_grow_past_the_original_beyond_the_floor():
    body = _clone_body()
    assert "max(len(old_ids), _opv.RETARGET_GROWTH_FLOOR)" in body
    assert opv.RETARGET_GROWTH_FLOOR == 100


def test_total_is_recounted_only_when_the_list_was_the_targets():
    body = _clone_body()
    assert "if total == len(old_ids):" in body
    assert "total_items=total" in body


def test_the_copy_screen_offers_other_ecosystems_and_counts_before_launch():
    from tests.miniapp_source import miniapp_everything

    js = miniapp_everything()
    assert "'_select'] = {ecosystem: eco}" in js
    assert "select: {kind: window._OPC_RETARGET, ecosystem: id}" in js and "/api/miniapp/targets/resolve" in js
    assert '"retarget": (_opv.retarget_field(params) or (None, None))[1]' in SRC

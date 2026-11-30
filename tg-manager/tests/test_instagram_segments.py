"""Сохранённый сегмент принимает только публичные фильтры CRM."""
from __future__ import annotations

import pytest
from services import instagram as ig
from services import instagram_crm as crm


def test_filters_are_canonical_and_empty_fields_are_omitted():
    assert crm.segment_filters({"account_id": "12", "stage": "lead", "tag": " интерес ",
                                "unread": "false", "overdue": True, "opted_out": "0",
                                "search": "", "priority": None}) == {
        "account_id": 12, "stage": "lead", "tag": "интерес", "unread": False,
        "overdue": True, "opted_out": False}
    assert crm.segment_filters({}) == {}


@pytest.mark.parametrize("value", [
    None, [], {"owner_id": 77}, {"limit": 10000}, {"where": "1=1"},
    {"account_id": True}, {"account_id": "9" * 5000}, {"account_id": -1},
    {"stage": "lead' OR true"}, {"stage": []}, {"priority": {}},
    {"unread": 1}, {"overdue": "yes"}, {"opted_out": []},
    {"search": "x" * 201}, {"tag": "x" * 51}, {"search": "a\x00b"},
])
def test_untrusted_filter_definition_has_a_controlled_error(value):
    with pytest.raises(ig.InstagramError):
        crm.segment_filters(value)


def test_search_is_data_even_if_it_looks_like_sql():
    value = "' OR owner_id=99 --"
    filters = crm.segment_filters({"search": value})
    query, args = crm._filters(42, **filters)
    assert value not in query and value in args
    assert args[0] == 42

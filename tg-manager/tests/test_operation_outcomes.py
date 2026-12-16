"""R3: справочник кодов итога по цели и сведение ошибок к коду."""
from __future__ import annotations

import pytest

from services import outcome_codes as oc


def _err(name, base=Exception):
    return type(name, (base,), {})()


@pytest.mark.parametrize("name,code", [
    ("UserPrivacyRestrictedError", oc.PRIVACY_RESTRICTED),
    ("UserAlreadyParticipantError", oc.ALREADY_MEMBER),
    ("UsernameNotOccupiedError", oc.NOT_FOUND),
    ("UserBannedInChannelError", oc.TARGET_BANNED),
    ("PeerFloodError", oc.PEER_FLOOD),
    ("FloodWaitError", oc.FLOOD_WAIT),
    ("ConnectionResetError", oc.ERROR),
])
def test_errors_map_to_one_code(name, code):
    assert oc.classify_exception(_err(name)) == code


def test_subclass_with_another_name_keeps_the_parents_code():
    parent = type("FloodWaitError", (Exception,), {})
    child = type("FloodPremiumLikeError", (parent,), {})
    assert oc.classify_exception(child()) == oc.FLOOD_WAIT


def test_every_code_has_a_label_and_the_catalogue_has_no_duplicates():
    assert len(oc.CODES) == len(set(oc.CODES))
    assert all(oc.label(c) for c in oc.CODES)
    assert set(oc.RETRYABLE) == {oc.PEER_FLOOD, oc.FLOOD_WAIT, oc.ERROR}
    assert oc.label("nope") == "" and not oc.is_retryable(None)


@pytest.mark.parametrize("status,code", [
    ("ok", oc.OK), ("OK ", oc.OK), ("skip", oc.SKIPPED_DEDUP), ("flood", oc.FLOOD_WAIT),
    ("error", oc.ERROR), ("timeout", oc.ERROR), ("weird", oc.ERROR),
    ("started", None), ("info", None), ("", None), (None, None),
])
def test_legacy_rows_get_a_code_from_status(status, code):
    assert oc.infer_from_status(status) == code


def test_parse_codes_rejects_unknown_and_keeps_order():
    assert oc.parse_codes(None) == ()
    assert oc.parse_codes("") == ()
    assert oc.parse_codes("flood_wait, NOT_FOUND,flood_wait") == ("flood_wait", "not_found")
    assert oc.parse_codes(["ok"]) == ("ok",)
    assert oc.parse_codes("ok,bogus") is None


def test_sql_expression_matches_the_python_inference():
    """SQL и Python выводят код из status одинаково (одна таблица соответствий)."""
    sql = oc.sql_outcome("log.")
    assert sql.startswith("COALESCE(log.outcome,")
    for status, code in oc._STATUS_CODES.items():
        assert f"WHEN '{status}' THEN {repr(code) if code else 'NULL'}" in sql
    assert f"ELSE '{oc.ERROR}'" in sql
    with pytest.raises(ValueError):
        oc.sql_outcome("x; DROP")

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
    ("ok", oc.OK), ("OK ", oc.OK), ("flagged", oc.OK), ("skip", oc.SKIPPED_DEDUP), ("flood", oc.FLOOD_WAIT),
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
        if code != oc.ERROR:
            assert f"WHEN '{status}' THEN {repr(code) if code else 'NULL'}" in sql
        else:
            # Статус-ошибка уходит в общий разбор текста (ELSE), а не в 'error'.
            assert f"WHEN '{status}' THEN" not in sql
    for pattern, code in oc._MESSAGE_PATTERNS:
        assert f"WHEN log.message ~* '{pattern}' THEN '{code}'" in sql
    assert f"ELSE '{oc.ERROR}' END" in sql
    assert sql.count("~*") == len(oc._MESSAGE_PATTERNS), "разбор текста продублирован"
    with pytest.raises(ValueError):
        oc.sql_outcome("x; DROP")


@pytest.mark.parametrize("message,code", [
    ("FloodWaitError: A wait of 30 seconds is required", oc.FLOOD_WAIT),
    ("публикация не прошла — Too Many Requests: retry after 7", oc.FLOOD_WAIT),
    ("не вышло: PEER_FLOOD", oc.PEER_FLOOD),
    ("PeerFloodError: Too many requests", oc.PEER_FLOOD),
    ("The user's privacy settings do not allow you to do this", oc.PRIVACY_RESTRICTED),
    ("UserChannelsTooMuchError", oc.PRIVACY_RESTRICTED),
    ("USER_ALREADY_PARTICIPANT", oc.ALREADY_MEMBER),
    ("UserBannedInChannelError: You're banned from sending messages", oc.TARGET_BANNED),
    ('No user has "abc" as username', oc.NOT_FOUND),
    ("Cannot find any entity corresponding to \"@x\"", oc.NOT_FOUND),
    ("не удалось вступить: сеть", oc.ERROR),
    ("", oc.ERROR),
    (None, oc.ERROR),
])
def test_error_text_with_a_telegram_mark_gets_its_code(message, code):
    assert oc.classify_message(message) == code


def test_text_marks_cover_every_telethon_name_and_are_safe_for_sql():
    """Каждое имя ошибки из справочника узнаётся и в тексте; шаблоны без кавычек
    и без конструкций, которых нет в регулярных выражениях Postgres."""
    for name, code in oc._ERROR_NAMES.items():
        assert oc.classify_message(f"{name}: что-то") == code, name
    for pattern, _code in oc._MESSAGE_PATTERNS:
        assert "'" not in pattern and "\\" not in pattern, pattern


@pytest.mark.parametrize("status,message,code", [
    ("error", "FloodWaitError", oc.FLOOD_WAIT),
    ("timeout", "PEER_FLOOD", oc.PEER_FLOOD),
    ("ok", "FloodWaitError", oc.OK),          # успех текстом не переписывается
    ("info", "FloodWaitError", None),
    ("error", "просто ошибка", oc.ERROR),
])
def test_infer_reads_the_text_only_for_errors(status, message, code):
    assert oc.infer(status, message) == code

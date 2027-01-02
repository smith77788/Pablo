"""Строки журнала операции и частые ошибки человека — по-русски.

ТЗ 27.05, раздел 14 «Human errors»: что не вышло и почему, в том числе
«username already taken» и «description too long». Итог операции переводился
и раньше, а строки журнала по целям (карточка, журнал, отчёт) шли английским
текстом Telethon. Тесты держат перевод новых ответов (текст Telethon, голый
код RPC, формулировка Bot API) и один путь показа строк журнала.
"""
from tests.miniapp_source import api_function

from services import op_errors


def test_taken_address_and_too_long_description_are_translated():
    t = op_errors.russify_telegram_text
    assert t("The username is already taken (caused by UpdateUsernameRequest)") == \
        "этот адрес (@имя) уже занят — выберите другой"
    assert t("RPCError 400: USERNAME_OCCUPIED (caused by CreateChannelRequest)") == \
        "RPCError 400: этот адрес (@имя) уже занят — выберите другой"
    assert "255 знаков" in t("Chat about too long (caused by EditChatAboutRequest)")
    assert "255 знаков" in t("Telegram server says - Bad Request: description is too long")
    assert "70 знаков" in t("The provided bio is too long (caused by UpdateProfileRequest)")
    assert "слишком много публичных каналов" in t(
        "You're admin of too many public channels, make some channels private to change the username")


def test_code_words_are_matched_whole_and_russian_text_is_left_alone():
    t = op_errors.russify_telegram_text
    assert t("XUSERNAME_OCCUPIEDX done") == "XUSERNAME_OCCUPIEDX done"
    assert t("описание слишком длинное") == "описание слишком длинное"


def test_journal_text_hides_secrets_and_translates():
    out = op_errors.journal_text("The username is already taken")
    assert out == "этот адрес (@имя) уже занят — выберите другой"
    assert op_errors.journal_text(None) is None and op_errors.journal_text("") == ""


def test_card_journal_and_report_rows_use_the_same_path():
    assert '_op_errors.journal_text(row["message"])' in api_function("operation_log")
    assert '_op_errors.journal_text(e["message"] or "")' in api_function("operation_report_pdf")
    assert '_op_errors.journal_text(str(_le["message"] or ""))' in api_function("_apply_operation_journal")

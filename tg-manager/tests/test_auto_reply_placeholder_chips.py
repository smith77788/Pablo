"""Авто-ответы: подсказка и вставка подстановок {{...}} в текст ответа. Движок
авто-ответов (services/auto_responder._render_text) давно заменяет в тексте
{{FIRST_NAME}}, {{USERNAME}}, {{BOT_NAME}}, {{DATE}}, {{TIME}} и т.п. на данные
получателя, но в мини-аппе про это не было ни слова: поле «Текст ответа» никак
не подсказывало, что персонализация вообще возможна. Теперь под полем — чипы,
которые вставляют {{TOKEN}} по позиции курсора через arInsertToken().
"""
import re
from pathlib import Path
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parents[1]
HTML = miniapp_source()


def test_auto_reply_form_offers_placeholder_chips():
    for tok in ("'FIRST_NAME'", "'USERNAME'", "'BOT_NAME'", "'DATE'", "'TIME'"):
        assert "arInsertToken(" + tok + ")" in HTML


def test_insert_token_wraps_and_targets_the_reply_field():
    # arInsertToken делегирует общему помощнику insTok, нацеливая его на поле ответа
    assert "function arInsertToken(tok) { insTok('arText', tok); }" in HTML
    m = re.search(r"\nfunction insTok\(elId, tok\)[\s\S]*?\n}\n", HTML)
    assert m, "insTok not found"
    body = m.group(0)
    assert "getElementById(elId)" in body
    # оборачивает ключ в {{ }} и вставляет по позиции курсора
    assert "'{{' + tok + '}}'" in body
    assert "selectionStart" in body and "selectionEnd" in body


def test_placeholder_format_matches_server_renderer():
    # сервер заменяет именно {{KEY}} (bot/utils/template_validator.replace_placeholders)
    tv = (ROOT / "bot/utils/template_validator.py").read_text(encoding="utf-8")
    assert 'f"{{{{{key}}}}}"' in tv
    ar = (ROOT / "services/auto_responder.py").read_text(encoding="utf-8")
    assert '"{{" not in text' in ar

"""Авто-ответы: подсказка и вставка подстановок {{...}} в текст ответа. Движок
авто-ответов (services/auto_responder._render_text) давно заменяет в тексте
{{FIRST_NAME}}, {{USERNAME}}, {{BOT_NAME}}, {{DATE}}, {{TIME}} и т.п. на данные
получателя, но в мини-аппе про это не было ни слова: поле «Текст ответа» никак
не подсказывало, что персонализация вообще возможна. Теперь под полем — чипы,
которые вставляют {{TOKEN}} по позиции курсора через arInsertToken().
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "mini_app/index.html").read_text(encoding="utf-8")


def test_auto_reply_form_offers_placeholder_chips():
    for tok in ("'FIRST_NAME'", "'USERNAME'", "'BOT_NAME'", "'DATE'", "'TIME'"):
        assert "arInsertToken(" + tok + ")" in HTML


def test_insert_token_wraps_and_targets_the_reply_field():
    m = re.search(r"\nfunction arInsertToken\([\s\S]*?\n}\n", HTML)
    assert m, "arInsertToken not found"
    body = m.group(0)
    assert "getElementById('arText')" in body
    # оборачивает ключ в {{ }} и вставляет по позиции курсора
    assert "'{{' + tok + '}}'" in body
    assert "selectionStart" in body and "selectionEnd" in body


def test_placeholder_format_matches_server_renderer():
    # сервер заменяет именно {{KEY}} (bot/utils/template_validator.replace_placeholders)
    tv = (ROOT / "bot/utils/template_validator.py").read_text(encoding="utf-8")
    assert 'f"{{{{{key}}}}}"' in tv
    ar = (ROOT / "services/auto_responder.py").read_text(encoding="utf-8")
    assert '"{{" not in text' in ar

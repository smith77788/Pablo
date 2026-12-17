"""Рассылка бота: подстановки {{...}} в тексте рассылки. Движок рассылок
(services/broadcaster → replace_placeholders) заменяет {{FIRST_NAME}},
{{USERNAME}}, {{BOT_NAME}}, {{DATE}}, {{TIME}} на данные получателя у каждого,
но на главной форме рассылки про это не было ни слова — были только шаблоны.
Теперь под полем текста те же чипы, что в авто-ответе, через общий помощник
insTok(elId, token); arInsertToken стал его обёрткой, чтобы формы не плодили
копии логики.
"""
import re
from pathlib import Path
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parents[1]
HTML = miniapp_source()


def test_broadcast_form_offers_placeholder_chips():
    for tok in ("'FIRST_NAME'", "'USERNAME'", "'BOT_NAME'", "'DATE'", "'TIME'"):
        assert "insTok('bcastText'," + tok + ")" in HTML


def test_shared_inserter_and_wrapper():
    m = re.search(r"\nfunction insTok\(elId, tok\)[\s\S]*?\n}\n", HTML)
    assert m, "insTok not found"
    body = m.group(0)
    assert "getElementById(elId)" in body
    assert "'{{' + tok + '}}'" in body
    assert "selectionStart" in body
    # авто-ответ теперь переиспользует общий помощник
    assert "function arInsertToken(tok) { insTok('arText', tok); }" in HTML


def test_broadcast_engine_supports_the_same_placeholders():
    bc = (ROOT / "services/broadcaster.py").read_text(encoding="utf-8")
    assert "replace_placeholders" in bc
    for key in ('"FIRST_NAME"', '"USERNAME"', '"BOT_NAME"'):
        assert key in bc

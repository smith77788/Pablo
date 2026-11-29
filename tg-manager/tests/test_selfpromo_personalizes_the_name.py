"""Самопиар: {{имя}} в личке реально подставляется, а не уходит буквально.

Экран самопиара и готовые тексты предлагают владельцу {{first_name}} (строчными),
но отправка в личку идёт через движок рассылки (services/broadcaster._render),
а он РЕГИСТРОЗАВИСИМ и подставляет только {{FIRST_NAME}}. Без приведения
регистра человек получал в личку буквальное «Привет, {{first_name}}!». Фикс:
self_promo.message_for приводит плейсхолдеры получателя к верхнему регистру
(в любом регистре и с пробелами внутри скобок), поэтому подсказка на экране
про {{first_name}} теперь не врёт.
"""
from pathlib import Path

from services import self_promo as sp

ROOT = Path(__file__).resolve().parents[1]


def test_lowercase_placeholder_is_canonicalized_so_the_engine_fills_it():
    # владелец (как советует экран) набрал строчными — и с пробелами
    text, _ = sp.message_for({"id": 1, "target_kind": "bot",
                              "target_url": "https://t.me/b",
                              "body": "Привет, {{first_name}}! и {{ Username }}",
                              "button_text": "Открыть"})
    assert "{{FIRST_NAME}}" in text and "{{USERNAME}}" in text
    # буквального строчного плейсхолдера в личку НЕ уходит
    assert "{{first_name}}" not in text and "{{ Username }}" not in text


def test_presets_use_a_fillable_token():
    for kind in ("bot", "channel", "link"):
        for p in sp.presets_for(kind, "Мой проект"):
            assert "{{first_name}}" not in p["body"]


def test_canon_only_touches_known_recipient_tokens():
    # чужой {{foo}} не трогаем — вдруг это не наш плейсхолдер
    assert sp.canon_placeholders("{{foo}} {{first_name}}") == "{{foo}} {{FIRST_NAME}}"
    assert sp.canon_placeholders("без скобок") == "без скобок"
    assert sp.canon_placeholders("") == ""


def test_engine_actually_fills_uppercase_first_name():
    # контракт, на который опираемся: broadcaster подставляет ВЕРХНИЙ регистр
    bc = (ROOT / "services/broadcaster.py").read_text(encoding="utf-8")
    assert '"FIRST_NAME": first_name' in bc


def test_the_screen_hint_is_now_truthful():
    # экран советует {{first_name}} — после фикса он действительно подставляется
    html = (ROOT / "mini_app/index.html").read_text(encoding="utf-8")
    assert "{{first_name}} подставит имя человека" in html

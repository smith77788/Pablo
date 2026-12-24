"""«{{CITY}}» уходил живому человеку двумя фигурными скобками.

Поля подписчика (`bot_users.fields`) пишет автоматизация — город, источник,
что угодно по сценарию. Подстановка в рассылке их НЕ ЗНАЛА: она подставляла
восемь системных имён, а всё остальное `replace_placeholders` оставляет как
есть («Unknown keys are left as-is»). То есть текст с полем подписчика уходил
в сообщение буквально, со скобками, и выглядел как сломанный бот.

Два правила:
1. Своё поле НЕ перебивает системное имя — иначе поле «first_name» из сценария
   молча заменило бы настоящее имя получателя.
2. Что не подставилось — убирается. Пустое место лучше «{{CITY}}» в сообщении
   живому человеку, а предупреждение об этом экран показывает до отправки.

Проверено 13.12.2026 на самом рендере: «Привет, {{FIRST_NAME}} из {{CITY}}!
Источник: {{SOURCE}}. Нет поля: [{{AGE}}]» при полях
{city: Москва, source: ads, first_name: ПОДМЕНА, flag: True} →
«Привет, Вася из Москва! Источник: ads. Нет поля: []».

Падает без фикса: поля не подставляются, остаток остаётся в тексте, экран
молчит.
"""
import os
import pathlib
import sys

from tests.miniapp_source import miniapp_html, miniapp_everything

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _render():
    sys.path.insert(0, str(_ROOT))
    os.environ.setdefault("MANAGER_BOT_TOKEN", "1:test-only-infragram-miniapp-signing")
    os.environ.setdefault("DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/x")
    from services.broadcaster import _render_for_user
    return _render_for_user


def test_own_fields_are_substituted():
    r = _render()
    out = r("Привет из {{CITY}}, источник {{SOURCE}}",
            {"first_name": "Вася", "fields": {"city": "Москва", "source": "ads"}}, "Bot")
    assert out == "Привет из Москва, источник ads", out


def test_a_field_does_not_override_the_real_name():
    r = _render()
    out = r("{{FIRST_NAME}}", {"first_name": "Вася",
                               "fields": {"first_name": "ПОДМЕНА"}}, "Bot")
    assert out == "Вася", (
        "поле из сценария молча заменило настоящее имя получателя: " + out)


def test_what_is_not_substituted_is_removed():
    r = _render()
    out = r("Город: [{{AGE}}]", {"first_name": "Вася", "fields": {}}, "Bot")
    assert out == "Город: []", (
        "остаток «{{AGE}}» ушёл бы живому человеку скобками: " + out)


def test_a_text_without_placeholders_is_untouched():
    # Пробник на заведомо здоровом примере: самый частый текст рассылки —
    # вообще без подстановок, и он обязан дойти буква в букву.
    r = _render()
    assert r("Акция до пятницы!", {"first_name": "Вася"}, "Bot") == "Акция до пятницы!"


def test_a_strange_field_name_is_ignored():
    r = _render()
    out = r("[{{BAD KEY}}]", {"first_name": "Вася", "fields": {"bad key": "x"}}, "Bot")
    assert out == "[{{BAD KEY}}]" or out == "[]", out


def test_the_screen_says_where_the_values_come_from():
    html = miniapp_everything()
    assert "{{CITY}}" in html and "{{SOURCE}}" in html, (
        "экран не говорит, что можно подставить своё поле подписчика")
    assert "место останется пустым" in html, (
        "про пустое место у тех, у кого поля нет, надо сказать до отправки")


def test_the_confirm_lists_the_unknown_placeholders():
    html = miniapp_everything()
    assert "_ownTok" in html, (
        "предпросмотр массовой отправки обязан называть подстановки, которые "
        "возьмутся из полей подписчика")
    assert "Из полей подписчика" in html

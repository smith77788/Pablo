"""«Вход Instagram не настроен» отвечал 503 — то есть «повторите позже».

РАЗРЫВ. `POST /api/miniapp/instagram/oauth/start` на сервере без ключей
приложения Instagram отвечал кодом 503. 503 означает ровно одно: сервис
временно недоступен, повторите попытку. Повтор здесь не поможет НИКОГДА —
ключей нет и появятся они только если их заведёт администратор. Владелец,
читая «недоступен», ждёт и пробует снова; текст при этом был правильный, а
код ответа говорил неправду, и верят обычно коду: фронт показывает на 5xx
свою фразу про сбой сервера, а не присланную причину.

Заодно это снимало единственный ответ класса 5xx с живого действия мини-аппа:
сторож `tests/test_every_action_survives_rubbish_in_its_body_postgres` требует,
чтобы ни одно действие не отвечало «внутренней ошибкой» (его и покраснило,
причём на всех пяти видах мусора разом — потому что до чтения тела дело не
доходило вовсе).

ЧТО СТАЛО. 409 с фразой, которая говорит, ЧТО делать: передать
администратору, и что повтор сам ничего не изменит.
"""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "instagram_oauth.py").read_text(encoding="utf-8")


def _require_configured_body() -> str:
    i = SRC.index("def _require_configured(")
    return SRC[i:SRC.index("def _hash(", i)]


def test_the_unconfigured_login_is_not_a_server_failure():
    body = _require_configured_body()
    assert ", 503)" not in body, (
        "«не настроено» снова отвечает «повторите позже» — повтор не поможет")
    assert ", 409)" in body


def test_the_message_says_what_to_do():
    body = _require_configured_body()
    assert "администратору" in body, "непонятно, к кому идти"
    assert "повторная" in body.lower() or "повтор" in body.lower(), (
        "владелец не узнает, что пробовать снова бесполезно")


def test_the_message_names_no_secret():
    """Причина отказа не должна называть ни ключ, ни его часть."""
    body = _require_configured_body()
    for bad in ("client_secret", "APP_SECRET", "token"):
        assert bad not in body, f"в тексте для владельца упомянут {bad}"

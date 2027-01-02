"""Отказ живого аккаунта владелец читает по-русски, а не текстом telethon.

Семь обработчиков консоли аккаунта (`services/mini_app_accounts.py`) и
глобальный поиск (`services/mini_app_api.py::global_search`) отвечали
владельцу `f"Ошибка: {str(exc)[:140]}"` — то есть ровно тем, что сказал
telethon: «The key is not registered in the system», «A wait of 45 seconds is
required», «Could not find the input entity». Владелец английского не читает
(CLAUDE.md), а главное — каждая из этих фраз означает РАЗНОЕ действие:
переавторизовать аккаунт, подождать, начать диалог из общего чата.

Разбор этих форм в продукте есть давно (`account_console.classify_error`) и
ровно эти случаи и называет; в консоли он просто не звался. А сам разбор не
знал ТОЧНОГО текста `AuthKeyUnregisteredError` («The key is not registered in
the system») — искал «unregistered» одним словом, — поэтому самый частый
отказ мёртвой сессии уезжал владельцу по-английски даже там, где разбор
звался.

Падает без фикса: до него в `mini_app_accounts.py` было семь `str(exc)[:140]`,
а `classify_error('The key is not registered in the system')` отдавал
('error', '⚠️ Ошибка: the key is not registered in the system').
"""
import pathlib
import re

import pytest

from services.account_console import classify_error
from tests.miniapp_source import py_function

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _src(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def test_console_handlers_do_not_hand_the_owner_a_telethon_string():
    src = _src("services/mini_app_accounts.py")
    # Сырой хвост исключения — единственная форма, которой здесь быть нельзя.
    bad = re.findall(r'_err\(\s*f?"Ошибка: \{str\(exc\)', src)
    assert not bad, f"сырой текст исключения уходит владельцу: {len(bad)} мест"


def test_global_search_failure_is_classified_too():
    fn = py_function("services/mini_app_api.py", "global_search")
    assert "_console_error_ru(exc)" in fn, (
        "глобальный поиск исполняет живой аккаунт и обязан отвечать "
        "разобранной причиной, а не str(exc)"
    )
    assert "str(exc)[:140]" not in fn


def test_the_helper_leans_on_the_existing_classifier():
    fn = py_function("services/mini_app_accounts.py", "_console_error_ru")
    assert "classify_error" in fn, (
        "второй разбор ошибок аккаунта заводить нельзя — он разойдётся с "
        "account_console.classify_error"
    )
    # Падение самого разбора не должно превращать отказ в 500.
    assert "except Exception" in fn and "Ошибка аккаунта" in fn


@pytest.mark.parametrize(
    "raw",
    [
        "The key is not registered in the system",
        "AUTH_KEY_UNREGISTERED",
        "The authorization key (session file) was used under two different IP addresses",
        "The authorization key was revoked",
    ],
)
def test_dead_session_texts_of_telethon_are_recognised(raw):
    code, human = classify_error(raw)
    assert code == "session_expired", f"{raw!r} -> {code}"
    assert "переавторизация" in human


def test_a_wait_still_says_how_long():
    code, human = classify_error("A wait of 45 seconds is required (caused by ...)")
    assert code == "flood"
    assert "45" in human


def test_the_classifier_answers_in_russian_only():
    for raw in ("The key is not registered in the system",
                "A wait of 45 seconds is required",
                "Could not find the input entity for PeerUser"):
        human = classify_error(raw)[1]
        # Хвост исходного текста допустим только в ветке «неизвестная ошибка»;
        # у разобранных причин английских слов быть не должно вовсе.
        if not human.startswith("⚠️ Ошибка:"):
            # Имена собственные («Telegram») — не английская фраза.
            rest = human.replace("Telegram", "").replace("FloodWait", "")
            assert not re.search(r"[A-Za-z]{3,}", rest), human

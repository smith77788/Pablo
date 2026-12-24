"""Реферальный экран: кодом наконец можно поделиться, а статусы честные.

Экран показывал уровень, число рефералов, число оплативших, заработок и сам
код — и предлагал «Поделитесь кодом!». Поделиться было нечем: ни копирования,
ни ссылки, ни кнопки. Голый код к тому же бесполезен — непонятно, куда его
вводить; бот (`/referral`) отдаёт t.me/<бот>?start=<код> с кнопкой
«Поделиться» с самого начала.

Второе: сервер возвращал у реферала только два состояния — 'active' и
'pending', — а экран проверял `status === 'paid'`, которого не было НИКОГДА.
Поэтому оплативший реферал показывался как «Зарегистрирован», хотя счётчик
«Оплативших» рядом считал его по paid_at. Два числа об одном человеке
противоречили друг другу на одном экране.
"""
from __future__ import annotations

import ast
import functools
import os
import re
from tests.miniapp_source import api_source
from tests.miniapp_source import miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, "mini_app", "index.html")

@functools.lru_cache(maxsize=1)
def _html() -> str:
    return miniapp_source()


def _js_func(name: str) -> str:
    h = _html()
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", h)
    assert m, f"функция {name} не найдена"
    depth = 0
    for j in range(m.end() - 1, len(h)):
        if h[j] == "{":
            depth += 1
        elif h[j] == "}":
            depth -= 1
            if depth == 0:
                return h[m.start():j + 1]
    raise AssertionError(name)


@functools.lru_cache(maxsize=1)
def _referral_handler() -> str:
    src = api_source()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) \
                and node.name == "referral_overview_detail":
            return ast.get_source_segment(src, node) or ""
    raise AssertionError("referral_overview_detail не найдена")


@functools.lru_cache(maxsize=1)
def _referral_list_handler() -> str:
    """Дверь `/api/miniapp/referral` — та, что кормит строку настроек."""
    src = api_source()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) \
                and node.name == "referral":
            return ast.get_source_segment(src, node) or ""
    raise AssertionError("referral не найдена")


def test_the_screen_still_shows_the_code():
    """Антивакуумность."""
    body = _js_func("openReferral")
    assert "ref_code" in body and "referralCode" in body


def test_paid_status_is_actually_returned():
    """Экран ждал 'paid', сервер его не отдавал ни при каких условиях."""
    h = _referral_handler()
    assert 'r.paid_at' in h, "запрос не берёт признак оплаты для строки реферала"
    assert '"paid" if r["paid_at"]' in h, "статус 'paid' по-прежнему недостижим"
    assert '"active" if r["activated_at"]' in h, "потеряно состояние «активен»"


def test_all_three_states_are_shown():
    # Список рисует refRenderList (её зовут и открытие экрана, и срезы, и
    # «Показать ещё»), поэтому подписи состояний живут там.
    assert "refRenderList()" in _js_func("openReferral")
    body = _js_func("refRenderList")
    for word in ("Оплатил", "Активен", "Зарегистрирован"):
        assert word in body, f"состояние «{word}» не показывается"


def test_paid_counter_and_row_agree():
    """Счётчик считает по paid_at — строка обязана считать по нему же."""
    h = _referral_handler()
    assert "r.paid_at IS NOT NULL" in h, "счётчик оплативших считает не по оплате"
    assert '"paid" if r["paid_at"]' in h


def test_server_gives_a_link_not_just_a_code():
    h = _referral_handler()
    assert '"ref_link"' in h, "сервер отдаёт код без ссылки"
    assert "_resolve_bot_username()" in h
    assert "?start=" in h


def test_the_code_can_be_copied_and_shared():
    body = _js_func("openReferral")
    assert "refCopyCode()" in body and "refShare()" in body, "поделиться по-прежнему нечем"
    share = _js_func("refShare")
    assert "t.me/share/url" in share, "кнопка «Поделиться» ничего не открывает"
    assert "copyToClipboard" in share, "нет запасного пути, если Telegram не открылся"


def test_old_modal_prefers_the_server_link():
    """Раньше ссылку строили только из window._botUsername: не определился —
    «Скопировать» отвечало отказом, хотя код есть."""
    link = _js_func("refLink")
    assert "if (REF_LINK) return REF_LINK;" in link


def test_empty_state_offers_sharing_instead_of_advising_it():
    body = _js_func("openReferral")
    # Комментарии цитируют старый текст — смотрим только то, что попадёт на экран.
    visible = "\n".join(l for l in body.split("\n") if not l.strip().startswith("//"))
    assert "Поделитесь кодом!" not in visible, "совет поделиться без способа поделиться"
    assert "refShare()" in body and "Пока никто не пришёл" in body


def test_error_has_a_way_out():
    body = _js_func("openReferral")
    assert "'openReferral()')" in body, "с экрана ошибки нет кнопки повтора"
    assert "errHtml(errRu(e)" in body, "текст ошибки снова показывается как есть"


def test_the_two_referral_doors_are_not_confused():
    """`/referral` и `/referral/detail` — РАЗНЫЕ двери с разными именами полей.

    Первая отдаёт `code` и `total_referrals` (mini_app_api.referral), вторая —
    `ref_code`, `ref_link`, `referral_count` (referral_overview_detail). Пока
    заглушка обхода искала подстроку '/referral', она обеим отвечала формой
    второй: строка настроек читала `d.code`, не находила его, писала «Получить
    реферальный код», и окно по нажатию не открывалось — мерки окон годами
    осматривали пустую коробку и честно сообщали «находок нет».

    Проверяются ОБА конца: имена в двери и имена в читающем коде.
    """
    served = _referral_list_handler()
    assert '"code"' in served and '"total_referrals"' in served, (
        "дверь переименовала поля — читающая сторона теперь врёт молча")
    body = _js_func("loadRef")
    assert "d.code" in body and "d.total_referrals" in body, (
        "строка настроек читает имена из соседней двери: код есть, а на экране "
        "«Получить реферальный код»")
    detail = _referral_handler()
    assert '"ref_code"' in detail and '"referral_count"' in detail, (
        "детальная дверь переименовала поля — экран s-referral врёт молча")
    assert "d.ref_code" in _js_func("openReferral"), (
        "экран читает имена из соседней двери")


def test_there_is_one_referral_door():
    """Окно-дубль показывало меньше экрана и не открывалось никогда.

    «🎁 Реферальная программа» показывало код и обещало скопировать ссылку;
    экран `s-referral` даёт код, ссылку, кнопки копирования, комиссию,
    начисления днями и список приглашённых. Пока дверей было две, вторая вела
    в пустоту: `REF_CODE` ей ставил `loadRef`, читавший несуществующее поле.
    """
    h = _html()
    assert 'onclick="openReferral()">🎁' in h, (
        "строка настроек снова ведёт не на экран")
    for dead in ("refMbg", "function goRef(", "function copyRef(", "refCopyBtn"):
        assert dead not in h, f"окно-дубль вернулось: {dead}"
    # Ссылку читает ещё и самопиар — её помощник обязан остаться.
    assert "function refLink()" in h and "refLink()" in _js_func("openSelfPromo"), (
        "помощник ссылки уехал вместе с окном, а самопиар его зовёт")

"""Плитки экрана авторегистрации описывают флот, а не страницу из десяти строк.

`GET /api/miniapp/autoreg` отдавал `recent` с `LIMIT 10`, а экран считал по
этому списку плитки «Успешно» и «Ошибка» и рисовал график «статистика
регистрации за 7 дней». У владельца с тремя сотнями аккаунтов рядом с честным
«Всего: 300» стояло «Успешно: 7» — то есть число читалось как «из трёхсот живы
семь», и решения («пакет не прошёл, запущу ещё») принимались по нему.

Тот же класс уже ловили у парсера («N спарсено» суммировало показанную
страницу) — поэтому считает база, а не страница.

Заодно убрана секция «История регистрации»: она рендерила ТЕ ЖЕ строки, что
«Пакеты регистрации», обрезанные до пятнадцати, и «истории» в ней не было
никакой. А список получил страницы: тридцать из трёхсот на экране выглядят
ровно как триста из трёхсот.
"""
from __future__ import annotations

import re

from tests.miniapp_source import api_function, miniapp_source

HTML = miniapp_source()


def _code(src: str) -> str:
    """Тело без строк-комментариев: иначе проверка находит сама себя в
    объяснении, которым этот фикс подписан."""
    return "\n".join(ln for ln in src.split("\n")
                     if not ln.lstrip().startswith("#"))


def test_the_server_counts_the_whole_fleet():
    body = _code(api_function("autoreg_status"))
    assert "COUNT(*) FILTER (WHERE acc_status='active')" in body, (
        "«Успешно» снова считается без базы")
    assert "COUNT(*) FILTER (WHERE acc_status IN ('banned','error'))" in body
    # график — по всем аккаунтам за неделю, а не по странице
    assert "added_at::date" in body and "INTERVAL '7 days'" in body
    assert '"by_day"' in body
    # список — страницами, общей дверью
    assert "_list_limit(request" in body and "_list_offset(request)" in body
    assert "_page_meta(offset, limit, len(recent), total)" in body
    assert "LIMIT 10" not in body, "список снова прибит к десяти строкам"


def test_the_screen_takes_the_numbers_from_the_answer():
    m = re.search(r"async function loadAutoregPro\(keep\)\s*\{(.*?)\n\}", HTML,
                  re.DOTALL)
    assert m, "loadAutoregPro не найдена"
    body = m.group(1)
    assert "d.success_accounts" in body and "d.failed_accounts" in body
    assert "renderAutoregProBars(d.by_day" in body
    # и больше не считает их по списку
    assert "acc_status==='active').length" not in body, (
        "плитка снова считается по показанной странице")


def test_the_list_is_paged_and_says_so():
    m = re.search(r"function autoregProApplyFilter\(\)\s*\{(.*?)\n\}", HTML,
                  re.DOTALL)
    assert m
    body = m.group(1)
    assert "moreBtn(_arpData.length, _arpTotal, 'loadAutoregProMore()')" in body
    # срез по загруженным строкам назван вслух
    assert "загруженных" in body
    assert "loadAutoregProMore" in HTML


def test_the_duplicate_history_section_is_gone():
    for dead in ("renderAutoregProHistory", "autoregProHistory", "_arpHistory"):
        assert dead not in HTML, f"{dead} остался — секция-дубль вернулась"
    assert ">История регистрации</div>" not in HTML, (
        "секция-дубль вернулась в разметку")


def test_an_empty_week_says_what_it_means():
    m = re.search(r"function renderAutoregProBars\(byDay\)\s*\{(.*?)\n\}", HTML,
                  re.DOTALL)
    assert m
    body = m.group(1)
    assert "За неделю новых аккаунтов не было" in body, (
        "пустой график снова говорит «Нет данных» — это не то же самое")
    # подписи дней тоже чистятся, иначе остаются от прошлой загрузки
    assert "labels.innerHTML=''" in body

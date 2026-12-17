"""Тестов цены было больше, чем экран мог показать, и открыть их было нечем.

РАЗРЫВ. Экран «Звёзды» показывал плитку «Всего тестов: N» (честный COUNT по
`stars_experiments`) и список под ней — `LIMIT 20` без страниц и без подписи.
У владельца с тридцатью тестами на экране стояло «Всего тестов: 30» и двадцать
строк; двадцать первый тест нельзя было ни увидеть, ни открыть — второго
списка тестов цены в продукте нет вовсе (карточка `/stars/experiment/{id}`
открывается только тапом по строке ЭТОГО списка, то есть недостижимый тест
недостижим и в карточке).

Отдельно про реестр: в `tests/test_a_capped_list_says_it_is_capped.py` эта
ручка стояла с пояснением «20 последних платежей; полный — «Платежи»». Ни
платежей, ни экрана «Платежи» в ней нет: обрезались ЭКСПЕРИМЕНТЫ, а ручки с
полным списком не было никакой. Пояснение в реестре — такое же утверждение,
как код, и проверять его надо чтением, а не доверием.

ЧТО СТАЛО. Ручка берёт `limit`/`offset` (по умолчанию те же 20) и отдаёт
`page`; итог у неё уже был — плитка `total_exps`. Экран дособирает страницы
кнопкой «Показать ещё · N из M». Порядок добит `id DESC`: у тестов, созданных
в одну секунду (их заводят пачкой), один `created_at DESC` перемешивает
страницы между запросами.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, miniapp_source  # noqa: E402

HTML = miniapp_source()


def _uncommented(code: str) -> str:
    """Без комментариев: рассказ про прежний потолок не должен сходить за код."""
    return "\n".join(l for l in code.splitlines()
                     if not l.lstrip().startswith("#"))


def test_the_handler_pages():
    body = _uncommented(api_function("stars_overview"))
    assert "LIMIT 20" not in body, "потолок остался числом в запросе"
    assert "LIMIT $2 OFFSET $3" in body, "страницы не берутся"
    assert "_list_limit(request" in body and "_list_offset(request" in body
    assert "_page_meta(offset," in body, "обрыв нечем назвать"


def test_the_order_is_unambiguous():
    body = api_function("stars_overview")
    assert "ORDER BY created_at DESC, id DESC" in body, (
        "тесты, созданные в одну секунду, перемешаются между страницами")


def test_the_total_on_the_tile_is_the_total_of_the_list():
    """Плитка и страница обязаны считать одно и то же."""
    body = api_function("stars_overview")
    assert 'COUNT(*) AS total_exps' in body
    assert 'summary["total_exps"]' in body.replace("'", '"')
    i = body.index("_page_meta(offset,")
    assert "total_exps" in body[i:i + 120], (
        "страница не знает итога — подпись «из M» была бы по показанной "
        "странице")


def test_the_screen_asks_for_the_next_page():
    i = HTML.index("async function openStars(")
    body = HTML[i:HTML.index("// Оценку достоверности", i)]
    assert "openStarsMore()" in body, "кнопки «ещё» нет"
    assert "moreBtn(STARS_EXPS.length, STARS_EXPS_TOTAL" in body
    j = HTML.index("async function openStarsMore(")
    more = HTML[j:HTML.index("async function openStars(", j)]
    assert "offset=' + STARS_EXPS.length" in more, (
        "следующая страница просится не от числа показанных строк")
    assert "d.total_exps" in more, "итог после догрузки берётся из ответа"

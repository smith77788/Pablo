"""Регресс: выпадашка не показывает список с прошлого открытия экрана.

Экран открывается, уходит в сеть за списком и заполняет `<select>` ответом. Всё,
что лежало в выпадашке с прошлого открытия, висит там до ответа сервера — и по
нему можно выбрать и отправить. Не гипотеза: этот же баг уже чинили в
`_gfLoadAccounts`, где комментарий объясняет цену («в выпадашке висели аккаунты с
ПРОШЛОГО открытия экрана»).

Здесь закреплены выпадашки, которые молчали так же:
  * `crChannel`  — каналы в «Позициях канала»: выбирался устаревший канал;
  * `bfEcosystem`— экосистемы в фабрике ботов: бот привязывался к той, что
                   осталась на экране с прошлого раза;

Общего храповика на это НЕ ставим сознательно. Пробовали два: «до запроса что-то
записать в экран» проходил вхолостую (открывашка чистила соседние поля, и правило
выполнялось, пока выпадашка оставалась старой), а «зачистить всё, что заполняется
после ответа» давал 38 находок на 109 открывашек — почти все ложные, это счётчики
`m-*-val` на карточке меню, которым положено обновляться после загрузки. Детектор
с такой долей ложных срабатываний живёт до первого неудобства, после чего его
отключают вместе с защитой. Поэтому проверяем поимённо то, что проверено руками.
"""
from __future__ import annotations

import re

import pytest

from tests.miniapp_source import miniapp_source

# выпадашка → функция, которая её наполняет.
#
# Для фабрики ботов это `_bfLoadEcosystems`, а не `openBotFactory`: открывашку
# разбили на загрузчики, и сам `openBotFactory` в сеть больше не ходит. Тест об
# этом не узнал и краснел «проверка устарела» — ровно то, что он и должен был
# сказать, но увидел это не человек, а CI, который в те дни тестов не прогонял
# вовсе.
CASES = {
    "crChannel": "openChannelRanks",
    "bfEcosystem": "_bfLoadEcosystems",
}


def _body(fn: str) -> str:
    src = miniapp_source()
    m = re.search(r"^(?:async )?function " + re.escape(fn) + r"\s*\(", src, re.M)
    assert m, f"функция {fn} не найдена"
    i = src.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i:j + 1]
    raise AssertionError(f"не закрылось тело {fn}")


def _read_marker(fn: str) -> str:
    return "await api("


@pytest.mark.parametrize("sel_id,fn", sorted(CASES.items()))
def test_select_is_cleared_before_the_request(sel_id, fn):
    body = _body(fn)
    marker = _read_marker(fn)
    assert marker in body, f"{fn} больше не ходит в сеть — проверка устарела"
    head = body[:body.index(marker)]
    assert sel_id in head, (
        f"{fn} уходит в сеть, не тронув выпадашку {sel_id}: до ответа сервера там "
        "лежит список с прошлого открытия экрана, и по нему можно выбрать"
    )
    # Годных защит две, и вторая не слабее первой: либо выпадашку
    # ПЕРЕЗАПИСАЛИ (innerHTML), либо ВЫКЛЮЧИЛИ до ответа — выключенная
    # выпадашка не даёт выбрать прошлый список, а это и есть цена бага.
    assert re.search(r"innerHTML\s*=", head) or re.search(r"disabled\s*=\s*true", head), (
        f"{fn} упоминает {sel_id} до запроса, но ни не перезаписывает её, ни "
        "не выключает: до ответа сервера по прошлому списку можно выбрать"
    )


@pytest.mark.parametrize("sel_id,fn", sorted(CASES.items()))
def test_select_is_actually_filled_from_the_response(sel_id, fn):
    """Иначе проверка выше стерегла бы выпадашку, которую никто не наполняет."""
    body = _body(fn)
    tail = body[body.index(_read_marker(fn)):]
    # Элемент берут ДО запроса (это проверено тестом выше: его id стоит в
    # голове), а после ответа пишут в уже взятую переменную. Поэтому искать в
    # хвосте сам id нельзя — так проверка краснела на коде, который как раз
    # и делает всё правильно.
    assert re.search(r"innerHTML\s*=", tail), (
        f"{sel_id} больше не наполняется ответом в {fn}")
    assert "<option" in tail, f"в {fn} после запроса не кладут <option>"



def test_geo_search_empties_old_catalogue_and_ignores_outdated_responses():
    """The old select was replaced by an independent search session per open."""
    body = _body("gpPickDestination")
    wait = body.index("await api(")
    assert body.index("list.replaceChildren()") < wait
    assert wait < body.index("version!==turn") < body.index("for(const e of items)")
    oninput = body[body.index("query.oninput"):]
    assert oninput.index("turn++") < oninput.index("timer=setTimeout")
    assert "list.replaceChildren()" in oninput
    creation = _body("openGpCreateModal")
    assert "gpEcoPick" in creation and "gpEcosystems" not in creation

"""У плитки каталога есть место под число — и у десяти оно пустовало всегда.

РАЗРЫВ. Каталог «Все функции» (экран `s-more`) — это и есть боковое меню:
`buildDrawer()` строит его из плиток этого экрана. У каждой плитки есть
место под живое число (`<div class="mgmt-tile-val" id="m-…">`), и CSS прячет
его пустым (`.mgmt-tile-val:empty{display:none}`).

Наполняли это место САМИ ЭКРАНЫ, каждый свой, в момент своей загрузки:
`txt('m-acc-cnt', …)` в `screens/accounts_list.js`, `txt('m-infra-val', …)`
в `screens/infra.js`. Отсюда два следствия.

Первое: у десяти плиток наполнителя не было вообще — Дашборд, Операции,
Аналитика аудитории, Уведомления, Боты, Короткие ссылки, Облако, Сценарии,
Сетки, Мотор роста. Место есть, стиль есть, числа нет. Тот же класс, что
пустой журнал касаний и предложение Хранилища, которое никто не звал.

Второе, и оно про все плитки: число появлялось только после того, как
владелец УЖЕ сходил на этот экран. Каталог нужен, чтобы решить, куда идти, а
числа отвечали на этот вопрос лишь там, где идти уже незачем.

Правило, которое держит этот набор: числа приходят ОДНОЙ дверью при открытии
каталога; каждый счётчик скоупится по владельцу в самом запросе; сломанный
счётчик не гасит остальные, и его отсутствие значит «не знаю» (плитка
молчит), а не ноль.
"""
from __future__ import annotations

import ast
import os
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_html  # noqa: E402

API = (ROOT / "services" / "mini_app_catalog.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "catalog_counters.js").read_text(encoding="utf-8")
HTML = miniapp_html()

# Плитки, у которых наполнителя не было вовсе. Два скрытых пережитка
# (`m-deal-cnt`, `m-semantic-val`) в список НЕ входят: они лежат в блоке
# «Скрытые элементы для обратной совместимости» и числа не показывают.
WAS_BLANK = (
    "m-ops-cnt", "m-dash-val", "m-audana-val", "m-notif-cnt", "m-bots-cnt",
    "m-links-cnt", "m-cloud-val", "m-workflow-val", "m-netbuild-val",
    "m-growthhub-val",
)


def test_the_door_exists():
    assert "/api/miniapp/catalog_counters" in api_routes(), (
        "двери к числам каталога нет — плитки снова будут пустыми")


def test_every_blank_tile_now_has_a_filler():
    for tile in WAS_BLANK:
        assert f'id="{tile}"' in HTML, f"плитка {tile} исчезла из каталога"
        assert tile in SCREEN, (
            f"у плитки {tile} место под число есть, а наполнителя нет — "
            "именно так она и пустовала")


def test_the_catalog_asks_for_the_numbers_when_it_opens():
    assert "loadCatalogCounters" in HTML, (
        "числа считаются, но никто их не просит — тот же тупик, что был")
    assert '<script src="screens/catalog_counters.js"></script>' in HTML, (
        "файл не подключён: вызов бросит ошибку, а не покажет числа")
    # Хук стоит именно на открытии каталога, а не где попало.
    i = HTML.index("if (tab === 'more')")
    assert "loadCatalogCounters" in HTML[i:i + 400], (
        "вызов не привязан к открытию каталога")


def test_an_unknown_counter_leaves_the_tile_alone():
    """Ноль и «не знаю» — разные утверждения, и путать их нельзя."""
    assert "hasOwnProperty.call(c, key)" in SCREEN, (
        "отсутствующий счётчик подставит ноль — плитка соврёт «пусто» там, "
        "где число просто не посчиталось")
    assert "log.debug" in API and "return key, None" in API, (
        "сломанный счётчик не возвращает «не знаю»")


def test_one_broken_counter_does_not_blank_the_rest():
    """Девять исправных счётчиков не должны зависеть от одного сломанного."""
    assert "asyncio.gather" in API, "счётчики считаются по очереди"
    body = API[API.index("async def _one("):API.index("async def catalog_counters(")]
    assert "except Exception" in body, (
        "сбой одного запроса уронит весь ответ — каталог останется пустым")


def test_every_counter_takes_the_owner():
    """Скоуп держится запросом. Счёт по всей платформе — утечка."""
    # Берём сам литерал реестра через ast, а не регуляркой по тройным
    # кавычкам: один счётчик записан в одну строку, и регулярка его
    # пропустила — восемь из девяти, то есть измеритель молча не смотрел
    # на один из запросов.
    tree = ast.parse(API)
    reg = next(
        n.value for n in ast.walk(tree)
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "_COUNTERS")
    pairs = ast.literal_eval(reg)
    sqls = [sql for _key, sql in pairs]
    assert len(sqls) >= 9, f"запросов найдено {len(sqls)} — измеритель смотрит не туда"
    for sql in sqls:
        assert "owner_id=$1" in sql, (
            "счётчик считает чужие строки:\n" + sql.strip()[:200])
    # Боты скоупятся общей дверью видимости, а не своим условием.
    assert "_BOTS_VISIBLE_SQL" in API, (
        "у ботов свой скоуп вместо общей двери — две правды о видимости")


def test_the_numbers_are_in_russian():
    """Владелец не читает по-английски — подписи чисел пишутся здесь."""
    # Подписи берём ТОЛЬКО из карты вида: остальные строки файла — это id
    # плиток и путь ручки, и требовать от них русского бессмысленно
    # (первая версия так и покраснела на куске кода, пойманном регуляркой
    # через границу строки).
    view = SCREEN[SCREEN.index("const CAT_CNT_VIEW"):SCREEN.index("const CAT_CNT_IDS")]
    # Без переводов строки в классе: иначе регулярка склеивает закрывающую
    # кавычку одной строки с открывающей следующей и ловит кусок КОДА.
    labels = re.findall(r"'([^'\n]{3,})'", view)
    assert len(labels) >= 10, (
        f"подписей в карте вида {len(labels)} — часть чисел печатается "
        "без слов, то есть «5» без «чего»")
    for label in labels:
        if not re.search(r"[A-Za-zа-яА-Я]", label):
            continue  # разделитель вида ' · ' — в нём букв нет вовсе
        assert re.search(r"[а-яА-Я]", label), (
            f"английская подпись на плитке каталога: {label}")


def test_the_drawer_gets_the_numbers_too():
    """Каталог и боковое меню — одни и те же плитки (CLAUDE.md)."""
    assert "buildDrawer" in SCREEN, (
        "меню строится из плиток каталога и не пересобирается — числа "
        "видны только в каталоге")


# ── Живая база ───────────────────────────────────────────────────────────────
#
# Проверка текста запроса не проверяет, что база его примет (CLAUDE.md).
# Здесь важны обе вещи: что каждый из десяти запросов ВЫПОЛНЯЕТСЯ, и что он
# считает только своего владельца. Декораль тоже важна: `SUM(clicks)` и
# `SUM(size_bytes)` приходят из asyncpg как Decimal, а `_json_resp` отдаёт
# Decimal СТРОКОЙ — число на плитке стало бы текстом «0».

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")

import pytest  # noqa: E402

live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


@live
def test_every_counter_runs_on_a_real_database_and_counts_only_mine():
    import asyncio

    import asyncpg

    tree = ast.parse(API)
    reg = next(
        n.value for n in ast.walk(tree)
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "_COUNTERS")
    pairs = ast.literal_eval(reg)

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            mine, theirs = 990101, 990102
            await conn.execute(
                "DELETE FROM unified_contacts WHERE owner_id = ANY($1::bigint[])",
                [mine, theirs])
            await conn.execute(
                "INSERT INTO unified_contacts (owner_id, first_name) "
                "VALUES ($1,'мой'), ($2,'чужой'), ($2,'чужой-2')", mine, theirs)
            broken, values = [], {}
            for key, sql in pairs:
                try:
                    row = await conn.fetchrow(sql, mine)
                except Exception as exc:  # запрос база НЕ приняла
                    broken.append(f"{key}: {type(exc).__name__}: {exc}")
                    continue
                values[key] = {k: int(v or 0) for k, v in dict(row).items()}
            await conn.execute(
                "DELETE FROM unified_contacts WHERE owner_id = ANY($1::bigint[])",
                [mine, theirs])
            return broken, values
        finally:
            await conn.close()

    broken, values = asyncio.run(run())
    assert not broken, "база не приняла запрос счётчика:\n  " + "\n  ".join(broken)
    assert len(values) == len(pairs), "часть счётчиков не вернула строку"
    # Два чужих контакта рядом с одним моим: счётчик обязан сказать «1».
    assert values["audience"]["total"] == 1, (
        f"счётчик аудитории вернул {values['audience']['total']} вместо 1 — "
        "он считает чужие контакты")
    # Приведение к int обязано сработать на Decimal (SUM): иначе число
    # уехало бы на экран строкой.
    assert isinstance(values["links"]["clicks"], int)
    assert isinstance(values["cloud"]["bytes"], int)



def test_catalog_counter_refresh_on_mobile():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "--test", "--test-name-pattern=catalog counters",
         "deploy/scripts/check_resource_card_renewal_dom.mjs"],
        cwd=ROOT,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=80,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr

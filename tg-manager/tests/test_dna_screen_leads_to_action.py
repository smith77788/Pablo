"""ДНК аудитории: факты ведут к действию, а советы не врут.

Экран «🧬 ДНК аудитории» был стеной фактов: пик активности, риск оттока,
вовлечённость, темы — и ни одной кнопки. Советы движка приходят с HTML-
разметкой (их шлёт бот с parse_mode), а экран экранировал всё подряд, и
владелец читал «<b>Лучшее время публикации:</b>» прямо в тексте.

Хуже того, один совет вёл на команду /track_post, которой в проекте нет
вообще: таблица content_performance не заполняется ничем
(track_content_performance не вызывается ниоткуда), поэтому «лучшие форматы»
всегда пусты. Совет заменён честной формулировкой.

И главное: совет «запустите реактивационную рассылку» нельзя было выполнить —
сегмента «спящие» в рассылках не существовало. Он добавлен, и тест держит
паритет: словарь сегментов живёт в ЧЕТЫРЁХ местах, и ключ, забытый в одном из
них, означает, что экран предлагает сегмент, который операция молча
проигнорирует.
"""
from __future__ import annotations

import os
import re

from tests.miniapp_source import miniapp_source
from tests.worker_source import worker_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = miniapp_source()


def _src(rel: str) -> str:
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def _fn(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", HTML)
    assert m, f"функция {name} не найдена"
    i = HTML.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[i:j + 1]
    raise AssertionError(name)


# Условия сегментов аудитории были ПРОДУБЛИРОВАНЫ: по копии в расписании
# рассылки и в общей двери (`services/broadcaster.py`), по копии в отправке и в
# предпросмотре получателей (`services/mini_app_broadcast.py`), плюс четвёртый
# список тех же ключей кортежем в проверке A/B-рассылки. Пока копии совпадали
# слово в слово, тест сверял их между собой — и это была единственная защита от
# того, что «Спящие» в предпросмотре и «Спящие» в отправке окажутся разными
# аудиториями.
#
# 29.11.2026 копии сведены в одну: определение живёт в
# `broadcaster.BROADCAST_SEGMENTS`, остальные его импортируют. Поэтому правило
# изменилось по сути: сверять больше нечего, надо следить, чтобы вторая копия
# не появилась снова. Исполнитель операций (`services/op_worker.py`) приехал к
# этому раньше остальных — он импортировал общий список ещё до этой правки, и
# прежняя версия теста требовала от него СВОЮ копию, то есть краснела на
# улучшении.
SEG_HOME = "services/broadcaster.py"
SEG_USERS = ("services/op_worker.py", "services/mini_app_broadcast.py")
# Форма определения: ключ сегмента -> кусок SQL с условием.
SEG_BLOCK = re.compile(r'\{\s*\n\s*"active_7d":.*?\n\s*\}', re.S)


def test_the_segment_conditions_live_in_exactly_one_place():
    """Вторая копия означает, что «Спящие» станут двумя аудиториями."""
    home = _src(SEG_HOME)
    blocks = SEG_BLOCK.findall(home)
    assert len(blocks) == 1, (
        f"{SEG_HOME}: определений словаря сегментов {len(blocks)}, ждём одно")
    assert "BROADCAST_SEGMENTS = {" in home, "общее имя пропало"
    keys = frozenset(re.findall(r'"(\w+)":\s*" AND', blocks[0]))
    assert keys == {"active_7d", "active_30d", "inactive_14d"}, sorted(keys)
    for rel in SEG_USERS:
        # Воркер — ядро вместе с драйверами services/op_drivers (R7).
        src = worker_source() if rel == "services/op_worker.py" else _src(rel)
        assert not SEG_BLOCK.findall(src), (
            f"{rel}: словарь сегментов списан себе заново — сводите его к "
            f"{SEG_HOME}")
        # 13.12.2026: у сегмента по ТЕГУ есть параметр, а таблица окон его
        # держать не может, поэтому дверь стала функцией
        # (`segment_clause` / `is_subset_segment` / `is_known_segment`).
        # Правило то же — сегменты берутся из общего дома, а не из своей
        # копии, — но теперь общим может быть и имя функции.
        assert any(name in src for name in (
            "BROADCAST_SEGMENTS", "segment_clause", "is_subset_segment",
            "is_known_segment")), (
            f"{rel}: общий список не импортируется, а сегменты где-то берутся")


def test_the_detector_would_see_a_second_copy():
    """Пробник: мерка обязана находить копию, а не только отсутствие её."""
    copy = ('x = {\n    "active_7d": " AND a",\n    "active_30d": " AND b",\n'
            '    "inactive_14d": " AND c",\n}')
    assert SEG_BLOCK.findall(copy), "мерка не видит заведомую копию"
    assert not SEG_BLOCK.findall('cond = BROADCAST_SEGMENTS.get(segment, "")')


def test_no_segment_key_is_listed_by_hand_next_to_the_shared_map():
    """Список ключей кортежем — та же вторая копия, только незаметная.

    Проверка A/B-рассылки писала `("all", "active_7d", "active_30d",
    "inactive_14d")` руками: добавленный в общий словарь сегмент такая проверка
    отбивала бы как «неизвестный», то есть новый сегмент работал бы везде,
    кроме A/B.
    """
    src = _src("services/mini_app_broadcast.py")
    assert '"active_30d", "inactive_14d")' not in src, (
        "ключи сегментов снова перечислены руками — сверяйте с общим словарём")


def test_the_sleeping_segment_can_be_chosen_in_the_form():
    assert 'value="inactive_14d"' in HTML, "сегмент спящих нельзя выбрать в форме"


def test_sleeping_segment_catches_users_who_never_came_back():
    """last_seen IS NULL — это тоже спящий, иначе половина аудитории выпадет."""
    sql = re.search(r'"inactive_14d": "([^"]+)"', _src("services/broadcaster.py")).group(1)
    assert "last_seen IS NULL" in sql
    assert "14 days" in sql


def test_no_recommendation_points_at_a_command_that_does_not_exist():
    """В комментарии про неё написать можно, в тексте для владельца — нет."""
    code = "\n".join(ln for ln in _src("services/audience_dna.py").splitlines()
                     if not ln.lstrip().startswith("#"))
    assert "/track_post" not in code, "совет ведёт на несуществующую команду"
    assert "track_post" not in HTML


def test_recommendations_are_not_shown_as_raw_tags():
    assert "function _dnaRecHtml(" in HTML, "советы рендерятся сырым esc()"
    body = _fn("_dnaRecHtml")
    assert "esc(" in body, "разметка вставляется без экранирования"
    assert "&lt;(\\/?b)&gt;" in body or "&lt;(\\\\/?b)&gt;" in body, \
        "возвращается не только <b>"
    prof = _fn("_renderDnaProfile")
    assert "_dnaRecHtml(r)" in prof
    assert "${esc(r)}" not in prof


def test_peak_hour_schedules_a_broadcast():
    prof = _fn("_renderDnaProfile")
    assert "dnaBcastAtPeak(" in prof, "пик активности никуда не ведёт"
    f = _fn("dnaBcastAtPeak")
    assert "openBcastForBot(" in f
    assert "bcastSchedule" in f, "час пика не попадает в расписание рассылки"
    assert "while (mins <= 0) mins += 1440;" in f, \
        "прошедший сегодня час дал бы отрицательную задержку"


def test_churn_opens_a_reactivation_broadcast():
    prof = _fn("_renderDnaProfile")
    assert "dnaReactivate()" in prof, "риск оттока — просто число"
    f = _fn("dnaReactivate")
    assert "inactive_14d" in f, "реактивация уходит не тому сегменту"
    assert "updateBcastRecip()" in f, "счётчик получателей останется от прошлого сегмента"


def test_empty_profile_offers_to_compute():
    prof = _fn("_renderDnaProfile")
    assert "recomputeDna()" in prof, "«не вычислено» без кнопки — тупик"


def test_dna_errors_offer_a_retry():
    for name in ("openDnaDetail", "recomputeDna", "openAudienceDna"):
        body = _fn(name)
        assert re.search(r"errHtml\(errRu\(e\)\s*,", body), f"{name}: ошибка без «Повторить»"

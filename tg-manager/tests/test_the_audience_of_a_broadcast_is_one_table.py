"""«Спящие» в продукте — ОДНА аудитория, а не одна на каждый путь рассылки.

Условия сегментов рассылки живут в `broadcaster.BROADCAST_SEGMENTS`, и
докстринг рядом с ними объясняет, почему это один список: условие стояло
только внутри исполнителя рассылки, и каждый второй путь, которому нужна та же
аудитория, выбирал между «взять всех» и «списать условие себе».

Копию всё равно завели — в `services/mini_app_widgets.py`, со словами «те же,
что у рассылки текста». Пока значения совпадали, вреда не было видно; цена
копии в том, что порог «спящих» правят в одном месте, и «Спящие» становятся
двумя разными аудиториями: у рассылки текста одной, у рассылки виджета другой.
Владелец при этом видит один и тот же чип с одним и тем же словом.

Поэтому ратчет на класс: интервал времени в условии по `last_seen` для
аудитории рассылки пишется в одном файле. Новый путь рассылки импортирует
таблицу, а не переписывает её.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
CANON = ROOT / "services" / "broadcaster.py"

# Ищем не всякую таблицу срезов и не всякое сравнение по `last_seen`: в
# продукте есть законные соседи с ДРУГИМ словарём и другими подписями
# (`auto_funnel.LAUNCH_SEGMENTS` — «Не заходили больше 30 дней», и порог стоит
# прямо в подписи, которую видит владелец). Копия — это переписанное условие
# под ТЕМ ЖЕ ключом, который владелец видит как один и тот же чип рассылки.
#
# Первая версия измерителя искала любое `last_seen >= now()` и дала
# шестнадцать находок в зрелом коде, из которых копией не была ни одна; вторая
# искала любую таблицу «ключ → условие» и нашла законного соседа. Правится
# измеритель, а не код — третий раз на этом же правиле из CLAUDE.md.
_CANON_KEYS = ("active_7d", "active_30d", "inactive_14d")
_COPY = re.compile(
    r"""["'](?:%s)["']\s*:\s*["']\s*AND\s""" % "|".join(_CANON_KEYS))


def _files():
    for base in ("services", "bot", "database"):
        for path in sorted((ROOT / base).rglob("*.py")):
            yield path


def test_the_segment_conditions_live_in_one_file():
    guilty = []
    for path in _files():
        if path == CANON:
            continue
        src = path.read_text(encoding="utf-8")
        for i, line in enumerate(src.split("\n"), 1):
            if line.lstrip().startswith("#"):
                continue
            if _COPY.search(line):
                guilty.append(f"{path.relative_to(ROOT)}:{i}")
    assert not guilty, (
        "условие сегмента аудитории написано вне broadcaster.BROADCAST_SEGMENTS: "
        + ", ".join(guilty)
        + ". Импортируйте таблицу, а не переписывайте её: иначе «Спящие» в "
        "двух путях рассылки станут двумя разными аудиториями, а владелец "
        "увидит один и тот же чип")


def test_the_widget_broadcast_reads_the_canonical_table():
    src = (ROOT / "services" / "mini_app_widgets.py").read_text(encoding="utf-8")
    assert "from services.broadcaster import BROADCAST_SEGMENTS" in src, (
        "рассылка виджета снова держит свою таблицу аудиторий")
    from services.broadcaster import BROADCAST_SEGMENTS as canon
    from services.mini_app_widgets import BROADCAST_SEGMENTS as widget
    assert widget["all"] == "", "«вся аудитория» обязана быть пустым условием"
    for key, cond in canon.items():
        assert widget[key] == cond, f"аудитория {key} разошлась с канонной"


def test_the_measure_sees_a_copy():
    """Пробник: заведомая копия обязана находиться, а сосед — нет."""
    assert not _COPY.search(
        "\"inactive_30d\": \" AND last_seen < NOW() - INTERVAL '30 days'\","), (
        "измеритель считает копией срез воронки: у него свой словарь и своя "
        "подпись с порогом, которую владелец читает целиком")
    assert _COPY.search(
        '    "active_7d": " AND last_seen >= now() - interval \'7 days\'",')
    assert _COPY.search(
        '"inactive_14d": " AND (last_seen IS NULL OR last_seen < now() '
        "- interval '14 days')\",")
    assert not _COPY.search(
        "rows = await pool.fetch('SELECT user_id FROM bot_users')")
    # И обратный пробник площади: обычное сравнение по last_seen в запросе
    # статистики копией таблицы НЕ является.
    assert not _COPY.search(
        "\"SELECT COUNT(*) FROM bot_users WHERE last_seen >= now() "
        "- interval '7 days'\"")


def test_the_canonical_table_is_still_where_we_say():
    from services.broadcaster import BROADCAST_SEGMENTS as canon
    assert set(canon) >= {"active_7d", "active_30d", "inactive_14d"}, (
        "канонная таблица аудиторий переехала — поправьте и ратчет")

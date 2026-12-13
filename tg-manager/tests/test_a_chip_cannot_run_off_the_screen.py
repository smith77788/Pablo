"""Подпись чипа не уезжает за край экрана — она переносится.

РАЗРЫВ. `.lf-chip` был `flex:none` + `white-space:nowrap` без потолка ширины,
а полоса чипов (`.lf-chips`) не прокручивается — у неё `flex-wrap:wrap`.
Значит чип длиннее экрана не сжимался, не переносился и не прокручивался:
хвост подписи просто пропадал, причём БЕЗ многоточия — бесследно. Найдено
рендером: на экране «Новые люди» 25 чипов кончались на x=453 при окне 390.

Почему это не мелочь: подписи чипов приходят С СЕРВЕРА — срез списка каналов,
исходы шага операции, источники в «Новых людях». Длину фронт не знает, и
проверить её на глаз нельзя. Обрезать молча — то же «часть выдана за целое»,
что и усечённые списки.

Правило: чип не шире экрана и при нужде переносит текст. Высота растёт,
зато подпись видна целиком.
"""
from __future__ import annotations

import re

from tests.miniapp_source import miniapp_html


def _chip_rule() -> str:
    html = miniapp_html()
    m = re.search(r"\.lf-chip\{([^}]*)\}", html)
    assert m, "правило .lf-chip пропало — чипы рисует что-то другое"
    return m.group(1)


def test_a_long_chip_label_wraps_instead_of_vanishing():
    rule = _chip_rule()
    assert "max-width:100%" in rule, (
        "у чипа нет потолка ширины: подпись длиннее экрана уедет за край")
    assert "white-space:nowrap" not in rule, (
        "`white-space:nowrap` вместе с `flex:none` и без прокрутки означает, "
        "что хвост длинной подписи пропадает бесследно")


def test_the_strip_of_chips_still_wraps_rather_than_scrolls():
    """Если полосу когда-нибудь сделают прокручиваемой, правило надо пересмотреть."""
    html = miniapp_html()
    m = re.search(r"\.lf-chips\{([^}]*)\}", html)
    assert m, "правило .lf-chips пропало"
    assert "flex-wrap:wrap" in m.group(1), (
        "полоса чипов больше не переносит строки — тогда у длинного чипа "
        "появляется прокрутка, и запрет nowrap надо пересматривать")


def test_the_probe_reads_a_real_rule():
    """Самопроверка: измеритель обязан видеть заведомо живые свойства чипа."""
    rule = _chip_rule()
    for prop in ("border-radius", "min-height", "padding"):
        assert prop in rule, (
            f"измеритель не видит {prop} у .lf-chip — он читает не то правило")

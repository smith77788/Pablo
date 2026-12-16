"""Запланированная рассылка бота: быстрые пресеты времени. Форма «📅 Новая
запланированная рассылка» имела только голое поле datetime-local, которое на
телефоне набирать муторно, хотя рассылки почти всегда ставят на «через час»,
«вечер», «завтра утром» или «через неделю». Теперь под полем есть чипы,
дёргающие общий помощник dtQuick('bs-datetime', …), который кладёт в поле
локальное время устройства (вечер не уходит в прошлое). Помощник общий — чтобы
другие формы с datetime-local могли переиспользовать ту же логику.
"""
import re
from pathlib import Path
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parents[1]
HTML = miniapp_source()


def test_broadcast_form_has_quick_preset_chips():
    for kind in ("'h1'", "'eve'", "'tom'", "'week'"):
        assert "dtQuick('bs-datetime'," + kind + ")" in HTML


def test_dt_quick_helper_fills_the_given_field_locally():
    m = re.search(r"\nfunction dtQuick\([\s\S]*?\n}\n", HTML)
    assert m, "dtQuick not found"
    body = m.group(0)
    # пишет в переданное поле, локальным временем устройства
    assert "getElementById(elId)" in body
    assert "toLocalInput(" in body
    # вечерний пресет не уходит в прошлое
    assert "d.setDate(d.getDate() + 1)" in body
    for kind in ("'h1'", "'eve'", "'tom'", "'week'"):
        assert kind in body

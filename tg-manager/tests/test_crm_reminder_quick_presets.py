"""CRM-карточка контакта: быстрые пресеты срока напоминания. Follow-up по сделке
почти всегда ставят «на завтра», «через несколько дней» или «через неделю-две»,
а datetime-local на телефоне набирать муторно. Под полем «Напоминание» теперь
ряд чипов, которые дёргают crmRemindQuick() и заполняют то же поле #crm-remind
локальным временем устройства (утро — 10:00), ничего не отправляя сами.
"""
import re
from pathlib import Path
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parents[1]
HTML = miniapp_source()


def test_reminder_field_has_quick_preset_chips():
    # пресеты стоят рядом с полем напоминания
    assert 'crmRemindQuick(' in HTML
    for kind in ("'tom'", "'d3'", "'w1'", "'w2'"):
        assert "crmRemindQuick(" + kind + ")" in HTML


def test_quick_preset_fills_the_reminder_field():
    m = re.search(r"\nfunction crmRemindQuick\([\s\S]*?\n}\n", HTML)
    assert m, "crmRemindQuick not found"
    body = m.group(0)
    # заполняет именно поле напоминания, локальным временем устройства
    assert "getElementById('crm-remind')" in body
    assert "toLocalInput(" in body
    # все четыре ветки присутствуют, срок считается прибавлением дней
    for kind in ("'tom'", "'d3'", "'w1'", "'w2'"):
        assert kind in body
    assert "d.setDate(d.getDate() + 7)" in body

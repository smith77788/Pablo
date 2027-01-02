"""Сохранённый сегмент показывает, КОГО он отбирает, а не только имя и число.

РАЗРЫВ. Экран сегментов печатал имя и размер: «Клиенты · 👥 412 контактов». Чем
«Клиенты» отличаются от «Клиентов-2», владелец вспомнить не мог, а рядом стоят
кнопки «✍️ Написать» и «➕ Пригласить» — то есть ошибка в выборе сегмента это
массовое сообщение не той аудитории. Фильтры сервер отдавал всегда (`filters` в
ответе), но сырым набором ключей, который на экране не прочитать.

Подписи собирает СЕРВЕР, рядом с разбором осей (`contacts_hub/segments.py`):
собери их экран у себя — они разошлись бы с разбором на первой новой оси, ровно
как уже разошёлся сборщик фильтров действия.
"""
import re

from tests.miniapp_source import js_function, py_function


def test_the_describer_covers_every_axis_the_parser_knows():
    from services.contacts_hub import segments as seg

    parsed = seg.segment_filters({
        "search": "иван", "tag": "vip", "favorite": "1", "premium": "1",
        "multi": "1", "mutual": "1", "with_phone": "1", "with_username": "1",
        "gender": "m", "crm_stage": "negotiation", "group_id": "3",
        "account_id": "7",
    })
    said = seg.describe_filters(parsed)
    # Каждая включённая ось обязана дать подпись: иначе сегмент описан не весь.
    assert len(said) >= 12, said
    # Каждая подпись по-русски. Исключение одно и оно имя собственное —
    # «Premium» (так эта метка называется и в Telegram, и на всех экранах).
    for line in said:
        assert re.search(r"[А-Яа-я@#«]", line) or "Premium" in line, line
    # Стадия — подписью из единого списка, а не ключом.
    assert any("Переговоры" in s for s in said), said


def test_an_empty_filter_says_so_and_not_nothing():
    from services.contacts_hub import segments as seg

    assert seg.describe_filters({}) == []
    assert "Весь справочник" in js_function("openSavedSegments")


def test_the_list_hands_those_labels_to_the_screen():
    fn = py_function("services/mini_app_uch.py", "uch_segments_list")
    assert "describe_filters(" in fn
    assert 'seg["filters_ru"]' in fn


def test_the_screen_prints_them_escaped():
    fn = js_function("openSavedSegments")
    assert "s.filters_ru" in fn
    assert "esc(s.filters_ru.join(" in fn


def test_the_measurer_sees_a_known_healthy_field():
    # Пробник: поле, которое экран печатал и раньше.
    assert "s.count" in js_function("openSavedSegments")

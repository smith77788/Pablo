"""Срез, который виден на экране контактов, — он же и срез массового действия.

ДВЕ НАХОДКИ ОДНОГО КЛАССА.

1. Срез «личные» существовал только в репозитории. Пометить контакт личным
   («вне рассылок и инвайтов») экран умел — и поштучно, и пачкой, — а СПИСКА
   помеченных не было нигде: `excluded_only` понимал только разбор фильтров на
   сервере, и ни один экран его не присылал. Снять пометку можно было лишь с
   того, кого удалось найти поиском по имени.

2. Фильтры действия собирались ВТОРЫМ кодом и молча отставали от списка.
   `_currentSegmentFilters` перечисляла оси руками и не знала про «📱 Телефон»,
   «С ником», группу и аккаунт; сервер (`segments.segment_filters`) не знал про
   первые две. То есть владелец, открывший срез «с телефоном» и нажавший
   «весь срез», отправлял сообщение ВСЕМУ справочнику. Это ровно тот класс,
   который CLAUDE.md называет самым дорогим: «вижу одно — действую по другому»
   на массовой операции.

Личные при этом в срез массового действия не превращаются никогда — в этом
смысл пометки; действие по такому срезу отбивается явным ответом.
"""
import re

from tests.miniapp_source import js_function, miniapp_html, py_function, miniapp_everything


def test_the_count_of_personal_contacts_is_counted():
    fn = py_function("services/contacts_hub/repository.py", "get_contact_stats")
    assert "excluded=TRUE" in fn
    # 24.12.2026: сводка считается ОДНИМ проходом (`fetchrow`), и счёт личных
    # приезжает его колонкой — не отдельной переменной, как было.
    assert "'excluded': r.get('excluded')" in fn


def test_the_screen_opens_that_slice():
    fn = js_function("contactFilterParams")
    assert "CONTACT_FILTER === 'excluded'" in fn
    assert "params.set('excluded_only', '1')" in fn
    assert "'excluded'" in js_function("loadContactStats")


def test_the_action_builds_its_filters_from_the_same_place():
    fn = js_function("_currentSegmentFilters")
    assert "contactFilterParams()" in fn
    # Ни одной собственной оси: перечень руками и был поломкой.
    assert "CONTACT_FILTER ===" not in fn
    assert "delete f.excluded_only;" in fn


def test_the_server_understands_every_axis_the_screen_can_show():
    fn = py_function("services/contacts_hub/segments.py", "segment_filters")
    for key in ("with_phone", "with_username", "group_id", "account_id",
                "favorite", "premium", "multi", "mutual", "crm_stage"):
        assert f'"{key}"' in fn, key


def test_the_saved_segment_keeps_those_axes():
    src = open("services/contacts_hub/repository.py", encoding="utf-8").read()
    keys = src[src.index("_SEG_FILTER_KEYS = ("):src.index("def _clean_filters")]
    for key in ("with_phone_only", "with_username_only", "group_id", "account_id"):
        assert key in keys, key


def test_a_mass_action_never_targets_the_personal_slice():
    fn = js_function("_segmentTargetInit")
    assert "CONTACT_FILTER === 'excluded'" in fn
    assert "return null;" in fn
    assert re.search(r"[А-Яа-я]", fn)


def test_the_measurer_sees_a_known_healthy_axis():
    # Пробник: ось, которая доезжала до действия и раньше.
    assert "f.gender" in js_function("_currentSegmentFilters") or \
        "gender" in js_function("contactFilterParams")
    assert "excluded_only" in miniapp_everything()

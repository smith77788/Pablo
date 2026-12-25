"""Состав сохранённого сегмента можно ОТКРЫТЬ, а не только довериться подписи.

Карточка сегмента предлагала сразу «✍️ Написать» и «➕ Пригласить» — то есть
массовую отправку аудитории, которую владелец на экране ни разу не видел.
Имя сегмента придумывает он сам, а фильтры за месяц забываются; ошибка здесь
стоит не неверной цифры, а сообщения не тем людям.

Теперь у списка контактов есть режим просмотра сегмента: ручка `/uch/contacts`
принимает `segment_id`, берёт фильтры сегмента ИЗ БАЗЫ (а не с экрана), и то же
самое действие по срезу уходит как `saved_segment_id` — тем же путём, что и
кнопки на карточке. Иначе «вижу одно — пишу другому» вернулось бы на первой же
правке чипов.
"""
import re

from tests.miniapp_source import js_function, miniapp_source, py_function


def test_the_contacts_route_accepts_a_saved_segment_id():
    fn = py_function("services/mini_app_uch.py", "uch_contacts")
    assert 'request.query.get("segment_id")' in fn
    assert "get_segment_filters" in fn
    assert "seg_filters" in fn


def test_a_foreign_or_missing_segment_is_a_plain_404():
    """Чужой id сегмента — «не найдено», а не чужой срез и не 500."""
    fn = py_function("services/mini_app_uch.py", "uch_contacts")
    assert "Сегмент не найден" in fn
    assert "404" in fn
    # Фильтры берутся по владельцу, а не по одному id.
    assert re.search(r"get_segment_filters\(\s*pool,\s*uid,\s*seg_id\s*\)", fn)


def test_the_route_says_which_segment_it_answered_with():
    fn = py_function("services/mini_app_uch.py", "uch_contacts")
    assert '"segment_id"' in fn or "'segment_id'" in fn
    assert "segment_ru" in fn


def test_the_saved_segment_card_has_a_way_to_see_its_people():
    fn = js_function("openSavedSegments")
    assert "viewSavedSegment(" in fn
    assert "Кто внутри" in fn


def test_viewing_a_segment_asks_the_server_for_that_segment_only():
    """Пока включён просмотр сегмента, чипы экрана в запрос не попадают."""
    fn = js_function("contactFilterParams")
    assert "CONTACT_SEGMENT" in fn
    m = re.search(r"if \(CONTACT_SEGMENT\).*?return params;", fn, re.S)
    assert m, "ранний возврат по сегменту обязателен — иначе к сегменту примешиваются чипы"
    assert "segment_id" in m.group(0)
    # Ранний возврат стоит ДО первого чипа, иначе он ничего не отсекает.
    assert fn.index("CONTACT_SEGMENT") < fn.index("CONTACT_FILTER")


def test_a_mass_action_hits_exactly_the_segment_being_viewed():
    fn = js_function("_segmentTargetInit")
    assert "CONTACT_SEGMENT" in fn
    assert "mode:'saved'" in fn
    body = js_function("_segmentBody")
    assert "saved_segment_id" in body


def test_entering_the_segment_view_drops_the_screen_filters():
    fn = js_function("viewSavedSegment")
    for name in ("CONTACT_FILTER", "CONTACT_GENDER", "CONTACT_STAGE",
                 "CONTACT_GROUP", "CONTACT_ACCOUNT"):
        assert name + " = null" in fn, name
    assert "CONTACT_SELECTED.clear()" in fn


def test_the_banner_names_the_segment_and_lets_it_be_dropped():
    fn = js_function("cgRenderBanner")
    assert "CONTACT_SEGMENT" in fn
    assert "Сегмент" in fn
    assert "contactClearSegment()" in fn
    off = js_function("contactClearSegment")
    assert "CONTACT_SEGMENT = null" in off
    assert "loadContacts()" in off


def test_the_plain_contacts_screen_is_not_stuck_in_a_segment():
    """Обычный вход в контакты снимает просмотр — иначе он прилипает навсегда."""
    src = miniapp_source()
    m = re.search(r"function openContacts\(\)[^\n]*", src)
    assert m and "CONTACT_SEGMENT = null" in m.group(0)

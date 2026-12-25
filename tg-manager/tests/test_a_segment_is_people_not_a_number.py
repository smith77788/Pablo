"""Сегмент аудитории — это люди, а не число на экране.

Экран «Аудитория бота» показывал сегменты бота («Лидеры», «Спящие») с числом и
долей и на этом заканчивался: открыть этих людей было нечем. Людей сегмента
отдаёт ручка `/api/miniapp/audience_analytics/segment`, и она с самого начала
умела считать срез ПО БОТУ — только бот до неё не доезжал, а сам экран
сегмента печатал владельцу совет «сузьте сегмент по боту», которому не
соответствовала ни одна дверь продукта.

Два условия, без которых дверь снова станет числом:

* сегмент несёт КЛЮЧ. Имя сегмента русское («Спящие»), а дверь к людям идёт по
  ключу (`dormant`) — без ключа строка не знает, кого открывать.
* ручка принимает `bot_id` и проверяет владельца. Чужой бот обязан быть 404, а
  не тихим платформенным срезом, выданным под видом среза бота.
"""
from __future__ import annotations

import re

from tests.miniapp_source import api_function, js_function


def test_a_segment_carries_its_key():
    from services.audience_analytics import SEGMENT_PREDICATES, AudienceSegment
    assert "key" in AudienceSegment.__dataclass_fields__, (
        "у сегмента снова нет ключа — строка не знает, кого открывать")
    import inspect

    import services.audience_analytics as aa
    src = inspect.getsource(aa.segment_audience)
    assert "key=count_key" in src, (
        "ключ сегмента не заполняется из того же имени, по которому считается"
        " условие — экран открыл бы не тот сегмент")
    assert set(SEGMENT_PREDICATES) >= {"leaders", "dormant"}, (
        "словарь сегментов переехал — поправьте и дверь")


def test_the_route_hands_the_key_to_the_screen():
    body = api_function("audience_segment")
    assert '"key": s.key' in body, (
        "ручка сегментов бота не отдаёт ключ — строка останется числом")


def test_the_members_route_takes_a_bot_and_checks_the_owner():
    body = api_function("audience_segment_members")
    assert re.search(r"bot_id\s*=\s*int\(_raw_bot\)", body), (
        "срез людей сегмента больше не сужается по боту")
    assert "_owns_bot" in body, (
        "чужой бот отдал бы платформенный срез под видом среза бота")
    assert "segment_members(pool, uid, key, limit, bot_id)" in body
    assert "segment_member_count(pool, uid, key, bot_id)" in body, (
        "итог считается без бота, а список — с ботом: число и список "
        "разошлись бы")


def test_the_helpers_can_narrow_by_bot():
    import inspect

    import services.audience_analytics as aa
    for fn in (aa.segment_members, aa.segment_member_count):
        assert "bot_id" in inspect.signature(fn).parameters, (
            f"{fn.__name__} больше не умеет срез по боту")


def test_the_segment_row_opens_its_people():
    body = js_function("_apbSegments")
    assert "openAudSegmentForBot(" in body, (
        "строка сегмента снова тупик: число есть, людей не открыть")
    assert "s.key" in body, "строка открывает сегмент не по ключу"
    opener = js_function("openAudSegmentForBot")
    assert opener, "двери к людям сегмента бота нет"
    load = js_function("loadAudSegment")
    assert "bot_id=" in load, "срез людей запрашивается без бота"


def test_the_screen_does_not_advise_what_it_cannot_do():
    load = js_function("loadAudSegment")
    assert "_AUDSEG.bot" in load, (
        "экран не различает платформенный срез и срез бота, а совет «сузьте "
        "сегмент по боту» печатал бы и тому, кто уже в срезе бота")

"""Рассылка не умела «только тем, у кого стоит #опт».

Аудитории рассылки были только временными окнами (`BROADCAST_SEGMENTS`: 7 дней,
30 дней, спящие). Теги подписчиков при этом есть давно: их пишет автоматизация,
по ним работает срез списка и выгрузка — а отправить по тегу было нельзя
нигде, ни в мини-аппе, ни в боте. Сегментация, которой нельзя воспользоваться,
не сегментация.

Тег — текст владельца, поэтому он идёт ПАРАМЕТРОМ, а не склейкой в запрос, и
условие собирает ОДНА дверь (`broadcaster.segment_clause`) на счётчик
получателей, предпросмотр, расписание и отправку: вторая копия означала бы,
что «#опт» в предпросмотре и «#опт» в отправке — две разные аудитории.

Сломанный тег-сегмент фейлится ЗАКРЫТО. Пустое условие здесь значит «вся
аудитория», то есть сообщение ВСЕМ подписчикам вместо среза, и узнал бы об
этом владелец по жалобам.

Проверено на живой базе 13.12.2026 (трое подписчиков, двое с тегом «опт»):
'all' → [1,2,3], 'tag:опт' → [1,2], 'tag:#опт' → [1,2], 'tag:vip' → [3],
'tag:нет-такого' → [], 'tag:' → [] (и known=False, то есть ручка откажет).

Падает без фикса: двери нет, ручки сегмент по тегу не принимают, исполнитель
считает такую рассылку полной аудиторией, на экране нет пунктов.
"""
import pathlib
import re

from tests.miniapp_source import miniapp_everything  # noqa: E402
from tests.miniapp_source import miniapp_html

_ROOT = pathlib.Path(__file__).resolve().parent.parent
BC = (_ROOT / "services" / "broadcaster.py").read_text(encoding="utf-8")
MAB = (_ROOT / "services" / "mini_app_broadcast.py").read_text(encoding="utf-8")
# Исполнители разъехались по services/op_drivers/*.py: рассылка живёт в
# broadcast.py, а op_worker.py только переэкспортирует имена.
OPW = "\n".join(
    p.read_text(encoding="utf-8")
    for p in [_ROOT / "services" / "op_worker.py",
              *sorted((_ROOT / "services" / "op_drivers").glob("*.py"))])


def _door():
    import sys
    sys.path.insert(0, str(_ROOT))
    import os
    os.environ.setdefault("MANAGER_BOT_TOKEN", "1:test-only-infragram-miniapp-signing")
    os.environ.setdefault("DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/x")
    from services import broadcaster
    return broadcaster


def test_the_tag_goes_as_a_parameter_not_as_text_in_the_query():
    b = _door()
    sql, args = b.segment_clause("tag:опт")
    assert "опт" not in sql, (
        "тег владельца склеен в текст запроса — так в SQL попадает что угодно")
    assert args == ["опт"], "тег обязан идти параметром"
    assert "$2" in sql, "параметр тега обязан стоять после bot_id"


def test_the_hash_is_the_same_tag():
    b = _door()
    assert b.segment_clause("tag:#опт")[1] == ["опт"], (
        "«#опт» и «опт» — один тег: иначе владелец выберет пункт и не найдёт "
        "в нём никого")


def test_a_broken_tag_segment_reaches_nobody():
    b = _door()
    sql, args = b.segment_clause("tag:")
    assert "FALSE" in sql, (
        "пустое условие означало бы сообщение ВСЕМ подписчикам вместо среза")
    assert not b.is_known_segment("tag:"), "ручка обязана отказать на таком ключе"
    assert not b.is_known_segment("мусор"), "незнакомый ключ — отказ, а не «всем»"
    assert b.is_known_segment("tag:опт") and b.is_known_segment("all")


def test_a_tag_segment_is_a_subset():
    b = _door()
    assert b.is_subset_segment("tag:опт"), (
        "иначе прерванная рассылка догонялась бы ВСЕЙ аудиторией бота: "
        "target_user_ids пишется только для подмножества")
    assert not b.is_subset_segment("all")


def test_the_executor_asks_the_same_question():
    assert "is_subset_segment" in OPW, (
        "исполнитель определяет подмножество своим списком сегментов — тег в "
        "него не попадёт")


def test_every_counting_door_uses_the_clause():
    # Счётчик получателей, предпросмотр и расписание — та же дверь.
    assert MAB.count("_segment_clause(") >= 2, (
        "ручки рассылки собирают условие сегмента своей копией")
    assert "BROADCAST_SEGMENTS.get(segment" not in MAB, (
        "осталась прямая выборка из таблицы окон — тег через неё не пройдёт")
    # Параметры сегмента обязаны доезжать до запроса.
    assert MAB.count("*_seg_args") >= 2, (
        "условие с параметром ушло в запрос без параметра — это 500 на ровном "
        "месте")


def test_the_unknown_segment_is_refused_everywhere():
    assert MAB.count("_is_known_segment(") >= 3, (
        "создание, предпросмотр и расписание обязаны отказывать на незнакомом "
        "сегменте, иначе опечатка в ключе уходит всей аудитории")


def test_the_screen_offers_the_tags_of_this_bot():
    html = miniapp_everything()
    assert "loadBcastTagOptions" in html, "экран не предлагает теги как аудиторию"
    # Имя тега проходит через `oneOf(...)`: строка без имени — пустая
    # аудитория, и её пропускают целиком (см.
    # test_a_broadcast_tag_without_a_name_is_not_offered). Поэтому ключ
    # собирается из проверенного значения, а не из сырого `t.tag`
    # (14.12.2026).
    assert "'tag:' + _tag" in html, "пункт не собирает ключ сегмента"
    assert "option[data-tagopt]" in html, (
        "теги прошлого бота остались бы в списке, а тег чужого бота — это "
        "пустая аудитория")


def test_the_preview_names_the_chosen_audience():
    html = miniapp_everything()
    assert "segEl.selectedOptions[0]" in html, (
        "предпросмотр массовой отправки брал подпись из своего словаря, "
        "который не знает ни спящих, ни тегов, и писал «Всем» над срезом")


def test_the_tags_route_lists_more_than_the_top_ten():
    from tests.miniapp_source import py_function
    fn = py_function("services/mini_app_bots.py", "bot_tags")
    assert "LIMIT 200" in fn, (
        "статистика отдаёт десять самых частых — этого хватает картинке, но "
        "не выбору: тег на пятерых в десятку не попадёт")
    assert "_user_can_use_bot(" in fn, "теги чужого бота"

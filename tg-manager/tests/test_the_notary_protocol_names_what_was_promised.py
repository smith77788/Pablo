"""Протокол наблюдения называет обещанное окно и момент пропажи.

РАЗРЫВ. «Нотариус» следит за рекламным постом в чужом канале и собирает
доказательство: сколько он провисел, сколько было просмотров, в какой момент
исчез. Сервер отдавал экрану ВСЁ: окно `promised_from → promised_until`, время
пропажи `absent_since` и разбор наблюдений (на месте / отсутствует / не удалось
проверить). Экран не показывал НИ ОДНОГО из этих полей — только «последний раз
на месте» и покрытие.

Для спора с каналом это и есть те самые факты: «обещали с 12:00 до 36 часов,
пост пропал в 19:40» — довод, а «последний раз на месте в 19:30» — нет.
"""
import re

from tests.miniapp_source import js_function, py_function


def test_the_server_gives_all_of_it():
    fn = py_function("services/mini_app_protection.py", "notary_detail")
    for key in ('"promised_from"', '"promised_until"', '"absent_since"',
                '"n_present"', '"n_absent"', '"n_unknown"'):
        assert key in fn, key


def test_the_protocol_prints_the_promised_window():
    fn = js_function("openNotaryCert")
    assert "w.promised_from" in fn and "w.promised_until" in fn
    assert "Обещанное размещение" in fn


def test_the_protocol_says_when_the_post_disappeared():
    fn = js_function("openNotaryCert")
    assert "f.absent_since" in fn
    assert "пропал" in fn
    # И отличает «не пропадал» от «проверок не было» — это разные ответы.
    assert "Пост не пропадал ни в одной проверке" in fn
    assert "Проверок пока не было" in fn


def test_the_protocol_breaks_the_observations_down():
    fn = js_function("openNotaryCert")
    for key in ("f.n_present", "f.n_absent", "f.n_unknown"):
        assert key in fn, key
    assert "не удалось проверить" in fn


def test_the_channel_and_the_advertiser_are_named():
    fn = js_function("openNotaryCert")
    assert "w.channel_title" in fn and "w.advertiser" in fn


def test_it_is_russian_and_escaped():
    fn = js_function("openNotaryCert")
    assert re.search(r"[А-Яа-я]", fn)
    # Поля из чужого канала — только через esc().
    assert "esc(w.channel_title || w.channel_ref)" in fn
    assert "esc(w.advertiser)" in fn


def test_the_measurer_sees_a_known_healthy_field():
    # Пробник: поле, которое экран печатал и раньше.
    assert "f.views_first" in js_function("openNotaryCert")

"""Сводка сбоев и выгрузка среза не врут о том, чего в них не поместилось.

Два дефекта одного класса, найденные сторожами репозитория после круга 24:

  * `/operations/failures` отдавала пятнадцать частых причин без итога. По этой
    сводке решают, ЧТО чинить; невидимая шестнадцатая причина значит, что чинят
    не её. Теперь ручка называет `groups_total`, а экран печатает «Показаны N
    частых причин из M» — и молчит, когда резать нечего.
  * выгрузка (`/uch/export/{fmt}`) собирает параметры той же
    `contactFilterParams()`, а она в режиме просмотра сохранённого сегмента шлёт
    ОДИН `segment_id`. Пока `_export_target_ids` его не читала, ни один чип не
    был выставлен, срез считался пустым — и «выгрузить, что вижу» молча отдавало
    весь справочник. Тот самый класс «вижу одно — выгружаю другое», ради
    которого параметры списка и выгрузки вообще свели в одну функцию.
"""
import re

from tests.miniapp_source import js_function, py_function


def test_the_digest_counts_all_the_groups_not_only_the_shown_ones():
    fn = py_function("services/error_digest.py", "owner_failures")
    assert "groups_total" in fn
    assert "has_more" in fn
    # Считаем ВСЕ группы и режем после — иначе итог равен показанному.
    assert re.search(r"all_groups\s*=\s*group_failures\(", fn)
    assert "all_groups[:limit]" in fn


def test_the_route_itself_names_the_total():
    fn = py_function("services/mini_app_operations.py", "operations_failures")
    assert '"groups_total":' in fn
    assert '"has_more":' in fn


def test_the_screen_says_how_many_causes_are_behind_the_ceiling():
    fn = js_function("loadOpsFailures")
    assert "groups_total" in fn
    assert "частых причин из" in fn
    # Под полным списком подпись молчит: «Показаны 3 из 3» учит её не читать.
    assert "gt > groups.length" in fn


def test_exporting_a_viewed_segment_exports_that_segment():
    fn = py_function("services/mini_app_uch.py", "_export_target_ids")
    assert "segment_id" in fn
    assert "get_segment_filters" in fn
    # Ветка сегмента стоит ДО проверки «фильтры вообще выставлены», иначе
    # пустой набор чипов означает «весь справочник».
    assert fn.index("segment_id") < fn.index("_filters_are_set")


def test_a_foreign_segment_is_refused_by_the_export_too():
    fn = py_function("services/mini_app_uch.py", "_export_target_ids")
    assert "Сегмент не найден" in fn
    assert re.search(r"get_segment_filters\(\s*pool,\s*uid,\s*seg_id\s*\)", fn)

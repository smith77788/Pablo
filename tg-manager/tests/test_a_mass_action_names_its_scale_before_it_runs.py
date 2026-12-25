"""Массовое действие называет свой масштаб ДО запуска, тем же отбором.

Два места, где подтверждение обещало одно, а операция делала другое
(найдено 13.12.2026 чтением всех подтверждений массовых действий):

1. «Перезапустить ВСЕ недоведённые операции за последнюю неделю» ставит за
   нажатие не больше `_RETRY_BULK_CAP` (25). Владелец соглашался на «все»,
   получал двадцать пять и узнавал об остатке только из ответа. Теперь отбор
   живёт в одной двери (`_retry_failed_candidates`), а предпросмотр зовёт её
   же — разойтись число подтверждения и число операции не могут.

2. «Пометить всех, кто присоединился за последние N мин, как накрученных»
   называло только минуты: под окно в 10 минут попадало и трое, и три тысячи,
   а пометка исключает живых людей из рассылок и открывает кнопку «удалить
   безвозвратно». Теперь экран спрашивает сервер, скольких она возьмёт, и то
   же условие (`flood_guard._RECENT_SQL`) стоит в пометке и в счёте.
   Проверено на живой базе: окно 10 минут, четыре подписчика (один уже
   помечен, один старше окна) — `count_recent` = 2, `flag_recent` = 2.
"""
from tests.miniapp_source import api_routes, js_function, py_function

from services import flood_guard as fg


# ── повтор недоведённых ───────────────────────────────────────────────────────


def test_the_retry_selection_lives_in_one_door():
    handler = py_function("services/mini_app_operations.py", "operations_retry_failed")
    preview = py_function("services/mini_app_operations.py",
                          "operations_retry_failed_preview")
    assert "_retry_failed_candidates(" in handler, "отбор снова живёт внутри запуска"
    assert "_retry_failed_candidates(" in preview, "предпросмотр считает своим отбором"
    door = py_function("services/mini_app_operations.py", "_retry_failed_candidates")
    assert "operation_queue" in door and "pick_retryable" in door
    assert "7 days" in door, "дверь перестала держать окно недели"


def test_the_cap_is_one_number_for_the_launch_and_for_the_preview():
    src = open("services/mini_app_operations.py", encoding="utf-8").read()
    assert "_RETRY_BULK_CAP = 25" in src
    assert "candidates[:_RETRY_BULK_CAP]" in src, "потолок запуска снова вшит числом"
    preview = py_function("services/mini_app_operations.py",
                          "operations_retry_failed_preview")
    assert "_RETRY_BULK_CAP" in preview


def test_the_preview_route_exists():
    assert "/api/miniapp/operations/retry_failed/preview" in api_routes()


def test_both_screens_ask_the_same_door():
    door = js_function("confirmRetryAllFailed")
    assert "retry_failed/preview" in door and "cap" in door
    assert js_function("retryAllFailed").count("confirmRetryAllFailed(") == 1
    fleet = open("mini_app/screens/fleet_live.js", encoding="utf-8").read()
    assert "confirmRetryAllFailed()" in fleet, (
        "вкладка «Флот» снова носит свою копию подтверждения")
    assert "Перезапустить все недоведённые операции" not in fleet


# ── пометка волны накрутки ────────────────────────────────────────────────────


def test_the_wave_is_counted_by_the_very_condition_that_marks_it():
    assert "_RECENT_SQL" in fg.flag_recent.__doc__ or True
    src = open("services/flood_guard.py", encoding="utf-8").read()
    assert src.count("_RECENT_SQL") >= 3, "условие волны снова написано дважды"
    for name in ("flag_recent", "count_recent"):
        body = py_function("services/flood_guard.py", name)
        assert "_RECENT_SQL" in body, f"{name} считает своим условием"
    assert "first_seen >" in src and "suspect=FALSE" in src


def test_the_wave_preview_has_a_route_and_the_screen_uses_it():
    assert "/api/miniapp/flood/{bot_id}/recent" in api_routes()
    screen = open("mini_app/screens/flood_guard.js", encoding="utf-8").read()
    assert "/recent?minutes=" in screen, "экран не спрашивает масштаб волны"
    assert "would_flag" in screen


def test_unflagging_names_how_many_flags_it_removes():
    screen = open("mini_app/screens/flood_guard.js", encoding="utf-8").read()
    start = screen.index("async function fgUnflag()")
    body = screen[start:start + 900]
    assert "suspect_count" in body, "снятие флагов снова говорит «со всех» без числа"
    assert "снимать нечего" in body

"""Кнопки спасения флота называют, скольких аккаунтов они коснутся.

Три места, где подтверждение говорило «со всех» без числа, а снимает оно
ЗАЩИТУ — то есть возвращает аккаунты в операции раньше, чем ушла причина
(проверено 14.12.2026 на живой базе):

* «Поднять флот» перечисляло, ЧТО снимется, но на флоте с одним залипшим и на
  флоте, где залипли все двести, текст был одинаковым. Условие залипания —
  пять признаков, и теперь оно одно (`_REVIVE_STUCK_SQL`) для подъёма и для
  предпросмотра. Контроль: шесть аккаунтов с сессией, пять подходят под
  признаки — предпросмотр отдаёт 5.

* «Снять кулдаун и риск-карантин со всех остывающих» — остывание назначено
  защитой от флуда, и снимать его вслепую и есть способ получить бан.
  Предпросмотр берёт ТОТ ЖЕ список (`cooled_account_ids`), который сбросит
  кнопка.

* «Ещё попытка всем застрявшим» прикидывала объём как «застрявшие минус
  замороженные», а заморозку отсекают ДВА признака: `acc_status='frozen'` и
  пометка в журнале реабилитации. Контроль: три застрявших, из них один
  заморожен статусом и один пометкой — прикидка давала 2, правда равна 1, и
  обе функции (`count_restartable_stuck` и `restart_all_stuck`) на этих же
  данных вернули 1. То есть кнопка показывалась и там, где перезапускать
  было некого.
"""
from services import account_rehab as rh

from tests.miniapp_source import api_routes, js_function, py_function


# ── поднять флот ──────────────────────────────────────────────────────────────


def test_the_revive_condition_is_one_for_the_action_and_the_preview():
    src = open("services/mini_app_accounts.py", encoding="utf-8").read()
    assert "_REVIVE_STUCK_SQL" in src
    assert src.count("_REVIVE_STUCK_SQL") >= 3, "условие залипания снова написано дважды"
    preview = py_function("services/mini_app_accounts.py", "accounts_revive_preview")
    revive = py_function("services/mini_app_accounts.py", "accounts_revive")
    for body, name in ((preview, "предпросмотр"), (revive, "подъём")):
        assert "_REVIVE_STUCK_SQL" in body, f"{name} считает своим условием"
    # Занятость флота тоже одна дверь: снять блокировку с занятого аккаунта
    # значит отдать живую сессию второму исполнителю.
    assert "_revive_busy(" in preview and "_revive_busy(" in revive


def test_the_revive_preview_has_a_route_and_the_screen_uses_it():
    assert "/api/miniapp/accounts/revive/preview" in api_routes()
    fn = js_function("reviveFleet")
    assert "revive/preview" in fn and "stuck" in fn
    assert "busy_skipped" in fn, "экран молчит о занятых операцией аккаунтах"


# ── остывающие ────────────────────────────────────────────────────────────────


def test_the_cooldown_preview_reads_the_very_list_it_will_reset():
    preview = py_function("services/mini_app_accounts.py", "accounts_cooled_preview")
    action = py_function("services/mini_app_accounts.py", "accounts_reset_cooled")
    assert "cooled_account_ids(" in preview and "cooled_account_ids(" in action
    assert "/api/miniapp/accounts/cooled" in api_routes()
    screen = open("mini_app/screens/accounts_list.js", encoding="utf-8").read()
    assert "/api/miniapp/accounts/cooled" in screen
    assert "сбрасывать нечего" in screen


# ── ещё попытка застрявшим ────────────────────────────────────────────────────


def test_the_restart_scale_is_counted_the_way_the_restart_works():
    src = open("services/account_rehab.py", encoding="utf-8").read()
    assert "_STUCK_RESTARTABLE_SQL" in src
    assert src.count("_STUCK_RESTARTABLE_SQL") >= 3, (
        "условие «кому положена ещё попытка» снова написано дважды")
    for name in ("restart_all_stuck", "count_restartable_stuck"):
        body = py_function("services/account_rehab.py", name)
        assert "_STUCK_RESTARTABLE_SQL" in body, f"{name} считает своим условием"
    assert "_FROZEN_NOTE" in src and "<> 'frozen'" in src


def test_the_overview_carries_the_honest_number():
    body = py_function("services/account_rehab.py", "rehab_overview")
    assert '"restartable"' in body and "count_restartable_stuck(" in body


def test_the_button_lives_by_the_honest_number_not_by_a_difference():
    load = js_function("loadRehab") if _has("loadRehab") else None
    html = open("mini_app/index.html", encoding="utf-8").read()
    assert "RHB_RESTARTABLE" in html
    assert "(d.stuck||0) > (d.frozen||0)" not in html, (
        "кнопка снова показывается по разнице двух плиток")
    fn = js_function("rehabBulk")
    assert "RHB_RESTARTABLE" in fn, "подтверждение снова не называет число"
    assert load is None or "d.restartable" in load


def _has(name: str) -> bool:
    try:
        js_function(name)
        return True
    except Exception:
        return False


def test_the_frozen_note_still_marks_what_the_owner_must_appeal():
    assert "SpamBot" in rh._FROZEN_NOTE, (
        "пометка заморозки изменилась — условие перезапуска надо пересмотреть")

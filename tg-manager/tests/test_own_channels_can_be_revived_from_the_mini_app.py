"""Оживление СВОИХ каналов было доступно только из бота — и пауза не держалась.

РАЗРЫВ. `services/activity_engine` — движок органической активности в
СОБСТВЕННЫХ ресурсах владельца: несколько его аккаунтов день за днём читают
его каналы, отмечают прочитанным, ставят реакции, голосуют в опросах и
оставляют комментарии, чтобы канал не выглядел мёртвым. Это НЕ разогрев
аккаунта через чужие публичные каналы (`account_warmer`, у него дверь в
мини-аппе есть), а ровно обратное. У движка фоновый цикл из `main.py`,
профили с весами действий, адаптивный пейсинг на FloodWait и аренда
аккаунтов у арбитра — а дверь была ОДНА, раздел в боте
(`bot/handlers/account_warmup.py`).

НАЙДЕННЫЙ ПО ХОДУ БАГ, тот самый класс из CLAUDE.md. Хвост прогона писал
`status` БЕЗУСЛОВНО: `SET current_day=$1, last_run_at=NOW(), status=$2 WHERE
id=$3`. Один день активности — это часы (пауза между действиями 20–60
секунд, действий у аккаунта до восьми, аккаунтов несколько), и владелец,
нажавший «Пауза» посреди прогона, получал назад 'active': на следующем витке
фонового цикла его каналы снова обходили аккаунтами. То есть кнопка паузы не
работала вовсе. Прогресс (день, время) — не статус, и пишется как раньше.

ВТОРАЯ НАХОДКА. В движке лежал список подписей профиля ПО-АНГЛИЙСКИ
(«Reader», «Commenter»), которого не звал никто, а бот держал рядом свою
русскую копию. Владелец английского не читает, а две копии одного списка
значат, что на новом профиле два интерфейса скажут разное. Список теперь
один и публичный: `activity_engine.PROFILE_LABELS`.

ЛОВУШКА ДВЕРИ. Аккаунты приходят СПИСКОМ ИЗ ТЕЛА запроса, то есть их id
перебирают. Сессия с чужим аккаунтом заставила бы движок открыть чужую
сессию Telegram — поэтому принадлежность проверяет сам ЗАПРОС, и в сессию
уходит только то, что он вернул.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, api_source, miniapp_html  # noqa: E402

HTML = miniapp_html()
MOD = (ROOT / "services" / "mini_app_resource_activity.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "resource_activity.js").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "activity_engine.py").read_text(encoding="utf-8")
BOT = (ROOT / "bot" / "handlers" / "account_warmup.py").read_text(encoding="utf-8")


def test_the_module_has_its_doors():
    routes = api_routes()
    for path in ("/api/miniapp/resource_activity",
                 "/api/miniapp/resource_activity/options",
                 "/api/miniapp/resource_activity/{session_id}/status",
                 "/api/miniapp/resource_activity/{session_id}/log"):
        assert path in routes, f"нет двери {path}"


def test_the_routes_are_registered_in_the_app():
    assert "mini_app_resource_activity.setup_routes(app, pool)" in api_source(), (
        "модуль не подключён — маршрутов в приложении нет")


def test_a_pause_survives_the_run():
    """Класс «защитный статус не затирать безусловной записью в конце»."""
    i = ENGINE.index("new_status = ")
    tail = ENGINE[i:i + 900]
    assert "UPDATE resource_activity_sessions" in tail
    assert "CASE WHEN status IN ('paused','cancelled','stopped')" in tail, (
        "хвост прогона пишет статус безусловно — пауза владельца снимается "
        "самим прогоном, и каналы обходят снова")
    assert "current_day=$1" in tail, "прогресс перестал писаться — он не статус"


def test_a_foreign_account_cannot_be_used():
    i = MOD.index("async def ract_create(")
    body = MOD[i:MOD.index("async def ract_status(", i)]
    assert "FROM tg_accounts" in body and "AND owner_id=$2" in body, (
        "принадлежность аккаунтов не проверяется ЗАПРОСОМ — по чужому id "
        "движок открыл бы чужую сессию Telegram")
    assert "session_str IS NOT NULL" in body, (
        "аккаунт без сессии принят — активничать нечем")
    assert "own_ids" in body and "VALUES ($1,$2,$3,$4,$5,$6,$7)" in body, (
        "в сессию уходит присланный список, а не проверенный")


def test_the_losses_are_named_out_loud():
    """Взяли меньше, чем прислали — это надо сказать, а не промолчать."""
    i = MOD.index("async def ract_create(")
    body = MOD[i:MOD.index("async def ract_status(", i)]
    assert '"accounts_taken"' in body and '"accounts_sent"' in body
    assert "accounts_taken" in SCREEN, (
        "экран молчит о потерянных аккаунтах — молчаливая потеря выглядит "
        "работой")


def test_every_write_is_scoped_to_the_owner():
    i = MOD.index("async def ract_status(")
    body = MOD[i:MOD.index("async def ract_log(", i)]
    assert "WHERE id=$2 AND owner_id=$3" in body, (
        "состояние меняется без владельца — чужую сессию можно остановить")
    assert "_ALLOWED_STATUS" in MOD, "состояние не из закрытого списка"
    # Журнал своего owner_id не имеет (schema_v70) — скоуп держит сессия.
    log_body = MOD[MOD.index("async def ract_log("):]
    assert "FROM resource_activity_sessions WHERE id=$1 AND owner_id=$2" in log_body, (
        "журнал читается по id сессии без проверки владельца")


def test_the_log_is_paged_with_a_tiebreaker():
    body = MOD[MOD.index("async def ract_log("):]
    assert "LIMIT $3 OFFSET $4" in body, "журнал не листается"
    assert "ORDER BY l.performed_at DESC, l.id DESC" in body, (
        "у действий одного прогона performed_at совпадает — страницы "
        "перемешаются")


def test_the_labels_are_one_list_for_the_bot_and_the_app():
    assert "PROFILE_LABELS" in ENGINE and "STATUS_LABELS" in ENGINE
    assert "ACTION_LABELS" in ENGINE
    assert "_PROFILE_LABELS = {" not in ENGINE, (
        "в движке осталась приватная копия списка подписей")
    assert "Reader —" not in ENGINE and "Commenter —" not in ENGINE, (
        "подписи профиля по-английски: владелец их не читает")
    assert "PROFILE_LABELS as _RACT_PROFILE_LABELS" in BOT, (
        "бот держит свою копию списка — на новом профиле скажет не то же, "
        "что мини-апп")
    assert "_ae.PROFILE_LABELS" in MOD and "_ae.STATUS_LABELS" in MOD
    assert "_ae.ACTION_LABELS" in MOD


def test_the_screen_does_not_translate_statuses_itself():
    assert "s.status_label" in SCREEN and "s.profile_label" in SCREEN
    assert "l.action_label" in SCREEN
    i = SCREEN.index("function _ractRow(")
    body = SCREEN[i:SCREEN.index("async function ractSetStatus(", i)]
    for raw in ("'completed':", "'paused':", "'active':"):
        assert raw not in body, "экран сам переводит статус — разойдётся с ботом"


def test_the_resources_come_from_the_engine():
    """Свой запрос на экране мог бы предложить то, что движок не возьмёт."""
    i = MOD.index("async def ract_options(")
    body = MOD[i:MOD.index("async def ract_list(", i)]
    assert "_ae.get_own_resources(pool, uid)" in body, (
        "список ресурсов считается не движком — второй источник правды")


def test_the_plan_matches_the_bot():
    """«Стандарт» в двух интерфейсах — одна и та же нагрузка на аккаунт.

    Сравниваем ЧИСЛА, а не текст объявления: в боте тот же словарь записан в
    несколько строк, и сверка подстрокой сломалась бы от переформатирования,
    ничего при этом не проверив.
    """
    import ast as _ast
    import re as _re

    def _plans(src: str, name: str) -> dict:
        tree = _ast.parse(src)
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Assign) and any(
                    getattr(t, "id", "") == name for t in node.targets):
                raw = _ast.literal_eval(node.value)
                return {k: (v["days"], v["daily"]) for k, v in raw.items()}
        raise AssertionError(f"не нашёл {name}")

    mine = _plans(MOD, "PLANS")
    theirs = _plans(BOT, "_RACT_CONFIG")
    assert mine == theirs, (
        f"планы разошлись: мини-апп {mine}, бот {theirs} — один и тот же "
        "«Стандарт» даст разную нагрузку на аккаунт")
    assert _re.search(r"\bPLANS\b", MOD), "список планов не назван"


def test_the_screen_is_reachable_and_pages_the_list():
    assert 'id="s-ract"' in HTML, "экрана нет"
    assert 'onclick="openResourceActivity()"' in HTML, "плитки нет — экран недостижим"
    assert '<script src="screens/resource_activity.js">' in HTML, (
        "файл экрана не подключён")
    assert "Оживление" in (
        ROOT / "services" / "task_sections.py").read_text(encoding="utf-8"), (
        "плитки нет в карте разделов — в боте этого раздела не будет")
    assert "moreBtn(RACT_ROWS.length, RACT_TOTAL" in SCREEN, "сессии не листаются"


def test_cancelling_asks_first_and_says_what_survives():
    i = SCREEN.index("async function ractCancel(")
    body = SCREEN[i:i + 700]
    assert "askConfirm(" in body, "отмена без подтверждения"
    assert "журнал" in body, "владелец не знает, пропадёт ли журнал действий"

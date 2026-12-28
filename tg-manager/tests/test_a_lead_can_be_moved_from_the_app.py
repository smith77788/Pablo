"""Действия по новому человеку доступны в мини-аппе, а не только в боте.

РАЗРЫВ. Движок `lead_desk` умеет семь действий, и бот
(`bot/handlers/lead_actions.py`) зовёт их все. Экран «Новые люди» в круге 23
получил три из них: в CRM, в избранное, «не писать». Перевод по воронке,
заметка и напоминание «связаться» оставались ТОЛЬКО в боте — а владелец
работает в мини-аппе и по-английски не читает, поэтому умение, доступное
лишь в боте, для него почти не существует (правило из CLAUDE.md).

Вторая находка того же обхода: журнал действий не знал трёх своих видов.
`_ACTION_RU` держал шесть подписей из девяти, и заметка, напоминание и смена
стадии — сделанные из БОТА — печатались в приложении общим словом
«Действие». Разъехавшийся словарь подписей здесь тот же класс, что подписи
статусов: сам он не краснеет, его надо сторожить.

Третье: списки стадий и сроков экран не держит у себя. Своя копия разъехалась
бы с движком, и кнопка предлагала бы срок, которого движок не знает, —
ровно тот отказ «кнопка устарела», который видно в боте.
"""
from __future__ import annotations

import ast
import pathlib
import re

from tests.miniapp_source import api_function, api_routes, js_function

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Виды действий, которые ПИШЕТ журнал — из обоих интерфейсов продукта.
_LOGGED = ("crm", "favorite", "opt_out", "kick", "note", "remind", "stage",
           "message", "invite")


def _leads_src() -> str:
    return (ROOT / "services" / "mini_app_leads.py").read_text(encoding="utf-8")


def _action_labels() -> dict[str, str]:
    src = _leads_src()
    for node in ast.walk(ast.parse(src)):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "_ACTION_RU"):
            return ast.literal_eval(node.value)
    raise AssertionError("словарь подписей действий не найден")


def test_every_logged_action_has_a_russian_label():
    labels = _action_labels()
    missing = [k for k in _LOGGED if k not in labels]
    assert not missing, (
        f"журнал напечатает общее «Действие» вместо подписи для {missing}: "
        "эти виды пишет бот, а читает приложение")
    for key, value in labels.items():
        assert re.search(r"[А-Яа-яЁё]", value), (
            f"подпись действия {key!r} не на русском: {value!r}")


def test_the_census_of_logged_actions_matches_the_bot():
    """Самопроверка: список видов выше обязан совпадать с тем, что пишет бот."""
    bot_src = (ROOT / "bot" / "handlers" / "lead_actions.py").read_text(encoding="utf-8")
    written = set(re.findall(r'log_action\([^)]*?lead\["id"\],\s*"(\w+)"', bot_src,
                             re.S))
    assert written, "перепись не видит ни одного вызова журнала в боте — она ослепла"
    assert written <= set(_LOGGED), (
        f"бот пишет виды, которых нет в переписи теста: {sorted(written - set(_LOGGED))}")


# ── Три действия доехали до приложения ─────────────────────────────────────

_ACTIONS = (
    ("stage", "lead_stage", "ldStage", "/api/miniapp/leads/{lead_id}/stage"),
    ("note", "lead_note", "ldNote", "/api/miniapp/leads/{lead_id}/note"),
    ("remind", "lead_remind", "ldRemind", "/api/miniapp/leads/{lead_id}/remind"),
)


def test_each_action_has_the_whole_chain():
    routes = api_routes()
    for name, handler, fn, path in _ACTIONS:
        body = api_function(handler)
        assert body, f"ручки {handler} нет"
        assert path in routes, f"маршрут {path} не зарегистрирован"
        screen = js_function(fn)
        assert screen, f"экран не умеет {name}: функции {fn} нет"
        assert path.replace("{lead_id}", "") .rstrip("/").split("/")[-1] in screen, (
            f"{fn} не зовёт свою ручку")


def test_the_card_offers_the_three_buttons():
    card = js_function("openLeadCard")
    for fn in ("ldStage", "ldRemind", "ldNote"):
        assert fn + "(" in card, (
            f"кнопки {fn} нет в карточке — действие есть, двери к нему нет")


def test_the_screen_does_not_keep_its_own_list_of_stages_or_delays():
    assert "/api/miniapp/leads/options" in api_routes(), (
        "списка стадий и сроков с сервера нет — экран заведёт свой и разъедется")
    for fn in ("ldStage", "ldRemind"):
        body = js_function(fn)
        assert "_ldOptions()" in body, (
            f"{fn} берёт список не с сервера: своя копия разъедется с движком")
    opts = api_function("lead_remind_options")
    assert "REMIND_OPTIONS" in opts and "STAGE_LABELS" in opts, (
        "ручка списков собирает их сама, а не берёт из движка и CRM")


def test_the_delay_is_checked_against_the_engine():
    body = api_function("lead_remind")
    assert "REMIND_OPTIONS" in body, (
        "срок не сверяется с закрытым списком движка — экран сможет попросить "
        "любой")
    stage = api_function("lead_stage")
    assert "STAGE_LABELS" in stage, (
        "стадия не сверяется с единым списком стадий: непроверенная строка "
        "ляжет в базу и выпадет из всего, что о стадиях знает")


def test_a_reminder_that_the_queue_refused_is_not_called_done():
    """Срок в CRM записан, напоминания не будет — это надо сказать, а не «готово»."""
    body = api_function("lead_remind")
    assert '"queued"' in body, "ответ не говорит, приняла ли очередь напоминание"
    screen = js_function("ldRemind")
    assert "queued === false" in screen, (
        "экран показывает «Напомню…» даже когда очередь напоминание не "
        "приняла — это обещание, которого никто не выполнит")


def test_the_card_names_the_current_stage():
    body = api_function("lead_card")
    assert "stage_label" in body, (
        "карточка не отдаёт текущую стадию — кнопка откроет выбор вслепую")
    card = js_function("openLeadCard")
    assert "stage_label" in card, "кнопка не называет, где человек стоит сейчас"

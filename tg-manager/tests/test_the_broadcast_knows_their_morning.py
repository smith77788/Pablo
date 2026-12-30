"""Рассылка знает, когда у аудитории утро.

Рассылка в 23:00 по владельцу — это ночь получателя, и человек просыпается от
неё с мыслью отписаться. Время получателей мы уже узнаём по часам их
собственных сообщений (services/subscriber_hours); здесь это превращается в
подсказку «через сколько часов бодрствует больше всего людей».

Главное правило: при равном охвате выбирается РАНЬШЕ. Ждать лишние десять
часов ради того же числа людей владелец не просил.
"""
from __future__ import annotations

import pathlib

from services import subscriber_hours as sh

ROOT = pathlib.Path(__file__).resolve().parents[1]

MSK, VLAD, NY = 3, 10, -5


def test_ночью_подсказка_ведёт_в_утро():
    # 20:00 UTC: Москва 23:00, Владивосток 06:00 — не спит никто.
    people = [MSK] * 10 + [VLAD] * 5
    assert sh.awake_count(20, people) == 0
    delay, covered, total = sh.best_delay_hours(20, people)
    assert delay > 0 and covered == total == 15
    assert sh.awake_count((20 + delay) % 24, people) == 15


def test_днём_подсказка_не_зовёт_ждать():
    people = [MSK] * 10 + [VLAD] * 5
    # 06:00 UTC: Москва 09:00, Владивосток 16:00 — день у всех.
    assert sh.best_delay_hours(6, people) == (0, 15, 15)


def test_при_равном_охвате_выбираем_раньше():
    # Один часовой пояс: окно 09–21 даёт двенадцать одинаково хороших часов.
    people = [MSK] * 4
    delay, covered, _ = sh.best_delay_hours(7, people)   # 10:00 МСК, уже день
    assert (delay, covered) == (0, 4)
    delay, covered, _ = sh.best_delay_hours(3, people)   # 06:00 МСК, рано
    assert (delay, covered) == (3, 4), "ждать дольше, чем нужно, никто не просил"


def test_без_известных_времён_ничего_не_обещаем():
    assert sh.best_delay_hours(12, []) == (0, 0, 0)
    assert sh.best_delay_hours(12, None) == (0, 0, 0)
    assert sh.awake_count(12, []) == 0


def test_разные_полушария_не_теряются():
    people = [MSK] * 3 + [NY] * 3
    best = max(sh.awake_count(h, people) for h in range(24))
    delay, covered, total = sh.best_delay_hours(0, people)
    assert total == 6 and covered == best
    assert sh.awake_count(delay % 24, people) == covered


def test_дверь_есть_и_закрыта_для_чужого_бота():
    src = (ROOT / "services" / "mini_app_broadcast.py").read_text("utf-8")
    body = src[src.index("async def broadcast_best_time"):]
    body = body[:body.index("    app.router.add")]
    assert "Unauthorized" in body and "managed_bots" in body and "added_by=$2" in body, (
        "без проверки владения можно посчитать чужую аудиторию")
    assert "log.exception" in body, "сбой исчез бы без следа"
    assert 'app.router.add_get("/api/miniapp/broadcast/best_time"' in src


def test_владельцу_сказано_про_тех_чьё_время_неизвестно():
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    js = (ROOT / "mini_app" / "screens" / "app_channels.js").read_text("utf-8")
    assert "async function updateBcastTime()" in js
    assert "чьё время мы знаем" in js, (
        "«день у N» без «из скольких известных» — обещание за всю аудиторию")
    assert "Время получателей ещё набирается" in js
    # Монолит index.html только худеет: пункт и подпись создаёт модуль, и в
    # монолите о них нет ни слова (tests/test_miniapp_layer_budget.py).
    assert "bcastBestOpt" not in html and "bcastTimeNote" not in html
    assert "function funTimeMount()" in js and "'bcastBestOpt'" in js
    # Подсказка обязана пересчитываться при СМЕНЕ бота: у другого бота другая
    # аудитория и другое утро. Обработчик вешается из openBcastPick тем же
    # приёмом с dataset, что и теги: имя модульной функции в коде старта
    # означало бы обращение к ней до загрузки модуля.
    assert "dataset.timeHook" in js
    assert "_bsel.addEventListener('change', () => updateBcastTime())" in js


def test_счётчик_запросов_не_лежит_ни_на_функции_ни_в_модуле():
    """`updateBcastTime._t` — ссылка-значение, и нарезка держала бы функцию
    в странице первого открытия: семьсот байт за место хранения числа.

    Модульная переменная `_BCAST_TIME_N` была первым лечением, но она тоже
    живёт в модуле ради одного числа. Счётчик переехал в сам узел подсказки
    (`note.dataset.seq`): число лежит там, где оно и нужно, а функция
    остаётся в ленивом куске.
    """
    js = (ROOT / "mini_app" / "screens" / "app_channels.js").read_text("utf-8")
    code = "\n".join(ln for ln in js.split("\n") if not ln.strip().startswith("//"))
    assert "updateBcastTime._t" not in code
    assert "_BCAST_TIME_N" not in code, (
        "счётчик вернулся в модуль — место хранения числа снова стоит байтов")
    assert "note.dataset.seq = token;" in js
    # Устаревший ответ по-прежнему отбрасывается: бота могли сменить.
    assert "token !== note.dataset.seq" in js

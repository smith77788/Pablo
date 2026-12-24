"""Диагностика: каждая строка, называющая проблему, ведёт туда, где её чинят.

Экран печатал стену чисел и галочек, и ни одна строка никуда не вела.
«Ошибок за 24ч: 7» — а каких именно, смотреть негде; «Всего / активны 28 / 3»
— а что с остальными двадцатью пятью; «CF relay выкл» — английским по-русски
человеку, который по-английски не читает. Внизу текст «устраните причину
(релог аккаунта, прокси, FloodWait)» — и ни одной кнопки.

Отдельно держим недоведённые операции. Бэкенд отдаёт partial_24h с самого
начала, экран это поле просто не читал: операция, оборвавшаяся на половине,
не попадала ни в «успешно», ни в «ошибок», то есть исчезала из сводки совсем.
Статус partial лежит в op_status.TERMINAL, значит срез по нему принимается —
не хватало только подписи и кнопки.
"""
from __future__ import annotations

import os
import re
from tests.miniapp_source import api_source, js_function, miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Весь фронт (index.html + screens/*.js), а не один файл: экраны
# выносятся в mini_app/screens/*.js, и привязка к index.html краснеет
# на каждом таком выносе.
HTML = miniapp_source()
API = api_source()


def _fn(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", HTML)
    assert m, f"функция {name} не найдена"
    i = HTML.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[i:j + 1]
    raise AssertionError(name)


def test_backend_still_reports_partial():
    """Самопроверка: поле, ради которого всё затевалось, бэкенд правда отдаёт."""
    assert "AS partial_24h" in API, (
        "бэкенд больше не считает недоведённые — экрану нечего показывать")


def test_partial_is_a_real_filter_value():
    """Срез по partial принимается: статус лежит в TERMINAL."""
    st = open(os.path.join(ROOT, "services", "op_status.py"), encoding="utf-8").read()
    assert re.search(r"TERMINAL = frozenset\(\{[^}]*PARTIAL", st), (
        "partial выпал из TERMINAL — ссылка на срез начнёт отдавать 400")


def test_numbers_lead_to_the_rows_behind_them():
    f = _fn("runDiag")
    for target in ("opsGo('pending')", "opsGo('running')",
                   "opsGo('failed')", "opsGo('partial')"):
        assert target in f, f"число не ведёт к своим строкам: {target}"
    assert "goTab('accounts')" in f, "аккаунты из диагностики не открыть"
    assert "openProxies()" in f, "прокси из диагностики не открыть"


def test_partial_is_on_the_screen_at_all():
    f = _fn("runDiag")
    assert "q.partial_24h" in f, (
        "недоведённые операции не показаны — они не попадают ни в успешные, "
        "ни в упавшие и исчезают из сводки")


def test_partial_has_a_russian_label_and_a_button():
    i = HTML.index("const OPS_STATUS_LABELS")
    assert "partial:" in HTML[i:i + 400], (
        "срез подписывается владельцу сырым ключом «partial»")
    assert "filterOps('partial'" in HTML, "среза «недоведены» нет в списке операций"


def test_verdict_is_stated_before_the_numbers():
    f = _fn("runDiag")
    scope = "Ответил один аккаунт. Ограничения Telegram и готовность операций не проверялись."
    for verdict in ("Подключение проверено", "Проверка подключения отложена",
                    "Подключение не подтверждено", scope):
        assert f.index(verdict) < f.index("Доступы и связь"), (
            "пользователь должен увидеть итог и границы проверки до сводки чисел")
    assert "Операции пойдут" not in f and "Операции не пойдут" not in f, (
        "одна проверка связи не доказывает результат операций")


def test_no_english_left_on_the_screen():
    f = _fn("runDiag")
    assert "CF relay" not in f, "вернулась английская подпись CF relay"
    assert "accRu(lt.status)" in f, (
        "статус аккаунта уезжает владельцу английским ключом")


def test_account_statuses_from_the_live_check_are_translated():
    """cooldown и no_session возвращает check_account_status_full."""
    block = js_function("accRu")
    for key in ("cooldown:", "no_session:"):
        assert key in block, f"нет русской подписи для статуса {key}"


def test_failed_live_check_offers_a_way_out():
    f = _fn("runDiag")
    btns = f[f.index("if (!checked && !deferred)"):f.index("txt('diagResult', html)")]
    assert "К аккаунтам" in btns and "goTab('accounts')" in btns
    assert "К прокси" in btns and "openProxies()" in btns


def test_error_state_has_retry():
    f = _fn("runDiag")
    assert "errHtml(errRu(e), 'runDiag()')" in f, "ошибка диагностики — тупик"


def test_a_check_that_did_not_answer_says_why():
    """«Не ответили: 2 (Здоровье флота, Предохранитель)» — но ПОЧЕМУ?

    Экран состояния системы существует ровно для того, чтобы объяснять
    сбой, и именно причину он гасил: `catch (_) { data = null; }` на каждой
    проверке. Владелец видел, сколько проверок не ответило, и не мог узнать,
    это отказ базы, истёкший сеанс или просто сеть, то есть не мог решить
    ничего.

    Теперь причина каждой упавшей проверки запоминается русской фразой
    (`errRu`), а сводка печатает различные причины, не больше двух.
    """
    load = js_function("_dgLoad")
    assert "run.reasons.push(errRu(" in load, (
        "причина упавшей проверки снова гасится в catch — экран снова не "
        "объясняет сбой, который он существует объяснять")
    assert "reasons: []" in load, "набор причин не заводится у прогона"
    verdict = js_function("_dgVerdict")
    assert "_dgWhy(reasons)" in verdict and "' · Причина: '" in verdict, (
        "сводка не печатает причину")
    why = js_function("_dgWhy")
    assert "new Set(" in why, "одинаковые причины повторятся в строке"
    assert ".slice(0, 2)" in why, "в одну строку больше двух причин не влезает"
    render = js_function("_dgRender")
    assert "reasons" in render.split("{", 2)[1][:120], (
        "рендер не прокидывает причины в сводку — она получит undefined")

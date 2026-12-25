"""Сломанная отметка времени не печатается: ни «Invalid Date», ни «NaN дн назад».

Время с сервера бывает не временем: пустая строка, ноль, «—», строка с
таймзоной, которую браузер не читает. `new Date` на таком даёт Invalid Date,
`toLocaleString` печатает эти два слова ЛАТИНИЦЕЙ (владелец английского не
понимает), а арифметика давности даёт NaN — и в ленте появлялось «NaN дн
назад». Разбор времени сведён в одно место: `dtOf` проверяет, `dt` печатает,
`ago` считает давность, и оба молчат, когда времени нет.

Мерка проверяет себя: на ЗАВЕДОМО сломанных значениях она обязана увидеть
находку у голого `new Date`, иначе она ничего не меряет.
"""
import json
import re
import subprocess

from tests.miniapp_source import js_function, miniapp_everything

BAD = ["", None, 0, "—", "не задано", "0000-00-00", "скоро", "null", "NaN"]
GOOD = "2026-12-25T10:00:00Z"


def _run(js):
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _helpers():
    return js_function("dtOf") + js_function("dt") + js_function("ago")


def test_the_measure_sees_the_fault_in_the_bare_call():
    """Самопроверка: голый `new Date(x).toLocaleString` на этих значениях ломается."""
    js = ("const bad=" + json.dumps(BAD) + ";"
          "console.log(JSON.stringify(bad.map(v=>new Date(v).toLocaleString('ru-RU'))))")
    got = _run(js)
    assert any("Invalid Date" in g for g in got), (
        "мерка не видит поломки там, где она заведомо есть — мерять ей нечем")


def test_a_broken_time_prints_nothing():
    js = _helpers() + ("const bad=" + json.dumps(BAD) + ";"
                       "console.log(JSON.stringify(bad.map(v=>[dt(v), dt(v,'d'), ago(v)])))")
    for row in _run(js):
        for cell in row:
            assert cell == "", f"сломанная отметка напечаталась как {cell!r}"


def test_a_real_time_still_prints():
    js = _helpers() + ("console.log(JSON.stringify([dt(" + json.dumps(GOOD) + "),"
                       "dt(" + json.dumps(GOOD) + ",'d'), dt(1766620800), dt('нет', '', '—')]))")
    full, day, unix, miss = _run(js)
    assert "2026" in full and ":" in full, f"время перестало печататься: {full!r}"
    assert "2026" in day and ":" not in day, f"дата с временем: {day!r}"
    assert "2025" in unix or "2026" in unix, f"секунды эпохи не распознаны: {unix!r}"
    assert miss == "—", "замена для пустоты не подставилась"


def test_the_days_ago_is_never_nan():
    js = _helpers() + ("console.log(JSON.stringify([ago(new Date(Date.now()-3*86400000).toISOString()),"
                       "ago(Date.now()/1000|0)]))")
    for got in _run(js):
        assert "NaN" not in got, f"давность посчиталась как {got!r}"
    assert "дн назад" in _run(js)[0]


def test_the_screens_do_not_format_dates_by_hand():
    """Храповик: голый `new Date(x).toLocale…` на экраны не возвращается.

    Считаем ровно разбор ВРЕМЕНИ: те же `toLocaleString('ru-RU')` на числах —
    это разделители разрядов, они к времени отношения не имеют, и считать их
    значит мерять не то. Мерка проверяет себя: на подложенном голом вызове
    счётчик обязан вырасти.
    """
    bare = re.compile(r"new Date\((?:[^()]|\([^()]*\))*\)\s*\.toLocale")
    src = miniapp_everything()
    found = bare.findall(src)
    assert bare.findall(src + "\nnew Date(x).toLocaleString('ru-RU')"), (
        "мерка не находит заведомо голый вызов — считать ей нечем")
    assert not found, (
        f"голых разборов времени: {len(found)} — печатать дату должен `dt`, "
        "иначе «Invalid Date» возвращается на экран")


# ── Та же болезнь у чисел ───────────────────────────────────────────────
# Цена, оборот и население печатались сырым `Number(x).toLocaleString`:
# пустая цена давала «NaN ₽», цена строкой — то же самое. `num` тут не
# годится, он сокращает: «12,8К ₽» вместо «12 800 ₽».


def test_a_price_that_is_not_a_number_shows_a_dash():
    js = js_function("exactNum") + (
        "console.log(JSON.stringify(" + json.dumps(["", None, "дорого", float("inf").__str__()])
        + ".map(v => exactNum(v === 'Infinity' ? Infinity : v))))")
    for got in _run(js):
        assert got == "—", f"нечисло напечаталось как {got!r}"


def test_a_real_price_keeps_all_its_digits():
    js = js_function("exactNum") + "console.log(JSON.stringify([exactNum(12800), exactNum('4500'), exactNum(0)]))"
    big, text, zero = _run(js)
    assert "12" in big and "800" in big and "К" not in big, f"цена сокращена: {big!r}"
    assert "4" in text and "500" in text, f"цена строкой не разобрана: {text!r}"
    assert zero == "0", f"ноль — это ноль, а не {zero!r}"


def test_the_prices_do_not_format_themselves():
    """Храповик: `Number(x).toLocaleString('ru-RU')` на цене не возвращается."""
    src = miniapp_everything()
    bad = re.findall(r"Number\((?:[^()]|\([^()]*\))*\)\s*\.toLocaleString\('ru-RU'\)", src)
    assert re.findall(r"Number\((?:[^()]|\([^()]*\))*\)\s*\.toLocaleString\('ru-RU'\)",
                      src + "\nNumber(p.price).toLocaleString('ru-RU')"), "мерка слепа"
    unguarded = [b for b in bad if "|| 0" not in b and "||0" not in b]
    assert not unguarded, (
        f"цена печатается сырой: {unguarded} — для точных чисел есть `exactNum`")

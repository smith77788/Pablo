"""Второе нажатие «Показать ещё» до ответа не дописывает ту же страницу дважды.

Смещение следующей страницы каждый загрузчик мини-аппа считает одинаково — как
длину уже показанного списка (`offset=' + ROWS.length`). Пока ответ не пришёл,
длина не меняется, поэтому второе нажатие просит У СЕРВЕРА ТО ЖЕ САМОЕ и
дописывает ту же страницу второй раз: в списке появляются дубли, счётчик «N из
M» перескакивает через страницу, а кнопка исчезает раньше, чем кончились
записи. Из двадцати девяти страничных загрузчиков мини-аппа своей защиты не
было ни у одного — её должна держать кнопка.

Нажимают второй раз не от нетерпения: кнопка на нажатие никак не отвечала, и
отсутствие ответа читается как непопадание по кнопке.

Вторая половина правила важнее первой: кнопка обязана ВЕРНУТЬСЯ, если загрузка
не удалась. Часть загрузчиков на ошибке только показывает всплывашку и выходит,
ничего не перерисовывая (`loadMoreStrike`), и кнопка без возврата залипла бы
«Загружаю…» навсегда — страница стала бы недостижимой. Это ровно тот случай,
когда «починка» одного направления молча ломает другое, поэтому проверяются оба.

Проверка исполняет настоящий `onclick` и настоящий `uxMoreGuard` из
`index.html` поддельной кнопкой, а не ищет слова в исходнике: слова можно
написать и не исполнить.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from tests.miniapp_source import miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, "mini_app", "index.html")


def _fn_source(name: str) -> str:
    src = miniapp_source()
    i = src.index(f"function {name}(")
    j = src.index("\n}", i)
    return src[i:j + 2]


def _node(js: str) -> dict:
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _render(shown: int, total: int, call: str) -> str:
    """Настоящий `moreBtn`, исполненный в node."""
    return _node(
        "const num = v => String(v);\n"
        + _fn_source("moreBtn")
        + f"\nprocess.stdout.write(JSON.stringify(moreBtn({shown}, {total},"
          f" {json.dumps(call)})));"
    )


def _handler(html: str) -> str:
    m = re.search(r'onclick="([^"]*)"', html)
    assert m, f"у кнопки «Показать ещё» нет обработчика: {html}"
    return m.group(1).replace("&quot;", '"').replace("&amp;", "&")


def _press(handler: str, loader: str, twice: bool = True) -> dict:
    """Нажимает кнопку один или два раза и возвращает, что с ней стало."""
    js = f"""
      {_fn_source('uxMoreGuard')}
      const btn = {{disabled: false, textContent: 'Показать ещё · 30 из 80',
                   isConnected: true}};
      let calls = 0;
      {loader}
      const press = function () {{ {handler} }};
      press.call(btn);
      const afterFirst = {{calls, disabled: btn.disabled, label: btn.textContent}};
      // Браузер отключённую кнопку не нажмёт, но обработчик защищается сам:
      // разметку перерисовывают, и состояние узла переживает не всё.
      {'press.call(btn);' if twice else ''}
      process.stdout.write(JSON.stringify(
        {{afterFirst, calls, disabled: btn.disabled, label: btn.textContent}}));
    """
    return _node(js)


def test_the_button_is_gone_when_nothing_is_left():
    assert _render(80, 80, "loadMore(true)") == ""
    assert _render(80, 30, "loadMore(true)") == ""
    assert _render(30, 80, "loadMore(true)") != ""


def test_a_second_press_before_the_answer_asks_for_nothing():
    handler = _handler(_render(30, 80, "loadMore(true)"))
    assert "loadMore(true)" in handler, (
        "обработчик перестал звать загрузчик — кнопка стала украшением")
    # Загрузчик, который ещё не ответил: обещание висит.
    got = _press(handler, "const loadMore = () => { calls++; return new Promise(() => {}); };")

    assert got["afterFirst"]["calls"] == 1, (
        "первое нажатие не зовёт загрузчик вовсе: кнопка перестала работать")
    assert got["afterFirst"]["disabled"] is True, (
        "кнопка не отключилась на время загрузки — второе нажатие попросит ту "
        "же страницу с тем же смещением и список получит дубли")
    assert got["afterFirst"]["label"] != "Показать ещё · 30 из 80", (
        "кнопка молчит о том, что грузит: именно молчание и заставляет "
        "нажимать второй раз")
    assert got["calls"] == 1, (
        f"второе нажатие всё-таки позвало загрузчик ({got['calls']} раза) — "
        "та же страница дописывается дважды")


def test_a_failed_load_gives_the_button_back():
    handler = _handler(_render(30, 80, "loadMore(true)"))
    # Так ведёт себя `loadMoreStrike`: всплывашка и выход, без перерисовки.
    js = f"""
      {_fn_source('uxMoreGuard')}
      const btn = {{disabled: false, textContent: 'Показать ещё · 30 из 80',
                   isConnected: true}};
      let calls = 0;
      const loadMore = async () => {{ calls++; return undefined; }};
      const press = function () {{ {handler} }};
      press.call(btn);
      setTimeout(() => process.stdout.write(JSON.stringify(
        {{calls, disabled: btn.disabled, label: btn.textContent}})), 10);
    """
    got = _node(js)
    assert got["label"] == "Показать ещё · 30 из 80" and got["disabled"] is False, (
        "после неудачной загрузки кнопка осталась отключённой и подписанной "
        f"«{got['label']}» — следующая страница стала недостижимой")


def test_a_successful_load_does_not_resurrect_the_old_button():
    handler = _handler(_render(30, 80, "loadMore(true)"))
    js = f"""
      {_fn_source('uxMoreGuard')}
      const btn = {{disabled: false, textContent: 'Показать ещё · 30 из 80',
                   isConnected: true}};
      let calls = 0;
      // Удачная загрузка перерисовывает список: прежний узел из документа уходит.
      const loadMore = async () => {{ calls++; btn.isConnected = false; }};
      const press = function () {{ {handler} }};
      press.call(btn);
      setTimeout(() => process.stdout.write(JSON.stringify(
        {{calls, disabled: btn.disabled, label: btn.textContent}})), 10);
    """
    got = _node(js)
    assert got["disabled"] is True and got["label"] != "Показать ещё · 30 из 80", (
        "кнопку вернули уже после того, как список перерисовали: на экране "
        f"снова «{got['label']}» поверх новой разметки")

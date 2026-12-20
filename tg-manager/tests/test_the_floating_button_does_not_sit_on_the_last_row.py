"""Кнопка «наверх» не лежит на последней строке списка.

Плавающая кнопка `.ux-top` висит `position:fixed` в правом нижнем углу, над
таббаром и НАД содержимым экрана. Нижний запас у списков (`.sb`) считался
только по таббару, поэтому пока кнопка показана, правый нижний угол
содержимого — примерно 56×56 — был ею закрыт. В этом углу у строк стоят
действия: «⏹ Остановить совсем» у автопостинга, «✕» у слепка ДНК, «Удалить» в
карточках. Нажатие по ним попадало в «наверх», то есть экран уезжал вверх
вместо действия, и это читалось как «кнопка не работает».

Замечено обходом рендера: `openAdminStats` и `openAudienceAnalytics` отдавали
находку «ЗАКРЫТО: div под button.ux-top» с живым числом внутри.

Починка парная и обязана оставаться парной: вместе с показом кнопки экран
получает класс `ux-topspace`, а класс выдаёт запас снизу ровно на её след.
Запас без класса — пустота на всех непрокрученных экранах; класс без запаса —
снова накрытая строка.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
CSS = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
UX = (ROOT / "mini_app" / "screens" / "ux_kit.js").read_text(encoding="utf-8")


def test_the_reserve_exists_in_css():
    assert ".screen.ux-topspace .sb{" in CSS, (
        "запаса под плавающей кнопкой нет — последняя строка снова под ней")
    assert ".screen.ux-topspace .sub-sb{padding-bottom:124px}" in CSS, (
        "вложенный экран прячет таббар, поэтому запас считается от низа окна: "
        "кнопка стоит на 72px и сама 42px высотой — меньше 114px не закрывает её")
    # Запас обязан быть БОЛЬШЕ обычного, иначе он ничего не резервирует.
    base = CSS.split(".sb{padding-bottom:calc(")[1].split(")}")[0]
    more = CSS.split(".screen.ux-topspace .sb{padding-bottom:calc(")[1].split(")}")[0]
    assert base != more and "72px" in more, f"запас не вырос: {more}"


def test_the_reserve_is_only_for_screens_with_the_button():
    """Общий `.sb` трогать нельзя: это пустота на каждом коротком экране."""
    plain = CSS.split(".sb{padding-bottom:calc(")[1].split(")}")[0]
    assert "72px" not in plain, (
        "запас переехал в общее правило — пустота появится везде")


def test_the_class_and_the_button_move_together():
    """Пробник: класс выдаётся и снимается ровно вместе с кнопкой."""
    if not shutil.which("node"):
        pytest.skip("нет node")
    body = UX.split("function uxSyncTopButton")[1]
    body = "function uxSyncTopButton" + body.split("\n}\n")[0] + "\n}\n"
    js = """
// Размер запаса МЕРЯЕТСЯ по следу кнопки, а не берётся числом, поэтому стенду
// нужна геометрия и перо для переменной: без них функция падала с TypeError, и
// пробник переставал видеть заведомо живой код (14.12.2026).
const btn = {style: {display: 'start'},
  getBoundingClientRect: () => ({top: 700, bottom: 748})};
const cls = new Set();
const screenEl = {scrollTop: 0, classList: {
  toggle: (n, on) => { if (on) cls.add(n); else cls.delete(n); }},
  getBoundingClientRect: () => ({top: 0, bottom: 780})};
const UX_TOP_AT = 600;
// 14.12.2026: запасов теперь ДВА — метка на экране (`ux-topspace`, её правила
// посчитаны по следу кнопки) и метка на body (`ux-fab-room`, её ставит
// канонная ветка, и правило в стилях само выбирает показанный экран). Стенд
// без `document.body` падал с TypeError, то есть пробник перестал видеть
// заведомо живой код; обе метки обязаны выдаваться и сниматься вместе с
// кнопкой, поэтому проверяются обе.
const bodyCls = new Set();
const room = {};
const document = {getElementById: () => btn, body: {
  classList: {toggle: (n, on) => { if (on) bodyCls.add(n); else bodyCls.delete(n); }},
  style: {setProperty: (n, v) => { room[n] = v; }}}};
function uxActiveScreen() { return screenEl; }
""" + body + """
const out = [];
for (const top of [0, 1200, 0]) {
  screenEl.scrollTop = top;
  uxSyncTopButton();
  out.push([btn.style.display === '', cls.has('ux-topspace'),
            bodyCls.has('ux-fab-room')]);
}
console.log(JSON.stringify(out));
"""
    res = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True)
    got = json.loads(res.stdout)
    assert got == [[False, False, False], [True, True, True],
                   [False, False, False]], got

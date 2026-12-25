"""Измеритель вёрстки мерил экран ДО того, как приложение на прокрутку ответило.

Проверка «что закрыто чужим элементом» снимается в упоре прокрутки, и сам
упор делается присваиванием `scrollTop`. Присваивание обработчик приложения не
вызывает, а плавающая кнопка «наверх» показывается и выдаёт экрану запас снизу
(`ux-topspace`) именно по событию `scroll`. Поэтому мерка снималась в вёрстке
БЕЗ запаса, и выдавала «button.ux-top закрывает последнюю строку» на экранах,
где в браузере не закрыто ничего: проверено на `s-audience-analytics` — класс
стоит, запас 124px, пересечения прямоугольников нет.

Второй проход прокрутки тут не украшение: запас УДЛИНЯЕТ содержимое ровно на
свою высоту, и после одного прохода прокрутка короче конца на эти же пиксели —
тогда мерка закрытого текста не снимается вовсе («прокрутка не дошла до
конца», десять экранов разом).

Падает без фикса: событие не отдаётся и проход один.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "deploy" / "scripts" / "render_miniapp.mjs").read_text(encoding="utf-8")


def _scroll_end() -> str:
    i = SRC.index("const SCROLL_END = () => {")
    return SRC[i:SRC.index("\n};", i)]


def test_the_app_gets_the_scroll_event():
    body = _scroll_end()
    assert "dispatchEvent(new Event('scroll'" in body, (
        "приложение не узнаёт о прокрутке, и мерка снимается в чужой вёрстке")


def test_the_scroll_runs_twice():
    body = _scroll_end()
    assert re.search(r"for \(let pass = 0; pass < 2; pass\+\+\)", body), (
        "запас снизу удлиняет содержимое — без второго прохода упор не "
        "достигается и закрытый текст не мерится вовсе")
    # Событие — только после первого прохода: второе не нужно и лишь путало бы.
    assert "if (!pass)" in body


def test_the_clearance_rule_still_exists():
    """Мерка опирается на то, что запас снизу вообще есть в стилях."""
    html = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    assert ".screen.ux-topspace .sb{" in html
    assert ".screen.ux-topspace .sub-sb{" in html

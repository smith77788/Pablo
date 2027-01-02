"""Выбор целей идёт по всему списку, а не по странице кэша.

Один класс в трёх окнах: список приходит СТРАНИЦЕЙ (ручка `/api/miniapp/bots`
отдаёт 500 по умолчанию, `profile_setter/status` обрезан пятью сотнями), а
окно и выбирает, и ищет по загруженному своим `includes(q)`. У владельца с
большим флотом это значит три неправды сразу: цели за потолком страницы в
списке нет, «Никого не нашлось» утверждает, что её нет вовсе, а подпись «из
500» читается как «это все». Хуже всего третье: массовое действие уходит не
на тех, кого владелец считал выбранными.

Починка у всех трёх одинаковая: просить список целиком там, где ручка это
умеет, и называть числа честно там, где потолок остаётся.

`profile_setter/status` отдельно: «Доступно» считалось как длина обрезанной
страницы, то есть МЕНЬШЕ правды и подавалось как факт. Теперь число считает
запрос с теми же условиями, что и страница.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
CLA = (ROOT / "mini_app" / "screens" / "clone_adapt.js").read_text(encoding="utf-8")
# Комментарии рассказывают о прошлом поведении теми же словами, поэтому
# «так больше не делают» проверяем по КОДУ, без строк пояснений.
CLA_CODE = "\n".join(l for l in CLA.splitlines() if not l.strip().startswith("//"))

from tests.miniapp_source import (  # noqa: E402
    api_function,
    js_function,
    miniapp_everything,
)

# Экраны вынесены в screens/*.js: читать один монолит значит ослепнуть после
# очередного выноса (tests/test_tests_do_not_pin_the_monolith.py).
HTML = miniapp_everything()



def test_the_clone_targets_are_the_whole_fleet():
    # Число больше не пишется здесь руками: все выпадашки ботов берут один
    # BOT_PICK_LIMIT (круг 31), иначе цифры снова разойдутся по экранам.
    # Храповик поэтому проверяет и вызов, и само значение имени.
    assert "/api/miniapp/bots?limit=' + BOT_PICK_LIMIT" in CLA, (
        "перенос профиля выбирает цели из страницы в 500 ботов")
    assert re.search(r"const BOT_PICK_LIMIT\s*=\s*5000", HTML), (
        "BOT_PICK_LIMIT больше не равен потолку ручки (max_val=5000)")
    assert "Никого не нашлось" not in CLA_CODE, (
        "пустой ответ поиска снова не называет, среди скольких искали")
    assert "Среди ' + num(CLA.bots.length)" in CLA


def test_the_setter_counts_the_whole_fleet_not_the_page():
    fn = api_function("profile_setter_status")
    assert "COUNT(*) FROM tg_accounts" in fn, (
        "«Доступно» снова считается длиной обрезанной страницы")
    # Условия счёта обязаны совпадать с условиями страницы, иначе число врёт
    # в другую сторону.
    for cond in ("is_active=TRUE", "session_str IS NOT NULL", "cooldown_until"):
        assert fn.count(cond) >= 2, f"счёт и страница расходятся по условию {cond}"
    assert '"shown_accounts"' in fn and '"has_more"' in fn, (
        "ответ не говорит, что список обрезан")


def test_the_setter_screen_says_both_numbers():
    line = js_function("_setterPickedLine")
    assert "показаны первые" in line, (
        "подпись не отличает «выбрано из показанных» от «всего во флоте»")
    assert "SETTER_TOTAL" in line and "Math.max(" in line, (
        "подпись верит неполному числу")
    assert "Поиск ничего не нашёл" not in HTML, (
        "пустой ответ поиска аккаунтов снова не называет, среди скольких искали")


def test_the_same_filter_everywhere():
    """Список и «отметить все» обязаны отбирать одинаково — иначе галочка
    ставится тем, кого на экране нет."""
    for src, needle in ((HTML, r"SETTER_ACCS\s*\n?\s*\.?filter\(a => !q \|\|"),
                        (CLA, r"CLA\.bots\.filter\(b => Number\(b\.bot_id\) !== src\)")):
        assert len(re.findall(needle, src)) >= 2, f"формы отбора разошлись: {needle}"

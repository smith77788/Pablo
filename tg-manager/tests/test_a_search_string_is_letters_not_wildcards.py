"""«%» и «_» в поиске были джокерами, а не буквами.

Четыре поиска собирали шаблон прямо в запросе (`col ILIKE '%' || $N || '%'`),
то есть символы запроса попадали в шаблон как есть: «_» совпадал с ЛЮБОЙ
строкой, «%» — со всеми записями сразу, а «100%» находил «100» и что угодно
после. Это не дыра (параметр биндится), а молчаливая ложь: владелец видит
полный список там, где ждал один результат, и читает это как «поиск не
работает» или, хуже, как «совпадений много».

Проверено на живой базе 13.12.2026 (четыре подписчика, один из них
«100% скидка»): до фикса запрос «%» отдавал 4 из 4 и «_» — 4 из 4, после
фикса оба отдают ровно одного.

Шаблон собирает ОДНА дверь (`mini_app_find.like_or_all`): пустой запрос
остаётся пустой строкой, ею условие `($N = '' OR …)` и выключается, поэтому
срез и его отсутствие держит один параметр.

Падает без фикса: в четырёх модулях остаётся склейка `ILIKE '%' || $N || '%'`.
"""
import pathlib
import re

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_SERVICES = sorted((_ROOT / "services").glob("*.py"))

# Склейка шаблона прямо в тексте запроса — ровно та форма, что искажала поиск.
_GLUED = re.compile(r"ILIKE\s*'%'\s*\|\|")


def test_no_module_glues_the_pattern_into_the_query():
    bad = []
    for f in _SERVICES:
        src = f.read_text(encoding="utf-8")
        for m in _GLUED.finditer(src):
            bad.append(f"{f.name}:{src[:m.start()].count(chr(10)) + 1}")
    assert not bad, (
        "шаблон склеен в запросе, значит «%» и «_» из запроса остались "
        "джокерами: " + ", ".join(bad))


def test_the_detector_sees_a_planted_example():
    # Пробник: детектор, переставший видеть заведомо больной пример, сломан сам.
    assert _GLUED.search("WHERE username ILIKE '%' || $2 || '%'")
    assert not _GLUED.search("WHERE username ILIKE $2 ESCAPE '\\\\'")


def test_the_door_escapes_and_keeps_the_empty_query_empty():
    import sys
    sys.path.insert(0, str(_ROOT))
    from services.mini_app_find import like_or_all
    assert like_or_all("") == "", (
        "пустой запрос обязан остаться пустым: им выключается условие среза")
    assert like_or_all(None) == ""
    assert like_or_all("%") == "%\\%%", "«%» обязан стать буквой"
    assert like_or_all("_") == "%\\_%", "«_» обязан стать буквой"
    assert like_or_all("a\\b") == "%a\\\\b%", "обратная косая — тоже буква"


def test_the_escaped_searches_declare_the_escape_character():
    # ILIKE $N без ESCAPE полагается на умолчание сервера; у поиска, где
    # экранирование и есть смысл правки, символ называется явно.
    for name in ("mini_app_bots.py", "mini_app_admin.py",
                 "mini_app_content.py", "mini_app_warmup.py"):
        src = (_ROOT / "services" / name).read_text(encoding="utf-8")
        assert "like_or_all(" in src, name + ": поиск собран мимо общей двери"
        assert "ESCAPE" in src, name + ": у ILIKE не назван символ экранирования"

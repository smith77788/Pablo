"""Пикер аккаунтов видит весь флот, а не первые двести строк.

НАХОДКА (07.12.2026, круг 20). Ручка `/api/miniapp/accounts` режет `limit` до
200 НА СЕРВЕРЕ (`min(200, …)`), и просить больше бессмысленно: лишнее молча
отрезается. Пикеры просили `?limit=500` и показывали полученные двести строк
как весь флот. Общая дверь пикеров (`accPickerLoad`) брала ОДНУ страницу и
честно писала «остальные найдите поиском» — честно, но аккаунт за двухсотым
всё равно нельзя было ни отметить галочкой, ни осмысленно выбрать «все»:
отметка накрывала показанное, а не флот.

Теперь общая дверь берёт страницы подряд, пока сервер не скажет, что всё, — до
разумного предела в тысячу (пять запросов; дальше пикер сам хуже поиска). Это
одна правка на все пикеры, которые её зовут: прогрев, призрак, присутствие,
отбор целей и прочие.

ОТДЕЛЬНО ПРО ИСКЛЮЧЕНИЯ ЩИТА. Там была своя модалка с галочками и своим
запросом на 500 строк: аккаунт за двухсотым в исключения было не внести
никак. Теперь это общий пикер, и загрузку он берёт у той же двери — своего
запроса у него нет, иначе появилась бы вторая реализация загрузки флота.
"""
from __future__ import annotations

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
PICKER = open(os.path.join(ROOT, "mini_app", "screens", "account_picker.js"),
              encoding="utf-8").read()
ACC_API = open(os.path.join(ROOT, "services", "mini_app_accounts.py"),
               encoding="utf-8").read()


def _fn(src: str, name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", src)
    assert m, f"функция {name} не найдена"
    i = src.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i:j + 1]
    raise AssertionError(name)


def test_the_server_really_caps_the_limit():
    """Утверждение, на котором держится всё остальное."""
    assert "min(200, max(1, int(qs.get(\"limit\", 100))))" in ACC_API, (
        "потолок ручки изменился — пересмотрите предел и подписи пикера")


def test_the_shared_door_walks_the_pages():
    fn = _fn(HTML, "accPickerLoad")
    assert "offset=" in fn, "дверь берёт одну страницу"
    assert "for (" in fn, "страницы не перебираются"
    assert "ACC_PICKER_MAX" in fn, "перебор без предела"
    assert "if (!more || !rows.length) break;" in fn, (
        "цикл не останавливается на пустой странице: ручка, не отдающая "
        "has_more, крутила бы его до предела на каждом открытии пикера")


def test_the_limit_asked_matches_the_server_cap():
    fn = _fn(HTML, "accPickerLoad")
    assert "limit=' + ACC_PICKER_PAGE" in fn
    assert "ACC_PICKER_PAGE = 200" in HTML, (
        "просить больше серверного потолка бессмысленно — лишнее отрежут молча")


def test_no_picker_asks_for_more_than_the_cap():
    """Запросов на 500 аккаунтов в пикерах больше нет."""
    bad = re.findall(r"/api/miniapp/accounts\?[^'\"]*limit=(\d+)", HTML)
    over = [n for n in bad if int(n) > 200]
    assert not over, (
        "пикер просит больше серверного потолка и получит молча урезанный "
        f"ответ: limit={over}")


def test_the_note_tells_the_truth_about_the_cap():
    fn = _fn(HTML, "accPickerNote")
    assert "предел одного пикера" in fn
    # Итог печатается через общий `num()` — он отдаёт «—» вместо «undefined»,
    # если итога в ответе нет. Сторож на точной строке `r.total` краснел на
    # этой правке, хотя приписка итог по-прежнему называет.
    assert re.search(r"из '\s*\+\s*(?:num\()?r\.total", fn), (
        "приписка не называет итог по флоту")


def test_the_shield_exemptions_use_the_shared_picker():
    fn = _fn(HTML, "shieldPickExempt")
    assert "pickAccounts(" in fn
    assert "/api/miniapp/accounts" not in fn, (
        "своя загрузка флота вернулась — вторая реализация разойдётся с общей")
    assert "exempt_account_ids" in fn


def _no_comments(src: str) -> str:
    return "\n".join(l for l in src.splitlines()
                     if not l.lstrip().startswith("//"))


def test_the_modal_picker_has_no_query_of_its_own():
    assert "/api/miniapp/accounts" not in _no_comments(PICKER), (
        "модальный пикер снова ходит в ручку сам")
    assert "accPickerLoad(" in PICKER


def test_the_modal_picker_searches_on_the_server():
    assert "inp.oninput" in PICKER and "setTimeout" in PICKER, (
        "поиск без задержки бьёт ручку на каждую букву")
    assert "q = inp.value.trim()" in PICKER


def test_the_modal_picker_names_the_total_and_the_choice():
    assert "'Показано ' + num(rows.length) + ' из ' + num(total)" in PICKER
    assert "выбрано " in PICKER, (
        "мультивыбор без счётчика выбранных: на трёхсот строках непонятно, "
        "сколько отмечено")


def test_the_empty_state_separates_no_accounts_from_no_matches():
    assert "По запросу ничего не нашлось" in PICKER
    assert "Аккаунтов пока нет" in PICKER


def test_the_picker_script_is_loaded():
    assert '<script src="screens/account_picker.js"></script>' in HTML

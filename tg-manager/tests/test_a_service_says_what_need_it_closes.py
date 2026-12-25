"""«Что закрывает услуга» перестало быть мёртвым полем.

РАЗРЫВ. У услуги на площадке есть `resource_kind` — какую потребность
продукта она закрывает (прокси, аккаунты, номера для SMS…). По нему ручка
каталога умеет резать (`?kind=`) с самого начала. Но:

* поля в форме поставщика НЕ БЫЛО: экран читал `mpSrvKind` из несуществующего
  элемента и слал пустую строку — то есть ни одна услуга, заведённая в
  мини-аппе, этого признака не получала;
* среза по нему на экране тоже не было: нажать было негде;
* и слов по-русски для этих кодов не было нигде — а владелец английского не
  понимает.

ЧТО ТЕПЕРЬ. Словарь подписей один и живёт у сервера
(`provider_marketplace.RESOURCE_KIND_RU`), каталог отдаёт его экрану, экран
рисует по нему и поле в форме, и чипы среза, и подпись в строке услуги.
Своих слов экран не заводит.
"""
from __future__ import annotations

import re
from pathlib import Path

from services import provider_marketplace as mp
from tests.miniapp_source import js_function

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "mp_market.js").read_text(encoding="utf-8")


def test_every_kind_has_a_russian_word():
    missing = [k for k in mp.RESOURCE_KINDS if k not in mp.RESOURCE_KIND_RU]
    assert not missing, (
        f"коды без подписи: {missing} — владелец увидит на экране английское слово")
    for code, word in mp.RESOURCE_KIND_RU.items():
        assert re.search(r"[А-Яа-яЁё]", word) or code == "", (
            f"подпись «{word}» для «{code}» не по-русски")


def test_the_form_really_has_the_field():
    assert 'id="mpSrvKind"' in SCREEN, (
        "поля «что закрывает» в форме нет — экран снова шлёт пустую строку из "
        "несуществующего элемента, и признак не ставится ни одной услуге")
    assert "mpKindOptions()" in SCREEN, "поле рисуется не по словарю с сервера"


def test_the_catalog_can_be_sliced_by_need():
    load = js_function("loadMpMarket")
    assert "p.set('kind', MP_KIND)" in load, (
        "срез по потребности не уходит в ручку, хотя она его принимает")
    cat = js_function("_mpCatalog")
    assert "mpSetKind(" in cat, "чипов среза на экране нет — нажать негде"
    assert "MP_KINDS_RU" in cat, "чипы рисуются не по словарю с сервера"
    assert "MP_KIND ||" in cat or "MP_KIND ||" in js_function("mpResetFilters") \
        or "MP_KIND = ''" in js_function("mpResetFilters"), (
        "сброс отбора не снимает срез по потребности")


def test_the_screen_keeps_no_second_dictionary_of_needs():
    for code, word in mp.RESOURCE_KIND_RU.items():
        if word in ("Прокси", "Аккаунты", "Контент", "Дизайн", "Прочее"):
            continue   # эти слова совпадают с названиями КАТЕГОРИЙ — другой словарь
        if code == "":
            continue   # «Не указано» — запасная строка на случай, когда словарь
                       # ещё не приехал: пустой выбор честнее выдуманного списка
        assert word not in SCREEN, (
            f"подпись «{word}» вписана в экран: разойдётся с сервером")


def test_the_handle_sends_the_dictionary():
    src = (ROOT / "services" / "mini_app_mp.py").read_text(encoding="utf-8")
    assert '"kinds_ru": _mp.RESOURCE_KIND_RU' in src, (
        "каталог не отдаёт словарь — экрану придётся выдумать свои слова")


def test_the_provider_can_reach_every_order():
    """Строка «Показано 20 из 134» без кнопки — тупик, а не отчёт.

    `UI.more` звали БЕЗ `fn`: поставщик видел первые двадцать заказов и
    дотянуться до остальных не мог ничем — ни среза, ни поиска на этом экране
    нет. Деньги при этом считаются по всем.
    """
    from tests.miniapp_source import js_function

    draw = js_function("_mpRenderProviderOrders")
    assert "fn:" in draw and "mpProviderOrdersMore" in draw, (
        "у остатка снова нет кнопки — заказы за двадцатым недостижимы")
    more = js_function("mpProviderOrdersMore")
    assert "offset=" in more, "догрузка идёт без смещения — вернутся те же строки"
    assert "known" in more and "filter" in more, (
        "догрузка может дописать тот же заказ дважды")
    assert "role=provider" in more, "догрузка просит чужой срез заказов"

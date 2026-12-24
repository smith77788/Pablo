"""Экран не показывает владельцу слово «undefined» и не пускает в разметку
заголовок канала из Telegram как есть.

Найдено обходом экранов 14.12.2026: заглушка отдаёт одну форму ответа на все
маршруты, поэтому часть полей в ней отсутствует — и пять мест печатали это
отсутствие словом. Владелец читает «📺 @undefined» как название канала, а не
как «данных нет»:

    openAdChannel    | « 📺 @undefined 0/100 Качество »
    openAdAdvertiser | « 🏢 @undefined 0 Размещений — »
    gpOpenGoal       | « 🎯 undefined 0 / 0 сейчас »
    gpEditGoal       | « цель: undefined До скольких »
    openInstagramCampaignReport | « Контакт #undefined · Результат неи »

Причина у всех одна: СКЛЕЙКА идёт раньше esc(). `esc()` обезвреживает null и
undefined (там это проверено и написано в комментарии), но `'@' + c.username`
превращает отсутствие в строку «@undefined» ДО того, как esc что-то увидит.

И второе, уже не про текст: подпись цели роста — это `title` канала, то есть
ВНЕШНИЙ текст из Telegram, и она уходила в innerHTML без esc вообще.
"""
from __future__ import annotations

import re

from tests.miniapp_source import js_function, miniapp_source, source_of


def test_there_is_one_door_for_the_first_non_empty_value():
    """Общая дверь есть и отбрасывает ровно то, что нельзя показывать."""
    body = js_function("oneOf")
    for token in ("undefined", "null", "NaN"):
        assert f"'{token}'" in body, f"oneOf не отбрасывает слово {token}"
    assert "Number.isFinite" in body, "oneOf не отбрасывает NaN-число"
    at = js_function("atName")
    assert "oneOf(" in at and "'@'" in at, "atName не опирается на oneOf"


def test_the_goal_title_is_escaped_before_it_reaches_the_markup():
    """Заголовок канала из Telegram — внешний текст, и он экранируется."""
    for name in ("gpOpenGoal", "gpEditGoal"):
        body = js_function(name)
        for line in body.splitlines():
            if "gpGoalTitle" not in line and "gpNewSec" not in line:
                continue
            assert "esc(" in line, f"{name}: подпись цели уходит в разметку без esc: {line.strip()}"
            assert "oneOf(" in line, f"{name}: подпись цели без запасного варианта: {line.strip()}"


def test_the_ad_intel_names_never_end_up_as_an_at_sign_and_undefined():
    """В рекламной разведке @ник собирается только когда ник есть."""
    text = source_of("openAdChannel")
    # Комментарии этого файла сами цитируют сломанную форму (это и есть разбор
    # находки), поэтому измеритель читает только код. Пробник ниже проверяет,
    # что он при этом не ослеп: заведомо сломанная строка должна находиться.
    code = "\n".join("" if ln.lstrip().startswith(("//", "*", "/*")) else ln
                     for ln in text.splitlines())
    assert re.search(r"'@' \+ a\.username", "  const nm = '@' + a.username;"), "пробник измерителя сломан"
    for m in re.finditer(r"'@' \+ ([a-z]\.[a-z_]+)", code):
        line = code[: m.start()].count("\n") + 1
        snippet = code.splitlines()[line - 1].strip()
        assert "?" in snippet or "oneOf(" in snippet, (
            f"ad_intel.js:{line} склеивает @ник без проверки: {snippet}")
    assert "function adiWho(" in text, "нет общей двери для подписи рекламодателя"
    assert "function adiChanName(" in text, "нет общей двери для названия канала"
    for name in ("openAdChannel", "openAdAdvertiser"):
        body = js_function(name)
        assert "oneOf(" in body or "adiWho(" in body or "adiChanName(" in body, (
            f"{name} по-прежнему собирает подпись склейкой")


def test_a_row_without_a_username_does_not_pretend_to_be_tappable():
    """Карточка открывается только по нику, значит строка без ника не нажимается."""
    text = source_of("adIntelAdvRow")
    assert "function adiTapAttrs(" in text, "нет двери, убирающей нажатие у строки без ника"
    tap = js_function("adiTapAttrs")
    assert "oneOf(" in tap, "adiTapAttrs решает по сырому значению"
    for name in ("adIntelAdvRow", "adIntelChannelRow"):
        body = js_function(name)
        assert "adiTapAttrs(" in body, f"{name}: строка нажимается всегда"
        assert 'class="row tap"' not in body, f"{name}: нажатие прибито в разметке"


def test_the_campaign_report_names_the_recipient():
    """Отчёт Instagram-рассылки называет человека, а не внутренний номер."""
    src = miniapp_source()
    assert "function igTargetWho(" in src, "нет двери «кто получатель»"
    who = js_function("igTargetWho")
    assert "peer_label" in who, "имя получателя с сервера не читается"
    assert "oneOf(" in who, "подпись получателя собирается склейкой"
    assert "Получатель без имени" in who, "нет честной подписи, когда не известно ничего"
    report = js_function("openInstagramCampaignReport")
    assert "igTargetWho(" in report, "отчёт по-прежнему печатает «Контакт #» склейкой"
    assert "'Контакт #'+row.thread_id" not in report.replace(" ", ""), (
        "отчёт всё ещё склеивает номер напрямую")


def test_a_broadcast_tag_without_a_name_is_not_offered():
    """Вариант рассылки «С тегом #» не предлагает выбрать пустой тег.

    Найдено обходом экранов 14.12.2026 (слияние с канонной веткой): окно
    рассылки печатало «С тегом #undefined (1,2М)» — и это не только некрасиво.
    Такой вариант МОЖНО ВЫБРАТЬ, а тег без имени — пустая аудитория, то есть
    рассылка «никому» выглядела бы поломкой отправки. Строка без имени тега
    пропускается целиком: выбирать в ней нечего.
    """
    body = js_function("loadBcastTagOptions")
    assert "oneOf(" in body, "имя тега по-прежнему берётся сырым"
    assert "continue" in body, "строка без имени тега всё равно попадает в список"
    assert "'С тегом #' + t.tag" not in body, (
        "подпись варианта всё ещё склеивается из сырого значения")

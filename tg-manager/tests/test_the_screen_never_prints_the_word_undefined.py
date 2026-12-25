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


# ── Обход 25.12.2026 (круг 29): ещё шесть мест, где отсутствие поля печаталось
# словом. Живой обход 268 экранов и 82 окон нашёл их в строке сессии прогрева,
# в правилах автоответов бота, в ленте этапов CRM, в краш-тесте и мастере
# менеджера продаж, и на экране сеансов аккаунта («был Invalid Date»).


def test_a_warmup_session_without_a_number_is_not_drawn():
    """Строка без номера сессии не рисуется: её кнопки звали бы /NaN.

    Она же давала по два узла с одним id `wuSessLogundefined` — журнал
    открывался бы не у той строки.
    """
    body = js_function("wuSessions")
    assert "Number.isFinite(Number(s && s.id))" in body.replace("  ", " ") or (
        "Number.isFinite" in body and "filter(" in body), (
        "строка сессии прогрева рисуется и без номера")
    assert "'Сессия #' + s.id" not in body.replace("  ", " "), (
        "номер сессии всё ещё печатается сырым")
    for field in ("current_day", "target_days", "accounts", "targets", "daily_actions"):
        assert f"num(s.{field})" in body, f"{field} печатается сырым числом"
    assert "oneOf(s.plan_label" in body and "oneOf(s.status_label" in body, (
        "подписи плана и состояния печатаются сырыми")


def test_an_automation_rule_says_what_is_not_set():
    """«Когда» и «Что сделать» без ключа говорят «не указано», а не undefined."""
    src = source_of("botAutoRender")
    assert "событие не указано" in src and "действие не указано" in src, (
        "правило автоответа печатает отсутствие события словом undefined")
    assert "oneOf(key)" in src, "ключ правила проверяется сырым"


def test_the_crm_stage_feed_names_the_stage():
    """В ленте сделки этап назван, даже если подпись не приехала."""
    body = source_of("openCrmClient")
    assert "этап не назван" in body, "лента печатает «Этап: undefined»"


def test_the_sales_crash_test_does_not_promise_an_unknown_score():
    """Краш-тест менеджера показывает прочерк, а не «Сдал undefined%»."""
    body = js_function("spCrash")
    assert "num(d.score)" in body, "оценка печатается сырой"
    assert "Number.isFinite(_score)" in body, "знак процента ставится и без оценки"
    for field in ("passed", "total"):
        assert f"num(d.{field})" in body, f"{field} печатается сырым"


def test_the_sales_wizard_always_knows_its_step():
    """Мастер запуска открывается и без номера шага — без «Шаг NaN из 6»."""
    body = js_function("spWiz")
    assert "Number.isFinite(Number(step))" in body, "номер шага берётся сырым"
    assert "Math.min(5" in body and "Math.max(0" in body, (
        "шаг не зажат в границы: полоса прогресса уезжала за край")


def test_an_advice_object_is_not_printed_as_an_object():
    """Совет «что улучшить» приезжает и объектом — печатается его текст."""
    body = source_of("spWiz")
    assert "_advice" in body, "совет печатается склейкой с объектом"
    assert "v.text" in body and "oneOf(" in body, (
        "из объекта-совета не достаётся текст — на экране «[object Object]»")


def test_a_session_time_is_never_invalid_date():
    """Время входа в сеанс — либо время, либо ничего."""
    body = js_function("_accSessWhen")
    assert "Number.isFinite" in body, "отметка времени берётся сырой"
    # 25.12.2026: своя проверка заменена общей дверью `dt` — разбор времени
    # теперь один на всё приложение, и «Invalid Date» он не печатает (см.
    # tests/test_a_broken_timestamp_never_reaches_the_screen.py).
    assert "dt(n," in body, "время печатается мимо общей двери разбора"
    assert ".toLocaleString(" not in body, (
        "toLocaleString не бросает, а печатает «Invalid Date» — это и видел обход")


def test_the_words_screen_offers_what_it_advises():
    """«Добавьте популярные слова в описание бота» — и ни одной кнопки.

    Экран «Что пишут боту» давал совет и список, но сделать с ним на экране
    было нечего: владелец переписывал слова глазами в другое окно. Кнопка
    кладёт их в буфер по убыванию частоты, без чисел — такой список и
    вставляют в описание и в ответы.
    """
    body = js_function("openBotWords")
    assert "botWordsCopy" in body, "совет без кнопки — на экране по-прежнему нечего нажать"
    copy = js_function("botWordsCopy")
    assert "copyToClipboard(" in copy, "кнопка ничего не кладёт в буфер"
    assert "BOT_WORDS_COPY_MAX" in copy, (
        "список уходит в буфер целиком: сотню слов в описание бота не вставляют")
    # Потолок назван на самой кнопке, а не только в отказе.
    assert "_bwCopyCount()" in body and "plural(" in body, (
        "кнопка не говорит, сколько слов скопирует")
    assert "Пока нечего копировать" in copy, (
        "на пустом списке кнопка молча ничего не делает")

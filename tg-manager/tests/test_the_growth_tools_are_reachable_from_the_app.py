"""Круг 32, улучшение 1: счётчики денег достижимы из приложения.

Эти инструменты жили только командой в боте: владелец, который открывает
мини-апп, про них не знал вовсе. Границы, которые здесь стерегутся:

  * у экрана есть плитка в разделе «Продажи» и описание в каталоге функций;
  * каждая строка экрана ведёт в НАСТОЯЩУЮ дверь бота: у start-параметра есть
    обработчик;
  * без имени бота кнопки не притворяются рабочими — показана команда;
  * справочник инструментов не платит байтами первого открытия: он внутри
    функции, а не на верхнем уровне модуля.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app" / "screens" / "sales_growth.js"
INDEX = ROOT / "mini_app" / "index.html"


def _params() -> list[str]:
    body = SCREEN.read_text(encoding="utf-8")
    return re.findall(r"\['([a-z]+)', '", body)


def test_плитка_и_описание_на_месте():
    page = INDEX.read_text(encoding="utf-8")
    assert 'onclick="openSalesGrowth()"' in page
    assert '<div class="mgmt-tile-lbl">Рост продаж</div>' in page
    assert "'Рост продаж':" in page, "без описания плитка нема в каталоге функций"
    assert '<script src="screens/sales_growth.js"></script>' in page
    from services import task_sections as ts
    assert ts.section_of_tile("Рост продаж").key == "sales"


def test_каждая_строка_ведёт_в_настоящую_дверь():
    params = _params()
    assert len(params) >= 10, f"инструментов в списке мало: {params}"
    handlers = "\n".join(
        p.read_text(encoding="utf-8") for p in (ROOT / "bot" / "handlers").glob("*.py"))
    for param in params:
        assert f'F.args == "{param}"' in handlers, (
            f"у строки «{param}» нет двери в боте: ссылка вела бы в никуда")


def test_без_имени_бота_кнопки_не_притворяются():
    body = SCREEN.read_text(encoding="utf-8")
    assert "window._botUsername" in body
    assert "отправьте команду боту сами" in body
    assert "Кнопок, которые никуда не ведут, здесь нет." in body


def test_справочник_не_платит_первым_открытием():
    body = SCREEN.read_text(encoding="utf-8")
    top = body.split("function growthRows", 1)[0]
    assert "GROWTH_TOOLS" not in top, (
        "справочник на верхнем уровне попадёт в первое открытие: держите его "
        "внутри функции")


def test_цифры_приходят_в_приложение_а_не_только_в_бота():
    body = SCREEN.read_text(encoding="utf-8")
    assert "/api/miniapp/sales_growth/summary" in body
    assert "growthKpi" in body
    assert "Цифры сейчас не" in body, "сбой запроса не должен выглядеть нулём"
    page = INDEX.read_text(encoding="utf-8")
    assert 'id="growthKpi"' in page
    snapshot = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/sales_growth/summary" in snapshot, (
        "новый маршрут обязан попасть в снимок тем же коммитом")


def test_сводка_считается_по_владельцу():
    api = (ROOT / "services" / "mini_app_sales_growth.py").read_text(encoding="utf-8")
    assert "_get_uid(request)" in api and "Требуется вход" in api
    assert "int(uid)" in api, "запрос обязан быть по владельцу входа"
    assert "money" in api, "суммы отдаём по валютам, а не одной цифрой"


def test_ждущие_клиенты_ведут_во_входящие():
    body = SCREEN.read_text(encoding="utf-8")
    assert "openInboxWaiting()" in body, "с числом ждущих должно быть что делать"
    assert "кликабельными не притворяются" in body
    inbox = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text(encoding="utf-8")
    assert "function openInboxWaiting()" in inbox, "дверь во «Входящие» должна быть настоящей"


def test_сравнение_с_позавчера_не_врёт():
    from services import mini_app_sales_growth as g

    # Позавчера в данных нет — стрелки нет вовсе.
    assert g.direction(5, 0, False) is None
    assert g.direction(0, 0, False) is None
    # Позавчера был и был нулевым — это ноль, а не отсутствие дня.
    assert g.direction(5, 0, True) == g.UP
    assert g.direction(0, 3, True) == g.DOWN
    assert g.direction(3, 3, True) == g.SAME

    day = {"orders": 2, "money": {"UAH": 300000, "USD": 1000}}
    before = {"orders": 3, "money": {"UAH": 100000}}
    out = g.compare(day, before, True)
    assert out["orders"] == g.DOWN and out["orders_was"] == 3
    # Деньги сравниваются ПО ВАЛЮТАМ и в одну кучу не складываются.
    assert out["money"]["UAH"]["where"] == g.UP
    assert out["money"]["USD"]["where"] == g.UP
    assert out["money"]["USD"]["was"] == 0
    assert "UAH" in out["money"] and "USD" in out["money"]

    blind = g.compare(day, {}, False)
    assert blind["known"] is False
    assert blind["orders"] is None
    assert all(v["where"] is None for v in blind["money"].values())


def test_экран_говорит_когда_сравнивать_не_с_чем():
    body = SCREEN.read_text(encoding="utf-8")
    assert "сравнивать не с чем" in body, "нет позавчера — так и сказать, а не рисовать стрелку"
    assert "ch.known" in body
    src = (ROOT / "services" / "mini_app_sales_growth.py").read_text(encoding="utf-8")
    assert "before_known" in src and "timedelta(days=1)" in src


def test_вердикты_по_источникам_видно_в_приложении():
    body = SCREEN.read_text(encoding="utf-8")
    assert "/api/miniapp/sales_growth/sources" in body
    assert "growthSources" in body
    # Нечего судить — так и сказано, а не пустой список.
    assert "судить не о чем" in body
    # Нет ответа — отправляем туда, где тот же отчёт точно есть.
    assert "/verdict" in body
    # Оговорки «рано» и «данных мало» не прячутся.
    assert "сужу через сутки" in body and "людей мало для вывода" in body
    index = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    assert 'id="growthSources"' in index, "блоку нужно место в разметке экрана"
    snapshot = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/sales_growth/sources" in snapshot


def test_подписи_вердиктов_берутся_из_общего_словаря():
    src = (ROOT / "services" / "mini_app_sales_growth.py").read_text(encoding="utf-8")
    # Свой список подписей разошёлся бы с ботом на первой же правке.
    assert "source_verdict._LABEL.get" in src
    assert "source_verdict.MIN_PEOPLE" in src
    assert "_get_uid(request)" in src and "Требуется вход" in src


def test_карта_потерь_по_часам_в_приложении():
    body = SCREEN.read_text(encoding="utf-8")
    assert "/api/miniapp/sales_growth/hours" in body
    # Мерила нет — так и сказано, а не «ноль потерь».
    assert "сравнивать не с чем" in body
    assert "недобор около" in body, "это оценка недобора, а не факт убытка"
    assert "errHtml(errRu(e), 'growthHours()')" in body, "из ошибки нужен выход"
    index = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    assert 'id="growthHours"' in index
    snapshot = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/sales_growth/hours" in snapshot
    src = (ROOT / "services" / "mini_app_sales_growth.py").read_text(encoding="utf-8")
    # Расчёт и пороги — из общего модуля, своих чисел здесь нет.
    assert "hour_map.report" in src and "hour_map.MIN_DIALOGS" in src
    assert "hour_map.DOW" in src and "hour_map.shift_hint" in src
    assert 'data.get("best") is not None' in src


def test_цена_живого_покупателя_в_приложении():
    body = SCREEN.read_text(encoding="utf-8")
    assert "/api/miniapp/sales_growth/buyers" in body
    # Нет расхода или нет покупателей — так и сказано, а не ноль за покупателя.
    assert "расход не внесён" in body and "покупателей ещё нет" in body
    # Доля оставшихся — только по тем, кому уже есть неделя.
    assert "неделя ещё не прошла" in body
    assert "errHtml(errRu(e), 'growthBuyers()')" in body
    index = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    assert 'id="growthBuyers"' in index
    snapshot = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/sales_growth/buyers" in snapshot
    src = (ROOT / "services" / "mini_app_sales_growth.py").read_text(encoding="utf-8")
    assert "live_buyer.report" in src and "live_buyer.SETTLE_DAYS" in src
    # per_buyer пробрасывается как есть: None здесь — не ноль.
    assert 'row.get("per_buyer")' in src and 'row.get("share")' in src


def test_тяжёлые_отчёты_грузятся_по_нажатию():
    body = SCREEN.read_text(encoding="utf-8")
    # Открытие экрана не тянет три недельных отчёта разом.
    assert "growthFold('growthSources')" in body
    assert "growthFold('growthHours')" in body
    assert "growthFold('growthBuyers')" in body
    opener = body.split("function openSalesGrowth()", 1)[1]
    for fn in ("growthSources();", "growthHours();", "growthBuyers();"):
        assert fn not in opener, "отчёт не должен грузиться при открытии экрана"
    # Кнопка говорит, что под ней, а не «подробнее».
    assert "Показать вердикты по источникам" in body
    assert "Показать, где теряются часы" in body
    assert "Показать цену покупателя" in body
    # Повторное нажатие не шлёт второй запрос.
    assert "box.dataset.loaded" in body


def test_разделы_экрана_не_падают_в_первое_открытие():
    """Имя функции в ключе объекта оставляет её в странице целиком.

    Разрезатель ленивых кусков считает такой ключ ссылкой-значением и
    отказывается уносить функцию в кусок. Так три отчёта этого экрана
    однажды уже попали в первое открытие приложения у всех владельцев.
    """
    import sys

    sys.path.insert(0, str(ROOT))
    from services import miniapp_lazy

    src = SCREEN.read_text(encoding="utf-8")
    script = miniapp_lazy.Script(label="screens/sales_growth.js", src=src, strict=False)
    script.toks = miniapp_lazy.tokenize(src)
    script.funcs = miniapp_lazy.top_level_functions(script.toks)
    lazy, why = miniapp_lazy._safe_refs([script], [])
    stuck = {f.name: why.get(f.name, "?") for f in script.funcs if f.name not in lazy}
    assert not stuck, f"эти функции остаются в первом открытии: {stuck}"


def test_что_принесли_авторы_видно_в_приложении():
    body = SCREEN.read_text(encoding="utf-8")
    assert "/api/miniapp/sales_growth/authors" in body
    # Без ставки выплаты не считаются, и это сказано словом.
    assert "выплаты не считаю: ставка не задана" in body
    # Ставка в другой валюте по курсу не пересчитывается.
    assert "ставка в другой валюте" in body
    assert "errHtml(errRu(e), 'growthAuthors()')" in body
    index = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    assert 'id="growthAuthors"' in index
    snapshot = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/sales_growth/authors" in snapshot
    src = (ROOT / "services" / "mini_app_sales_growth.py").read_text(encoding="utf-8")
    assert "author_payouts.payout_of" in src and "author_payouts.rate_text" in src
    assert "author_payouts.SHOW" in src


def test_список_не_зовёт_в_бота_за_тем_что_уже_здесь():
    body = SCREEN.read_text(encoding="utf-8")
    # Четыре инструмента считаются на этом же экране.
    for tool in ("'verdict'", "'hours'", "'buyer'", "'authors'"):
        assert tool + ": 'growth" in body, f"{tool} должен вести в свой раздел экрана"
    assert "growthJump(" in body and "scrollIntoView" in body
    assert "'ниже'" in body or "ниже</div>" in body
    # Остальные по-прежнему открываются в боте, и это честно.
    assert "growthOpen('" in body or "growthOpen(\\'" in body


def test_утренний_голос_включается_из_приложения():
    body = SCREEN.read_text(encoding="utf-8")
    assert "/api/miniapp/sales_growth/morning" in body
    assert "growthMorningSet(" in body
    # Рисуем ответ сервера, а не нажатие: иначе экран показывал бы несделанное.
    assert "growthMorningRow(!!d.on)" in body
    src = (ROOT / "services" / "mini_app_sales_growth.py").read_text(encoding="utf-8")
    # Ключ и функция общие с ботом: состояния не разойдутся.
    assert "owner_voice.switch" in src and "owner_voice.enabled" in src
    assert "_get_uid(request)" in src
    index = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    assert 'id="growthMorning"' in index
    snapshot = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/sales_growth/morning" in snapshot
    assert "GET /api/miniapp/sales_growth/morning" in snapshot

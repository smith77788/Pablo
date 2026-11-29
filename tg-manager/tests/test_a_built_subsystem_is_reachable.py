"""Построенная подсистема должна быть достижима из приложения.

РАЗРЫВ (круг 3). Опись «ручек без двери» насчитывала сорок восемь путей, и
среди них были ЦЕЛЫЕ подсистемы, построенные до последнего обработчика и
невидимые полностью:

  • host_server — платный модуль: покупка доступа, витрина серверов и прокси,
    свои предложения, аренды в обе стороны. Девять ручек, ни одной кнопки:
    модуль нельзя было ни купить, ни использовать.
  • mp (поставщики) — регистрация, услуги, API-ключи, каталог, модерация.
    Одиннадцать ручек, ни одной кнопки.
  • network/template + network/instance — повторяемые схемы сетей и их
    развёртывание. Семь ручек; повторяемость и была смыслом шаблона.
  • audit + team/members — журнал шагов операций и состав пространства.
    Владелец видел «приглашено 12 из 20» и не мог узнать, кого именно не
    пригласило и почему.
  • accounts/health, circuit_breaker, analytics/realtime, sys_health — ответ
    на вопрос «почему ничего не происходит». Остановленную предохранителем
    очередь владелец читал как поломку продукта.

Здесь проверяется не вид экранов, а связность: у каждой подсистемы есть
экран, у экрана — вход, у вызовов — маршрут, и обратно в опись эти пути уже
не вернутся молча.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
SCREENS = {p.name: p.read_text(encoding="utf-8")
           for p in sorted((ROOT / "mini_app" / "screens").glob("*.js"))}
FRONT = HTML + "\n" + "\n".join(SCREENS.values())

# подсистема → (файл экрана, id экрана, функция входа, пути, которые он зовёт)
SUBSYSTEMS = {
    "Серверы и прокси": (
        "host_market.js", "s-hostmarket", "openHostMarket",
        ["/api/miniapp/host_server/status", "/api/miniapp/host_server/market",
         "/api/miniapp/host_server/my", "/api/miniapp/host_server/buy",
         "/api/miniapp/host_server/rent", "/api/miniapp/host_server/offering"],
    ),
    "Услуги и поставщики": (
        "mp_market.js", "s-mpmarket", "openMpMarket",
        ["/api/miniapp/mp/catalog", "/api/miniapp/mp/mine",
         "/api/miniapp/mp/register", "/api/miniapp/mp/provider/"],
    ),
    "Схемы и экземпляры": (
        "net_schemes.js", "s-netschemes", "openNetSchemes",
        ["/api/miniapp/network/templates", "/api/miniapp/network/instances",
         "/api/miniapp/network/stats", "/api/miniapp/network/instance"],
    ),
    "Журнал действий": (
        "action_log.js", "s-actionlog", "openActionLog",
        ["/api/miniapp/audit", "/api/miniapp/team/members"],
    ),
    "Состояние системы": (
        "diagnostics.js", "s-diagnostics", "openDiagnostics",
        ["/api/miniapp/accounts/health", "/api/miniapp/circuit_breaker",
         "/api/miniapp/analytics/realtime", "/api/miniapp/sys_health"],
    ),
}


def test_every_new_subsystem_has_a_screen_a_way_in_and_its_calls():
    problems = []
    for name, (fname, sid, opener, paths) in SUBSYSTEMS.items():
        src = SCREENS.get(fname)
        if src is None:
            problems.append(f"{name}: нет файла экрана {fname}")
            continue
        if f'id="{sid}"' not in HTML:
            problems.append(f"{name}: нет разметки экрана {sid}")
        if f"function {opener}(" not in src:
            problems.append(f"{name}: нет функции входа {opener}")
        # Вход должен быть нажимаемым: кнопка или плитка в index.html.
        if f"{opener}()" not in HTML:
            problems.append(f"{name}: ко входу {opener} нет кнопки в index.html")
        if f'<script src="screens/{fname}"></script>' not in HTML:
            problems.append(f"{name}: скрипт {fname} не подключён")
        for path in paths:
            if path not in src:
                problems.append(f"{name}: экран не зовёт {path}")
    assert not problems, "подсистема построена, но до неё не дойти:\n  " + "\n  ".join(problems)


def test_the_doorless_registry_shrank_and_cannot_grow_back():
    """Опись долга может только убывать: иначе следующая мёртвая ручка в ней
    затеряется. На 29.11.2026 в ней осталось не больше двадцати путей
    (было сорок восемь)."""
    src = (ROOT / "tests" / "test_every_route_has_a_door.py").read_text(encoding="utf-8")
    m = re.search(r"_KNOWN_DOORLESS\s*=\s*frozenset\(\{(.*?)\n\}\)", src, re.S)
    assert m, "опись не найдена"
    paths = re.findall(r'"(/api/[^"]+)"', m.group(1))
    assert len(paths) <= 20, (
        f"в описи ручек без двери снова {len(paths)} путей: строится то, до "
        "чего нельзя дойти")
    # И ни одна из подсистем этого круга в опись не вернулась.
    for name, (_f, _s, _o, want) in SUBSYSTEMS.items():
        back = [p for p in paths if any(p.startswith(w.rstrip("/")) for w in want)]
        assert not back, f"{name}: пути вернулись в опись долга: {back}"


def test_the_new_screens_name_their_error_and_offer_a_retry():
    """Экран, который молча пустеет на сбое сети, неотличим от «данных нет»."""
    bad = []
    for name, (fname, *_rest) in SUBSYSTEMS.items():
        src = SCREENS[fname]
        if "errHtml(" not in src or "errRu(" not in src:
            bad.append(f"{name}: сбой загрузки не называется по-русски")
        if "retryCall(" not in src:
            bad.append(f"{name}: нет повтора после сбоя")
    assert not bad, "\n".join(bad)


def test_money_screens_do_not_round_the_amount_to_pay():
    """Счёт USDT узнаётся по СУММЕ: округлив её, владелец подтвердит чужой
    платёж, а свой потеряет. Поэтому на экране — ровно amount_usdt."""
    src = SCREENS["host_market.js"]
    assert "amount_usdt" in src, "сумма к переводу не берётся из ответа сервера"
    assert "не округляйте" in src, "владельца не предупредили против округления"
    # Цена в центах у поставщиков делится на сто в ОДНОМ месте.
    mp = SCREENS["mp_market.js"]
    assert mp.count("/ 100") == 1, (
        "перевод центов в деньги больше чем в одном месте — однажды разойдутся")


def test_a_one_time_secret_is_not_shown_in_a_toast():
    """API-ключ показывается один раз: тост исчезает сам, и ключа больше нет
    нигде. Он обязан жить на карточке с кнопкой «Копировать»."""
    src = SCREENS["mp_market.js"]
    m = re.search(r"async function mpIssueKey\([\s\S]*?\n}\n", src)
    assert m, "выдача ключа не найдена"
    body = m.group(0)
    assert "mpCopyKey(" in body, "ключ нельзя скопировать"
    assert "показать ключ второй раз невозможно" in body, (
        "владельцу не сказано, что ключ показывается один раз")
    assert not re.search(r"toast\([^)]*key", body), "ключ уходит в тост"

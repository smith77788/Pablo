"""Авто-воронку можно ЗАПУСТИТЬ в мини-аппе, и экран не врёт про запуск.

НАХОДКА, РАДИ КОТОРОЙ ЭТО НАПИСАНО (07.12.2026). В мини-аппе воронку можно
было завести, наполнить шагами, поправить и посмотреть, кто по ней идёт, — а
запустить нельзя: единственная дверь к `auto_funnel.launch_funnel` жила в
боте. То есть владелец, собравший воронку на экране, оставался с воронкой, по
которой не идёт никто.

И хуже: пустое состояние писало «люди попадают в воронку сами, когда подходят
под сегмент». Сами они не попадают. Таблицу `auto_funnel_runs` заполняет
РОВНО ОДИН путь — запуск по срезу (проверено поиском `INSERT INTO
auto_funnel_runs` по всему коду: одно место). Подсказка объясняла пустой
список причиной, которой не существует, и владелец ждал людей, которые не
придут, — тот же класс, что «Синхронизируйте аккаунты» на пустом поиске.

ЧЕСТНЫЙ ОТВЕТ. Прежний `launch_funnel` отдавал одно число, и ноль у него
означал пять разных вещей: нет воронки, нет шагов, срез назван неизвестно, в
срезе никого, все из среза уже идут. Экран бота печатал на всё это
«Запущено: 0». Поэтому движок получил `launch_funnel_report` с причиной и
русской подписью, а `launch_funnel` стал обёрткой над ним: две реализации
запуска одной воронки разошлись бы на первом же новом срезе.

ИДЕМПОТЕНТНОСТЬ. Повторный запуск безопасен: `ON CONFLICT (funnel_id,
user_id) DO NOTHING`. Это и есть то, что экран обещает подтверждением, —
поэтому тест держит и обещание, и вставку.
"""
from __future__ import annotations

import os
import re

from tests.miniapp_source import api_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
API = api_source()
ENGINE = open(os.path.join(ROOT, "services", "auto_funnel.py"),
              encoding="utf-8").read()
SNAPSHOT = open(os.path.join(ROOT, "tests", "miniapp_routes_snapshot.txt"),
                encoding="utf-8").read()


def _fn(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", HTML)
    assert m, f"функция {name} не найдена"
    i = HTML.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[i:j + 1]
    raise AssertionError(name)


def _handler(name: str) -> str:
    i = API.index(f"async def {name}(request")
    j = API.index("\n    async def ", i + 10)
    return API[i:j]


# ── дверь ────────────────────────────────────────────────────────────────────

def test_the_launch_route_exists():
    """Ручка запуска зарегистрирована и попала в слепок маршрутов."""
    assert 'add_post("/api/miniapp/auto_funnel/{funnel_id}/launch"' in API
    assert "/api/miniapp/auto_funnel/{funnel_id}/launch" in SNAPSHOT, (
        "новая ручка не внесена в слепок маршрутов — дифф слепка нужен в том "
        "же коммите")


def test_the_handler_checks_the_owner_before_launching():
    """Чужую воронку по идентификатору из адреса запустить нельзя."""
    body = _handler("auto_funnel_launch")
    i = body.index("_own_funnel")
    j = body.index("launch_funnel_report")
    assert i < j, "владельца проверяют ПОСЛЕ запуска"
    assert "return _err(\"Воронка не найдена\", 404)" in body


def test_the_handler_refuses_an_unknown_segment():
    body = _handler("auto_funnel_launch")
    assert "LAUNCH_SEGMENTS" in body and "Выберите срез подписчиков" in body


def test_the_segments_ride_with_the_card_not_their_own_route():
    """Срезы едут в карточке: своя ручка ушла бы под {funnel_id}."""
    assert 'add_get("/api/miniapp/auto_funnel/segments"' not in API, (
        "ручка срезов встанет ПОСЛЕ /auto_funnel/{funnel_id} и слово "
        "«segments» уедет в неё как идентификатор воронки")
    assert "LAUNCH_SEGMENTS" in _handler("auto_funnel_detail")


# ── честный отчёт движка ─────────────────────────────────────────────────────

def test_the_engine_names_every_reason_for_zero():
    """У нуля пять разных причин, и каждая названа по-русски."""
    i = ENGINE.index("async def launch_funnel_report(")
    j = ENGINE.index("async def launch_funnel(", i)
    body = ENGINE[i:j]
    for reason in ("unknown_segment", "no_funnel", "no_steps",
                   "empty_segment", "all_already"):
        assert f'"reason": "{reason}"' in body, reason
    # Подпись к каждому отказу — по-русски: владелец не читает по-английски.
    for ru in ("Воронка не найдена", "нет ни одного шага",
               "нет ни одного подписчика", "уже идут по этой воронке"):
        assert ru in body, ru


def test_the_old_counter_is_a_wrapper_not_a_second_query():
    """`launch_funnel` больше не держит своего запроса."""
    i = ENGINE.index("async def launch_funnel(")
    body = ENGINE[i:]
    assert "launch_funnel_report" in body
    assert "INSERT INTO auto_funnel_runs" not in body, (
        "вторая реализация запуска — она разойдётся с первой на новом срезе")


def test_the_launch_is_idempotent():
    """Повторный запуск не ставит человека в воронку второй раз."""
    i = ENGINE.index("async def launch_funnel_report(")
    j = ENGINE.index("async def launch_funnel(", i)
    body = ENGINE[i:j]
    assert "ON CONFLICT (funnel_id, user_id) DO NOTHING" in body
    assert '"already"' in body, (
        "без счётчика «уже шли» повтор выглядит как отказ")


def test_the_segment_labels_live_on_the_server():
    assert "LAUNCH_SEGMENTS: dict[str, str] = {" in ENGINE
    for key in ("all", "new_7d", "new_30d", "inactive_30d"):
        assert f'"{key}":' in ENGINE, key


# ── экран ────────────────────────────────────────────────────────────────────

def test_the_screen_has_a_launch_button():
    fn = _fn("openFunnelSteps")
    assert "afLaunch(" in fn, "кнопки запуска на экране шагов нет"


def test_the_launch_asks_the_segment_and_confirms():
    fn = _fn("afLaunch")
    assert "askChoice(" in fn, "срез не спрашивают"
    assert "askConfirm(" in fn, "запуск по живым людям идёт без подтверждения"
    assert "prompt(" not in fn.replace("askPrompt(", ""), (
        "нативный prompt() в мини-аппе не работает")
    assert "/launch" in fn


def test_the_screen_speaks_the_server_message():
    """Экран печатает ответ сервера, а не своё «Запущено: 0»."""
    fn = _fn("afLaunch")
    assert "r.message" in fn


def test_the_empty_state_no_longer_promises_automatic_entry():
    """Подсказка больше не обещает, что люди придут сами."""
    # Без комментариев: разбор причины в комментарии — не обещание экрану.
    fn = "\n".join(l for l in _fn("openFunnelSteps").splitlines()
                   if not l.lstrip().startswith("//"))
    assert "Люди не попадают в воронку сами" in fn
    assert "люди попадают в воронку сами" not in fn, (
        "вернулась подсказка, объясняющая пустой список причиной, которой "
        "не существует: автоматического входа в воронку в продукте нет")


def test_nothing_else_enrolls_people_into_a_funnel():
    """Контроль утверждения выше: вход в воронку ровно один.

    Если появится второй путь (настоящий автоматический вход), подсказку
    надо будет менять обратно — и этот тест об этом скажет.
    """
    hits = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames
                       if d not in {".git", "__pycache__", "node_modules",
                                    "tests", ".pytest_cache", ".ruff_cache"}]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            p = os.path.join(dirpath, fn)
            with open(p, encoding="utf-8", errors="replace") as f:
                if "INSERT INTO auto_funnel_runs" in f.read():
                    hits.append(os.path.relpath(p, ROOT))
    assert hits == ["services/auto_funnel.py"], hits

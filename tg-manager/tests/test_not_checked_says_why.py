"""«Не проверено» у ключевого слова означало два разных состояния.

РАЗРЫВ. Позиции в поиске Telegram проверяются сами: `services/ranking_checker`
поднимается из `main.py` и раз в час обходит все активные ключи. Но обход
смотрит выдачу ЖИВЫМ аккаунтом владельца, и если свободного доверенного
аккаунта нет — не подключён, в кулдауне, занят операцией — ключ пропускается
МОЛЧА: `log.warning` в журнал, а на экране остаётся «не проверено». Ровно то
же слово стоит у ключа, добавленного минуту назад.

То есть владелец без аккаунтов читал «ещё не успели» там, где правда «проверять
нечем», и ждал часами. Это тот же класс, что пустой список контактов с советом
«синхронизируйте аккаунты»: неверная причина хуже отсутствия причины.

И вторая половина: проверка ПО ТРЕБОВАНИЮ в продукте была — в БОТЕ
(`bot/handlers/ranking.py` зовёт `check_bot_keywords`), — а в мини-аппе её не
было, и экран «Рейтинг» умел только ждать часового обхода.

Условие готовности берётся из той же функции, по которой обход и выбирает
аккаунт (`_get_all_active_accounts`): второй список означал бы, что экран
обещает проверку, которой не будет.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parents[1]
HTML = miniapp_source()
CHECKER = (ROOT / "services" / "ranking_checker.py").read_text(encoding="utf-8")
ROUTES = (ROOT / "services" / "mini_app_ranking.py").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    """Функция ЦЕЛИКОМ, с объявлением: одно тело в скобках node не примет —
    `return` вне функции для него синтаксическая ошибка."""
    m = re.search(r"\n(?:async )?function " + name + r"\(", HTML)
    assert m, f"функция {name} не найдена"
    i = HTML.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[m.start():j + 1] + "\n"
    raise AssertionError(name)


def _node(js: str):
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


_KW = [{"id": 1, "keyword": "курсы", "bot_id": 7, "position": None}]


def _banner(checker, kw=None) -> str:
    js = (
        "let out = '';\n"
        "const num = n => String(n);\n"
        "const document = {getElementById: () => ({set innerHTML(v) { out = v; },"
        " get innerHTML() { return out; }})};\n"
        + _fn("renderRankingChecker")
        + "renderRankingChecker(" + json.dumps(checker) + ", "
        + json.dumps(_KW if kw is None else kw) + ");\n"
        "console.log(JSON.stringify(out));"
    )
    return _node(js)


# ── Готовность считается тем же условием, что и обход ──────────────────────

def test_readiness_reuses_the_selection_the_sweep_itself_uses():
    assert "async def checker_readiness" in CHECKER
    body = CHECKER[CHECKER.index("async def checker_readiness"):]
    body = body[:body.index("# ── On-demand check")]
    assert "_get_all_active_accounts(pool, owner_id)" in body, (
        "готовность считается своим запросом — экран обещал бы проверку, "
        "которой не будет")


def test_a_failed_count_is_not_read_as_no_accounts():
    """Сбой выборки — не «аккаунтов нет»: врать в эту сторону так же нельзя."""
    body = CHECKER[CHECKER.index("async def checker_readiness"):]
    body = body[:body.index("# ── On-demand check")]
    assert '"ok": None' in body, "на сбое выборки возвращается False вместо None"


# ── Экран говорит причину ──────────────────────────────────────────────────

def test_without_a_free_account_the_screen_says_so():
    out = _banner({"ok": False, "free_accounts": 0})
    assert "не проверяются" in out, out
    assert "аккаунт" in out.lower(), out
    # И ведёт туда, где это чинится.
    assert "goTab('accounts')" in out, "сказали о беде и бросили на ней"


def test_with_a_free_account_the_screen_says_how_often_and_offers_a_check():
    out = _banner({"ok": True, "free_accounts": 2, "interval_hours": 1})
    assert "каждый час" in out, out
    assert "rkCheckNow(7)" in out, "проверить сейчас нечем"


def test_an_unknown_state_prints_nothing():
    """Сбой подсчёта — молчание, а не «всё плохо» и не «всё хорошо»."""
    assert _banner({"ok": None, "free_accounts": None}) == ""
    assert _banner(None) == ""


def test_an_empty_keyword_list_gets_no_banner():
    """Слов нет — говорить о проверке нечего, подпись была бы шумом."""
    assert _banner({"ok": False}, kw=[]) == ""


def test_the_banner_offers_a_check_only_when_one_bot_is_tracked():
    """Кнопка проверяет ОДНОГО бота: при двух непонятно, какого она проверит."""
    two = _KW + [{"id": 2, "keyword": "репетитор", "bot_id": 9, "position": 4}]
    out = _banner({"ok": True, "interval_hours": 1}, kw=two)
    assert "rkCheckNow(" not in out, out
    assert "каждый час" in out, out


# ── Проверка по требованию ─────────────────────────────────────────────────

def test_the_check_route_exists_and_is_scoped_to_the_owner():
    assert 'add_post("/api/miniapp/ranking/check", ranking_check_now)' in ROUTES
    body = ROUTES[ROUTES.index("async def ranking_check_now"):]
    body = body[:body.index('app.router.add_post("/api/miniapp/ranking/check"')]
    assert "added_by=$2" in body, "чужого бота можно проверить за чужой счёт"
    assert "check_bot_keywords(" in body, "появилась вторая реализация проверки"


def test_the_route_refuses_early_when_there_is_nothing_to_check_with():
    body = ROUTES[ROUTES.index("async def ranking_check_now"):]
    body = body[:body.index('app.router.add_post("/api/miniapp/ranking/check"')]
    assert "checker_readiness" in body and "409" in body, (
        "пустой список результатов владелец прочитал бы как «ничего не нашлось»")
    # Пустой результат при живой готовности — тоже названная причина.
    assert "нет слов на слежении" in body


def test_the_request_cannot_hang_forever():
    """Проверка идёт живым аккаунтом с паузами против флуда."""
    body = ROUTES[ROUTES.index("async def ranking_check_now"):]
    body = body[:body.index('app.router.add_post("/api/miniapp/ranking/check"')]
    assert "wait_for(" in body and "timeout=" in body
    assert "504" in body, "по таймауту владелец получил бы «внутреннюю ошибку»"


def test_the_screen_reloads_after_a_check():
    body = _fn("rkCheckNow")
    assert "loadRanking()" in body, (
        "позиции проверены, а на экране остались старые числа")

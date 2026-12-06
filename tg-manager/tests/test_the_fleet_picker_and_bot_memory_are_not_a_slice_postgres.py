"""Выбор флота под разогрев и память ботов: страница — не весь список.

РАЗРЫВ, два места одного класса.

* `chatwarmup/accounts` брал `LIMIT 200` без итога. У владельца с флотом
  больше двухсот сто аккаунтов в выборе НЕ СУЩЕСТВОВАЛО — отметить их было
  нечем, — а подпись под списком писала «Свободны сейчас: N из 200», то есть
  долю от куска выдавала за долю от флота. Выбор состава под разогрев чата —
  решение, после которого аккаунты идут в живой чат.
* `semantic_memory` отдавал голый МАССИВ с `LIMIT 300`. У массива нет места
  для итога, поэтому сказать «показано 300 из 480» было физически негде:
  память части ботов на экране не существовала. Конверт (`bots` + `total` +
  `page`) заводится в одном коммите с экраном — общий контракт.

ПОЧЕМУ ЖИВАЯ БАЗА. Проверяется не текст запроса, а то, что вторая страница
действительно приходит и что итог считается по ВСЕМУ владельцу, а не по
странице. На заглушке пула оба условия подтвердились бы формой кода.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py; переменная
та же, INFRAGRAM_TEST_DSN.
"""
from __future__ import annotations

import asyncio
import glob
import json as _json
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991875
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _mk():
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        files = ["schema.sql"] + sorted(
            glob.glob(os.path.join(ROOT, "schema_v*.sql")),
            key=lambda f: int(re.search(r"schema_v(\d+)", f).group(1)))
        for f in files:
            path = f if os.path.isabs(f) else os.path.join(ROOT, f)
            if not os.path.exists(path):
                continue
            try:
                await p.execute(open(path, encoding="utf-8").read())
            except Exception:
                pass
        return p

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_wipe(p))
    _run(_seed(p))
    yield p
    _run(_wipe(p))
    _run(p.close())


async def _wipe(p):
    for sql in ("DELETE FROM tg_accounts WHERE owner_id=$1",
                "DELETE FROM managed_bots WHERE added_by=$1"):
        try:
            await p.execute(sql, OWNER)
        except Exception:
            pass


# Пять аккаунтов и пять ботов: потолок в запросе просим маленький, иначе
# пришлось бы сеять двести строк ради того же утверждения.
N = 5


async def _seed(p):
    for i in range(N):
        await p.execute(
            """INSERT INTO tg_accounts(owner_id, phone, session_str, is_active,
                                       acc_status, trust_score)
               VALUES($1,$2,'seeded',TRUE,'active',$3)""",
            OWNER, f"+7999000{1000 + i}", 1.0 - i / 100.0)
        await p.execute(
            """INSERT INTO managed_bots(bot_id, added_by, username, first_name,
                                        token, is_active)
               VALUES($1,$2,$3,$4,$5,TRUE)""",
            9910000 + i, OWNER, f"bot{i}", f"Бот {i}", f"1:tok{i}")


def _ask(pool, module, path: str, query: dict) -> dict:
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL

    class _Req:
        def __init__(self):
            self.method = "GET"
            self.path = path
            self.match_info = {}
            self.headers = CIMultiDict({"Authorization": "Bearer t"})
            self.query = MultiDict(query)
            self.query_string = URL(path).with_query(query).query_string
            self.can_read_body = False
            self.rel_url = URL(path).with_query(query)
            self.url = URL("https://test.local" + path).with_query(query)
            self.cookies = {}
            self.scheme = "https"
            self.host = "test.local"

    with patch("services.mini_app_api._get_uid", return_value=OWNER):
        app = web.Application()
        module.setup_routes(app, pool)
        handler = None
        for route in app.router.routes():
            info = route.resource.get_info() if route.resource else {}
            if (info.get("path") or info.get("formatter")) == path and route.method == "GET":
                handler = route.handler
                break
        assert handler, f"ручка {path} не зарегистрирована"
        resp = _run(handler(_Req()))
    assert resp.status == 200, f"{path}: {resp.status} {resp.text[:200]}"
    return _json.loads(resp.text)


def test_the_fleet_picker_names_the_whole_fleet(pool):
    from services import mini_app_warmup

    data = _ask(pool, mini_app_warmup, "/api/miniapp/chatwarmup/accounts",
                {"limit": "2", "offset": "0"})
    assert len(data["accounts"]) == 2, "потолок из запроса не применился"
    assert int(data["total"]) == N, (
        "итог посчитан по странице, а не по флоту: подпись «свободны N из M» "
        f"снова отвечает на другой вопрос (получено {data.get('total')})")
    assert data["page"]["has_more"] is True, (
        "экран не узнает, что аккаунты остались, — кнопки догрузки не будет")


def test_the_fleet_picker_second_page_brings_the_rest(pool):
    from services import mini_app_warmup

    first = _ask(pool, mini_app_warmup, "/api/miniapp/chatwarmup/accounts",
                 {"limit": "2", "offset": "0"})
    second = _ask(pool, mini_app_warmup, "/api/miniapp/chatwarmup/accounts",
                  {"limit": "2", "offset": "2"})
    ids1 = [a["id"] for a in first["accounts"]]
    ids2 = [a["id"] for a in second["accounts"]]
    assert ids2 and not set(ids1) & set(ids2), (
        "вторая страница повторяет первую или пуста: догрузка не работает, "
        "а значит остаток флота по-прежнему недоступен")
    assert second["page"]["offset"] == 2


def test_the_bot_memory_list_has_a_place_for_its_total(pool):
    from services import mini_app_content

    data = _ask(pool, mini_app_content, "/api/miniapp/semantic_memory",
                {"limit": "2", "offset": "0"})
    assert isinstance(data, dict), (
        "ручка снова отдаёт голый массив: сказать «показано 2 из 5» негде")
    assert len(data["bots"]) == 2
    assert int(data["total"]) == N, f"итог не по владельцу: {data.get('total')}"
    assert data["page"]["has_more"] is True


def test_the_bot_memory_screen_reads_the_envelope():
    """Контракт меняется вместе с экраном, иначе список станет пустым."""
    from tests.miniapp_source import js_function

    body = js_function("openSemanticMemory")
    assert "listOf(" in body and "'bots'" in body, (
        "экран читает ответ по-старому (Array.isArray) — с конвертом он "
        "покажет пустую память у всех ботов")
    assert "openSemanticMemory(true)" in body, "догрузить остальных нечем"


def test_the_fleet_picker_screen_shows_the_whole_fleet_number():
    from tests.miniapp_source import js_function

    body = js_function("cwLoadAccounts")
    assert "moreBtn(" in body, "кнопки догрузки на экране нет"
    assert "среди показанных" in body, (
        "подпись снова считает долю свободных от куска и выдаёт её за долю "
        "от флота")


def test_the_niche_chips_say_how_many_niches_are_hidden():
    """Третий случай того же класса: чипы ниш в разведке рекламы.

    Ниша за тридцатым чипом на экране НЕ СУЩЕСТВОВАЛА, то есть отчёт по ней
    был недостижим — при том, что каналы этой ниши в разведке есть. Потолок
    остаётся (больше тридцати чипов — стена), но он назван и снимается.
    """
    from tests.miniapp_source import api_function, js_function

    handler = api_function("ad_intel_market")
    assert handler, "ручка рынка рекламы исчезла — измеритель смотрит в пустоту"
    # Ключ ИМЕННО в ответе, с двоеточием: посчитать итог и не положить его в
    # ответ — ровно тот случай, когда число живёт в коде и умирает в нём.
    # Проверка «слово niches_total встречается в ручке» на таком контроле
    # остаётся зелёной (проверено), то есть не проверяет ничего.
    assert '"niches_total":' in handler, (
        "ответ снова не говорит, сколько ниш за потолком: у чипов нет места "
        "для итога, и владелец не узнает, что фильтр неполон")
    assert "_list_limit(" in handler, "потолок снова жёстко вшит в запрос"

    body = js_function("adIntelMarketLoad")
    assert "niches_total" in body and "из " in body, (
        "экран не называет, сколько ниш показано из скольких")
    assert "adIntelMarketAllNiches()" in body, "снять потолок на экране нечем"


def test_the_shield_says_how_many_accounts_it_holds():
    """Четвёртый случай, и самый дорогой: список «сейчас щит держит».

    У каждой строки своя кнопка «Вернуть», поэтому аккаунт за потолком в
    пятьдесят строк не просто не виден — его нельзя вернуть в работу, и
    выглядит это как «щит больше никого не держит». Щит останавливает
    аккаунты пачками, так что пятьдесят — обычное дело, а не предел.
    """
    from tests.miniapp_source import api_function, js_function

    handler = api_function("shield_summary")
    assert handler, "ручка щита исчезла — измеритель смотрит в пустоту"
    assert '"held_total":' in handler, (
        "ответ не говорит, сколько аккаунтов щит держит на самом деле")
    assert "_list_limit(" in handler, "потолок снова жёстко вшит в запрос"

    body = js_function("openShield")
    assert "held_total" in body and "shieldShowAllHeld()" in body, (
        "экран не называет остаток и не умеет его показать — кнопка "
        "«Вернуть» для этих аккаунтов остаётся недостижимой")

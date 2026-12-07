"""Регрессия: единичные операции возвращают РЕАЛЬНЫЙ итог, а не «поставлено в очередь».

Раньше единичные действия (вступить в канал, изменить канал, назначить админов,
действие с аккаунтом, проверка аккаунта, Ad Intelligence) делали enqueue и
показывали только «⏳ Поставлено в очередь». Если фоновая операция тихо падала
(мёртвый аккаунт/прокси), пользователь видел «ничего не происходит».

Добавлен GET /api/miniapp/operation/{op_id} + JS-хелпер pollOpResult, который
опрашивает статус и показывает итог. Эти проверки фиксируют, что:
  1. эндпойнт существует, требует авторизацию и скоупится по owner_id (не утечка);
  2. эндпойнт зарегистрирован в роутере;
  3. каждый единичный enqueue-колбэк подключает pollOpResult.
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

from services import mini_app_api
from tests.miniapp_source import api_source, miniapp_source



def _is_operation_lookup(sql: str) -> bool:
    """Это чтение самой операции, а не её журнала.

    Сверять по точному тексту нельзя: запрос карточки живёт с псевдонимом
    таблицы и может его менять. Признак — таблица очереди плюс скоуп
    владельца на той же строке условия.
    """
    s = " ".join(str(sql).split())
    return ("FROM operation_queue" in s
            and "owner_id=$2" in s.replace("q.owner_id", "owner_id"))

def _api_src() -> str:
    return api_source()


def _index_html() -> str:
    # Весь фронт, а не index.html: экраны выносятся в screens/*.js. Имя
    # функции оставлено прежним, чтобы не трогать её вызовы ниже.
    return miniapp_source()


def test_operation_status_handler_owner_scoped():
    src = _api_src()
    m = re.search(r"async def operation_status\(.*?\n(.*?)async def ", src, re.DOTALL)
    assert m, "operation_status handler not found"
    body = m.group(1)
    # Требует авторизацию
    assert "if not uid" in body and "401" in body, (
        "operation_status должен возвращать 401 без uid"
    )
    # Скоупится по owner_id — иначе утечка чужих операций
    assert "WHERE id=$1 AND owner_id=$2" in body, (
        "operation_status должен фильтровать по owner_id (утечка чужих операций)"
    )
    # 404 на чужую/несуществующую операцию, а не тихий None
    assert "404" in body


def test_operation_status_route_registered():
    src = _api_src()
    assert 'app.router.add_get("/api/miniapp/operation/{op_id}", operation_status)' in src, (
        "GET /api/miniapp/operation/{op_id} должен быть зарегистрирован"
    )


def test_poll_op_result_helper_exists():
    html = _index_html()
    assert "async function pollOpResult(" in html, "JS-хелпер pollOpResult отсутствует"
    # хелпер должен опрашивать именно новый эндпойнт
    assert "/api/miniapp/operation/'+opId" in html or "/api/miniapp/operation/'+ opId" in html, (
        "pollOpResult должен опрашивать /api/miniapp/operation/<id>"
    )


def test_operation_status_returns_timestamps():
    """Детали операции показывают Создано/Завершено — SELECT обязан тянуть
    created_at и finished_at и отдавать их в ISO (иначе поля пустые в UI)."""
    src = _api_src()
    m = re.search(r"async def operation_status\(.*?\n(.*?)async def ", src, re.DOTALL)
    assert m, "operation_status handler not found"
    body = m.group(1)
    assert "created_at" in body and "finished_at" in body, (
        "operation_status должен возвращать created_at/finished_at для деталей операции"
    )
    # ISO-конвертация для фронта (new Date(...) не парсит datetime без isoformat)
    assert "_operation_iso(d)" in body and "stamp.isoformat()" in src, "timestamps должны конвертироваться в ISO"


def test_open_op_detail_fetches_by_id():
    """Регрессия «Операция #N не найдена»: openOpDetail должен брать операцию ПО
    ID (любой статус), а не сканировать только список running — иначе
    завершённые/упавшие операции показывали «не найдена»."""
    html = _index_html()
    m = re.search(
        r"async function openOpDetail\(.*?\n(.*?)\nasync function ", html, re.DOTALL
    )
    assert m, "openOpDetail не найдена"
    body = m.group(1)
    assert "/api/miniapp/operation/'+opId" in body, (
        "openOpDetail должна запрашивать операцию по id, а не список"
    )
    assert "status=running&limit=500" not in body, (
        "openOpDetail не должна сканировать только running (баг «не найдена»)"
    )


def test_build_drawer_dedupes_nav():
    """Регрессия «много дублей / несколько дашбордов» в меню: buildDrawer не
    выводит повторно верхние вкладки, дедупит ярлыки, не показывает
    выключенную Лабораторию и не плодит пустые категории.

    01.11.2026 каталог разложен по разделам-задачам (services/task_sections.py):
    секции «Быстрые действия» больше нет, верхняя вкладка главного экрана
    называется «Итоги», а «Рассылки» — «Сообщения»."""
    html = _index_html()
    m = re.search(
        r"function buildDrawer\(\)\s*\{(.*?)\n\}", html, re.DOTALL
    )
    assert m, "buildDrawer не найдена"
    body = m.group(1)
    # верхние вкладки засеяны в set, чтобы каталог их не повторял
    assert "const seen = new Set(" in body and "'итоги'" in body and "'рассылки'" in body, (
        "buildDrawer должна засеивать seen верхними вкладками"
    )
    assert "seen.has(key)" in body, "buildDrawer должна дедупить плитки по ярлыку"
    assert "sec.dataset.section === 'lab' && !labOn" in body, (
        "buildDrawer должна пропускать выключенную Лабораторию"
    )


def test_single_item_callers_wire_poll_op_result():
    html = _index_html()
    # Каждый единичный enqueue-колбэк обязан подключить pollOpResult, иначе тихий провал
    for fn in (
        "submitQuickChannel",   # вступление в канал
        "submitChanEdit",       # изменение канала
        # promoteChannel снят: назначение теперь синхронное — один выбранный
        # аккаунт/пользователь через /channel/{id}/promote_one (_promoteOne),
        # операции в очереди нет, итог приходит в самом ответе (r.label).
        "accAction",            # действие с аккаунтом
        "checkAccount",         # проверка аккаунта
        "submitAdIntelChannel", # ad intelligence
    ):
        m = re.search(
            r"function " + fn + r"\s*\(.*?\n(.*?)\n(?:async function|function) ",
            html,
            re.DOTALL,
        )
        assert m, f"{fn} не найдена в index.html"
        body = m.group(1)
        assert "pollOpResult(" in body, (
            f"{fn} должна вызывать pollOpResult для показа реального итога операции"
        )


def test_operation_status_distinguishes_unavailable_from_not_found(monkeypatch):
    import asyncio

    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_operations
    from datetime import UTC, datetime, timedelta

    class FixturePool:
        fail_lookup = False
        journal_absent = False
        lookups = []

        async def fetchrow(self, sql, *args):
            # Стенд сверялся с ТЕКСТОМ запроса без псевдонима таблицы, а
            # запрос карточки получил псевдоним (`FROM operation_queue q
            # WHERE q.id=$1`): ветка перестала совпадать, стенд отдавал ряд
            # журнала вместо ряда операции, и ручка падала на отсутствующем
            # поле. Сверяемся с таблицей и скоупом владельца, а не с пробелами.
            if not _is_operation_lookup(sql):
                if "breakdown.counts" in sql and self.journal_absent:
                    raise asyncpg.PostgresConnectionError("synthetic journal failure")
                return {"counts": None, "event_id": None} if "breakdown.counts" in sql else None
            # Карточка читает операцию и её журнал ОДНИМ запросом, а при сбое
            # джойна добирает операцию без журнала. Считаем один просмотр на
            # запрос — добор это та же попытка, а не вторая.
            joined = "breakdown.counts" in sql
            if joined:
                self.lookups.append(args)
            if self.fail_lookup:
                raise asyncpg.PostgresConnectionError("SYNTHETIC_PRIVATE_DB_DETAIL")
            if joined and self.journal_absent:
                raise asyncpg.PostgresConnectionError("synthetic journal failure")
            row = None
            if args == (88, 19):
                row = {"id": 88, "op_type": "fixture", "status": "pending"}
            elif args[0] in (90, 91, 92) and args[1] == 19:
                start = datetime(2026, 1, 1, tzinfo=UTC)
                status = "done" if args[0] == 92 else "cancelled"
                life = {90: "stopping", 91: "stopped", 92: "done"}[args[0]]
                row = {"id": args[0], "op_type": "fixture", "status": status,
                       "lifecycle": life, "started_at": start,
                       "finished_at": start + timedelta(seconds=30)}
            if row is not None and joined:
                row.update({"counts": None, "event_id": None})
            return row

        async def fetch(self, *args):
            return []

    def fixture_uid(request):
        return int(request.headers.get("X-Fixture-UID", 0))

    monkeypatch.setattr(mini_app_api, "_get_uid", fixture_uid)
    pool = FixturePool()

    async def scenario():
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def get(op_id, uid=None):
                headers = {} if uid is None else {"X-Fixture-UID": str(uid)}
                async with client.get(f"/api/miniapp/operation/{op_id}", headers=headers) as res:
                    return res.status, await res.json()

            assert (await get(88))[0] == 401 and pool.lookups == []
            foreign = await get(88, 20)
            missing = await get(89, 19)
            assert foreign == missing and missing[0] == 404

            pool.fail_lookup = True
            status, body = await get(88, 19)
            assert status == 503, (status, body)
            assert "SYNTHETIC_PRIVATE_DB_DETAIL" not in str(body)

            pool.fail_lookup = False
            status, body = await get(88, 19)
            assert status == 200 and body["operation_id"] == "88"
            assert body["status"] == "pending"
            assert pool.lookups == [(88, 20), (89, 19), (88, 19), (88, 19)]
            assert "journal_unavailable" not in body and body["targets"]["seen"] == 0
            pool.journal_absent = True
            status, no_journal = await get(88, 19)
            assert status == 200 and no_journal["status"] == "pending"
            assert no_journal["journal_unavailable"] and no_journal["targets"] is None
            assert "synthetic journal failure" not in str(no_journal)
            pool.journal_absent = False
            for op_id, life in ((90, "stopping"), (91, "stopped")):
                status, body = await get(op_id, 19)
                assert status == 200 and body["lifecycle"] == life
                assert body["finished_at"] == "2026-01-01T00:00:30+00:00"
                assert "duration_s" not in body, (op_id, body)
            status, body = await get(92, 19)
            assert status == 200 and body["duration_s"] == 30

    asyncio.run(scenario())


def test_latest_diagnostic_masks_credentials_before_clipping(monkeypatch):
    import asyncio

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_operations

    owner = 42
    op_id = 101
    ordinary = "Ожидание закончилось; проверка продолжена."
    private_value = "synthetic-password-should-not-leave-diagnostic"
    prefix = "x" * 178
    diagnostic = prefix + " socks5://fixture:" + private_value + "@example.invalid"

    class FixturePool:
        message = ordinary

        async def fetchrow(self, sql, *args):
            if args != (op_id, owner):
                return None
            journal = {
                "counts": None,
                "event_target": "#demo",
                "event_status": "error",
                "message": self.message,
                "age_s": 4,
                "event_id": 12,
            }
            if _is_operation_lookup(sql):
                row = {
                    "id": op_id,
                    "op_type": "fixture",
                    "status": "failed",
                    "lifecycle": "failed",
                    "summary": "Проверка не завершилась",
                }
                # Карточка читает операцию и её последнее событие ОДНИМ
                # запросом (журнал подмешан джойном). Стенд, отдававший
                # событие отдельной веткой, оставлял карточку без события.
                if "latest.id AS event_id" in sql:
                    row.update(journal)
                return row
            if "latest.id AS event_id" in sql:
                return dict(journal, target="#demo", status="error")
            return None

        async def fetch(self, *args):
            return []

    monkeypatch.setattr(mini_app_api, "_get_uid",
                        lambda request: int(request.headers.get("X-Fixture-UID", 0)))
    pool = FixturePool()

    async def scenario():
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def get(uid):
                return await client.get(f"/api/miniapp/operation/{op_id}",
                                        headers={"X-Fixture-UID": str(uid)})

            response = await get(owner)
            assert response.status == 200
            body = await response.json()
            expected = {"target": "#demo", "message": ordinary, "status": "error", "age_s": 4}
            assert body["last_event"] == expected

            pool.message = diagnostic
            response = await get(owner)
            assert response.status == 200
            body = await response.json()
            expected["message"] = (prefix + " socks5://fixture:***@example.invalid")[:200]
            assert body["last_event"] == expected
            assert private_value[:9] not in await response.text()
            assert pool.message == diagnostic
            assert (body["status"], body["summary"]) == ("failed", "Проверка не завершилась")

            pool.message = "socks5://fixture:" + private_value * 300 + "@example.invalid"
            response = await get(owner)
            assert response.status == 200
            assert "слишком длинная" in (await response.json())["last_event"]["message"]
            assert private_value[:9] not in await response.text()
            assert (await get(owner + 1)).status == 404

    asyncio.run(scenario())

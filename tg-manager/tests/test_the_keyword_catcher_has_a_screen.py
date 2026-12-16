"""Лидогенерацию по ключевым словам можно было включить только из бота.

РАЗРЫВ. `services/keyword_watcher` — готовый модуль лидогенерации: аккаунт,
который УЖЕ состоит в чужом чате, периодически читает новые сообщения и ловит
те, где встречается ключевое слово владельца («ищу подрядчика», «нужен бот»).
Совпадения пишутся в `keyword_hits` и пересылаются в Telegram. Движок с
фоновым циклом, курсором `last_msg_id`, карантином аккаунта и идемпотентностью
был написан и запускается из `main.py` — а дверь к нему была ОДНА, в
Telegram-боте (`bot/handlers/keyword_interceptor.py`). Владелец, который живёт
в мини-аппе, о функции не знал вовсе: ни плитки, ни экрана, ни ручки.

ЧТО СТАЛО. Экран «🎯 Перехват ключей» в разделе «Аудитория»: список
перехватов с паузой и удалением, окно создания (чат, аккаунт-читатель, слова),
список пойманных лидов со страницами и кнопкой «Написать».

ЛОВУШКИ, ЗАКРЫТЫЕ ЗДЕСЬ.

1. Аккаунт берётся из ТЕЛА запроса, то есть его id перебирают. Watcher с
   чужим аккаунтом заставил бы читать чат чужой сессией — поэтому
   принадлежность проверяет сам запрос (`id=$1 AND owner_id=$2`), а не
   обработчик, и там же требуется живая сессия: без неё читать нечем.

2. `keywords` — jsonb, а asyncpg отдаёт jsonb СТРОКОЙ. Перебор строки на
   экране дал бы по одному символу в строку списка (тот же класс, что считал
   символы телефона общим признаком дублей). Разбор идёт через `_kwParse`.

3. Лиды листаются, и порядок добит `id DESC`: у лидов одного опроса
   `caught_at` совпадает, и на одном поле страницы перемешивались бы.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, api_source, miniapp_source  # noqa: E402

HTML = miniapp_source()
MOD = (ROOT / "services" / "mini_app_keywords.py").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "keyword_watcher.py").read_text(encoding="utf-8")


def test_the_module_has_its_doors():
    routes = api_routes()
    for path in ("/api/miniapp/keyword_watchers",
                 "/api/miniapp/keyword_hits",
                 "/api/miniapp/keyword_watcher",
                 "/api/miniapp/keyword_watcher/{watcher_id}/status",
                 "/api/miniapp/keyword_watcher/{watcher_id}"):
        assert path in routes, f"нет двери {path}"


def test_the_routes_are_registered_in_the_app():
    """Источник слоя берём у `miniapp_source`, а не по пути монолита: иначе
    проверка ослепнет при первом же выносе ручек из `mini_app_api.py`
    (храповик tests/test_tests_do_not_pin_the_monolith.py)."""
    assert "mini_app_keywords.setup_routes(app, pool)" in api_source(), (
        "модуль не подключён — маршрутов в приложении нет")


def test_a_foreign_account_cannot_be_used_for_reading():
    i = MOD.index("async def watcher_create(")
    body = MOD[i:MOD.index("async def watcher_status(", i)]
    assert "FROM tg_accounts WHERE id=$1 AND owner_id=$2" in body, (
        "принадлежность аккаунта не проверяется ЗАПРОСОМ — по чужому id "
        "перехват читал бы чат чужой сессией")
    assert "session_str IS NOT NULL" in body, (
        "аккаунт без сессии принят — читать перехвату нечем")


def test_every_write_is_scoped_to_the_owner():
    """Движок скоупит сам; обработчик обязан передавать владельца."""
    for name in ("set_status", "delete_watcher"):
        i = ENGINE.index(f"async def {name}(")
        body = ENGINE[i:i + 600]
        assert "owner_id" in body, f"{name} пишет без владельца"
    assert "_kw.set_status(pool, uid, wid, status)" in MOD
    assert "_kw.delete_watcher(pool, uid, wid)" in MOD


def test_the_hits_are_paged_with_a_tiebreaker():
    i = ENGINE.index("async def list_hits(")
    body = ENGINE[i:ENGINE.index("async def count_hits(", i)]
    assert "LIMIT $2 OFFSET $3" in body, "лиды не листаются"
    assert "ORDER BY caught_at DESC, id DESC" in body, (
        "у лидов одного опроса caught_at совпадает — страницы перемешаются")
    assert "async def count_hits(" in ENGINE, (
        "итога нет — экран назвал бы итогом свою страницу")


def test_the_status_labels_come_from_the_server():
    assert "_STATUS_RU" in MOD and '"status_label"' in MOD
    i = HTML.index("function _kwRender(")
    body = HTML[i:HTML.index("function _kwParse(", i)]
    assert "r.status_label" in body
    for raw in ("'active'", "'paused'"):
        assert f"{raw}:" not in body, "экран сам переводит статус — разойдётся с ботом"


def test_the_screen_parses_jsonb_keywords():
    i = HTML.index("function _kwParse(")
    body = HTML[i:HTML.index("async function loadKwHits(", i)]
    assert "JSON.parse" in body and "Array.isArray" in body, (
        "ключи из jsonb перебираются как строка — в списке будут отдельные "
        "символы")


def test_the_screen_is_reachable_and_lists_both_pages():
    assert 'id="s-kwwatch"' in HTML, "экрана нет"
    assert 'onclick="openKeywordWatch()"' in HTML, "плитки нет — экран недостижим"
    assert "Перехват ключей" in (
        ROOT / "services" / "task_sections.py").read_text(encoding="utf-8"), (
        "плитки нет в карте разделов — в боте этого раздела не будет")
    assert "moreBtn(KW_ROWS.length, KW_TOTAL" in HTML, "перехваты не листаются"
    assert "moreBtn(KW_HITS.length, KW_HITS_TOTAL" in HTML, "лиды не листаются"


def test_deleting_asks_first_and_says_what_survives():
    i = HTML.index("async function kwDelete(")
    body = HTML[i:i + 900]
    assert "askConfirm(" in body, "удаление без подтверждения"
    assert "останутся" in body, (
        "владелец не знает, пропадут ли пойманные лиды")
    # `askConfirm` принимает ОДНО сообщение: второй аргумент молча пропадёт.
    j = body.index("askConfirm(")
    assert "+ 'Уже пойманные" in body[j:j + 200] or "\\n" in body[j:j + 200], (
        "пояснение передано вторым аргументом — владелец его не увидит")


# ── Живая база ─────────────────────────────────────────────────────────────

import asyncio  # noqa: E402

import pytest  # noqa: E402

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


@live
def test_postgres_runs_the_watcher_and_hit_queries():
    """Текст запроса Postgres может отбить целиком — jsonb, порядок, скоуп."""
    import asyncpg

    uid, other = 991814, 991815

    async def run():
        import json as _json
        conn = await asyncpg.connect(DSN)
        try:
            wid = await conn.fetchval(
                "INSERT INTO keyword_watchers(owner_id, account_id, chat_ref,"
                " chat_title, keywords) VALUES($1,$2,$3,$4,$5::jsonb) RETURNING id",
                uid, 1, "@target_chat", "Целевой чат",
                _json.dumps(["ищу подрядчика", "нужен бот"]))
            await conn.fetchval(
                "INSERT INTO keyword_watchers(owner_id, account_id, chat_ref,"
                " keywords) VALUES($1,$2,$3,$4::jsonb) RETURNING id",
                other, 2, "@foreign", _json.dumps(["чужое"]))
            # Два лида одним опросом: caught_at у них совпадает.
            # asyncpg биндит TIMESTAMPTZ без каста: строка роняет ВЕСЬ запрос
            # (DataError), а не одно поле.
            from datetime import datetime as _dt, timezone as _tz
            same = _dt(2026, 11, 30, 10, tzinfo=_tz.utc)
            for mid in (10, 11, 12):
                await conn.execute(
                    "INSERT INTO keyword_hits(watcher_id, owner_id, chat_ref,"
                    " message_id, matched_keyword, text, caught_at)"
                    " VALUES($1,$2,$3,$4,$5,$6,$7)",
                    wid, uid, "@target_chat", mid, "нужен бот", "текст", same)
            page = await conn.fetch(
                "SELECT * FROM keyword_hits WHERE owner_id=$1 "
                "ORDER BY caught_at DESC, id DESC LIMIT $2 OFFSET $3", uid, 2, 0)
            page2 = await conn.fetch(
                "SELECT * FROM keyword_hits WHERE owner_id=$1 "
                "ORDER BY caught_at DESC, id DESC LIMIT $2 OFFSET $3", uid, 2, 2)
            total = await conn.fetchval(
                "SELECT COUNT(*) FROM keyword_hits WHERE owner_id=$1", uid)
            mine = await conn.fetch(
                """SELECT w.id, w.keywords, w.status,
                          COALESCE(NULLIF(a.first_name,''), a.phone, '') AS account_name
                     FROM keyword_watchers w
                     LEFT JOIN tg_accounts a
                            ON a.id = w.account_id AND a.owner_id = w.owner_id
                    WHERE w.owner_id=$1
                    ORDER BY w.created_at DESC, w.id DESC
                    LIMIT $2 OFFSET $3""", uid, 50, 0)
            # Чужой watcher по id: так выглядит перебор.
            foreign = await conn.execute(
                "UPDATE keyword_watchers SET status='paused' WHERE id=$1 AND owner_id=$2",
                wid, other)
            ids = [r["id"] for r in page] + [r["id"] for r in page2]
            return ids, total, [dict(r) for r in mine], foreign
        finally:
            await conn.execute(
                "DELETE FROM keyword_hits WHERE owner_id=ANY($1::bigint[])", [uid, other])
            await conn.execute(
                "DELETE FROM keyword_watchers WHERE owner_id=ANY($1::bigint[])", [uid, other])
            await conn.close()

    ids, total, mine, foreign = asyncio.run(run())
    assert total == 3, f"итог считает чужие лиды: {total}"
    assert len(ids) == 3 and len(set(ids)) == 3, (
        f"страницы повторили или потеряли лид при равном caught_at: {ids}")
    assert len(mine) == 1, "запрос перехватов вернул чужую строку"
    # Подтверждение той самой ловушки: jsonb приходит СТРОКОЙ, не списком.
    assert isinstance(mine[0]["keywords"], str), (
        "jsonb вдруг пришёл разобранным — проверка на экране лишняя, "
        "но её удаление надо делать осознанно, а не по этому тесту")
    assert foreign.endswith("0"), "чужой перехват удалось поставить на паузу"

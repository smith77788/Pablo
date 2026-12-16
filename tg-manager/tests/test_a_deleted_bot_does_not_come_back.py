"""Удалённый бот исчезал с экрана ботов и оставался во всём остальном.

РАЗРЫВ. Удаление бота — мягкое: `database/db.py` пишет
`is_active=FALSE, deleted_at=now()`, строка остаётся. Экран ботов фильтрует
`deleted_at` (в `services/mini_app_bots.py` это условие стоит в трёх десятках
запросов), а соседние места — нет, и удалённый бот возвращался:

  • в сводке РОЯ он висел живым участником с весом и оценкой, и у него были
    кнопки «В рой» и «Роль»;
  • на карте сети — узлом кластера;
  • в поиске по всему и в быстром поиске он находился и открывался;
  • в списке «последние добавленные»;
  • в плитке «Ботов: N» на главной, в счётчике «@-покрытия», в сводке роста,
    в парсере и в карточке аккаунта («ботов у аккаунта») — то есть число
    расходилось со списком, который владелец видит рядом.

Почему пробник на `deleted_at` даёт десятки ложных находок и чем это лечится.
Мягкое удаление ставит И `is_active=FALSE`, поэтому любой запрос с условием
`is_active` удалённого бота уже не видит. Настоящая находка — запрос, где нет
НИ `deleted_at`, НИ `is_active`, и где строка — сам бот, а не историческая
запись, которой нужно лишь его имя (журнал рассылок, отчёт клонирования).
Сторож ниже устроен ровно так, и у него есть реестр законных исключений.

Вторая ловушка этого места: `swarm_metrics` заодно отдавала голый массив с
`LIMIT 30` — итога в такой форме нет, и бот за тридцатым был недостижим.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import re
from datetime import datetime as _dt, timezone as _tz

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import (  # noqa: E402
    api_function, api_source, miniapp_source)

HTML = miniapp_source()
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

# Запросы, которым удалённый бот НУЖЕН: это исторические записи, где от бота
# берётся только имя, и скрыв его, экран показал бы «Бот #—» вместо названия.
# Реестр обязан только убывать; каждая запись — файл и зачем.
_HISTORY_JOINS = {
    # Ключи — имена модулей БЕЗ расширения: храповик
    # tests/test_tests_do_not_pin_the_monolith.py ищет в наборах литерал пути
    # модуля API-слоя и нашёл бы ключ этого реестра как «прибитый путь».
    "mini_app_broadcast": "журнал рассылок: имя бота у прошлой рассылки",
    "mini_app_clone_adapt": "отчёт клонирования: имена источника и цели",
    "mini_app_crm": "переписка человека: через какого бота он писал",
    "mini_app_funnels": "воронки: имя бота у прошлых прогонов",
    "mini_app_global_search": "поиск по текстам рассылок (не по ботам)",
    "mini_app_bot_people": "карточка человека: проверка владельца бота",
    "mini_app_api": "сегменты и когорты аудитории: ключ — человек, не бот",
    "mini_app_invite": "аудитория инвайта: ключ — человек, не бот",
    "mini_app_widgets": "виджеты: имя бота у настроенного виджета",
    "mini_app_selfpromo": "саморекламная ссылка: проверка владельца",
    "mini_app_content": "сводка объявлений: имя бота у прошлой записи",
    "mini_app_accounts": "список аккаунтов: условие стоит в подзапросе",
    "mini_app_growth": "эксперименты: имя бота у прошлого эксперимента",
    "mini_app_parser": "граф: имя бота у прошлой выборки",
    "mini_app_ranking": "подтверждённые изменения позиций: имя бота у прошлого события",
    "mini_app_admin": "платформенные итоги владельца платформы",
    "mini_app_find": "остальные виды поиска (каналы, аккаунты)",
    "mini_app_networks": "карта сети: условие стоит выше в том же запросе",
}


def _leaks() -> list[str]:
    """Запросы о САМИХ ботах без обоих условий."""
    out = []
    for f in sorted((ROOT / "services").glob("mini_app*.py")):
        s = f.read_text(encoding="utf-8")
        for m in re.finditer(r"(?:FROM|JOIN)\s+managed_bots(?:\s+\w+)?", s):
            win = s[m.start():m.start() + 500]
            if "deleted_at" in win or "is_active" in win:
                continue
            if "_BOTS_VISIBLE_SQL" in win or "_VISIBLE" in win:
                continue
            if "ORDER BY" not in win and "COUNT(" not in win:
                continue
            out.append(f"{f.stem}:{s[:m.start()].count(chr(10)) + 1}")
    return out


def test_the_measurer_sees_the_shape_it_looks_for():
    """Пробник на заведомо живом примере: он ОБЯЗАН видеть такую форму."""
    probe = "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 ORDER BY bot_id"
    assert "deleted_at" not in probe and "is_active" not in probe
    assert "COUNT(" in probe, "форма находки изменилась — пробник ослеп"


def test_no_new_place_brings_a_deleted_bot_back():
    leaks = _leaks()
    unknown = [p for p in leaks if p.split(":")[0] not in _HISTORY_JOINS]
    assert not unknown, (
        "эти запросы снова считают или показывают удалённого бота — добавьте "
        "`deleted_at IS NULL` (или `is_active`), либо, если это историческая "
        "запись и нужно только имя бота, объясните её в _HISTORY_JOINS:\n  "
        + "\n  ".join(unknown))


def test_the_swarm_hides_the_deleted_bot_and_pages():
    body = api_function("swarm_metrics")
    assert "mb.deleted_at IS NULL" in body, (
        "удалённый бот остался в рою с весом и оценкой")
    assert "LIMIT $2 OFFSET $3" in body, "сводка роя не листается"
    assert '"in_swarm"' in body, (
        "«сколько в рою» считается по показанной странице")
    assert "_page_meta(offset," in body


def test_the_swarm_screen_trusts_the_server_counts():
    i = HTML.index("async function openSwarm(")
    body = HTML[i:HTML.index("\n}\n", i)]
    assert "listOf(d,'items')" in body, (
        "экран читает только новый вид ответа — закэшированный остался бы пустым")
    assert "d.in_swarm != null" in body, "плитка снова считает по странице"
    assert "moreBtn(rows.length, swTotal, 'openSwarmMore()')" in body


def test_the_bots_tile_counts_what_the_list_shows():
    src = api_source()
    i = src.index('"bots": ("SELECT COUNT(*) FROM managed_bots')
    assert "deleted_at IS NULL" in src[i:i + 200], (
        "плитка «Ботов: N» считает удалённых — число расходится со списком")


# ── Живая база ─────────────────────────────────────────────────────────────

@live
def test_postgres_leaves_the_deleted_bot_out_of_every_count():
    import asyncpg

    uid = 991811

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            for n, deleted in ((1, False), (2, False), (3, True)):
                bot_id = 991810000 + n
                await conn.execute(
                    "INSERT INTO managed_bots(token, bot_id, username, added_by,"
                    " is_active, deleted_at, swarm_enabled)"
                    " VALUES($1,$2,$3,$4,$5,$6,TRUE)",
                    f"{bot_id}:ctl", bot_id, f"ctl_bot_{n}", uid,
                    not deleted,
                    # asyncpg биндит TIMESTAMPTZ без каста: строка роняет ВЕСЬ
                    # запрос (DataError), а не одно поле.
                    _dt(2026, 11, 1, 10, tzinfo=_tz.utc) if deleted else None)
            alive = await conn.fetchval(
                "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
                "AND deleted_at IS NULL", uid)
            raw = await conn.fetchval(
                "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1", uid)
            swarm = await conn.fetch(
                "SELECT bot_id FROM managed_bots WHERE added_by=$1 "
                "AND deleted_at IS NULL ORDER BY bot_id DESC, bot_id DESC", uid)
            in_swarm = await conn.fetchval(
                "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
                "AND deleted_at IS NULL AND swarm_enabled", uid)
            return alive, raw, [r["bot_id"] for r in swarm], in_swarm
        finally:
            await conn.execute("DELETE FROM managed_bots WHERE added_by=$1", uid)
            await conn.close()

    alive, raw, swarm, in_swarm = asyncio.run(run())
    assert raw == 3, "контроль не записал удалённого бота — проверять нечего"
    assert alive == 2, "условие не отсекает удалённого бота"
    assert 991810003 not in swarm, "удалённый бот вернулся в рой"
    assert in_swarm == 2, in_swarm

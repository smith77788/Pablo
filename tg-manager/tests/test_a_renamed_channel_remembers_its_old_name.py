"""Прежнее название канала знала только таблица, которую никто не читал.

РАЗРЫВ. Исполнитель переименования (`op_worker._exec_bulk_chan_exec`, op
`chan_title`) с самого начала писал строку в `channel_identity_history` и тем
же запросом переписывал `managed_channels.title`. Прежнее название после этого
не хранилось больше НИГДЕ — ни в карточке канала, ни в журнале операции (там
стоит новое значение). Читать историю было нечем: ни ручки, ни экрана, ни
строки в боте. То есть владелец, переименовавший сеть каналов одной массовой
операцией, узнать прежние названия не мог никак, а именно это и нужно, когда
операция прошла не на тех каналах.

И второй след того же: в таблице есть колонка `reverted_at`. Возврат названия
задумывался и не был сделан — колонка была пустой у всех строк всегда.

ЧТО СТАЛО. `GET /api/miniapp/channel/{ch_id}/identity_history` со страницами и
итогом; раздел «Как менялось название» в карточке канала; кнопка «↩ Вернуть» у
каждой записи, которую ещё не отменяли.

ГЛАВНАЯ ЛОВУШКА ЭТОГО МЕСТА — КОГДА СТАВИТЬ ОТМЕТКУ. Возврат идёт операцией:
ей нужен свободный аккаунт с правами на канал, она ждёт в очереди и может не
состояться вовсе. Поставь `reverted_at` в обработчике — и история утверждала бы
отмену, которой не было, причём именно в том месте, куда владелец пришёл
выяснять правду. Поэтому отметку ставит ИСПОЛНИТЕЛЬ после успешного
переименования, своей строке и только если она ещё не отменена. Это не дедуп
необратимого действия (там правило обратное — метить ДО), а подпись о факте:
подписывать можно только то, что уже случилось.

Второй способ переименовать канал НЕ заводится: возврат собирает те же params
`bulk_chan_exec`, что обычная правка, со своим `revert_of`. У первого пути есть
аренда аккаунта, флуд-пауза и журнал; второй повторил бы их хуже.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, api_source, miniapp_source  # noqa: E402

HTML = miniapp_source()
WORKER = (ROOT / "services" / "op_worker.py").read_text(encoding="utf-8")
CHANNELS = (ROOT / "services" / "mini_app_channels.py").read_text(encoding="utf-8")


def test_the_history_has_a_door():
    routes = api_routes()
    assert "/api/miniapp/channel/{ch_id}/identity_history" in routes, (
        "историю названий снова нельзя прочитать")
    assert "/api/miniapp/channel/{ch_id}/identity_revert" in routes


def test_the_history_is_scoped_to_the_owner_and_pages():
    i = CHANNELS.index("async def channel_identity_history(")
    body = CHANNELS[i:CHANNELS.index("async def channel_identity_revert(", i)]
    assert "owner_id=$1 AND channel_id=$2" in body, (
        "id канала берётся из адреса — владелец обязан стоять в запросе")
    assert "LIMIT $3 OFFSET $4" in body and "_page_meta(offset," in body


def test_the_revert_goes_through_the_one_rename_path():
    i = CHANNELS.index("async def channel_identity_revert(")
    body = CHANNELS[i:CHANNELS.index("async def channel_promote(", i)]
    assert '"bulk_chan_exec"' in body, "возврат пошёл своим путём"
    assert '"op": "chan_title"' in body
    assert '"revert_of": hist_id' in body
    # Строка истории — чужая по id: её владельца проверяет запрос.
    assert "WHERE id=$1 AND owner_id=$2 AND channel_id=$3" in body, (
        "по чужому history_id можно было бы переименовать свой канал "
        "названием из чужой истории")


def test_the_handler_does_not_claim_the_revert_happened():
    """Отметку ставит исполнитель, а не обработчик."""
    i = CHANNELS.index("async def channel_identity_revert(")
    body = CHANNELS[i:CHANNELS.index("async def channel_promote(", i)]
    assert "reverted_at" not in body, (
        "обработчик отметил отмену до переименования — операция может "
        "не состояться, и история соврала бы")


def test_the_executor_marks_it_only_after_a_successful_rename():
    i = WORKER.index("INSERT INTO channel_identity_history")
    tail = WORKER[i:i + 1600]
    assert "UPDATE channel_identity_history SET reverted_at=now()" in tail, (
        "исполнитель не ставит отметку — колонка снова пустая у всех")
    assert "reverted_at IS NULL" in tail, "повторная отмена перезапишет дату"
    assert "AND owner_id=$2 AND channel_id=$3" in tail, (
        "отметка ставится без скоупа владельца")
    assert '"revert" if params.get("revert_of") else "manual"' in tail, (
        "возврат неотличим от обычной правки — в истории две одинаковые строки")


def test_the_card_shows_the_section_and_the_button():
    assert '<div id="chdNames"></div>' in HTML, "раздела нет в карточке"
    # Имя переменной с id канала в карточке менялось (`chId` -> `expected`),
    # и проверка литерала краснела от переименования, а не от пропавшей двери.
    # Нужно другое: раздел наполняется ИЗ ОТКРЫТИЯ карточки и с тремя
    # доводами — id, сверка актуальности и признак видимости.
    import re as _re
    assert _re.search(r"bindChNames\([^)]+,[^)]+,[^)]+\)", HTML), (
        "раздел никто не наполняет")
    i = HTML.index("function _chNamesRender(")
    body = HTML[i:HTML.index("async function revertChName(", i)]
    assert "revertChName(" in body, "кнопки возврата нет"
    assert "r.reverted_at" in body, (
        "кнопка предлагается и у отменённой записи — возврат возврата")
    assert "state.offset < state.total" in body and "loadChNames(state)" in body, "история не листается"


def test_the_revert_asks_before_renaming():
    i = HTML.index("async function revertChName(")
    body = HTML[i:HTML.index("function buildChDetail(", i)]
    assert "askConfirm(" in body, "возврат шёл без подтверждения"
    assert "identity_revert" in body and "history_id" in body


def test_the_screen_reads_both_shapes_of_the_answer():
    """Мини-апп в Telegram кэшируется долго: ответ читается через listOf."""
    i = HTML.index("async function loadChNames(")
    body = HTML[i:HTML.index("function _chNamesRender(", i)]
    assert "listOf(d, 'items')" in body and "totalOf(d," in body


# ── Живая база ─────────────────────────────────────────────────────────────
# Текст запроса Postgres может отбить целиком (тип, каст, имя колонки), и
# разбор текста выше этого не видит в принципе.

import asyncio  # noqa: E402

import pytest  # noqa: E402

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


@live
def test_postgres_runs_the_history_and_the_revert_lookup():
    import asyncpg

    uid, other, ch = 991812, 991813, 7718120001

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            for owner, old, new, src in (
                    (uid, "Старое имя", "Новое имя", "manual"),
                    (uid, "Новое имя", "Третье имя", "manual"),
                    (other, "Чужое старое", "Чужое новое", "manual")):
                await conn.execute(
                    "INSERT INTO channel_identity_history(owner_id,channel_id,"
                    "old_title,new_title,source) VALUES($1,$2,$3,$4,$5)",
                    owner, ch, old, new, src)
            page = await conn.fetch(
                """SELECT id, old_title, new_title, source, operation_id,
                          reverted_at, created_at
                     FROM channel_identity_history
                    WHERE owner_id=$1 AND channel_id=$2
                    ORDER BY created_at DESC, id DESC
                    LIMIT $3 OFFSET $4""", uid, ch, 20, 0)
            total = await conn.fetchval(
                "SELECT COUNT(*) FROM channel_identity_history"
                " WHERE owner_id=$1 AND channel_id=$2", uid, ch)
            # Чужая строка по id: именно так выглядит перебор history_id.
            foreign = await conn.fetchrow(
                "SELECT id, old_title FROM channel_identity_history"
                " WHERE id=$1 AND owner_id=$2 AND channel_id=$3",
                page[0]["id"] + 0, other, ch)
            mine = page[0]["id"]
            marked = await conn.execute(
                "UPDATE channel_identity_history SET reverted_at=now()"
                " WHERE id=$1 AND owner_id=$2 AND channel_id=$3"
                " AND reverted_at IS NULL", mine, uid, ch)
            again = await conn.execute(
                "UPDATE channel_identity_history SET reverted_at=now()"
                " WHERE id=$1 AND owner_id=$2 AND channel_id=$3"
                " AND reverted_at IS NULL", mine, uid, ch)
            return len(page), total, foreign, marked, again
        finally:
            await conn.execute(
                "DELETE FROM channel_identity_history WHERE owner_id=ANY($1::bigint[])",
                [uid, other])
            await conn.close()

    shown, total, foreign, marked, again = asyncio.run(run())
    assert shown == 2, "запрос истории не вернул строк владельца"
    assert total == 2, f"итог считает чужие строки: {total}"
    assert foreign is None, "чужую строку истории выдаёт запрос по id"
    assert marked.endswith("1"), f"отметка отмены не ставится: {marked}"
    assert again.endswith("0"), (
        f"повторная отмена перезаписала дату: {again}")

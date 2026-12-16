"""Репозиторий каналов владельца (`managed_channels`, `removed_channels`).

Вынесено из `database/db.py` без изменения поведения: тела функций те же,
`db.py` реэкспортирует каждое имя, поэтому `db.upsert_managed_channels(...)`
и `from database.db import ManagedChannelLimitError` работают как раньше.

Функции `db.py` берутся в момент вызова через `_db()` (`db.py` импортирует
этот файл при загрузке — прямой импорт на уровне модуля замкнул бы круг);
подмена `db.<имя>` в тестах при этом продолжает действовать.
"""
from __future__ import annotations

import logging
from contextlib import nullcontext

import asyncpg


# Имя логгера прежнее: фильтры и разбор журнала завязаны на "database.db".
log = logging.getLogger("database.db")


def _db():
    """Модуль `database.db` в момент вызова.

    Через него же идут вызовы соседей, которые тесты подменяют как
    `db.<имя>` (замок каталога, журнал действий): прямой вызов по имени этого
    модуля обошёл бы подмену, и проверка гонки молча проверяла бы не то.
    """
    from database import db

    return db


# Один INSERT на обе двери записи каналов: и точечное добавление, и полный
# ре-импорт. members_count не даём обнулять: частичная страница диалогов или
# временный сбой Telegram не обязаны откатывать известное число участников
# назад (из-за этого в мини-аппе у ВСЕХ каналов показывался 0).
_MANAGED_CHANNEL_UPSERT_SQL = """
    INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username,
                                 access_hash, type, is_admin, is_creator, members_count)
    VALUES($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
    ON CONFLICT (owner_id, channel_id) DO UPDATE
    SET title=EXCLUDED.title, username=EXCLUDED.username,
        acc_id=EXCLUDED.acc_id, access_hash=EXCLUDED.access_hash,
        type=EXCLUDED.type,
        is_admin=COALESCE(EXCLUDED.is_admin, managed_channels.is_admin),
        is_creator=COALESCE(EXCLUDED.is_creator, managed_channels.is_creator),
        members_count=CASE WHEN EXCLUDED.members_count > 0
                            THEN EXCLUDED.members_count
                            ELSE managed_channels.members_count END
"""


def _managed_channel_rows(owner_id: int, acc_id: int, channels: list[dict]) -> list[tuple]:
    """Строки под _MANAGED_CHANNEL_UPSERT_SQL."""
    return [
        (
            owner_id,
            acc_id,
            ch["id"],
            ch.get("title", ""),
            ch.get("username", ""),
            ch.get("access_hash", 0),
            ch.get("type", "channel"),
            ch.get("is_admin"),
            ch.get("is_creator"),
            int(ch.get("members") or 0),
        )
        for ch in channels
    ]


async def lock_managed_channel_catalog(conn, owner_id: int) -> None:
    """Сериализует запись каталога и отметок отключения одного владельца."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"managed_channels:{owner_id}",
    )


async def _lock_managed_channel_quota(conn, owner_id: int) -> None:
    # Общая квота включает непосредственно связанных владельцев. Один порядок
    # захвата нужен и для платных владельцев, которых учитывает связанный тариф.
    linked = await _db().get_linked_owner_ids(conn, owner_id)
    for catalog_owner in sorted({owner_id, *linked}):
        await _db().lock_managed_channel_catalog(conn, catalog_owner)


class ManagedChannelLimitError(ValueError):
    """В каталоге достигнут тарифный лимит каналов."""

    def __init__(self, limit: int, current_count: int):
        super().__init__(limit)
        self.limit = limit
        self.current_count = current_count


async def _managed_channel_slots(conn, owner_id: int) -> int:
    from bot.utils.subscription import get_channel_limit, get_effective_channel_count

    limit = await get_channel_limit(conn, owner_id)
    current_count = await get_effective_channel_count(conn, owner_id)
    if current_count >= limit:
        raise ManagedChannelLimitError(limit, current_count)
    return limit - current_count


async def upsert_managed_channels(
    pool: asyncpg.Pool, owner_id: int, acc_id: int, channels: list[dict],
    *, complete: bool,
) -> int:
    """Сверяет список каналов аккаунта с базой. Возвращает кол-во переданных строк.

    `complete` — обязательный и осознанный ответ на вопрос «переданный список
    точно исчерпывающий?». Это единственное, что отличает ре-импорт от потери
    данных:

    * `complete=True` — строки этого аккаунта, которых нет в списке, удаляются
      (канал действительно отдан/удалён). Уцелевшие строки НЕ пересоздаются, а
      обновляются: раньше здесь был DELETE всех строк и INSERT заново, и вместе
      со строками обнулялось число участников — те самые «0 участников» у всех
      каналов, которые чинили в add_managed_channels, но не тут.
    * `complete=False` — не удаляем ничего, просто добавляем/обновляем
      переданное. Так ведёт себя любой срез: скан диалогов упирается в лимит
      (account_manager.scan_owned_assets → truncated), страница пагинации,
      один только что созданный канал. По неполному списку отсутствие канала
      НИЧЕГО не доказывает, а удаление его строки — потеря данных, которую
      никто не заметит до следующей рассылки.

    Параметр именованный и без значения по умолчанию намеренно: забыть его
    нельзя, а значит нельзя и случайно получить удаление.
    """
    if not channels:
        return 0
    if not complete:
        log.warning(
            "upsert_managed_channels: список неполный (acc_id=%s) — ничего не "
            "удаляем, только добавляем %d строк", acc_id, len(channels),
        )
        return await add_managed_channels(pool, owner_id, acc_id, channels)

    ids = []
    for ch in channels:
        try:
            ids.append(int(ch["id"]))
        except (KeyError, TypeError, ValueError):
            continue
    async with pool.acquire() as conn, conn.transaction():
        await _db().lock_managed_channel_catalog(conn, owner_id)
        channels = await skip_removed_channels(conn, owner_id, channels, strict=True, restore_found=True)
        rows = _managed_channel_rows(owner_id, acc_id, channels)
        await conn.execute(
            "DELETE FROM managed_channels "
            " WHERE owner_id=$1 AND acc_id=$2 "
            "   AND NOT (channel_id = ANY($3::bigint[]))",
            owner_id, acc_id, ids,
        )
        await conn.executemany(_MANAGED_CHANNEL_UPSERT_SQL, rows)
    return len(channels)


async def add_managed_channels(
    pool: asyncpg.Pool | asyncpg.Connection, owner_id: int, acc_id: int, channels: list[dict],
    *, reconnect: bool = False,
) -> int:
    """Точечно добавляет/обновляет каналы в managed_channels БЕЗ удаления
    остальных ранее сохранённых строк аккаунта.

    Используй для ЧАСТИЧНЫХ данных (одна страница пагинации диалогов, один
    только что созданный канал, срез списка, обрезанный лимитом квоты
    подписки) — то есть везде, где переданный `channels` не гарантированно
    является полным набором каналов аккаунта. Для настоящего полного
    ре-импорта (когда список заведомо полный и стейл-записи действительно
    нужно удалить) — см. upsert_managed_channels(..., complete=True).
    """
    if not channels:
        return 0
    connection = nullcontext(pool) if isinstance(pool, asyncpg.Connection) else pool.acquire()
    async with connection as conn, conn.transaction():
        await _db().lock_managed_channel_catalog(conn, owner_id)
        if reconnect:
            await _forget_removed_channels(conn, owner_id, [int(ch["id"]) for ch in channels])
        else:
            channels = await skip_removed_channels(conn, owner_id, channels, strict=True, restore_found=True)
        if channels:
            await conn.executemany(
                _MANAGED_CHANNEL_UPSERT_SQL,
                _managed_channel_rows(owner_id, acc_id, channels),
            )
    return len(channels)


async def connect_scanned_managed_channels(
    pool: asyncpg.Pool, owner_id: int, acc_id: int, channels: list[dict],
) -> tuple[int, int]:
    """Подключить точный срез сканирования, поместив проверку квоты и запись под общий лок."""
    async with pool.acquire() as conn, conn.transaction():
        await _lock_managed_channel_quota(conn, owner_id)
        available = await skip_removed_channels(conn, owner_id, channels, strict=True)
        if not available:
            return 0, 0
        slots = await _managed_channel_slots(conn, owner_id)
        accepted = available[:slots]
        imported = await add_managed_channels(conn, owner_id, acc_id, accepted)
        return imported, len(available) - len(accepted)


# ── Удалённые и пропавшие каналы/чаты (removed_channels, v257) ──────────────
#
# managed_channels — кэш того, что видят аккаунты владельца, и импорт диалогов
# пересобирает его снова и снова. Поэтому удалить канал строкой DELETE было
# мало: следующий «Импорт каналов» возвращал его обратно, и канал снова брался
# в работу. Удаление пишет запись в removed_channels, и импорт её уважает.
#
# Почему строка managed_channels при этом удаляется, а не помечается флагом:
# к ней обращаются почти две сотни запросов — списки, рассылки, публикации,
# администратор каналов, аналитика. Флаг пришлось бы добавить в каждый, и
# любой забытый снова брал бы удалённый канал в работу. Нет строки — нет и
# канала ни в одной выборке.

REMOVED_BY_OWNER = "owner"
REMOVED_GONE = "gone"


async def skip_removed_channels(
    conn, owner_id: int, channels: list[dict], *, strict: bool = False, restore_found: bool = False,
) -> list[dict]:
    """Убрать из импорта каналы, которые владелец удалил.

    При записи каталога restore_found снимает отметку «пропал в Telegram»
    с каналов, которые снова видны аккаунту. Предпросмотр только читает.

    Запись каталога требует успешной проверки. Предварительный просмотр
    сохраняет список при временной ошибке, повторная проверка идёт при записи.
    """
    ids: list[int] = []
    for ch in channels:
        try:
            ids.append(int(ch["id"]))
        except (KeyError, TypeError, ValueError):
            continue
    if not ids:
        return channels
    try:
        if restore_found:
            await conn.execute(
                """DELETE FROM removed_channels WHERE owner_id=$1 AND reason='gone'
                      AND channel_id = ANY($2::bigint[])""",
                owner_id, ids,
            )
        rows = await conn.fetch(
            """SELECT channel_id FROM removed_channels
                WHERE owner_id=$1 AND reason='owner'
                  AND channel_id = ANY($2::bigint[])""",
            owner_id, ids,
        )
    except Exception as e:
        if strict:
            raise
        log.debug("removed_channels: фильтр импорта недоступен: %s", e)
        return channels
    blocked = {int(r["channel_id"]) for r in rows or []}
    if not blocked:
        return channels
    out = []
    for ch in channels:
        try:
            if int(ch["id"]) in blocked:
                continue
        except (KeyError, TypeError, ValueError):
            pass
        out.append(ch)
    return out


async def remove_managed_channel(
    pool: asyncpg.Pool, owner_id: int, channel_id: int,
    *, reason: str = REMOVED_BY_OWNER, detail: str = "",
) -> bool:
    """Убрать канал/чат из системы: из списков, импорта и работы.

    Одна транзакция: строка managed_channels уходит, запись о причине
    появляется, администратор канала (va_channel_admin) выключается — иначе он
    продолжал бы публиковать в канал, которого в системе уже нет.
    True — канал был и убран.
    """
    if reason not in (REMOVED_BY_OWNER, REMOVED_GONE):
        raise ValueError(f"неизвестная причина удаления канала: {reason!r}")
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _db().lock_managed_channel_catalog(conn, owner_id)
            return await remove_managed_channel_on_connection(
                conn, owner_id, channel_id, reason=reason, detail=detail,
            )


async def remove_managed_channel_on_connection(
    conn, owner_id: int, channel_id: int, *, reason: str, detail: str,
    cleanup_operation_id: int | None = None,
) -> bool:
    """Удаление внутри транзакции, удерживающей блокировку каталога владельца."""
    return bool(await remove_managed_channels_on_connection(
        conn, owner_id, [channel_id], reason=reason, detail=detail,
        cleanup_operation_id=cleanup_operation_id,
    ))


async def remove_managed_channels_on_connection(
    conn, owner_id: int, channel_ids: list[int], *, reason: str, detail: str,
    cleanup_operation_id: int | None = None,
) -> set[int]:
    """Архивировать выбранные ресурсы под блокировкой каталога владельца."""
    if not channel_ids:
        return set()
    rows = await conn.fetch(
        """WITH removed AS (
               DELETE FROM managed_channels
                WHERE owner_id=$1 AND channel_id=ANY($2::bigint[])
               RETURNING channel_id, acc_id, title, username, type, access_hash,
                  jsonb_build_object(
                      'id', id, 'added_at', added_at, 'about', about, 'last_drift_check', last_drift_check,
                      'members_count', members_count, 'avg_views', avg_views,
                      'influence', influence, 'is_admin', is_admin, 'is_creator', is_creator
                  ) AS catalog_metadata
           ), archived AS (
               INSERT INTO removed_channels
                   (owner_id, channel_id, reason, detail, acc_id, title,
                    username, type, access_hash, catalog_metadata)
               SELECT $1, channel_id, $3, $4, acc_id, title, username, type, COALESCE(access_hash, 0),
                      catalog_metadata || jsonb_strip_nulls(jsonb_build_object('cleanup_operation_id', $5::bigint))
                 FROM removed ORDER BY channel_id
               ON CONFLICT (owner_id, channel_id) DO UPDATE
               SET reason=EXCLUDED.reason, detail=EXCLUDED.detail,
                   acc_id=EXCLUDED.acc_id, title=EXCLUDED.title, username=EXCLUDED.username,
                   type=EXCLUDED.type, access_hash=EXCLUDED.access_hash,
                   catalog_metadata=EXCLUDED.catalog_metadata, removed_at=now()
               RETURNING channel_id
           ), stopped AS (
               UPDATE va_channel_admin SET enabled=FALSE
                WHERE owner_id=$1 AND enabled AND channel_id IN (SELECT channel_id FROM archived)
           )
           SELECT channel_id FROM archived""",
        owner_id, channel_ids, reason, (detail or "")[:300], cleanup_operation_id,
    )
    return {row["channel_id"] for row in rows}


_CHANNEL_RESTORE_ELIGIBLE_SQL = "a.is_active IS TRUE AND NULLIF(a.session_str, '') IS NOT NULL"
REMOVED_CHANNEL_RESTORE_ACCOUNT_SQL = f"""
    SELECT 1 FROM tg_accounts a
     WHERE a.id=r.acc_id AND a.owner_id=r.owner_id AND {_CHANNEL_RESTORE_ELIGIBLE_SQL}
"""


async def find_channel_restore_accounts(conn, owner_id: int, account_ids: list[int], *, lock=False) -> set[int]:
    if not account_ids:
        return set()
    rows = await conn.fetch(
        f"""SELECT a.id FROM tg_accounts a
            WHERE a.owner_id=$1 AND a.id=ANY($2::bigint[]) AND {_CHANNEL_RESTORE_ELIGIBLE_SQL}
            ORDER BY a.id""" + (" FOR SHARE OF a" if lock else ""), owner_id, account_ids,
    )
    return {row["id"] for row in rows}


class RemovedChannelAccountError(ValueError):
    """Архивная привязка больше не подходит для восстановления."""


def removed_channel_restore_reason(has_binding: bool) -> str:
    if not has_binding:
        return "Нет сохранённой привязки к аккаунту"
    return "Привязанный аккаунт больше не доступен. Подключите ресурс заново с доступного аккаунта."


async def list_removed_channels(pool: asyncpg.Pool, owner_id: int, limit: int = 500,
                                *, channel_id: int | None = None,
                                offset: int = 0) -> list[dict]:
    """Удалённые владельцем и пропавшие в Telegram каналы — для экрана.

    `offset` нужен потому, что экран печатал «total» равным длине выдачи:
    пятьсот строк выглядели как пятьсот из пятисот при любом числе удалённых,
    а «Вернуть» для остальных просто не существовало.
    """
    rows = await pool.fetch(
        f"""SELECT channel_id, reason, detail, title, username, type, removed_at,
                  r.acc_id IS NOT NULL AS has_binding,
                  EXISTS ({REMOVED_CHANNEL_RESTORE_ACCOUNT_SQL}) AS can_restore
             FROM removed_channels r
            WHERE owner_id=$1 AND ($3::bigint IS NULL OR channel_id=$3)
            ORDER BY removed_at DESC, channel_id
            LIMIT $2 OFFSET $4""",
        owner_id, int(limit), channel_id, max(0, int(offset)),
    )
    result = []
    for row in rows or []:
        item = dict(row)
        has_binding = item.pop("has_binding")
        if not item["can_restore"]:
            item["restore_reason"] = removed_channel_restore_reason(has_binding)
        result.append(item)
    return result


async def count_removed_channels(pool: asyncpg.Pool, owner_id: int,
                                 *, channel_id: int | None = None) -> int:
    """Сколько удалённых/пропавших ресурсов всего — для честного «из N»."""
    return int(await pool.fetchval(
        "SELECT COUNT(*) FROM removed_channels"
        " WHERE owner_id=$1 AND ($2::bigint IS NULL OR channel_id=$2)",
        owner_id, channel_id) or 0)


async def forget_removed_channels(pool: asyncpg.Pool, owner_id: int, channel_ids: list) -> None:
    """Снять отметку удаления: владелец снова явно добавил канал.

    Без этого канал, добавленный руками после удаления, висел бы сразу в двух
    местах — в списке и среди удалённых. Для атомарной записи ресурса
    используйте add_managed_channels с reconnect=True.
    """
    ids = []
    for c in channel_ids or []:
        try:
            ids.append(int(c))
        except (TypeError, ValueError):
            continue
    if not ids:
        return
    async with pool.acquire() as conn, conn.transaction():
        await _db().lock_managed_channel_catalog(conn, owner_id)
        await _forget_removed_channels(conn, owner_id, ids)


async def _forget_removed_channels(conn, owner_id: int, ids: list[int]) -> None:
    await conn.execute(
        """WITH archived AS (
               DELETE FROM removed_channels WHERE owner_id=$1 AND channel_id=ANY($2::bigint[])
               RETURNING channel_id, reason, catalog_metadata->>'cleanup_operation_id' AS cleanup_operation_id
           )
           INSERT INTO operation_audit (owner_id, operation_id, action, target, result)
           SELECT $1, q.id, 'channel_reconnect', archived.channel_id::text, 'success'
             FROM archived
             LEFT JOIN operation_queue q
               ON q.id=CASE WHEN archived.cleanup_operation_id ~ '^[0-9]{1,18}$'
                            THEN archived.cleanup_operation_id::bigint END
              AND q.owner_id=$1 AND q.op_type='check_owned_restrictions'
            WHERE archived.reason='owner'""",
        owner_id, ids,
    )


async def restore_removed_channel(pool: asyncpg.Pool, owner_id: int, channel_id: int,
                                  *, enforce_limit: bool = False) -> bool:
    """Вернуть удалённый канал в систему той же строкой, что была до удаления."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            if enforce_limit:
                await _lock_managed_channel_quota(conn, owner_id)
            else:
                await _db().lock_managed_channel_catalog(conn, owner_id)
            row = await conn.fetchrow(
                f"""DELETE FROM removed_channels r
                    WHERE owner_id=$1 AND channel_id=$2
                      AND EXISTS ({REMOVED_CHANNEL_RESTORE_ACCOUNT_SQL} FOR SHARE OF a)
                RETURNING acc_id, title, username, type, access_hash, catalog_metadata,
                          reason, detail, removed_at,
                          catalog_metadata->>'cleanup_operation_id' AS cleanup_operation_id""",
                owner_id, channel_id,
            )
            if not row:
                if await conn.fetchval(
                    """SELECT 1 FROM removed_channels
                        WHERE owner_id=$1 AND channel_id=$2 AND acc_id IS NOT NULL""",
                    owner_id, channel_id,
                ):
                    raise RemovedChannelAccountError(removed_channel_restore_reason(True))
                return False
            if enforce_limit:
                await _managed_channel_slots(conn, owner_id)
            await conn.execute(
                """INSERT INTO managed_channels
                       (owner_id, acc_id, channel_id, title, username, access_hash, type,
                        added_at, about, last_drift_check, members_count, avg_views,
                        influence, is_admin, is_creator, id)
                   SELECT $1, $2, $3, $4, $5, $6, $7,
                          CASE WHEN $8::jsonb IS NULL THEN now() ELSE m.added_at END,
                          m.about, m.last_drift_check, COALESCE(m.members_count, 0),
                          COALESCE(m.avg_views, 0), COALESCE(m.influence, 0), m.is_admin, m.is_creator,
                          COALESCE(m.id, nextval(pg_get_serial_sequence('managed_channels', 'id')))
                     FROM jsonb_populate_record(NULL::managed_channels, COALESCE($8::jsonb, '{}')) AS m
                   ON CONFLICT (owner_id, channel_id) DO NOTHING""",
                owner_id, row["acc_id"], channel_id, row["title"],
                row["username"], int(row["access_hash"] or 0), row["type"], row["catalog_metadata"],
            )
            operation_id = None
            if row["reason"] == REMOVED_BY_OWNER and row["detail"]:
                # Старый отчёт связываем только с аудитом той же транзакции отключения.
                operation_id = await conn.fetchval(
                    """SELECT a.operation_id
                         FROM operation_audit a JOIN operation_queue q
                           ON q.owner_id=a.owner_id AND q.id=a.operation_id
                        WHERE a.owner_id=$1 AND a.action='restriction_cleanup_disable'
                          AND a.result='success' AND a.target IN ($2,$3)
                          AND q.op_type='check_owned_restrictions'
                          AND (
                            a.operation_id::text=$4::text OR
                            ($4::text IS NULL AND a.occurred_at=$5
                             AND $6::text='Отключён по проверке ограничений №' || a.operation_id)
                          )
                        ORDER BY a.id DESC LIMIT 1""",
                    owner_id, f"channel:{channel_id}", f"group:{channel_id}",
                    row["cleanup_operation_id"], row["removed_at"], row["detail"],
                )
            await _db().record_manual_action(
                conn, owner_id, "channel_restore", target=str(channel_id), require_audit=True,
                operation_id=operation_id,
            )
    return True


async def get_managed_channels(
    pool: asyncpg.Pool, owner_id: int, acc_id: int | None = None
) -> list[asyncpg.Record]:
    """Возвращает каналы из кэша. Если acc_id задан — только для этого аккаунта."""
    if acc_id is not None:
        return await pool.fetch(
            "SELECT * FROM managed_channels WHERE owner_id=$1 AND acc_id=$2 ORDER BY title",
            owner_id,
            acc_id,
        )
    return await pool.fetch(
        "SELECT * FROM managed_channels WHERE owner_id=$1 ORDER BY acc_id, title",
        owner_id,
    )

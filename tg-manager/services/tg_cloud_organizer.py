"""Порядок в облаке: папки, избранное, корзина и защита от повторной загрузки.

Слой над `services/tg_cloud.py`: байты, шифрование и копии живут там, здесь —
только то, как владелец раскладывает и убирает файлы. Идеи (корзина со сроком,
«одинаковые байты не грузим дважды», действия над пачкой) взяты из открытого
TeleDrive (Apache-2.0); код свой.

Все запросы ограничены владельцем. Файл в корзине место занимает: байты ещё
лежат в хранилище, и вернуть их можно в любой момент.
"""
from __future__ import annotations

import hashlib
import logging
import time

import asyncpg

from services import tg_cloud

log = logging.getLogger(__name__)

# Сколько файл лежит в корзине до стирания.
TRASH_DAYS = 30
MAX_FOLDERS = 200
MAX_BATCH = 200
NAME_MAX = 200
FOLDER_NAME_MAX = 60


class OrganizerError(Exception):
    """Отказ с русским объяснением для владельца."""
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _clean(value, limit: int, what: str) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise OrganizerError(f"Неверное имя {what}")
    name = " ".join(value.split())
    if not name:
        raise OrganizerError(f"Имя {what} пустое")
    if len(name) > limit:
        raise OrganizerError(f"Имя {what} длиннее {limit} знаков")
    return name


# ── Папки ─────────────────────────────────────────────────────────────────────
async def overview(pool, owner_id: int) -> dict:
    """Папки со счётчиками и итоги: всего, избранное, корзина."""
    folders = await pool.fetch(
        """SELECT d.id, d.name, count(f.id) AS files
             FROM tg_cloud_folders d
             LEFT JOIN tg_cloud_files f
               ON f.folder_id=d.id AND f.owner_id=$1 AND f.trashed_at IS NULL
              AND f.status<>'uploading'
            WHERE d.owner_id=$1 GROUP BY d.id ORDER BY d.name, d.id""", owner_id)
    totals = await pool.fetchrow(
        """SELECT count(*) FILTER (WHERE trashed_at IS NULL) AS files,
                  count(*) FILTER (WHERE trashed_at IS NULL AND is_favorite) AS favorites,
                  count(*) FILTER (WHERE trashed_at IS NOT NULL) AS trash,
                  COALESCE(sum(size_bytes) FILTER (WHERE trashed_at IS NOT NULL),0)::bigint
                      AS trash_bytes
             FROM tg_cloud_files WHERE owner_id=$1 AND status<>'uploading'""", owner_id)
    return {"folders": [dict(r) for r in folders], **dict(totals), "trash_days": TRASH_DAYS}


async def create_folder(pool, owner_id: int, name) -> dict:
    name = _clean(name, FOLDER_NAME_MAX, "папки")
    if int(await pool.fetchval(
            "SELECT count(*) FROM tg_cloud_folders WHERE owner_id=$1", owner_id)) >= MAX_FOLDERS:
        raise OrganizerError(f"Папок не больше {MAX_FOLDERS}")
    row = await pool.fetchrow(
        "INSERT INTO tg_cloud_folders(owner_id, name) VALUES($1,$2) "
        "ON CONFLICT (owner_id, name) DO NOTHING RETURNING id, name", owner_id, name)
    if not row:
        raise OrganizerError("Папка с таким именем уже есть", 409)
    return dict(row)


async def rename_folder(pool, owner_id: int, folder_id: int, name) -> dict:
    name = _clean(name, FOLDER_NAME_MAX, "папки")
    try:
        row = await pool.fetchrow(
            "UPDATE tg_cloud_folders SET name=$3, updated_at=now() "
            "WHERE id=$1 AND owner_id=$2 RETURNING id, name", folder_id, owner_id, name)
    except asyncpg.UniqueViolationError:
        raise OrganizerError("Папка с таким именем уже есть", 409) from None
    if not row:
        raise OrganizerError("Папка не найдена", 404)
    return dict(row)


async def delete_folder(pool, owner_id: int, folder_id: int) -> None:
    """Удалить папку. Файлы остаются в облаке, просто без папки."""
    if not await pool.fetchval(
            "DELETE FROM tg_cloud_folders WHERE id=$1 AND owner_id=$2 RETURNING id",
            folder_id, owner_id):
        raise OrganizerError("Папка не найдена", 404)


async def _require_folder(pool, owner_id: int, folder_id: int) -> None:
    if not await pool.fetchval(
            "SELECT 1 FROM tg_cloud_folders WHERE id=$1 AND owner_id=$2", folder_id, owner_id):
        raise OrganizerError("Папка не найдена", 404)


# ── Действия над файлами ──────────────────────────────────────────────────────
# Файл, который уже стирают (status='deleting'), ни одно действие не трогает:
# часть его байтов может быть удалена, и «восстановить» вернуло бы пустышку.
_ACTIONS = {
    "trash": "UPDATE tg_cloud_files SET trashed_at=now(), updated_at=now() "
             "WHERE owner_id=$1 AND id=ANY($2::bigint[]) AND trashed_at IS NULL "
             "AND status NOT IN ('deleting','uploading') RETURNING id",
    "restore": "UPDATE tg_cloud_files SET trashed_at=NULL, updated_at=now() "
               "WHERE owner_id=$1 AND id=ANY($2::bigint[]) AND trashed_at IS NOT NULL "
               "AND status NOT IN ('deleting','uploading') RETURNING id",
    "favorite": "UPDATE tg_cloud_files SET is_favorite=TRUE, updated_at=now() "
                "WHERE owner_id=$1 AND id=ANY($2::bigint[]) AND trashed_at IS NULL RETURNING id",
    "unfavorite": "UPDATE tg_cloud_files SET is_favorite=FALSE, updated_at=now() "
                  "WHERE owner_id=$1 AND id=ANY($2::bigint[]) AND trashed_at IS NULL RETURNING id",
}


async def apply_action(pool, owner_id: int, action: str, ids: list[int],
                       *, folder_id: int | None = None) -> int:
    """Применить действие к пачке файлов. Возвращает, сколько файлов изменилось
    на самом деле: чужие, стёртые и уже обработанные в счёт не идут."""
    if not ids or len(ids) > MAX_BATCH:
        raise OrganizerError(f"Выберите от 1 до {MAX_BATCH} файлов")
    if action == "move":
        if folder_id is not None:
            await _require_folder(pool, owner_id, folder_id)
        rows = await pool.fetch(
            "UPDATE tg_cloud_files SET folder_id=$3, updated_at=now() "
            "WHERE owner_id=$1 AND id=ANY($2::bigint[]) AND trashed_at IS NULL RETURNING id",
            owner_id, ids, folder_id)
    elif action in _ACTIONS:
        rows = await pool.fetch(_ACTIONS[action], owner_id, ids)
    else:
        raise OrganizerError("Неизвестное действие")
    return len(rows)


async def rename_file(pool, owner_id: int, file_id: int, name) -> dict:
    name = _clean(name, NAME_MAX, "файла")
    row = await pool.fetchrow(
        "UPDATE tg_cloud_files SET name=$3, updated_at=now() "
        "WHERE id=$1 AND owner_id=$2 AND trashed_at IS NULL RETURNING id, name",
        file_id, owner_id, name)
    if not row:
        raise OrganizerError("Файл не найден", 404)
    return dict(row)


# ── Корзина ───────────────────────────────────────────────────────────────────
async def _erase(pool, rows) -> int:
    done = 0
    for row in rows:
        try:
            done += bool(await tg_cloud.delete_file(
                pool, row["owner_id"], row["id"], only_trashed_before=row["trashed_at"]))
        except Exception:
            log.warning("облако: файл %s из корзины не стёрт", row["id"], exc_info=True)
    return done


async def empty_trash(pool, owner_id: int, *, budget_s: float = 15.0) -> dict:
    """Очистить корзину. Стирание копий может ходить в Telegram, поэтому проход
    ограничен по времени и честно возвращает, сколько файлов осталось."""
    # Граница — момент нажатия: файл, выброшенный после него, не трогаем.
    rows = await pool.fetch(
        "SELECT id, owner_id, trashed_at FROM tg_cloud_files "
        "WHERE owner_id=$1 AND trashed_at IS NOT NULL ORDER BY trashed_at, id", owner_id)
    stop = time.monotonic() + budget_s
    deleted = 0
    for row in rows:
        if time.monotonic() > stop:
            break
        deleted += await _erase(pool, [row])
    left = int(await pool.fetchval(
        "SELECT count(*) FROM tg_cloud_files WHERE owner_id=$1 AND trashed_at IS NOT NULL",
        owner_id))
    return {"deleted": deleted, "left": left}


async def purge_expired(pool, *, days: int = TRASH_DAYS, limit: int = 200) -> int:
    """Стереть файлы, пролежавшие в корзине дольше срока, и доделать стирания,
    оборванные перезапуском (status='deleting')."""
    rows = await pool.fetch(
        """SELECT id, owner_id, trashed_at FROM tg_cloud_files
            WHERE trashed_at IS NOT NULL
              AND (trashed_at < now() - make_interval(days => $1)
                   OR (status='deleting' AND updated_at < now() - interval '1 hour'))
            ORDER BY trashed_at, id LIMIT $2""", int(days), int(limit))
    return await _erase(pool, rows)


# ── Загрузка: одинаковые байты второй раз не храним ───────────────────────────
async def reuse_existing(pool, owner_id: int, data: bytes) -> dict | None:
    """Если точно такой же файл у владельца уже лежит целым — вернуть его.

    Записи в манифесте мало: владелец после ответа «уже есть» может удалить файл
    с телефона. Поэтому копия сначала ЧИТАЕТСЯ и сверяется по хэшу; не
    прочиталась — вернём None, и файл загрузится заново. Из корзины файл
    возвращается сам.
    """
    row = await pool.fetchrow(
        """SELECT id, trashed_at FROM tg_cloud_files
            WHERE owner_id=$1 AND sha256=$2 AND size_bytes=$3 AND status='stored'
            ORDER BY (trashed_at IS NOT NULL), id DESC LIMIT 1""",
        owner_id, hashlib.sha256(data).hexdigest(), len(data))
    if not row or not await tg_cloud.has_access(pool, owner_id):
        return None
    if not await tg_cloud.verify_file(pool, owner_id, row["id"]):
        return None
    if row["trashed_at"] is not None and not await apply_action(
            pool, owner_id, "restore", [row["id"]]):
        return None
    found = await pool.fetchrow(
        """SELECT f.id, f.name, f.size_bytes, f.status, d.name AS folder_name
             FROM tg_cloud_files f LEFT JOIN tg_cloud_folders d ON d.id=f.folder_id
            WHERE f.id=$1 AND f.owner_id=$2 AND f.trashed_at IS NULL""", row["id"], owner_id)
    return {**dict(found), "restored": row["trashed_at"] is not None} if found else None

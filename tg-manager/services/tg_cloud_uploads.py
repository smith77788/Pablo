"""Облако: приём большого файла частями и отдача любого его отрезка.

Прежняя загрузка держала файл в памяти целиком, поэтому была ограничена 50 МБ, а
обрыв связи означал «начни сначала». Здесь в памяти живёт одна часть, а принятые
части лежат в манифесте: после обрыва загрузка продолжается с того же места.

Порядок: start → put_part (в любом порядке, повтор безопасен) → finish. Пока файл
не собран, он имеет status='uploading' и в списках не виден.
"""
from __future__ import annotations

import hashlib
import logging

from services import tg_cloud
from services.tg_cloud_organizer import OrganizerError

log = logging.getLogger(__name__)

PART_SIZE = 8 * 1024 * 1024
MAX_ACTIVE = 20
# Недогруженный файл ждёт продолжения столько дней, потом его части стираются.
STALE_DAYS = 3


def max_upload_bytes() -> int:
    """Предел одного файла. В базе он скромный: каждый байт ложится на диск
    Postgres. В каналах аккаунтов место не наше, предел выше."""
    return (20 * 1024 if tg_cloud._backend() == "fleet" else 500) * 1024 * 1024


async def _state(pool, row) -> dict:
    parts = await pool.fetch(
        "SELECT ord FROM tg_cloud_chunks WHERE file_id=$1 ORDER BY ord", row["id"])
    return {"id": int(row["id"]), "part_size": int(row["part_size"]),
            "parts": int(row["chunk_count"]), "received": [int(p["ord"]) for p in parts]}


async def start(pool, owner_id: int, name: str, size: int, key: str) -> dict:
    """Начать загрузку или найти начатую с тем же ключом."""
    if not await tg_cloud.has_access(pool, owner_id):
        raise tg_cloud.AccessDenied("нет доступа к облаку (нужна оплата)")
    if size <= 0:
        raise OrganizerError("Файл пустой")
    cap = max_upload_bytes()
    if size > cap:
        raise tg_cloud.QuotaExceeded(
            f"файл больше предела одной загрузки ({cap // (1024 * 1024)} МБ)")
    async with pool.acquire() as conn, conn.transaction():
        # Две вкладки не должны начать один файл дважды и вдвоём пройти квоту.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('tg_cloud_upload'), "
                           "hashtext($1::text))", str(owner_id))
        row = await conn.fetchrow(
            "SELECT id, part_size, chunk_count FROM tg_cloud_files "
            "WHERE owner_id=$1 AND status='uploading' AND upload_key=$2 AND size_bytes=$3 "
            "ORDER BY id DESC LIMIT 1", owner_id, key, size)
        if not row:
            busy = await conn.fetchrow(
                "SELECT count(*) AS n, COALESCE(sum(size_bytes),0)::bigint AS bytes "
                "FROM tg_cloud_files WHERE owner_id=$1 AND status='uploading'", owner_id)
            if busy["n"] >= MAX_ACTIVE:
                raise OrganizerError(
                    f"Недогруженных файлов уже {MAX_ACTIVE}. Догрузите или отмените часть из них")
            limit = await tg_cloud._effective_limit(conn, owner_id)
            used = (await tg_cloud.get_quota(conn, owner_id))["used_bytes"]
            if limit > 0 and used + busy["bytes"] + size > limit:
                raise tg_cloud.QuotaExceeded(
                    "не хватает места в облаке. Освободите его: очистите корзину "
                    "или отмените недогруженные файлы")
            row = await conn.fetchrow(
                "INSERT INTO tg_cloud_files(owner_id, name, size_bytes, chunk_count, status, "
                "upload_key, part_size) VALUES($1,$2,$3,$4,'uploading',$5,$6) "
                "RETURNING id, part_size, chunk_count",
                owner_id, name[:200], size, -(-size // PART_SIZE), key, PART_SIZE)
    return await _state(pool, row)


async def put_part(pool, owner_id: int, file_id: int, ord_: int, data: bytes,
                   transport: tg_cloud.ChunkTransport | None = None) -> None:
    """Принять часть. Повтор той же части ничего не меняет."""
    f = await pool.fetchrow(
        "SELECT size_bytes, part_size, chunk_count FROM tg_cloud_files "
        "WHERE id=$1 AND owner_id=$2 AND status='uploading'", file_id, owner_id)
    if not f:
        raise OrganizerError("Загрузка не найдена: начните её заново", 404)
    if not 0 <= ord_ < f["chunk_count"]:
        raise OrganizerError("Неверный номер части")
    if len(data) != min(f["part_size"], f["size_bytes"] - ord_ * f["part_size"]):
        raise OrganizerError("Часть файла пришла не целиком")
    sha = tg_cloud.sha256_hex(data)
    known = await pool.fetchval(
        "SELECT sha256 FROM tg_cloud_chunks WHERE file_id=$1 AND ord=$2", file_id, ord_)
    if known is not None:
        if known != sha:
            raise OrganizerError("Файл изменился с начала загрузки. Отмените её и начните заново", 409)
        return
    transport = transport or tg_cloud.make_transport(owner_id)
    blob = tg_cloud.pack_chunk(data)
    locs: list[dict] = []
    saved = False
    try:
        for rep in range(tg_cloud.target_replicas(transport)):
            locs.append(await transport.put(pool, owner_id, file_id, ord_, blob, replica=rep))
        async with pool.acquire() as conn, conn.transaction():
            # Отмена могла прийти, пока часть ехала: тогда записывать её некуда.
            if not await conn.fetchval(
                    "UPDATE tg_cloud_files SET updated_at=now() "
                    "WHERE id=$1 AND status='uploading' RETURNING id", file_id):
                raise OrganizerError("Загрузка отменена", 409)
            chunk_id = await conn.fetchval(
                "INSERT INTO tg_cloud_chunks(file_id, owner_id, ord, size_bytes, sha256, status) "
                "VALUES($1,$2,$3,$4,$5,'stored') ON CONFLICT (file_id, ord) DO NOTHING RETURNING id",
                file_id, owner_id, ord_, len(data), sha)
            if chunk_id is not None:
                for rep, loc in enumerate(locs):
                    await tg_cloud._record_loc(conn, chunk_id, owner_id, rep, loc)
                saved = True
    finally:
        if not saved:
            await _drop_unrecorded(pool, transport, locs)


async def _drop_unrecorded(pool, transport, locs: list[dict]) -> None:
    """Стереть байты, которые в манифест не попали. Ту же часть мог успеть записать
    параллельный запрос под тем же адресом — её не трогаем."""
    for loc in locs:
        try:
            if not await pool.fetchval(
                    "SELECT 1 FROM tg_cloud_chunk_locs WHERE locator=$1", loc["locator"]):
                await transport.delete(pool, loc["locator"])
        except Exception:
            log.warning("облако: лишняя копия части не стёрта", exc_info=True)


async def finish(pool, owner_id: int, file_id: int) -> dict:
    """Собрать файл. Возвращает запись файла; duplicate=True, если такой уже был."""
    f = await tg_cloud.get_file(pool, owner_id, file_id)
    if not f or f["status"] == "deleting":
        raise OrganizerError("Загрузка не найдена: начните её заново", 404)
    if f["status"] != "uploading":
        return f          # ответ на прошлый finish потерялся по дороге
    parts = await pool.fetch(
        "SELECT ord, size_bytes, sha256 FROM tg_cloud_chunks WHERE file_id=$1 ORDER BY ord", file_id)
    if len(parts) != f["chunk_count"] or sum(p["size_bytes"] for p in parts) != f["size_bytes"]:
        raise OrganizerError("Загружены не все части файла", 409)
    sha = tg_cloud.parts_hash([p["sha256"] for p in parts])
    same = await _same_file(pool, owner_id, sha, int(f["size_bytes"]))
    if same:
        await tg_cloud.delete_file(pool, owner_id, file_id)
        return {**same, "duplicate": True}
    async with pool.acquire() as conn, conn.transaction():
        if await conn.fetchval(
                "UPDATE tg_cloud_files SET status='stored', sha256=$3, upload_key=NULL, "
                "updated_at=now() WHERE id=$1 AND owner_id=$2 AND status='uploading' RETURNING id",
                file_id, owner_id, sha):
            await tg_cloud._add_used(conn, owner_id, int(f["size_bytes"]))
    return await tg_cloud.get_file(pool, owner_id, file_id)


async def _same_file(pool, owner_id: int, sha: str, size: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT id FROM tg_cloud_files WHERE owner_id=$1 AND sha256=$2 AND size_bytes=$3 "
        "AND status='stored' AND trashed_at IS NULL ORDER BY id DESC LIMIT 1", owner_id, sha, size)
    # Как и у малых файлов: «уже есть» говорим, только прочитав имеющуюся копию.
    if not row or not await tg_cloud.verify_file(pool, owner_id, row["id"]):
        return None
    found = await pool.fetchrow(
        """SELECT f.id, f.name, f.size_bytes, f.status, d.name AS folder_name
             FROM tg_cloud_files f LEFT JOIN tg_cloud_folders d ON d.id=f.folder_id
            WHERE f.id=$1 AND f.trashed_at IS NULL""", row["id"])
    return dict(found) if found else None


async def cancel(pool, owner_id: int, file_id: int) -> None:
    if not await pool.fetchval(
            "SELECT 1 FROM tg_cloud_files WHERE id=$1 AND owner_id=$2 AND status='uploading'",
            file_id, owner_id):
        raise OrganizerError("Загрузка не найдена", 404)
    await tg_cloud.delete_file(pool, owner_id, file_id, only_uploading=True)


async def active(pool, owner_id: int) -> list[dict]:
    """Недогруженные файлы: сколько уже принято."""
    rows = await pool.fetch(
        """SELECT f.id, f.name, f.size_bytes, COALESCE(sum(c.size_bytes),0)::bigint AS received_bytes
             FROM tg_cloud_files f LEFT JOIN tg_cloud_chunks c ON c.file_id=f.id
            WHERE f.owner_id=$1 AND f.status='uploading'
            GROUP BY f.id ORDER BY f.id DESC""", owner_id)
    return [dict(r) for r in rows]


async def purge_stale(pool, *, days: int = STALE_DAYS, limit: int = 100) -> int:
    rows = await pool.fetch(
        "SELECT id, owner_id FROM tg_cloud_files WHERE status='uploading' "
        "AND updated_at < now() - make_interval(days => $1) ORDER BY updated_at LIMIT $2",
        int(days), int(limit))
    done = 0
    for r in rows:
        try:
            done += bool(await tg_cloud.delete_file(
                pool, r["owner_id"], r["id"], only_uploading=True))
        except Exception:
            log.warning("облако: брошенная загрузка %s не стёрта", r["id"], exc_info=True)
    return done


# ── Отдача ────────────────────────────────────────────────────────────────────
def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Отрезок [start, end] из заголовка Range. None — отдавать файл целиком
    (заголовка нет или он нам непонятен). ValueError — отрезок за концом файла."""
    if not header or not header.startswith("bytes=") or "," in header:
        return None
    first, dash, last = header[6:].strip().partition("-")
    if not dash or not (first + last).isascii() or not (first + last).isdigit():
        return None
    if not first:
        if int(last) == 0 or size == 0:
            raise ValueError("пустой отрезок")
        return max(0, size - int(last)), size - 1
    begin = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if last and int(last) < begin:
        return None
    if begin >= size:
        raise ValueError("отрезок за концом файла")
    return begin, end


async def read_range(pool, owner_id: int, file_id: int, begin: int, end: int,
                     transport: tg_cloud.ChunkTransport | None = None):
    """Байты [begin, end] по кускам: в памяти только один. Хэш каждого сверяется."""
    transport = transport or tg_cloud.make_transport(owner_id)
    pos = 0
    for r in await pool.fetch(
            "SELECT id, ord, size_bytes, sha256 FROM tg_cloud_chunks "
            "WHERE file_id=$1 AND owner_id=$2 ORDER BY ord", file_id, owner_id):
        first, pos = pos, pos + int(r["size_bytes"])
        if pos <= begin:
            continue
        if first > end:
            return
        chunk, _blob, _alive = await tg_cloud._read_chunk(pool, transport, r["id"], r["sha256"])
        if chunk is None:
            raise ValueError(f"кусок {r['ord']}: не осталось ни одной живой реплики")
        yield chunk[max(0, begin - first):end - first + 1]
    if pos <= end:
        raise ValueError("в хранилище не хватает кусков файла")

"""Telegram-облако: распределённое зашифрованное хранилище файлов.

Модель: файл → SHA-256 → нарезка на куски → шифрование каждого (AES-256-GCM) →
транспорт кладёт кусок в хранилище (v1 — БД `tg_cloud_blobs`; далее — приватные
каналы аккаунтов флота) → манифест (tg_cloud_files/tg_cloud_chunks). Скачивание —
обратная сборка с проверкой целостности.

Транспорт абстрагирован (ChunkTransport): манифест/API/UI не зависят от того, где
физически лежат куски. Флот-Telethon-транспорт подключается, НЕ меняя манифест.

Доступ: владелец платформы (is_platform_admin) — безлимит (личное пользование);
остальные — платно (tg_cloud_quota.paid=TRUE или тариф) с лимитом объёма.
"""
from __future__ import annotations

import hashlib
import logging
import os

from services import token_vault
from services import account_status as _acc_status

log = logging.getLogger(__name__)

# 2 ГБ — предел одного файла в Telegram для юзер-аккаунта (флот-транспорт).
CHUNK_SIZE = 2 * 1024 * 1024 * 1024
# Дефолтный лимит платного доступа, если не задан явно (100 ГБ).
DEFAULT_PAID_LIMIT = 100 * 1024 * 1024 * 1024
# Потолок ОДНОЙ загрузки через HTTP. Не то же самое, что квота: квота — сколько
# всего можно хранить, а это — сколько процесс готов принять за раз. store_file
# держит файл в памяти целиком (шифрует и режет там же), и v1-бэкенд кладёт кусок
# в `bytea`, у которого предел 1 ГБ на значение. Без явного потолка первый же
# большой файл валит процесс по памяти, а не отказывает пользователю.
# 50 МБ: на пике store_file держит в памяти сам файл и его шифрованную копию, а
# DB-транспорт пишет каждую реплику отдельной строкой — то есть ~3 объёма файла за
# загрузку. Поднимается INFRAGRAM_CLOUD_MAX_FILE_MB, когда под облаком будет
# флот-транспорт с потоковой заливкой, а не bytea.
MAX_FILE_BYTES = max(1, int(os.getenv("INFRAGRAM_CLOUD_MAX_FILE_MB", "50"))) * 1024 * 1024
# Избыточность: сколько КОПИЙ каждого куска держим на РАЗНЫХ хранителях. Бан
# одного аккаунта не должен лишать доступа к файлу — пока жива хотя бы одна
# реплика, файл собирается; реконсайлер (heal) дотягивает избыточность обратно.
# 2 — разумный дефолт; для флот-транспорта реплики кладутся на разные аккаунты.
REPLICAS = 2


def target_replicas(transport: "ChunkTransport | None" = None) -> int:
    """Норма копий: для переданного транспорта, иначе для активного бэкенда. Две копии в ОДНОЙ базе ни от чего не
    защищают (пропадёт база — пропадут обе), а места занимают вдвое."""
    fleet = _backend() == "fleet" if transport is None else not isinstance(transport, DbTransport)
    return REPLICAS if fleet else 1


# ── Чистые помощники: нарезка + шифрование ────────────────────────────────────
def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data or b"").hexdigest()


def parts_hash(chunk_hashes: list[str]) -> str:
    """Отпечаток файла, принятого частями: хэш от хэшей кусков по порядку.
    Хэш целого потребовал бы перечитать весь файл после загрузки."""
    return "parts:" + sha256_hex("\n".join(chunk_hashes).encode())


def iter_chunks(data: bytes, size: int = CHUNK_SIZE):
    """Режет байты на куски по size. ЧИСТАЯ. Возвращает (ord, chunk_bytes)."""
    size = max(1, int(size))
    n = 0
    for i in range(0, len(data or b""), size):
        yield n, data[i:i + size]
        n += 1


def pack_chunk(chunk: bytes) -> bytes:
    """Зашифровать кусок для хранения. ЧИСТАЯ (кроме nonce)."""
    return token_vault.encrypt_bytes(chunk)


def unpack_chunk(blob: bytes) -> bytes:
    """Расшифровать кусок. ЧИСТАЯ. Бросает при неверном ключе/порче."""
    return token_vault.decrypt_bytes(blob)


# ── Транспорт кусков (абстракция) ─────────────────────────────────────────────
class ChunkTransport:
    """put кладёт зашифрованный blob и возвращает dict-локатор (что записать в
    манифест: locator и, для флота, acc_id/channel_id/message_id). `replica` —
    номер копии: транспорт обязан класть разные реплики в РАЗНЫЕ места (флот —
    на разные аккаунты), иначе избыточность мнимая. get достаёт blob по строке
    `locator`. delete удаляет."""
    async def put(self, pool, owner_id: int, file_id: int, ord: int, blob: bytes,
                  replica: int = 0) -> dict:
        raise NotImplementedError

    async def get(self, pool, locator: str) -> bytes:
        raise NotImplementedError

    async def delete(self, pool, locator: str) -> None:
        raise NotImplementedError


class DbTransport(ChunkTransport):
    """v1-бэкенд: куски в таблице tg_cloud_blobs. Работает без флота; годится для
    небольших файлов и как эталон контракта для флот-транспорта. Реплики — разные
    строки blobs под разными локаторами (в проде БД сама избыточна на уровне
    хранилища, но контракт избыточности соблюдаем единообразно)."""
    async def put(self, pool, owner_id: int, file_id: int, ord: int, blob: bytes,
                  replica: int = 0) -> dict:
        loc = f"db:{owner_id}:{file_id}:{ord}:r{replica}"
        await pool.execute(
            "INSERT INTO tg_cloud_blobs(locator, owner_id, data) VALUES($1,$2,$3) "
            "ON CONFLICT (locator) DO UPDATE SET data=EXCLUDED.data",
            loc, owner_id, blob)
        return {"locator": loc}

    async def get(self, pool, locator: str) -> bytes:
        row = await pool.fetchval(
            "SELECT data FROM tg_cloud_blobs WHERE locator=$1", locator)
        return bytes(row) if row is not None else b""

    async def delete(self, pool, locator: str) -> None:
        await pool.execute("DELETE FROM tg_cloud_blobs WHERE locator=$1", locator)


def _transport_for(transport: ChunkTransport, locator: str, owner_id: int = 0) -> ChunkTransport:
    """Кто умеет читать этот адрес. Файлы, сохранённые до смены бэкенда, остаются на
    старом месте: без этого переключение на каналы сделало бы их недоступными."""
    from services.tg_cloud_fleet import FleetTransport
    if locator.startswith("db:") and isinstance(transport, FleetTransport):
        return DbTransport()
    if locator.startswith("tg:") and isinstance(transport, DbTransport):
        return FleetTransport(owner_id)
    return transport


# ── Доступ и квоты ────────────────────────────────────────────────────────────
async def get_quota(pool, owner_id: int) -> dict:
    r = await pool.fetchrow(
        "SELECT limit_bytes, used_bytes, paid FROM tg_cloud_quota WHERE owner_id=$1",
        owner_id)
    if not r:
        return {"limit_bytes": 0, "used_bytes": 0, "paid": False}
    return {"limit_bytes": int(r["limit_bytes"]), "used_bytes": int(r["used_bytes"]),
            "paid": bool(r["paid"])}


def _is_admin(owner_id: int) -> bool:
    try:
        from bot.utils.subscription import is_platform_admin
        return bool(is_platform_admin(owner_id))
    except Exception:
        return False


async def has_access(pool, owner_id: int) -> bool:
    """Есть ли доступ к облаку: владелец платформы — всегда (личное пользование);
    остальные — при оплате (quota.paid) или платном тарифе."""
    if _is_admin(owner_id):
        return True
    q = await get_quota(pool, owner_id)
    if q["paid"]:
        return True
    try:
        from bot.utils.subscription import require_plan
        return bool(await require_plan(pool, owner_id, "pro"))
    except Exception:
        return False


async def _effective_limit(pool, owner_id: int) -> int:
    """Байтовый потолок хранилища. 0 = безлимит, и он только у владельца платформы.

    Возврат 0 для обычного пользователя означал бы не «нет доступа», а «сколько
    угодно»: `store_file` проверяет квоту под `if limit > 0`, то есть при нуле не
    проверяет её вообще. На это попадал каждый, кто получил доступ по тарифу (pro),
    а не через `set_paid`: строки в tg_cloud_quota у него нет, `paid` False — и он
    хранил неограниченный объём, причём мини-апп писал ему «безлимит». Поэтому у
    всех, кроме админа, потолок положительный: явный, либо дефолтный платный.
    """
    if _is_admin(owner_id):
        return 0
    q = await get_quota(pool, owner_id)
    if q["limit_bytes"] > 0:
        return q["limit_bytes"]
    return DEFAULT_PAID_LIMIT


async def set_paid(pool, owner_id: int, paid: bool, *, limit_bytes: int | None = None) -> dict:
    lim = int(limit_bytes) if limit_bytes is not None else DEFAULT_PAID_LIMIT
    await pool.execute(
        """INSERT INTO tg_cloud_quota(owner_id, paid, limit_bytes)
           VALUES($1,$2,$3)
           ON CONFLICT (owner_id) DO UPDATE SET paid=EXCLUDED.paid,
               limit_bytes=EXCLUDED.limit_bytes, updated_at=now()""",
        owner_id, bool(paid), lim)
    return await get_quota(pool, owner_id)


async def _add_used(pool, owner_id: int, delta: int) -> None:
    await pool.execute(
        """INSERT INTO tg_cloud_quota(owner_id, used_bytes) VALUES($1, GREATEST($2,0))
           ON CONFLICT (owner_id) DO UPDATE
             SET used_bytes = GREATEST(tg_cloud_quota.used_bytes + $2, 0),
                 updated_at = now()""",
        owner_id, int(delta))


def _backend() -> str:
    """Какой бэкенд хранения кусков активен. По умолчанию 'db' (канарейка: флот
    включается ЯВНО через INFRAGRAM_CLOUD_BACKEND=fleet, когда флот-путь обкатан)."""
    return (os.getenv("INFRAGRAM_CLOUD_BACKEND", "db") or "db").strip().lower()


def make_transport(owner_id: int) -> ChunkTransport:
    """Транспорт по умолчанию для владельца. Фабрика (а не общий синглтон), потому
    что FleetTransport ДЕРЖИТ состояние в пределах одной операции (распределение
    реплик по аккаунтам) — каждой store/retrieve/heal нужен свой экземпляр."""
    if _backend() == "fleet":
        try:
            from services.tg_cloud_fleet import FleetTransport
            return FleetTransport(int(owner_id))
        except Exception:
            log.warning("tg_cloud: FleetTransport недоступен, откат на БД-бэкенд", exc_info=True)
    return DbTransport()


class QuotaExceeded(Exception):
    pass


class AccessDenied(Exception):
    pass


# ── Манифест ──────────────────────────────────────────────────────────────────
async def list_files(pool, owner_id: int, *, limit: int = 200,
                     offset: int = 0) -> list[dict]:
    """Страница файлов владельца. `id DESC` уникален, ничьих тут нет.

    Потолок стоял только тут, в значении по умолчанию, и экран брал ровно то,
    что пришло: двести первый файл нельзя было ни скачать, ни удалить, ни
    починить ему копии — а щит «⚠️ кусок недоступен» показывается в строке, то
    есть про недоступный кусок владелец бы и не узнал.
    """
    rows = await pool.fetch(
        "SELECT id, name, size_bytes, chunk_count, sha256, status, created_at "
        "FROM tg_cloud_files WHERE owner_id=$1 AND trashed_at IS NULL "
        "AND status<>'uploading' ORDER BY id DESC "
        "LIMIT $2 OFFSET $3",
        owner_id, max(1, min(1000, limit)), max(0, int(offset or 0)))
    return [dict(r) for r in rows]


async def count_files(pool, owner_id: int) -> int:
    """Сколько файлов всего — чтобы экран не выдавал длину страницы за их число."""
    return int(await pool.fetchval(
        "SELECT COUNT(*) FROM tg_cloud_files WHERE owner_id=$1 AND trashed_at IS NULL "
        "AND status<>'uploading'",
        owner_id) or 0)


async def manifest_page(pool, owner_id: int, *, limit: int, offset: int, name_query: str = "",
                        view: str = "all", folder_id: int | None = None):
    """Page and total from the same snapshot, including out-of-range pages.

    `view`: all — всё, кроме корзины; favorites — избранное; trash — корзина.
    `folder_id` сужает список до одной папки.
    """
    # The default C collation folds ASCII only. Preserve Russian/Ukrainian
    # case-insensitive search even on servers without an ICU/libc locale.
    upper = "АБВГҐДЕЁЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
    lower = upper.lower()
    params: list = [owner_id, limit, offset]
    where = {"all": " AND trashed_at IS NULL",
             "favorites": " AND trashed_at IS NULL AND is_favorite",
             "trash": " AND trashed_at IS NOT NULL"}[view] + " AND status<>'uploading'"
    if name_query:
        params.append(name_query)
        where += (f" AND strpos(translate(lower(name), '{upper}', '{lower}'), "
                  f"translate(lower(${len(params)}), '{upper}', '{lower}')) > 0")
    if folder_id is not None:
        params.append(folder_id)
        where += f" AND folder_id=${len(params)}"
    rows = await pool.fetch(
        f"""SELECT t.total, p.* FROM
             (SELECT count(*) AS total FROM tg_cloud_files WHERE owner_id=$1{where}) t
           LEFT JOIN (
             SELECT id, name, size_bytes, chunk_count, sha256, status, created_at,
                    folder_id, is_favorite, trashed_at
             FROM tg_cloud_files WHERE owner_id=$1{where}
             ORDER BY id DESC LIMIT $2 OFFSET $3
           ) p ON true ORDER BY p.id DESC""",
        *params)
    total = int(rows[0]["total"])
    return [{k: v for k, v in row.items() if k != "total"}
            for row in rows if row["id"] is not None], total


async def manifest_durability(pool, owner_id: int, file_ids: list[int]) -> dict[int, int]:
    """Minimum stored replicas per item, restricted to the current owner's page."""
    if not file_ids:
        return {}
    rows = await pool.fetch(
        """WITH selected AS MATERIALIZED (
             SELECT id FROM tg_cloud_files WHERE owner_id=$1 AND id=ANY($2::bigint[])
           ), copies AS (
             SELECT c.file_id, count(l.id) AS live
             FROM selected p JOIN tg_cloud_chunks c ON c.file_id=p.id AND c.owner_id=$1
             LEFT JOIN tg_cloud_chunk_locs l
               ON l.chunk_id=c.id AND l.owner_id=$1 AND l.status='stored'
             GROUP BY c.file_id, c.id
           )
           SELECT p.id, COALESCE(min(c.live),0) AS min_live
           FROM selected p LEFT JOIN copies c ON c.file_id=p.id GROUP BY p.id""",
        owner_id, file_ids)
    return {int(row["id"]): int(row["min_live"]) for row in rows}


async def get_file(pool, owner_id: int, file_id: int) -> dict | None:
    r = await pool.fetchrow(
        "SELECT * FROM tg_cloud_files WHERE id=$1 AND owner_id=$2", file_id, owner_id)
    return dict(r) if r else None


# ── Оркестрация: сохранить / достать / удалить ────────────────────────────────
async def store_file(pool, owner_id: int, name: str, data: bytes,
                     transport: ChunkTransport | None = None,
                     *, chunk_size: int = CHUNK_SIZE, replicas: int | None = None) -> dict:
    """Зашифровать, нарезать, разложить транспортом В НЕСКОЛЬКИХ репликах, записать
    манифест. Проверяет доступ и квоту. Квота считает ЛОГИЧЕСКИЙ размер файла, а не
    физические копии: избыточность — расход платформы/флота ради отказоустойчивости,
    а не то, за что платит пользователь. Возвращает запись файла."""
    if not await has_access(pool, owner_id):
        raise AccessDenied("нет доступа к облаку (нужна оплата)")
    data = data or b""
    size = len(data)
    if size > MAX_FILE_BYTES:
        raise QuotaExceeded(
            f"файл больше предела одной загрузки "
            f"({size // (1024 * 1024)} МБ > {MAX_FILE_BYTES // (1024 * 1024)} МБ)")
    replicas = max(1, int(replicas or target_replicas(transport)))
    limit = await _effective_limit(pool, owner_id)
    if limit > 0:
        used = (await get_quota(pool, owner_id))["used_bytes"]
        if used + size > limit:
            raise QuotaExceeded(f"превышен лимит хранилища ({used + size} > {limit})")
    transport = transport or make_transport(owner_id)
    file_id = int(await pool.fetchval(
        "INSERT INTO tg_cloud_files(owner_id, name, size_bytes, sha256, status) "
        "VALUES($1,$2,$3,$4,'pending') RETURNING id",
        owner_id, (name or "file").strip()[:200], size, sha256_hex(data)))
    n = 0
    for ordi, chunk in iter_chunks(data, chunk_size):
        blob = pack_chunk(chunk)
        chunk_id = int(await pool.fetchval(
            "INSERT INTO tg_cloud_chunks(file_id, owner_id, ord, size_bytes, sha256, "
            "status) VALUES($1,$2,$3,$4,$5,'stored') RETURNING id",
            file_id, owner_id, ordi, len(chunk), sha256_hex(chunk)))
        for rep in range(replicas):
            loc = await transport.put(pool, owner_id, file_id, ordi, blob, replica=rep)
            await _record_loc(pool, chunk_id, owner_id, rep, loc)
        n = ordi + 1
    await pool.execute(
        "UPDATE tg_cloud_files SET status='stored', chunk_count=$2, updated_at=now() "
        "WHERE id=$1", file_id, n)
    await _add_used(pool, owner_id, size)
    return await get_file(pool, owner_id, file_id)


async def _record_loc(pool, chunk_id: int, owner_id: int, replica: int, loc: dict) -> None:
    """Записать одну локацию (реплику) куска в манифест. ON CONFLICT — для heal,
    который может переиспользовать тот же locator при повторной укладке."""
    await pool.execute(
        """INSERT INTO tg_cloud_chunk_locs(chunk_id, owner_id, replica, acc_id,
               channel_id, message_id, locator, status)
           VALUES($1,$2,$3,$4,$5,$6,$7,'stored')
           ON CONFLICT (chunk_id, locator) DO UPDATE SET status='stored',
               replica=EXCLUDED.replica, acc_id=EXCLUDED.acc_id,
               channel_id=EXCLUDED.channel_id, message_id=EXCLUDED.message_id""",
        chunk_id, owner_id, replica, loc.get("acc_id"), loc.get("channel_id"),
        loc.get("message_id"), loc.get("locator") or f"loc:{chunk_id}:{replica}")


async def _read_chunk(pool, transport: ChunkTransport, chunk_id: int, sha: str):
    """Достать кусок из ЛЮБОЙ живой реплики с проверкой целостности. Возвращает
    (расшифрованный_кусок, зашифрованный_blob, список_живых_локаторов) или
    (None, None, []), если ни одна реплика не поднялась (все хранители мертвы)."""
    locs = await pool.fetch(
        "SELECT locator FROM tg_cloud_chunk_locs WHERE chunk_id=$1 AND status='stored' "
        "ORDER BY replica", chunk_id)
    alive = [r["locator"] for r in locs]
    for locator in alive:
        try:
            blob = await _transport_for(transport, locator).get(pool, locator)
            if not blob:
                continue
            chunk = unpack_chunk(blob)
        except Exception:
            continue
        if sha and sha256_hex(chunk) != sha:
            continue
        return chunk, blob, alive
    return None, None, alive


async def retrieve_file(pool, owner_id: int, file_id: int,
                        transport: ChunkTransport | None = None) -> bytes:
    """Собрать файл обратно: для каждого куска берём ЛЮБУЮ живую реплику →
    расшифровать → склеить → сверить SHA-256. Пока жива хотя бы одна копия куска,
    сборка проходит — баны части флота не мешают. Бросает, только если у куска не
    осталось ни одной живой реплики или не сошёлся хэш целого."""
    f = await get_file(pool, owner_id, file_id)
    if not f:
        raise FileNotFoundError("файл не найден")
    transport = transport or make_transport(owner_id)
    rows = await pool.fetch(
        "SELECT id, ord, sha256 FROM tg_cloud_chunks WHERE file_id=$1 ORDER BY ord",
        file_id)
    out = bytearray()
    for r in rows:
        chunk, _blob, _alive = await _read_chunk(pool, transport, r["id"], r["sha256"])
        if chunk is None:
            raise ValueError(
                f"кусок {r['ord']}: не осталось ни одной живой реплики "
                "(все хранители недоступны/забанены) — запустите восстановление")
        out.extend(chunk)
    res = bytes(out)
    if f["sha256"].startswith("parts:"):
        if parts_hash([r["sha256"] for r in rows]) != f["sha256"]:
            raise ValueError("файл собран, но набор кусков не тот")
    elif f["sha256"] and sha256_hex(res) != f["sha256"]:
        raise ValueError("файл собран, но хэш целого не сошёлся")
    return res


async def verify_file(pool, owner_id: int, file_id: int,
                      transport: ChunkTransport | None = None) -> bool:
    """Читается ли файл целиком прямо сейчас. По кускам, не собирая его в памяти."""
    f = await get_file(pool, owner_id, file_id)
    if not f or not f["sha256"]:
        return False
    transport = transport or make_transport(owner_id)
    whole = hashlib.sha256()
    hashes: list[str] = []
    for r in await pool.fetch(
            "SELECT id, sha256 FROM tg_cloud_chunks WHERE file_id=$1 AND owner_id=$2 ORDER BY ord",
            file_id, owner_id):
        chunk, _blob, _alive = await _read_chunk(pool, transport, r["id"], r["sha256"])
        if chunk is None:
            return False
        whole.update(chunk)
        hashes.append(r["sha256"])
    if f["sha256"].startswith("parts:"):
        return parts_hash(hashes) == f["sha256"]
    return whole.hexdigest() == f["sha256"]


async def heal_file(pool, owner_id: int, file_id: int,
                    transport: ChunkTransport | None = None,
                    *, replicas: int | None = None) -> dict:
    """Реконсайлер избыточности: для каждого куска, где живых реплик меньше
    нормы, берём уцелевшую копию и доливаем недостающие на новые слоты. Так файл
    возвращает отказоустойчивость после бана части хранителей. Возвращает отчёт:
    сколько реплик восстановлено и сколько кусков восстановить НЕ удалось (все
    реплики мертвы — файл в опасности, нужен сигнал владельцу)."""
    transport = transport or make_transport(owner_id)
    replicas = max(1, int(replicas or target_replicas(transport)))
    rows = await pool.fetch(
        "SELECT id, ord, sha256 FROM tg_cloud_chunks WHERE file_id=$1 ORDER BY ord",
        file_id)
    restored = 0
    unhealable = 0
    for r in rows:
        chunk_id = r["id"]
        live = await pool.fetchval(
            "SELECT count(*) FROM tg_cloud_chunk_locs WHERE chunk_id=$1 AND status='stored'",
            chunk_id)
        if int(live) >= replicas:
            continue
        chunk, blob, alive = await _read_chunk(pool, transport, chunk_id, r["sha256"])
        if chunk is None:
            unhealable += 1
            continue
        # Занятые номера реплик — чтобы новые не конфликтовали по UNIQUE.
        used_reps = {int(x["replica"]) for x in await pool.fetch(
            "SELECT replica FROM tg_cloud_chunk_locs WHERE chunk_id=$1", chunk_id)}
        rep = 0
        need = replicas - int(live)
        made = 0
        while made < need:
            while rep in used_reps:
                rep += 1
            loc = await transport.put(pool, owner_id, file_id, r["ord"], blob, replica=rep)
            await _record_loc(pool, chunk_id, owner_id, rep, loc)
            used_reps.add(rep)
            made += 1
            restored += 1
    # Статус файла отражает здоровье: degraded, если есть невосстановимые куски.
    if rows:
        await pool.execute(
            "UPDATE tg_cloud_files SET status=$2, updated_at=now() "
            "WHERE id=$1 AND status NOT IN ('deleting','uploading')",
            file_id, ("degraded" if unhealable else "stored"))
    return {"restored": restored, "unhealable": unhealable}


async def mark_account_dead(pool, acc_id: int) -> int:
    """Аккаунт-хранитель забанен/потерян — пометить все его локации dead, чтобы
    сборка их не трогала, а heal восстановил избыточность с уцелевших реплик.
    Вызывается пайплайном обработки банов. Возвращает число помеченных локаций."""
    status = await pool.execute(
        "UPDATE tg_cloud_chunk_locs SET status='dead' WHERE acc_id=$1 AND status<>'dead'",
        acc_id)
    # asyncpg возвращает команд-тег вида "UPDATE <n>".
    try:
        return int(str(status).rsplit(" ", 1)[-1])
    except (ValueError, IndexError):
        return 0


async def mark_dead_for_banned_storekeepers(pool) -> int:
    """Пометить dead локации, чей аккаунт-хранитель забанен/неактивен. Основа
    АВТО-восстановления: пока локация числится stored, heal считает её живой;
    связав статус локации с реальным статусом аккаунта, узнаём о потере копии без
    ручного mark_account_dead на каждом бане. Возвращает число помеченных."""
    # Набор — ровно БЕЗВОЗВРАТНО потерянные статусы из общего словаря
    # (`LOST_STATUSES`): свой список из двух пропускал `deactivated`, и кусок,
    # лежавший на удалённом аккаунте, продолжал числиться живой репликой —
    # файл считал себя избыточным, не будучи им.
    #
    # Шире этого набора брать НЕЛЬЗЯ: спам-блок и заморозка снимаются, сессия
    # переимпортируется, и такая копия ещё читается. Помеченная dead реплика
    # для сборки файла не существует — отметив её, мы бы своими руками сделали
    # файл невосстановимым там, где данные на месте.
    status = await pool.execute(
        """UPDATE tg_cloud_chunk_locs l SET status='dead'
             FROM tg_accounts a
            WHERE l.acc_id = a.id AND l.status='stored'
              AND (a.is_active = FALSE
                   OR COALESCE(a.acc_status,'active') IN ("""
        + _acc_status.sql_status_list(_acc_status.LOST_STATUSES) + """))""")
    try:
        return int(str(status).rsplit(" ", 1)[-1])
    except (ValueError, IndexError):
        return 0


async def list_degraded_files(pool, *, target: int = REPLICAS, limit: int = 500) -> list[dict]:
    """Файлы, где у какого-то куска живых реплик меньше нормы (или ноль). Отдаёт
    {file_id, owner_id} для точечного heal. Только файлы на флот-бэкенде (у кусков
    есть acc_id) — БД-бэкенд избыточности на уровне аккаунтов не имеет."""
    rows = await pool.fetch(
        """SELECT DISTINCT f.id AS file_id, f.owner_id
             FROM tg_cloud_files f
             JOIN tg_cloud_chunks c ON c.file_id = f.id
            WHERE f.status NOT IN ('deleting','uploading')
              AND EXISTS (SELECT 1 FROM tg_cloud_chunk_locs l0
                           WHERE l0.chunk_id = c.id AND l0.acc_id IS NOT NULL)
              AND (SELECT count(*) FROM tg_cloud_chunk_locs l
                    WHERE l.chunk_id = c.id AND l.status='stored') < $1
            LIMIT $2""", max(1, int(target)), max(1, int(limit)))
    return [{"file_id": int(r["file_id"]), "owner_id": int(r["owner_id"])} for r in rows]


async def file_durability(pool, file_id: int) -> dict:
    """Здоровье избыточности файла для UI/мониторинга: минимум живых реплик среди
    кусков (0 = есть недоступный кусок), всего живых локаций, норма."""
    row = await pool.fetchrow(
        """SELECT COALESCE(MIN(live),0) AS min_live, COALESCE(SUM(live),0) AS total_live,
                  count(*) AS chunks
             FROM (SELECT c.id,
                          (SELECT count(*) FROM tg_cloud_chunk_locs l
                            WHERE l.chunk_id=c.id AND l.status='stored') AS live
                     FROM tg_cloud_chunks c WHERE c.file_id=$1) q""",
        file_id)
    return {"min_live": int(row["min_live"]), "total_live": int(row["total_live"]),
            "chunks": int(row["chunks"]), "target": target_replicas()}


async def delete_file(pool, owner_id: int, file_id: int,
                      transport: ChunkTransport | None = None,
                      *, only_trashed_before=None, only_uploading: bool = False) -> bool:
    """Стереть файл навсегда.

    Сначала файл одним UPDATE помечается 'deleting', и только потом стираются
    байты: восстановление из корзины и стирание не могут выиграть оба. Оборванное
    перезапуском стирание доделывает tg_cloud_organizer.purge_expired.

    `only_trashed_before` — для чистки корзины: стереть, только если файл всё ещё
    лежит там с того же момента (его не вернули, пока очередь до него шла).
    `only_uploading` — для отмены загрузки: файл, который успел собраться, цел.
    Недогруженный файл в квоту ещё не вошёл, поэтому его размер обнуляется.
    """
    claimed = await pool.fetchval(
        "UPDATE tg_cloud_files SET status='deleting', "
        "size_bytes=CASE WHEN status='uploading' THEN 0 ELSE size_bytes END, "
        "trashed_at=COALESCE(trashed_at, now()), updated_at=now() "
        "WHERE id=$1 AND owner_id=$2 "
        "AND ($3::timestamptz IS NULL OR trashed_at <= $3) "
        "AND (NOT $4::boolean OR status='uploading') RETURNING id",
        file_id, owner_id, only_trashed_before, only_uploading)
    if not claimed:
        return False
    transport = transport or make_transport(owner_id)
    rows = await pool.fetch(
        "SELECT l.locator FROM tg_cloud_chunk_locs l "
        "JOIN tg_cloud_chunks c ON c.id=l.chunk_id WHERE c.file_id=$1", file_id)
    for r in rows:
        try:
            await _transport_for(transport, r["locator"], owner_id).delete(pool, r["locator"])
        except Exception:
            log.debug("tg_cloud: не удалён blob %s", r["locator"])
    # CASCADE по file_id снесёт tg_cloud_chunks → tg_cloud_chunk_locs.
    size = await pool.fetchval(
        "DELETE FROM tg_cloud_files WHERE id=$1 AND owner_id=$2 RETURNING size_bytes",
        file_id, owner_id)
    # Место возвращает тот, кто удалил строку: два одновременных удаления одного
    # файла иначе вычли бы его размер дважды.
    if size is None:
        return False
    await _add_used(pool, owner_id, -int(size))
    return True

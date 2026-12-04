from __future__ import annotations
import asyncio
import hashlib
import json
import logging


log = logging.getLogger(__name__)


async def bulk_tag(pool, owner_id: int, contact_ids: list, tag: str) -> dict:
    if not contact_ids or not tag:
        return {'updated': 0, 'tag': tag}
    rows = await pool.fetch(
        '''UPDATE unified_contacts
           SET tags = array_append(tags, $3), updated_at = NOW()
           WHERE owner_id=$2 AND id = ANY($1::uuid[]) AND NOT ($3 = ANY(tags))
           RETURNING 1''',
        list(contact_ids), owner_id, tag)
    return {'updated': len(rows), 'tag': tag}


async def bulk_untag(pool, owner_id: int, contact_ids: list, tag: str) -> dict:
    if not contact_ids or not tag:
        return {'updated': 0, 'tag': tag}
    # Условие «тег вообще есть» было пропущено: UPDATE проходил по каждому
    # контакту и возвращал «снято у N», даже когда снимать было нечего.
    rows = await pool.fetch(
        '''UPDATE unified_contacts
           SET tags = array_remove(tags, $3), updated_at = NOW()
           WHERE owner_id=$2 AND id = ANY($1::uuid[]) AND $3 = ANY(tags)
           RETURNING 1''',
        list(contact_ids), owner_id, tag)
    return {'updated': len(rows), 'tag': tag}


_BULK_FIELD_TYPES = {"is_favorite": "boolean", "importance_level": "integer", "user_rating": "integer"}
_BULK_FIELD_OPERATIONS = {"is_favorite": "favorite", "importance_level": "importance", "user_rating": "rating"}


async def latest_bulk_contact_results(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        """SELECT operation, completed_at, result->'updated' AS updated,
                  result->'unchanged' AS unchanged, result->'unavailable' AS unavailable
           FROM bulk_contact_receipts
           WHERE owner_id=$1 AND completed_at IS NOT NULL
                 AND result IS NOT NULL AND operation IS NOT NULL
           ORDER BY completed_at DESC, request_id DESC LIMIT 20""",
        owner_id,
    )
    return [{"operation": row["operation"], "completed_at": row["completed_at"].isoformat(),
             **{key: int(row[key]) for key in ("updated", "unchanged", "unavailable")}}
            for row in rows]



class BulkContactRequestConflict(Exception):
    """A request key already identifies a different batch."""


class BulkContactReceiptMissing(Exception):
    """No committed result exists for this read-only receipt lookup."""


async def _existing_bulk_contact_result(conn, owner_id, request_id, digest):
    row = await conn.fetchrow(
        "SELECT payload_sha256,result FROM bulk_contact_receipts WHERE owner_id=$1 AND request_id=$2",
        owner_id, request_id,
    )
    if row is None or row["result"] is None:
        raise BulkContactReceiptMissing
    if row["payload_sha256"] != digest:
        raise BulkContactRequestConflict
    result = row["result"]
    return {**(json.loads(result) if isinstance(result, str) else result), "replayed": True}


async def _bulk_contact_request(pool, owner_id, ids, column, value, request_id, receipt_only):
    if receipt_only and (request_id is None or not ids):
        raise BulkContactReceiptMissing
    if request_id is None or not ids:
        return await _bulk_set_contact_field(pool, owner_id, ids, column, value)
    canonical = sorted({str(cid).lower() for cid in ids})
    payload = json.dumps([column, value, canonical], separators=(",", ":")).encode()
    digest = hashlib.sha256(payload).hexdigest()
    if receipt_only:
        return await _existing_bulk_contact_result(pool, owner_id, request_id, digest)
    async with pool.acquire() as conn:
        async with conn.transaction():
            claimed = await conn.fetchval(
                "INSERT INTO bulk_contact_receipts(owner_id,request_id,payload_sha256) "
                "VALUES($1,$2,$3) ON CONFLICT(owner_id,request_id) DO NOTHING RETURNING request_id",
                owner_id, request_id, digest,
            )
            if claimed is None:
                return await _existing_bulk_contact_result(conn, owner_id, request_id, digest)
            result = await _bulk_set_contact_field(conn, owner_id, canonical, column, value)
            await conn.execute(
                "UPDATE bulk_contact_receipts SET result=$3::jsonb, operation=$4, completed_at=clock_timestamp() "
                "WHERE owner_id=$1 AND request_id=$2",
                owner_id, request_id, json.dumps(result), _BULK_FIELD_OPERATIONS[column],
            )
    return result


async def _bulk_set_contact_field(pool, owner_id, contact_ids, column, value) -> dict:
    # No field name is taken from the request. One statement handles the whole
    # batch. A stable lock order serializes overlapping batches so a retry with
    # the same value does not rewrite rows or inflate the changed count.
    column_type = _BULK_FIELD_TYPES[column]
    ids = list(dict.fromkeys(contact_ids))
    if not ids:
        return {"updated": 0, "unchanged": 0, "unavailable": 0}
    row = await pool.fetchrow(
        f"""WITH owned AS MATERIALIZED (
              SELECT id, {column} FROM unified_contacts
              WHERE owner_id=$2 AND id=ANY($1::uuid[])
              ORDER BY id FOR NO KEY UPDATE
            ), changed AS (
              UPDATE unified_contacts AS c SET {column}=$3::{column_type}, updated_at=NOW()
              FROM owned
              WHERE c.id=owned.id AND c.owner_id=$2
                AND owned.{column} IS DISTINCT FROM $3::{column_type}
              RETURNING c.id
            )
            SELECT (SELECT count(*) FROM changed) AS updated,
                   (SELECT count(*) FROM owned) AS owned""",
        ids, owner_id, value,
    )
    updated = int(row["updated"])
    owned = int(row["owned"])
    return {"updated": updated, "unchanged": owned - updated, "unavailable": len(ids) - owned}


async def bulk_set_favorite(pool, owner_id: int, contact_ids: list, is_favorite: bool, *, request_id=None, receipt_only=False) -> dict:
    return await _bulk_contact_request(pool, owner_id, contact_ids, "is_favorite", is_favorite, request_id, receipt_only)


async def bulk_delete(pool, owner_id: int, contact_ids: list) -> dict:
    if not contact_ids:
        return {'deleted': 0}
    placeholders = ','.join([f'${i+2}' for i in range(len(contact_ids))])
    params = [owner_id] + contact_ids
    result = await pool.execute(
        f'DELETE FROM unified_contacts WHERE owner_id=$1 AND id IN ({placeholders})', *params)
    return {'deleted': int(result.split()[-1]) if result.startswith('DELETE') else 0}


# ── Личные/исключённые контакты (не идут в рабочие сегменты) ──────────────────
async def set_excluded(pool, owner_id: int, contact_ids: list, excluded: bool) -> dict:
    """Пометить/снять пометку «личный» (excluded). Помеченные не попадают в
    рабочие срезы (рассылки/инвайты по сегменту), но видны в общем списке."""
    if not contact_ids:
        return {'updated': 0}
    total = 0
    for i in range(0, len(contact_ids), 500):
        chunk = contact_ids[i:i + 500]
        placeholders = ','.join(f'${j + 3}' for j in range(len(chunk)))
        ts = 'NOW()' if excluded else 'NULL'
        result = await pool.execute(
            f'UPDATE unified_contacts SET excluded=$1, excluded_at={ts}, updated_at=NOW() '
            f'WHERE owner_id=$2 AND id IN ({placeholders})',
            bool(excluded), owner_id, *chunk)
        total += int(result.split()[-1]) if result.startswith('UPDATE') else 0
    return {'updated': total}


# ── Резолвер по фильтру (страна из номера / тег / аккаунт-источник) ────────────
async def resolve_filter_ids(pool, owner_id: int, *, country: str | None = None,
                             tag: str | None = None,
                             account_id: int | None = None) -> list:
    """id контактов владельца под фильтр. country — ISO-код (из префикса номера,
    через account_manager.country_code_from_phone); tag — тег; account_id —
    аккаунт-источник. Пустой фильтр → пустой список (не даём удалить всё случайно)."""
    if not any([country, tag, account_id]):
        return []
    conds = ['owner_id = $1']
    params = [owner_id]
    idx = 2
    if tag:
        conds.append(f'${idx} = ANY(tags)'); params.append(tag); idx += 1
    if account_id:
        conds.append(f'EXISTS (SELECT 1 FROM contact_sources cs '
                     f'WHERE cs.contact_id = unified_contacts.id AND cs.account_id = ${idx})')
        params.append(int(account_id)); idx += 1
    rows = await pool.fetch(
        f'SELECT id, phones FROM unified_contacts WHERE {" AND ".join(conds)}', *params)
    if not country:
        return [str(r['id']) for r in rows]
    # Страна по номеру — разбор каждого телефона в Python; на десятках тысяч
    # контактов это сотни миллисекунд, поэтому в потоке, а не в цикле событий.
    # Импорт — здесь, а не в потоке: первый импорт модуля из потока держал
    # бы общий замок импорта.
    from services.account_manager import country_code_from_phone
    return await asyncio.to_thread(
        _ids_in_country, [(r['id'], r['phones']) for r in rows], country,
        country_code_from_phone)


def _ids_in_country(rows: list, country: str, country_code_from_phone) -> list:
    want = country.strip().upper()
    out = []
    for cid, phones in rows:
        if isinstance(phones, str):
            try:
                phones = json.loads(phones or '[]')
            except (json.JSONDecodeError, TypeError):
                phones = []
        isos = {country_code_from_phone(p) for p in (phones or [])}
        if want in {c for c in isos if c}:
            out.append(str(cid))
    return out


async def count_by_filter(pool, owner_id: int, *, country: str | None = None,
                          tag: str | None = None, account_id: int | None = None) -> int:
    return len(await resolve_filter_ids(pool, owner_id, country=country, tag=tag,
                                        account_id=account_id))


async def exclude_by_filter(pool, owner_id: int, *, excluded: bool = True,
                            country: str | None = None, tag: str | None = None,
                            account_id: int | None = None) -> dict:
    ids = await resolve_filter_ids(pool, owner_id, country=country, tag=tag,
                                   account_id=account_id)
    return await set_excluded(pool, owner_id, ids, excluded)


async def delete_by_filter(pool, owner_id: int, *, country: str | None = None,
                           tag: str | None = None, account_id: int | None = None) -> dict:
    """Массовое удаление контактов под фильтр (страна/тег/источник). Пустой
    фильтр ничего не удаляет — защита от «снёс всё»."""
    ids = await resolve_filter_ids(pool, owner_id, country=country, tag=tag,
                                   account_id=account_id)
    total = 0
    for i in range(0, len(ids), 500):
        total += (await bulk_delete(pool, owner_id, ids[i:i + 500]))['deleted']
    return {'deleted': total}


async def bulk_add_to_group(pool, owner_id: int, contact_ids: list, group_id: int) -> dict:
    # Владельца проверяет САМ запрос: и группа, и контакты должны быть хозяйскими.
    # Раньше owner_id принимали и не использовали — по чужому id группы можно
    # было набить чужую группу своими контактами.
    if not contact_ids:
        return {'added': 0}
    rows = await pool.fetch(
        '''INSERT INTO contact_group_members (group_id, contact_id)
           SELECT g.id, c.id
           FROM contact_groups g
           JOIN unified_contacts c ON c.owner_id = g.owner_id
           WHERE g.id = $1 AND g.owner_id = $2 AND c.id = ANY($3::uuid[])
           ON CONFLICT DO NOTHING
           RETURNING 1''',
        group_id, owner_id, list(contact_ids))
    # Считаем добавленные строки, а не попытки: повтор честно покажет 0.
    return {'added': len(rows)}


async def bulk_remove_from_group(pool, owner_id: int, contact_ids: list, group_id: int) -> dict:
    if not contact_ids:
        return {'removed': 0}
    rows = await pool.fetch(
        '''DELETE FROM contact_group_members m
           USING contact_groups g
           WHERE m.group_id = g.id AND g.id = $1 AND g.owner_id = $2
                 AND m.contact_id = ANY($3::uuid[])
           RETURNING 1''',
        group_id, owner_id, list(contact_ids))
    return {'removed': len(rows)}


async def create_group(pool, owner_id: int, name: str, color: str = None) -> int:
    group_id = await pool.fetchval(
        'INSERT INTO contact_groups (owner_id, name, color) VALUES ($1,$2,$3) RETURNING id',
        owner_id, name, color)
    return group_id


async def update_group(pool, group_id: int, owner_id: int, name: str = None, color: str = None) -> bool:
    sets = []
    params = []
    idx = 1
    if name is not None:
        sets.append(f'name = ${idx}')
        params.append(name)
        idx += 1
    if color is not None:
        sets.append(f'color = ${idx}')
        params.append(color)
        idx += 1
    if not sets:
        return False
    params.extend([group_id, owner_id])
    result = await pool.execute(
        f'UPDATE contact_groups SET {", ".join(sets)} WHERE id=${idx} AND owner_id=${idx+1}',
        *params)
    return result != 'UPDATE 0'


async def delete_group(pool, group_id: int, owner_id: int) -> bool:
    # Состав удаляем ТОЛЬКО у своей группы. Раньше первый DELETE шёл без
    # проверки владельца — чужую группу можно было опустошить по одному id.
    result = await pool.execute(
        '''DELETE FROM contact_groups WHERE id=$1 AND owner_id=$2''',
        group_id, owner_id)
    return result != 'DELETE 0'


async def bulk_merge(pool, owner_id: int, pairs: list) -> dict:
    from services.contacts_hub import merge_engine as _merge_engine
    merged = 0
    skipped = 0
    absorbed_log: list = []
    # Цепочки дублей сливаются ЦЕЛИКОМ. Экран присылает пары, а дубль бывает
    # и из трёх записей: (А,Б) по телефону и (Б,В) по почте. Раньше вторая
    # пара шла после того, как Б уже поглощён А, — absorb_contact не находил
    # Б, пара считалась «пропущенной», и В оставался дублем: владелец жал
    # «Объединить надёжные» второй, третий раз. Теперь поглощённая запись
    # помнит, куда ушла, и пара (Б,В) становится парой (А,В).
    went_to: dict = {}

    def _alive(cid):
        seen = set()
        while cid in went_to and cid not in seen:
            seen.add(cid)
            cid = went_to[cid]
        return cid

    conn = await pool.acquire()
    try:
        for pair in pairs:
            raw_p = str(pair.get('primary_id') or '')
            raw_s = str(pair.get('secondary_id') or '')
            primary_id, secondary_id = _alive(raw_p), _alive(raw_s)
            if not primary_id or not secondary_id or raw_p == raw_s:
                skipped += 1
                continue
            if primary_id == secondary_id:
                # обе записи уже в одном контакте — пара закрыта цепочкой
                continue
            # Пакетное слияние идёт тем же путём, что и одиночное: перенос
            # полей, версия основного и только потом удаление второго. Своя
            # копия этого кода здесь уже была — и была той же ошибкой, что в
            # merge_engine: перецепляла источники и удаляла контакт, не
            # перенося ни одного поля, только сразу по многим парам.
            # Владение ОБОИМИ контактами проверяет absorb_contact — ДО того,
            # как тронет contact_sources/contact_history (межарендный IDOR,
            # см. AUDIT_LEDGER); чужая пара возвращает None и считается
            # пропущенной.
            absorbed = await _merge_engine.absorb_contact(
                conn, primary_id, secondary_id, owner_id)
            if 'error' in absorbed:
                skipped += 1
                continue
            absorbed_log.append((primary_id, secondary_id, absorbed))
            went_to[secondary_id] = primary_id
            merged += 1
    finally:
        await pool.release(conn)
    for _pid, _sid, _abs in absorbed_log:
        await _merge_engine._version_after_merge(pool, _pid, owner_id, _abs, _sid)
    return {'merged': merged, 'skipped': skipped}


# bulk_export удалён: он только выбирал формат и звал export_engine, то есть
# был вторым входом в ту же выгрузку. Единственный вход — ручка
# GET /api/miniapp/uch/export/{fmt}, она же обслуживает «весь хаб», «текущий
# срез» и «выбранные».


async def bulk_add_tags(pool, owner_id: int, contact_ids: list, tags: list) -> dict:
    updated = 0
    for cid in contact_ids:
        for tag in tags:
            result = await pool.execute(
                '''UPDATE unified_contacts SET tags = array_append(
                    CASE WHEN $3 = ANY(tags) THEN tags ELSE tags END, $3),
                   updated_at = NOW()
                   WHERE id=$1 AND owner_id=$2 AND NOT ($3 = ANY(tags))''',
                cid, owner_id, tag)
            if result == 'UPDATE 1':
                updated += 1
    return {'updated': updated}


async def bulk_remove_tags(pool, owner_id: int, contact_ids: list, tags: list) -> dict:
    updated = 0
    for cid in contact_ids:
        for tag in tags:
            result = await pool.execute(
                'UPDATE unified_contacts SET tags = array_remove(tags, $3), updated_at=NOW() WHERE id=$1 AND owner_id=$2',
                cid, owner_id, tag)
            if result == 'UPDATE 1':
                updated += 1
    return {'updated': updated}


async def bulk_set_importance(pool, owner_id: int, contact_ids: list, level: int, *, request_id=None, receipt_only=False) -> dict:
    return await _bulk_contact_request(pool, owner_id, contact_ids, "importance_level", int(level or 0), request_id, receipt_only)


async def bulk_set_rating(pool, owner_id: int, contact_ids: list, rating: float, *, request_id=None, receipt_only=False) -> dict:
    value = int(round(float(rating or 0)))
    return await _bulk_contact_request(pool, owner_id, contact_ids, "user_rating", value, request_id, receipt_only)

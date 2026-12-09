from __future__ import annotations
import hashlib
import json
import logging
from typing import Optional

import asyncpg

# Поля, которые версия обязана нести: ровно те, что владелец правит и что
# умеет вернуть откат. Список лежал в трёх местах — у правки, у откатчика и у
# сборки снимка, — значит поле, добавленное в одно, молча терялось в
# остальных. Канонический список один и живёт в репозитории.
from services.contacts_hub.repository import (
    EDITABLE_FIELDS as RESTORABLE_FIELDS, coerce_date)

log = logging.getLogger(__name__)

def snapshot_of(contact: dict) -> dict:
    """Снимок контакта для версии: только восстановимые поля, только JSON-безопасно.

    Полная строка не годится: created_at/updated_at/birthday приходят из базы
    как datetime/date, а снимок уходит в json.dumps — он на них падает, и
    версия не создалась бы вовсе (а правка контакта при этом прошла).
    """
    import datetime as _dt

    out: dict = {}
    for field in RESTORABLE_FIELDS:
        if field not in contact:
            continue
        value = contact[field]
        if isinstance(value, (_dt.date, _dt.datetime)):
            value = value.isoformat()
        out[field] = value
    return out


# Подписи полей для владельца. `change_summary` печатается прямо на экране
# «Версии» — и печаталась именами столбцов: «first_name, last_name, phones».
FIELD_LABELS = {
    'first_name': 'имя',
    'last_name': 'фамилия',
    'username': 'имя в Telegram',
    'display_name': 'отображаемое имя',
    'phones': 'телефоны',
    'emails': 'почта',
    'company': 'компания',
    'position': 'должность',
    'websites': 'сайты',
    'addresses': 'адреса',
    'birthday': 'день рождения',
    'notes': 'заметки',
    'tags': 'теги',
    'color_label': 'цветная метка',
    'is_favorite': 'избранное',
    'is_premium': 'премиум',
    'importance_level': 'важность',
    'user_rating': 'оценка',
    'custom_fields': 'свои поля',
    # Поля личности, которые переносит слияние (merge_engine._absorb_identity).
    # В правке с экрана их нет, но предпросмотр слияния обязан их назвать.
    'telegram_user_id': 'аккаунт Telegram (ID)',
    'patronymic': 'отчество',
    'gender': 'пол',
    'registered_estimate': 'дата регистрации (оценка)',
    'is_mutual': 'взаимный контакт',
    'is_verified': 'подтверждён',
    'excluded': 'не писать (исключён из рассылок)',
    'last_seen_at': 'был в сети',
    'last_active_at': 'последняя активность',
    'discovered_at': 'впервые найден',
}

_JSONB = ('phones', 'emails', 'websites', 'addresses', 'custom_fields')


def _norm(field: str, value):
    """Значение в виде, в котором его можно сравнивать со вторым таким же.

    Снимок приходит из базы, правка — с экрана, и одно и то же значение
    выглядит в них по-разному: jsonb отдаётся строкой, пустое поле бывает
    NULL, пустой строкой и пустым списком, дата — то `date`, то ISO-строкой.
    Без приведения «изменённым» оказывалось КАЖДОЕ поле.
    """
    if field in _JSONB and isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if value is None or value == '' or value == [] or value == {}:
        return None
    if field == 'birthday':
        return str(value)[:10]
    return value


def changed_against(snapshot: dict, updates: dict) -> list:
    """Поля, которые правка РЕАЛЬНО меняет.

    Экран отправляет карточку целиком, поэтому «всё, что пришло» — это всегда
    все поля: версия подписывалась перечислением всей карточки и утверждала,
    что изменились телефоны, которых владелец не касался.
    """
    return [f for f in RESTORABLE_FIELDS
            if f in updates and _norm(f, updates[f]) != _norm(f, snapshot.get(f))]


def summary_of(fields) -> Optional[str]:
    """Подпись версии по-русски: её читает владелец, а не разработчик."""
    if not fields:
        return None
    return ', '.join(FIELD_LABELS.get(f, f) for f in fields)


async def _insert_version(conn, contact_id: str, owner_id: int, snapshot: dict,
                          changed_fields, changed_by: str, change_summary) -> int:
    """Allocate the next number while holding the contact row lock."""
    number = await conn.fetchval(
        'SELECT COALESCE(MAX(version_num), 0) FROM contact_versions WHERE contact_id=$1',
        contact_id)
    return await conn.fetchval(
        """INSERT INTO contact_versions (contact_id, owner_id, version_num, snapshot,
            changed_fields, changed_by, change_summary)
           VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING id""",
        contact_id, owner_id, number + 1, json.dumps(snapshot),
        changed_fields or [], changed_by, change_summary)


async def create_version(pool, contact_id: str, owner_id: int, snapshot: dict,
                         changed_fields: list = None, changed_by: str = 'sync',
                         change_summary: str = None) -> int:
    async with pool.acquire() as conn, conn.transaction():
        contact = await conn.fetchval(
            'SELECT 1 FROM unified_contacts WHERE id=$1 AND owner_id=$2 FOR UPDATE',
            contact_id, owner_id)
        if not contact:
            raise ValueError("Контакт не найден")
        return await _insert_version(conn, contact_id, owner_id, snapshot,
                                     changed_fields, changed_by, change_summary)


async def get_versions(pool, contact_id: str, owner_id: int, limit: int = 50) -> list:
    rows = await pool.fetch(
        '''SELECT id, version_num, changed_fields, changed_by, change_summary, created_at
           FROM contact_versions WHERE contact_id=$1 AND owner_id=$2
           ORDER BY version_num DESC LIMIT $3''',
        contact_id, owner_id, limit)
    return [dict(r) for r in rows]


async def get_version_detail(pool, version_id: int, owner_id: int) -> Optional[dict]:
    row = await pool.fetchrow(
        'SELECT * FROM contact_versions WHERE id=$1 AND owner_id=$2', version_id, owner_id)
    if not row:
        return None
    d = dict(row)
    if isinstance(d.get('snapshot'), str):
        d['snapshot'] = json.loads(d['snapshot'])
    return d


class RollbackPreviewChanged(Exception):
    """Current fields differ from the last preview confirmed by the owner."""


async def _rollback_basis(conn, contact_id: str, owner_id: int, version_num: int, *, lock=False):
    sql = """SELECT c.*, v.id AS restore_version_id, v.snapshot
               FROM unified_contacts c JOIN contact_versions v
                 ON v.contact_id=c.id AND v.owner_id=c.owner_id
              WHERE c.id=$1 AND c.owner_id=$2 AND v.version_num=$3"""
    if lock:
        sql += " FOR UPDATE OF c"
    return await conn.fetchrow(sql, contact_id, owner_id, version_num)


def _rollback_revision(row, before: dict) -> str:
    basis = [row.get("restore_version_id"), row.get("updated_at"), before]
    encoded = json.dumps(basis, sort_keys=True, default=str, separators=(",", ":")).encode()
    return '"' + hashlib.sha256(encoded).hexdigest() + '"'


async def rollback_preview(pool, contact_id: str, owner_id: int,
                           version_num: int) -> Optional[dict]:
    """Preview the exact fields that this restore will change."""
    row = await _rollback_basis(pool, contact_id, owner_id, version_num)
    if not row:
        return None
    snapshot = row['snapshot']
    if isinstance(snapshot, str):
        snapshot = json.loads(snapshot)
    before = snapshot_of(dict(row))
    changes = [{
        'field': field, 'label': FIELD_LABELS.get(field, field),
        'from': before.get(field), 'to': snapshot[field],
    } for field in changed_against(before, snapshot)]
    return {'version_num': version_num, 'changes': changes, 'total': len(changes),
            'rollback_revision': _rollback_revision(row, before)}


async def rollback_to_version(pool, contact_id: str, owner_id: int, version_num: int, *,
                              expected_revision: str | None = None) -> bool:
    """Restore and save the replaced state together, or change neither."""
    async with pool.acquire() as conn, conn.transaction():
        row = await _rollback_basis(conn, contact_id, owner_id, version_num, lock=True)
        if not row:
            return False
        snapshot = row['snapshot']
        if isinstance(snapshot, str):
            snapshot = json.loads(snapshot)
        before = snapshot_of(dict(row))
        if expected_revision is not None and _rollback_revision(row, before) != expected_revision:
            raise RollbackPreviewChanged()
        changed = changed_against(before, snapshot)
        if not changed:
            return True
        sets, params = [], []
        for field in RESTORABLE_FIELDS:
            if field not in changed:
                continue
            val = snapshot[field]
            idx = len(params) + 1
            if field == 'birthday':
                val = coerce_date(val)
            if field in _JSONB:
                sets.append(f'{field} = ${idx}::jsonb')
                if not isinstance(val, str):
                    val = json.dumps(val)
            elif field == 'tags':
                sets.append(f'{field} = ${idx}::text[]')
            else:
                sets.append(f'{field} = ${idx}')
            params.append(val)
        idx = len(params) + 1
        sets.append("updated_at = GREATEST(clock_timestamp(), updated_at + interval '1 microsecond')")
        await conn.execute(
            f'UPDATE unified_contacts SET {", ".join(sets)} WHERE id=${idx} AND owner_id=${idx+1}',
            *params, contact_id, owner_id)
        await _insert_version(conn, contact_id, owner_id, before, changed,
                              'rollback', f'Откат к v{version_num}')
        return True


async def get_contact_snapshot(pool, contact_id: str) -> dict:
    row = await pool.fetchrow('SELECT * FROM unified_contacts WHERE id=$1', contact_id)
    if not row:
        return {}
    d = dict(row)
    for k in ('phones', 'emails', 'websites', 'addresses', 'custom_fields', 'digital_footprint'):
        if isinstance(d.get(k), str):
            try:
                d[k] = json.loads(d[k])
            except (json.JSONDecodeError, TypeError):
                pass
    return d


# УДАЛЕНО: create_version_with_snapshot — обёртка над get_contact_snapshot +
# create_version без ни одного вызова. Версии пишет правка карточки
# (uch_contact_update), и снимок она берёт сама.

async def get_version_diff(pool, contact_id: str, owner_id: int,
                           version_num: int) -> Optional[dict]:
    ver = await pool.fetchrow(
        'SELECT version_num, snapshot, created_at FROM contact_versions '
        'WHERE contact_id=$1 AND owner_id=$2 AND version_num=$3',
        contact_id, owner_id, version_num)
    if not ver:
        return None
    snap_current = json.loads(ver['snapshot']) if isinstance(ver['snapshot'], str) else ver['snapshot']
    prev_ver = await pool.fetchrow(
        'SELECT snapshot FROM contact_versions '
        'WHERE contact_id=$1 AND owner_id=$2 AND version_num=$3',
        contact_id, owner_id, version_num - 1)
    if prev_ver:
        snap_prev = json.loads(prev_ver['snapshot']) if isinstance(prev_ver['snapshot'], str) else prev_ver['snapshot']
    else:
        snap_prev = await get_contact_snapshot(pool, contact_id)
    if not snap_prev:
        return {'version_num': version_num, 'changes': [], 'total_changes': 0}
    all_keys = set(snap_current.keys()) | set(snap_prev.keys())
    changes = []
    for key in sorted(all_keys):
        val_prev = snap_prev.get(key)
        val_curr = snap_current.get(key)
        if json.dumps(val_prev, sort_keys=True, default=str) != json.dumps(val_curr, sort_keys=True, default=str):
            changes.append({'field': key, 'from': val_prev, 'to': val_curr})
    return {
        'version_num': version_num,
        'base_version': version_num - 1 if prev_ver else 'current',
        'created_at': ver['created_at'].isoformat() if ver['created_at'] else None,
        'changes': changes,
        'total_changes': len(changes)
    }

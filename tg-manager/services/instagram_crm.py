"""CRM Instagram: фильтры, последующие контакты, журнал, пакетные правки и CSV.

Импорт добавляет только новые карточки. Данные и запрет отправки существующего
контакта не меняются от загрузки файла. Ни одна функция не отправляет сообщения.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import UTC, datetime
from urllib.parse import quote

from services import instagram as ig
from services.security import safe_csv_writer

PRIORITIES = ("low", "normal", "high")
_SELECT = """SELECT t.*,a.username AS account_username,a.kind,a.status AS account_status,
    to_jsonb(a)->>'token_expires_at' AS token_expires_at
    FROM instagram_threads t JOIN instagram_accounts a ON a.id=t.account_id AND a.owner_id=t.owner_id"""
_DUE = "(t.followup_at<=now() AND t.stage NOT IN ('won','lost'))"
_CSV_HEADERS = ("username", "name", "tags", "note", "stage")
_CSV_METADATA_HEADERS = ("account", "opted_out", "followup_at", "priority")
MAX_IMPORT_ROWS = 500
MAX_EXPORT_ROWS = 5000
MAX_SAVED_SEGMENTS = 100


def _id(value, label="Запись"):
    if (isinstance(value, bool) or not isinstance(value, (int, str)) or len(str(value)) > 19
            or not str(value).isascii() or not str(value).isdigit()):
        raise ig.InstagramError(f"{label}: неверный номер.")
    result = int(value)
    if not 0 < result < 2**63:
        raise ig.InstagramError(f"{label}: неверный номер.")
    return result


def _text(value, maximum, label):
    if not isinstance(value, str) or len(value) > maximum:
        raise ig.InstagramError(f"{label}: допустимо до {maximum} знаков.")
    if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ig.InstagramError(f"{label}: удалите недопустимые символы.")
    return value.strip()


def _tags(value):
    if not isinstance(value, list) or len(value) > 20:
        raise ig.InstagramError("Допустимо до 20 тегов.")
    result = []
    for item in value:
        tag = _text(item, 50, "Тег")
        if tag and tag not in result:
            result.append(tag)
    return result


def _ids(values, maximum=100):
    if not isinstance(values, list) or not 1 <= len(values) <= maximum:
        raise ig.InstagramError(f"Выберите от 1 до {maximum} контактов.")
    return sorted({_id(value, "Контакт") for value in values})


def _date(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ig.InstagramError("Дата следующего контакта должна быть строкой с часовым поясом.")
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        raise ig.InstagramError("Неверная дата следующего контакта.") from None
    if result.tzinfo is None or result.utcoffset() is None:
        raise ig.InstagramError("Укажите часовой пояс даты следующего контакта.")
    try:
        return result.astimezone(UTC)
    except (OverflowError, ValueError):
        raise ig.InstagramError("Дата следующего контакта выходит за допустимый диапазон.") from None


def _serialize(row):
    result = {key: value.isoformat() if isinstance(value, datetime) else value for key, value in dict(row).items()}
    result["can_reply"], result["reply_reason"] = ig.reply_eligibility(dict(row))
    username = result.get("peer_username") or ""
    result["profile_url"] = "https://www.instagram.com/" + quote(username) + "/" if username else ""
    return result


def _filters(owner_id, *, account_id=None, stage=None, tag=None, unread=None,
             opted_out=None, overdue=None, search="", priority=None):
    clauses, args = ["t.owner_id=$1"], [_id(owner_id, "Владелец")]

    def add(sql, value):
        args.append(value)
        clauses.append(sql.format(n=len(args)))

    if account_id is not None:
        add("t.account_id=${n}", _id(account_id, "Аккаунт"))
    if stage is not None:
        if stage not in ig.STAGES:
            raise ig.InstagramError("Неизвестный этап CRM.")
        add("t.stage=${n}", stage)
    if priority is not None:
        if priority not in PRIORITIES:
            raise ig.InstagramError("Неизвестный приоритет.")
        add("t.priority=${n}", priority)
    if tag is not None:
        add("${n}::text=ANY(t.tags)", _text(tag, 50, "Тег"))
    for value, positive, negative in (
        (unread, "t.unread>0", "t.unread=0"),
        (opted_out, "t.opted_out", "NOT t.opted_out"),
        (overdue, _DUE, f"NOT COALESCE({_DUE},FALSE)"),
    ):
        if value is not None:
            if not isinstance(value, bool):
                raise ig.InstagramError("Фильтр должен быть да или нет.")
            clauses.append(positive if value else negative)
    search = _text(search, 200, "Поиск")
    if search:
        add("strpos(lower(t.peer_username || ' ' || t.peer_name || ' ' || t.note),lower(${n}))>0", search)
    return " AND ".join(clauses), args


async def _stats(conn, where, args):
    row = await conn.fetchrow("SELECT count(*) AS total,count(*) FILTER(WHERE t.unread>0) AS unread,"
                              f"count(*) FILTER(WHERE {_DUE}) AS due FROM instagram_threads t WHERE " + where, *args)
    stages = await conn.fetch("SELECT t.stage,count(*) AS count FROM instagram_threads t WHERE " + where + " GROUP BY t.stage", *args)
    return {"total": row["total"], "unread": row["unread"], "due": row["due"],
            "by_stage": {stage: next((r["count"] for r in stages if r["stage"] == stage), 0) for stage in ig.STAGES}}


async def list_contacts(pool, owner_id, *, offset=0, limit=50, **filters):
    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 1_000_000:
        raise ig.InstagramError("Неверная страница контактов.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ig.InstagramError("На странице допустимо от 1 до 100 контактов.")
    where, args = _filters(owner_id, **filters)
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        stats = await _stats(conn, where, args)
        rows = await conn.fetch(_SELECT + " WHERE " + where +
                                f" ORDER BY t.last_at DESC,t.id DESC LIMIT ${len(args)+1} OFFSET ${len(args)+2}", *args, limit, offset)
    total = stats["total"]
    return {"threads": [_serialize(row) for row in rows], "total": total,
            "offset": offset, "limit": limit,
            "next_offset": offset + len(rows) if offset + len(rows) < total else None,
            "stats": stats}


async def stats(pool, owner_id, **filters):
    where, args = _filters(owner_id, **filters)
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        return await _stats(conn, where, args)


async def update_contact(pool, owner_id, thread_id, fields):
    if not isinstance(fields, dict):
        raise ig.InstagramError("Ожидаются поля карточки контакта.")
    allowed = {"stage", "tags", "note", "opted_out", "followup_at", "priority", "peer_name"}
    if not fields or set(fields) - allowed:
        raise ig.InstagramError("Выберите допустимые поля карточки контакта.")
    clean = {}
    for key, value in fields.items():
        if key == "stage" and value not in ig.STAGES:
            raise ig.InstagramError("Неизвестный этап CRM.")
        if key == "priority" and value not in PRIORITIES:
            raise ig.InstagramError("Неизвестный приоритет.")
        if key == "opted_out" and not isinstance(value, bool):
            raise ig.InstagramError("Признак исключения должен быть да или нет.")
        if key == "tags":
            value = _tags(value)
        if key == "note":
            value = _text(value, 10000, "Заметка")
        if key == "peer_name":
            value = _text(value, 200, "Имя")
        if key == "followup_at":
            value = _date(value)
        clean[key] = value
    args = [_id(owner_id), _id(thread_id)]
    assignments = []
    for key, value in clean.items():
        args.append(value)
        assignments.append(f"{key}=${len(args)}")
    async with pool.acquire() as conn, conn.transaction():
        found = await conn.fetchval("UPDATE instagram_threads SET " + ",".join(assignments) +
                                    " WHERE owner_id=$1 AND id=$2 RETURNING id", *args)
        if not found:
            raise ig.InstagramError("Контакт не найден.", 404)
        row = await conn.fetchrow(_SELECT + " WHERE t.owner_id=$1 AND t.id=$2", int(owner_id), int(thread_id))
    return _serialize(row)


async def activity(pool, owner_id, thread_id, *, before_id=None, limit=50):
    await ig.get_thread(pool, owner_id, thread_id)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ig.InstagramError("На странице допустимо от 1 до 100 событий.")
    rows = await pool.fetch("""SELECT id,actor_id,changes,created_at FROM instagram_crm_activity
        WHERE owner_id=$1 AND thread_id=$2 AND ($3::bigint IS NULL OR id<$3)
        ORDER BY id DESC LIMIT $4""", _id(owner_id), _id(thread_id),
                            _id(before_id) if before_id is not None else None, limit + 1)
    result = []
    for row in rows[:limit]:
        event = dict(row)
        event["created_at"] = event["created_at"].isoformat()
        if isinstance(event["changes"], str):
            event["changes"] = json.loads(event["changes"])
        result.append(event)
    return {"activities": result, "next_before_id": result[-1]["id"] if len(rows) > limit else None}


async def bulk_update(pool, owner_id, thread_ids, action, value):
    ids = _ids(thread_ids)
    if action == "stage":
        if value not in ig.STAGES:
            raise ig.InstagramError("Неизвестный этап CRM.")
    elif action in ("add_tag", "remove_tag"):
        value = _text(value, 50, "Тег")
        if not value:
            raise ig.InstagramError("Введите тег.")
    elif action == "optout":
        if not isinstance(value, bool):
            raise ig.InstagramError("Признак исключения должен быть да или нет.")
    else:
        raise ig.InstagramError("Неизвестное пакетное действие CRM.")
    updated, unchanged = [], []
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch("SELECT id,stage,tags,opted_out FROM instagram_threads WHERE owner_id=$1 AND id=ANY($2::bigint[]) ORDER BY id FOR UPDATE", _id(owner_id), ids)
        for row in rows:
            field = {"stage": "stage", "add_tag": "tags", "remove_tag": "tags", "optout": "opted_out"}[action]
            new_value = value
            if action == "add_tag":
                new_value = _tags(list(row["tags"]) + ([] if value in row["tags"] else [value]))
            elif action == "remove_tag":
                new_value = [tag for tag in row["tags"] if tag != value]
            if row[field] == new_value:
                unchanged.append(row["id"])
                continue
            await conn.execute(f"UPDATE instagram_threads SET {field}=$3 WHERE owner_id=$1 AND id=$2", int(owner_id), row["id"], new_value)
            updated.append(row["id"])
    found = {row["id"] for row in rows}
    missing = [thread_id for thread_id in ids if thread_id not in found]
    return {"updated": len(updated), "unchanged": len(unchanged), "not_found": len(missing),
            "ids": updated, "unchanged_ids": unchanged, "not_found_ids": missing}


async def _account(conn, owner_id, account_id):
    row = await conn.fetchrow("SELECT id,status,username FROM instagram_accounts WHERE owner_id=$1 AND id=$2", _id(owner_id), _id(account_id))
    if not row:
        raise ig.InstagramError("Аккаунт не найден.", 404)
    if row["status"] != "active":
        raise ig.InstagramError("Для импорта подключите аккаунт заново.", 409)
    return row


def _parse_csv(text):
    if not isinstance(text, str):
        raise ig.InstagramError("CSV должен быть текстом размером до 1 МБ.")
    try:
        byte_count = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise ig.InstagramError("CSV содержит недопустимые символы. Сохраните файл в UTF-8.") from None
    if byte_count > 1_000_000:
        raise ig.InstagramError("CSV должен быть текстом размером до 1 МБ.")
    text = text.lstrip("\ufeff")
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        headers = reader.fieldnames or []
        if "username" not in headers or len(headers) != len(set(headers)) or set(headers) - {*_CSV_HEADERS, *_CSV_METADATA_HEADERS}:
            raise ig.InstagramError("CSV: нужен столбец username; доступны name,tags,note,stage,account,opted_out,followup_at,priority.")
        rows, errors, seen, duplicates, total = [], [], set(), 0, 0
        for line, raw in enumerate(reader, 2):
            total += 1
            if total > MAX_IMPORT_ROWS:
                raise ig.InstagramError("За один импорт допустимо до 500 строк CSV.")
            try:
                if None in raw or any(value is None for value in raw.values()):
                    raise ig.InstagramError("Число значений не совпадает с заголовком CSV.")
                username = ig._username(raw["username"])
                name = _text(raw.get("name", ""), 200, "Имя")
                tags = _tags([v.strip() for v in (raw.get("tags") or "").split(";") if v.strip()])
                note = _text(raw.get("note", ""), 10000, "Заметка")
                stage = (raw.get("stage") or "").strip() or "lead"
                if stage not in ig.STAGES:
                    raise ig.InstagramError("Неизвестный этап CRM.")
                raw_optout = (raw.get("opted_out") or "").strip().lower()
                if raw_optout not in ("", "true", "false", "1", "0"):
                    raise ig.InstagramError("В CSV opted_out должен быть true или false.")
                followup_at = _date((raw.get("followup_at") or "").strip())
                priority = (raw.get("priority") or "").strip() or "normal"
                if priority not in PRIORITIES:
                    raise ig.InstagramError("Неизвестный приоритет.")
                source_account = (raw.get("account") or "").strip()
                if source_account:
                    source_account = ig._username(source_account)
                if username in seen:
                    duplicates += 1
                    continue
                seen.add(username)
                rows.append({"line": line, "username": username, "name": name, "tags": tags,
                             "note": note, "stage": stage, "source_account": source_account,
                             "opted_out": raw_optout in ("true", "1"), "priority": priority,
                             "followup_at": followup_at.isoformat() if followup_at else None})
            except ig.InstagramError as exc:
                errors.append({"line": line, "error": exc.message})
        if not total:
            raise ig.InstagramError("В CSV нет контактов.")
        return rows, errors, duplicates, total
    except csv.Error:
        raise ig.InstagramError("Не удалось прочитать CSV: проверьте кавычки и разделители.") from None


def _preview_hash(owner_id, account_id, text):
    return hashlib.sha256(f"instagram-csv-v1:{owner_id}:{account_id}:".encode() + text.encode("utf-8")).hexdigest()


def _validate_source_accounts(rows, account):
    if any(row["source_account"] and row["source_account"] != account["username"] for row in rows):
        raise ig.InstagramError("CSV содержит контакты другого аккаунта. Выберите соответствующий аккаунт или разделите файл.", 409)


async def preview_import(pool, owner_id, account_id, text):
    account_id = _id(account_id, "Аккаунт")
    account = await _account(pool, owner_id, account_id)
    rows, errors, duplicates, total = _parse_csv(text)
    _validate_source_accounts(rows, account)
    existing = await pool.fetch("SELECT lower(peer_username) AS username FROM instagram_threads WHERE owner_id=$1 AND account_id=$2 AND lower(peer_username)=ANY($3::text[])", _id(owner_id), account_id, [row["username"] for row in rows])
    names = {row["username"] for row in existing}
    for row in rows:
        row["existing"] = row["username"] in names
    return {"preview_hash": _preview_hash(owner_id, account_id, text), "rows": rows, "errors": errors,
            "counts": {"new": sum(not row["existing"] for row in rows), "existing": sum(row["existing"] for row in rows),
                       "duplicates": duplicates, "invalid": len(errors), "total": total}}


async def import_contacts(pool, owner_id, account_id, text, preview_hash):
    account_id = _id(account_id, "Аккаунт")
    rows, errors, duplicates, total = _parse_csv(text)
    if not isinstance(preview_hash, str) or preview_hash != _preview_hash(owner_id, account_id, text):
        raise ig.InstagramError("CSV изменился. Сначала повторите предварительную проверку.", 409)
    if errors:
        raise ig.InstagramError("Исправьте строки с ошибками до подтверждения импорта.", 409)
    inserted, existing = 0, 0
    async with pool.acquire() as conn, conn.transaction():
        account = await _account(conn, owner_id, account_id)
        _validate_source_accounts(rows, account)
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"instagram-import:{owner_id}:{account_id}")
        for row in rows:
            # Существующая карточка с peer_id имеет приоритет перед ручной.
            found = await conn.fetchval("SELECT id FROM instagram_threads WHERE owner_id=$1 AND account_id=$2 AND lower(peer_username)=$3 ORDER BY (peer_id IS NOT NULL) DESC,id LIMIT 1 FOR UPDATE", int(owner_id), account_id, row["username"])
            if found:
                existing += 1
                continue
            result = await conn.fetchval("""INSERT INTO instagram_threads
                (owner_id,account_id,peer_username,peer_name,tags,note,stage,opted_out,followup_at,priority)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                ON CONFLICT(account_id,lower(peer_username)) WHERE peer_id IS NULL DO NOTHING RETURNING id""",
                                         int(owner_id), account_id, row["username"], row["name"], row["tags"], row["note"], row["stage"],
                                         row["opted_out"], _date(row["followup_at"]), row["priority"])
            if result:
                inserted += 1
            else:
                existing += 1
    return {"inserted": inserted, "existing": existing, "duplicates": duplicates, "total": total}


def _csv_safe(value):
    value = str(value or "")
    # Формулы могут начинаться после пробела/табуляции/перевода строки.
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


async def export_contacts(pool, owner_id, *, thread_ids=None, **filters):
    where, args = _filters(owner_id, **filters)
    if thread_ids is not None:
        ids = _ids(thread_ids, MAX_EXPORT_ROWS)
        args.append(ids)
        where += f" AND t.id=ANY(${len(args)}::bigint[])"
    rows = await pool.fetch(_SELECT + " WHERE " + where + f" ORDER BY t.id LIMIT {MAX_EXPORT_ROWS+1}", *args)
    if len(rows) > MAX_EXPORT_ROWS:
        raise ig.InstagramError("В выгрузке больше 5000 контактов. Уточните фильтры.", 409)
    output = io.StringIO(newline="")
    writer = safe_csv_writer(output, lineterminator="\r\n")
    writer.writerow((*_CSV_HEADERS, *_CSV_METADATA_HEADERS))
    for row in rows:
        values = (row["peer_username"], row["peer_name"], ";".join(row["tags"]), row["note"], row["stage"],
                  row["account_username"], "true" if row["opted_out"] else "false",
                  row["followup_at"].isoformat() if row["followup_at"] else "", row["priority"])
        writer.writerow([_csv_safe(value) for value in values])
    return "\ufeff" + output.getvalue()


def segment_filters(value):
    """Нормализовать только публичные фильтры CRM; SQL в сегмент не попадает."""
    allowed = {"account_id", "stage", "tag", "unread", "overdue", "priority", "search", "opted_out"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise ig.InstagramError("Сегмент содержит недопустимые фильтры.")
    clean = {}
    for key, item in value.items():
        if item is None or item == "":
            continue
        if key == "account_id":
            clean[key] = _id(item, "Аккаунт")
        elif key in ("unread", "overdue", "opted_out"):
            if isinstance(item, bool):
                clean[key] = item
            elif isinstance(item, str) and item in ("true", "false", "1", "0"):
                clean[key] = item in ("true", "1")
            else:
                raise ig.InstagramError("Фильтр сегмента должен быть да или нет.")
        elif key in ("stage", "priority"):
            if not isinstance(item, str) or item not in (ig.STAGES if key == "stage" else PRIORITIES):
                raise ig.InstagramError("Сегмент содержит неизвестный этап или приоритет.")
            clean[key] = item
        else:
            item = _text(item, 200 if key == "search" else 50, "Поиск" if key == "search" else "Тег")
            if item:
                clean[key] = item
    return clean


async def _segment_account(conn, owner_id, filters):
    if "account_id" not in filters:
        return None
    row = await conn.fetchrow("SELECT id,status FROM instagram_accounts WHERE owner_id=$1 AND id=$2",
                              owner_id, filters["account_id"])
    if not row:
        raise ig.InstagramError("Аккаунт сегмента недоступен. Выберите свой аккаунт.", 404)
    return row


async def _segment_view(conn, owner_id, row, *, with_count=True):
    result = {key: value.isoformat() if isinstance(value, datetime) else value
              for key, value in dict(row).items() if key != "owner_id"}
    try:
        stored = result["filters"]
        filters = segment_filters(json.loads(stored) if isinstance(stored, str) else stored)
        account = await _segment_account(conn, owner_id, filters)
    except (ValueError, ig.InstagramError):
        result.update(filters={}, available=False, account_active=None, count=0,
                      notice="Фильтры сегмента недоступны. Измените сегмент или сохраните его заново.")
        return result
    result.update(filters=filters, available=True,
                  account_active=account["status"] == "active" if account else None,
                  notice="Аккаунт отключён. Контакты доступны, отправка сообщений остановлена." if account and account["status"] != "active" else "")
    if with_count:
        where, args = _filters(owner_id, **filters)
        result["count"] = await conn.fetchval("SELECT count(*) FROM instagram_threads t WHERE " + where, *args)
    return result


async def list_segments(pool, owner_id):
    owner_id = _id(owner_id, "Владелец")
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        rows = await conn.fetch("""SELECT id,name,filters,created_at,updated_at FROM instagram_contact_segments
            WHERE owner_id=$1 ORDER BY lower(name),id LIMIT $2""", owner_id, MAX_SAVED_SEGMENTS + 1)
        if len(rows) > MAX_SAVED_SEGMENTS:
            raise ig.InstagramError("Слишком много сохранённых сегментов. Удалите лишние.", 409)
        return [await _segment_view(conn, owner_id, row) for row in rows]


async def save_segment(pool, owner_id, name, filters, segment_id=None):
    owner_id = _id(owner_id, "Владелец")
    name = _text(name, 80, "Название сегмента")
    if not name:
        raise ig.InstagramError("Введите название сегмента.")
    filters = segment_filters(filters)
    segment_id = _id(segment_id, "Сегмент") if segment_id is not None else None
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"instagram-segments:{owner_id}")
        await _segment_account(conn, owner_id, filters)
        if segment_id is not None and not await conn.fetchval(
                "SELECT id FROM instagram_contact_segments WHERE owner_id=$1 AND id=$2 FOR UPDATE", owner_id, segment_id):
            raise ig.InstagramError("Сегмент не найден.", 404)
        duplicate = await conn.fetchval("""SELECT id FROM instagram_contact_segments
            WHERE owner_id=$1 AND lower(name)=lower($2) AND ($3::bigint IS NULL OR id<>$3)""",
                                        owner_id, name, segment_id)
        if duplicate:
            raise ig.InstagramError("Сегмент с таким названием уже существует.", 409)
        if segment_id is None:
            count = await conn.fetchval("SELECT count(*) FROM instagram_contact_segments WHERE owner_id=$1", owner_id)
            if count >= MAX_SAVED_SEGMENTS:
                raise ig.InstagramError("Можно сохранить до 100 сегментов. Удалите ненужный сегмент.", 409)
            row = await conn.fetchrow("""INSERT INTO instagram_contact_segments(owner_id,name,filters)
                VALUES($1,$2,$3::jsonb) RETURNING id,name,filters,created_at,updated_at""",
                                      owner_id, name, json.dumps(filters, ensure_ascii=False))
        else:
            row = await conn.fetchrow("""UPDATE instagram_contact_segments SET name=$3,filters=$4::jsonb,updated_at=now()
                WHERE owner_id=$1 AND id=$2 RETURNING id,name,filters,created_at,updated_at""",
                                      owner_id, segment_id, name, json.dumps(filters, ensure_ascii=False))
        return await _segment_view(conn, owner_id, row)


async def delete_segment(pool, owner_id, segment_id):
    found = await pool.fetchval("DELETE FROM instagram_contact_segments WHERE owner_id=$1 AND id=$2 RETURNING id",
                                _id(owner_id, "Владелец"), _id(segment_id, "Сегмент"))
    if not found:
        raise ig.InstagramError("Сегмент не найден.", 404)
    return True


async def segment_contacts(pool, owner_id, segment_id, *, offset=0, limit=50):
    owner_id = _id(owner_id, "Владелец")
    row = await pool.fetchrow("""SELECT id,name,filters,created_at,updated_at FROM instagram_contact_segments
        WHERE owner_id=$1 AND id=$2""", owner_id, _id(segment_id, "Сегмент"))
    if not row:
        raise ig.InstagramError("Сегмент не найден.", 404)
    view = await _segment_view(pool, owner_id, row, with_count=False)
    if not view["available"]:
        raise ig.InstagramError(view["notice"], 409)
    result = await list_contacts(pool, owner_id, offset=offset, limit=limit, **view["filters"])
    view["count"] = result["total"]
    result["segment"] = view
    return result

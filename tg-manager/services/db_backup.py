"""Автоматический бэкап БД вне контейнера — защита от потери данных.

ЗАЧЕМ. Инцидент 2026-08-30: Postgres на Railway работал на ЭФЕМЕРНОМ диске (без
тома), и при пересоздании контейнера после сбоя оплаты вся база (5 месяцев данных)
исчезла — ни тома, ни снапшотов, ни второй копии. Чтобы это было невозможно
повторить, система должна сама регулярно снимать бэкап и класть его ЗА ПРЕДЕЛЫ
Railway.

КАК. Логический дамп на чистом asyncpg (COPY ... TO STDOUT по таблицам) — без
внешних бинарников (pg_dump) и без правок Dockerfile, значит без риска сломать
сборку. Дамп упаковывается в tar.gz (manifest.json + data/<table>.csv +
sequences) и отправляется документом в приватный Telegram-канал/чат (внешнее
хранилище, использует уже существующего бота). Крупный архив режется на части
≤49 МБ (лимит Bot API) и склеивается при восстановлении.

Восстановление (services/db_backup.restore_archive) — точная обратная операция:
пересоздать схему миграциями (это делает старт приложения), затем при выключенных
FK-триггерах (session_replication_role=replica) залить данные COPY и поправить
секвенции. Схема воспроизводима из миграций репозитория, поэтому дамп — data-only,
что делает его версионно-независимым.

Архив шифруется AES-256-GCM перед отправкой (см. «Шифрование архива» ниже);
отправка идёт только в заданный владельцем чат (DB_BACKUP_CHAT_ID / первый
ADMIN_IDS). Расшифровать вручную:
    python -m services.db_backup decrypt backup.tar.gz.enc backup.tar.gz
"""
from __future__ import annotations

import asyncio
import csv
import gzip
import io
import json
import logging
import os
import re
import tarfile
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional
from uuid import uuid4

log = logging.getLogger(__name__)

# ── Конфиг (через env, безопасные значения по умолчанию) ───────────────────────
_INTERVAL_SEC = int(os.getenv("DB_BACKUP_INTERVAL_SEC", str(6 * 3600)))  # каждые 6ч
_PART_LIMIT = 49 * 1024 * 1024   # 49 МБ — под лимит Telegram Bot API (50 МБ)
_ARCHIVE_VERSION = 1
# Although named logs, these are the durable inputs to the fleet/day budgets.
# A drill can identify omitted inputs, not prove completeness of present rows.
_FLEET_BUDGET_LEDGERS = frozenset({"operation_audit", "dm_campaign_log"})
# Загрузка до 49 МБ требует щедрого таймаута. Повтор допустим только
# после явного отказа Telegram с retry_after, а не при неизвестной доставке.
_SEND_TIMEOUT_S = 300
_SEND_ATTEMPTS = 3
_SEND_RETRY_MAX_WAIT_S = 120

# Таблицы-логи с высоким оборотом и без ценности для восстановления флота —
# по умолчанию исключаем, чтобы бэкап был компактным и быстрым. Переопределяется
# через DB_BACKUP_EXCLUDE (список через запятую).
#
# Журналы лимитов флота (_FLEET_BUDGET_LEDGERS) сюда не входят: по
# operation_audit считается суточный бюджет аккаунта и что он создал, по
# dm_campaign_log — кому рассылка уже писала. Без них восстановленная база
# пустила бы аккаунты в работу с нулевым счётом и написала бы людям второй
# раз, а еженедельное учение восстановления честно не проходило бы на любой
# исправной базе.
_DEFAULT_EXCLUDE = {
    "activity_log", "operation_log", "account_flood_log",
    "restriction_events", "account_status_events",
    "schema_migrations",
}
assert not _DEFAULT_EXCLUDE & _FLEET_BUDGET_LEDGERS


def _excluded_tables() -> set[str]:
    raw = os.getenv("DB_BACKUP_EXCLUDE", "").strip()
    if raw:
        return {t.strip() for t in raw.split(",") if t.strip()}
    return set(_DEFAULT_EXCLUDE)


def _enabled() -> bool:
    return os.getenv("DB_BACKUP_ENABLED", "1").strip().lower() not in ("0", "false", "no")


def backup_chat_id() -> Optional[int]:
    """Куда слать дамп: DB_BACKUP_CHAT_ID или первый из ADMIN_IDS."""
    raw = os.getenv("DB_BACKUP_CHAT_ID", "").strip()
    if raw:
        try:
            return int(raw)
        except ValueError:
            log.warning("db_backup: DB_BACKUP_CHAT_ID не число")
    try:
        from config import ADMIN_IDS
        if ADMIN_IDS:
            return int(ADMIN_IDS[0])
    except Exception:
        pass
    return None


# ── Шифрование архива ─────────────────────────────────────────────────────────
#
# ЗАЧЕМ. Архив уходит документом в Telegram-чат и живёт там бессрочно. Секреты в
# нём и так зашифрованы token_vault, но всё остальное — телефоны, юзернеймы,
# собранные аудитории, переписка, платежи всех владельцев — лежало в CSV
# открытым текстом. Утечка одного сообщения из чата бэкапов (чужой админ в
# канале, угнанный аккаунт владельца, пересылка) отдавала базу целиком.
#
# КАК. AES-256-GCM поверх готового tar.gz. Ключ — DB_BACKUP_KEY, а если он не
# задан, ключ хранилища секретов (TOKEN_ENCRYPTION_KEY и его связка). Отдельный
# DB_BACKUP_KEY лучше: его можно хранить вне Railway (в менеджере паролей) и
# расшифровать бэкап, даже если окружение сервиса потеряно. Восстановление
# понимает и зашифрованные, и старые открытые архивы.
#
# Формат: b"IGBK1" + nonce(12) + tag(16) + ciphertext.
_ENC_MAGIC = b"IGBK1"


def _encrypt_enabled() -> bool:
    return os.getenv("DB_BACKUP_ENCRYPT", "1").strip().lower() not in ("0", "false", "no")


def _backup_keys() -> list[bytes]:
    """Ключи для расшифровки архива: DB_BACKUP_KEY первым, затем связка vault."""
    import hashlib

    keys: list[bytes] = []
    raw = os.getenv("DB_BACKUP_KEY", "").strip()
    if raw:
        keys.append(hashlib.sha256(raw.encode()).digest())
    try:
        from services.token_vault import _decrypt_keys
        keys.extend(k for k in _decrypt_keys() if k not in keys)
    except Exception as exc:
        log.warning("db_backup: связка ключей token_vault недоступна (тип=%s)",
                    type(exc).__name__)
    return keys


def encrypt_archive(archive: bytes) -> bytes:
    """Зашифровать архив первым ключом из _backup_keys()."""
    from Crypto.Cipher import AES as _AES

    keys = _backup_keys()
    if not keys:
        raise RuntimeError("db_backup: нет ключа для шифрования бэкапа")
    nonce = os.urandom(12)
    cipher = _AES.new(keys[0], _AES.MODE_GCM, nonce=nonce)
    ct, tag = cipher.encrypt_and_digest(archive)
    return _ENC_MAGIC + nonce + tag + ct


def is_encrypted_archive(blob: bytes) -> bool:
    return bool(blob) and blob[:len(_ENC_MAGIC)] == _ENC_MAGIC


def decrypt_archive(blob: bytes) -> bytes:
    """Снять шифр с архива; открытый tar.gz возвращается как есть.

    Бросает ValueError, если ни один ключ не подошёл: молча вернуть мусор в
    restore хуже, чем внятный отказ.
    """
    if not is_encrypted_archive(blob):
        return blob
    from Crypto.Cipher import AES as _AES

    body = blob[len(_ENC_MAGIC):]
    nonce, tag, ct = body[:12], body[12:28], body[28:]
    for key in _backup_keys():
        try:
            return _AES.new(key, _AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ct, tag)
        except Exception:
            continue
    raise ValueError(
        "бэкап зашифрован, но ни DB_BACKUP_KEY, ни TOKEN_ENCRYPTION_KEY (с "
        "TOKEN_ENCRYPTION_KEYS_PREVIOUS) его не открывают — задайте ключ, "
        "которым он был снят")


# ── Снятие дампа ───────────────────────────────────────────────────────────────
def _public_ident(name: str) -> str:
    return 'public."' + name.replace('"', '""') + '"'


async def _list_tables(conn, exclude: set[str]) -> list[str]:
    rows = await conn.fetch(
        "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
    return [r["tablename"] for r in rows if r["tablename"] not in exclude]


def _quote_col(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


async def _generated_columns(conn, tables: list[str]) -> dict[str, set[str]]:
    """Вычисляемые столбцы (GENERATED ALWAYS AS) таблиц public: {таблица: {столбцы}}.

    В такой столбец нельзя писать, в том числе через COPY: PostgreSQL отвергает
    весь COPY, если столбец есть в списке. `SELECT *` при снятии дампа их
    включал, и восстановление на настоящую схему падало целиком, а учение
    (временные таблицы `LIKE` без вычисляемых выражений) этого не видело.
    """
    if not tables:
        return {}
    rows = await conn.fetch("""
        SELECT c.relname::text AS name, a.attname::text AS col
          FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
         WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
           AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated <> ''
           AND c.relname::text = ANY($1::text[])
    """, list(tables))
    out: dict[str, set[str]] = {}
    for r in rows:
        out.setdefault(r["name"], set()).add(r["col"])
    return out


async def _log_sequence_read_preflight(conn) -> None:
    """Report aggregate read ACLs on the same connection that takes the backup.

    Diagnostic only: a missing privilege or a failed check must not alter
    archive creation. A savepoint contains PostgreSQL statement failures.
    """
    try:
        async with conn.transaction():
            row = await conn.fetchrow("""
                SELECT count(*) AS total,
                       count(*) FILTER (
                           WHERE NOT pg_catalog.has_schema_privilege(n.oid, 'USAGE')
                              OR NOT pg_catalog.has_sequence_privilege(c.oid, 'SELECT')
                       ) AS unavailable
                  FROM pg_catalog.pg_namespace n
                  JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid
                 WHERE n.nspname = 'public' AND c.relkind = 'S'
            """, timeout=3.0)
    except Exception as exc:
        log.warning("backup sequence read preflight failed: error_type=%s", type(exc).__name__)
        return
    log.info("backup sequence read preflight: total=%d unavailable=%d", row["total"], row["unavailable"])


def _backup_sqlstate(error: Exception) -> str | None:
    state = getattr(error, "sqlstate", None)
    return state if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state) else None


class _SequenceDumpError(RuntimeError):
    """No sequence names, values or driver details may reach logs or chat."""

    def __init__(self, message: str, sqlstate: str | None = None):
        super().__init__(message)
        self.sqlstate = sqlstate


async def _dump_sequences(conn) -> tuple[dict[str, int], dict[str, bool]]:
    # information_schema hides sequences when the backup role has no grants.
    # Omitting one would make a syntactically valid archive lose its ID state.
    try:
        rows = await conn.fetch("""
            SELECT c.relname AS sequence_name
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'S'
            ORDER BY c.relname
        """)
    except Exception as exc:
        raise _SequenceDumpError("не удалось прочитать каталог последовательностей",
                                 _backup_sqlstate(exc)) from None
    values: dict[str, int] = {}
    called: dict[str, bool] = {}
    for row in rows:
        try:
            name = row["sequence_name"]
            state = await conn.fetchrow(f"SELECT last_value, is_called FROM {_public_ident(name)}")
            value = state["last_value"] if state is not None else None
            flag = state["is_called"] if state is not None else None
        except Exception as exc:
            code = _backup_sqlstate(exc)
            reason = ("недостаточно прав SELECT для чтения последовательности (42501)"
                      if code == "42501" else "не удалось прочитать состояние последовательности")
            raise _SequenceDumpError(reason, code) from None
        if type(value) is not int or type(flag) is not bool:
            raise _SequenceDumpError("полное состояние последовательности недоступно")
        values[name] = value
        called[name] = flag
    return values, called


async def create_archive(pool, *, exclude: Optional[set[str]] = None) -> bytes:
    """Снять логический дамп всех таблиц public в tar.gz. Возвращает байты архива.

    Формат: manifest.json (версия, время, список таблиц, счётчики, секвенции) +
    data/<table>.csv (COPY CSV с заголовком). Data-only: схему восстанавливают
    миграции репозитория.
    """
    exclude = exclude if exclude is not None else _excluded_tables()
    buf = io.BytesIO()
    manifest: dict = {
        "version": _ARCHIVE_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "format": "csv",
        "tables": [],
        "row_counts": {},
    }
    async with pool.acquire() as conn:
        # Единый снапшот на весь дамп: список таблиц, секвенции и ВСЕ COPY читаются
        # в одной REPEATABLE READ транзакции. Иначе параллельные записи между
        # дампами разных таблиц дают несогласованный архив (child ссылается на
        # parent, которого нет в его дампе). При restore FK-триггеры выключены
        # (session_replication_role=replica), поэтому такой мусор зальётся МОЛЧА.
        # Это согласованный снимок строк таблиц; счётчики не подчиняются MVCC.
        async with conn.transaction(isolation="repeatable_read"):
            tables = await _list_tables(conn, exclude)
            generated = await _generated_columns(conn, tables)
            await _log_sequence_read_preflight(conn)
            manifest["sequences"], manifest["sequence_is_called"] = await _dump_sequences(conn)
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                for tbl in tables:
                    data = io.BytesIO()
                    # COPY на стороне сервера — версионно-независимо и потоково.
                    if tbl in generated:
                        cols = await conn.fetchval("""
                            SELECT array_agg(a.attname::text ORDER BY a.attnum)
                              FROM pg_catalog.pg_attribute a
                             WHERE a.attrelid = $1::regclass AND a.attnum > 0
                               AND NOT a.attisdropped AND a.attgenerated = ''
                        """, _public_ident(tbl))
                        select = ", ".join(_quote_col(c) for c in cols)
                    else:
                        select = "*"
                    status = await conn.copy_from_query(
                        f"SELECT {select} FROM {_public_ident(tbl)}", output=data, format="csv", header=True)
                    raw = data.getvalue()
                    manifest["tables"].append(tbl)
                    # PostgreSQL already counts records, including multiline CSV fields.
                    manifest["row_counts"][tbl] = int(status.removeprefix("COPY "))
                    info = tarfile.TarInfo(name=f"data/{tbl}.csv")
                    info.size = len(raw)
                    info.mtime = int(time.time())
                    tar.addfile(info, io.BytesIO(raw))
                mbytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
                minfo = tarfile.TarInfo(name="manifest.json")
                minfo.size = len(mbytes)
                minfo.mtime = int(time.time())
                tar.addfile(minfo, io.BytesIO(mbytes))
    return buf.getvalue()


def split_parts(data: bytes, part_size: int = _PART_LIMIT) -> list[bytes]:
    """Порезать архив на части ≤ part_size (для лимита Telegram)."""
    if len(data) <= part_size:
        return [data]
    return [data[i:i + part_size] for i in range(0, len(data), part_size)]


# ── Отправка в Telegram ────────────────────────────────────────────────────────
def _backup_document(payload: bytes) -> tuple[str, str]:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    ext = "tar.gz.enc" if is_encrypted_archive(payload) else "tar.gz"
    # Manual and scheduled backups may share a clock second; a unique name
    # keeps S3 PUTs and Telegram multipart filenames from colliding.
    return ts, f"infragram_backup_{ts}_{uuid4().hex}.{ext}"


async def send_backup(bot, chat_id: int, archive: bytes, *, caption_note: str = "",
                      backup_document: tuple[str, str] | None = None) -> int:
    """Отправить архив (с нарезкой на части) документами в чат. Возвращает число частей."""
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.types import BufferedInputFile

    ts, filename = backup_document or _backup_document(archive)
    parts = split_parts(archive, _PART_LIMIT)
    total = len(parts)
    for idx, part in enumerate(parts, 1):
        name = filename if total == 1 else f"{filename}.part{idx:03d}of{total:03d}"
        cap = None
        if idx == 1:
            size_mb = len(archive) / (1024 * 1024)
            cap = (f"🗄 Бэкап БД {ts} UTC\n"
                   f"Размер: {size_mb:.1f} МБ, частей: {total}\n"
                   f"Восстановление: склеить части по порядку → tar.gz → "
                   f"db_backup.restore_archive.")
            if caption_note:
                cap += f"\n{caption_note}"
        for attempt in range(1, _SEND_ATTEMPTS + 1):
            try:
                await bot.send_document(
                    chat_id, BufferedInputFile(part, filename=name), caption=cap,
                    request_timeout=_SEND_TIMEOUT_S)
                break
            except TelegramRetryAfter as e:
                delay = e.retry_after
                if (attempt == _SEND_ATTEMPTS or type(delay) is not int
                        or not 0 < delay <= _SEND_RETRY_MAX_WAIT_S):
                    raise
                log.warning("db_backup: Telegram отклонил часть %d/%d, повтор через %d с",
                            idx, total, delay)
                await asyncio.sleep(delay)
        await asyncio.sleep(0.5)  # не упереться в флуд-лимит при многих частях
    return total


# ── Восстановление ─────────────────────────────────────────────────────────────
def parse_archive(archive: bytes) -> tuple[dict, dict[str, bytes]]:
    """Разобрать tar.gz (зашифрованный или открытый) → (manifest, {table: csv_bytes})."""
    archive = decrypt_archive(archive)
    tables: dict[str, bytes] = {}
    manifest = None
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar.getmembers():
            f = tar.extractfile(member)
            if f is None:
                continue
            content = f.read()
            if member.name == "manifest.json":
                if manifest is not None:
                    raise ValueError("дубликат манифеста в архиве")
                manifest = json.loads(content.decode("utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("неверный формат манифеста")
            elif member.name.startswith("data/") and member.name.endswith(".csv"):
                tbl = member.name[len("data/"):-len(".csv")]
                if not tbl or "\x00" in tbl or tbl in tables:
                    raise ValueError("неверное имя или дубликат таблицы в архиве")
                tables[tbl] = content
    listed = manifest.get("tables") if manifest is not None else None
    # Some older v1 archives list their tables through row_counts only.
    # Use the keys, not old counts, which overcounted multiline CSV records.
    if manifest and manifest.get("version") == 1 and "tables" not in manifest:
        counts = manifest.get("row_counts")
        listed = list(counts) if isinstance(counts, dict) else None
    if (not isinstance(listed, list) or not listed
            or any(not isinstance(name, str) for name in listed)
            or len(listed) != len(set(listed)) or set(listed) != set(tables)):
        raise ValueError("таблицы в архиве не совпадают с непустым списком манифеста")
    if "sequence_is_called" in manifest:
        called = manifest["sequence_is_called"]
        sequences = manifest.get("sequences")
        if (not isinstance(called, dict) or not isinstance(sequences, dict)
                or set(called) != set(sequences)
                or any(type(flag) is not bool for flag in called.values())
                or any(type(val) is not int for val in sequences.values())):
            raise ValueError("неверное состояние последовательностей в манифесте")
    return manifest, tables


def _csv_columns(raw: bytes) -> list[str]:
    """Read the first CSV record only, including quoted column names."""
    try:
        with io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", newline="") as text:
            names = next(csv.reader(text, strict=True), [])
    except (csv.Error, UnicodeError) as exc:
        raise ValueError("неверный заголовок CSV") from exc
    if not names or any(not n or "\0" in n for n in names) or len(set(names)) != len(names):
        raise ValueError("пустой или неоднозначный заголовок CSV")
    return names


def _archive_columns(tables: dict[str, bytes]) -> dict[str, list[str]]:
    return {name: _csv_columns(raw) for name, raw in tables.items()}


def _check_operation_restore_tables(tables) -> None:
    # Queue identities and receipts must come from the same snapshot. A
    # journal-only import can replace or mix the evidence of untouched jobs.
    if "operation_log" in tables and "operation_queue" not in tables:
        raise ValueError("operation_log можно восстанавливать только вместе с operation_queue")


async def _restore_shape(conn, columns: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    rows = await conn.fetch("""
        SELECT c.relname::text AS name,
               array_agg(a.attname::text) FILTER (WHERE a.attnum IS NOT NULL) AS columns
          FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
          LEFT JOIN pg_catalog.pg_attribute a
            ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
         WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
           AND c.relname::text = ANY($1::text[])
         GROUP BY c.relname
    """, list(columns))
    generated = await _generated_columns(conn, list(columns))
    actual = {r["name"]: set(r["columns"] or ()) - generated.get(r["name"], set()) for r in rows}
    missing = [t for t in columns if t not in actual]
    # Вычисляемый столбец в заголовке — архив, снятый до исправления
    # create_archive: значение пересчитает база, сам столбец выкидываем.
    different = [t for t, header in columns.items()
                 if t in actual and set(header) - generated.get(t, set()) != actual[t]]
    return missing, different


def _archive_sequence_values(manifest: dict) -> dict[str, int]:
    """Both restore paths accept the same bigint counters, including legacy v1."""
    sequences = manifest.get("sequences", {})
    if not isinstance(sequences, dict) or any(
        not name or "\x00" in name or type(value) is not int or not -(2**63) <= value < 2**63
        for name, value in sequences.items()
    ):
        raise ValueError("неверное состояние последовательностей в манифесте")
    return sequences


# A consistent database snapshot cannot capture later consent changes or
# external effects. Keep these jobs terminal even if the next binary is old.
# The SQL is intentionally limited to explicit tables and admission statuses.
_RESTORE_HOLD_UPDATES = {
    # "cancelled" queue rows drive legacy linked-broadcast cleanup. Restoring
    # a partial archive must not synthesize that owner cancellation signal.
    "operation_queue": """
        UPDATE public.operation_queue
           SET status='failed', finished_at=COALESCE(finished_at, NOW()),
               error_msg=concat_ws(E'\n', $1::text || ' (' || status || ')',
                                   NULLIF(error_msg, '')),
               result=COALESCE(result, jsonb_build_object(
                   'restore_review_required', true, 'summary', $1::text))
         WHERE status IN ('pending', 'running', 'paused', 'scheduled', 'waiting_approval')
    """,
    "broadcasts": """
        UPDATE public.broadcasts
           SET status='cancelled', finished_at=COALESCE(finished_at, NOW()),
               status_note=concat_ws(E'\n', $1::text || ' (' || status || ')',
                                      NULLIF(status_note, ''))
         WHERE status IN ('pending', 'running')
    """,
    "scheduled_broadcasts": """
        UPDATE public.scheduled_broadcasts SET status='cancelled'
         WHERE status IN ('pending', 'processing')
    """,
}


async def restore_archive(pool, archive: bytes, *, truncate: bool = True) -> dict:
    """Восстановить данные из архива. ВНИМАНИЕ: перезаписывает таблицы из дампа.

    Схема должна уже существовать (её накатывают миграции при старте). Данные
    заливаются при выключенных FK-триггерах (session_replication_role=replica),
    затем поправляются секвенции. Возвращает отчёт {restored, skipped, rows}.
    При truncate=True каскад очищает и зависимые таблицы, в том числе
    исключённые из дампа журналы. Только для подготовленной базы без активных
    писателей. Роль восстановления должна владеть последовательностями или
    иметь полномочия их владельца. Незавершённые строки очереди, рассылок
    и их расписания не возобновляются автоматически; их число — в execution_hold.
    Если журнал целей не восстановлен, строки очереди помечаются как
    утратившие журнал, а повтор прежних незавершённых исходов блокируется.
    Любая ошибка восстановления счётчика
    откатывает транзакцию вместе с таблицами.
    """
    from services.op_status import RESTORE_REVIEW_MESSAGE

    manifest, tables = parse_archive(archive)
    columns = _archive_columns(tables)
    _check_operation_restore_tables(columns)
    sequences = _archive_sequence_values(manifest)
    called = manifest.get("sequence_is_called", {})
    report = {"restored": [], "skipped": [], "rows": 0}
    async with pool.acquire() as conn:
        async with conn.transaction():
            # PostgreSQL truncates overlong identifiers even when quoted.
            if sequences and await conn.fetchval("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_catalog.unnest($1::text[]) AS manifest(name)
                    WHERE pg_catalog.octet_length(name)
                          > pg_catalog.current_setting('max_identifier_length')::int
                )
            """, list(sequences)):
                raise ValueError("слишком длинное имя последовательности в манифесте")
            missing, different = await _restore_shape(conn, columns)
            _check_operation_restore_tables(columns.keys() - set(missing))
            if different:
                raise ValueError("состав столбцов отличается: " + ", ".join(different))
            report["skipped"] = missing
            generated = await _generated_columns(conn, list(columns))
            present = [t for t in tables if t not in missing]
            hold_tables = [t for t in _RESTORE_HOLD_UPDATES if t in present]
            # Append has no way to distinguish restored rows from existing
            # jobs in the target; never silently terminalize unrelated rows.
            if hold_tables and not truncate:
                raise ValueError("таблицы исполняемых задач требуют truncate=True")
            await conn.execute("SET LOCAL session_replication_role = replica")
            # Один TRUNCATE сохраняет согласованность целевого набора.
            # CASCADE нужен для исключённых из штатных архивов журналов с FK.
            if truncate and present:
                targets = ", ".join(_public_ident(t) for t in present)
                await conn.execute(f"TRUNCATE TABLE {targets} CASCADE")
            for n, tbl in enumerate(present):
                skip = generated.get(tbl, set()) & set(columns[tbl])
                if skip:
                    # Архив, снятый до исправления create_archive, несёт
                    # вычисляемый столбец. COPY в него запрещён, поэтому строки
                    # идут через временную копию таблицы: так NULL и пустая
                    # строка CSV не смешиваются, а значение пересчитает база.
                    stage = f"_restore_stage_{n}"
                    await conn.execute(
                        f'CREATE TEMP TABLE "{stage}" (LIKE {_public_ident(tbl)}) ON COMMIT DROP')
                    await conn.copy_to_table(
                        stage, schema_name="pg_temp", source=io.BytesIO(tables[tbl]),
                        columns=columns[tbl], format="csv", header=True)
                    keep = ", ".join(_quote_col(c) for c in columns[tbl] if c not in skip)
                    status = await conn.execute(
                        f'INSERT INTO {_public_ident(tbl)} ({keep}) OVERRIDING SYSTEM VALUE '
                        f'SELECT {keep} FROM pg_temp."{stage}"')
                    rows = int(status.rsplit(" ", 1)[-1])
                else:
                    status = await conn.copy_to_table(
                        tbl, schema_name="public", source=io.BytesIO(tables[tbl]),
                        columns=columns[tbl], format="csv", header=True)
                    rows = int(status.removeprefix("COPY "))
                report["restored"].append(tbl)
                report["rows"] += rows
            if hold_tables:
                held = report["execution_hold"] = {}
                for table in hold_tables:
                    args = () if table == "scheduled_broadcasts" else (RESTORE_REVIEW_MESSAGE,)
                    status = await conn.execute(_RESTORE_HOLD_UPDATES[table], *args)
                    held[table] = int(status.removeprefix("UPDATE "))
            if "operation_queue" in hold_tables and "operation_log" not in present:
                # The FK cascade removes target receipts even though the
                # snapshot may contain ordinary terminal results. An empty
                # history is not evidence that any target is safe to retry.
                # Preserve the archived fields and use the existing durable
                # history flag and restore reason understood by older readers.
                status = await conn.execute("""
                    UPDATE public.operation_queue
                       SET journal_pruned=TRUE,
                           error_msg=CASE
                               WHEN status IN ('failed', 'partial', 'cancelled')
                                AND NOT starts_with(COALESCE(error_msg, ''), $1::text)
                               THEN concat_ws(E'\n', $1::text, NULLIF(error_msg, ''))
                               ELSE error_msg END
                """, RESTORE_REVIEW_MESSAGE)
                report["operation_journal_missing"] = int(status.removeprefix("UPDATE "))
            for name, value in sorted(sequences.items()):
                ident = _public_ident(name)
                # RESTART rewrites the sequence into transaction-owned storage.
                # Set the exact called flag there; nextval would advance the
                # stored value with CACHE > 1, and plain setval cannot roll back.
                await conn.execute(f"ALTER SEQUENCE {ident} RESTART WITH {value}")
                if called.get(name, True):  # Legacy v1 archives assume called.
                    await conn.execute("SELECT setval($1, $2, true)", ident, value)
    return report


# ── Один прогон и фоновый цикл ─────────────────────────────────────────────────
# ── Проверка архива и учение восстановления ───────────────────────────────────
#
# ЗАЧЕМ. Бэкап, который ни разу не восстанавливали, — гипотеза, а не бэкап.
# После потери базы 30.08.2026 автобэкап появился, но его годность никто не
# проверял: сломанный архив (ошибка шифрования, обрезанная часть, таблица,
# которую COPY не переварит) выяснился бы ровно в день аварии.
#
# Два уровня:
#   * verify_payload — перед КАЖДОЙ отправкой: шифротекст расшифровывается
#     обратно и разбирается. Дешево, ловит порчу архива и ключа.
#   * restore_drill — раз в DB_RESTORE_DRILL_EVERY бэкапов (по умолчанию 28,
#     около недели при шаге 6 ч) архив по-настоящему заливается COPY во
#     временные таблицы текущего сеанса, и число строк сверяется с CSV. Всё внутри
#     транзакции, которая откатывается: следов в базе не остаётся, отдельная
#     база и права CREATE DATABASE не нужны.


def verify_payload(payload: bytes, archive: bytes) -> dict:
    """Проверить, что отправляемое восстанавливается в исходный архив."""
    plain = decrypt_archive(payload)
    if plain != archive:
        raise ValueError("архив после расшифровки не совпадает с исходным")
    _, tables = parse_archive(plain)
    _archive_columns(tables)
    return {"tables": len(tables)}


_COPY_CSV_MARKERS = re.compile(br'["]|\r\n|[\r\n]')


def _csv_rows(raw: bytes) -> int:
    """Count COPY CSV records after PostgreSQL has already validated the data.

    A quote pair cancels out (including doubled literal quotes). Skip record
    separators inside a quoted field and count CRLF as one delimiter. Counting
    markers, rather than materializing fields, has no Python CSV cell-size
    ceiling and avoids a second decoded copy of a potentially large table.
    """
    quoted = False
    records = 0
    boundary = 0
    for marker in _COPY_CSV_MARKERS.finditer(raw):
        if raw[marker.start()] == 34:  # CSV double quote
            quoted = not quoted
        elif not quoted:
            records += 1
            boundary = marker.end()
    if quoted:
        raise ValueError("незакрытая кавычка в CSV")
    return max(0, records + (boundary < len(raw)) - 1)


async def _drill_sequence_checks(conn, sequences: dict[str, int]) -> dict:
    """Check saved counters against target metadata only; never touch current state."""
    rows = await conn.fetch("""
        SELECT c.relname::text AS name, s.seqmin, s.seqmax
          FROM pg_catalog.pg_namespace n
          JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid
          JOIN pg_catalog.pg_sequence s ON s.seqrelid = c.oid
         WHERE n.nspname = 'public' AND c.relkind = 'S'
           AND c.relname::text COLLATE pg_catalog."C" = ANY($1::text[])
    """, list(sequences)) if sequences else []
    bounds = {r["name"]: (r["seqmin"], r["seqmax"]) for r in rows}
    missing = sorted(sequences.keys() - bounds.keys())
    out_of_range = sorted(name for name, (lo, hi) in bounds.items()
                          if not lo <= sequences[name] <= hi)
    return {"recorded": len(sequences), "checked": len(bounds) - len(out_of_range),
            "missing": missing, "out_of_range": out_of_range}


async def restore_drill(pool, archive: bytes) -> dict:
    """Учение: сверить строки во временных таблицах и границы сохранённых счётчиков.

    Метаданные не доказывают полноту архива или полномочия для записи в public.
    Изменения временных таблиц откатываются.
    """
    manifest, tables = parse_archive(archive)
    columns = _archive_columns(tables)
    _check_operation_restore_tables(columns)
    sequences = _archive_sequence_values(manifest)
    report = {"ok": False, "tables": 0, "rows": 0, "mismatched": [], "skipped": []}
    absent_ledgers = sorted(_FLEET_BUDGET_LEDGERS.difference(tables)) if "tg_accounts" in tables else []
    if "tg_accounts" in tables:
        report["missing_fleet_budget_ledgers"] = absent_ledgers
    schema = "pg_temp"
    async with pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            missing, different = await _restore_shape(conn, columns)
            _check_operation_restore_tables(columns.keys() - set(missing))
            report["skipped"] = missing
            report["mismatched"] = [f"{t}: состав столбцов отличается" for t in different]
            rejected = set(missing) | set(different)
            for tbl, raw in tables.items():
                if tbl in rejected:
                    continue
                quoted = '"' + tbl.replace('"', '""') + '"'
                await conn.execute(
                    f'CREATE TEMP TABLE {quoted} (LIKE {_public_ident(tbl)}) ON COMMIT DROP')
                await conn.copy_to_table(tbl, schema_name=schema, source=io.BytesIO(raw),
                                         columns=columns[tbl], format="csv", header=True)
                got = await conn.fetchval(f'SELECT count(*) FROM "{schema}".{quoted}')
                want = _csv_rows(raw)
                report["tables"] += 1
                report["rows"] += int(got)
                if int(got) != want:
                    report["mismatched"].append(f"{tbl}: {got} из {want}")
            counters = report["sequence_checks"] = await _drill_sequence_checks(conn, sequences)
            report["ok"] = bool(report["tables"]) and not (
                report["mismatched"] or report["skipped"] or counters["missing"] or counters["out_of_range"]
                or absent_ledgers)
        finally:
            await tr.rollback()
    return report


def _drill_every() -> int:
    try:
        return max(0, int(os.getenv("DB_RESTORE_DRILL_EVERY", "28")))
    except ValueError:
        return 28


def _drill_max_bytes() -> int:
    try:
        return int(float(os.getenv("DB_RESTORE_DRILL_MAX_MB", "500")) * 1024 * 1024)
    except ValueError:
        return 500 * 1024 * 1024


# ── Копия вне Telegram: S3-совместимое хранилище ──────────────────────────────
#
# Telegram-чат — единственное внешнее хранилище, и его потеря (бан бота,
# удалённый чат, угнанный аккаунт владельца) уносит все копии разом. Вторая
# копия — в любом S3-совместимом хранилище (AWS S3, Backblaze B2, Cloudflare
# R2, Yandex Object Storage, MinIO). Включается переменными BACKUP_S3_*;
# подпись AWS SigV4 без boto3 (зависимости в проекте курируются).


def _s3_config() -> Optional[dict]:
    endpoint = os.getenv("BACKUP_S3_ENDPOINT", "").strip().rstrip("/")
    bucket = os.getenv("BACKUP_S3_BUCKET", "").strip()
    access = os.getenv("BACKUP_S3_ACCESS_KEY", "").strip()
    secret = os.getenv("BACKUP_S3_SECRET_KEY", "").strip()
    if not (endpoint and bucket and access and secret):
        return None
    return {"endpoint": endpoint, "bucket": bucket, "access": access,
            "secret": secret, "region": os.getenv("BACKUP_S3_REGION", "us-east-1").strip(),
            "prefix": os.getenv("BACKUP_S3_PREFIX", "infragram/").strip()}


def s3_sign_put(cfg: dict, key: str, body: bytes, now: datetime) -> tuple[str, dict]:
    """URL и заголовки PUT-запроса с подписью AWS Signature V4 (path-style)."""
    import hashlib
    import hmac
    from urllib.parse import quote, urlsplit

    u = urlsplit(cfg["endpoint"])
    host = u.netloc
    path = "/" + quote(cfg["bucket"], safe="") + "/" + quote(key, safe="/-_.~")
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    signed = ";".join(sorted(headers))
    canonical = "\n".join([
        "PUT", path, "",
        "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
        signed, payload_hash])
    scope = f"{day}/{cfg['region']}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])

    def _h(k: bytes, m: str) -> bytes:
        return hmac.new(k, m.encode(), hashlib.sha256).digest()

    k = _h(("AWS4" + cfg["secret"]).encode(), day)
    k = _h(k, cfg["region"])
    k = _h(k, "s3")
    k = _h(k, "aws4_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    out = {
        "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date,
        "Authorization": (f"AWS4-HMAC-SHA256 Credential={cfg['access']}/{scope}, "
                          f"SignedHeaders={signed}, Signature={sig}"),
    }
    return f"{u.scheme}://{host}{path}", out


class _BackupS3Rejected(RuntimeError):
    """A storage HTTP rejection with only its numeric status."""
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"S3 отклонил запись (HTTP {status})")


async def upload_to_s3(payload: bytes, filename: str) -> Optional[str]:
    """Положить архив в S3-совместимое хранилище. None — не настроено."""
    cfg = _s3_config()
    if cfg is None:
        return None
    import aiohttp

    key = cfg["prefix"] + filename
    url, headers = s3_sign_put(cfg, key, payload, datetime.now(timezone.utc))
    timeout = aiohttp.ClientTimeout(total=_SEND_TIMEOUT_S)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        # The signature covers this endpoint. Never forward the archive on a redirect.
        async with http.put(url, data=payload, headers=headers, allow_redirects=False) as r:
            if r.status >= 300:
                # Provider error bodies can include private request details.
                raise _BackupS3Rejected(r.status)
    return key


async def run_backup_once(pool, bot, *, note: str = "", drill: bool = False) -> dict:
    """Снять, проверить и отправить один бэкап. drill=True — с учением восстановления.

    Возвращает {ok, parts, size, verified, drill?, s3?, error?}.
    """
    chat_id = backup_chat_id()
    if chat_id is None:
        return {"ok": False, "error": "нет назначения: задайте DB_BACKUP_CHAT_ID или ADMIN_IDS"}
    try:
        archive = await create_archive(pool)
    except _SequenceDumpError as exc:
        log.warning("db_backup: проверка счётчиков не прошла (SQLSTATE=%s)", exc.sqlstate or "нет")
        return {"ok": False, "error": f"дамп: {exc}"}
    except Exception as exc:  # noqa: BLE001 - archive construction is a failure boundary
        # PostgreSQL diagnostics can contain relation names and field data.
        # The reason and SQLSTATE are useful without the text or traceback.
        state = _backup_sqlstate(exc)
        log.warning("db_backup: снятие дампа упало (тип=%s, SQLSTATE=%s)",
                    type(exc).__name__, state or "нет")
        message = ("недостаточно прав чтения для резервной копии"
                   if state == "42501" else "не удалось сформировать резервную копию")
        if state:
            message += f" ({state})"
        return {"ok": False, "error": f"дамп: {message}"}
    payload = archive
    if _encrypt_enabled():
        try:
            payload = encrypt_archive(archive)
        except Exception as e:
            # Отправить открытым, раз шифрование сломалось, — ровно та утечка,
            # от которой оно защищает. Лучше пропустить бэкап и сказать об этом.
            log.error("db_backup: шифрование архива упало, бэкап НЕ отправлен (тип=%s)",
                      type(e).__name__)
            return {"ok": False, "error": "шифрование: не удалось зашифровать резервную копию",
                    "size": len(archive)}
        note = (note + "\n" if note else "") + (
            "🔒 Зашифрован ключом "
            + ("DB_BACKUP_KEY" if os.getenv("DB_BACKUP_KEY", "").strip()
               else "TOKEN_ENCRYPTION_KEY"))
    try:
        verify_payload(payload, archive)
    except Exception as e:
        log.error("db_backup: архив не прошёл проверку восстановимости, НЕ отправлен (тип=%s)",
                  type(e).__name__)
        return {"ok": False, "error": "проверка архива: архив не прошёл проверку восстановимости",
                "size": len(archive)}
    result: dict = {"ok": True, "size": len(archive), "verified": True}
    if drill:
        if len(archive) > _drill_max_bytes():
            log.warning("db_backup: учение восстановления пропущено — архив %.0f МБ "
                        "больше DB_RESTORE_DRILL_MAX_MB", len(archive) / 1048576)
            result["drill"] = {"ok": None, "skipped": "size"}
        else:
            try:
                rep = await restore_drill(pool, archive)
                result["drill"] = rep
                counters = rep["sequence_checks"]
                if rep["ok"]:
                    note = (note + "\n" if note else "") + (
                        f"🧪 Учение восстановления: {rep['tables']} таблиц, {rep['rows']} строк — ок. "
                        f"Проверены границы счётчиков из архива: {counters['checked']}.")
                else:
                    mismatched = len(rep["mismatched"])
                    skipped = len(rep["skipped"])
                    missing_budgets = len(rep.get("missing_fleet_budget_ledgers", ()))
                    missing = len(counters["missing"])
                    out_of_range = len(counters["out_of_range"])
                    log.error("db_backup: учение восстановления не пройдено: расхождения=%d, "
                              "отсутствуют таблицы=%d, отсутствуют счётчики=%d, вне границ=%d, "
                              "отсутствуют журналы лимитов флота=%d",
                              mismatched, skipped, missing, out_of_range, missing_budgets)
                    note = (note + "\n" if note else "") + (
                        f"⚠️ Учение не пройдено. Таблицы: расхождения {mismatched}, отсутствуют {skipped}. "
                        f"Счётчики: отсутствуют {missing}, вне границ {out_of_range}.")
                    if missing_budgets:
                        note += ("\n⚠️ Резервная копия не содержит все журналы дневных лимитов флота. "
                                 "Не запускайте операции после восстановления до проверки лимитов.")
            except Exception as e:
                # PostgreSQL COPY errors can include a literal field value or a
                # complete source row. Keep the SQLSTATE, not the raw exception.
                state = _backup_sqlstate(e)
                log.error("db_backup: учение восстановления упало (тип=%s, SQLSTATE=%s)",
                          type(e).__name__, state or "нет")
                result["drill"] = {"ok": False, "error": "учение восстановления упало"}
                if state:
                    result["drill"]["sqlstate"] = state
                note = (note + "\n" if note else "") + "⚠️ Учение восстановления упало"
    backup_document = _backup_document(payload)
    try:
        key = await upload_to_s3(payload, backup_document[1])
        if key:
            result["s3"] = key
            note = (note + "\n" if note else "") + "☁️ Копия в S3"
    except _BackupS3Rejected as exc:
        log.warning("db_backup: S3 отклонил запись (HTTP %d)", exc.status)
        result["s3_error"] = str(exc)
    except Exception as exc:
        # Network exceptions can contain endpoint or request details.
        # Keep Telegram fallback and report only the exception class.
        log.warning("db_backup: ошибка записи в S3 (тип=%s)", type(exc).__name__)
        result["s3_error"] = "не удалось сохранить копию в S3"
    try:
        parts = await send_backup(bot, chat_id, payload, caption_note=note,
                                  backup_document=backup_document)
    except Exception as e:
        log.warning("db_backup: отправка в Telegram не подтверждена (тип=%s)", type(e).__name__)
        return {**result, "ok": bool(result.get("s3")),
                "error": "отправка: Telegram не подтвердил доставку резервной копии"}
    log.info("db_backup: бэкап отправлен (%.1f МБ, %d частей) в чат %s",
             len(archive) / (1024 * 1024), parts, chat_id)
    return {**result, "parts": parts}


async def run_backup_loop(pool, bot) -> None:
    """Фоновый цикл автобэкапа. Запускать один раз на процесс (worker-роль)."""
    if not _enabled():
        log.info("db_backup: отключён через DB_BACKUP_ENABLED")
        return
    if backup_chat_id() is None:
        log.warning("db_backup: не задан DB_BACKUP_CHAT_ID и нет ADMIN_IDS — "
                    "автобэкап не запущен (задайте назначение)")
        return
    log.info("db_backup: автобэкап запущен (каждые %dч)", _INTERVAL_SEC // 3600)
    # Первый бэкап — вскоре после старта, но не мгновенно (дать БД подняться).
    await asyncio.sleep(120)
    # Расписание — от последнего УСПЕШНОГО бэкапа в базе, а не от старта
    # процесса. Прод-лог 13.12.2026: деплоев было ~20 за день, и каждый старт
    # снимал полный дамп с учением восстановления (~8 минут нагрузки на базу,
    # 13 МБ в чат), то есть «каждые 6ч» на деле было «каждые 30 минут».
    wait = await _seconds_until_due(pool)
    if wait > 0:
        log.info("db_backup: последний бэкап свежий, следующий через %d мин", wait // 60)
        await asyncio.sleep(wait)
    every = _drill_every()
    n = 0
    while True:
        ok = False
        try:
            # Учение на первом бэкапе после старта и далее раз в `every`.
            res = await run_backup_once(pool, bot, note="автоматический",
                                        drill=bool(every) and n % every == 0)
            n += 1
            ok = bool(res.get("ok"))
            if ok:
                await _mark_backup_done(pool)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Только тип: текст и трасса исключения могут нести DSN, путь или
            # ответ хранилища (входные данные копирования).
            log.warning("db_backup: цикл упал (тип=%s)", type(exc).__name__)
        # Неудача (например, таймаут дампа) — повтор через полчаса, а не через
        # шесть часов: иначе база остаётся без свежей копии на полдня.
        await asyncio.sleep(_INTERVAL_SEC if ok else min(_RETRY_SEC, _INTERVAL_SEC))


_RETRY_SEC = int(os.getenv("DB_BACKUP_RETRY_SEC", str(30 * 60)))
_LAST_OK_KEY = "db_backup_last_ok"


async def _seconds_until_due(pool) -> int:
    """Сколько ждать до очередного бэкапа по отметке последнего успеха (0 — пора)."""
    try:
        age = await pool.fetchval(
            "SELECT EXTRACT(EPOCH FROM (now() - updated_at)) FROM platform_settings WHERE key=$1",
            _LAST_OK_KEY)
    except Exception:
        log.warning("db_backup: отметка последнего бэкапа не прочитана — снимаю сейчас",
                    exc_info=True)
        return 0
    if age is None:
        return 0
    return max(0, int(_INTERVAL_SEC - float(age)))


async def _mark_backup_done(pool) -> None:
    try:
        await pool.execute(
            """INSERT INTO platform_settings (key, value, updated_at) VALUES ($1, 'ok', now())
               ON CONFLICT (key) DO UPDATE SET value='ok', updated_at=now()""",
            _LAST_OK_KEY)
    except Exception:
        # Без отметки следующий старт снимет лишний бэкап — это не потеря данных.
        log.warning("db_backup: отметка успеха не записана", exc_info=True)


#: За сколько интервалов без успеха бэкап считается просроченным.
_OVERDUE_FACTOR = 2


def health_words(h: dict) -> str:
    """Одна строка о состоянии бэкапа. ЧИСТАЯ.

    Три разных беды выглядели одинаково — никак: бэкапы выключены,
    бэкапы включены, но слать некуда, и бэкапы идут, но последний успех был
    позавчера. Пока владелец не видит ни одной из них, он считает, что копия
    есть.
    """
    if not h.get("enabled"):
        return "Бэкапы выключены — копии базы не снимаются"
    if not h.get("destination"):
        return "Бэкапы включены, но слать их некуда — копия никуда не уходит"
    age = h.get("age_hours")
    if age is None:
        return "Отметки об успешном бэкапе нет — неизвестно, есть ли копия"
    if h.get("overdue"):
        return f"Последний успешный бэкап {int(age)} ч назад — это дольше срока"
    return f"Последний успешный бэкап {int(age)} ч назад"


async def health(pool) -> dict:
    """Состояние бэкапов для экрана админа. Только чтение.

    РАЗРЫВ. Единственным следом бэкапа была строка platform_settings
    ('db_backup_last_ok'), и не читал её никто, кроме самого планировщика.
    Целостность данных — P0, а владелец не мог узнать, снимается ли копия
    вообще: ни экрана, ни команды, только логи.

    Секретов тут нет намеренно: ни адреса назначения, ни ключей — только
    «задано/не задано».
    """
    last_ok = None
    mark_error = ""
    try:
        last_ok = await pool.fetchval(
            "SELECT updated_at FROM platform_settings WHERE key=$1", _LAST_OK_KEY)
    except Exception as exc:  # noqa: BLE001 — причину показываем, а не прячем
        log.warning("db_backup.health: отметка не прочитана", exc_info=True)
        mark_error = str(exc)[:200]
    age_hours = None
    if last_ok is not None:
        try:
            now = datetime.now(timezone.utc)
            age_hours = max(0.0, (now - last_ok).total_seconds() / 3600.0)
        except Exception:  # noqa: BLE001
            age_hours = None
    interval_hours = _INTERVAL_SEC / 3600.0
    out = {
        "enabled": _enabled(),
        "destination": backup_chat_id() is not None,
        "encrypted": _encrypt_enabled(),
        "interval_hours": round(interval_hours, 1),
        "last_ok": last_ok.isoformat() if last_ok is not None else None,
        "age_hours": None if age_hours is None else round(age_hours, 1),
        "overdue": bool(age_hours is not None
                        and age_hours > interval_hours * _OVERDUE_FACTOR),
        "excluded_tables": len(_excluded_tables()),
        "mark_error": mark_error,
    }
    out["words"] = health_words(out)
    return out


def _cli(argv: list[str]) -> int:
    """python -m services.db_backup decrypt <вход> <выход> — снять шифр с архива."""
    if len(argv) != 3 or argv[0] != "decrypt":
        print("использование: python -m services.db_backup decrypt <вход.tar.gz.enc> <выход.tar.gz>")
        return 2
    with open(argv[1], "rb") as f:
        blob = f.read()
    with open(argv[2], "wb") as f:
        f.write(decrypt_archive(blob))
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(_cli(sys.argv[1:]))

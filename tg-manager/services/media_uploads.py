"""Картинки и видео, загруженные с устройства, — по публичной ссылке.

Поля «ссылка на медиа» в мини-аппе (аватар, фото к посту, вложение шага
сценария) принимали только https-ссылку. Отсюда файл с телефона получает
такую ссылку: /media/u/{token}. Токен длинный и случайный — ссылку нельзя
угадать, но её можно отдать Telegram и своим же загрузчикам по URL.

Тип файла определяется по первым байтам, а не по имени и не по заголовку
клиента: под видом картинки не отдать HTML или скрипт с нашего домена.
"""
from __future__ import annotations

import hashlib
import secrets

MAX_BYTES = 20 * 1024 * 1024          # одна загрузка
OWNER_QUOTA_BYTES = 300 * 1024 * 1024  # всё живое у владельца
OWNER_MAX_FILES = 200
TTL_DAYS = 7
TOKEN_LEN = 32
_CLEANUP_BATCH = 16


class UploadRejected(ValueError):
    """Отказ с русским текстом для владельца."""


def sniff_mime(head: bytes) -> str | None:
    """MIME по сигнатуре файла: картинки и видео, остальное — None. ЧИСТАЯ."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand.startswith(b"qt"):
            return "video/quicktime"
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"avif"):
            return None  # Telegram и браузеры показывают их нестабильно
        return "video/mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    return None


def valid_token(token: str) -> bool:
    return (isinstance(token, str) and len(token) == TOKEN_LEN
            and all(c.isalnum() or c in "-_" for c in token))


def public_url(public_base: str, token: str) -> str:
    return f"{public_base.rstrip('/')}/media/u/{token}"


async def store(pool, owner_id: int, blob: bytes) -> dict:
    """Сохранить файл. {token, mime, size}. UploadRejected — отказ."""
    if not blob:
        raise UploadRejected("Файл пустой")
    if len(blob) > MAX_BYTES:
        raise UploadRejected(f"Файл больше {MAX_BYTES // (1024 * 1024)} МБ")
    mime = sniff_mime(blob[:16])
    if not mime:
        raise UploadRejected("Подойдёт только картинка (JPG, PNG, WebP, GIF) "
                             "или видео (MP4, MOV, WebM)")
    fingerprint = hashlib.sha256(blob).digest()
    async with pool.acquire() as conn, conn.transaction():
        # Блокировка по владельцу: две параллельные загрузки не проскочат
        # квоту обе.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('media_uploads'), $1::int)",
                           owner_id % 2_000_000_000)
        used = await conn.fetchrow(
            """SELECT count(*) AS n, COALESCE(sum(size_bytes), 0) AS bytes,
                      (array_agg(token ORDER BY created_at DESC, token DESC) FILTER (
                          WHERE content_sha256=$3 AND created_at >= now() - interval '10 minutes'
                      ))[1] AS recent_token
               FROM media_uploads WHERE owner_id=$1
                 AND created_at >= now() - make_interval(hours => $2 * 24)""",
            owner_id, TTL_DAYS, fingerprint,
        )
        # The caller may retry after the commit but before receiving its URL.
        # Reuse only recent uploads by this owner, without extending expiration.
        if used["recent_token"]:
            return {"token": used["recent_token"], "mime": mime, "size": len(blob)}
        if used["n"] >= OWNER_MAX_FILES or used["bytes"] + len(blob) > OWNER_QUOTA_BYTES:
            raise UploadRejected("Слишком много загруженных файлов за неделю — "
                                 "старые освободят место через несколько дней")
        token = secrets.token_urlsafe(24)[:TOKEN_LEN]
        await conn.execute(
            "INSERT INTO media_uploads (token, owner_id, mime, size_bytes, data, content_sha256) "
            "VALUES ($1, $2, $3, $4, $5, $6)", token, owner_id, mime, len(blob), blob, fingerprint)
        # Quota and visibility depend on expiry, not on physical deletion.
        # A different owner holding an expired row must not stall this upload.
        await conn.execute(
            """DELETE FROM media_uploads AS stored
               USING (
                   SELECT token FROM media_uploads
                   WHERE created_at < now() - make_interval(hours => $1 * 24)
                   ORDER BY created_at
                   LIMIT $2 FOR UPDATE SKIP LOCKED
               ) AS expired
               WHERE stored.token = expired.token""",
            TTL_DAYS, _CLEANUP_BATCH,
        )
    return {"token": token, "mime": mime, "size": len(blob)}


async def find_recent(pool, owner_id: int, fingerprint: bytes) -> dict | None:
    """Read a committed link without transferring the media, changing quota or TTL."""
    row = await pool.fetchrow(
        """SELECT token, mime, size_bytes FROM media_uploads
           WHERE owner_id=$1 AND content_sha256=$2
             AND created_at >= now() - interval '10 minutes'
           ORDER BY created_at DESC, token DESC
           LIMIT 1""", owner_id, fingerprint)
    return {"token": row["token"], "mime": row["mime"], "size": row["size_bytes"]} if row else None


async def load_public(pool, token: str) -> tuple[str, bytes, int] | None:
    """MIME, bytes, and remaining cache lifetime, or None.

    Доступ — по самому токену (ссылка-ключ, как адрес входящего вебхука):
    владельца тут нет и быть не должно, Telegram качает файл без входа."""
    if not valid_token(token):
        return None
    row = await pool.fetchrow(
        """SELECT mime, data,
                  FLOOR(EXTRACT(EPOCH FROM created_at
                        + make_interval(hours => $2 * 24) - now()))::int AS ttl_seconds
           FROM media_uploads WHERE token=$1
             AND created_at >= now() - make_interval(hours => $2 * 24)""", token, TTL_DAYS)
    return (row["mime"], bytes(row["data"]), row["ttl_seconds"]) if row else None

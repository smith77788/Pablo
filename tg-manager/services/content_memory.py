"""Content Memory — история опубликованных постов на канал (антиповтор редактора).

ЗАЧЕМ. Антиповтор в services/channel_brain.repetition_check сравнивает черновик с
НЕДАВНИМИ постами КОНКРЕТНОГО канала. Раньше этой истории негде было взять:
operation_log хранит факт публикации, но не тело поста на канал. Этот модуль —
источник recent_texts: пишет тело каждого реально опубликованного поста (из
_exec_mass_publish) и отдаёт последние N для гейта качества.

Owner-scoped и fail-soft в стиле проекта:
  • сбой записи НЕ рушит публикацию (история — вспомогательный сигнал, не сама
    операция);
  • сбой чтения → пустой список. Пустая история означает «сравнивать не с чем»,
    а не «дубликат»: гейт тогда честно молчит, а не выдаёт ложную тревогу.

Тело поста — пользовательский контент; хранится по owner_id и наружу не уходит.
Ключ канала (channel_key) — тот же, что пишет путь публикации: str(channel_id).
"""
from __future__ import annotations

import logging
from datetime import datetime

log = logging.getLogger(__name__)

# Верхняя граница окна истории: антиповтору хватает нескольких десятков последних
# постов, а безлимитный LIMIT из внешнего значения — повод для тяжёлого запроса.
_MAX_WINDOW = 100
# Тело поста ограничено лимитом Telegram; режем с запасом на HTML-разметку.
_MAX_BODY = 8192


async def record_published(
    pool,
    owner_id: int,
    channel_key: str,
    body: str,
    *,
    op_id: int | None = None,
    pillar: str | None = None,
    msg_id: int | None = None,
    published_at: datetime | None = None,
) -> None:
    """Записать тело опубликованного поста в историю канала. Fail-soft: сбой не рушит публикацию.

    msg_id — id сообщения в канале: по нему виртуальный администратор потом
    спрашивает у Telegram просмотры поста (schema_v228). Если миграция ещё не
    доехала и колонки нет, пишем историю без него, а не теряем запись целиком.

    published_at — настоящая дата поста, когда в память переносится история
    канала. Без неё двадцать старых постов считались вышедшими сегодня: дневной
    предел сразу исчерпывался, и канал молчал первые сутки, а отчёт и пиковые
    часы считались по времени установки.
    """
    args = (
        int(owner_id),
        str(channel_key),
        int(op_id) if op_id is not None else None,
        (str(pillar)[:120] if pillar else None),
        str(body or "")[:_MAX_BODY],
    )
    try:
        if published_at is not None:
            await pool.execute(
                "INSERT INTO va_channel_posts(owner_id, channel_key, op_id, pillar, body, msg_id, "
                "published_at) VALUES($1,$2,$3,$4,$5,$6,$7)",
                *args, int(msg_id) if msg_id else None, published_at)
            return
        if msg_id:
            try:
                await pool.execute(
                    "INSERT INTO va_channel_posts(owner_id, channel_key, op_id, pillar, body, msg_id) "
                    "VALUES($1,$2,$3,$4,$5,$6)",
                    *args, int(msg_id),
                )
                return
            except Exception:
                log.debug("content_memory: запись с msg_id не удалась, пишу без него",
                          exc_info=True)
        await pool.execute(
            "INSERT INTO va_channel_posts(owner_id, channel_key, op_id, pillar, body) "
            "VALUES($1,$2,$3,$4,$5)",
            *args,
        )
    except Exception:
        log.debug("content_memory.record_published failed owner=%s ch=%s",
                  owner_id, channel_key, exc_info=True)


async def recent_texts(
    pool,
    owner_id: int,
    channel_key: str,
    *,
    limit: int = 20,
    strict: bool = False,
) -> list[str]:
    """Последние тела постов канала (свежие сверху). Fail-soft: сбой → []."""
    n = max(1, min(int(limit), _MAX_WINDOW))
    try:
        rows = await pool.fetch(
            "SELECT body FROM va_channel_posts "
            "WHERE owner_id=$1 AND channel_key=$2 "
            "ORDER BY published_at DESC, id DESC LIMIT $3",
            int(owner_id), str(channel_key), n,
        )
    except Exception:
        if strict:
            raise
        log.debug("content_memory.recent_texts failed owner=%s ch=%s",
                  owner_id, channel_key, exc_info=True)
        return []
    return [r["body"] for r in (rows or []) if r["body"]]


async def recent_texts_for_owner(
    pool,
    owner_id: int,
    *,
    limit: int = 20,
    strict: bool = False,
) -> list[str]:
    """Последние тела постов владельца ПО ВСЕМ каналам (свежие сверху). Fail-soft → [].

    Нужно там, где нет одного канала: массовая публикация идёт сразу во все каналы
    аккаунта, поэтому антиповтор на предпросмотре сравнивает черновик с недавними
    постами владельца вообще, а не одного канала.
    """
    n = max(1, min(int(limit), _MAX_WINDOW))
    try:
        rows = await pool.fetch(
            "SELECT body FROM va_channel_posts "
            "WHERE owner_id=$1 "
            "ORDER BY published_at DESC, id DESC LIMIT $2",
            int(owner_id), n,
        )
    except Exception:
        if strict:
            raise
        log.debug("content_memory.recent_texts_for_owner failed owner=%s",
                  owner_id, exc_info=True)
        return []
    return [r["body"] for r in (rows or []) if r["body"]]


async def recent_pillars_for_owner(
    pool,
    owner_id: int,
    *,
    limit: int = 30,
) -> list[str]:
    """Рубрики недавних публикаций владельца, СТАРЫЕ В НАЧАЛЕ (как ждёт
    channel_brain.pick_next_pillar). Fail-soft → [].

    Одна публикация = одна запись: массовая публикация в 300 каналов пишет 300
    строк с одной рубрикой, и без группировки по операции одна «Реклама»
    выглядела бы как триста реклам подряд.
    """
    n = max(1, min(int(limit), _MAX_WINDOW))
    try:
        rows = await pool.fetch(
            "SELECT pillar, MAX(published_at) AS t FROM va_channel_posts "
            "WHERE owner_id=$1 AND pillar IS NOT NULL "
            "GROUP BY COALESCE(op_id, -id), pillar "
            "ORDER BY t DESC LIMIT $2",
            int(owner_id), n,
        )
    except Exception:
        log.debug("content_memory.recent_pillars_for_owner failed owner=%s",
                  owner_id, exc_info=True)
        return []
    return [r["pillar"] for r in reversed(rows or []) if r["pillar"]]


async def recent_pillars(
    pool,
    owner_id: int,
    channel_key: str,
    *,
    limit: int = 30,
) -> list[str]:
    """Рубрики недавних постов ОДНОГО канала, СТАРЫЕ В НАЧАЛЕ. Fail-soft → [].

    Нужна администратору канала: контент-микс считается по истории этого канала,
    а не по всем каналам владельца (у каждого канала свои рубрики).
    """
    n = max(1, min(int(limit), _MAX_WINDOW))
    try:
        rows = await pool.fetch(
            "SELECT pillar FROM va_channel_posts "
            "WHERE owner_id=$1 AND channel_key=$2 AND pillar IS NOT NULL "
            "ORDER BY published_at DESC, id DESC LIMIT $3",
            int(owner_id), str(channel_key), n,
        )
    except Exception:
        log.debug("content_memory.recent_pillars failed owner=%s ch=%s",
                  owner_id, channel_key, exc_info=True)
        return []
    return [r["pillar"] for r in reversed(rows or []) if r["pillar"]]

"""«Модератор чатов» — логика и хранилище (Chatkeeper-подобный функционал).

Нашего бота добавляют администратором в чат, и он:
  • мгновенно удаляет системные уведомления (вошёл/вышел/закрепил/сменил фото…);
  • приветствует новичков (с авто-удалением приветствия);
  • модерирует: бан/мьют/кик/варны, антиспам ссылок и пересылок от не-админов.

Здесь — чистые функции (БД + классификация системных сообщений), без Telegram
API: сетевые действия (delete/ban/restrict) делает роутер bot/handlers/chat_guard.
Так логику можно проверить на живом Postgres без реального Telegram.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import asyncpg

log = logging.getLogger(__name__)

# ── Настройки по умолчанию ───────────────────────────────────────────────────
# Именно они применяются, пока оператор не переопределил их в панели /guard.
# Разумный «из коробки» профиль: как у Chatkeeper — чистим весь системный шум,
# приветствуем новичков, но агрессивный антиспам выключен (чтобы не резать живых).
DEFAULT_SETTINGS: dict[str, Any] = {
    "clean_service": True,     # общий рубильник чистки системных сообщений
    "clean_join": True,        # «X присоединился к группе»
    "clean_leave": True,       # «X покинул группу»
    "clean_other": True,       # закрепления/смена фото/названия/видеочаты и пр.
    "welcome_text": None,      # приветствие новичку (None = не слать)
    "welcome_ttl": 60,         # авто-удалить приветствие через N сек (0 = не удалять)
    "welcome_buttons": [],     # кнопки-ссылки под приветствием [{text, url}] (конструктор сообществ)
    "welcome_saved": None,     # текст выключенного кнопкой приветствия (вернётся при включении)
    "antispam_links": False,   # удалять сообщения со ссылками от не-админов
    "antispam_forward": False, # удалять пересланные сообщения от не-админов
    "max_warns": 3,            # число предупреждений до наказания
    "warn_action": "mute",     # что делать при достижении лимита: mute|ban|kick
    "mute_minutes": 60,        # длительность мьюта (для warn_action=mute и /mute без аргумента)

    # ── Антибот-капча ────────────────────────────────────────────────────────
    "captcha": False,          # спрашивать новичка «Я не бот» (мьют до прохождения)
    "captcha_timeout": 120,    # сек на прохождение; истёк → наказание
    "captcha_action": "kick",  # что делать не прошедшему: kick|ban

    # ── Антифлуд ─────────────────────────────────────────────────────────────
    "antiflood": False,        # ограничение частоты сообщений
    "flood_count": 7,          # порог сообщений…
    "flood_window": 10,        # …за столько секунд
    "flood_action": "mute",    # наказание флудеру: mute|warn|delete

    # ── Стоп-слова / антимат ─────────────────────────────────────────────────
    "stopwords": [],           # список запрещённых слов/фраз (в нижнем регистре)
    "stopwords_action": "delete",  # delete|warn|mute при совпадении

    # ── Ночной режим ─────────────────────────────────────────────────────────
    "night_mode": False,       # «закрыть» чат для не-админов в заданные часы
    "night_from": 23,          # час начала (0–23) в поясе night_tz
    "night_to": 7,             # час конца (0–23)
    "night_tz": 3,             # смещение пояса от UTC (по умолчанию МСК = +3)

    # ── Ограничение новичков ─────────────────────────────────────────────────
    "newbie_restrict": False,  # первые минуты новичку нельзя медиа/ссылки
    "newbie_minutes": 10,      # длительность ограничения
}

# Content-type'ы системных сообщений Telegram (значения aiogram ContentType).
# Разбиты на группы, чтобы уважать точечные тумблеры clean_join/leave/other.
JOIN_TYPES = {"new_chat_members"}
LEAVE_TYPES = {"left_chat_member"}
OTHER_SERVICE_TYPES = {
    "new_chat_title", "new_chat_photo", "delete_chat_photo",
    "group_chat_created", "supergroup_chat_created", "channel_chat_created",
    "message_auto_delete_timer_changed", "pinned_message",
    "proximity_alert_triggered",
    "video_chat_scheduled", "video_chat_started", "video_chat_ended",
    "video_chat_participants_invited",
    "forum_topic_created", "forum_topic_edited", "forum_topic_closed",
    "forum_topic_reopened", "general_forum_topic_hidden",
    "general_forum_topic_unhidden",
    "write_access_allowed", "boost_added", "giveaway_created",
}
ALL_SERVICE_TYPES = JOIN_TYPES | LEAVE_TYPES | OTHER_SERVICE_TYPES


def merge_settings(raw: Any) -> dict[str, Any]:
    """Слить сохранённые настройки с дефолтами (недостающие ключи → дефолт)."""
    out = dict(DEFAULT_SETTINGS)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in out:
                out[k] = v
    return out


def should_delete_service(content_type: str, settings: dict[str, Any]) -> bool:
    """Нужно ли удалять системное сообщение данного типа при этих настройках.

    Чистая функция — сердце «мгновенного удаления уведомлений». Уважает общий
    рубильник clean_service и точечные clean_join/clean_leave/clean_other.
    """
    if not settings.get("clean_service", True):
        return False
    if content_type in JOIN_TYPES:
        return bool(settings.get("clean_join", True))
    if content_type in LEAVE_TYPES:
        return bool(settings.get("clean_leave", True))
    if content_type in OTHER_SERVICE_TYPES:
        return bool(settings.get("clean_other", True))
    return False


# ── Антифлуд (in-memory скользящее окно на процесс) ───────────────────────────
# Бот — единый процесс (polling), поэтому окна держим в памяти: без БД-раунда на
# каждое сообщение. Ключ — (chat_id, user_id) → список меток времени.
_FLOOD: dict[tuple[int, int], list[float]] = {}
_FLOOD_MAX_KEYS = 20000  # страховка от неограниченного роста памяти


def flood_hit(chat_id: int, user_id: int, now: float, count: int,
              window: float) -> bool:
    """Зарегистрировать сообщение и сказать, флудит ли пользователь.

    True, если в последнем окне `window` сек набралось ≥ `count` сообщений.
    Старые метки вне окна выбрасываются на каждом вызове (окно самоочищается).
    """
    if count <= 0 or window <= 0:
        return False
    if len(_FLOOD) > _FLOOD_MAX_KEYS:
        _FLOOD.clear()  # аварийный сброс — лучше забыть счётчики, чем течь по памяти
    key = (int(chat_id), int(user_id))
    buf = _FLOOD.setdefault(key, [])
    cutoff = now - window
    buf[:] = [t for t in buf if t >= cutoff]
    buf.append(now)
    return len(buf) >= count


def flood_reset(chat_id: int, user_id: int) -> None:
    """Сбросить окно (после наказания — чтобы не наказывать повторно тем же залпом)."""
    _FLOOD.pop((int(chat_id), int(user_id)), None)


# ── Стоп-слова / антимат ──────────────────────────────────────────────────────

def find_stopword(text: str, stopwords: Any) -> str | None:
    """Найти первое сработавшее стоп-слово в тексте (или None).

    Одиночные слова матчатся по границам слова (юникод), поэтому «привет» НЕ ловит
    на слове «приветствие»; фразы (со пробелом) — как подстрока. Регистронезависимо.
    """
    if not text or not stopwords:
        return None
    low = text.lower()
    for raw in stopwords:
        w = str(raw).strip().lower()
        if not w:
            continue
        if " " in w:
            if w in low:
                return w
        else:
            # \b не работает с кириллицей одинаково во всех случаях — используем
            # границы «не буква/цифра» вручную через lookaround по \w (re.UNICODE).
            if re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", low, re.UNICODE):
                return w
    return None


# ── Ночной режим ──────────────────────────────────────────────────────────────

def is_night(settings: dict[str, Any], dt_utc) -> bool:
    """Активен ли сейчас ночной режим (чат «закрыт» для не-админов).

    Часы заданы в поясе night_tz (смещение от UTC). Поддерживает переход через
    полночь (например 23→7). from == to трактуется как «выключено» (0 часов).
    """
    if not settings.get("night_mode"):
        return False
    try:
        offset = int(settings.get("night_tz", 3))
        frm = int(settings.get("night_from", 23)) % 24
        to = int(settings.get("night_to", 7)) % 24
    except (TypeError, ValueError):
        return False
    if frm == to:
        return False
    h = (dt_utc.hour + offset) % 24
    if frm < to:
        return frm <= h < to
    return h >= frm or h < to  # окно через полночь


# ── Хранилище чатов под охраной ──────────────────────────────────────────────

# Служебный @GroupAnonymousBot: от его имени Telegram присылает действия
# анонимного администратора группы. Это не человек — владельцем чата он не бывает.
ANON_ADMIN_ID = 1087968824


def owner_of(user: Any) -> int:
    """id человека, который добавил бота, — или 0, если человек неизвестен.

    Анонимный админ приходит как @GroupAnonymousBot, канал — как сам канал;
    приписать чат им нельзя, иначе владелец его никогда не увидит."""
    uid = int(getattr(user, "id", 0) or 0)
    if uid <= 0 or uid == ANON_ADMIN_ID or getattr(user, "is_bot", False):
        return 0
    return uid


async def register_chat(pool: asyncpg.Pool, owner_id: int, chat_id: int,
                        title: str = "", username: str = "") -> dict[str, Any]:
    """Поставить чат под охрану (или переактивировать/обновить мету).

    Идемпотентно: повторная выдача админки не сбрасывает уже настроенные
    settings — только реактивирует и освежает title/username.

    Владелец не перезаписывается: чат, подхваченный без владельца (самолечение
    по факту прав, анонимный админ), получает его при первой выдаче админки
    известным человеком. Чужой человек, повторно выдавший права, чат не забирает.
    """
    row = await pool.fetchrow(
        """INSERT INTO guard_chats(owner_id, chat_id, title, username, is_active, settings)
           VALUES($1,$2,$3,$4,TRUE,$5::jsonb)
           ON CONFLICT (chat_id) DO UPDATE SET
             is_active=TRUE,
             owner_id=CASE WHEN guard_chats.owner_id IN (0, $6) AND EXCLUDED.owner_id > 0
                           THEN EXCLUDED.owner_id ELSE guard_chats.owner_id END,
             title=COALESCE(NULLIF(EXCLUDED.title,''), guard_chats.title),
             username=COALESCE(NULLIF(EXCLUDED.username,''), guard_chats.username),
             updated_at=now()
           RETURNING id, owner_id, chat_id, title, username, is_active, settings""",
        owner_id, chat_id, title or "", username or "", json.dumps(DEFAULT_SETTINGS),
        ANON_ADMIN_ID)
    d = dict(row)
    d["settings"] = merge_settings(d.get("settings"))
    return d


async def migrate_chat(pool: asyncpg.Pool, old_id: int, new_id: int) -> bool:
    """Группа стала супергруппой: у неё новый id, а охрана, настройки и владелец
    остались на старом. Переносим их на новый id (строку, которую самолечение
    уже могло завести без владельца, дополняем). True — было что переносить."""
    async with pool.acquire() as conn, conn.transaction():
        old = await conn.fetchrow(
            "SELECT owner_id, title, username, settings FROM guard_chats "
            "WHERE chat_id=$1 FOR UPDATE", old_id)
        if not old:
            return False
        await conn.execute(
            """INSERT INTO guard_chats(owner_id, chat_id, title, username, is_active, settings)
               VALUES($1,$2,$3,$4,TRUE,$5::jsonb)
               ON CONFLICT (chat_id) DO UPDATE SET
                 owner_id=CASE WHEN guard_chats.owner_id IN (0, $6)
                               THEN EXCLUDED.owner_id ELSE guard_chats.owner_id END,
                 title=COALESCE(NULLIF(guard_chats.title,''), EXCLUDED.title),
                 username=COALESCE(NULLIF(guard_chats.username,''), EXCLUDED.username),
                 settings=EXCLUDED.settings, is_active=TRUE, updated_at=now()""",
            int(old["owner_id"] or 0), new_id, old["title"] or "", old["username"] or "",
            json.dumps(merge_settings(old["settings"])), ANON_ADMIN_ID)
        # Старого чата больше нет (Telegram его закрыл) — в списке владельца он
        # висел бы мёртвой строкой рядом с живой.
        await conn.execute("DELETE FROM guard_chats WHERE chat_id=$1", old_id)
    return True


async def deactivate_chat(pool: asyncpg.Pool, chat_id: int) -> None:
    """Снять чат с охраны (бота убрали/разжаловали) — настройки сохраняем."""
    await pool.execute(
        "UPDATE guard_chats SET is_active=FALSE, updated_at=now() WHERE chat_id=$1",
        chat_id)


async def get_chat(pool: asyncpg.Pool, chat_id: int) -> dict[str, Any] | None:
    """Вернуть чат под охраной (с влитыми настройками) или None."""
    row = await pool.fetchrow(
        "SELECT id, owner_id, chat_id, title, username, is_active, settings "
        "FROM guard_chats WHERE chat_id=$1", chat_id)
    if not row:
        return None
    d = dict(row)
    d["settings"] = merge_settings(d.get("settings"))
    return d


async def is_guarded(pool: asyncpg.Pool, chat_id: int) -> dict[str, Any] | None:
    """Активна ли охрана чата: вернуть чат если is_active, иначе None."""
    d = await get_chat(pool, chat_id)
    if d and d.get("is_active"):
        return d
    return None


async def count_chats(pool: asyncpg.Pool, owner_id: int) -> int:
    """Сколько всего чатов под охраной — итог для подписи «показаны N из M»."""
    return int(await pool.fetchval(
        "SELECT COUNT(*) FROM guard_chats WHERE owner_id=$1", owner_id) or 0)


async def list_chats(pool: asyncpg.Pool, owner_id: int,
                     limit: int | None = None,
                     offset: int = 0) -> list[dict[str, Any]]:
    """Чаты под охраной — страницей, если страница запрошена.

    Две правки против прежнего «забрать всё и порезать в памяти».

    Первая: сортировка ПОЛНАЯ. `ORDER BY updated_at DESC` сама по себе
    неоднозначна — настройки нескольких чатов правятся в одну секунду, и у
    равных значений порядок между запросами не определён, то есть на границе
    страницы чат либо пропадает, либо показывается дважды. Добивка идёт по
    `chat_id`: он уникален в пределах владельца (schema_v168, UNIQUE
    (owner_id, chat_id)).

    Вторая: обрезка в БАЗЕ. Срез в памяти означает, что владелец с тысячей
    охраняемых чатов на каждое открытие экрана тянет из базы тысячу строк с
    jsonb-настройками, чтобы показать пятьдесят.

    `limit=None` оставлен для вызывающих, которым нужен весь список (меню
    бота), чтобы перенос не менял их поведение.
    """
    sql = ("SELECT id, owner_id, chat_id, title, username, is_active, settings "
           "FROM guard_chats WHERE owner_id=$1 "
           "ORDER BY updated_at DESC, chat_id")
    args: list[Any] = [owner_id]
    if limit is not None:
        args.append(max(1, min(int(limit), 500)))
        args.append(max(0, int(offset or 0)))
        sql += f" LIMIT ${len(args) - 1} OFFSET ${len(args)}"
    rows = await pool.fetch(sql, *args)
    out = []
    for r in rows:
        d = dict(r)
        d["settings"] = merge_settings(d.get("settings"))
        out.append(d)
    return out


async def set_setting(pool: asyncpg.Pool, chat_id: int, key: str,
                      value: Any) -> dict[str, Any]:
    """Изменить один ключ настроек и вернуть свежий полный набор."""
    if key not in DEFAULT_SETTINGS:
        raise ValueError(f"неизвестная настройка: {key}")
    cur = await get_chat(pool, chat_id)
    settings = dict(cur["settings"]) if cur else dict(DEFAULT_SETTINGS)
    settings[key] = value
    await pool.execute(
        "UPDATE guard_chats SET settings=$2::jsonb, updated_at=now() WHERE chat_id=$1",
        chat_id, json.dumps(settings))
    return settings


async def set_settings(pool: asyncpg.Pool, chat_id: int,
                       values: dict[str, Any]) -> dict[str, Any]:
    """Изменить несколько ключей одной записью (пресет защиты). Свежий набор."""
    unknown = [k for k in values if k not in DEFAULT_SETTINGS]
    if unknown:
        raise ValueError(f"неизвестная настройка: {unknown[0]}")
    cur = await get_chat(pool, chat_id)
    settings = dict(cur["settings"]) if cur else dict(DEFAULT_SETTINGS)
    settings.update(values)
    await pool.execute(
        "UPDATE guard_chats SET settings=$2::jsonb, updated_at=now() WHERE chat_id=$1",
        chat_id, json.dumps(settings))
    return settings


async def toggle_setting(pool: asyncpg.Pool, chat_id: int, key: str) -> dict[str, Any]:
    """Инвертировать булев тумблер настроек. Возвращает свежий набор."""
    cur = await get_chat(pool, chat_id)
    settings = dict(cur["settings"]) if cur else dict(DEFAULT_SETTINGS)
    settings[key] = not bool(settings.get(key))
    await pool.execute(
        "UPDATE guard_chats SET settings=$2::jsonb, updated_at=now() WHERE chat_id=$1",
        chat_id, json.dumps(settings))
    return settings


# ── Предупреждения (/warn) ───────────────────────────────────────────────────

async def add_warning(pool: asyncpg.Pool, chat_id: int, user_id: int) -> int:
    """Добавить предупреждение пользователю в чате. Возвращает новый счётчик."""
    return int(await pool.fetchval(
        """INSERT INTO guard_warnings(chat_id, user_id, warns, updated_at)
           VALUES($1,$2,1,now())
           ON CONFLICT (chat_id, user_id) DO UPDATE SET
             warns=guard_warnings.warns+1, updated_at=now()
           RETURNING warns""",
        chat_id, user_id))


async def get_warnings(pool: asyncpg.Pool, chat_id: int, user_id: int) -> int:
    """Текущее число предупреждений пользователя."""
    return int(await pool.fetchval(
        "SELECT warns FROM guard_warnings WHERE chat_id=$1 AND user_id=$2",
        chat_id, user_id) or 0)


async def cleanup_warning_snapshot(pool: asyncpg.Pool, chat_id: int) -> list[dict[str, Any]]:
    """Recent explicit moderation evidence, never inferred profile attributes."""
    rows = await pool.fetch(
        """SELECT user_id, warns FROM guard_warnings
           WHERE chat_id=$1 AND warns >= 2
             AND updated_at >= now() - interval '30 days'
           ORDER BY warns DESC, updated_at DESC, user_id
           LIMIT 6""", chat_id,
    )
    return [dict(row) for row in rows]


async def list_warnings(pool: asyncpg.Pool, chat_id: int,
                        limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Все предупреждённые в чате — страницей, самые злостные сверху.

    `cleanup_warning_snapshot` отдаёт шесть строк с двумя и более варнами для
    своей задачи (доказательство модерации), а полного списка не было ни у
    кого: снять варн можно было только командой `/unwarn` в ответ на сообщение
    человека, то есть найдя это сообщение в чате. Кому их вообще выдали,
    владелец посмотреть не мог.
    """
    rows = await pool.fetch(
        """SELECT user_id, warns, updated_at FROM guard_warnings
           WHERE chat_id=$1 AND warns > 0
           ORDER BY warns DESC, updated_at DESC, chat_id, user_id
           LIMIT $2 OFFSET $3""",
        chat_id, max(1, min(int(limit or 50), 500)), max(0, int(offset or 0)))
    return [dict(r) for r in rows]


async def count_warnings(pool: asyncpg.Pool, chat_id: int) -> int:
    """Сколько человек в чате с непогашенными предупреждениями."""
    return int(await pool.fetchval(
        "SELECT COUNT(*) FROM guard_warnings WHERE chat_id=$1 AND warns > 0",
        chat_id) or 0)


async def reset_warnings(pool: asyncpg.Pool, chat_id: int, user_id: int) -> None:
    """Обнулить предупреждения (снятие /unwarn или после наказания)."""
    await pool.execute(
        "DELETE FROM guard_warnings WHERE chat_id=$1 AND user_id=$2",
        chat_id, user_id)


# ── Ожидающие капчу новички ──────────────────────────────────────────────────
# Персистентно (переживает рестарт), чтобы фоновый сметатель докинул кик тем,
# кто не прошёл капчу, даже если бот перезапускался.

async def captcha_add(pool: asyncpg.Pool, chat_id: int, user_id: int,
                      captcha_msg_id: int, timeout: int, action: str = "kick") -> None:
    """Записать новичка как «ожидает капчу» с дедлайном now()+timeout."""
    await pool.execute(
        """INSERT INTO guard_captcha_pending
             (chat_id, user_id, captcha_msg_id, expires_at, action)
           VALUES($1,$2,$3, now() + ($4 || ' seconds')::interval, $5)
           ON CONFLICT (chat_id, user_id) DO UPDATE SET
             captcha_msg_id=EXCLUDED.captcha_msg_id,
             expires_at=EXCLUDED.expires_at, action=EXCLUDED.action""",
        chat_id, user_id, captcha_msg_id, str(int(timeout)), action)


async def captcha_get(pool: asyncpg.Pool, chat_id: int, user_id: int) -> dict[str, Any] | None:
    """Вернуть запись ожидания капчи (или None)."""
    row = await pool.fetchrow(
        "SELECT chat_id, user_id, captcha_msg_id, action FROM guard_captcha_pending "
        "WHERE chat_id=$1 AND user_id=$2", chat_id, user_id)
    return dict(row) if row else None


async def captcha_resolve(pool: asyncpg.Pool, chat_id: int, user_id: int) -> dict[str, Any] | None:
    """Снять новичка с ожидания (прошёл капчу). Возвращает удалённую запись."""
    row = await pool.fetchrow(
        "DELETE FROM guard_captcha_pending WHERE chat_id=$1 AND user_id=$2 "
        "RETURNING chat_id, user_id, captcha_msg_id, action", chat_id, user_id)
    return dict(row) if row else None


async def captcha_pop_expired(pool: asyncpg.Pool, limit: int = 50) -> list[dict[str, Any]]:
    """Забрать и удалить просроченные записи (для фонового наказания)."""
    rows = await pool.fetch(
        """DELETE FROM guard_captcha_pending
           WHERE ctid IN (
             SELECT ctid FROM guard_captcha_pending
             WHERE expires_at <= now() ORDER BY expires_at LIMIT $1)
           RETURNING chat_id, user_id, captcha_msg_id, action""",
        limit)
    return [dict(r) for r in rows]

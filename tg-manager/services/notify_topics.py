"""Темы уведомлений: каждое уведомление владельцу — в свою вкладку.

ЗАЧЕМ. Все уведомления падали одной лентой в личку бота: итог операции,
новый лид, ограничение аккаунта и ежедневная сводка шли вперемешку, и важное
терялось. Владелец попросил (23.12.2026): торговля и лиды — в одной вкладке,
операции — в другой, сбои — в третьей, статистика — в четвёртой; а у каждого
магазина или проекта — своя ветка, куда приходит только его.

КАК. Telegram даёт темы двумя способами, владелец выбирает в мини-аппе:
  • «dm» — темы прямо в личке с ботом (Bot API 9.4: createForumTopic в личном
    чате). Работает, только если у бота включён Threaded Mode в @BotFather
    (getMe → has_topics_enabled);
  • «group» — своя группа с темами (форум), где бот админ с правом
    «Управление темами». Её видят все участники группы.
Режим «off» (по умолчанию) — всё как раньше, одной лентой в личке.

Тема создаётся при первом уведомлении своего вида и запоминается
(notification_topic_threads). Вид уведомления — его ключ настройки (`pref`),
карта — PREF_CATEGORY. Если у уведомления есть проект (магазин), а у владельца
включены ветки проектов, оно идёт в ветку проекта с пометкой вида.

ЗАПАСНОЙ ПУТЬ. Тема удалена — создаём заново один раз. Группа пропала, у бота
отняли права, Threaded Mode выключили — уведомление уходит в личку как раньше,
а причина пишется в last_error и видна на экране настроек. Потерять
уведомление из-за тем нельзя: сетевые сбои и ошибки разметки поднимаются к
вызывающему, у которого есть свои повторы и очередь доставки.

Одна дверь: db.notify_if_enabled, очередь доставки, сводка тихих часов и
ежедневные отчёты зовут `send` / `prepare` отсюда.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)

# Вид → (название темы, цвет значка). Цвета — из шести, что разрешает Telegram.
CATEGORIES: dict[str, tuple[str, int]] = {
    "sales": ("💰 Торговля и лиды", 9367192),
    "ops": ("⚙️ Операции", 7322096),
    "alerts": ("🚨 Сбои и защита", 16478047),
    "stats": ("📊 Статистика и отчёты", 16766590),
    "advice": ("💡 Советы", 13338331),
    "system": ("🛠 Сервис", 16749490),
}
PROJECT_COLOR = 7322096

# Internal delivery marker, not a selectable group category. The existing
# notification_outbox.topic column preserves it through transport retries.
OWNER_SECURITY_DM = "owner_security_dm"

# Older queued receipts have no marker. Match generated headings or the
# fixed anti-phishing suffix, never the actual owner's phrase or device data.
_LEGACY_OWNER_SECURITY_HEADS = (
    "🔐 <b>Вход в Infragram с нового устройства</b>",
    "🌍 <b>Вход в Infragram из новой страны</b>",
    "🧯 <b>Важное действие в Infragram</b>",
    "⚠️ <b>Кто-то пытался войти в аккаунт</b>",
    "🚨 <b>Вход на my.telegram.org</b>",
    "🚨 <b>Запрошено удаление аккаунта</b>",
    "🛡 <b>Чужой сброс пароля 2FA отменён</b>",
    "🚨 <b>Кто-то сбрасывает пароль 2FA</b>",
    "🚨 <b>Пароль 2FA сменили не через Infragram</b>",
    "🚨 <b>С аккаунта сняли пароль 2FA</b>",
    "⚠️ <b>Почта восстановления пароля</b>",
    "⚠️ Событие безопасности на аккаунте <b>",
)


def security_outbox_topic(pref: str, text: str, topic: str | None) -> str | None:
    if pref == "restriction" and ("\n\n🔑 Ваше слово:" in text
                                  or text.startswith(_LEGACY_OWNER_SECURITY_HEADS)):
        return OWNER_SECURITY_DM
    return topic

# Что приходит в каждую тему — подпись для экрана настроек.
CATEGORY_HINTS: dict[str, str] = {
    "sales": "новые лиды и заказы магазина, ответы клиентов, напоминания CRM, "
             "посетители адреса агента, подписчики ботов",
    "ops": "итоги и ход операций, черновики постов администратора канала",
    "alerts": "ограничения и защита аккаунтов, паузы Telegram, мёртвые прокси, входы в аккаунт, "
              "сбои администратора канала и ИИ",
    "stats": "ежедневные и недельные сводки, позиции в поиске, изменения у отслеживаемых",
    "advice": "советы, куратор знаний и разбор диалогов ботов-продавцов",
    "system": "выпуски сервиса и Telegram, подписка и всё остальное",
}

# Ключ настройки уведомления → тема. Неизвестный ключ — «Сервис», а не потеря.
PREF_CATEGORY: dict[str, str] = {
    "leads": "sales", "lead_reply": "sales", "lead_reminder": "sales",
    "new_user": "sales", "mp_shop": "sales", "crm_inbox": "sales",
    "op_complete": "ops", "op_started": "ops", "op_done": "ops",
    "restriction": "alerts", "flood_warning": "alerts",
    "reports": "stats", "position_change": "stats", "digest": "stats",
    "advice": "advice",
    "deploy": "system", "subscription": "system",
    "follow_change": "stats",
}

MODES = ("off", "dm", "group")

# Режим каждой темы. Владелец переключает его кнопками в самой теме, командами
# /loud /quiet /batch там же или в мини-аппе.
TOPIC_MODES = ("loud", "quiet", "batch")
TOPIC_MODE_LABELS: dict[str, str] = {
    "loud": "🔔 Со звуком",
    "quiet": "🔕 Без звука",
    "batch": "🗂 Сводкой раз в час",
}
BATCH_EVERY_S = 3600
_BATCH_MAX_ROWS = 200
_DIGEST_BUDGET = 3800
_SETTINGS_TTL_S = 60.0
_MAX_TOPIC_NAME = 128

# Процесс один (main.py поднимает и бота, и мини-апп), поэтому кэш настроек
# сбрасывается сохранением на экране сразу, а TTL — страховка.
_settings_cache: dict[int, tuple[float, dict | None]] = {}
_topic_locks: dict[tuple[int, int, str], asyncio.Lock] = {}
# Тема не создалась (Threaded Mode выключен, нет прав): не дёргаем Telegram на
# каждом уведомлении, а пробуем снова через паузу. До неё — личка.
_CREATE_RETRY_S = 600.0
_create_failed_until: dict[tuple[int, int], float] = {}


def category_for(pref: str) -> str:
    """Тема для ключа настройки. ЧИСТАЯ."""
    return PREF_CATEGORY.get(str(pref or ""), "system")


def category_label(pref: str) -> str:
    return CATEGORIES[category_for(pref)][0]


def invalidate(owner_id: int | None = None) -> None:
    """Забыть закэшированные настройки и паузы (после сохранения на экране)."""
    if owner_id is None:
        _settings_cache.clear()
        _create_failed_until.clear()
        return
    _settings_cache.pop(int(owner_id), None)
    for k in [k for k in _create_failed_until if k[0] == int(owner_id)]:
        _create_failed_until.pop(k, None)


def _parse_settings(row) -> dict | None:
    """Строка notification_topic_settings → настройки или None (темы выключены). ЧИСТАЯ."""
    if row is None:
        return None
    try:
        mode = row["mode"]
    except Exception:
        return None
    if mode not in ("dm", "group"):
        return None
    try:
        group_chat_id = row["group_chat_id"]
        per_project = row["per_project"]
    except Exception:
        return None
    if mode == "group" and not group_chat_id:
        return None
    return {"mode": mode,
            "group_chat_id": int(group_chat_id) if group_chat_id else None,
            "per_project": bool(per_project) if per_project is not None else True,
            "categories": parse_categories(_row_get(row, "categories")),
            "topic_modes": parse_topic_modes(_row_get(row, "topic_modes"))}


def parse_topic_modes(raw) -> dict[str, str]:
    """Режимы тем из JSONB: только известные, «со звуком» не хранится. ЧИСТАЯ."""
    if isinstance(raw, str):
        import json
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items()
            if str(v) in TOPIC_MODES and str(v) != "loud"}


def topic_mode(settings: dict | None, key: str) -> str:
    """Режим темы по её ключу. ЧИСТАЯ."""
    return ((settings or {}).get("topic_modes") or {}).get(key, "loud")


def _row_get(row, key):
    try:
        return row[key]
    except Exception:
        return None


def parse_categories(raw) -> frozenset | None:
    """Какие виды раскладывать по темам. None — все (по умолчанию). ЧИСТАЯ."""
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = [x for x in raw.strip("{}").split(",") if x]
    try:
        return frozenset(str(x) for x in raw if str(x) in CATEGORIES)
    except TypeError:
        return None


async def load_settings(pool, owner_id: int, *, fresh: bool = False) -> dict | None:
    """Настройки тем владельца или None. Никогда не бросает: сбой — личка, как раньше."""
    uid = int(owner_id)
    now = time.monotonic()
    hit = _settings_cache.get(uid)
    if not fresh and hit and hit[0] > now:
        return hit[1]
    settings = None
    try:
        row = await pool.fetchrow(
            "SELECT * FROM notification_topic_settings WHERE owner_id=$1", uid)
        settings = _parse_settings(row)
    except Exception:
        log.debug("notify_topics: настройки не прочитаны owner=%s", uid, exc_info=True)
    if len(_settings_cache) > 10000:
        _settings_cache.clear()
    _settings_cache[uid] = (now + _SETTINGS_TTL_S, settings)
    return settings


async def _get_thread(pool, owner_id: int, chat_id: int, key: str) -> int | None:
    val = await pool.fetchval(
        "SELECT thread_id FROM notification_topic_threads "
        "WHERE owner_id=$1 AND chat_id=$2 AND topic_key=$3", int(owner_id), int(chat_id), key)
    return int(val) if val else None


async def _get_thread_title(pool, owner_id: int, chat_id: int, key: str) -> str:
    try:
        return str(await pool.fetchval(
            "SELECT title FROM notification_topic_threads "
            "WHERE owner_id=$1 AND chat_id=$2 AND topic_key=$3",
            int(owner_id), int(chat_id), key) or "")
    except Exception:
        return ""


async def list_threads(pool, owner_id: int, chat_id: int) -> list[dict]:
    """Созданные темы в чате тем: ключ, название, номер. Сбой — пусто."""
    try:
        rows = await pool.fetch(
            "SELECT topic_key, title, thread_id FROM notification_topic_threads "
            "WHERE owner_id=$1 AND chat_id=$2 ORDER BY created_at", int(owner_id), int(chat_id))
    except Exception:
        log.debug("notify_topics: список тем не прочитан owner=%s", owner_id, exc_info=True)
        return []
    return [{"key": r["topic_key"], "title": r["title"], "thread_id": int(r["thread_id"])}
            for r in rows]


async def forget_threads(pool, owner_id: int, chat_id: int) -> int:
    """Забыть все темы чата: следующие уведомления создадут их заново."""
    res = await pool.execute(
        "DELETE FROM notification_topic_threads WHERE owner_id=$1 AND chat_id=$2",
        int(owner_id), int(chat_id))
    invalidate(owner_id)
    try:
        return int(str(res).split()[-1])
    except (ValueError, IndexError):
        return 0


async def _save_thread(pool, owner_id: int, chat_id: int, key: str, thread_id: int,
                       title: str) -> int:
    """Запомнить тему. Успел другой процесс — вернуть его тему (наша останется пустой)."""
    saved = await pool.fetchval(
        "INSERT INTO notification_topic_threads (owner_id, chat_id, topic_key, thread_id, title) "
        "VALUES ($1, $2, $3, $4, $5) "
        "ON CONFLICT (owner_id, chat_id, topic_key) DO NOTHING RETURNING thread_id",
        int(owner_id), int(chat_id), key, int(thread_id), title[:_MAX_TOPIC_NAME])
    if saved:
        return int(saved)
    return await _get_thread(pool, owner_id, chat_id, key) or int(thread_id)


async def _forget_thread(pool, owner_id: int, chat_id: int, key: str, thread_id: int) -> None:
    try:
        await pool.execute(
            "DELETE FROM notification_topic_threads "
            "WHERE owner_id=$1 AND chat_id=$2 AND topic_key=$3 AND thread_id=$4",
            int(owner_id), int(chat_id), key, int(thread_id))
    except Exception:
        log.debug("notify_topics: тема не забыта owner=%s", owner_id, exc_info=True)


async def _mark_error(pool, owner_id: int, error: str | None) -> None:
    try:
        await pool.execute(
            "UPDATE notification_topic_settings SET last_error=$2, last_error_at="
            "CASE WHEN $2::text IS NULL THEN last_error_at ELSE now() END "
            "WHERE owner_id=$1 AND last_error IS DISTINCT FROM $2::text",
            int(owner_id), (error or None) and str(error)[:300])
    except Exception:
        log.debug("notify_topics: причина не записана owner=%s", owner_id, exc_info=True)


# ── Проект (магазин) уведомления ───────────────────────────────────────────

def _clean_label(raw) -> str:
    return " ".join(str(raw or "").split())[:100]


async def _project_for_account(pool, owner_id: int, account_id: int) -> dict | None:
    label = _clean_label(await pool.fetchval(
        "SELECT project FROM tg_accounts WHERE id=$1 AND owner_id=$2",
        int(account_id), int(owner_id)))
    if not label:
        return None
    return {"key": "acc:" + label.lower(), "title": label}


async def _project_for_network(pool, owner_id: int, network_id: int) -> dict | None:
    name = _clean_label(await pool.fetchval(
        "SELECT name FROM network_instances WHERE id=$1 AND owner_id=$2",
        int(network_id), int(owner_id)))
    if not name:
        return None
    return {"key": f"net:{int(network_id)}", "title": name}


async def _project_for_bot(pool, owner_id: int, bot_id: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT ni.id, ni.name FROM network_nodes nn "
        "JOIN network_instances ni ON ni.id = nn.instance_id "
        "WHERE ni.owner_id=$1 AND nn.node_type='bot' AND nn.ref_id=$2 "
        "ORDER BY ni.id LIMIT 1", int(owner_id), int(bot_id))
    if not row or not _clean_label(row["name"]):
        return None
    return {"key": f"net:{int(row['id'])}", "title": _clean_label(row["name"])}


async def _project_for_op(pool, owner_id: int, op_id: int) -> dict | None:
    """Проект операции: сеть из параметров, иначе общий проект её аккаунтов."""
    row = await pool.fetchrow(
        "SELECT params->>'project_id' AS project_id, "
        "COALESCE(params->>'acc_id', params->>'account_id') AS acc_id, "
        "CASE WHEN jsonb_typeof(params->'account_ids') = 'array' "
        "     THEN params->'account_ids' END::text AS account_ids "
        "FROM operation_queue WHERE id=$1 AND owner_id=$2", int(op_id), int(owner_id))
    if not row:
        return None
    pid = str(row["project_id"] or "")
    if pid.isdigit():
        found = await _project_for_network(pool, owner_id, int(pid))
        if found:
            return found
    ids: list[int] = []
    acc = str(row["acc_id"] or "")
    if acc.isdigit():
        ids.append(int(acc))
    raw_ids = row["account_ids"]
    if raw_ids:
        import json
        try:
            ids.extend(int(x) for x in json.loads(raw_ids)[:500] if str(x).isdigit())
        except (ValueError, TypeError):
            log.debug("notify_topics: account_ids операции %s не разобраны", op_id)
    if not ids:
        return None
    labels = await pool.fetch(
        "SELECT DISTINCT project FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])",
        int(owner_id), sorted(set(ids)))
    names = {_clean_label(r["project"]) for r in labels}
    if len(names) != 1 or "" in names:
        return None  # аккаунты из разных проектов или без проекта — тема вида
    label = names.pop()
    return {"key": "acc:" + label.lower(), "title": label}


def _link_hint(link) -> dict | None:
    """Дверь строки ленты → подсказка проекта. ЧИСТАЯ."""
    if not isinstance(link, dict):
        return None
    fn, arg = link.get("fn"), link.get("arg")
    try:
        num = int(arg)
    except (TypeError, ValueError):
        return None
    if fn == "openOpDetail":
        return {"op_id": num}
    if fn in ("openAccount", "openAccountSessions"):
        return {"account_id": num}
    return None


async def resolve_project(pool, owner_id: int, project=None, link=None) -> dict | None:
    """Проект уведомления по подсказке: готовый {key,title}, account_id, op_id, bot_id,
    network_id или дверь ленты. Никогда не бросает."""
    hint = project if isinstance(project, dict) else _link_hint(link)
    if not hint:
        return None
    try:
        if hint.get("key") and hint.get("title"):
            return {"key": str(hint["key"])[:120], "title": _clean_label(hint["title"])}
        if hint.get("account_id"):
            return await _project_for_account(pool, owner_id, int(hint["account_id"]))
        if hint.get("op_id"):
            return await _project_for_op(pool, owner_id, int(hint["op_id"]))
        if hint.get("network_id"):
            return await _project_for_network(pool, owner_id, int(hint["network_id"]))
        if hint.get("bot_id"):
            return await _project_for_bot(pool, owner_id, int(hint["bot_id"]))
    except Exception:
        log.debug("notify_topics: проект не определён owner=%s", owner_id, exc_info=True)
    return None


async def outbox_project(pool, owner_id: int, project=None, link=None) -> dict | None:
    """Проект для очереди доставки — только если ветки проектов включены."""
    settings = await load_settings(pool, int(owner_id))
    if not settings or not settings.get("per_project", True):
        return None
    return await resolve_project(pool, int(owner_id), project, link)


# ── Куда слать ─────────────────────────────────────────────────────────────

@dataclass
class Target:
    chat_id: int
    thread_id: int | None = None
    mode: str = "off"
    topic_key: str = ""
    prefix: str = ""
    topic_mode: str = "loud"


def topic_name(key: str, project: dict | None = None) -> tuple[str, int]:
    """Название и цвет темы. ЧИСТАЯ."""
    if key.startswith("p:deal:") and project:
        # Сделка с клиентом (services/sales_desk.deal_project): своя тема на клиента.
        return ("💬 " + project["title"])[:_MAX_TOPIC_NAME], CATEGORIES["sales"][1]
    if key.startswith("p:") and project:
        return ("🗂 " + project["title"])[:_MAX_TOPIC_NAME], PROJECT_COLOR
    cat = key[2:] if key.startswith("c:") else "system"
    return CATEGORIES.get(cat, CATEGORIES["system"])


def intro_text(key: str, project: dict | None = None) -> str:
    """Первое (закреплённое) сообщение новой темы: что в ней будет. ЧИСТАЯ."""
    import html as _html
    if key.startswith("p:") and project:
        return (f"📌 <b>Ветка проекта «{_html.escape(project['title'])}»</b>\n"
                "Сюда приходят уведомления только этого проекта: лиды и заказы, операции, "
                "сбои и отчёты. У каждого сверху пометка вида.\n\n" + _MODE_HINT)
    cat = key[2:] if key.startswith("c:") else "system"
    title = CATEGORIES.get(cat, CATEGORIES["system"])[0]
    return (f"📌 <b>{_html.escape(title)}</b>\nСюда приходят: {CATEGORY_HINTS.get(cat, '')}.\n\n"
            + _MODE_HINT)


_MODE_HINT = ("Режим этой темы — кнопками ниже или командами /loud, /quiet, /batch прямо здесь.\n"
              "<i>Остальное: мини-апп → Настройки → «Темы уведомлений».</i>")
MODE_CB = "ntm:"
_MODE_CODES = {"loud": "l", "quiet": "q", "batch": "b"}
_CODE_MODES = {v: k for k, v in _MODE_CODES.items()}


def mode_keyboard(thread_id: int, current: str = "loud"):
    """Кнопки режима темы: текущий отмечен галочкой. ЧИСТАЯ."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    row = [InlineKeyboardButton(
        text=("✅ " if m == current else "") + TOPIC_MODE_LABELS[m].split(" ", 1)[1],
        callback_data=f"{MODE_CB}{_MODE_CODES[m]}:{int(thread_id)}") for m in TOPIC_MODES]
    return InlineKeyboardMarkup(inline_keyboard=[row])


def parse_mode_callback(data: str) -> tuple[str, int] | None:
    """«ntm:q:123» → ("quiet", 123). Чужое или битое — None. ЧИСТАЯ."""
    if not str(data or "").startswith(MODE_CB):
        return None
    parts = str(data)[len(MODE_CB):].split(":")
    if len(parts) != 2 or parts[0] not in _CODE_MODES or not parts[1].isdigit():
        return None
    return _CODE_MODES[parts[0]], int(parts[1])


def topic_link(mode: str, chat_id: int, thread_id: int, bot_username: str = "") -> str:
    """Ссылка, открывающая тему. В личке — только у её владельца. ЧИСТАЯ."""
    if not thread_id:
        return ""
    if mode == "dm":
        name = str(bot_username or "").lstrip("@")
        return f"https://t.me/{name}/{int(thread_id)}" if name else ""
    raw = str(int(chat_id))
    if raw.startswith("-100"):
        return f"https://t.me/c/{raw[4:]}/{int(thread_id)}"
    return ""


async def _intro(bot, chat_id: int, thread_id: int, key: str, project: dict | None) -> None:
    """Подсказка в новой теме и закрепление. Best effort: без неё тема работает."""
    send = getattr(bot, "send_message", None)
    if send is None:
        return
    try:
        msg = await send(int(chat_id), intro_text(key, project), parse_mode="HTML",
                         message_thread_id=int(thread_id),
                         reply_markup=mode_keyboard(int(thread_id)))
    except Exception:
        log.debug("notify_topics: подсказка темы не отправлена", exc_info=True)
        return
    pin = getattr(bot, "pin_chat_message", None)
    mid = getattr(msg, "message_id", None)
    if pin is None or not mid:
        return
    try:
        await pin(chat_id=int(chat_id), message_id=int(mid), disable_notification=True)
    except Exception:
        # В группе без права «Закрепление сообщений» подсказка просто остаётся первой.
        log.debug("notify_topics: подсказка темы не закреплена", exc_info=True)


async def _rename_if_needed(pool, bot, owner_id: int, chat_id: int, key: str,
                            thread_id: int, project: dict | None) -> None:
    """Проект переименовали — ветка переименовывается вслед. Best effort."""
    if not (key.startswith("p:") and project):
        return
    name, _color = topic_name(key, project)
    if await _get_thread_title(pool, owner_id, chat_id, key) in ("", name):
        return
    edit = getattr(bot, "edit_forum_topic", None)
    if edit is None:
        return
    try:
        await edit(chat_id=int(chat_id), message_thread_id=int(thread_id), name=name)
        await pool.execute(
            "UPDATE notification_topic_threads SET title=$4 "
            "WHERE owner_id=$1 AND chat_id=$2 AND topic_key=$3",
            int(owner_id), int(chat_id), key, name)
    except Exception:
        log.debug("notify_topics: ветка проекта не переименована", exc_info=True)


async def ensure_thread(pool, bot, owner_id: int, chat_id: int, key: str,
                        project: dict | None = None) -> int:
    """id темы: из памяти или новая. Бросает, если Telegram тему не создал."""
    found = await _get_thread(pool, owner_id, chat_id, key)
    if found:
        await _rename_if_needed(pool, bot, owner_id, chat_id, key, found, project)
        return found
    lock_key = (int(owner_id), int(chat_id), key)
    if len(_topic_locks) > 5000:
        _topic_locks.clear()
    lock = _topic_locks.setdefault(lock_key, asyncio.Lock())
    async with lock:
        found = await _get_thread(pool, owner_id, chat_id, key)
        if found:
            return found
        name, color = topic_name(key, project)
        topic = await bot.create_forum_topic(chat_id=int(chat_id), name=name, icon_color=color)
        thread_id = int(getattr(topic, "message_thread_id", 0) or 0)
        if not thread_id:
            raise RuntimeError("Telegram не вернул номер темы")
        saved = await _save_thread(pool, owner_id, chat_id, key, thread_id, name)
        _create_failed_until.pop((int(owner_id), int(chat_id)), None)
        await _mark_error(pool, owner_id, None)
        if saved == thread_id:
            await _intro(bot, chat_id, thread_id, key, project)
        return saved


def category_of(pref: str, topic: str | None = None) -> str:
    """Тема уведомления: явная (вызывающий знает лучше ключа настройки) или по ключу. ЧИСТАЯ."""
    return topic if topic in CATEGORIES else category_for(pref)


async def target_for(pool, bot, owner_id: int, pref: str, *, project=None, link=None,
                     settings: dict | None = None, topic: str | None = None,
                     private_only: bool = False) -> Target:
    """Куда слать уведомление. Темы выключены или не создались — личка без темы.

    `topic` — вид явно, когда ключ настройки его не передаёт (мёртвый прокси
    идёт по тумблеру «Операции», но это сбой). `private_only` — уведомление
    обещано только в личку владельца: в группу тем оно не уходит."""
    uid = int(owner_id)
    if topic == OWNER_SECURITY_DM:
        return Target(chat_id=uid)
    if settings is None:
        settings = await load_settings(pool, uid)
    if not settings or bot is None:
        return Target(chat_id=uid)
    if private_only and settings["mode"] != "dm":
        return Target(chat_id=uid)
    cat = category_of(pref, topic)
    chosen = settings.get("categories")
    if chosen is not None and cat not in chosen:
        return Target(chat_id=uid)  # этот вид владелец оставил в общей ленте
    chat_id = uid if settings["mode"] == "dm" else int(settings["group_chat_id"])
    proj = None
    if settings.get("per_project", True):
        proj = await resolve_project(pool, uid, project, link)
    if proj:
        key, prefix = "p:" + proj["key"], f"<i>{CATEGORIES[cat][0]}</i>\n"
    else:
        key, prefix = "c:" + cat, ""
    if _create_failed_until.get((uid, chat_id), 0.0) > time.monotonic():
        try:
            known = await _get_thread(pool, uid, chat_id, key)
        except Exception:
            known = None
        if not known:
            return Target(chat_id=uid)
    try:
        thread_id = await ensure_thread(pool, bot, uid, chat_id, key, proj)
    except Exception as exc:
        reason = topic_error_ru(exc, settings["mode"])
        log.warning("notify_topics: тема не создана owner=%s mode=%s: %s",
                    uid, settings["mode"], str(exc)[:160])
        if len(_create_failed_until) > 10000:
            _create_failed_until.clear()
        _create_failed_until[(uid, chat_id)] = time.monotonic() + _CREATE_RETRY_S
        await _mark_error(pool, uid, reason)
        return Target(chat_id=uid)
    return Target(chat_id=chat_id, thread_id=thread_id, mode=settings["mode"],
                  topic_key=key, prefix=prefix, topic_mode=topic_mode(settings, key))


# ── Ошибки Telegram ────────────────────────────────────────────────────────

_THREAD_GONE = ("message thread not found", "thread not found", "topic_deleted",
                "topic deleted", "topic_id_invalid", "topic not found")
_TOPIC_CLOSED = ("topic_closed", "topic closed")
_TRANSIENT_TYPES = ("TelegramNetworkError", "TelegramRetryAfter", "TelegramServerError",
                    "TimeoutError", "ClientConnectionError", "ServerDisconnectedError")
_TRANSIENT_MARKS = ("retry after", "too many requests", "timeout", "timed out",
                    "bad gateway", "internal server error", "network")


def is_thread_gone(exc) -> bool:
    s = str(exc).lower()
    return any(m in s for m in _THREAD_GONE)


def is_topic_closed(exc) -> bool:
    s = str(exc).lower()
    return any(m in s for m in _TOPIC_CLOSED)


def is_transient(exc) -> bool:
    """Сбой сети или лимит: повторит вызывающий. ЧИСТАЯ."""
    if type(exc).__name__ in _TRANSIENT_TYPES or isinstance(exc, asyncio.TimeoutError):
        return True
    s = str(exc).lower()
    return any(m in s for m in _TRANSIENT_MARKS)


def topic_error_ru(exc, mode: str) -> str:
    """Причина по-русски для экрана настроек. ЧИСТАЯ."""
    s = str(exc).lower()
    if mode == "dm" and ("not a forum" in s or "topic" in s or "forum" in s or "can't" in s):
        return ("Темы в личке выключены у бота: их включают в @BotFather → Bot Settings → "
                "Threaded Mode. Пока уведомления идут обычной лентой.")
    if "not enough rights" in s or "manage_topics" in s or "rights" in s:
        return ("У бота нет права «Управление темами» в группе — выдайте его. "
                "Пока уведомления идут в личку.")
    if "not a forum" in s or "forum" in s:
        return "В группе выключены темы — включите их в настройках группы. Пока уведомления идут в личку."
    if "kicked" in s or "chat not found" in s or "not a member" in s or "forbidden" in s:
        return "Бот больше не в группе уведомлений — верните его админом. Пока уведомления идут в личку."
    if is_transient(exc):
        return "Telegram не ответил при создании темы — повторю со следующим уведомлением."
    return "Тему создать не удалось — уведомления пока идут в личку."


# ── Отправка ───────────────────────────────────────────────────────────────

def group_safe_markup(markup):
    """Кнопки «Открыть приложение» (web_app) Telegram разрешает только в личке:
    в группе такое сообщение он отклонит целиком. Убираем их, остальное как было."""
    if markup is None:
        return None
    if isinstance(markup, dict):  # разметка Bot API как есть (services/bot_api.py)
        rows = markup.get("inline_keyboard")
        if not isinstance(rows, list):
            return markup
        kept = [[b for b in row if not (isinstance(b, dict) and b.get("web_app"))]
                for row in rows if isinstance(row, list)]
        kept = [row for row in kept if row]
        if not kept:
            return None
        return markup if kept == rows else {**markup, "inline_keyboard": kept}
    rows = getattr(markup, "inline_keyboard", None)
    if rows is None:
        return markup
    kept = [[b for b in row if getattr(b, "web_app", None) is None] for row in rows]
    kept = [row for row in kept if row]
    if not kept:
        return None
    if kept == rows:
        return markup
    try:
        return markup.model_copy(update={"inline_keyboard": kept})
    except Exception:
        return type(markup)(inline_keyboard=kept)


def body(target: Target, text: str) -> str:
    return (target.prefix + text) if target.prefix else text


# ── Режимы тем: без звука и сводкой раз в час ────────────────────────────

class _Held:
    """Ответ `send` на уведомление, отложенное в сводку темы: сообщения ещё нет."""
    message_id = None
    held = True


HELD = _Held()


async def _count(pool, owner_id: int, key: str, n: int = 1) -> None:
    """+n в почасовую корзину темы. Fail-soft: счётчик не стоит уведомления."""
    if not key:
        return
    try:
        await pool.execute(
            "INSERT INTO notification_topic_counts (owner_id, topic_key, hour, n) "
            "VALUES ($1, $2, date_trunc('hour', now()), $3) "
            "ON CONFLICT (owner_id, topic_key, hour) DO UPDATE "
            "SET n = notification_topic_counts.n + EXCLUDED.n",
            int(owner_id), key, int(n))
    except Exception:
        log.debug("notify_topics: счётчик темы не записан owner=%s", owner_id, exc_info=True)


async def counts_24h(pool, owner_id: int) -> dict[str, int]:
    """Сколько уведомлений пришло в каждую тему за последние сутки. Сбой — пусто."""
    try:
        rows = await pool.fetch(
            "SELECT topic_key, sum(n)::int AS n FROM notification_topic_counts "
            "WHERE owner_id=$1 AND hour > now() - interval '24 hours' GROUP BY topic_key",
            int(owner_id))
    except Exception:
        log.debug("notify_topics: счётчики не прочитаны owner=%s", owner_id, exc_info=True)
        return {}
    return {r["topic_key"]: int(r["n"] or 0) for r in rows}


class DigestAdmissionUnknown(RuntimeError):
    """An admission may have committed; never immediately send again."""


class DigestClaimRetired(RuntimeError):
    """The exact outbox claim is no longer owned by this attempt."""


class DigestTransferFailed(RuntimeError):
    """The outbox transfer did not commit; its original row remains retryable."""


async def _digest_admission_readback(pool, uid, chat_id, key, row_id, pref, outbox_claim) -> bool:
    try:
        found = await pool.fetchval(
            "SELECT id FROM notification_topic_held "
            "WHERE id=$1 AND owner_id=$2 AND chat_id=$3 AND topic_key=$4",
            row_id, uid, chat_id, key)
    except Exception:
        found = None
    if found == row_id:
        return True
    # Missing is not proof of failure: the digest worker may have consumed it.
    # Preserve just an unresolved receipt, not private content, if storage is up.
    if outbox_claim is None:
        try:
            await pool.execute(
                "INSERT INTO notification_topic_held "
                "(id, owner_id, chat_id, topic_key, pref, text, delivery_state, attempted_at) "
                "VALUES ($1, $2, $3, $4, $5, 'Приём в сводку не подтверждён', 'unknown', now()) "
                "ON CONFLICT (id) DO NOTHING", row_id, uid, chat_id, key, pref)
        except Exception:
            log.warning("notify_topics: unresolved digest admission could not be stored")
    return False


def _digest_admission_unknown_metric() -> None:
    log.warning("notify_topics: digest admission result unknown; no immediate fallback")
    try:
        from services import metrics
        metrics.inc("infragram_notifications_digest_admission_unknown_total")
    except Exception:
        pass


async def _hold(pool, owner_id: int, target: Target, pref: str, text: str,
                parse_mode, *, outbox_claim: tuple[int, int] | None = None) -> bool:
    """Admit once; a lost COMMIT reply is not a definite failure."""
    uid, chat_id, key = int(owner_id), int(target.chat_id), target.topic_key
    stored = text if parse_mode == "HTML" else __import__("html").escape(text)
    row_id = None
    committing = committed = False
    try:
        async with pool.acquire() as conn:
            tx = conn.transaction()
            await tx.start()
            try:
                if outbox_claim is not None:
                    rid, attempt = outbox_claim
                    removed = await conn.fetchval(
                        "DELETE FROM notification_outbox "
                        "WHERE id=$1 AND user_id=$2 AND attempts=$3 RETURNING id",
                        rid, uid, attempt)
                    if removed != rid:
                        raise DigestClaimRetired("digest outbox claim retired")
                row_id = await conn.fetchval(
                    "INSERT INTO notification_topic_held (owner_id, chat_id, topic_key, pref, text) "
                    "VALUES ($1, $2, $3, $4, $5) RETURNING id",
                    uid, chat_id, key, pref, stored)
                if type(row_id) is not int or row_id <= 0:
                    raise RuntimeError("digest admission did not return an id")
                committing = True
                await tx.commit()
                committed = True
            finally:
                if not committing:
                    try:
                        await tx.rollback()
                    except Exception:
                        log.warning("notify_topics: rollback of uncommitted digest not acknowledged")
    except DigestClaimRetired:
        raise
    except asyncio.CancelledError:
        # Preserve process cancellation. A cancelled COMMIT may have succeeded;
        # make a bounded best-effort readback before propagating it, never send.
        if committing:
            _digest_admission_unknown_metric()
            if not committed:
                try:
                    async with asyncio.timeout(2.0):
                        await _digest_admission_readback(pool, uid, chat_id, key,
                                                         row_id, pref, outbox_claim)
                except Exception:
                    log.warning("notify_topics: cancelled digest admission readback unavailable")
        raise
    except Exception:
        if not committing:
            # No commit was issued; this transaction cannot have admitted the notice.
            if outbox_claim is not None:
                raise DigestTransferFailed("digest transfer not committed") from None
            log.warning("notify_topics: digest admission not committed; direct fallback")
            return False
        if not committed:
            try:
                async with asyncio.timeout(2.0):
                    confirmed = await _digest_admission_readback(
                        pool, uid, chat_id, key, row_id, pref, outbox_claim)
            except asyncio.CancelledError:
                _digest_admission_unknown_metric()
                raise
            except Exception:
                confirmed = False
            if not confirmed:
                _digest_admission_unknown_metric()
                raise DigestAdmissionUnknown("digest admission result unknown") from None
    await _count(pool, uid, key)
    return True


async def set_topic_mode(pool, owner_id: int, key: str, mode: str) -> bool:
    """Сменить режим темы. «Со звуком» — ключ убирается. False — режим неизвестен."""
    if mode not in TOPIC_MODES or not key:
        return False
    if mode == "loud":
        result = await pool.execute(
            "UPDATE notification_topic_settings SET topic_modes = topic_modes - $2, "
            "updated_at=now() WHERE owner_id=$1", int(owner_id), key)
    else:
        result = await pool.execute(
            "UPDATE notification_topic_settings SET topic_modes = "
            "topic_modes || jsonb_build_object($2::text, $3::text), updated_at=now() "
            "WHERE owner_id=$1", int(owner_id), key, mode)
    invalidate(owner_id)
    return result == "UPDATE 1"


async def key_for_thread(pool, owner_id: int, chat_id: int, thread_id: int) -> str | None:
    """Ключ темы по её номеру в чате или None."""
    try:
        return await pool.fetchval(
            "SELECT topic_key FROM notification_topic_threads "
            "WHERE owner_id=$1 AND chat_id=$2 AND thread_id=$3",
            int(owner_id), int(chat_id), int(thread_id))
    except Exception:
        log.debug("notify_topics: тема по номеру не найдена owner=%s", owner_id, exc_info=True)
        return None


def _digest_batches(rows: list[tuple[int, str]], budget: int = _DIGEST_BUDGET) -> list[tuple[list[int], str]]:
    """Each nonempty part owns its exact held-row IDs, once. Pure formatting."""
    import html as _html
    import re

    if not rows:
        return []
    head = f"🗂 <b>Сводка за час</b> · {len(rows)} {_plural(len(rows))}"
    continuation = "🗂 <b>Сводка, продолжение</b>"
    sep = "\n\n▪️ "
    room = budget - max(len(head), len(continuation)) - len(sep)
    if room < 1:
        raise ValueError("digest budget too small")
    parts, ids, cur = [], [], head
    for row_id, raw in rows:
        item = raw
        if len(item) > room:
            # Escape after truncating, and measure the escaped form too.
            plain = _html.unescape(re.sub(r"<[^>]+>", "", raw))
            lo, hi = 0, len(plain)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if len(_html.escape(plain[:mid].rstrip() + "…")) <= room:
                    lo = mid
                else:
                    hi = mid - 1
            item = _html.escape(plain[:lo].rstrip() + "…")
        if ids and len(cur) + len(sep) + len(item) > budget:
            parts.append((ids, cur))
            ids, cur = [], continuation
        ids.append(row_id)
        cur += sep + item
    if ids:
        parts.append((ids, cur))
    return parts


def digest_parts(texts: list[str], budget: int = _DIGEST_BUDGET) -> list[str]:
    """Formatted parts, without inventing a header-only message."""
    return [part for _, part in _digest_batches(list(enumerate(texts)), budget)]


def _plural(n: int) -> str:
    n100, n10 = n % 100, n % 10
    if n10 == 1 and n100 != 11:
        return "уведомление"
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return "уведомления"
    return "уведомлений"


def _held_chat_current(settings, uid: int, chat_id: int, key: str) -> bool:
    if not settings:
        return False
    if settings["mode"] == "dm":
        matching = chat_id == uid
    else:
        matching = settings["mode"] == "group" and int(settings["group_chat_id"] or 0) == chat_id
    if not matching:
        return False
    chosen = settings.get("categories")
    if key.startswith("c:"):
        return key[2:] in CATEGORIES and (chosen is None or key[2:] in chosen)
    # A project digest has no durable per-row category (including explicit
    # topic overrides). A narrowed selection cannot prove the old audience.
    return key.startswith("p:") and settings.get("per_project", True) and (
        chosen is None or chosen == frozenset(CATEGORIES))


async def _held_target(pool, bot, uid: int, chat_id: int, key: str) -> Target:
    """Keep the original audience only if it is still currently authorized."""
    settings = await load_settings(pool, uid, fresh=True)
    if not _held_chat_current(settings, uid, chat_id, key):
        return Target(chat_id=uid)
    if chat_id != uid and (settings["mode"] != "group" or
                           await verify_group(bot, chat_id, uid) is not None):
        return Target(chat_id=uid)
    try:
        thread_id = await _get_thread(pool, uid, chat_id, key)
    except Exception:
        return Target(chat_id=uid)
    # Telegram/DB checks await; a concurrent rebind may have retired the group.
    settings = await load_settings(pool, uid, fresh=True)
    if not thread_id or not _held_chat_current(settings, uid, chat_id, key):
        return Target(chat_id=uid)
    return Target(chat_id=chat_id, thread_id=thread_id, mode=settings["mode"], topic_key=key)


def _held_ack(message, chat_id: int, thread_id: int | None = None) -> bool:
    mid = getattr(message, "message_id", None)
    if type(mid) is not int or mid <= 0:
        return False
    actual_chat = getattr(getattr(message, "chat", None), "id", None)
    actual_thread = getattr(message, "message_thread_id", None)
    return (actual_chat is None or actual_chat == chat_id) and (
        actual_thread is None or actual_thread == thread_id)


def _held_destination_rejected(exc: Exception) -> bool:
    """Only a definitive Telegram rejection permits a second destination."""
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNotFound

    if isinstance(exc, (TelegramForbiddenError, TelegramNotFound)):
        return True
    return isinstance(exc, TelegramBadRequest) and (
        is_thread_gone(exc) or is_topic_closed(exc)
        or any(mark in str(exc).lower() for mark in
               ("chat not found", "not enough rights", "not a member", "bot was kicked")))


async def _send_held_part(pool, bot, uid: int, chat_id: int, key: str, part: str) -> bool:
    target = await _held_target(pool, bot, uid, chat_id, key)
    if target.thread_id is not None:
        try:
            message = await bot.send_message(target.chat_id, part, parse_mode="HTML",
                                             message_thread_id=target.thread_id)
        except Exception as exc:
            if not _held_destination_rejected(exc):
                raise
        else:
            # A malformed success response is unknown, not a reason to
            # attempt the same message in another chat.
            return _held_ack(message, target.chat_id, target.thread_id)
    # Only the original verified destination or direct owner DM, never a new group.
    message = await bot.send_message(uid, part, parse_mode="HTML")
    return _held_ack(message, uid)


async def _claim_held_part(pool, uid: int, chat_id: int, key: str, ids: list[int]) -> bool:
    if not ids or len(ids) != len(set(ids)):
        return False
    # The claim commits BEFORE transport. A crash/lost commit acknowledgement
    # leaves rows dispatching, never automatically replayable.
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            "SELECT id, delivery_state FROM notification_topic_held "
            "WHERE owner_id=$1 AND chat_id=$2 AND topic_key=$3 AND id=ANY($4::bigint[]) "
            "ORDER BY id FOR UPDATE", uid, chat_id, key, ids)
        if {r["id"] for r in rows} != set(ids) or any(r["delivery_state"] != "pending" for r in rows):
            return False
        claimed = await conn.fetch(
            "UPDATE notification_topic_held SET delivery_state='dispatching', attempted_at=now() "
            "WHERE owner_id=$1 AND chat_id=$2 AND topic_key=$3 AND id=ANY($4::bigint[]) "
            "AND delivery_state='pending' RETURNING id", uid, chat_id, key, ids)
        if {r["id"] for r in claimed} != set(ids):
            raise RuntimeError("digest admission persistence mismatch")
    return True


async def _finish_held_part(pool, uid: int, chat_id: int, key: str, ids: list[int]) -> None:
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            "DELETE FROM notification_topic_held WHERE owner_id=$1 AND chat_id=$2 AND topic_key=$3 "
            "AND id=ANY($4::bigint[]) AND delivery_state='dispatching' RETURNING id",
            uid, chat_id, key, ids)
        if {r["id"] for r in rows} != set(ids):
            raise RuntimeError("digest receipt persistence mismatch")


async def _hold_uncertain(pool, uid: int, chat_id: int, key: str, ids: list[int]) -> None:
    try:
        await pool.execute(
            "UPDATE notification_topic_held SET delivery_state='unknown' "
            "WHERE owner_id=$1 AND chat_id=$2 AND topic_key=$3 AND id=ANY($4::bigint[]) "
            "AND delivery_state='dispatching'", uid, chat_id, key, ids)
    except Exception:
        # A durable dispatching row is also unresolved, including after a crash.
        log.warning("notify_topics: не удалось уточнить итог сводки")


async def held_unconfirmed_count(pool, owner_id: int) -> int | None:
    """Owner-scoped aggregate only. A failed read is not a verified zero."""
    try:
        n = await pool.fetchval(
            "SELECT count(*) FROM notification_topic_held WHERE owner_id=$1 "
            "AND delivery_state IN ('dispatching','unknown')", int(owner_id))
        return int(n) if n is not None else None
    except Exception:
        log.warning("notify_topics: не удалось прочитать неподтверждённые сводки")
        return None


async def flush_due(pool, bot, *, every_s: int = BATCH_EVERY_S) -> int:
    """Count only selected groups whose every part has a confirmed, committed receipt."""
    groups = await pool.fetch(
        "SELECT owner_id, chat_id, topic_key, min(created_at) AS first_at, "
        "min(created_at) <= now() - make_interval(secs => $1) AS due "
        "FROM notification_topic_held WHERE delivery_state='pending' GROUP BY owner_id, chat_id, topic_key "
        "ORDER BY min(created_at) LIMIT 200", float(every_s))
    sent = 0
    for g in groups:
        uid, chat_id, key = int(g["owner_id"]), int(g["chat_id"]), g["topic_key"]
        settings = await load_settings(pool, uid, fresh=True)
        still_batch = (_held_chat_current(settings, uid, chat_id, key)
                       and topic_mode(settings, key) == "batch")
        if still_batch and not g["due"]:
            continue
        rows = await pool.fetch(
            "SELECT id, text FROM notification_topic_held WHERE owner_id=$1 AND "
            "chat_id=$2 AND topic_key=$3 AND delivery_state='pending' ORDER BY id LIMIT $4",
            uid, chat_id, key, _BATCH_MAX_ROWS)
        if not rows:
            continue
        complete = True
        for ids, part in _digest_batches([(int(r["id"]), r["text"]) for r in rows]):
            if not await _claim_held_part(pool, uid, chat_id, key, ids):
                complete = False
                break
            try:
                if not await _send_held_part(pool, bot, uid, chat_id, key, part):
                    raise RuntimeError("digest message receipt missing")
                await _finish_held_part(pool, uid, chat_id, key, ids)
            except Exception:
                await _hold_uncertain(pool, uid, chat_id, key, ids)
                log.warning("notify_topics: итог отправки сводки не подтверждён")
                complete = False
                break
        if complete:
            sent += 1
    return sent


async def run_batches(pool, bot, *, every_s: float = 60.0) -> None:
    """Сводки тем раз в час и уборка старых счётчиков."""
    log.info("notify_topics: сводки тем запущены")
    while True:
        try:
            await flush_due(pool, bot)
            await pool.execute(
                "DELETE FROM notification_topic_counts WHERE hour < now() - interval '2 days'")
        except Exception:
            log.exception("notify_topics: обход сводок не удался")
        await asyncio.sleep(every_s)


_MODE_DONE = {
    "loud": "🔔 Тема со звуком: уведомления приходят сразу.",
    "quiet": "🔕 Тема без звука: уведомления приходят сразу, но тихо.",
    "batch": "🗂 Тема сводкой раз в час: уведомления без кнопок соберутся в одно "
             "сообщение, остальные придут тихо.",
}


async def change_mode_here(pool, user_id: int, chat_id: int, thread_id: int | None,
                           mode: str) -> tuple[bool, str]:
    """Сменить режим темы, в которой нажали кнопку или написали команду.

    Менять может только владелец этих тем: в его личке или в его группе тем."""
    if mode not in TOPIC_MODES:
        return False, "Неизвестный режим."
    if not thread_id:
        return False, "Команду нужно отправить внутри темы уведомлений."
    uid = int(user_id)
    invalidate(uid)
    settings = await load_settings(pool, uid)
    if not settings:
        return False, "Темы уведомлений выключены."
    own_chat = uid if settings["mode"] == "dm" else int(settings["group_chat_id"] or 0)
    if int(chat_id) != own_chat:
        return False, "Режим темы меняет только владелец этих тем."
    key = await key_for_thread(pool, uid, chat_id, thread_id)
    if not key:
        return False, "Это не тема уведомлений Infragram."
    if not await set_topic_mode(pool, uid, key, mode):
        return False, "Режим темы не подтверждён — обновите настройки."
    return True, _MODE_DONE[mode]


async def send(pool, bot, owner_id: int, pref: str, text: str, *, reply_markup=None,
               parse_mode: str | None = "HTML", project=None, link=None,
               target: Target | None = None, topic: str | None = None,
               private_only: bool = False, batchable: bool = True,
               outbox_claim: tuple[int, int] | None = None,
               strict_receipt: bool = False, **kwargs):
    """Отправить уведомление владельцу в его тему. Возвращает сообщение Telegram.

    Темы выключены — ровно прежний вызов `bot.send_message(owner_id, ...)`.
    Ошибки сети и разметки поднимаются к вызывающему (у него повторы и очередь);
    ошибки самих тем лечатся здесь: тема удалена — новая, группа недоступна —
    личка.

    Режим темы: «без звука» — сообщение приходит тихо; «сводкой раз в час» —
    уведомление без кнопок ложится в сводку темы (flush_due), и тогда вместо
    сообщения возвращается HELD. Кому нужно само сообщение (его id), передаёт
    batchable=False.

    strict_receipt=True: an event-deduplicated caller needs a positive message
    receipt; only a definitive destination rejection may trigger fallback."""
    uid = int(owner_id)
    if topic == OWNER_SECURITY_DM:
        # Even a precomputed group target cannot override this recipient.
        target = Target(chat_id=uid)
    if target is None:
        target = await target_for(pool, bot, uid, pref, project=project, link=link,
                                  topic=topic, private_only=private_only)
    # The supplied target cannot override a private-only receipt. Its
    # delayed row would also lack a durable privacy flag, so never batch it.
    if private_only and (target.chat_id != uid or target.mode == "group"):
        target = Target(chat_id=uid)
    def checked(message, chat_id, thread_id=None):
        if strict_receipt:
            actual_chat = getattr(getattr(message, "chat", None), "id", None)
            actual_thread = getattr(message, "message_thread_id", None)
            if (not _held_ack(message, chat_id, thread_id)
                    or type(actual_chat) is not int or actual_chat != chat_id
                    or (thread_id is not None and (type(actual_thread) is not int
                                                   or actual_thread != thread_id))):
                raise DigestAdmissionUnknown("notification response unconfirmed")
        return message

    if target.thread_id is None:
        sent = await bot.send_message(uid, text, parse_mode=parse_mode,
                                      reply_markup=reply_markup, **kwargs)
        return checked(sent, uid)
    markup = group_safe_markup(reply_markup) if target.mode == "group" else reply_markup
    if (target.topic_mode == "batch" and batchable and not private_only and markup is None
            and await _hold(pool, uid, target, pref, text, parse_mode, outbox_claim=outbox_claim)):
        # Сводкой раз в час: ляжет в сводку темы (flush_due). Кнопки сводке не
        # передать, поэтому уведомление с кнопками идёт сразу, но без звука.
        return HELD
    if target.topic_mode in ("quiet", "batch"):
        kwargs.setdefault("disable_notification", True)
    for attempt in (1, 2):
        try:
            sent = await bot.send_message(target.chat_id, body(target, text),
                                          parse_mode=parse_mode, reply_markup=markup,
                                          message_thread_id=target.thread_id, **kwargs)
            checked(sent, target.chat_id, target.thread_id)
            await _count(pool, uid, target.topic_key)
            return sent
        except Exception as exc:
            if strict_receipt and not _held_destination_rejected(exc):
                raise
            if is_transient(exc):
                raise
            from database import db as _db
            if _db._notify_failure_is_content_error(exc) and not is_thread_gone(exc):
                raise
            if attempt == 1 and is_topic_closed(exc):
                try:
                    await bot.reopen_forum_topic(chat_id=target.chat_id,
                                                 message_thread_id=target.thread_id)
                    continue
                except Exception:
                    log.debug("notify_topics: тема не открылась", exc_info=True)
            if attempt == 1 and is_thread_gone(exc):
                await _forget_thread(pool, uid, target.chat_id, target.topic_key,
                                     target.thread_id)
                fresh = await target_for(pool, bot, uid, pref, project=project, link=link,
                                         topic=topic, private_only=private_only)
                if fresh.thread_id is not None:
                    target = fresh
                    continue
            if target.mode == "dm" and not (is_thread_gone(exc) or is_topic_closed(exc)):
                # Личка без темы ответит тем же (бот заблокирован, аккаунт
                # удалён): решение о повторе — у вызывающего.
                raise
            await _mark_error(pool, uid, topic_error_ru(exc, target.mode))
            log.warning("notify_topics: в тему не ушло owner=%s mode=%s: %s — шлём в личку",
                        uid, target.mode, str(exc)[:160])
            break
    sent = await bot.send_message(uid, text, parse_mode=parse_mode,
                                  reply_markup=reply_markup, **kwargs)
    return checked(sent, uid)


async def send_photo(pool, bot, owner_id: int, pref: str, photo, *, caption=None,
                     topic: str | None = None, project=None, link=None, **kwargs):
    """Картинка владельцу в ту же тему, что и текст рядом с ней.

    Тема не вышла — та же картинка в личку: без неё текст ниже теряет смысл."""
    uid = int(owner_id)
    target = await target_for(pool, bot, uid, pref, project=project, link=link, topic=topic)
    if target.thread_id is not None:
        try:
            return await bot.send_photo(target.chat_id, photo, caption=caption,
                                        message_thread_id=target.thread_id, **kwargs)
        except Exception as exc:
            if is_transient(exc):
                raise
            log.warning("notify_topics: картинка в тему не ушла owner=%s: %s — в личку",
                        uid, str(exc)[:160])
    return await bot.send_photo(uid, photo, caption=caption, **kwargs)


# ── Главный бот через Bot API (aiohttp + токен), без aiogram ──────────────

class TopicApiError(Exception):
    """Отказ Bot API: текст — описание Telegram (по нему судим о причине)."""


def _api_markup(markup):
    if markup is None or isinstance(markup, dict):
        return markup
    dump = getattr(markup, "model_dump", None)
    return dump(exclude_none=True) if dump else markup


class ApiBot:
    """Те методы бота, что зовёт этот модуль, поверх вызова Bot API `call(method, **params)`."""

    def __init__(self, call):
        self._call = call

    async def _ok(self, method: str, **params) -> dict:
        r = await self._call(method, **params)
        if not (r or {}).get("ok"):
            raise TopicApiError(str((r or {}).get("description") or "ошибка Telegram"))
        return r.get("result") or {}

    async def create_forum_topic(self, chat_id, name, icon_color=None):
        from types import SimpleNamespace
        res = await self._ok("createForumTopic", chat_id=chat_id, name=name, icon_color=icon_color)
        return SimpleNamespace(message_thread_id=int(res.get("message_thread_id") or 0))

    async def reopen_forum_topic(self, chat_id, message_thread_id):
        return await self._ok("reopenForumTopic", chat_id=chat_id,
                              message_thread_id=message_thread_id)

    async def pin_chat_message(self, chat_id, message_id, disable_notification=None):
        return await self._ok("pinChatMessage", chat_id=chat_id, message_id=message_id,
                              disable_notification=disable_notification)

    async def edit_forum_topic(self, chat_id, message_thread_id, name=None):
        return await self._ok("editForumTopic", chat_id=chat_id,
                              message_thread_id=message_thread_id, name=name)

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None,
                           message_thread_id=None, disable_web_page_preview=None,
                           disable_notification=None, **_):
        from types import SimpleNamespace
        lp = {"is_disabled": True} if disable_web_page_preview else None
        res = await self._ok("sendMessage", chat_id=chat_id, text=text, parse_mode=parse_mode,
                             reply_markup=_api_markup(reply_markup),
                             message_thread_id=message_thread_id, link_preview_options=lp,
                             disable_notification=disable_notification)
        return SimpleNamespace(message_id=int(res.get("message_id") or 0))


async def send_api(pool, http, token: str, owner_id: int, pref: str, text: str, *,
                   reply_markup=None, parse_mode: str | None = "HTML", topic: str | None = None,
                   project=None, link=None, private_only: bool = False) -> bool:
    """`send` через services/bot_api. True — принят Telegram или в сводку.

    False — подтверждения нет; неопределённый приём нельзя повторять вслепую."""
    from services import bot_api

    async def call(method, **params):
        return await bot_api._call(http, token, method, **params)

    try:
        await send(pool, ApiBot(call), owner_id, pref, text, reply_markup=reply_markup,
                   parse_mode=parse_mode, topic=topic, project=project, link=link,
                   private_only=private_only)
        return True
    except DigestAdmissionUnknown:
        return False  # Unconfirmed admission must not be counted as delivered.
    except Exception as exc:
        log.warning("notify_topics: владельцу %s не ушло (%s): %s", owner_id, pref,
                    str(exc)[:160])
        return False


# ── Подключение группы тем из самой группы ─────────────────────────────────

async def verify_group(bot, chat_id: int, owner_id: int) -> str | None:
    """Почему группа не годится для тем, или None. Сбой проверки — отказ, не разрешение."""
    try:
        chat = await asyncio.wait_for(bot.get_chat(int(chat_id)), timeout=15)
        if getattr(chat, "type", "") != "supergroup" or not getattr(chat, "is_forum", False):
            return ("В этой группе выключены темы. Включите «Темы» в настройках группы "
                    "и отправьте /topics ещё раз.")
        me = await asyncio.wait_for(bot.get_me(), timeout=15)
        member, actor = await asyncio.wait_for(asyncio.gather(
            bot.get_chat_member(int(chat_id), int(me.id)),
            bot.get_chat_member(int(chat_id), int(owner_id))), timeout=15)
    except Exception:
        log.warning("notify_topics: группа %s не проверена", chat_id, exc_info=True)
        return "Не удалось проверить группу. Попробуйте ещё раз через минуту."
    if getattr(actor, "status", "") not in ("creator", "administrator"):
        return "Подключить темы может только администратор группы."
    status = getattr(member, "status", "")
    if status != "creator" and (status != "administrator"
                                or not getattr(member, "can_manage_topics", False)):
        return "Дайте боту в группе право администратора «Управление темами» и повторите /topics."
    return None


async def bind_group(pool, bot, owner_id: int, chat_id: int, title: str) -> tuple[bool, str]:
    """Сделать группу местом тем владельца и сразу создать темы видов.

    Возвращает (успех, текст для группы). Ветки проектов появятся с первыми
    уведомлениями проектов."""
    refusal = await verify_group(bot, chat_id, owner_id)
    if refusal:
        return False, refusal
    uid, cid = int(owner_id), int(chat_id)
    other = await pool.fetchval(
        "SELECT owner_id FROM notification_topic_settings "
        "WHERE mode='group' AND group_chat_id=$1 AND owner_id<>$2 LIMIT 1", cid, uid)
    if other:
        return False, ("Эта группа уже ведёт темы уведомлений другого владельца. "
                       "Для своих тем создайте отдельную группу.")
    await pool.execute(
        "INSERT INTO notification_topic_settings "
        "  (owner_id, mode, group_chat_id, group_title, last_error, updated_at) "
        "VALUES ($1, 'group', $2, $3, NULL, now()) "
        "ON CONFLICT (owner_id) DO UPDATE SET mode='group', group_chat_id=EXCLUDED.group_chat_id, "
        "  group_title=EXCLUDED.group_title, last_error=NULL, updated_at=now()",
        uid, cid, str(title or "")[:200])
    invalidate(uid)
    settings = await load_settings(pool, uid)
    chosen = (settings or {}).get("categories")
    made, failed = [], None
    for key, (name, _color) in CATEGORIES.items():
        if chosen is not None and key not in chosen:
            continue
        try:
            await ensure_thread(pool, bot, uid, cid, "c:" + key)
            made.append(name)
        except Exception as exc:
            failed = topic_error_ru(exc, "group")
            break
    if failed:
        await _mark_error(pool, uid, failed)
        return False, "Группа подключена, но темы не создались: " + failed
    return True, ("🗂 <b>Темы уведомлений подключены</b>\n"
                  "Уведомления теперь раскладываются по темам: " + ", ".join(made) + ".\n"
                  "Ветки проектов появятся с их первыми уведомлениями.\n\n"
                  "<i>Группу видят все её участники. Выбрать виды или вернуть всё в личку — "
                  "мини-апп → Настройки → «Темы уведомлений».</i>")


async def status_text(pool, owner_id: int) -> str:
    """Где сейчас темы владельца — для /topics в личке."""
    uid = int(owner_id)
    invalidate(uid)
    s = await load_settings(pool, uid)
    if not s:
        return ("🗂 <b>Темы уведомлений выключены</b>\nВсе уведомления идут сюда одной лентой.\n\n"
                "Как включить:\n"
                "• своя группа: создайте группу, включите в ней «Темы», добавьте бота "
                "администратором с правом «Управление темами» и отправьте в группе /topics;\n"
                "• или в мини-аппе: Настройки → «Темы уведомлений».")
    where = "в личке с ботом" if s["mode"] == "dm" else "в группе с темами"
    chosen = s.get("categories")
    kinds = ", ".join(CATEGORIES[k][0] for k in CATEGORIES if chosen is None or k in chosen)
    import html as _html
    chat_id = uid if s["mode"] == "dm" else int(s["group_chat_id"])
    counts = await counts_24h(pool, uid)
    rows = [f"• {_html.escape(t['title'])} — {TOPIC_MODE_LABELS[topic_mode(s, t['key'])]}, "
            f"{counts.get(t['key'], 0)} за сутки"
            for t in await list_threads(pool, uid, chat_id)]
    topics = ("\n\nТемы:\n" + "\n".join(rows[:30])) if rows else ""
    return (f"🗂 <b>Темы уведомлений включены</b> — {where}.\n"
            f"Виды по темам: {kinds or 'ни одного'}.\n"
            f"Ветки проектов: {'включены' if s.get('per_project', True) else 'выключены'}."
            f"{topics}\n\n"
            "Режим темы — кнопками в самой теме или командами /loud, /quiet, /batch там же.\n"
            "<i>Остальное: мини-апп → Настройки → «Темы уведомлений».</i>")

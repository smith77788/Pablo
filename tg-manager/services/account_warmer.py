"""Account Warming System — gradual warming of new accounts.

Simulates natural behavior:
  - Day 1-3: reading messages, viewing profiles
  - Day 4-7: likes/reactions, joining channels
  - Day 8-14: comments, group messages
  - Day 15+: full activity

All actions are logged to account_warmup_log.
Plan status is stored in account_warmup_plans.

Usage:
    from services.account_warmer import run_warmup_loop

    # Starts the background warming loop
    await run_warmup_loop(pool)
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import random
import time
from dataclasses import dataclass
from typing import Callable, Optional

import asyncpg
from database import db
from services.logger import log_exc_swallow
from services import infra_memory
from services import warmup_actions as _wa
from services import account_status as _acc_status

log = logging.getLogger(__name__)

# Потолок одиночного запроса к Telegram в этом фоновом цикле.
#
# Здесь он не «на всякий случай»: цикл держит аккаунт через единый арбитр
# op_worker.try_claim_account, а отпускает его в finally. Повисший запрос
# (мёртвый прокси отдаёт half-open сокет: TCP есть, ответа нет и не будет) из
# finally не возвращается НИКОГДА, поэтому аккаунт остаётся в
# op_worker._accounts_in_use, а renew_leases() продлевает его аренду каждые
# 30 секунд — вечно. Реконсилер такую строку не чистит намеренно: для него
# живая память держателя и есть доказательство занятости. Итог — аккаунт
# навсегда «занят операцией»: он выпадает и из операций владельца, и из
# прогрева, и из призрака, и заметить это можно только по счётчику флота.
#
# 45 секунд — щедро: живой Telegram отвечает за секунды. Занижать нельзя,
# ложный таймаут уводит действие в повтор, то есть в лишний запрос по Telegram.
_TG_TIMEOUT = 45


# Публичные каналы/группы для "прогрева" (вступление, чтение)
# Используем только проверенные публичные каналы
_WARMUP_PUBLIC_CHANNELS = [
    "@telegram",
    "@durov",
    "@tginfo",
    "@bbcrussian",
    "@rian_ru",
    "@rbc_news",
    "@lentach",
    "@meduzaio",
    "@breakingmash",
    "@varlamov",
    "@proglib",
    "@linuxoid",
    "@reuters",
    "@bbc",
    "@guardian",
    "@techcrunch",
    "@hackernoon",
    "@wired",
    "@spacex",
    "@nasa",
    "@nature",
]

# Нишевые каналы для специализированного прогрева (по категориям)
# 7 ниш с достаточным кол-вом каналов для разнообразия + fallback на общие
_NICHE_CHANNELS: dict[str, list[str]] = {
    "tech": [
        "@proglib",
        "@techcrunch",
        "@hackernoon",
        "@wired",
        "@linuxoid",
        "@telegram",
        "@bbcrussian",
        "@rian_ru",
        "@rbc_news",
    ],
    "news": [
        "@rian_ru",
        "@rbc_news",
        "@lentach",
        "@meduzaio",
        "@bbcrussian",
        "@breakingmash",
        "@varlamov",
        "@reuters",
        "@bbc",
        "@guardian",
    ],
    "crypto": [
        "@rbc_news",
        "@bbcrussian",
        "@breakingmash",
        "@rian_ru",
        "@proglib",
        "@hackernoon",
        "@linuxoid",
        "@techcrunch",
        "@wired",
        "@telegram",
        "@durov",
    ],
    "trading": [
        "@rbc_news",
        "@bbcrussian",
        "@rian_ru",
        "@reuters",
        "@bbc",
        "@guardian",
        "@varlamov",
        "@lentach",
        "@proglib",
        "@telegram",
    ],
    "marketing": [
        "@proglib",
        "@hackernoon",
        "@rbc_news",
        "@bbcrussian",
        "@varlamov",
        "@lentach",
        "@techcrunch",
        "@wired",
        "@telegram",
        "@rian_ru",
    ],
    "business": [
        "@rbc_news",
        "@bbcrussian",
        "@rian_ru",
        "@reuters",
        "@bbc",
        "@guardian",
        "@lentach",
        "@varlamov",
        "@proglib",
        "@telegram",
    ],
    "entertainment": [
        "@varlamov",
        "@lentach",
        "@breakingmash",
        "@meduzaio",
        "@bbcrussian",
        "@bbc",
        "@telegram",
        "@rian_ru",
        "@proglib",
        "@durov",
    ],
    "science": [
        "@spacex",
        "@nasa",
        "@nature",
        "@wired",
        "@guardian",
        "@proglib",
        "@hackernoon",
    ],
    "sports": ["@telegram", "@bbcrussian", "@rian_ru", "@lentach", "@varlamov"],
    "general": _WARMUP_PUBLIC_CHANNELS,
}

_WARMUP_SEARCH_QUERIES = [
    "новости",
    "технологии",
    "бизнес",
    "криптовалюта",
    "спорт",
    "кино",
    "музыка",
    "путешествия",
    "инвестиции",
    "мемы",
    "еда",
    "здоровье",
    "python",
    "android",
    "telegram",
    "gaming",
    "ai",
    "программирование",
    "стартап",
    "маркетинг",
]

_WARMUP_REACTIONS = ["👍", "❤️", "🔥", "🎉", "👏", "😍", "💯", "🤩", "😂", "🏆"]
_WARMUP_BOTS = ["@BotFather", "@Stickers", "@gamee"]


def _account_channels(account_id: int | None, source: list[str], k: int = 8) -> list[str]:
    """Стабильный ПЕР-АККАУНТНЫЙ набор и порядок каналов из общего пула.

    Раньше сессионный путь брал `_WARMUP_PUBLIC_CHANNELS[:8]` — одни и те же 8
    каналов для КАЖДОГО аккаунта всего флота, а путь планов делал глобальный
    random.shuffle (набор тот же, порядок скачет каждый день). Совпадающий граф
    вступлений кластеризует когорту — прогрев сам создавал сигнатуру ботнета.

    Сид от account_id даёт: (а) у каждого аккаунта свой набор/порядок,
    (б) он СТАБИЛЕН во времени — живой человек не перевыбирает интересы каждый
    день. account_id=None → прежнее поведение (первые k), чтобы не ломать
    вызовы без контекста аккаунта.
    """
    if not source:
        return []
    k = max(1, min(int(k), len(source)))
    if account_id is None:
        return list(source[:k])
    rnd = random.Random(f"warmup-channels:{int(account_id)}")
    picked = list(source)
    rnd.shuffle(picked)
    return picked[:k]


# Spintax-шаблоны комментариев прогрева: текст генерируется движком проекта
# (services/spintax_engine) с сидом от аккаунта+поста. Раньше был
# random.choice из 19 фиксированных фраз — весь флот писал одинаковые тексты,
# что тривиально детектируется.
_COMMENT_SPINTAX = [
    # Каждая ветка самодостаточна: любая комбинация читается грамотно —
    # неестественный текст сам по себе является детект-сигналом.
    "{Согласен|Соглашусь|Полностью согласен}{.|!}",
    "{Спасибо!|Спасибо за пост!|Благодарю!|Благодарю за пост!}",
    "{Интересно|Любопытно|Занятно}{.|!}",
    "{Не знал|Не думал об этом|Надо обдумать}{.|!}",
    "{Хороший|Годный|Толковый} {пост|материал|разбор}{.|!}",
    "{Полезно|Пригодится|Забрал в закладки}{.|!}",
    "{Актуально|В точку|Верно подмечено}{.|!}",
    "{Согласен|Соглашусь}, {дельно|по делу|толково}{.|!}",
    "{Спасибо|Благодарю}, {полезно|пригодится|интересно}{.|!}",
]


def _warm_comment_text(account_id: int | None = None, salt: str | int = "") -> str:
    """Сгенерировать текст комментария прогрева (spintax, сид от аккаунта).

    Fail-soft: при любой ошибке движка откатываемся на исторический список —
    прогрев не должен падать из-за генерации текста.
    """
    try:
        from services.spintax_engine import SpintaxEngine

        tpl_rnd = random.Random(f"warmup-tpl:{account_id}:{salt}")
        template = tpl_rnd.choice(_COMMENT_SPINTAX)
        text = SpintaxEngine().generate(
            template, seed=f"warmup-comment:{account_id}:{salt}"
        )
        text = (text or "").strip()
        if text:
            return text
    except Exception:
        log_exc_swallow(log, "warmup: spintax-комментарий не сгенерирован")
    return random.choice(_COMMENT_TEXTS)


_COMMENT_TEXTS = [
    "👍",
    "Спасибо!",
    "Интересно",
    "Согласен",
    "Хорошая тема",
    "Полезная информация",
    "Да, именно",
    "Отличный материал!",
    "Актуально",
    "👏",
    "Интересная точка зрения",
    "Благодарю за пост",
    "Продолжайте",
    "Поддерживаю",
    "Спасибо за контент",
    "Очень полезно",
    "🔥",
    "Хороший контент",
    "Важная тема",
]

_BOT_COMMANDS = ["/start", "/help", "/menu", "/info"]

# Действия по дням разогрева — прогрессивная нагрузка.
#
# Читающие действия (см. services/warmup_actions.py) стоят уже в первом дне:
# они не расходуют ни одной пишущей квоты, а именно их не хватало — раньше
# свежему аккаунту после прогрессивного гейта оставались ровно три действия
# (presence, диалоги, чтение канала), и он изо дня в день повторял этот
# треугольник. Пишущие действия по-прежнему открываются постепенно.
_WARMUP_SCHEDULE: dict[str, list[str]] = {
    "days_1_3": [
        "read_channel",
        "view_profile",
        "open_chat",
        "mark_read",
        "update_presence",
        "browse_dialogs",
        "check_notifications",
        # читающие — безопасны с первого дня
        "deep_scroll",
        "view_posts",
        "open_media",
        "read_saved",
        "open_folders",
        "top_peers",
        "check_stickers",
    ],
    "days_4_7": [
        "read_channel",
        "view_profile",
        "join_channel",
        "send_reaction",
        "mark_read",
        "browse_dialogs",
        "forward_to_saved",
        "story_view",
        "check_notifications",
        "deep_scroll",
        "view_posts",
        "open_media",
        "read_saved",
        "open_folders",
        "top_peers",
        "check_stickers",
        "read_comments",
        "open_link",
        "search_in_channel",
        "channel_stories",
        "settings_peek",
    ],
    "days_8_14": [
        "read_channel",
        "join_channel",
        "send_reaction",
        "search",
        "forward_to_saved",
        "vote_poll",
        "own_channel_read",
        "mark_read",
        "story_view",
        "deep_scroll",
        "view_posts",
        "open_media",
        "read_saved",
        "open_folders",
        "top_peers",
        "check_stickers",
        "read_comments",
        "open_link",
        "search_in_channel",
        "channel_stories",
        "settings_peek",
        "explore_similar",
    ],
    "days_15_plus": [
        "read_channel",
        "join_channel",
        "send_reaction",
        "search",
        "dm_bot",
        "send_comment",
        "smart_bot_start",
        "smart_bot_help",
        "forward_to_saved",
        "vote_poll",
        "own_channel_read",
        "own_bot_start",
        "story_view",
        "deep_scroll",
        "view_posts",
        "open_media",
        "read_saved",
        "open_folders",
        "top_peers",
        "check_stickers",
        "read_comments",
        "open_link",
        "search_in_channel",
        "channel_stories",
        "settings_peek",
        "explore_similar",
    ],
}

# Профильные веса: определяют «характер» аккаунта при выборе действий.
#
# Веса заданы только для действий, которые составляют ХАРАКТЕР профиля;
# остальным `_profile_weighted_action` даёт базовый вес 0.03. С приходом
# читающих действий это перестало быть мелочью: их полтора десятка, и в сумме
# фон получается заметным — ровно то, что нужно, чтобы у аккаунта был не
# «скрипт из трёх команд», а поведение с длинным хвостом мелочей. Поэтому
# профильные действия перевешены явно, чтобы фон не съел характер.
_PROFILE_WEIGHTS: dict[str, dict[str, float]] = {
    "reader": {
        "read_channel": 0.40,
        "deep_scroll": 0.30,
        "view_posts": 0.25,
        "mark_read": 0.25,
        "open_media": 0.15,
        "browse_dialogs": 0.15,
        "read_comments": 0.12,
        "view_profile": 0.12,
        "send_reaction": 0.08,
    },
    "commenter": {
        "read_channel": 0.25,
        "send_comment": 0.30,
        "read_comments": 0.25,
        "send_reaction": 0.20,
        "mark_read": 0.15,
        "view_posts": 0.12,
        "vote_poll": 0.10,
    },
    "reactor": {
        "send_reaction": 0.45,
        "read_channel": 0.30,
        "view_posts": 0.20,
        "open_media": 0.18,
        "forward_to_saved": 0.15,
        "channel_stories": 0.12,
        "vote_poll": 0.10,
    },
    "lurker": {
        "browse_dialogs": 0.40,
        "mark_read": 0.35,
        "deep_scroll": 0.25,
        "view_posts": 0.20,
        "read_channel": 0.15,
        "read_saved": 0.12,
        "check_notifications": 0.10,
    },
    "mixed": {
        "read_channel": 0.25,
        "send_reaction": 0.20,
        "mark_read": 0.20,
        "deep_scroll": 0.18,
        "view_posts": 0.16,
        "browse_dialogs": 0.15,
        "open_media": 0.12,
        "view_profile": 0.10,
        "read_comments": 0.10,
        "explore_similar": 0.08,
        "forward_to_saved": 0.07,
        "vote_poll": 0.03,
    },
}


def _profile_weighted_action(profile: str, day_actions: list[str]) -> str:
    """Выбирает действие с учётом профиля аккаунта.

    Смещает вероятности в соответствии с профилем, исключает недоступные
    для текущего дня действия. Fallback на random.choice при нулевых весах.
    """
    weights = _PROFILE_WEIGHTS.get(profile, _PROFILE_WEIGHTS["mixed"])
    eligible = {a: weights.get(a, 0.03) for a in day_actions}
    total = sum(eligible.values())
    if total == 0:
        return random.choice(day_actions)
    return random.choices(
        list(eligible.keys()),
        weights=[v / total for v in eligible.values()],
        k=1,
    )[0]


@dataclass
class WarmupPlan:
    plan_id: int
    account_id: int
    owner_id: int
    current_day: int
    target_days: int
    daily_actions: int
    status: str


def _compute_warmup_level(actions_done: int) -> str:
    """Определяет уровень прогрева по количеству выполненных действий за сессию."""
    if actions_done >= 6:
        return "deep"
    if actions_done >= 3:
        return "medium"
    return "light"


WARMUP_PROFILES = ("reader", "commenter", "reactor", "lurker", "mixed")
WARMUP_NICHES = ("general", "tech", "news", "crypto", "sports", "entertainment")


def normalize_warmup_channels(raw, limit: int = 50) -> list[str]:
    """Приводит пользовательский ввод каналов к списку валидных @username.

    Принимает список или строку (каналы через перенос/запятую). Отсекает мусор,
    поддерживает t.me/<name> и @name, дедуплицирует с сохранением порядка,
    ограничивает количество (защита от гигантских списков). Общий хелпер для
    UI-эндпоинта прогрева и любых других мест, где нужен разбор каналов.
    """
    import re as _re

    if isinstance(raw, str):
        raw = _re.split(r"[\n,]+", raw)
    out: list[str] = []
    for ch in (raw or []):
        ch = str(ch).strip().lstrip("@").strip()
        if not ch:
            continue
        m = _re.match(r"^(?:https?://t\.me/|t\.me/)?([A-Za-z0-9_]{3,32})/?$", ch)
        if m:
            out.append("@" + m.group(1))
    return list(dict.fromkeys(out))[:limit]


async def get_account_niche_channels(pool: asyncpg.Pool, account_id: int) -> list[str]:
    """Возвращает список каналов для прогрева с учётом нишевого профиля аккаунта."""
    try:
        row = await pool.fetchrow(
            "SELECT niche, custom_channels FROM account_niche_profiles WHERE account_id=$1",
            account_id,
        )
        if row:
            custom: list = row["custom_channels"] or []
            if custom:
                return custom
            niche = row["niche"] or "general"
            return _NICHE_CHANNELS.get(niche, _WARMUP_PUBLIC_CHANNELS)
    except Exception as e:
        log.debug("warmup get_niche_channels acc=%d: %s", account_id, e)
    return _WARMUP_PUBLIC_CHANNELS


# Сколько найденных каналов храним на аккаунт. Без потолка список рос бы
# бесконечно (поиск и «похожие каналы» приносят десятки ссылок за день), а
# интересы человека всё-таки конечны.
_INTEREST_LIMIT = 60

# Насколько широк круг каналов аккаунта. Раньше было жёстко 8 — навсегда, для
# любого аккаунта и любого дня. Живой человек за месяц подписывается на большее
# число каналов, чем за первую неделю, поэтому круг растёт вместе с прогревом.
_INTEREST_BASE = 8
_INTEREST_MAX = 28


def channel_pool_size(warmup_day: int | None) -> int:
    """Сколько каналов держит в обороте аккаунт на данном дне прогрева."""
    try:
        day = max(0, int(warmup_day or 0))
    except (TypeError, ValueError):
        day = 0
    return min(_INTEREST_MAX, _INTEREST_BASE + day)


async def remember_interests(
    pool: asyncpg.Pool, account_id: int, refs: list[str], source: str = "discovery"
) -> int:
    """Запомнить каналы, которые аккаунт САМ нашёл в ходе прогрева.

    Из-за чего это вообще нужно: пул каналов прогрева — двадцать один @канал,
    зашитый в код, один на весь флот. Сколько бы аккаунтов ни грелось, все они
    ходят по одним и тем же адресам — это кластеризует когорту ровно так же,
    как совпадающий граф вступлений, от которого мы уже уходили.

    Найденное в «похожих каналах» и в поиске у каждого аккаунта своё, потому
    что зависит от того, что он читал. Список личный, растёт сам, живёт в базе
    (в памяти процесса ему нельзя: реплик может быть больше одной).
    """
    refs = [r for r in dict.fromkeys(refs or []) if r]
    if not refs:
        return 0
    try:
        await pool.executemany(
            """INSERT INTO account_warmup_interests(account_id, channel_ref, source)
               VALUES ($1, $2, $3)
               ON CONFLICT (account_id, channel_ref) DO UPDATE
                   SET seen_count = account_warmup_interests.seen_count + 1,
                       last_seen_at = NOW()""",
            [(account_id, r, source) for r in refs[:_INTEREST_LIMIT]],
        )
        # Держим потолок: лишнее вытесняется по давности находки.
        await pool.execute(
            """DELETE FROM account_warmup_interests
               WHERE account_id = $1
                 AND channel_ref NOT IN (
                     SELECT channel_ref FROM account_warmup_interests
                     WHERE account_id = $1
                     ORDER BY COALESCE(last_seen_at, found_at) DESC
                     LIMIT $2)""",
            account_id,
            _INTEREST_LIMIT,
        )
        return len(refs)
    except Exception as e:
        # Прогрев не должен падать из-за журнала интересов.
        log.debug("warmup: interests save acc=%s: %s", account_id, e)
        return 0


async def get_discovered_channels(pool: asyncpg.Pool, account_id: int) -> list[str]:
    """Каналы, найденные самим аккаунтом (свежие — первыми)."""
    try:
        rows = await pool.fetch(
            """SELECT channel_ref FROM account_warmup_interests
               WHERE account_id = $1
               ORDER BY COALESCE(last_seen_at, found_at) DESC
               LIMIT $2""",
            account_id,
            _INTEREST_LIMIT,
        )
        return [r["channel_ref"] for r in rows if r["channel_ref"]]
    except Exception as e:
        log.debug("warmup: interests read acc=%s: %s", account_id, e)
        return []


async def warmup_channel_pool(
    pool: asyncpg.Pool, account_id: int, warmup_day: int | None
) -> list[str]:
    """Круг каналов аккаунта: базовый (ниша/общий) + найденное им самим.

    Найденное идёт ПЕРВЫМ и занимает до половины круга: иначе оно навсегда
    осталось бы хвостом за двадцатью зашитыми каналами и не использовалось бы.
    """
    base = await get_account_niche_channels(pool, account_id)
    if not base:
        base = list(_WARMUP_PUBLIC_CHANNELS)
    size = channel_pool_size(warmup_day)
    base = _account_channels(account_id, base, k=min(size, len(base)))
    found = [r for r in await get_discovered_channels(pool, account_id) if r not in base]
    if not found:
        return base
    take = max(1, size // 2)
    mixed = found[:take] + base
    return list(dict.fromkeys(mixed))[:size]


# ── Создание плана прогрева: одна дверь на все пути ────────────────────────
#
# Раньше план заводили шесть путей (экран прогрева, карточка аккаунта,
# массовый прогрев в мини-аппе, три кнопки бота), и каждый писал его своим
# запросом. Расходились они во всём, что важно: карточка аккаунта заводила план
# на забаненном аккаунте (он стоял на «дне 0» вечно), бот обнулял день идущего
# прогрева, профиль поведения писал только экран прогрева. Теперь все пути
# зовут `create_warmup_plan` или `create_warmup_plans_bulk`, и правила живут
# здесь: тариф → владелец → аккаунт жив → запись плана и профиля одной
# транзакцией.

WARMUP_PLAN_TYPES = ("gentle", "standard", "aggressive")
_PLAN_DAILY = {"gentle": 5, "standard": 10, "aggressive": 12}
_PLAN_DAYS = {"gentle": 21, "standard": 14, "aggressive": 10}


class WarmupNotAllowed(PermissionError):
    """Прогрев на этом аккаунте заводить нельзя. Текст — для человека.

    `status` — HTTP-код для мини-аппа: 404 (не найден / чужой), 400 (нет
    сессии), 409 (аккаунт выключен, забанен или ограничен). Наследник
    PermissionError, чтобы старые обработчики отказа гейта ловили и его.
    """

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def plan_defaults(plan_type: str) -> tuple[int, int]:
    """(daily_actions, target_days) режима. Одна таблица на все пути."""
    return _PLAN_DAILY.get(plan_type, 10), _PLAN_DAYS.get(plan_type, 14)


_NICHE_PROFILES_DDL = """CREATE TABLE IF NOT EXISTS account_niche_profiles (
       account_id      BIGINT PRIMARY KEY,
       owner_id        BIGINT NOT NULL,
       niche           TEXT NOT NULL DEFAULT 'general',
       profile_type    TEXT NOT NULL DEFAULT 'reader',
       custom_channels TEXT[] DEFAULT '{}',
       flood_wait_count INT NOT NULL DEFAULT 0,
       last_flood_at   TIMESTAMPTZ,
       updated_at      TIMESTAMPTZ DEFAULT NOW()
   )"""

# Конфликт по аккаунту — это перезапуск плана. Идущий или приостановленный
# план продолжается с того же дня: раньше бот ставил current_day=0, мини-апп —
# нет, и одна и та же кнопка в двух местах то обнуляла неделю прогрева, то
# нет. Завершённый или отменённый план начинается заново. Старая жалоба
# (причина паузы, пропуска) снимается всегда: иначе новый план показывал бы
# причину, по которой встал предыдущий. Обновляется только план того же
# владельца (D5).
_PLAN_UPSERT_TAIL = """
   ON CONFLICT (account_id) DO UPDATE
       SET status='active',
           current_day = CASE WHEN account_warmup_plans.status IN ('active','paused')
                              THEN account_warmup_plans.current_day ELSE 0 END,
           started_at = CASE WHEN account_warmup_plans.status IN ('active','paused')
                             THEN account_warmup_plans.started_at ELSE NOW() END,
           completed_at = NULL,
           plan_type=EXCLUDED.plan_type, daily_actions=EXCLUDED.daily_actions,
           target_days=EXCLUDED.target_days,
           pause_reason=NULL, pause_detail=NULL, paused_at=NULL,
           pause_notified_at=NULL, last_skip_reason=NULL, last_skip_at=NULL
     WHERE account_warmup_plans.owner_id = EXCLUDED.owner_id"""


async def _upsert_niche_profile(
    conn, account_id: int, owner_id: int, niche: str | None,
    profile_type: str | None, custom_channels: list[str] | None,
) -> None:
    """Профиль поведения аккаунта (его читает движок прогрева).

    None в поле — «не менять»: у нового профиля оно берёт умолчание
    (general / mixed / без своих каналов), у существующего остаётся как было.
    Профиль чужого владельца не трогается.
    """
    await conn.execute(_NICHE_PROFILES_DDL)
    await conn.execute(
        """INSERT INTO account_niche_profiles(
               account_id, owner_id, niche, profile_type,
               custom_channels, updated_at)
           VALUES($1,$2,COALESCE($3,'general'),COALESCE($4,'mixed'),
                  COALESCE($5::text[], '{}'),now())
           ON CONFLICT (account_id) DO UPDATE
           SET niche=COALESCE($3, account_niche_profiles.niche),
               profile_type=COALESCE($4, account_niche_profiles.profile_type),
               custom_channels=COALESCE($5::text[],
                                        account_niche_profiles.custom_channels),
               updated_at=now()
           WHERE account_niche_profiles.owner_id = EXCLUDED.owner_id""",
        account_id, owner_id, niche, profile_type, custom_channels,
    )


async def update_warmup_plan(
    pool: asyncpg.Pool,
    owner_id: int,
    plan_id: int,
    *,
    daily_actions: int | None = None,
    target_days: int | None = None,
    profile_type: str | None = None,
    niche: str | None = None,
    custom_channels: list[str] | None = None,
) -> dict:
    """Поправить идущий или приостановленный план, не перезапуская его.

    Перезапуск через create_warmup_plan снимал паузу (status='active') — для
    правки темпа это неверно: приостановленный план должен остаться на паузе,
    день прогрева — тем же. None — поле не менять. Пределы те же, что при
    создании: 3–20 действий в день, 5–45 дней.
    """
    if profile_type is not None and profile_type not in WARMUP_PROFILES:
        raise WarmupNotAllowed(
            f"Профиль должен быть одним из: {', '.join(WARMUP_PROFILES)}", 400)
    if niche is not None and niche not in WARMUP_NICHES:
        raise WarmupNotAllowed(
            f"Ниша должна быть одной из: {', '.join(WARMUP_NICHES)}", 400)
    daily = None if daily_actions is None else max(3, min(20, int(daily_actions)))
    days = None if target_days is None else max(5, min(45, int(target_days)))
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """UPDATE account_warmup_plans
                      SET daily_actions = COALESCE($3, daily_actions),
                          target_days   = COALESCE($4, target_days)
                    WHERE id=$1 AND owner_id=$2 AND status IN ('active','paused')
                RETURNING account_id, daily_actions, target_days, status, current_day""",
                plan_id, owner_id, daily, days)
            if not row:
                raise WarmupNotAllowed("План не найден или уже завершён", 404)
            if profile_type is not None or niche is not None or custom_channels is not None:
                await _upsert_niche_profile(
                    conn, int(row["account_id"]), owner_id, niche, profile_type,
                    custom_channels)
    return dict(row)


async def create_warmup_plan(
    pool: asyncpg.Pool,
    owner_id: int,
    account_id: int,
    plan_type: str = "standard",  # standard / gentle / aggressive
    *,
    profile_type: str | None = None,
    niche: str | None = None,
    custom_channels: list[str] | None = None,
    daily_actions: int | None = None,
    target_days: int | None = None,
) -> int:
    """Создаёт (или перезапускает) план прогрева аккаунта. Возвращает plan_id.

    Единственный путь записи плана на один аккаунт. Порядок проверок важен:
    всё, что может отказать, идёт ДО записи.

      1. тариф и Ban Weather — тот же гейт, что у submit('account_warmup')
         (бросает PermissionError с текстом для человека);
      2. аккаунт этого владельца (account_id в боте приходит из callback и
         подделывается) — иначе WarmupNotAllowed(404);
      3. у аккаунта есть сессия и он жив: не выключен, не забанен, не в
         спам-блоке — иначе WarmupNotAllowed(400/409). Раньше это проверял
         только экран прогрева, а карточка аккаунта и бот заводили план на
         забаненном аккаунте, и он стоял на «дне 0» вечно.

    profile_type/niche/custom_channels — профиль поведения (движок читает его
    из account_niche_profiles); None — профиль не трогать. daily_actions и
    target_days — продвинутые переопределения, клампятся по безопасности.

    daily_actions — это ПОТОЛОК (target) на финальных днях. Реальное число
    действий в день рассчитывается через _actions_for_day_count() с рампой
    low→medium→high, поэтому свежий аккаунт никогда не получает максимум сразу.

    Выставляет acc_status='warming', чтобы ресурс-селектор и UI отличали
    прогреваемые аккаунты от обычных активных.
    """
    from services import operation_bus
    from services import warmup_status as _ws

    if plan_type not in WARMUP_PLAN_TYPES:
        raise WarmupNotAllowed(
            "Режим прогрева должен быть gentle, standard или aggressive", 400)
    if profile_type is not None and profile_type not in WARMUP_PROFILES:
        raise WarmupNotAllowed(
            f"Профиль должен быть одним из: {', '.join(WARMUP_PROFILES)}", 400)
    if niche is not None and niche not in WARMUP_NICHES:
        raise WarmupNotAllowed(
            f"Ниша должна быть одной из: {', '.join(WARMUP_NICHES)}", 400)

    await operation_bus.enforce_gates(pool, owner_id, "account_warmup")

    acc = await pool.fetchrow(
        "SELECT id, session_str, acc_status, is_active FROM tg_accounts "
        "WHERE id=$1 AND owner_id=$2",
        account_id, owner_id,
    )
    if not acc:
        raise WarmupNotAllowed("Аккаунт не найден", 404)
    if not acc["session_str"]:
        raise WarmupNotAllowed(
            "У аккаунта нет сессии — сначала переимпортируйте его", 400)
    ok, why = _ws.can_resume(None, acc["acc_status"], acc["is_active"])
    if not ok:
        raise WarmupNotAllowed(why, 409)

    daily, days = plan_defaults(plan_type)
    if daily_actions is not None:
        # >20 действий/день на свежем аккаунте — топ-триггер бана: жёсткий
        # потолок независимо от ввода.
        daily = max(3, min(20, int(daily_actions)))
    if target_days is not None:
        days = max(5, min(45, int(target_days)))

    async with pool.acquire() as conn:
        async with conn.transaction():
            if profile_type is not None or niche is not None:
                await _upsert_niche_profile(
                    conn, account_id, owner_id, niche or "general",
                    profile_type or "mixed", custom_channels)
            # Источник строки — живой аккаунт этого владельца: проверка выше и
            # запись не разъезжаются, даже если статус сменился между ними.
            row = await conn.fetchrow(
                """INSERT INTO account_warmup_plans(
                       owner_id, account_id, plan_type, daily_actions, target_days
                   )
                   SELECT $1, a.id, $3, $4, $5 FROM tg_accounts a
                    WHERE a.id = $2 AND a.owner_id = $1
                      AND a.is_active = TRUE AND a.session_str IS NOT NULL
                      AND """ + _acc_status.sql_not_dead("a.acc_status") + _PLAN_UPSERT_TAIL + """
                   RETURNING id""",
                owner_id, account_id, plan_type, daily, days,
            )
            if not row:
                # Транзакция откатит и профиль: профиль без плана — мусор.
                raise WarmupNotAllowed("Аккаунт недоступен для прогрева", 409)
    plan_id = row["id"]

    await _mark_warming(pool, owner_id, [account_id])
    log.info("warmup: plan %d for acc=%d (%s)", plan_id, account_id, plan_type)
    return plan_id


async def _mark_warming(pool: asyncpg.Pool, owner_id: int, account_ids: list[int],
                        *, stage_events: bool = True) -> None:
    """acc_status → 'warming', стадия CRM и кэш здоровья для заведённых планов.

    stage_events=False — для пакета: стадия CRM пишется запросом на аккаунт,
    а пакетный путь держит число запросов постоянным.
    """
    if not account_ids:
        return
    try:
        await pool.execute(
            """UPDATE tg_accounts
               SET acc_status = 'warming'
               WHERE id = ANY($1::bigint[]) AND owner_id = $2
                 AND is_active = TRUE
                 AND COALESCE(acc_status, 'active') = 'active'""",
            list(account_ids), owner_id,
        )
    except Exception as _e:
        log.warning("warmup: could not set acc_status=warming owner=%s: %s", owner_id, _e)

    from services import account_health as _ah

    for acc_id in account_ids:
        try:
            _ah.get_health(acc_id).warmup_state = _ah.WarmupState.WARMING
        except Exception:
            log_exc_swallow(log, "warmup: set warmup_state=warming failed")
        if not stage_events:
            continue
        # CRM-воронка: старт прогрева → авто-стадия «Прогрев» (только «сырой» аккаунт).
        try:
            await db.apply_account_stage_event(pool, acc_id, "warmup_start")
        except Exception:
            log_exc_swallow(log, "warmup: stage(warmup_start) failed")


_BULK_CANDIDATES_WHERE = (
    """a.owner_id=$1 AND a.is_active=TRUE AND a.session_str IS NOT NULL
       AND """ + _acc_status.sql_not_dead("a.acc_status") + """
       AND NOT EXISTS (
           SELECT 1 FROM account_warmup_plans wp
           WHERE wp.account_id=a.id AND wp.status='active')"""
)


async def count_warmup_candidates(pool: asyncpg.Pool, owner_id: int) -> int:
    """Скольким аккаунтам «прогреть все» реально заведёт план."""
    n = await pool.fetchval(
        "SELECT COUNT(*) FROM tg_accounts a WHERE " + _BULK_CANDIDATES_WHERE,
        owner_id)
    return int(n or 0)


# Сколько пакетов по `limit` планов заводится за одно нажатие (40 × 500 =
# 20 000 аккаунтов). Потолок только от бесконечного цикла: каждый пакет — одна
# транзакция в базе, действий в Telegram здесь нет.
_BULK_MAX_BATCHES = 40


async def create_warmup_plans_bulk(
    pool: asyncpg.Pool,
    owner_id: int,
    plan_type: str = "standard",
    profile_type: str = "mixed",
    niche: str = "general",
    limit: int = 500,
) -> dict:
    """Планы для ВСЕХ подходящих аккаунтов владельца — пакетами по `limit`,
    пока подходящие не кончатся.

    Раньше за нажатие заводился один пакет, и экран просил «нажмите ещё раз»
    на каждые следующие 500 аккаунтов. Создание плана — запись в базе, а не
    действие в Telegram, так что делить работу на нажатия незачем: сам прогрев
    идёт потом в своём темпе (run_warmup_loop).
    """
    total = 0
    res: dict = {}
    for _ in range(_BULK_MAX_BATCHES):
        res = await _create_warmup_plans_batch(
            pool, owner_id, plan_type=plan_type, profile_type=profile_type,
            niche=niche, limit=limit)
        total += int(res.get("started") or 0)
        if not res.get("left") or not res.get("started"):
            break
    return {**res, "started": total}


async def _create_warmup_plans_batch(
    pool: asyncpg.Pool,
    owner_id: int,
    plan_type: str = "standard",
    profile_type: str = "mixed",
    niche: str = "general",
    limit: int = 500,
) -> dict:
    """Один пакет планов для подходящих аккаунтов владельца.

    Подходящий — включён, с сессией, не мёртвый и не в спам-блоке
    (`sql_not_dead`) и ЕЩЁ БЕЗ активного плана. Последнее — главное: кнопка
    «Создать планы для всех» в боте брала все включённые аккаунты и через
    ON CONFLICT обнуляла день каждому, кто уже грелся, а спам-блокнутых
    возвращала под нагрузку. Снятием спам-блока занимается реабилитация, а не
    прогрев.

    Запросов — константа на пакет, а не по два на аккаунт. Бросает
    PermissionError (нет подписки / Ban Weather) до любой записи.

    За раз заводится не больше `limit` планов. Если подходящих больше, в ответе
    `left` — сколько осталось без плана; следующий пакет заводит
    create_warmup_plans_bulk сам.
    """
    from services import operation_bus

    await operation_bus.enforce_gates(pool, owner_id, "account_warmup")

    plan_type = (plan_type or "standard").strip()
    if plan_type not in WARMUP_PLAN_TYPES:
        plan_type = "standard"
    profile_type = (profile_type or "mixed").strip().lower()
    if profile_type not in WARMUP_PROFILES:
        profile_type = "mixed"
    niche = (niche or "general").strip().lower()
    if niche not in WARMUP_NICHES:
        niche = "general"
    daily, days = plan_defaults(plan_type)

    rows = await pool.fetch(
        "SELECT a.id FROM tg_accounts a WHERE " + _BULK_CANDIDATES_WHERE
        + " ORDER BY a.id LIMIT $2",
        owner_id, int(limit),
    )
    acc_ids = [int(r["id"]) for r in (rows or [])]
    if not acc_ids:
        return {"ok": True, "started": 0,
                "note": "Нет подходящих аккаунтов (все уже греются или недоступны)"}
    # Транзакция — чтобы пакет не остался наполовину заведённым: профиль ниши
    # без плана прогрева — мусор, который потом никто не подберёт. unnest
    # разворачивает массив id прямо в источник INSERT. Источник плана ещё раз
    # сверяется с tg_accounts владельца и с тем, что активного плана нет:
    # параллельный запуск не обнулит план, заведённый между выборкой и записью.
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(_NICHE_PROFILES_DDL)
            await conn.execute(
                """INSERT INTO account_niche_profiles(account_id, owner_id, niche, profile_type, updated_at)
                   SELECT acc_id, $2, $3, $4, now() FROM unnest($1::bigint[]) AS acc_id
                   ON CONFLICT (account_id) DO UPDATE SET niche=$3, profile_type=$4, updated_at=now()
                   WHERE account_niche_profiles.owner_id = EXCLUDED.owner_id""",
                acc_ids, owner_id, niche, profile_type)
            done = await conn.fetch(
                """INSERT INTO account_warmup_plans(owner_id, account_id, plan_type, daily_actions, target_days)
                   SELECT $1, a.id, $3, $4, $5
                     FROM tg_accounts a
                    WHERE a.id = ANY($2::bigint[]) AND a.owner_id = $1
                      AND NOT EXISTS (
                          SELECT 1 FROM account_warmup_plans wp
                           WHERE wp.account_id=a.id AND wp.status='active')"""
                + _PLAN_UPSERT_TAIL + """
                   RETURNING account_id""",
                owner_id, acc_ids, plan_type, daily, days)
    started_ids = [int(r["account_id"]) for r in (done or [])]
    await _mark_warming(pool, owner_id, started_ids, stage_events=False)
    # Пакет упёрся в потолок — значит, могли остаться аккаунты без плана.
    left = (await count_warmup_candidates(pool, owner_id)
            if len(acc_ids) >= int(limit) else 0)
    return {"ok": True, "started": len(started_ids), "left": left,
            "plan_type": plan_type, "profile_type": profile_type, "niche": niche}


async def get_active_plans(pool: asyncpg.Pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        """SELECT wp.*, a.phone, a.first_name, a.trust_score
           FROM account_warmup_plans wp
           JOIN tg_accounts a ON a.id = wp.account_id
           WHERE wp.owner_id=$1 AND wp.status='active'
           ORDER BY wp.started_at""",
        owner_id,
    )
    return [dict(r) for r in rows]


# Действия, разрешённые самому свежему/самому «больному» аккаунту (уровень 0).
#
# Их было три, и этого мало не из-за осторожности, а по недосмотру: в наборе
# просто не было безопасных действий, кроме этих трёх. Всё, что добавлено ниже,
# НИЧЕГО НЕ ПИШЕТ в Telegram — это те же запросы, что шлёт официальный клиент,
# когда человек листает ленту, открывает фото, заходит в Избранное или папки.
# Ban-риска у них нет по построению, а разнообразие они дают именно там, где
# оно нужнее всего: на первых днях, когда пишущее делать ещё нельзя.
_WARM_SAFE_ACTIONS = (
    "update_presence",
    "browse_dialogs",
    "read_channel",
    "mark_read",
    "view_profile",
    "open_chat",
    "check_notifications",
    "deep_scroll",
    "view_posts",
    "open_media",
    "read_saved",
    "open_folders",
    "top_peers",
    "check_stickers",
)
_WARM_RISKY_L1 = ("send_comment", "send_reaction", "forward_to_saved")


def _maturity_level(age_days: float | None, warmup_day: int | None) -> int:
    """Зрелость аккаунта 0..3 по возрасту и пройденным дням прогрева.

    Неизвестное значение НЕ ограничивает (999) — ограничивает второй сигнал.
    """
    a = 999.0 if age_days is None else float(age_days)
    d = 999 if warmup_day is None else int(warmup_day)
    if a < 2 or d < 3:
        return 0
    if a < 7 or d < 7:
        return 1
    if a < 14 or d < 14:
        return 2
    return 3


def _health_level(trust_score: float | None) -> int:
    """Здоровье 0..3 по trust_score (шкала 0..1, пороги как во всём проекте)."""
    t = 1.0 if trust_score is None else float(trust_score)
    if t < 0.3:
        return 0
    if t < 0.5:
        return 1
    if t < 0.7:
        return 2
    return 3


def _progressive_actions(
    available: list[str],
    *,
    trust_score: float | None = None,
    age_days: float | None = None,
    warmup_day: int | None = None,
) -> list[str]:
    """Урезать набор действий прогрева по СТРОГОМУ из двух сигналов.

    Раньше гейт зависел только от trust_score, но trust_score в проекте — это
    ЗДОРОВЬЕ: здоровый аккаунт получает 1.0 с первого дня, поэтому гейт
    фактически не ограничивал ничего — свежий аккаунт с нуля писал комментарии
    и ставил реакции (сильный ban-сигнал). В пути одиночных планов гейта не
    было вовсе. Теперь ограничивает и зрелость (возраст + день прогрева).

    Пустой список никогда не возвращается: цепочка фильтров могла обнулить
    набор, и random.choice() упал бы с IndexError.
    """
    level = min(_maturity_level(age_days, warmup_day), _health_level(trust_score))
    if level <= 0:
        out = [a for a in available if a in _WARM_SAFE_ACTIONS]
    elif level == 1:
        out = [a for a in available if a not in _WARM_RISKY_L1]
    elif level == 2:
        out = [a for a in available if a != "send_comment"]
    else:
        out = list(available)
    if not out:
        out = [a for a in available if a in _WARM_SAFE_ACTIONS] or list(_WARM_SAFE_ACTIONS)
    return out


def _get_actions_for_day(day: int) -> list[str]:
    if day <= 3:
        return _WARMUP_SCHEDULE["days_1_3"]
    if day <= 7:
        return _WARMUP_SCHEDULE["days_4_7"]
    if day <= 14:
        return _WARMUP_SCHEDULE["days_8_14"]
    return _WARMUP_SCHEDULE["days_15_plus"]


# Единый источник правды — services/warmup_actions.FATAL_ERRORS: примитивы
# прогрева живут в обоих модулях и должны считать «аккаунт мёртв» одинаково.
_FATAL_ERRORS = _wa.FATAL_ERRORS

# Restriction signals: account is rate-limited/spam-flagged → must STOP warming it,
# not keep hammering. Distinct from fatal (ban) — account is alive but throttled.
_RESTRICTION_ERRORS = frozenset(
    {
        "PeerFloodError",
        "UserRestrictedError",
    }
)


async def _note_flood(pool, account_id: int, exc: BaseException) -> int:
    """Записать паузу Telegram в общий пульс здоровья. Вернуть её длительность.

    Прогрев умел паузу переждать и даже остановить план, но нигде её не
    записывал. Для остального продукта аккаунт при этом оставался спокойным:
    выбор аккаунта под операцию, разбор аудитории или рассылку брал его сразу
    же и уводил под то же самое действующее ограничение, где следующая пауза
    будет длиннее предыдущей.
    """
    try:
        from services import flood_engine as _fe

        secs = _fe.flood_seconds(exc) or 0
        if secs > 0 and account_id:
            await _fe.record_flood(pool, int(account_id), int(secs), "warmup")
        return secs
    except Exception:
        log.warning("warmup: пауза Telegram не записана в пульс здоровья",
                    exc_info=True)
        return 0


def _is_fatal_error(etype: str, error_text: str = "") -> bool:
    if etype in _FATAL_ERRORS:
        return True
    low = (error_text or "").lower()
    return any(
        m in low
        for m in (
            "auth_key_unregistered",
            "session_revoked",
            "session_expired",
            "user_deactivated",
            "phone_number_banned",
            "key is not registered",
            "registered in the system",
        )
    )


def _is_restriction_error(etype: str, error_text: str = "") -> bool:
    if etype in _RESTRICTION_ERRORS:
        return True
    low = (error_text or "").lower()
    return "peer_flood" in low or "spam" in low or "too many requests" in low


# FloodWait longer than this (seconds) is treated as a stop-the-session signal:
# we pause the plan rather than blocking a task for hours. Telegram escalates if
# you keep issuing calls while a long flood-wait is active.
_MAX_FLOOD_WAIT_INLINE = 1800  # 30 min

# Серия подряд провалившихся действий (не классифицированных как fatal/restriction/
# flood — таймауты, generic-ошибки, недоступные каналы). Высокая серия сама по себе
# сигнал «что-то не так с аккаунтом» — продолжать долбить = риск. При достижении —
# прерываем ДНЕВНОЙ прогон (план не паузим: следующий цикл повторит, вдруг транзиент).
_WARMUP_MAX_FAIL_STREAK = 6


def _fail_streak_abort(fail_streak: int) -> bool:
    """True если серия провалов достигла потолка безопасности — прервать дневной прогон."""
    return fail_streak >= _WARMUP_MAX_FAIL_STREAK


def _actions_for_day_count(day: int, target_daily: int) -> int:
    """Ramp action volume low→medium→high so fresh accounts are never hit at max.

    A brand-new (day 0) account does only a few actions; volume rises with age.
    This is the single most important ban-avoidance control for warmup.
    """
    if day <= 1:
        return max(2, target_daily // 4)
    if day <= 4:
        return max(3, target_daily // 2)
    if day <= 9:
        return max(4, (target_daily * 3) // 4)
    return target_daily

def _reading_bonus(day: int, target_daily: int) -> int:
    """Сколько ЧИТАЮЩИХ действий аккаунт делает СВЕРХ дневного бюджета.

    Дневной бюджет (`_actions_for_day_count`) — это бюджет РИСКА: он существует
    потому, что среди действий есть пишущие, и именно их число нельзя
    наращивать. Читающие действия ничего не пишут, никакой квоты не расходуют и
    в этот бюджет попадать не обязаны.

    Без такой развилки «больше разнообразия» означало бы ровно те же 5–12
    действий в день, просто выбранных из более длинного списка: флот смотрел бы
    не больше каналов и постов, а столько же. Здесь добавляется именно объём —
    и только там, где он бесплатен.

    Растёт вместе с прогревом: свежий аккаунт, у которого вообще мало трафика,
    не должен внезапно прочитывать по сотне постов в сутки.
    """
    try:
        day = max(0, int(day or 0))
        target_daily = max(1, int(target_daily or 1))
    except (TypeError, ValueError):
        day, target_daily = 0, 1
    if day <= 1:
        return max(2, target_daily // 2)
    if day <= 4:
        return max(3, target_daily)
    return min(16, max(4, (target_daily * 3) // 2))


def _reading_only(actions: list[str]) -> list[str]:
    """Оставить только действия, которые ничего не пишут в Telegram."""
    return [
        a
        for a in actions
        if a in _ACTION_SPECS and not _ACTION_SPECS[a].writes
    ]


def _time_of_day_multiplier(geo_country: str | None = None, account_id=None) -> float:
    """Множитель темпа по ЛОКАЛЬНОМУ времени аккаунта (гео его прокси).

    Раньше весь флот жил по захардкоженному Киеву (UTC+2, без учёта DST):
    аккаунт на US-прокси «бодрствовал» в киевские часы — поведенческий
    рассинхрон с заявленным гео, который Telegram видит. `geo_tempo` уже
    использовался op_worker/ghost_engine/chat_warmup; прогрев оставался
    единственной подсистемой на хардкоде.

    При неизвестном гео geo_tempo сам откатывается на серверное время — без
    регрессии. `account_id` накладывает персональный хронотип: флот не
    замедляется синхронно в один и тот же час (анти-сигнатура ботнета).
    """
    from services import geo_tempo

    return geo_tempo.local_factor(geo_country, account_id=account_id)


# In-memory guards: предотвращают одновременный запуск прогрева одного и того же плана/сессии
_active_plan_ids: set[int] = set()
_active_session_ids: set[int] = set()
_plan_locks: dict[int, asyncio.Lock] = {}  # Per-plan locks for fine-grained concurrency
_session_locks: dict[int, asyncio.Lock] = {}  # Per-session locks
_global_lock = asyncio.Lock()  # For accessing _plan_locks/_session_locks dicts


async def _get_plan_lock(plan_id: int) -> asyncio.Lock:
    """Get or create a lock for a specific plan."""
    async with _global_lock:
        if plan_id not in _plan_locks:
            _plan_locks[plan_id] = asyncio.Lock()
        return _plan_locks[plan_id]


async def _get_session_lock(session_id: int) -> asyncio.Lock:
    """Get or create a lock for a specific session."""
    async with _global_lock:
        if session_id not in _session_locks:
            _session_locks[session_id] = asyncio.Lock()
        return _session_locks[session_id]


async def _perform_read_channel(client, channel_ref: str) -> bool:
    """Читаем канал: получаем последние 10-15 сообщений, имитируем скролл."""
    try:
        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        limit = random.randint(10, 15)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=limit), timeout=_TG_TIMEOUT)
        if not msgs:
            return False
        # Имитируем поочерёдное "чтение" каждого сообщения
        for _ in msgs:
            await asyncio.sleep(random.uniform(0.8, 2.5))
        await asyncio.sleep(random.uniform(2, 5))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup read_channel %s", channel_ref)
        return False


async def _perform_view_profile(client, channel_ref: str) -> bool:
    """Открываем профиль/инфо канала."""
    try:
        from telethon.tl.functions.channels import GetFullChannelRequest

        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        await asyncio.wait_for(client(GetFullChannelRequest(entity)), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(3, 8))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup view_profile %s", channel_ref)
        return False


async def _perform_open_chat(client, channel_ref: str) -> bool:
    """Открываем чат и просматриваем сообщения (симуляция скролла)."""
    try:
        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        count = random.randint(8, 20)
        async for _msg in client.iter_messages(entity, limit=count):
            await asyncio.sleep(random.uniform(0.5, 1.8))
        await asyncio.sleep(random.uniform(1, 4))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup open_chat %s", channel_ref)
        return False


async def _perform_send_reaction(client, channel_ref: str) -> bool:
    """Ставим реакцию на случайное сообщение в канале."""
    try:
        from telethon.tl.functions.messages import SendReactionRequest
        from telethon.tl.types import ReactionEmoji

        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=10), timeout=_TG_TIMEOUT)
        if not msgs:
            return False
        msg = random.choice(list(msgs))
        emoticon = random.choice(_WARMUP_REACTIONS)
        await asyncio.wait_for(client(
            SendReactionRequest(
                peer=entity,
                msg_id=msg.id,
                reaction=[ReactionEmoji(emoticon=emoticon)],
            )
        ), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(1, 4))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup send_reaction %s", channel_ref)
        return False


async def _perform_dm_bot(client) -> bool:
    """Открываем официального бота и отправляем /start."""
    try:
        bot_handle = random.choice(_WARMUP_BOTS)
        entity = await asyncio.wait_for(client.get_entity(bot_handle), timeout=_TG_TIMEOUT)
        await asyncio.wait_for(client.send_message(entity, "/start"), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(5, 15))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup dm_bot")
        return False


async def _perform_join_channel(client, channel_ref: str) -> bool:
    """Вступаем в публичный канал."""
    try:
        from telethon.tl.functions.channels import JoinChannelRequest

        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        await asyncio.wait_for(client(JoinChannelRequest(entity)), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(3, 8))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        if etype == "FloodWaitError":
            seconds = getattr(e, "seconds", 60)
            log.warning(
                "warmup join_channel FloodWait %ds for %s", seconds, channel_ref
            )
            await asyncio.sleep(min(seconds, 300))
            raise
        log_exc_swallow(log, "warmup join_channel %s", channel_ref)
        return False


async def _perform_search(client, query: str, found: list | None = None) -> bool:
    """Поиск в Telegram.

    Выдача больше не выбрасывается: найденные каналы уходят в личный список
    интересов аккаунта. Человек, который ищет и никогда не открывает найденное,
    ведёт себя страннее того, кто не ищет вовсе.
    """
    try:
        from telethon.tl.functions.contacts import SearchRequest

        res = await asyncio.wait_for(client(SearchRequest(q=query, limit=5)), timeout=_TG_TIMEOUT)
        _wa._collect(
            found,
            [
                getattr(c, "username", "")
                for c in list(getattr(res, "chats", None) or [])
                if getattr(c, "broadcast", False) or getattr(c, "megagroup", False)
            ],
        )
        await asyncio.sleep(random.uniform(3, 7))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup search %s", query)
        return False


async def _perform_mark_read(client, channel_ref: str) -> bool:
    """ReadHistoryRequest — реально отмечает сообщения прочитанными."""
    try:
        from telethon.tl.functions.messages import ReadHistoryRequest

        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=5), timeout=_TG_TIMEOUT)
        if msgs:
            await asyncio.wait_for(client(ReadHistoryRequest(peer=entity, max_id=msgs[0].id)), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(2, 5))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup mark_read %s", channel_ref)
        return False


async def _perform_update_presence(client) -> bool:
    """UpdateStatusRequest — симулируем онлайн-присутствие.

    offline=True всегда выставляется в finally: иначе при ошибке между
    online и offline аккаунт остаётся «вечно онлайн» — антифингерпринт-сигнал.
    """
    from telethon.tl.functions.account import UpdateStatusRequest

    went_online = False
    try:
        await asyncio.wait_for(client(UpdateStatusRequest(offline=False)), timeout=_TG_TIMEOUT)
        went_online = True
        await asyncio.sleep(random.uniform(10, 30))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup update_presence")
        return False
    finally:
        if went_online:
            try:
                await asyncio.wait_for(client(UpdateStatusRequest(offline=True)), timeout=_TG_TIMEOUT)
            except Exception:
                log_exc_swallow(log, "warmup update_presence offline reset")


async def _perform_browse_dialogs(client) -> bool:
    """GetDialogs — симуляция открытия списка диалогов."""
    try:
        dialogs = await asyncio.wait_for(client.get_dialogs(limit=random.randint(10, 20)), timeout=_TG_TIMEOUT)
        for _ in dialogs[: random.randint(3, 7)]:
            await asyncio.sleep(random.uniform(0.5, 1.5))
        await asyncio.sleep(random.uniform(3, 8))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup browse_dialogs")
        return False


async def _perform_forward_to_saved(client, channel_ref: str) -> bool:
    """Пересылаем интересный пост в Saved Messages."""
    try:
        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=20), timeout=_TG_TIMEOUT)
        if not msgs:
            return False
        candidates = [m for m in msgs if m.media or (m.text and len(m.text or "") > 50)]
        msg = random.choice(candidates if candidates else list(msgs))
        await asyncio.wait_for(client.forward_messages("me", msg), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(2, 6))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup forward_to_saved %s", channel_ref)
        return False


async def _perform_vote_poll(client, channel_ref: str) -> bool:
    """Голосуем в опросе если есть в канале."""
    try:
        from telethon.tl.functions.messages import SendVoteRequest
        from telethon.tl.types import MessageMediaPoll

        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=30), timeout=_TG_TIMEOUT)
        poll_msgs = [
            m
            for m in msgs
            if isinstance(m.media, MessageMediaPoll)
            and not m.media.poll.closed
            and not (m.media.results and m.media.results.min)
        ]
        if not poll_msgs:
            return False
        msg = random.choice(poll_msgs)
        options = msg.media.poll.answers
        if not options:
            return False
        chosen = random.choice(options)
        await asyncio.wait_for(client(
            SendVoteRequest(peer=entity, msg_id=msg.id, options=[chosen.option])
        ), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(2, 5))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup vote_poll %s", channel_ref)
        return False


async def _perform_send_comment(client, channel_ref: str, account_id: int | None = None) -> bool:
    """Отправляем комментарий к посту через группу обсуждений."""
    try:
        from telethon.tl.functions.channels import GetFullChannelRequest

        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        if not hasattr(entity, "broadcast") or not entity.broadcast:
            return False  # only channels have discussions
        full = await asyncio.wait_for(client(GetFullChannelRequest(entity)), timeout=_TG_TIMEOUT)
        linked_id = getattr(full.full_chat, "linked_chat_id", None)
        if not linked_id:
            return False
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=20), timeout=_TG_TIMEOUT)
        msg_with_replies = [m for m in msgs if m.replies and m.replies.replies > 0]
        if not msg_with_replies:
            return False
        post = random.choice(msg_with_replies[:5])
        comment = _warm_comment_text(account_id, salt=getattr(post, 'id', ''))
        discussion = await asyncio.wait_for(client.get_entity(linked_id), timeout=_TG_TIMEOUT)
        await asyncio.wait_for(client.send_message(discussion, comment, comment_to=post.id), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(5, 15))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup send_comment %s", channel_ref)
        return False


async def _perform_smart_bot_cmd(client, bot_ref: str, command: str = "/start") -> bool:
    """Отправляем команду боту, читаем ответ — умная имитация пользователя."""
    try:
        entity = await asyncio.wait_for(client.get_entity(bot_ref), timeout=_TG_TIMEOUT)
        await asyncio.wait_for(client.send_message(entity, command), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(3, 10))
        # Читаем ответ бота
        await asyncio.wait_for(client.get_messages(entity, limit=3), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(2, 5))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup smart_bot_cmd %s %s", bot_ref, command)
        return False


async def _perform_own_channel_read(client, channel_ref: str) -> bool:
    """Читаем и реагируем на пост в своём канале (имитация органического просмотра)."""
    try:
        from telethon.tl.functions.messages import (
            ReadHistoryRequest,
            SendReactionRequest,
        )
        from telethon.tl.types import ReactionEmoji

        entity = await asyncio.wait_for(client.get_entity(channel_ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=10), timeout=_TG_TIMEOUT)
        if not msgs:
            return False
        # Mark as read
        await asyncio.wait_for(client(ReadHistoryRequest(peer=entity, max_id=msgs[0].id)), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(3, 8))
        # With 40% chance add reaction
        if random.random() < 0.4:
            msg = random.choice(list(msgs))
            emoticon = random.choice(_WARMUP_REACTIONS)
            try:
                await asyncio.wait_for(client(
                    SendReactionRequest(
                        peer=entity,
                        msg_id=msg.id,
                        reaction=[ReactionEmoji(emoticon=emoticon)],
                    )
                ), timeout=_TG_TIMEOUT)
                await asyncio.sleep(random.uniform(1, 3))
            except Exception:
                log_exc_swallow(log, "warmup: send reaction failed")
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup own_channel_read %s", channel_ref)
        return False


async def _perform_story_view(client) -> bool:
    """Просматривает доступные истории контактов (Stories)."""
    try:
        try:
            from telethon.tl.functions.stories import GetAllStoriesRequest

            await asyncio.wait_for(client(GetAllStoriesRequest(next=False, hidden=False)), timeout=_TG_TIMEOUT)
            await asyncio.sleep(random.uniform(4, 12))
        except (ImportError, AttributeError):
            # Stories API not available on this client version - skip gracefully
            log.debug("warmup story_view: API not available, skipping")
            return True  # Not a failure, just not supported
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup story_view")
        return False


async def _perform_check_notifications(client) -> bool:
    """Симулирует проверку уведомлений (GetState)."""
    try:
        from telethon.tl.functions.updates import GetStateRequest

        await asyncio.wait_for(client(GetStateRequest()), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(2, 6))
        return True
    except Exception as e:
        etype = type(e).__name__
        if etype in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "warmup check_notifications")
        return False


# ── единая таблица действий прогрева ─────────────────────────────────────────
#
# Раньше диспетчеров было ДВА: один в пути планов, второй в пути сессий, оба
# написаны руками цепочкой elif. Они разъехались: путь сессий не умел
# view_profile, open_chat, join_channel, search, dm_bot, story_view и
# check_notifications — и, что хуже, заканчивался `else: success = True`, то
# есть считал неизвестное действие ВЫПОЛНЕННЫМ. Больше половины «прогрева» в
# этом пути была отчётом о действиях, которых не было.
#
# Теперь таблица одна, обе ветки зовут perform_action(), а неизвестное действие
# честно проваливается и пишет ошибку в лог. Паритет стережёт
# tests/test_warmup_action_parity.py.


@dataclass(frozen=True)
class ActionSpec:
    """Описание одного действия прогрева.

    label     — как действие называется в журнале (бот и мини-апп);
    progress  — короткая строка для прогресс-коллбэка;
    target    — откуда берётся цель: channel / own_channel / own_bot / none;
    timeout   — потолок ожидания; без него зависший вызов съедал весь день;
    writes    — пишет ли действие что-то в Telegram (расходует ли квоту);
    discovers — приносит ли новые каналы в личный список интересов;
    pre_delay — пауза перед действием (человек сначала смотрит, потом жмёт).
    """

    label: str
    progress: str
    target: str
    timeout: float
    writes: bool
    discovers: bool = False
    pre_delay: tuple[float, float] | None = None


_ACTION_SPECS: dict[str, ActionSpec] = {
    # ── исторический набор ───────────────────────────────────────────────────
    "read_channel": ActionSpec("📖 Читал канал", "📖 читаю канал", "channel", 60, False),
    "view_profile": ActionSpec("👁 Смотрел профиль", "👁 смотрю профиль", "channel", 60, False),
    "open_chat": ActionSpec("💬 Открыл чат", "💬 открываю чат", "channel", 60, False),
    "mark_read": ActionSpec("✅ Отметил прочитанным", "✅ отмечаю прочитанным", "channel", 60, False),
    "update_presence": ActionSpec("🟢 Онлайн-присутствие", "🟢 онлайн-присутствие", "none", 60, False),
    "browse_dialogs": ActionSpec("📱 Проверил диалоги", "📱 проверяю диалоги", "none", 60, False),
    "check_notifications": ActionSpec("🔔 Проверял уведомления", "🔔 проверяю уведомления", "none", 20, False),
    "story_view": ActionSpec("📸 Смотрел сторис", "📸 просматриваю истории", "none", 30, False),
    "search": ActionSpec("🔍 Поиск по слову", "🔍 поиск", "query", 60, False, discovers=True),
    "dm_bot": ActionSpec("🤖 Написал боту /start", "🤖 пишу боту", "none", 60, True),
    "join_channel": ActionSpec("🔔 Вступил в канал", "🔔 вступаю в канал", "channel", 60, True),
    "send_reaction": ActionSpec(
        "❤️ Поставил реакцию", "❤️ реакция на пост", "channel", 60, True,
        pre_delay=(2.0, 8.0),
    ),
    "send_comment": ActionSpec(
        "💬 Оставил комментарий", "💬 оставляю комментарий", "channel", 90, True,
        pre_delay=(3.0, 12.0),
    ),
    "forward_to_saved": ActionSpec("📌 Сохранил пост", "📌 сохраняю пост", "channel", 60, True),
    "vote_poll": ActionSpec("📊 Проголосовал в опросе", "📊 голосую в опросе", "channel", 60, True),
    "own_channel_read": ActionSpec("📡 Читал свой канал", "📡 читаю свой канал", "own_channel", 60, False),
    "smart_bot_start": ActionSpec("🤖 /start своему боту", "🤖 /start своему боту", "own_bot", 60, True),
    "own_bot_start": ActionSpec("🤖 Запустил своего бота", "🤖 запуск своего бота", "own_bot", 60, True),
    "smart_bot_help": ActionSpec("🤖 /help своему боту", "🤖 /help своему боту", "own_bot", 60, True),
    # ── читающие действия (services/warmup_actions.py) ───────────────────────
    "deep_scroll": ActionSpec("📜 Листал ленту вглубь", "📜 листаю ленту", "channel", 180, False),
    "view_posts": ActionSpec("👀 Просмотрел посты", "👀 просматриваю посты", "channel", 90, False),
    "read_comments": ActionSpec("🧵 Читал комментарии", "🧵 читаю комментарии", "channel", 120, False),
    "open_media": ActionSpec("🖼 Открыл фото из поста", "🖼 открываю фото", "channel", 120, False),
    "open_link": ActionSpec("🔗 Перешёл по ссылке", "🔗 открываю ссылку", "channel", 90, False, discovers=True),
    "search_in_channel": ActionSpec("🔎 Искал внутри канала", "🔎 ищу в канале", "channel", 90, False),
    "explore_similar": ActionSpec("🧭 Смотрел похожие каналы", "🧭 смотрю похожие каналы", "channel", 90, False, discovers=True),
    "channel_stories": ActionSpec("📸 Смотрел истории канала", "📸 истории канала", "channel", 90, False),
    "read_saved": ActionSpec("⭐️ Заходил в Избранное", "⭐️ открываю Избранное", "none", 60, False),
    "check_stickers": ActionSpec("🎨 Смотрел стикеры", "🎨 смотрю стикеры", "none", 60, False),
    "top_peers": ActionSpec("📇 Обновил частые контакты", "📇 частые контакты", "none", 45, False),
    "open_folders": ActionSpec("🗂 Открывал папки", "🗂 открываю папки", "none", 45, False),
    "settings_peek": ActionSpec("⚙️ Заглянул в настройки", "⚙️ смотрю настройки", "none", 45, False),
}


def _handler_table() -> dict:
    """name → корутина с единой сигнатурой (client, target, found, account_id).

    Собирается функцией, а не модульным словарём: держать словарь функций на
    уровне модуля — это изменяемое глобальное состояние (ратчет
    test_no_new_mutable_globals), и таблица всё равно нужна только в момент
    исполнения действия.
    """
    return {
        "read_channel": lambda c, t, f, a: _perform_read_channel(c, t),
        "view_profile": lambda c, t, f, a: _perform_view_profile(c, t),
        "open_chat": lambda c, t, f, a: _perform_open_chat(c, t),
        "mark_read": lambda c, t, f, a: _perform_mark_read(c, t),
        "update_presence": lambda c, t, f, a: _perform_update_presence(c),
        "browse_dialogs": lambda c, t, f, a: _perform_browse_dialogs(c),
        "check_notifications": lambda c, t, f, a: _perform_check_notifications(c),
        "story_view": lambda c, t, f, a: _perform_story_view(c),
        "search": lambda c, t, f, a: _perform_search(c, t, found=f),
        "dm_bot": lambda c, t, f, a: _perform_dm_bot(c),
        "join_channel": lambda c, t, f, a: _perform_join_channel(c, t),
        "send_reaction": lambda c, t, f, a: _perform_send_reaction(c, t),
        "send_comment": lambda c, t, f, a: _perform_send_comment(c, t, a),
        "forward_to_saved": lambda c, t, f, a: _perform_forward_to_saved(c, t),
        "vote_poll": lambda c, t, f, a: _perform_vote_poll(c, t),
        "own_channel_read": lambda c, t, f, a: _perform_own_channel_read(c, t),
        "smart_bot_start": lambda c, t, f, a: _perform_smart_bot_cmd(c, t, "/start"),
        "own_bot_start": lambda c, t, f, a: _perform_smart_bot_cmd(c, t, "/start"),
        "smart_bot_help": lambda c, t, f, a: _perform_smart_bot_cmd(c, t, "/help"),
        "deep_scroll": lambda c, t, f, a: _wa.deep_scroll(c, t, f),
        "view_posts": lambda c, t, f, a: _wa.view_posts(c, t, f),
        "read_comments": lambda c, t, f, a: _wa.read_comments(c, t, f),
        "open_media": lambda c, t, f, a: _wa.open_media(c, t, f),
        "open_link": lambda c, t, f, a: _wa.open_link(c, t, f),
        "search_in_channel": lambda c, t, f, a: _wa.search_in_channel(c, t, f),
        "explore_similar": lambda c, t, f, a: _wa.explore_similar(c, t, f),
        "channel_stories": lambda c, t, f, a: _wa.channel_stories(c, t, f),
        "read_saved": lambda c, t, f, a: _wa.read_saved(c, t, f),
        "check_stickers": lambda c, t, f, a: _wa.check_stickers(c, t, f),
        "top_peers": lambda c, t, f, a: _wa.top_peers(c, t, f),
        "open_folders": lambda c, t, f, a: _wa.open_folders(c, t, f),
        "settings_peek": lambda c, t, f, a: _wa.settings_peek(c, t, f),
    }


def action_label(action: str) -> str:
    """Человеческое имя действия для журнала. Единственный источник — реестр."""
    spec = _ACTION_SPECS.get(action)
    return spec.label if spec else action


def action_progress(action: str) -> str:
    spec = _ACTION_SPECS.get(action)
    return spec.progress if spec else action


def registered_actions() -> tuple[str, ...]:
    return tuple(_ACTION_SPECS)


def _resolve_target(
    action: str,
    fallback: str,
    own_channels: list | None,
    own_bots: list | None,
) -> str:
    """Куда направить действие. Вынесено из обеих веток: там это было двумя
    копиями, и копии разъехались."""
    spec = _ACTION_SPECS.get(action)
    kind = spec.target if spec else "channel"
    if kind == "query":
        return random.choice(_WARMUP_SEARCH_QUERIES)
    if kind == "none":
        return {
            "story_view": "stories",
            "check_notifications": "notifications",
            "dm_bot": "dm_bot",
            "read_saved": "saved",
            "check_stickers": "stickers",
            "top_peers": "top_peers",
            "open_folders": "folders",
            "settings_peek": "settings",
        }.get(action, "self")
    if kind == "own_channel":
        for ch in own_channels or []:
            if ch.get("username"):
                return f"@{ch['username']}"
            if ch.get("channel_id"):
                return str(ch["channel_id"])
        return fallback
    if kind == "own_bot":
        bots = [b for b in (own_bots or []) if b.get("username")]
        if bots:
            return f"@{random.choice(bots)['username']}"
        return random.choice(_WARMUP_BOTS)
    return fallback


async def perform_action(
    action: str,
    client,
    *,
    target: str = "",
    own_channels: list | None = None,
    own_bots: list | None = None,
    account_id: int | None = None,
    found: list | None = None,
) -> tuple[bool, str]:
    """Выполнить одно действие прогрева. Возвращает (успех, фактическая цель).

    Единственная точка исполнения для обеих веток прогрева. Исключения НЕ
    гасятся: фатальные/ограничительные ошибки и FloodWait разбирает вызывающий,
    у него для этого есть контекст плана или сессии.
    """
    spec = _ACTION_SPECS.get(action)
    if spec is None:
        # Молча вернуть успех здесь — тот самый баг, из-за которого прогрев
        # рапортовал о действиях, которых не совершал. Только честный провал.
        log.error("warmup: неизвестное действие %r — пропуск (acc=%s)", action, account_id)
        return False, target
    eff_target = _resolve_target(action, target, own_channels, own_bots)
    if spec.target == "channel" and not eff_target:
        return False, eff_target
    handler = _handler_table().get(action)
    if handler is None:
        log.error("warmup: у действия %r нет исполнителя — пропуск", action)
        return False, eff_target
    if spec.pre_delay:
        await asyncio.sleep(random.uniform(*spec.pre_delay))
    ok = await asyncio.wait_for(
        handler(client, eff_target, found, account_id), timeout=spec.timeout
    )
    if spec.target == "query":
        eff_target = f"search:{eff_target}"
    return bool(ok), eff_target


async def _log_warmup_action(
    pool: asyncpg.Pool,
    account_id: int,
    action_type: str,
    target: str,
    success: bool,
    error: str | None = None,
) -> None:
    try:
        await pool.execute(
            """INSERT INTO account_warmup_log(account_id, action_type, target, success, error)
               VALUES ($1,$2,$3,$4,$5)""",
            account_id,
            action_type,
            target,
            success,
            error,
        )
    except Exception as e:
        log.debug("warmup log write: %s", e)


async def _get_warmup_resources(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Получает каналы и боты пользователя для прогрева собственных ресурсов."""
    try:
        bots = await pool.fetch(
            """SELECT DISTINCT username FROM managed_bots
               WHERE added_by=$1 AND is_active=TRUE AND username IS NOT NULL AND username != ''
               LIMIT 5""",
            owner_id,
        )
        channels = await pool.fetch(
            """SELECT DISTINCT channel_id, username, title FROM managed_channels
               WHERE owner_id=$1 AND username IS NOT NULL AND username != ''
               LIMIT 10""",
            owner_id,
        )
        return {
            "bots": [dict(r) for r in bots],
            "channels": [dict(r) for r in channels],
        }
    except Exception as e:
        log.debug("warmup get_resources owner=%d: %s", owner_id, e)
        return {"bots": [], "channels": []}


def _wanted_by_operation(account_id: int) -> bool:
    """Ждёт ли этот аккаунт рабочая операция (op_worker оставил спрос).

    Прогрев — самая уступчивая работа флота: он держит сессию весь дневной
    прогон, и большая часть этого времени — паузы между действиями. Операция,
    которой нужен этот аккаунт, раньше получала «Все аккаунты заняты другой
    операцией» и через 20 минут падала, хотя флот «только грелся».
    """
    try:
        from services import op_worker as _opw

        return _opw.account_wanted_by_operation(int(account_id))
    except Exception:
        return False


_YIELD_POLL_S = 0.25


async def _pause_or_yield(account_id: int, seconds: float) -> bool:
    """Пауза между действиями прогрева, которую прерывает спрос операции.

    True — аккаунт ждёт операция: прогон надо закончить и отпустить сессию.
    Укорачивается только пауза между действиями прогрева; флуд-паузы
    Telegram сюда не ходят.
    """
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if _wanted_by_operation(account_id):
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        await asyncio.sleep(min(_YIELD_POLL_S, left))


async def _act_or_yield(account_id: int, coro):
    """Выполнить действие прогрева, но оборвать его, если аккаунт ждёт операция.

    Возвращает (результат, False) либо (None, True) — уступили. Действие идёт
    секунды (имитация чтения, набора), и владелец требует, чтобы прогрев
    отдавал аккаунт операции МОМЕНТАЛЬНО, а не по окончании шага. Отмена
    запроса прогрева безопасна: сессия закрывается в finally прогона ДО
    снятия захвата, то есть второго подключения к тому же auth-key нет.
    """
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=_YIELD_POLL_S)
            if done:
                return task.result(), False
            if _wanted_by_operation(account_id):
                task.cancel()
                try:
                    await task
                except BaseException:  # noqa: BLE001 — отменённое действие гасим целиком
                    pass
                return None, True
    except asyncio.CancelledError:
        task.cancel()
        raise


async def _note_skip(pool: asyncpg.Pool, plan_id: int, reason: str) -> None:
    """Запомнить, ПОЧЕМУ день прогрева пропущен.

    Раньше все шесть путей пропуска писали только в серверный лог, а план
    оставался «🟢 Активен · День 3/21». Снаружи мёртвый аккаунт был неотличим
    от здорового, и человек узнавал правду через недели простоя.
    """
    try:
        await pool.execute(
            """UPDATE account_warmup_plans
                  SET last_skip_reason=$2, last_skip_at=NOW()
                WHERE id=$1""",
            plan_id, reason)
    except Exception:
        log.debug("warmup: не удалось записать причину пропуска plan=%s", plan_id)


async def risk_hold(pool: asyncpg.Pool, account_id: int) -> str | None:
    """Почему греть этот аккаунт прямо сейчас нельзя: пауза в базе или карантин пульса.

    ЧТО ЛОМАЛОСЬ. Прогрев был единственным потребителем живых аккаунтов, который
    не спрашивал ни про одну из двух ОБЩИХ пауз флота. Массовая операция ловила
    PEER_FLOOD: flood_engine.apply_cooldown ставил `tg_accounts.cooldown_until`,
    а в restriction_events ложилась запись, и риск-пульс уводил аккаунт в
    карантин. С этой секунды аккаунт не брала НИ ОДНА операция — а цикл прогрева
    в ближайший час поднимал ту же самую сессию и шёл вступать в каналы, ставить
    реакции и писать комментарии: ровно то поведение, за которое Telegram только
    что ограничил аккаунт. Собственное правило прогрева «не добивать флагнутый
    аккаунт» соблюдалось только для ограничений, которые он поймал сам, внутри
    своей же сессии; про чужие он не знал.

    Пропуск здесь дёшев и ничего не теряет: last_action_at на пропуске не
    двигается, поэтому цикл вернётся к плану уже через час — как только пауза
    истечёт или владелец снимет риск кнопкой «Сбросить кулдаун» (её отметку
    risk_cleared_at пульс уважает).

    Пауза читается из БАЗЫ, а не из памяти flood_engine: пауза, поставленная
    соседней репликой, обязана остановить и нас, а процесс-локального состояния
    у неё нет.

    Fail-open, как и сам пульс: ошибка чтения → None (прогрев не блокируем).
    """
    if not pool or not account_id:
        return None
    try:
        acc = int(account_id)
    except (TypeError, ValueError):
        return None
    try:
        row = await pool.fetchrow(
            "SELECT cooldown_until FROM tg_accounts WHERE id=$1", acc)
    except Exception:
        log_exc_swallow(log, "warmup: чтение паузы аккаунта не удалось")
        row = None
    if row is not None:
        _cd = row["cooldown_until"]
        if _cd is not None:
            try:
                if _cd.tzinfo is None:
                    _cd = _cd.replace(tzinfo=datetime.timezone.utc)
                if _cd > datetime.datetime.now(datetime.timezone.utc):
                    return "cooldown"
            except (AttributeError, TypeError, ValueError):
                pass
    try:
        if await infra_memory.is_account_quarantined(pool, acc):
            return "quarantine"
    except Exception:
        log_exc_swallow(log, "warmup: риск-пульс недоступен")
    return None


async def _pause_plan(pool: asyncpg.Pool, plan_id: int, reason: str,
                      detail: str | None = None) -> None:
    """Остановить план С УКАЗАНИЕМ причины.

    Пауза движка (бан, спам-блок, длинный FloodWait) и пауза человека — разные
    вещи: первую нельзя молча предлагать «возобновить», иначе пользователь
    своими руками добивает флагнутый аккаунт. Причина решает это на уровне
    данных, а не подсказок в интерфейсе.
    """
    try:
        await pool.execute(
            """UPDATE account_warmup_plans
                  SET status='paused', pause_reason=$2, pause_detail=$3,
                      paused_at=NOW(), pause_notified_at=NULL
                WHERE id=$1""",
            plan_id, reason, (str(detail)[:300] if detail else None))
    except Exception as e:
        log.warning("warmup: пауза плана %s (%s) не записана: %s", plan_id, reason, e)


async def _warmup_gate(pool: asyncpg.Pool, owner_id: int) -> str | None:
    """Причина не греть аккаунты владельца сейчас, или None.

    Тот же гейт, что у submit('account_warmup'), но перед КАЖДЫМ днём прогрева:
    план исполняет фоновый цикл, а не операция, поэтому без этой проверки
    прогрев продолжался после окончания подписки. План не трогаем — только
    пропускаем день: продлил подписку, и прогрев идёт дальше сам.
    """
    from services import operation_bus

    try:
        await operation_bus.enforce_gates(pool, owner_id, "account_warmup")
    except operation_bus.PlanRequiredError:
        return "no_subscription"
    except operation_bus.ImmunityBlockedError:
        return "ban_weather"
    return None


async def run_daily_warmup(
    pool: asyncpg.Pool,
    plan: dict,
    update_callback: Optional[Callable[[int, int, str], None]] = None,
) -> dict:
    """
    Выполняет дневные действия для одного плана разогрева.

    Аргументы:
        pool: пул подключений к БД
        plan: словарь с данными плана
        update_callback: опциональный коллбэк вида (step, total, description) ->
            None, вызывается после каждого действия для отслеживания прогресса.

    Возвращает {'actions_done', 'actions_ok', 'actions_fail', 'completed',
                'warmup_level'}.
    """
    account_id = plan["account_id"]
    owner_id = plan["owner_id"]
    current_day = plan["current_day"]
    daily_actions = plan["daily_actions"]
    plan_id = plan["id"]

    # Защита от параллельного запуска одного и того же плана
    plan_lock = await _get_plan_lock(plan_id)
    if plan_lock.locked():
        log.info("warmup: plan %d already running, skipping concurrent launch", plan_id)
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
            "warmup_level": "light",
        }
    async with plan_lock:
        return await _run_daily_warmup_impl(
            pool,
            plan,
            account_id,
            owner_id,
            current_day,
            daily_actions,
            plan_id,
            update_callback,
        )


async def _run_daily_warmup_impl(
    pool: asyncpg.Pool,
    plan: dict,
    account_id: int,
    owner_id: int,
    current_day: int,
    daily_actions: int,
    plan_id: int,
    update_callback: Optional[Callable[[int, int, str], None]] = None,
) -> dict:
    """Внутренняя реализация run_daily_warmup — вызывается только через guard."""
    from services import account_manager

    _gate = await _warmup_gate(pool, owner_id)
    if _gate:
        log.info("warmup: plan %d пропущен — %s (owner=%s)", plan_id, _gate, owner_id)
        await _note_skip(pool, plan_id, _gate)
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
            "warmup_level": "light",
        }

    # Получаем сессию аккаунта
    acc_row = await db.get_account_for_telethon(pool, account_id)
    if not acc_row:
        log.warning("warmup: account %d not found or inactive", account_id)
        await _note_skip(pool, plan_id, "not_found")
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
            "warmup_level": "light",
        }

    if not acc_row["session_str"]:
        log.warning("warmup: account %d has no session_str, skipping", account_id)
        await _note_skip(pool, plan_id, "no_session")
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
            "warmup_level": "light",
        }

    _skip_result = {
        "actions_done": 0,
        "actions_ok": 0,
        "actions_fail": 0,
        "completed": False,
        "warmup_level": "light",
    }

    # Не запускать прогрев на аккаунте, занятом активной операцией (op_worker).
    # Параллельное использование одной сессии двумя клиентами — прямой путь к бану.
    try:
        from services import op_worker as _opw

        if _opw.is_account_in_use(account_id):
            log.info(
                "warmup: acc=%d занят активной операцией — пропуск цикла", account_id
            )
            await _note_skip(pool, plan_id, "busy")
            return _skip_result
    except Exception:
        log_exc_swallow(log, "warmup: is_account_in_use check failed")

    # Health/freshness gate: не разгоняем забаненные/неактивные аккаунты,
    # а очень свежие (< 24ч) держим на минимальной интенсивности (день 0).
    acc_health = await pool.fetchrow(
        "SELECT is_active, acc_status, trust_score, added_at FROM tg_accounts WHERE id=$1",
        account_id,
    )
    if acc_health:
        if acc_health["is_active"] is False:
            log.info("warmup: acc=%d неактивен — пропуск", account_id)
            await _note_skip(pool, plan_id, "inactive")
            return _skip_result
        # Набор — из общего словаря. session_expired здесь не случайность:
        # сессия мертва (напр. AuthKeyUnregistered при синке контактов),
        # разогрев бессмыслен, коннект всё равно упадёт. Иммунный сигнал →
        # метаболизм (Волна I): не жжём циклы на дохлую сессию. Из своего
        # списка выпадали `deleted` и `frozen`.
        if _acc_status.is_dead(acc_health["acc_status"]):
            log.info(
                "warmup: acc=%d статус=%s — пропуск разогрева",
                account_id,
                acc_health["acc_status"],
            )
            await _note_skip(pool, plan_id, str(acc_health["acc_status"]))
            return _skip_result

    # Общие паузы флота: пауза в базе (FloodWait/PeerFlood/тяжёлая операция) и
    # карантин риск-пульса. Подробности — в docstring risk_hold; коротко: пока
    # аккаунт под любой из них, его не берёт ни одна операция, и прогрев —
    # такой же живой трафик через ту же сессию — тоже обязан подождать.
    _hold = await risk_hold(pool, account_id)
    if _hold:
        log.info("warmup: acc=%d под паузой (%s) — пропуск цикла", account_id, _hold)
        await _note_skip(pool, plan_id, _hold)
        return _skip_result

    if acc_health:
        # Очень свежий аккаунт: форсируем поведение дня 0 (минимум действий, read-only)
        added_at = acc_health["added_at"]
        if added_at is not None:
            try:
                from datetime import datetime, timezone

                age_h = (
                    datetime.now(timezone.utc) - added_at.replace(tzinfo=timezone.utc)
                ).total_seconds() / 3600.0
                if age_h < 24 and current_day > 0:
                    log.info(
                        "warmup: acc=%d возраст %.1fч < 24ч — день 0 интенсивность",
                        account_id,
                        age_h,
                    )
                    current_day = 0
            except (TypeError, ValueError, AttributeError):
                pass

    # Only yield before the exclusive claim: never interrupt an open session
    # or mark a deferred run successful. The normal next daily tick can retry.
    from services import foreground_session_priority

    priority_hold = await foreground_session_priority.daily_yield_reason(
        pool, owner_id, account_id)
    if not priority_hold and _wanted_by_operation(account_id):
        priority_hold = foreground_session_priority.FOREGROUND
    if priority_hold:
        await _note_skip(pool, plan_id, priority_hold)
        return _skip_result

    # Claim the account so op_worker/parallel warmup won't touch the same session.
    # Атомарный захват (check-and-set под одним локом) вместо проверки-затем-пометки:
    # закрывает TOCTOU-окно, где op_worker захватывал аккаунт между is_account_in_use
    # (выше) и mark. Если аккаунт уже занят операцией — прогрев пропускаем, иначе
    # одна сессия коннектится прогревом И операцией → AUTH_KEY_DUPLICATED.
    try:
        from services import op_worker as _opw

        _leased = await _opw.try_claim_daily_background(owner_id, account_id)
    except Exception:
        log_exc_swallow(log, "warmup: daily background lease not confirmed")
        await _note_skip(pool, plan_id, "Не удалось подтвердить эксклюзивный доступ к сессии")
        return _skip_result
    if not _leased:
        log.info("warmup: acc=%d — эксклюзивный доступ не подтверждён", account_id)
        await _note_skip(pool, plan_id, "Не удалось подтвердить эксклюзивный доступ к сессии")
        return _skip_result

    # Счётчики — ДО try: пост-try код (warmup_level/обновление плана) читает их,
    # а исключение в окне подготовки могло случиться раньше их инициализации
    # внутри try → UnboundLocalError вместо честного обновления плана.
    actions_ok = 0
    actions_fail = 0
    # По той же причине ДО try: остановку владельцем читает хвост после
    # finally, и падение в окне подготовки дало бы здесь UnboundLocalError.
    _owner_stop = False
    # Тоже ДО try: список найденных каналов читается в finally, а исключение в
    # окне подготовки (niche/health/_make_client) случается раньше, чем до него
    # дошло бы исполнение внутри try.
    _found: list[str] = []
    # ВЕСЬ пост-захватный путь под общим try/finally (release в finally ниже):
    # раньше окно от захвата до client.connect() (niche/health/_make_client) НЕ
    # освобождало аккаунт при исключении — он «зомби» в памяти до рестарта, и
    # ни renew_leases, ни reconcile его не чистят (память считает занятым).
    try:
        # Профиль аккаунта из таблицы niche_profiles (если есть)
        niche_row = await pool.fetchrow(
            "SELECT niche, profile_type FROM account_niche_profiles WHERE account_id=$1",
            account_id,
        )
        acc_profile = (niche_row["profile_type"] if niche_row else None) or "mixed"

        device = dict(acc_row) if acc_row["device_model"] else None
        client = account_manager._make_client(acc_row["session_str"], device)

        actions_ok = 0
        actions_fail = 0
        consecutive_fails = 0
        fail_streak = 0  # подряд провалов (сброс только на успехе) — потолок безопасности
        available_actions = _get_actions_for_day(current_day)
        # Прогрессивный гейт: в этом пути (одиночные планы) его не было вовсе —
        # свежий аккаунт мог с первого дня писать комментарии и ставить реакции.
        _p_age_days = None
        _p_trust = None
        if acc_health is not None:
            try:
                from datetime import datetime as _dtm2, timezone as _tzz2

                _p_trust = acc_health["trust_score"]
                if acc_health["added_at"] is not None:
                    _p_age_days = (
                        _dtm2.now(_tzz2.utc) - acc_health["added_at"].replace(tzinfo=_tzz2.utc)
                    ).total_seconds() / 86400.0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
        available_actions = _progressive_actions(
            available_actions,
            trust_score=_p_trust,
            age_days=_p_age_days,
            warmup_day=current_day,
        )
        resources = await _get_warmup_resources(pool, owner_id)
        own_bots = resources["bots"]
        own_channels = resources["channels"]
        # Круг каналов аккаунта: ниша/общий пул (стабильный пер-аккаунтный
        # набор — одинаковый граф вступлений у всего флота есть сигнатура
        # ботнета) плюс то, что аккаунт нашёл сам в «похожих каналах» и в
        # поиске. Круг расширяется по мере прогрева.
        channels = await warmup_channel_pool(pool, account_id, current_day)
        if not channels:
            channels = list(_WARMUP_PUBLIC_CHANNELS)
        # Рампа объёма действий: свежий аккаунт (день 0-1) делает мало действий,
        # объём растёт с возрастом. Это ключевая защита от бана.
        day_actions_n = _actions_for_day_count(current_day, daily_actions)
        # Темп — по локальному времени гео аккаунта + личный хронотип (не по Киеву).
        _tod_mult = _time_of_day_multiplier(plan.get("geo_country"), account_id=account_id)
        if _tod_mult != 1.0:
            day_actions_n = max(1, int(day_actions_n * _tod_mult))

        # Дневной бюджет выше — это бюджет РИСКА: он ограничивает пишущие
        # действия. Читающие ничего не пишут, поэтому идут сверх него: иначе
        # «шире репертуар» означало бы те же 5–12 действий в день, только из
        # более длинного списка, и флот не смотрел бы ни одним каналом и постом
        # больше.
        _read_only = _reading_only(available_actions)
        read_bonus = _reading_bonus(current_day, daily_actions) if _read_only else 0
        if _tod_mult != 1.0 and read_bonus:
            read_bonus = max(1, int(read_bonus * _tod_mult))
        total_steps = day_actions_n + read_bonus

        await asyncio.wait_for(client.connect(), timeout=15)

        # ОСТАНОВКА ВЛАДЕЛЬЦА СПРАШИВАЕТСЯ У БАЗЫ. Пауза плана (Mini App) и
        # отмена (бот) меняли только строку, а цикл шагов её не читал: прогон
        # догонял все действия дня — десятки обращений живым аккаунтом, тогда
        # как владелец жмёт паузу именно потому, что аккаунт под риском. Шаги
        # идут секундами-минутами друг от друга, поэтому один запрос на шаг
        # (с окном 5с) ничего не стоит. Блип БД остановкой НЕ считаем: рвать
        # прогон из-за сетевого сбоя дороже, чем заметить паузу на следующем
        # шаге.
        _plan_checked_at = 0.0
        _plan_stopped = False

        async def _plan_stopped_by_owner() -> bool:
            nonlocal _plan_checked_at, _plan_stopped
            _now = time.monotonic()
            if _plan_stopped or _now - _plan_checked_at < 5.0:
                return _plan_stopped
            _plan_checked_at = _now
            try:
                _st = await pool.fetchval(
                    "SELECT status FROM account_warmup_plans WHERE id=$1", plan_id)
            except Exception as _e:
                log.warning(
                    "warmup: статус плана %s не прочитан (%s) — идём дальше по "
                    "прошлому ответу", plan_id, _e)
                return _plan_stopped
            _plan_stopped = _st is None or str(_st) in (
                "paused", "cancelled", "stopped")
            return _plan_stopped

        for i in range(total_steps):
            if await _plan_stopped_by_owner():
                _owner_stop = True
                log.info(
                    "warmup: план %s остановлен владельцем — прекращаем на шаге "
                    "%d из %d, сделано %d действий",
                    plan_id, i + 1, total_steps, actions_ok)
                break
            # Профильно-взвешенный выбор действия. Шаги сверх дневного бюджета
            # выбираются ТОЛЬКО из читающих.
            action = _profile_weighted_action(
                acc_profile, available_actions if i < day_actions_n else _read_only
            )
            target = channels[i % len(channels)]
            success = False
            error = None
            t0_action = time.monotonic()

            try:
                _act, _gave_way = await _act_or_yield(account_id, perform_action(
                    action,
                    client,
                    target=target,
                    own_channels=own_channels,
                    own_bots=own_bots,
                    account_id=account_id,
                    found=_found,
                ))
                if _gave_way:
                    log.info(
                        "warmup: acc=%d нужен операции — прогрев оборвал шаг %d из %d "
                        "и уступает сессию", account_id, i + 1, total_steps)
                    break
                success, target = _act
            except asyncio.TimeoutError:
                error = "timeout"
                success = False
                log.warning(
                    "warmup: action %s timed out for acc=%d target=%s",
                    action,
                    account_id,
                    target,
                )
            except Exception as e:
                etype = type(e).__name__
                error = str(e)[:100]
                success = False

                # ── Ban / dead-session: НЕМЕДЛЕННО остановить и деактивировать ──
                # Продолжать слать запросы с отозванной сессии = эскалация к
                # жёсткому бану и риск для прокси/IP всей когорты.
                if _is_fatal_error(etype, error):
                    log.warning(
                        "warmup: FATAL %s acc=%d — деактивация и остановка сессии",
                        etype,
                        account_id,
                    )
                    for _retry in range(3):
                        try:
                            await pool.execute(
                                "UPDATE tg_accounts SET is_active=FALSE, acc_status='banned' WHERE id=$1",
                                account_id,
                            )
                            break
                        except Exception as e:
                            if _retry == 2:
                                log.warning("warmup: CRITICAL failed to deactivate banned acc=%d after 3 retries: %s", account_id, e)
                            else:
                                await asyncio.sleep(1)
                    # CRM-воронка: мёртвый аккаунт → авто-стадия «Заморожен».
                    try:
                        await db.apply_account_stage_event(pool, account_id, "banned")
                    except Exception:
                        log_exc_swallow(log, "warmup: stage(banned) failed")
                    await _pause_plan(pool, plan_id, "banned", error or etype)
                    await _log_warmup_action(
                        pool, account_id, action, target, False, error
                    )
                    break

                # ── PEER_FLOOD / spam-restriction: аккаунт жив, но ограничен →
                # СТОП разогрева, пауза плана. Не добивать флагнутый аккаунт. ──
                if _is_restriction_error(etype, error):
                    log.warning(
                        "warmup: RESTRICTION %s acc=%d — пауза плана, стоп сессии",
                        etype,
                        account_id,
                    )
                    await _pause_plan(pool, plan_id, "restricted", error or etype)
                    await _log_warmup_action(
                        pool, account_id, action, target, False, error
                    )
                    break

                # ── FloodWait: спим РОВНО столько, сколько просит Telegram (+jitter).
                # Очень длинный flood (>30 мин) → пауза плана, не блокируем задачу. ──
                if etype == "FloodWaitError":
                    fw_secs = int(getattr(e, "seconds", 60) or 60)
                    await _note_flood(pool, account_id, e)
                    if fw_secs > _MAX_FLOOD_WAIT_INLINE:
                        log.warning(
                            "warmup: длинный FloodWait %ds acc=%d — пауза плана, стоп",
                            fw_secs,
                            account_id,
                        )
                        await _pause_plan(
                            pool, plan_id, "flood",
                            f"Telegram просит подождать {fw_secs} с")
                        await _log_warmup_action(
                            pool, account_id, action, target, False, error
                        )
                        break
                    log.warning(
                        "warmup: FloodWait %ds on action %s acc=%d — sleeping exact",
                        fw_secs,
                        action,
                        account_id,
                    )
                    # Флуд-паузу прогрева тоже прерывает спрос операции:
                    # прогону она нужна, чтобы продолжить греть, а операция
                    # уважает флуд аккаунта своими гейтами.
                    if await _pause_or_yield(account_id, fw_secs + random.uniform(5, 15)):
                        await _log_warmup_action(
                            pool, account_id, action, target, success, error)
                        break

            await _log_warmup_action(pool, account_id, action, target, success, error)
            _action_dur = time.monotonic() - t0_action
            if success:
                infra_memory.record_account_op(
                    account_id, "warmup", True, duration_s=_action_dur
                )
                # Update in-memory health score on each successful warmup action
                try:
                    from services import account_health as _ah
                    _ah.update_after_success(account_id, action)
                except Exception:
                    log_exc_swallow(log, "warmup: update health after success failed")
            else:
                infra_memory.record_account_op(
                    account_id,
                    "warmup",
                    False,
                    str(error)[:100] if error else "",
                    duration_s=_action_dur,
                )
                # Update in-memory health score on each failed warmup action
                try:
                    from services import account_health as _ah
                    _is_flood = error is not None and "flood" in str(error).lower()
                    _ah.update_after_failure(account_id, action, is_flood=_is_flood)
                except Exception:
                    log_exc_swallow(log, "warmup: update health after failure failed")

            if success:
                actions_ok += 1
                consecutive_fails = 0
                fail_streak = 0
            else:
                actions_fail += 1
                consecutive_fails += 1
                fail_streak += 1

            # Потолок безопасности: длинная серия провалов (даже не-классифицированных)
            # — сигнал, что аккаунт нездоров. Не добиваем его до конца дневного бюджета.
            if _fail_streak_abort(fail_streak):
                log.warning(
                    "warmup: acc=%d — %d провалов подряд, прерываю дневной прогон",
                    account_id, fail_streak,
                )
                break

            # Прогресс-коллбэк после каждого действия
            if update_callback is not None:
                step_desc = action_progress(action)
                status_icon = "✅" if success else "❌"
                try:
                    update_callback(i + 1, total_steps, f"{status_icon} {step_desc}")
                except Exception as cb_exc:
                    log.debug("warmup update_callback error: %s", cb_exc)

            # Адаптивная пауза: учитываем серию ошибок
            if i < total_steps - 1:
                if consecutive_fails >= 3:
                    base_pause = random.uniform(120, 300)
                    log.info(
                        "warmup: adaptive pause %.0fs (acc=%d, %d cons.fails)",
                        base_pause,
                        account_id,
                        consecutive_fails,
                    )
                    consecutive_fails = 0
                elif consecutive_fails >= 2:
                    base_pause = random.uniform(60, 120)
                elif (i + 1) % 5 == 0 and random.random() < 0.15:
                    base_pause = random.uniform(300, 1800)
                elif (i + 1) % 5 == 0:
                    base_pause = random.uniform(120, 300)
                else:
                    # Minimum 30s between actions to avoid Telegram automation detection
                    base_pause = random.uniform(30, 90)
                if await _pause_or_yield(account_id, base_pause):
                    log.info(
                        "warmup: acc=%d нужен операции — прогрев уступает сессию "
                        "на шаге %d из %d", account_id, i + 1, total_steps)
                    break

    except Exception as e:
        etype = type(e).__name__
        if etype in ("AuthKeyUnregisteredError", "SessionRevokedError"):
            log.warning(
                "warmup: fatal auth error acc=%d (%s) — deactivating", account_id, etype
            )
            try:
                await pool.execute(
                    "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1",
                    account_id,
                )
            except Exception as db_exc:
                log.error("warmup: failed to deactivate acc=%d: %s", account_id, db_exc)
        else:
            log.warning("warmup session error acc=%d: %s", account_id, e)
    finally:
        try:
            await _safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "сбой disconnect при разогреве аккаунта")
        # Найденные за прогон каналы — в личный список интересов. Пишем в
        # finally: прогон мог оборваться на FloodWait, но найденное до этого
        # момента уже настоящее и терять его незачем.
        if _found:
            await remember_interests(pool, account_id, _found)
        # Освобождаем claim аккаунта, чтобы op_worker мог снова его использовать
        try:
            from services import op_worker as _opw

            await _opw.release_accounts([account_id])
        except Exception:
            log_exc_swallow(log, "warmup: release_accounts failed")

    # Вычисляем уровень прогрева по числу успешных действий
    warmup_level = _compute_warmup_level(actions_ok)

    # Обновляем план — только если было хотя бы частичное выполнение
    # Если все действия провалились, повторяем тот же день на следующем цикле
    if actions_ok > 0:
        new_day = current_day + 1
    else:
        log.warning(
            "warmup: all %d actions failed for acc=%d, retrying same day %d",
            daily_actions,
            account_id,
            current_day,
        )
        new_day = current_day

    completed = new_day >= plan["target_days"]
    new_status = "completed" if completed else "active"

    # Причину пропуска ведём вместе с днём: успешный день её снимает, полностью
    # проваленный — записывает. Иначе экран показывал бы старую жалобу на плане,
    # который давно ожил, либо молчал бы о плане, который каждый день пустой.
    await pool.execute(
        # $4::text ОБЯЗАТЕЛЕН: без явного типа Postgres не может вывести тип $4
        # (он используется только в присваивании и в `IS NULL`) и падает на PREPARE
        # c AmbiguousParameterError — КАЖДЫЙ раз, при любом значении. Из-за этого
        # план прогрева НИКОГДА не обновлялся: current_day и last_action_at стояли,
        # исключение глушил gather(return_exceptions=True) в цикле — снаружи это
        # «день 0/14, хотя действия успешные». Каст чинит обновление плана.
        # ПАУЗУ НЕ ЗАТИРАЕМ. `status=$2` писался безусловно, а $2 здесь —
        # 'active' или 'completed'. То есть план, поставленный на паузу ПО ХОДУ
        # этого же прогона (`_pause_plan` на бане аккаунта или на spam-
        # ограничении — «не добивать флагнутый аккаунт»), в конце прогона
        # возвращался в 'active', и следующий круг снова грел забаненный
        # аккаунт. Пауза и отмена владельца (Mini App, бот) отменялись так же.
        # День и время пишем по-прежнему: прогресс — не статус.
        """UPDATE account_warmup_plans
           SET current_day=$1,
               status=CASE WHEN status IN ('paused','cancelled','stopped')
                           THEN status ELSE $2 END,
               last_action_at=NOW(),
               last_skip_reason=$4::text,
               last_skip_at=CASE WHEN $4::text IS NULL THEN NULL ELSE NOW() END,
               completed_at=CASE WHEN $2='completed'
                                  AND status NOT IN ('paused','cancelled','stopped')
                                 THEN NOW() ELSE NULL END
           WHERE id=$3""",
        new_day,
        new_status,
        plan_id,
        # Остановленный прогон — не «все действия провалились»: жалобу на
        # плане владелец прочитал бы как поломку, а он сам его и остановил.
        None if (actions_ok > 0 or _owner_stop) else "all_failed",
    )

    if actions_ok > 0:
        # Сохраняем дату последнего прогрева и уровень в аккаунте
        await pool.execute(
            """UPDATE tg_accounts
               SET last_warmup_at = NOW(),
                   warmup_level = $2
               WHERE id = $1""",
            account_id,
            warmup_level,
        )

    if completed and actions_ok > 0:
        # После успешного завершения разогрева:
        # 1. Повышаем trust_score
        # 2. Выпускаем аккаунт из состояния warming → active (graduation)
        await pool.execute(
            """UPDATE tg_accounts
               SET trust_score = LEAST(COALESCE(trust_score, 0.5) + 0.3, 1.0),
                   acc_status = CASE
                       WHEN COALESCE(acc_status, 'active') = 'warming' THEN 'active'
                       ELSE COALESCE(acc_status, 'active')
                   END
               WHERE id = $1""",
            account_id,
        )
        # CRM-воронка: прогрев завершён → авто-стадия «Готов» (не перетирая ручные).
        try:
            await db.apply_account_stage_event(pool, account_id, "warmup_done")
        except Exception:
            log_exc_swallow(log, "warmup: apply_account_stage_event(warmup_done) failed")
        # Update in-memory health cache: warmup_state → READY (graduated)
        try:
            from services import account_health as _ah
            health = _ah.get_health(account_id)
            health.warmup_state = _ah.WarmupState.READY
            # Give a final health boost for completing the full warmup plan
            health.health_score = min(100.0, health.health_score + 5.0)
        except Exception:
            log_exc_swallow(log, "warmup: set warmup_state=READY failed")
        log.info(
            "warmup: acc=%d GRADUATED — plan %d completed, acc_status=active, warmup_state=READY",
            account_id,
            plan_id,
        )

    readiness_score = None
    readiness_level = warmup_level
    try:
        from services.account_readiness import refresh_account_readiness

        readiness = await refresh_account_readiness(pool, account_id, owner_id)
        if readiness is not None:
            readiness_score = readiness.score
            readiness_level = readiness.level
    except Exception:
        log_exc_swallow(
            log,
            "warmup readiness refresh failed",
            account_id=account_id,
            owner_id=owner_id,
        )

    # Записываем итог дня в operation_audit → виден в "TG-операции" логе
    try:
        from services.op_worker import write_op_audit as _write_op_audit

        total = actions_ok + actions_fail
        if actions_ok == 0:
            _wu_result, _wu_err = "error", f"all {total} actions failed"
        elif actions_fail > 0:
            _wu_result, _wu_err = "partial", f"{actions_fail}/{total} failed"
        else:
            _wu_result, _wu_err = "success", None
        await _write_op_audit(
            pool,
            owner_id=owner_id,
            action="warmup",
            result=_wu_result,
            target=f"day {current_day}",
            account_id=account_id,
            error_msg=_wu_err,
        )
    except Exception:
        log_exc_swallow(log, "warmup: write op audit failed")

    return {
        "actions_done": actions_ok + actions_fail,
        "actions_ok": actions_ok,
        "actions_fail": actions_fail,
        "completed": completed,
        "warmup_level": warmup_level,
        "readiness_score": readiness_score,
        "readiness_level": readiness_level,
    }


async def run_warmup_session(pool: asyncpg.Pool, session: dict) -> dict:
    """
    Выполняет один день прогрева для сессии (N аккаунтов → M целей).

    Возвращает {'actions_done', 'actions_ok', 'actions_fail', 'completed'}.
    """
    session_id = session["id"]

    # Защита от параллельного запуска одной и той же сессии
    session_lock = await _get_session_lock(session_id)
    if session_lock.locked():
        log.info(
            "warmup_session: session %d already running, skipping concurrent launch",
            session_id,
        )
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
        }
    async with session_lock:
        return await _run_warmup_session_impl(pool, session, session_id)


async def _run_warmup_session_impl(
    pool: asyncpg.Pool, session: dict, session_id: int
) -> dict:
    """Внутренняя реализация run_warmup_session — вызывается только через guard."""
    from services import account_manager

    owner_id = session["owner_id"]
    _gate = await _warmup_gate(pool, owner_id)
    if _gate:
        log.info("warmup_session %d пропущена — %s (owner=%s)", session_id, _gate, owner_id)
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
        }
    account_ids: list = session.get("account_ids") or []
    target_refs: list = session.get("target_refs") or []
    plan_type: str = session.get("plan_type", "standard")  # noqa: F841 — kept for log context
    current_day: int = session.get("current_day", 0)
    daily_actions: int = session.get("daily_actions", 10)
    target_days: int = session.get("target_days", 14)

    if not account_ids:
        log.warning("warmup_session %d: no account_ids", session_id)
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
        }

    # Своя инфраструктура владельца нужна в любом случае: действиям вида
    # «читаю свой канал» / «/start своему боту» она задаёт цель. Раньше её
    # читали только когда не было явных целей, и в сессиях с явным списком
    # каналов эти действия уходили в чужой канал.
    _resources = await _get_warmup_resources(pool, owner_id)
    _own_channels = _resources["channels"]
    _own_bots = _resources["bots"]

    # Если нет явных целей — загружаем из собственной инфраструктуры
    targets: list[str] = list(target_refs) if target_refs else []
    if not targets:
        targets = [f"@{c['username']}" for c in _own_channels if c.get("username")]
        targets += [f"@{b['username']}" for b in _own_bots if b.get("username")]
    if not targets:
        targets = list(_WARMUP_PUBLIC_CHANNELS)

    # Рампа: на ранних днях каждый аккаунт делает меньше действий
    _target_per_acc = max(1, daily_actions // len(account_ids))
    # База без времени суток: множитель применяется ПО-АККАУНТНО ниже, по
    # локальному времени гео каждого аккаунта (сессия может держать аккаунты
    # из разных стран — один общий «киевский» множитель здесь был неверен).
    actions_per_acc_base = _actions_for_day_count(current_day, _target_per_acc)
    total_ok = 0
    total_fail = 0

    # ОСТАНОВКА ВЛАДЕЛЬЦА СПРАШИВАЕТСЯ У БАЗЫ — тот же разрыв, что в дневном
    # прогреве плана. Пауза сессии («Прогрев» в боте) меняла только строку, а
    # прогон шёл по ВСЕМ аккаунтам сессии и по всем шагам каждого: десятки
    # обращений живыми аккаунтами после того, как владелец нажал паузу. Окно
    # 5 секунд: шаги идут секундами-минутами друг от друга. Блип БД
    # остановкой не считаем — рвать прогон из-за сетевого сбоя дороже, чем
    # заметить паузу на следующем шаге.
    _sess_checked_at = 0.0
    _sess_stopped = False

    async def _session_stopped_by_owner() -> bool:
        nonlocal _sess_checked_at, _sess_stopped
        _now = time.monotonic()
        if _sess_stopped or _now - _sess_checked_at < 5.0:
            return _sess_stopped
        _sess_checked_at = _now
        try:
            _st = await pool.fetchval(
                "SELECT status FROM warmup_sessions WHERE id=$1", session_id)
        except Exception as _e:
            log.warning(
                "warmup_session %s: статус не прочитан (%s) — идём дальше по "
                "прошлому ответу", session_id, _e)
            return _sess_stopped
        _sess_stopped = _st is None or str(_st) in (
            "paused", "cancelled", "stopped")
        return _sess_stopped

    for acc_id in account_ids:
        if await _session_stopped_by_owner():
            log.info(
                "warmup_session %s остановлена владельцем — остальные аккаунты "
                "не трогаем, сделано %d действий", session_id, total_ok)
            break
        # Пропускаем аккаунт если он сейчас занят op_worker-операцией,
        # затем СРАЗУ клеймим его, чтобы op_worker не начал операцию во время разогрева.
        _claimed = False
        try:
            from services import op_worker as _opw

            # Атомарный захват (check-and-set) — устраняет TOCTOU между проверкой
            # занятости и пометкой: op_worker больше не может вклиниться и открыть
            # операцию на той же сессии во время прогрева (AUTH_KEY_DUPLICATED).
            if _wanted_by_operation(acc_id):
                log.info(
                    "warmup_session: acc=%d ждёт операция — прогрев уступает", acc_id)
                continue
            _claimed = await _opw.try_claim_account(acc_id)
            if not _claimed:
                log.info(
                    "warmup_session: acc=%d in use by op_worker, skipping this cycle",
                    acc_id,
                )
                continue
        except Exception as e:
            log.warning(
                "warmup_session: claim check failed acc=%d: %s", acc_id, e
            )
            # Proceed with warmup if check fails - better than skipping

        # Health/ban gate: не разгоняем забаненные/неактивные аккаунты.
        # geo_country берём этим же запросом (без лишнего round-trip) — нужен
        # для локального времени/ночи аккаунта.
        _acc_h = await pool.fetchrow(
            """SELECT a.is_active, a.acc_status, a.added_at, a.trust_score,
                      up.geo_country
               FROM tg_accounts a
               LEFT JOIN user_proxies up ON up.id = a.proxy_id
               WHERE a.id=$1""",
            acc_id,
        )
        # Тот же словарь, что и в дневном цикле выше. Свой список из трёх
        # значений расходился даже с ним: дневной прогрев отозванную сессию
        # пропускал, а сессионный — брал и жёг коннекты вслепую.
        if _acc_h and (
            _acc_h["is_active"] is False
            or _acc_status.is_dead(_acc_h["acc_status"])
        ):
            log.info("warmup_session: acc=%d неактивен/забанен — пропуск", acc_id)
            if _claimed:
                try:
                    from services import op_worker as _opw

                    await _opw.release_accounts([acc_id])
                except Exception:
                    log_exc_swallow(log, "warmup_session: release on skip failed")
            continue

        # Тот же гейт, что и в одиночном плане: пауза в базе и карантин пульса.
        # Сессионный путь шёл мимо него так же слепо — и вдобавок греет пачкой,
        # то есть флагнутый аккаунт добивался в компании соседей по прокси.
        _hold = await risk_hold(pool, acc_id)
        if _hold:
            log.info(
                "warmup_session: acc=%d под паузой (%s) — пропуск цикла", acc_id, _hold)
            if _claimed:
                try:
                    from services import op_worker as _opw

                    await _opw.release_accounts([acc_id])
                except Exception:
                    log_exc_swallow(log, "warmup_session: release on hold skip failed")
            continue

        # Локальная ночь аккаунта (по гео его прокси) — не греем. Сессия может
        # держать аккаунты из разных стран, поэтому решение по-аккаунтное.
        _acc_geo = _acc_h["geo_country"] if _acc_h else None
        from services import geo_tempo as _gt

        if _gt.is_local_night(_acc_geo):
            log.info(
                "warmup_session: acc=%d — локальная ночь (гео=%s), пропуск цикла",
                acc_id, _acc_geo,
            )
            if _claimed:
                try:
                    from services import op_worker as _opw

                    await _opw.release_accounts([acc_id])
                except Exception:
                    log_exc_swallow(log, "warmup_session: release on night skip failed")
            continue

        # Объём действий — по локальному времени ЭТОГО аккаунта + личный хронотип.
        # Пер-аккаунтный набор целей: раньше все аккаунты сессии работали по
        # одному и тому же списку (а фолбэк был вообще _WARMUP_PUBLIC_CHANNELS[:8]
        # для всего флота) — совпадающий граф вступлений кластеризует когорту.
        _acc_targets = (
            _account_channels(
                acc_id, targets, k=min(channel_pool_size(current_day), len(targets))
            )
            if targets
            else []
        )
        # Плюс то, что аккаунт нашёл сам (см. remember_interests): круг каналов
        # у каждого аккаунта свой и со временем растёт.
        for _disc in await get_discovered_channels(pool, acc_id):
            if _disc not in _acc_targets:
                _acc_targets.append(_disc)
        _acc_targets = _acc_targets[: channel_pool_size(current_day)]
        _found: list[str] = []
        _acc_actions = max(
            1,
            int(actions_per_acc_base * _time_of_day_multiplier(_acc_geo, account_id=acc_id)),
        )

        acc_row = await db.get_account_for_telethon(pool, acc_id)
        if not acc_row or not acc_row["session_str"]:
            if _claimed:
                try:
                    from services import op_worker as _opw

                    await _opw.release_accounts([acc_id])
                except Exception:
                    log_exc_swallow(log, "warmup_session: release on no-session failed")
            continue

        device = dict(acc_row) if acc_row["device_model"] else None
        client = account_manager._make_client(acc_row["session_str"], device)
        available_actions = _get_actions_for_day(current_day)

        # Прогрессивный гейт: по ЗРЕЛОСТИ (возраст + день прогрева) И здоровью.
        # Только trust_score было недостаточно — он равен 1.0 у любого здорового
        # аккаунта с первого дня, т.е. ничего не ограничивал.
        _age_days = None
        _trust = None
        try:
            from datetime import datetime as _dtm, timezone as _tzz

            if _acc_h is not None:
                _trust = _acc_h["trust_score"]
                if _acc_h["added_at"] is not None:
                    _age_days = (
                        _dtm.now(_tzz.utc) - _acc_h["added_at"].replace(tzinfo=_tzz.utc)
                    ).total_seconds() / 86400.0
        except (TypeError, ValueError, AttributeError, KeyError):
            pass
        available_actions = _progressive_actions(
            available_actions,
            trust_score=_trust,
            age_days=_age_days,
            warmup_day=current_day,
        )

        # Читающие действия — сверх дневного бюджета: бюджет ограничивает риск,
        # а у читающих его нет (см. _reading_bonus).
        _read_only = _reading_only(available_actions)
        _acc_steps = _acc_actions + (
            _reading_bonus(current_day, _acc_actions) if _read_only else 0
        )

        try:
            await asyncio.wait_for(client.connect(), timeout=15)

            for i in range(_acc_steps):
                if await _session_stopped_by_owner():
                    log.info(
                        "warmup_session %s остановлена владельцем — прекращаем "
                        "на шаге %d из %d (acc=%s)",
                        session_id, i + 1, _acc_steps, acc_id)
                    break
                action = random.choice(
                    available_actions if i < _acc_actions else _read_only
                )
                target = _acc_targets[i % len(_acc_targets)] if _acc_targets else ""
                success = False
                error_str: Optional[str] = None
                t0 = time.monotonic()

                # Human-like delays: имитация чтения, typing, пауз.
                # Читающие действия занимают больше времени, чем клик по
                # реакции — это и есть разница между «смотрю» и «жму».
                _spec = _ACTION_SPECS.get(action)
                if _spec is not None and _spec.writes:
                    _human_delay = random.uniform(0.5, 2.0)
                elif action in (
                    "read_channel",
                    "browse_dialogs",
                    "deep_scroll",
                    "view_posts",
                    "read_comments",
                    "open_media",
                    "open_chat",
                ):
                    _human_delay = random.uniform(3.0, 12.0)
                else:
                    _human_delay = random.uniform(1.0, 4.0)
                if await _pause_or_yield(acc_id, _human_delay):
                    break

                try:
                    # Одна таблица действий на оба пути прогрева. Раньше здесь
                    # была вторая, урезанная копия: половина объявленных
                    # действий (view_profile, open_chat, join_channel, search,
                    # dm_bot, story_view, check_notifications) сюда не доехала,
                    # а ветка `else` засчитывала их как ВЫПОЛНЕННЫЕ. Отчёт
                    # показывал прогрев, которого не было.
                    _act, _gave_way = await _act_or_yield(acc_id, perform_action(
                        action,
                        client,
                        target=target,
                        own_channels=_own_channels,
                        own_bots=_own_bots,
                        account_id=acc_id,
                        found=_found,
                    ))
                    if _gave_way:
                        log.info(
                            "warmup_session %s: acc=%d нужен операции — шаг оборван, "
                            "сессия уступлена", session_id, acc_id)
                        break
                    success, target = _act

                    dur_s = time.monotonic() - t0
                    try:

                        infra_memory.record_account_op(
                            acc_id, "warmup_session", success, duration_s=dur_s
                        )
                    except Exception as e:
                        log.warning(
                            "warmup_session: infra_memory record failed acc=%d: %s",
                            acc_id,
                            e,
                        )
                except Exception as exc:
                    error_str = str(exc)[:200]
                    success = False
                    _etype = type(exc).__name__

                    # Ban / dead session → деактивировать и прекратить этот аккаунт
                    if _is_fatal_error(_etype, error_str):
                        log.warning(
                            "warmup_session: FATAL %s acc=%d — деактивация, стоп",
                            _etype,
                            acc_id,
                        )
                        try:
                            await pool.execute(
                                "UPDATE tg_accounts SET is_active=FALSE, acc_status='banned' WHERE id=$1",
                                acc_id,
                            )
                        except Exception:
                            log_exc_swallow(log, "warmup_session: deactivate failed")
                        # CRM-воронка: мёртвый аккаунт → авто-стадия «Заморожен».
                        try:
                            await db.apply_account_stage_event(pool, acc_id, "banned")
                        except Exception:
                            log_exc_swallow(log, "warmup_session: stage(banned) failed")
                        total_fail += 1
                        break
                    # PEER_FLOOD / spam → стоп этого аккаунта (не добивать)
                    if _is_restriction_error(_etype, error_str):
                        log.warning(
                            "warmup_session: RESTRICTION %s acc=%d — стоп аккаунта",
                            _etype,
                            acc_id,
                        )
                        total_fail += 1
                        break
                    # FloodWait → спим ровно столько, сколько просит Telegram
                    if _etype == "FloodWaitError":
                        _fw = int(getattr(exc, "seconds", 60) or 60)
                        await _note_flood(pool, acc_id, exc)
                        if _fw > _MAX_FLOOD_WAIT_INLINE:
                            log.warning(
                                "warmup_session: длинный FloodWait %ds acc=%d — стоп",
                                _fw,
                                acc_id,
                            )
                            total_fail += 1
                            break
                        log.warning(
                            "warmup_session: FloodWait %ds acc=%d — sleeping exact",
                            _fw,
                            acc_id,
                        )
                        if await _pause_or_yield(acc_id, _fw + random.uniform(5, 15)):
                            total_fail += 1
                            break

                if success:
                    total_ok += 1
                    # Update in-memory health score on successful warmup session action
                    try:
                        from services import account_health as _ah
                        _ah.update_after_success(acc_id, action)
                    except Exception:
                        log_exc_swallow(log, "warmup_session: update health after success failed")
                else:
                    total_fail += 1
                    # Update in-memory health score on failed warmup session action
                    try:
                        from services import account_health as _ah
                        _is_flood = error_str is not None and "flood" in str(error_str).lower()
                        _ah.update_after_failure(acc_id, action, is_flood=_is_flood)
                    except Exception:
                        log_exc_swallow(log, "warmup_session: update health after failure failed")

                try:
                    await pool.execute(
                        """INSERT INTO warmup_session_log
                           (session_id, account_id, action_type, target, success, error)
                           VALUES ($1,$2,$3,$4,$5,$6)""",
                        session_id,
                        acc_id,
                        action,
                        target or "",
                        success,
                        error_str,
                    )
                except Exception as e:
                    log.warning(
                        "warmup_session: DB log insert failed acc=%d: %s", acc_id, e
                    )

                # Human-like delay between actions: 30-120s (was 8-25s).
                # Sub-30s inter-action intervals are a Telegram automation signal.
                if (i + 1) % 5 == 0 and random.random() < 0.15:
                    _gap = random.uniform(300, 1800)
                else:
                    _gap = random.uniform(30, 120)
                if await _pause_or_yield(acc_id, _gap):
                    log.info(
                        "warmup_session %s: acc=%d нужен операции — прогрев "
                        "уступает сессию", session_id, acc_id)
                    break

        except Exception as exc:
            log.warning("warmup_session acc=%d: %s", acc_id, exc)
        finally:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                log_exc_swallow(log, "warmup_session: client disconnect failed")
            # Найденные за прогон каналы — в личный список интересов аккаунта.
            if _found:
                await remember_interests(pool, acc_id, _found)
            # Освобождаем claim аккаунта
            if _claimed:
                try:
                    from services import op_worker as _opw

                    await _opw.release_accounts([acc_id])
                except Exception:
                    log_exc_swallow(log, "warmup_session: release_accounts failed")

        await asyncio.sleep(random.uniform(15, 45))

    # Advance day only if at least one action succeeded — mirror run_daily_warmup logic
    if total_ok > 0:
        new_day = current_day + 1
    else:
        log.warning(
            "warmup_session %d: all actions failed, retrying same day %d on next cycle",
            session_id,
            current_day,
        )
        new_day = current_day
    completed = new_day >= target_days
    new_status = "completed" if completed else "active"

    await pool.execute(
        # ПАУЗУ НЕ ЗАТИРАЕМ: $2 здесь это 'active'/'completed', а паузу сессии
        # ставит владелец из бота. Безусловная запись возвращала сессию в
        # работу в конце того же прогона — пауза жила до его финала.
        """UPDATE warmup_sessions
           SET current_day=$1, last_run_at=NOW(),
               status=CASE WHEN status IN ('paused','cancelled','stopped')
                           THEN status ELSE $2 END
           WHERE id=$3""",
        new_day,
        new_status,
        session_id,
    )

    # Graduate accounts that completed the session: warming → active
    if completed and total_ok > 0:
        session_acc_ids = list(account_ids) if account_ids else []
        for _acc_id in session_acc_ids:
            try:
                await pool.execute(
                    """UPDATE tg_accounts
                       SET trust_score = LEAST(COALESCE(trust_score, 0.5) + 0.2, 1.0),
                           acc_status = CASE
                               WHEN COALESCE(acc_status, 'active') = 'warming' THEN 'active'
                               ELSE COALESCE(acc_status, 'active')
                           END
                       WHERE id = $1""",
                    _acc_id,
                )
                # Update in-memory health cache: warmup_state → READY (graduated)
                try:
                    from services import account_health as _ah
                    health = _ah.get_health(_acc_id)
                    health.warmup_state = _ah.WarmupState.READY
                    health.health_score = min(100.0, health.health_score + 3.0)
                except Exception:
                    log_exc_swallow(log, "warmup_session: set warmup_state=READY failed")
            except Exception as _ge:
                log.warning(
                    "warmup_session: graduation update failed acc=%d: %s", _acc_id, _ge
                )
        log.info(
            "warmup_session %d: GRADUATED %d accounts → acc_status=active, warmup_state=READY",
            session_id,
            len(session_acc_ids),
        )

    log.info(
        "warmup_session %d day=%d/%d ok=%d fail=%d completed=%s",
        session_id,
        new_day,
        target_days,
        total_ok,
        total_fail,
        completed,
    )
    return {
        "actions_done": total_ok + total_fail,
        "actions_ok": total_ok,
        "actions_fail": total_fail,
        "completed": completed,
    }


_MAX_PARALLEL_WARMUP = 2  # максимум одновременных warmup-планов/сессий; >2 triggers Telegram coordinated-activity detection


def _proxy_safe_batches(rows: list, batch_size: int) -> list[list]:
    """
    Строит батчи так, чтобы в одном батче не было двух аккаунтов на одном proxy_id.
    Аккаунты без прокси (proxy_id IS NULL) разрешены параллельно между собой.
    """
    result: list[list] = []
    remaining = list(rows)
    while remaining:
        batch: list = []
        used_proxies: set = set()
        leftover: list = []
        for idx, row in enumerate(remaining):
            pid = None
            try:
                pid = row["proxy_id"]
            except (KeyError, TypeError, IndexError):
                pass
            if pid is not None and pid in used_proxies:
                leftover.append(row)
                continue
            batch.append(row)
            if pid is not None:
                used_proxies.add(pid)
            if len(batch) >= batch_size:
                leftover.extend(remaining[idx + 1:])
                break
        result.append(batch)
        remaining = leftover
    return result


# Сколько план стоит на паузе, прежде чем движок сам пробует продолжить.
# FloodWait: пауза Telegram уже записана в cooldown_until аккаунта, здесь —
# только нижняя граница. Ограничение: сутки и чистый риск-пульс (карантин,
# QUARANTINE_DAYS) — реабилитация к этому времени либо сняла его, либо нет.
_AUTO_RESUME_FLOOD_MIN_S = 30 * 60
_AUTO_RESUME_RESTRICTED_MIN_S = 24 * 3600


async def resume_auto_paused_plans(pool: asyncpg.Pool) -> int:
    """Продолжить прогрев, который движок сам остановил из-за FloodWait или
    ограничения, когда причины больше нет. → сколько планов продолжено.

    Раньше такой план стоял, пока человек не откроет экран и не нажмёт
    «Возобновить» — хотя ждать надо было ровно паузу Telegram или снятия
    ограничения, а оба факта база знает сама. Пауза остаётся (защита
    аккаунта), убирается только ручной шаг.

    Условия те же, что у ручного «Возобновить» (warmup_status.can_resume):
    аккаунт включён и в статусе active, его собственная пауза
    (cooldown_until) истекла, и в риск-пульсе нет свежего ограничения — то же
    окно, что у гейта карантина (infra_memory._QUARANTINE_WHERE). Бан и пауза
    человека не трогаются.
    """
    try:
        rows = await pool.fetch(
            """UPDATE account_warmup_plans wp
                  SET status='active', pause_reason=NULL, pause_detail=NULL,
                      paused_at=NULL, pause_notified_at=NULL
                 FROM tg_accounts a
                WHERE a.id = wp.account_id
                  AND wp.status = 'paused'
                  AND a.is_active = TRUE
                  AND COALESCE(a.acc_status, 'active') = 'active'
                  AND (a.cooldown_until IS NULL OR a.cooldown_until < NOW())
                  AND (
                       (wp.pause_reason = 'flood'
                        AND wp.paused_at < NOW() - make_interval(secs => $1))
                    OR (wp.pause_reason = 'restricted'
                        AND wp.paused_at < NOW() - make_interval(secs => $2))
                  )
                  AND NOT EXISTS (
                       SELECT 1 FROM restriction_events re
                        WHERE re.account_id = a.id AND """
            + infra_memory._QUARANTINE_WHERE.replace("$2", "$3") + """
                  )
            RETURNING wp.id, wp.account_id, wp.pause_reason""",
            float(_AUTO_RESUME_FLOOD_MIN_S), float(_AUTO_RESUME_RESTRICTED_MIN_S),
            int(infra_memory.QUARANTINE_DAYS))
    except Exception:
        log.warning("warmup: автопродолжение планов не удалось", exc_info=True)
        return 0
    for r in rows:
        log.info("warmup: план %s (acc=%s) продолжен сам после паузы «%s»",
                 r["id"], r["account_id"], r["pause_reason"])
    return len(rows)


async def notify_paused_plans(pool: asyncpg.Pool, bot) -> int:
    """Сообщить владельцу о планах, которые движок остановил САМ.

    До этого о самостоятельной остановке не сообщалось вообще: аккаунт ловил
    бан на четвёртый день из двадцати одного, план вставал, и человек узнавал
    об этом, только если случайно открывал экран прогрева — и то видел лишь
    «⏸ Пауза», неотличимую от своей собственной.

    Сообщаем ОДИН раз на остановку (метка `pause_notified_at`), иначе
    уведомление повторялось бы каждый час и его перестали бы читать.
    Возвращает число отправленных — для тестов и логов.
    """
    from services import warmup_status

    try:
        rows = await pool.fetch(
            """SELECT wp.id, wp.owner_id, wp.pause_reason, wp.pause_detail,
                      wp.current_day, wp.target_days,
                      a.phone, a.first_name
                 FROM account_warmup_plans wp
                 JOIN tg_accounts a ON a.id = wp.account_id
                WHERE wp.status='paused'
                  AND wp.pause_notified_at IS NULL
                  AND wp.pause_reason = ANY($1::text[])
                LIMIT 50""",
            list(warmup_status.AUTO_PAUSE_REASONS))
    except Exception as e:
        log.debug("warmup: выборка остановленных планов не удалась: %s", e)
        return 0

    sent = 0
    for r in rows:
        name = r["first_name"] or r["phone"] or f"аккаунт #{r['id']}"
        text = warmup_status.build_pause_alert(
            name, r["pause_reason"], r["current_day"], r["target_days"],
            r["pause_detail"])
        try:
            from database import db as _db

            # FloodWait и ограничение снимаются сами (resume_auto_paused_plans)
            # — только лента. Бан — в Telegram: нужен другой аккаунт.
            await _db.notify_if_enabled(
                pool, bot, r["owner_id"], "restriction", text,
                dedup_key=f"warmup_pause:{r['id']}",
                miniapp_feed_only=(r["pause_reason"] != "banned"))
            sent += 1
        except Exception:
            log.debug("warmup: уведомление о паузе не отправлено plan=%s", r["id"])
        # Метку ставим в любом случае: если уведомление не ушло, повторять его
        # каждый час бессмысленно — состояние всё равно видно на экране.
        try:
            await pool.execute(
                "UPDATE account_warmup_plans SET pause_notified_at=NOW() WHERE id=$1",
                r["id"])
        except Exception:
            log.debug("warmup: метка уведомления не записана plan=%s", r["id"])
    return sent


async def _select_due_plans(pool: asyncpg.Pool) -> list:
    """Активные планы прогрева, которым пора запуститься.

    Занятость аккаунта считаем ПО АРЕНДЕ, а не по голому in_operation: флаг мог
    ПРОТЕЧЬ (операция упала, аренда истекла) — тогда аккаунт числился занятым
    ВЕЧНО, и прогрев молча стоял (день 0/14, «занят операцией», N часов без
    действий). Атомарный захват try_claim_account/_db_claim и так считает
    истёкшую/пустую аренду свободной — выравниваем предфильтр с этим гейтом.
    Аккаунт с ЖИВОЙ арендой (op_lease_until в будущем) по-прежнему пропускаем:
    две сессии одного аккаунта = AUTH_KEY_DUPLICATED (бан)."""
    return await pool.fetch(
        """SELECT wp.*, a.owner_id, a.proxy_id, up.geo_country
           FROM account_warmup_plans wp
           JOIN tg_accounts a ON a.id = wp.account_id
           LEFT JOIN user_proxies up ON up.id = a.proxy_id
           WHERE wp.status = 'active'
             AND (COALESCE(a.in_operation, FALSE) = FALSE
                  OR a.op_lease_until IS NULL
                  OR a.op_lease_until < NOW())
             AND (wp.last_action_at IS NULL
                  OR wp.last_action_at < NOW() - INTERVAL '20 hours')""",
    )


async def run_warmup_loop(pool: asyncpg.Pool, interval_hours: int = 1, bot=None) -> None:
    """
    Фоновый цикл: каждый час проверяет активные планы И сессии разогрева.
    Один запуск в сутки на план/сессию (проверяем last_action_at > 20ч).
    Планы и сессии запускаются ПАРАЛЛЕЛЬНО (до _MAX_PARALLEL_WARMUP одновременно),
    но не более одного аккаунта на один proxy_id в одном батче.
    Smart scheduling: аккаунт не греется в СВОЮ локальную ночь (23:00–07:00 по
    таймзоне гео его прокси, см. geo_tempo), а не по серверному Киеву — иначе
    поведение рассинхронизировано с заявленным гео аккаунта.
    """
    while True:
        try:
            # Сначала — продолжить планы, у которых пауза Telegram или
            # ограничение уже прошли: возобновлять руками больше не нужно.
            try:
                await resume_auto_paused_plans(pool)
            except Exception:
                log.debug("warmup loop: автопродолжение планов не выполнено")
            # Потом — рассказать о планах, которые движок остановил сам
            # (бан/спам-блок/длинный flood). Раньше это состояние было немым.
            if bot is not None:
                try:
                    await notify_paused_plans(pool, bot)
                except Exception:
                    log.debug("warmup loop: уведомления о паузах не отправлены")

            # Ночь считаем по ЛОКАЛЬНОМУ времени КАЖДОГО аккаунта (гео его прокси),
            # а не по серверному Киеву. Раньше весь цикл замирал в киевскую ночь:
            # US-аккаунты простаивали в свой вечер (естественно активное время), а
            # азиатские грелись в свою ночь — рассинхрон гео и поведения.
            from services import geo_tempo

            # Одиночные планы разогрева — включаем proxy_id для proxy-correlation
            # и geo_country прокси для локального времени аккаунта.
            rows = await _select_due_plans(pool)
            if rows:
                _total = len(rows)
                rows = [r for r in rows if not geo_tempo.is_local_night(r["geo_country"])]
                if _total != len(rows):
                    log.info(
                        "warmup loop: %d/%d планов отложено — у аккаунта локальная ночь",
                        _total - len(rows), _total,
                    )
            if rows:
                log.info("warmup loop: %d single-plans to run (proxy-safe batches)", len(rows))
            for batch in _proxy_safe_batches(list(rows), _MAX_PARALLEL_WARMUP):
                tasks = [
                    asyncio.create_task(run_daily_warmup(pool, dict(p))) for p in batch
                ]
                await asyncio.gather(*tasks, return_exceptions=True)

            # Мультиаккаунтные сессии прогрева
            session_rows = await pool.fetch(
                """SELECT * FROM warmup_sessions
                   WHERE status = 'active'
                     AND (last_run_at IS NULL
                          OR last_run_at < NOW() - INTERVAL '20 hours')""",
            )
            if session_rows:
                log.info(
                    "warmup loop: %d sessions to run (parallel)", len(session_rows)
                )
            for i in range(0, len(session_rows), _MAX_PARALLEL_WARMUP):
                batch = session_rows[i : i + _MAX_PARALLEL_WARMUP]
                tasks = [
                    asyncio.create_task(run_warmup_session(pool, dict(s)))
                    for s in batch
                ]
                await asyncio.gather(*tasks, return_exceptions=True)

        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("warmup loop error: %s", e)
        await asyncio.sleep(interval_hours * 3600)


async def _safe_disconnect(client):
    """Закрытие сокета с потолком — зависший teardown не морозит операцию.
    Делегирует account_manager.safe_disconnect (ленивый импорт: без цикла)."""
    from services.account_manager import safe_disconnect
    await safe_disconnect(client)

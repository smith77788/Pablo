"""
DM Engine — отправка личных сообщений для DM-кампаний.

Поддерживает:
- Spintax {Привет|Здравствуйте|Добрый день}
- Humanized delays между отправками
- Классификацию ошибок (flood/blocked/deactivated/permission)
- Дедупликацию через dm_campaign_log
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time

import asyncpg
from aiogram import Bot

from services.logger import log_exc_swallow
from services import contact_opt_out as _coo_mod
from services import infra_memory
from services import flood_engine as _flood_engine
from services import op_status

log = logging.getLogger(__name__)


def _note_write_cancelled(where: str, ctx: str, lost: str) -> None:
    """Отмена съела защитную запись. Разбор и счётчик — у общей двери.

    Писатели защиты ловят `except Exception`, а `asyncio.CancelledError` с
    Python 3.8 не `Exception`: отмена проходила сквозь них без следа, и слепы
    они оказывались ровно к нашим собственным остановкам (деплой, передача
    очереди другому процессу). Отмену вызывающий обязан пробросить сразу
    после этого вызова.
    """
    try:
        from services import metrics as _m

        _m.note_write_cancelled(__name__, where, ctx, lost)
    except Exception:
        pass

_MAX_MEDIA_BYTES = 20 * 1024 * 1024  # потолок скачивания медиа кампании

_CT_EXT = {
    "image/jpeg": ".jpg", "image/pjpeg": ".jpg", "image/png": ".png",
    "image/webp": ".webp", "image/gif": ".gif", "video/mp4": ".mp4",
    "video/quicktime": ".mov", "application/pdf": ".pdf",
}


def _media_filename(url: str, content_type: str) -> str:
    """Имя файла для BytesIO — Telethon по расширению решает фото/видео/документ."""
    ct = (content_type or "").split(";")[0].strip().lower()
    ext = _CT_EXT.get(ct)
    if not ext:
        tail = url.split("?")[0].rsplit("/", 1)[-1]
        if "." in tail:
            ext = "." + tail.rsplit(".", 1)[-1][:5].lower()
        else:
            ext = ".jpg"
    return "media" + ext


async def _download_media(url: str) -> tuple[bytes, str]:
    """Скачать медиа кампании один раз. Возвращает (bytes, filename). Бросает при
    неверной схеме/внутреннем адресе/пустом/слишком большом файле/сетевой ошибке.

    SSRF-гард здесь ОБЯЗАТЕЛЕН: это реальный сетевой sink, отложенный от момента
    сабмита — воркер тянет URL позже, уже без пользователя. Проверки не было
    вовсе, а http:// пускался как есть, то есть http://169.254.169.254 (метаданные
    облака) был достижим со стороны сервера. Резолвим DNS перед КАЖДЫМ
    скачиванием: доверять проверке на сабмите нельзя, адрес мог смениться.
    """
    from services.security import resolve_url_is_public
    if not await resolve_url_is_public(url):
        raise ValueError(
            "URL медиа должен быть публичным https (внутренние адреса запрещены)")
    import aiohttp

    from services.security import public_http_session, read_capped

    # Проверка выше смотрит адрес ДО запроса; соединитель — каждое соединение,
    # включая переадресации и повторный резолв имени (DNS-rebinding).
    async with public_http_session() as sess:
        async with sess.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            if resp.status >= 400:
                raise ValueError(f"URL вернул HTTP {resp.status}")
            ct = resp.headers.get("Content-Type", "")
            data = await read_capped(resp, _MAX_MEDIA_BYTES)
    if not data:
        raise ValueError("Пустой ответ по URL")
    if len(data) > _MAX_MEDIA_BYTES:
        raise ValueError(f"Медиа слишком большое ({len(data) // 1024 // 1024} МБ)")
    return data, _media_filename(url, ct)


# ── Spintax ───────────────────────────────────────────────────────────────────


def _expand_spintax_naive(text: str) -> str:
    """Запасной разворот: одна группа за проход, случайный вариант.

    Оставлен как фолбэк, а не как основной путь: движок строже и на реальных
    пользовательских текстах падает там, где эта версия просто возвращает
    текст — незакрытая скобка, `{{CITY}}` из генератора инфраструктуры, `{}`.
    Уронить рассылку из-за скобки в тексте недопустимо.
    """
    def _replace(m: re.Match) -> str:
        parts = m.group(1).split("|")
        return random.choice(parts)

    guard = 0
    while "{" in text and "}" in text and guard < 20:
        new_text = re.sub(r"\{([^{}]+)\}", _replace, text)
        if new_text == text:
            break
        text = new_text
        guard += 1
    return text


def expand_spintax(text: str) -> str:
    """Развернуть spintax `{A|B|C}` — один случайный вариант.

    Единая точка входа для массовых операций. Логика делегирована
    `services/spintax_engine` (лексер + парсер + валидатор): он корректно
    разбирает вложенность, тогда как построчная замена регуляркой раскрывает
    внутреннюю группу раньше внешней и даёт не тот вариант, который написал
    пользователь.

    Fail-soft по устройству: движок валидирующий и бросает на текстах, которые
    в рассылках встречаются постоянно (незакрытая скобка, `{{CITY}}`,
    пустая группа). Исключение здесь означало бы оборванную посреди сети
    рассылку, поэтому при любой ошибке разбора возвращаемся к прежнему
    поведению, а не наверх.
    """
    if not text or "{" not in text:
        return text
    try:
        from services import spintax_service

        return spintax_service.expand_template(text)
    except Exception:
        return _expand_spintax_naive(text)


# ── Персонализация ────────────────────────────────────────────────────────────

# Значение по умолчанию, когда имени у получателя нет. Пустая строка ломала бы
# фразу («Привет, !»), поэтому нужен нейтральный запасной вариант.
_DEFAULT_NAME_FALLBACK = "друг"
_PERSONAL_PLACEHOLDERS = ("name", "first_name", "last_name", "username")
_PLACEHOLDER_RE = re.compile(r"\{(name|first_name|last_name|username)\}")
# Подставляемое значение не должно превращаться в spintax-разметку или в
# полстраницы текста: имя в Telegram задаёт сам получатель.
_MAX_NAME_LEN = 64


def _clean_name_value(value: str | None) -> str:
    if not value:
        return ""
    s = str(value)
    for ch in "{}|":
        s = s.replace(ch, "")
    return s.strip()[:_MAX_NAME_LEN]


def personalize(template: str, target: dict | None, fallback: str | None = None) -> str:
    """Подставить имя получателя в шаблон ДО разворота spintax.

    Порядок обязателен: spintax-движок видит `{name}` как группу из одного
    варианта и превращает её в голое слово «name». То есть до этого фикса
    очевидный синтаксис персонализации молча портил текст — пользователь
    рассылал «Привет, name!» тысячам людей.

    Поддерживает {name}, {first_name}, {last_name}, {username}. {name} — самый
    удобный: имя, иначе @username, иначе запасное слово.

    Чистая функция: тестируется отдельно от send-цикла.
    """
    if not template or "{" not in template:
        return template or ""
    if not _PLACEHOLDER_RE.search(template):
        return template
    t = target or {}
    fb = _clean_name_value(fallback) or _DEFAULT_NAME_FALLBACK
    first = _clean_name_value(t.get("first_name"))
    last = _clean_name_value(t.get("last_name"))
    uname = _clean_name_value(t.get("username")).lstrip("@")

    values = {
        "first_name": first or fb,
        "last_name": last or fb,
        "username": ("@" + uname) if uname else fb,
        # Живое обращение: имя → ник → нейтральное слово.
        "name": first or (("@" + uname) if uname else fb),
    }
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], template)


def template_uses_personalization(template: str) -> bool:
    """Есть ли в тексте плейсхолдеры персонализации (для превью и подсказок)."""
    return bool(template) and bool(_PLACEHOLDER_RE.search(template))


async def find_or_create_campaign(
    pool: "asyncpg.Pool",
    owner_id: int,
    *,
    name: str,
    text_template: str,
    target_type: str,
    target_id: int | None,
    status: str = "draft",
    params: dict | None = None,
    total_targets: int = 0,
    window_sec: int = 90,
) -> tuple[int, bool]:
    """Создать кампанию ЛС или вернуть ту же, если это повтор того же нажатия.

    Возвращает (campaign_id, reused).

    ЗАЧЕМ. Запуск кампании из бота создаёт строку кампании и ТУТ ЖЕ ставит
    операцию, кладя свежий `campaign_id` в её params. Поэтому окно
    идемпотентности `operation_bus.submit` на этот случай не работает в
    принципе: у двух нажатий разные id, значит разные params, значит две
    операции. А журнал отправок (`dm_campaign_log`) дедуплит по паре
    (campaign_id, tg_user_id) — он привязан К КАМПАНИИ, и для второй кампании
    все получатели снова «новые». Итог: человек получает одно и то же письмо
    дважды, флот делает двойную работу на самой баноопасной стороне продукта.

    Двойное нажатие здесь не теория. FSM-состояние чистится ПОСЛЕ вставки, а
    два callback-апдейта обрабатываются параллельно; сверх того Телеграм сам
    повторяет callback, если бот не ответил за ~15 секунд, — и повтор приходит
    с теми же данными.

    КАК. Личность нажатия — содержимое кампании (владелец, имя, текст,
    аудитория, params), а не её id. Ищем свою же кампанию с тем же
    содержимым, созданную только что, и возвращаем её вместо второй вставки;
    тогда и `submit` получит те же params и сольёт повтор в одну операцию.
    `pg_advisory_xact_lock` по той же личности сериализует одновременные
    нажатия (без него оба запроса ничего не находят и оба вставляют).

    ОКНО — 90 секунд, то же, что у необратимых операций в
    `operation_bus.IRREVERSIBLE_DEDUP_WINDOW_SEC`: 30 секунд клиент ждёт
    ответа, плюс минута на то, чтобы владелец увидел ошибку и нажал заново.
    Намеренный повтор кампании позже окна по-прежнему создаёт новую — иначе
    владелец не смог бы разослать то же письмо второй волной.

    Статусы `draft`/`running` — то, во что превращается кампания в первые
    секунды после запуска. Законченную (`done`/`failed`) не переиспользуем:
    повтор по ней означает именно «разослать заново».
    """
    import json as _json

    params_json = _json.dumps(params or {}, ensure_ascii=False, sort_keys=True)
    identity = "|".join((
        "dmcampaign", str(int(owner_id)), str(name), str(text_template),
        str(target_type), str(target_id), params_json,
    ))
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", identity)
            twin = await conn.fetchval(
                """SELECT id FROM dm_campaigns
                    WHERE owner_id = $1 AND name = $2 AND text_template = $3
                      AND target_type = $4
                      AND target_id IS NOT DISTINCT FROM $5
                      AND params = $6::jsonb
                      AND status IN ('draft', 'running')
                      AND created_at > now() - make_interval(secs => $7)
                    ORDER BY id DESC LIMIT 1""",
                int(owner_id), str(name), str(text_template), str(target_type),
                int(target_id) if target_id else None, params_json,
                float(window_sec),
            )
            if twin is not None:
                log.warning(
                    "dm_campaign: повтор нажатия владельца %s — переиспользую "
                    "кампанию %s вместо второй рассылки тем же людям",
                    owner_id, int(twin),
                )
                try:
                    from services import metrics as _m

                    _m.inc("infragram_dm_campaign_relaunch_merged_total", {})
                except Exception:
                    pass
                return int(twin), True
            new_id = await conn.fetchval(
                """INSERT INTO dm_campaigns(owner_id, name, text_template,
                                            target_type, target_id, status,
                                            total_targets, params)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb) RETURNING id""",
                int(owner_id), str(name), str(text_template), str(target_type),
                int(target_id) if target_id else None, str(status),
                int(total_targets or 0), params_json,
            )
    return int(new_id), False


def parse_import_list(raw, limit: int = 5000) -> list[dict]:
    """Разбирает пользовательский список получателей → [{user_id, username}].

    Принимает список или строку (по строке/запятой на получателя). Каждый элемент —
    либо числовой Telegram user_id, либо @username / t.me/<name>. Мусор отсекается,
    дедуп по (user_id||username), потолок против гигантских вставок. Общий хелпер
    для composer'а import_list и любых мест разбора списков адресатов.
    """
    if isinstance(raw, str):
        raw = re.split(r"[\n,;]+", raw)
    out: list[dict] = []
    seen: set = set()
    for item in (raw or []):
        if isinstance(item, dict):
            uid = int(item.get("user_id") or 0)
            uname = (item.get("username") or "").lstrip("@").strip() or None
        else:
            s = str(item).strip()
            if not s:
                continue
            if s.lstrip("-").isdigit():
                uid, uname = int(s), None
            else:
                m = re.match(r"^(?:https?://t\.me/|t\.me/|@)?([A-Za-z0-9_]{3,32})/?$", s)
                if not m:
                    continue
                uid, uname = 0, m.group(1)
        if uid <= 0 and not uname:
            continue
        key = uid if uid > 0 else uname.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({"user_id": uid, "username": uname})
        if len(out) >= limit:
            break
    return out


# ── Реестр «не писать» (opt-out) ──────────────────────────────────────────────
#
# `contact_opt_out` наполняется явным действием оператора («человек попросил
# больше не писать») и до сих пор применялся ТОЛЬКО в масс-инвайте. Рассылки
# его не знали: тот, кто просил не писать, получал следующую кампанию — это и
# юридический риск, и прямая причина спам-репортов, от которых горят аккаунты.
# Фильтр ниже — общая точка для кампаний и разовой рассылки.


def opt_out_keys(user_id=None, username: str | None = None) -> list[str]:
    """Ключи, под которыми получатель мог попасть в реестр отказов.

    Реестр хранит нормализованные строки ('@username' в нижнем регистре,
    голый numeric id, телефон в E.164). У получателя рассылки есть id и/или
    username, поэтому проверяем оба ключа. Дополнительно прогоняем id через
    normalize_target: у него своя граница id/телефон (11+ цифр → '+...'), и без
    этого длинный id, занесённый оператором, тихо не совпал бы.
    """
    keys: list[str] = []
    try:
        uid = int(user_id or 0)
    except (TypeError, ValueError):
        uid = 0
    if uid > 0:
        keys.append(str(uid))
        try:
            from services.contact_opt_out import normalize_target

            norm = normalize_target(str(uid))
            if norm and norm not in keys:
                keys.append(norm)
        except Exception:
            pass
    if username:
        uname = str(username).lstrip("@").strip().lower()
        if uname:
            keys.append("@" + uname)
    return keys


def filter_opted_out(targets: list[dict], opted_out: set[str]) -> tuple[list[dict], int]:
    """Убрать из списка получателей тех, кто просил не писать.

    Чистая функция (без БД) — тестируется отдельно от send-цикла.
    Возвращает (оставшиеся, сколько убрано).
    """
    if not opted_out or not targets:
        return list(targets or []), 0
    remaining = [
        t for t in targets
        if not any(k in opted_out for k in opt_out_keys(t.get("user_id"), t.get("username")))
    ]
    return remaining, len(targets) - len(remaining)


def filter_opted_out_refs(refs: list, opted_out: set[str]) -> tuple[list, int]:
    """То же для плоского списка ссылок (@username / id) — разовая рассылка.

    Отдельная функция, а не contact_opt_out.filter_targets: та сравнивает
    строки как есть и не приводит к канону голый 'ivan' без «собаки», из-за
    чего отказ по '@ivan' для такого ввода не срабатывал бы.
    """
    if not opted_out or not refs:
        return list(refs or []), 0
    remaining = []
    for ref in refs:
        s = str(ref).strip()
        if s.lstrip("-").isdigit():
            keys = opt_out_keys(user_id=s.lstrip("-"))
        else:
            keys = opt_out_keys(username=s)
        if any(k in opted_out for k in keys):
            continue
        remaining.append(ref)
    return remaining, len(refs) - len(remaining)


# ── Суточный потолок ЛС на аккаунт ───────────────────────────────────────────
#
# ПОЧЕМУ ПОТОЛОК ЕСТЬ ВСЕГДА. Лимит `per_account_daily` у кампании и
# `per_account_cap` у разовой рассылки были НЕОБЯЗАТЕЛЬНЫМИ: не заданный
# владельцем лимит означал «без лимита», и кампания на тысячу человек с двумя
# аккаунтами слала с каждого по пятьсот холодных ЛС за день. Telegram ставит
# PeerFlood (запрет писать незнакомым) задолго до этого, а исполнитель узнаёт о
# нём только после того, как флаг уже стоит, — то есть «без лимита» значило
# «до флага». Теперь не заданный лимит — это безопасный дефолт, а заданный
# зажат сверху. Владелец может поставить больше дефолта, но не бесконечность.
DM_DAILY_CAP_DEFAULT = 30
DM_DAILY_CAP_MAX = 200

# Что run_campaign возвращает исполнителю, когда остановилась САМА, а не по
# воле владельца (None — завершилась, на паузе владельца или удалена).
CAMPAIGN_DAILY_CAP = "daily_cap"
CAMPAIGN_LIMIT_UNREADABLE = "limit_unreadable"


def _assigned_accounts(params) -> set[int]:
    """Назначенные отправители кампании из params.account_ids (или пусто)."""
    if isinstance(params, str):
        try:
            import json as _json
            params = _json.loads(params)
        except (TypeError, ValueError):
            return set()
    raw = (params or {}).get("account_ids") if isinstance(params, dict) else None
    out: set[int] = set()
    for x in raw or ():
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            continue
    return out


def effective_daily_cap(raw) -> int:
    """Суточный потолок ЛС с одного аккаунта: заданный (1..MAX) или дефолт."""
    try:
        n = int(raw or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return DM_DAILY_CAP_DEFAULT
    return min(n, DM_DAILY_CAP_MAX)


class DailyCountUnreadable(RuntimeError):
    """Счёт ЛС за сегодня не прочитался — считать аккаунты свободными нельзя."""


async def dm_sent_today(pool, owner_id: int) -> dict[int, int]:
    """Сколько ЛС каждый аккаунт владельца уже отправил СЕГОДНЯ (все пути).

    Два источника: журнал кампаний и построчный журнал operation_audit, куда
    пишут и кампании, и разовые рассылки. Берётся БОЛЬШЕЕ из двух, а не сумма:
    отправка кампании лежит в обоих.

    Чтение строгое: пустой счёт означал бы «сегодня не отправлено ничего» и
    полный лимит каждому аккаунту заново — ровно то, от чего лимит защищает.
    После одного повтора — `DailyCountUnreadable`, и рассылка ждёт.
    """
    out: dict[int, int] = {}
    for _attempt in (1, 2):
        try:
            rows_c = await pool.fetch(
                """SELECT l.account_id, COUNT(*) AS c
                   FROM dm_campaign_log l
                   JOIN dm_campaigns c ON c.id = l.campaign_id
                   WHERE c.owner_id=$1 AND l.status='sent'
                     AND l.sent_at >= date_trunc('day', now())
                   GROUP BY l.account_id""",
                owner_id,
            )
            rows_a = await pool.fetch(
                """SELECT account_id, COUNT(*) AS c FROM operation_audit
                   WHERE owner_id=$1 AND action='dm' AND result='sent'
                     AND occurred_at >= date_trunc('day', now())
                   GROUP BY account_id""",
                owner_id,
            )
        except Exception:
            if _attempt == 1:
                await asyncio.sleep(0.5)
                continue
            log.error("dm_engine: счёт ЛС за сегодня не прочитан (owner=%s) — "
                      "рассылка подождёт", owner_id, exc_info=True)
            raise DailyCountUnreadable("счёт ЛС за сегодня недоступен")
        for r in list(rows_c) + list(rows_a):
            if r["account_id"] is None:
                continue
            aid = int(r["account_id"])
            out[aid] = max(out.get(aid, 0), int(r["c"]))
        return out
    return out


async def seconds_until_next_day(pool) -> int:
    """Секунд до начала следующих суток по часам БАЗЫ (по ним же считается
    «сегодня» в dm_sent_today) плюс случайный разброс 20–90 минут: флот не
    должен просыпаться всем составом в полночь секунда в секунду."""
    try:
        left = float(await pool.fetchval(
            "SELECT EXTRACT(EPOCH FROM (date_trunc('day', now()) "
            "+ interval '1 day' - now()))") or 0)
    except Exception:
        left = 6 * 3600.0
    return int(max(60.0, left) + random.uniform(20 * 60, 90 * 60))


# Адаптивный лимит: границы, в которых ходит лимит аккаунта без явного
# лимита владельца. Нижняя — чтобы молодой аккаунт всё же работал, верхняя —
# выше этого объём холодных ЛС с обычного аккаунта не безопасен никогда.
DM_ADAPTIVE_MIN = 5
DM_ADAPTIVE_MAX = 60


def adaptive_dm_cap(risk_mult: float, sent_7d: int, floods_7d: int,
                    peer_floods_7d: int) -> int:
    """Суточный лимит ЛС для ОДНОГО аккаунта по его свойствам и истории.

    Чистая функция. Одно число на всех (30) было ошибкой в обе стороны:
    годовалый Premium-аккаунт с чистой неделей мог больше, а аккаунт, который
    вчера словил PeerFlood или зарегистрирован неделю назад, — сильно меньше.
      * `risk_mult` — flood_engine.account_risk_factors (возраст, профиль,
        прогрев, Premium, согласованность отпечатка), 0.2..1.3;
      * чистая неделя с заметным объёмом (≥ 3 дневных лимитов) — рост ×1.5;
      * каждый FloodWait за неделю срезает: лимит ÷ (1 + 0.5·n);
      * PeerFlood за неделю — Telegram уже запрещал писать незнакомым: лимит
        вчетверо ниже, сколько бы ни было остального.
    """
    cap = float(DM_DAILY_CAP_DEFAULT) * max(0.2, min(float(risk_mult or 1.0), 1.3))
    if peer_floods_7d > 0:
        cap /= 4.0
    elif floods_7d > 0:
        cap /= (1.0 + 0.5 * floods_7d)
    elif sent_7d >= 3 * DM_DAILY_CAP_DEFAULT:
        cap *= 1.5
    return int(max(DM_ADAPTIVE_MIN, min(round(cap), DM_ADAPTIVE_MAX)))


async def dm_caps_for(pool, owner_id: int, account_ids, explicit) -> dict[int, int]:
    """Суточный лимит ЛС по каждому аккаунту.

    Явный лимит владельца — общий для всех (зажат DM_DAILY_CAP_MAX): владелец
    решил сам. Без него — общий потолок флота из настроек защиты (если задан),
    иначе адаптивный по аккаунту (adaptive_dm_cap). Сбой чтения истории или
    свойств — дефолт, а не рост: адаптивность не имеет права сделать лимит
    опаснее.
    """
    ids = [int(a) for a in (account_ids or [])]
    try:
        n = int(explicit or 0)
    except (TypeError, ValueError):
        n = 0
    # Операция своего лимита не задала — берём общий потолок флота из настроек
    # защиты от банов (schema_v398). Это ЗАЩИТА: «не больше N писем с аккаунта
    # в день, что бы ни запускали». 0 — потолка нет, остаётся адаптивный.
    if n <= 0:
        try:
            from services import fleet_governor
            n = int(await fleet_governor.owner_daily_dm_cap(pool, owner_id) or 0)
        except Exception:
            log.debug("dm_caps_for: общий потолок флота не прочитался owner=%s", owner_id)
            n = 0
    if n > 0:
        cap = min(n, DM_DAILY_CAP_MAX)
        return {i: cap for i in ids}
    hist: dict[int, dict] = {}
    try:
        rows = await pool.fetch(
            """SELECT account_id,
                      COUNT(*) FILTER (WHERE result='sent')       AS sent,
                      COUNT(*) FILTER (WHERE result='flood')      AS floods,
                      COUNT(*) FILTER (WHERE result='peer_flood') AS peer
               FROM operation_audit
               WHERE owner_id=$1 AND action='dm' AND account_id = ANY($2::bigint[])
                 AND occurred_at >= now() - interval '7 days'
               GROUP BY account_id""", owner_id, ids)
        hist = {int(r["account_id"]): dict(r) for r in rows if r["account_id"] is not None}
    except Exception:
        log.warning("dm_engine: история ЛС за неделю не прочиталась — дефолтный лимит",
                    exc_info=True)
        return {i: DM_DAILY_CAP_DEFAULT for i in ids}
    out: dict[int, int] = {}
    try:
        from services.flood_engine import account_risk_factors
    except Exception:
        account_risk_factors = None
    for i in ids:
        mult = 1.0
        if account_risk_factors is not None:
            try:
                mult = float((await account_risk_factors(pool, i)).get("multiplier") or 1.0)
            except Exception:
                mult = 1.0
        h = hist.get(i) or {}
        cap = adaptive_dm_cap(mult, int(h.get("sent") or 0), int(h.get("floods") or 0),
                              int(h.get("peer") or 0))
        # Без истории рост не положен: адаптивность растит лимит только тем,
        # кто его уже честно отработал.
        out[i] = min(cap, DM_DAILY_CAP_DEFAULT) if not h else cap
    return out


def pick_account_under_cap(acc_cycle: list, start_idx: int, sent_by_acc: dict, cap):
    """Выбирает следующий аккаунт из ротации, пропуская достигших дневного лимита.

    Возвращает (acc_dict | None, new_idx). None — если все аккаунты исчерпали cap.
    Чистая функция (без БД) — тестируема отдельно от send-цикла. cap=None/0 → без лимита;
    cap-словарь {id аккаунта: лимит} — лимит у каждого свой (dm_caps_for).
    """
    if not acc_cycle:
        return None, start_idx
    idx = start_idx
    for _ in range(len(acc_cycle)):
        cand = dict(acc_cycle[idx % len(acc_cycle)])
        idx += 1
        _cap = cap.get(int(cand["id"]), DM_DAILY_CAP_DEFAULT) if isinstance(cap, dict) else cap
        if _cap and sent_by_acc.get(int(cand["id"]), 0) >= _cap:
            continue
        return cand, idx
    return None, idx


# ── Error classification ──────────────────────────────────────────────────────

_SKIP_ERRORS = {
    "UserDeactivatedBan",
    "UserDeactivated",
    "UserNotMutualContact",
    "UserPrivacyRestricted",
    "InputUserDeactivated",
}
_FLOOD_ERRORS = {"FloodWaitError", "FloodWait"}
# PER-TARGET блокировки: конкретный юзер заблокировал/запретил запись. Аккаунт
# при этом ЗДОРОВ — такую ошибку нельзя трактовать как «убрать аккаунт».
_BLOCKED_ERRORS = {
    "UserBlockedBan",
    "YouBlockedUser",
    "ChatWriteForbidden",
    "UserBannedInChannel",
}
# ACCOUNT-LEVEL флаг: аккаунт помечен Telegram за спам пользователям ВООБЩЕ.
# Отделён от per-target: PeerFlood должен убрать аккаунт из ротации И поставить
# длинный cooldown (иначе следующая операция сразу добьёт флагнутый аккаунт).
_PEER_FLOOD_ERRORS = {"PeerFloodError"}


def _classify_error(exc: Exception) -> str:
    """Возвращает 'flood' | 'peer_flood' | 'blocked' | 'skip' | 'auth' |
    'unconfirmed' | 'retry'."""
    name = type(exc).__name__
    exc_str = str(exc)
    if isinstance(exc, asyncio.TimeoutError):
        # Запрос ушёл, ответа нет: Telegram мог сообщение и принять. Не
        # «отправлено» (подтверждения нет) и не «повторить» (возможен дубль).
        return "unconfirmed"
    if name in _FLOOD_ERRORS or "FLOOD_WAIT" in exc_str.upper():
        return "flood"
    if name in _PEER_FLOOD_ERRORS or "PEER_FLOOD" in exc_str:
        return "peer_flood"
    if name in _BLOCKED_ERRORS:
        return "blocked"
    if name in _SKIP_ERRORS:
        return "skip"
    if "AUTH_KEY" in exc_str or "SESSION_REVOKED" in exc_str or "Unauthorized" in name:
        return "auth"
    return "retry"


# Ошибки уровня ПОЛУЧАТЕЛЯ: доставить нельзя никогда, но аккаунт здоров и
# обязан продолжать работу. Строки — ровно те, что формирует
# account_manager.send_dm; имена Telethon-классов добавлены на случай, когда
# наверх просачивается сырой текст исключения.
_PERMANENT_TARGET_MARKERS = (
    "приватность",
    "заблокирован",
    "нет доступа",
    "аккаунт удалён",
    "username не существует",
    "userprivacyrestricted",
    "userisblocked",
    "chatwriteforbidden",
    "inputuserdeactivated",
    "usernamenotoccupied",
    "usernameinvalid",
)


def classify_send_result(result: dict) -> str:
    """Свести ответ account_manager.send_dm к исходу.

    Возвращает 'sent' | 'flood' | 'peer_flood' | 'unresolved' | 'auth' | 'skip' | 'retry'.

    Нужна потому, что разовая рассылка складывала ВСЁ в «ошибку»: флуд-вейт,
    флаг PeerFlood (аккаунт помечен за спам) и мёртвую сессию было не отличить
    от «у получателя закрыты личные сообщения». Аккаунт под PeerFlood при этом
    оставался в ротации и продолжал слать — самый быстрый способ его потерять.

    Отдельно: send_dm НИКОГДА не возвращает ключ 'banned', поэтому проверять
    его бессмысленно — мёртвая сессия распознаётся по тексту ошибки.
    """
    if not isinstance(result, dict):
        return "retry"
    if result.get("ok"):
        return "sent"
    if result.get("flood_wait"):
        return "flood"
    if result.get("peer_flood"):
        return "peer_flood"
    if result.get("peer_unresolved"):
        # Аккаунт не знает получателя по голому ID (нет access_hash). Сообщение
        # не уходило; другой аккаунт флота может его знать.
        return "unresolved"
    err = str(result.get("error") or "")
    low = err.lower()
    if "peer_flood" in low or "peerflood" in low:
        return "peer_flood"
    if "flood_wait" in low or "floodwait" in low:
        return "flood"
    try:
        from services.account_manager import is_dead_session_error

        if is_dead_session_error(err):
            return "auth"
    except Exception:
        pass
    if any(m in low for m in ("auth_key", "session_revoked", "unauthorized")):
        return "auth"
    if any(m in low for m in _PERMANENT_TARGET_MARKERS):
        return "skip"
    return "retry"


def _extract_flood_seconds(exc: Exception) -> int:
    """Извлекает количество секунд флуд-вейта из исключения."""
    for attr in ("seconds", "x"):
        val = getattr(exc, attr, None)
        if isinstance(val, (int, float)):
            return int(val)
    m = re.search(r"(\d+)", str(exc))
    return int(m.group(1)) if m else 60


# ── Core send ─────────────────────────────────────────────────────────────────


async def send_dm(
    session_str: str,
    user_id: int,
    text: str,
    _acc: dict | None = None,
    username: str | None = None,
    media_url: str | None = None,
    media_bytes: bytes | None = None,
    media_filename: str | None = None,
    uniquify_media: bool = False,
) -> dict:
    """
    Отправить одно личное сообщение через личный аккаунт Telegram.

    Стратегия адресации (Telethon требует entity с access_hash):
    1. Если есть username — используем его (@handle), это самый надёжный способ.
    2. Если username нет — используем числовой user_id. Telethon попробует
       разрешить его через contacts.GetContacts или по кэшу сессии.
       Если аккаунт ранее видел этого пользователя — работает. Иначе — retry error.

    Возвращает {'status': 'sent'|'flood'|'peer_flood'|'blocked'|'skip'|'auth'|
    'unconfirmed'|'retry', 'wait': int, 'error': str}

    'sent' — только когда Telegram ПРИНЯЛ сообщение. Отправка идёт со
    strict=True: без него account_manager глотал PeerFlood, закрытую личку,
    неразрешённый username и таймаут, возвращая False, а этот False здесь не
    проверялся — каждая такая попытка писалась в журнал и в отчёт кампании как
    доставленная. Аккаунт под спам-блоком «отправлял» дальше, и его не
    убирало из ротации: PeerFlood до классификатора просто не доходил.
    """
    from services import account_manager

    # Prefer username for reliable entity resolution in Telethon.
    # Raw integer user_id requires the session to have seen this user before
    # (have their access_hash in cache). Username resolves via contacts.Search.
    target: str | int = username.lstrip("@") if username else user_id

    async def _deliver(dest):
        ok = await _deliver_once(dest)
        if ok is False:
            # Страховка: strict-отправка ошибки пробрасывает, но False без
            # причины всё равно не доставка.
            raise RuntimeError("отправка не подтверждена аккаунтом")

    async def _deliver_once(dest):
        if media_bytes is not None:
            # Массовая рассылка: медиа скачано один раз, уникализируем под каждого
            # получателя (анти-детект). URL валидируется на уровне API (SSRF-гард).
            return await account_manager.send_media_via_account(
                session_str, dest, caption=text, _acc=_acc,
                media_bytes=media_bytes, media_filename=media_filename,
                uniquify=uniquify_media, strict=True,
            )
        elif media_url:
            # Медиа с подписью (caption). URL валидируется на уровне API (SSRF-гард).
            return await account_manager.send_media_via_account(
                session_str, dest, media_url, text, _acc=_acc, strict=True)
        else:
            return await account_manager.send_message(
                session_str, dest, text, _acc=_acc, strict=True)

    try:
        await _deliver(target)
        return {"status": "sent"}
    except Exception as exc:
        kind = _classify_error(exc)
        wait = _extract_flood_seconds(exc) if kind == "flood" else 0
        # If username resolution failed and we have user_id, fall back to int
        if kind == "retry" and username and user_id:
            try:
                await _deliver(user_id)
                return {"status": "sent"}
            except Exception as exc2:
                kind2 = _classify_error(exc2)
                wait2 = _extract_flood_seconds(exc2) if kind2 == "flood" else 0
                return {"status": kind2, "wait": wait2, "error": str(exc2)[:200]}
        return {"status": kind, "wait": wait, "error": str(exc)[:200]}


# ── Campaign runner ────────────────────────────────────────────────────────────

# Задержки подобраны по типу аудитории: чем незнакомее аудитория, тем длиннее задержка
_DELAYS_BY_TARGET_TYPE: dict[str, tuple[float, float]] = {
    "bot_users":       (35.0, 90.0),    # свои подписчики — наиболее безопасно
    "cohort":          (35.0, 90.0),
    "all_bots":        (40.0, 100.0),   # агрегат всех своих ботов
    "crm":             (45.0, 110.0),   # легаси-таблица crm_contacts
    "contacts":        (45.0, 110.0),   # все контакты из «Контактов»
    "segment":         (45.0, 110.0),   # срез контактов — тот же класс риска
    "parsed_audience": (55.0, 130.0),   # спарсенные — незнакомые
    "import_list":     (70.0, 160.0),   # внешний список — максимальная осторожность
}
# Потолок выборки сегмента на кампанию: аудитория целиком грузится в память,
# а при задержке 45–110 с даже 20k получателей — это недели отправки.
_SEGMENT_TARGET_LIMIT = 20000
# Тот же потолок для остальных источников аудитории. Раньше выборка была
# неограниченной: аккаунт с сотнями тысяч спарсенных контактов грузил их все в
# память на старте кампании. Практического смысла в большем нет — при паузе
# 45–110 с на сообщение даже 20k получателей это недели отправки.
_MAX_CAMPAIGN_TARGETS = 20000

# Множители пользовательского темпа. Держим рядом с таблицей задержек: расчёт
# срока и сам send-цикл обязаны использовать ОДНИ и те же числа, иначе UI будет
# обещать одно, а движок делать другое.
#
# "max" — «максимально быстро»: сжимает человеческие паузы почти в ноль (×0.03,
# то есть ~1–3 с на сообщение вместо десятков секунд). Это НЕ отключает жёсткие
# предохранители: FloodWait, карантин аккаунтов (is_account_quarantined),
# дневной лимит на аккаунт и губернатор флота (_fleet_tempo_mult) продолжают
# тормозить — при первом же флуде темп откатывается вместе со всем флотом.
# Быстрее — только ценой банов, поэтому это именно предел, а не ноль.
_PACE_MULTIPLIERS: dict[str, float] = {
    "slow": 2.0, "normal": 1.0, "fast": 0.5, "max": 0.03,
}


async def _guarded_sleep(op_id: int | None, seconds: float, pool=None) -> None:
    """Пауза кампании: объявлена сторожу застоя и замечает отмену владельца.

    Кампания спит в СВОЁМ цикле (пейсинг, тихие часы до 10ч, флуд-паузы), а не
    через op_worker.bounded_flood_sleep, поэтому эти паузы НЕ двигают done_items
    и, не будучи объявленными, выглядели для сторожа застоя (90 мин) зависанием.
    Итог: любая многочасовая рассылка, попавшая в ночь аккаунтов, падала
    «Ошибкой» (op была прервана). Объявляем паузу — сторож её уважает, а потолок
    прогона разрешается штатным продолжением.

    С `pool` пауза ещё и дробная (`op_worker.cancellable_pause`): отмена
    доходит до кампании опросом на витке цикла, а сон был один и целиком, и
    владелец, нажавший «Отменить», всю паузу — до пяти минут на флуде —
    видел рассылку работающей, а аккаунты оставались арендованными. Выйти
    раньше здесь безопасно: за каждой такой паузой идёт виток цикла, а он
    начинается с проверки отмены.

    Fail-open: без op_id, без pool или без op_worker просто спим.
    """
    if op_id is not None and seconds and seconds > 0:
        try:
            from services import op_worker
        except Exception:
            op_worker = None
        if op_worker is not None:
            if pool is not None:
                try:
                    await op_worker.cancellable_pause(
                        pool, int(op_id), float(seconds), "dm_campaign")
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # Дробная пауза не удалась — пересиживаем как раньше.
                    # Укоротить паузу здесь нельзя: на флуде она и есть защита.
                    log_exc_swallow(log, "dm_engine: дробная пауза не удалась")
            try:
                # Буфер сверх сна покрывает период опроса сторожа (60с) + джиттер,
                # чтобы окно не закрылось за миг до следующего витка.
                op_worker.declare_op_pause(op_id, float(seconds) + 90.0)
            except Exception:
                pass
    await asyncio.sleep(seconds)


async def _fleet_tempo_mult(pool, owner_id: int) -> float:
    """Множитель темпа по давлению флота (>= 1.0). Fail-open → 1.0.

    Тот же губернатор, под которым работают инвайт и разовая рассылка: если
    флот уже ловит флуды и баны, кампания обязана замедлиться вместе со всеми,
    а не добивать его своим темпом.
    """
    try:
        from services import fleet_governor

        mult = float(await fleet_governor.tempo_multiplier(pool, owner_id) or 1.0)
        return mult if mult >= 1.0 else 1.0
    except Exception:
        return 1.0


def accounts_awake(accounts: list[dict], now=None) -> list[dict]:
    """Аккаунты, у которых сейчас НЕ локальная ночь (по стране прокси).

    Кампания на тысячи получателей идёт сутками, поэтому неизбежно попадает на
    ночь: раньше движок слал ЛС живым людям в 4 утра — это и низкий отклик, и
    жалобы на спам, от которых горят аккаунты.

    Гео неизвестно (нет прокси/страны) → аккаунт считается бодрствующим: молча
    останавливать рассылку из-за незаполненного поля нельзя.
    """
    if not accounts:
        return []
    try:
        from services import geo_tempo
    except Exception:
        return list(accounts)
    awake = []
    for a in accounts:
        try:
            if not geo_tempo.is_local_night(a.get("geo_country"), now):
                awake.append(a)
        except Exception:
            awake.append(a)  # сбой определения — не повод пропускать аккаунт
    return awake


def estimate_duration_seconds(target_type: str, pace: str | None, remaining: int) -> int:
    """Сколько примерно займёт рассылка на `remaining` получателей.

    Отправка идёт последовательно: аккаунты чередуются, но пауза выдерживается
    между сообщениями глобально — поэтому число аккаунтов срок НЕ сокращает.

    Нужна потому, что пользователь запускал кампанию на тысячи получателей, не
    имея никакого представления о сроке: при паузе 45–110 с это недели, а на
    экране было только «0/5000 отправлено».

    'auto' считаем как обычный темп: реальный множитель движок берёт из
    состояния флота на старте, заранее он неизвестен.
    """
    try:
        n = max(0, int(remaining))
    except (TypeError, ValueError):
        return 0
    if not n:
        return 0
    dmin, dmax = _DELAYS_BY_TARGET_TYPE.get(target_type or "", _DEFAULT_DELAY_RANGE)
    mult = _PACE_MULTIPLIERS.get(pace or "normal", 1.0)
    return int(n * ((dmin + dmax) / 2.0) * mult)
_DEFAULT_DELAY_RANGE: tuple[float, float] = (45.0, 110.0)
_FLOOD_PAUSE = 120  # пауза при flood (если нет явного wait)
# Предохранитель ночного ожидания: если гео у всех аккаунтов заполнено криво,
# кампания не должна встать навсегда — через 10 часов продолжаем.
_QUIET_MAX_WAIT_S = 10 * 3600
_PEER_FLOOD_COOLDOWN = 48 * 3600  # PeerFlood — аккаунт-флаг: длинный cooldown (48ч)


async def _get_targets(pool: asyncpg.Pool, campaign: dict) -> list[dict]:
    """Получить список получателей для кампании.

    Возвращает list[dict] с ключами: user_id (int), username (str | None).
    username используется для надёжной адресации через Telethon (get_entity).
    """
    campaign_id = campaign["id"]
    target_type = campaign["target_type"]
    target_id = campaign["target_id"]

    # Отсечение уже обработанных перенесено в SQL (подзапрос ниже): раньше вся
    # аудитория грузилась в память целиком и фильтровалась в Python — на базе в
    # сотни тысяч контактов это тяжёлый старт кампании и лишние десятки МБ.
    # Python-фильтр по sent_ids оставлен вторым рубежом: он дешёв (SQL уже
    # отсеял) и страхует источники, где подзапрос неприменим (import_list).
    _EXCLUDE_SENT = (
        "NOT IN (SELECT tg_user_id FROM dm_campaign_log "
        "WHERE campaign_id=$%d AND status IN ('sent','blocked','skip','unconfirmed'))"
    )

    # Исключить уже успешно отправленных, заблокированных и пропущенных (не retry).
    # Получатель без числового id (только @username из своего списка) узнаётся
    # по username: раньше исключение шло только по id, и такой получатель
    # после дневного лимита, паузы или деплоя получал сообщение второй раз.
    _done_rows = await pool.fetch(
        "SELECT tg_user_id, lower(username) AS uname FROM dm_campaign_log "
        "WHERE campaign_id=$1 AND status IN ('sent','blocked','skip','unconfirmed')",
        campaign_id,
    )
    sent_ids = {r["tg_user_id"] for r in _done_rows if r["tg_user_id"]}
    sent_unames = {r["uname"] for r in _done_rows
                   if not r["tg_user_id"] and r["uname"]}

    if target_type == "bot_users" and target_id:
        # Fetch user_id + username so Telethon can resolve the entity reliably.
        # JOIN managed_bots ... added_by — защита от IDOR: рассылка только по
        # подписчикам бота, принадлежащего владельцу кампании.
        rows = await pool.fetch(
            "SELECT DISTINCT ON (bu.user_id) bu.user_id, bu.username, bu.first_name "
            "FROM bot_users bu JOIN managed_bots mb ON mb.bot_id=bu.bot_id "
            "WHERE bu.bot_id=$1 AND mb.added_by=$2 AND bu.user_id > 0 "
            # Заблокировал бота — это отказ от сообщений владельца. Дослать то
            # же самое с личного аккаунта значит обойти отказ: ровно тот
            # рисунок, по которому Telegram считает рассылку спамом.
            "AND bu.is_blocked=FALSE AND bu.suspect=FALSE "
            "AND bu.user_id " + (_EXCLUDE_SENT % 3) +
            f" ORDER BY bu.user_id LIMIT {_MAX_CAMPAIGN_TARGETS}",
            target_id, campaign["owner_id"], campaign_id,
        )
        return [
            {"user_id": r["user_id"], "username": r["username"] or None,
             "first_name": r.get("first_name")}
            for r in rows
            if r["user_id"] not in sent_ids
        ]
    elif target_type == "crm":
        # «Клиенты» теперь живут в «Контактах» (contacts_hub/legacy_crm).
        from services.contacts_hub.legacy_crm import CRM_ROWS
        rows = await pool.fetch(
            "SELECT DISTINCT ON (tg_user_id) tg_user_id, username, first_name "
            f"FROM {CRM_ROWS} c WHERE owner_id=$1 AND tg_user_id > 0 "
            "AND tg_user_id " + (_EXCLUDE_SENT % 2) +
            f" ORDER BY tg_user_id LIMIT {_MAX_CAMPAIGN_TARGETS}",
            campaign["owner_id"], campaign_id,
        )
        return [
            {"user_id": r["tg_user_id"], "username": r["username"] or None,
             "first_name": r.get("first_name")}
            for r in rows
            if r["tg_user_id"] not in sent_ids
        ]
    elif target_type in ("segment", "contacts"):
        # Аудитория из «Контактов» (unified_contacts) — тем же движком сегментов,
        # что питает экран контактов, поэтому «вижу = пишу».
        #
        # 'contacts' — ВСЕ контакты, 'segment' — сохранённый срез («Горячие»,
        # «Молчуны 30д»). Раньше единственным контактным таргетом был 'crm',
        # который читает ЛЕГАСИ-таблицу crm_contacts: её не показывает ни один
        # экран, так что пользователь целился в одно, а письма уходили в другое
        # (обычно — никому). 'crm' оставлен рабочим ради уже созданных кампаний.
        from services.contacts_hub import repository as _repo

        if target_type == "segment":
            if not target_id:
                return []
            filters = await _repo.get_segment_filters(
                pool, campaign["owner_id"], int(target_id))
            if filters is None:
                # Сегмент удалён или принадлежит другому владельцу — не молчим,
                # иначе кампания «успешно» уйдёт в пустоту.
                raise ValueError(f"Сегмент #{target_id} не найден")
        else:
            filters = {}  # весь список контактов
        rows = await _repo.resolve_segment(
            pool, campaign["owner_id"], filters, limit=_SEGMENT_TARGET_LIMIT
        )
        out: list[dict] = []
        seen_uids: set[int] = set()
        seen_unames: set[str] = set()
        for r in rows:
            uid = int(r.get("telegram_user_id") or 0)
            uname = (r.get("username") or "").lstrip("@").strip() or None
            # Для ЛС нужен user_id или @username: контакт, у которого есть только
            # телефон, адресовать нечем — молча пропускаем, он не «ошибка».
            if uid <= 0 and not uname:
                continue
            if uid and (uid in sent_ids or uid in seen_uids):
                continue
            if uid <= 0:
                if uname.lower() in sent_unames or uname.lower() in seen_unames:
                    continue
                seen_unames.add(uname.lower())
            if uid:
                seen_uids.add(uid)
            out.append({
                "user_id": uid, "username": uname,
                "first_name": r.get("first_name"), "last_name": r.get("last_name"),
            })
        return out
    elif target_type == "cohort" and target_id:
        # target_id = bot_id, params.cohort_type = hot|warm|cold|lost
        import json as _json

        params = campaign.get("params") or {}
        if isinstance(params, str):
            try:
                params = _json.loads(params)
            except Exception:
                log.debug('campaign params parse error')
                params = {}
        cohort = params.get("cohort_type", "warm")
        cohort_sql = {
            "hot": "ua.last_seen >= now() - INTERVAL '1 day'",
            "warm": "ua.last_seen >= now() - INTERVAL '7 days' AND ua.last_seen < now() - INTERVAL '1 day'",
            "cold": "ua.last_seen >= now() - INTERVAL '30 days' AND ua.last_seen < now() - INTERVAL '7 days'",
            "lost": "ua.last_seen < now() - INTERVAL '30 days'",
        }.get(cohort, "ua.last_seen >= now() - INTERVAL '7 days'")
        # JOIN bot_users to get username for reliable entity resolution
        rows = await pool.fetch(
            f"SELECT ua.user_id, bu.username, bu.first_name "
            f"FROM user_activity ua "
            f"JOIN managed_bots mb ON mb.bot_id = ua.bot_id AND mb.added_by=$2 "
            f"LEFT JOIN bot_users bu ON bu.bot_id = ua.bot_id AND bu.user_id = ua.user_id "
            f"WHERE ua.bot_id=$1 AND {cohort_sql} "
            f"AND ua.user_id {_EXCLUDE_SENT % 3} "
            f"ORDER BY ua.user_id LIMIT {_MAX_CAMPAIGN_TARGETS}",
            target_id, campaign["owner_id"], campaign_id,
        )
        return [
            {"user_id": r["user_id"], "username": r["username"] or None,
             "first_name": r.get("first_name")}
            for r in rows
            if r["user_id"] not in sent_ids
        ]
    elif target_type == "parsed_audience":
        # target_id = parse_run_id (0 = all runs for this owner)
        # Фильтр по полу (services/gender_classifier): campaign.params.gender_filter
        # ∈ {'m','f'} → шлём только размеченным этим полом (NULL/неизвестные
        # отсекаются). Смыкает аудиторные модули с массовой рассылкой end-to-end.
        import json as _json
        _p = campaign.get("params") or {}
        if isinstance(_p, str):
            try:
                _p = _json.loads(_p)
            except Exception:
                _p = {}
        gender_filter = _p.get("gender_filter")
        conditions = "owner_id=$1 AND tg_user_id > 0"
        params_list: list = [campaign["owner_id"]]
        if target_id:
            params_list.append(target_id)
            conditions += f" AND parse_run_id=${len(params_list)}"
        if gender_filter in ("m", "f"):
            params_list.append(gender_filter)
            conditions += f" AND gender=${len(params_list)}"
        params_list.append(campaign_id)
        rows = await pool.fetch(
            f"SELECT DISTINCT ON (tg_user_id) tg_user_id, username, first_name "
            f"FROM parsed_audiences WHERE {conditions} "
            f"AND tg_user_id {_EXCLUDE_SENT % len(params_list)} "
            f"ORDER BY tg_user_id LIMIT {_MAX_CAMPAIGN_TARGETS}",
            *params_list,
        )
        return [
            {"user_id": r["tg_user_id"], "username": r["username"] or None,
             "first_name": r.get("first_name")}
            for r in rows
            if r["tg_user_id"] not in sent_ids
        ]
    elif target_type == "all_bots":
        rows = await pool.fetch(
            "SELECT DISTINCT ON (bu.user_id) bu.user_id, bu.username, bu.first_name "
            "FROM bot_users bu JOIN managed_bots mb ON mb.bot_id = bu.bot_id "
            "WHERE mb.added_by=$1 AND bu.user_id > 0 AND bu.is_blocked=FALSE "
            "AND bu.suspect=FALSE "
            "AND bu.user_id " + (_EXCLUDE_SENT % 2) +
            f" ORDER BY bu.user_id, bu.added_at DESC LIMIT {_MAX_CAMPAIGN_TARGETS}",
            campaign["owner_id"], campaign_id,
        )
        return [
            {"user_id": r["user_id"], "username": r["username"] or None,
             "first_name": r.get("first_name")}
            for r in rows
            if r["user_id"] not in sent_ids
        ]
    elif target_type == "import_list":
        import json as _json

        params = campaign.get("params") or {}
        if isinstance(params, str):
            try:
                params = _json.loads(params)
            except Exception:
                log.debug('campaign params parse error')
                params = {}
        import_items = params.get("import_list", [])
        targets = []
        for item in import_items:
            uid = int(item.get("user_id") or 0)
            uname = log_username(item.get("username"))
            if not uid and not uname:
                continue
            if uid and uid in sent_ids:
                continue
            if not uid and uname.lower() in sent_unames:
                continue
            targets.append({"user_id": uid, "username": uname})
        return targets
    return []


def dm_target_label(user_id, username: str | None) -> str:
    """Как цель рассылки называется в журнале операции: @username или id.

    Получатель из своего списка часто задан только @username — его числовой
    id равен 0, и «0» в журнале не говорит владельцу ничего.
    """
    uname = log_username(username)
    if uname:
        return "@" + uname
    try:
        uid = int(user_id or 0)
    except (TypeError, ValueError):
        uid = 0
    return str(uid) if uid > 0 else "без адреса"


# Исход отправки ЛС → (статус журнала операции, код итога, подпись по-русски).
# Статусы — из словаря экрана операции (op_status._LOG_TO_TARGET): ok — готово,
# error/skip — окончательно, flood/retry — цель вернётся в кампанию,
# reconcile — исход неизвестен (таймаут), повторно не пишем.
_DM_JOURNAL: dict[str, tuple[str, str, str]] = {
    "sent": ("ok", "ok", "доставлено"),
    "blocked": ("error", "privacy_restricted",
                "получатель запретил писать ему или заблокировал аккаунт"),
    "skip": ("skip", "user_deactivated",
             "получатель недоступен: удалён, закрыл личку или не найден"),
    "unconfirmed": ("reconcile", "outcome_unknown",
                    "Telegram не подтвердил доставку (таймаут) — повторно не пишем"),
    "flood": ("flood", "flood_wait",
              "пауза Telegram — получатель вернётся в очередь кампании"),
    "peer_flood": ("retry", "peer_flood",
                   "Telegram ограничил аккаунт — получатель вернётся в очередь кампании"),
    "auth": ("retry", "error",
             "сессия аккаунта недействительна — получатель вернётся в очередь кампании"),
}


def dm_journal_row(op_id: int, step: int, user_id, username: str | None,
                   kind: str, acc_id, error: str = "") -> tuple:
    """Строка журнала операции по одной цели рассылки. ЧИСТАЯ.

    (op_id, step_num, target, status, message, acc_id, outcome) для INSERT в
    operation_log: экран операции видит цель, её исход и аккаунт-отправитель.
    """
    status, outcome, message = _DM_JOURNAL.get(
        kind, ("retry", "error", "не отправлено — получатель вернётся в очередь кампании"))
    err = " ".join(str(error or "").split())[:150]
    if err and kind != "sent":
        message = f"{message} ({err})"
    try:
        acc = int(acc_id) if acc_id is not None else None
    except (TypeError, ValueError):
        acc = None
    return (op_id, step, dm_target_label(user_id, username), status, message,
            acc, outcome)


LEGACY_USERNAME_KEY = "legacy_username_done"


def apply_legacy_username_skip(targets: list[dict], done: int,
                               skip_all: bool = False) -> tuple[list[dict], int]:
    """Убрать из очереди получателей без id, которых могла обработать старая запись. ЧИСТАЯ.

    Порядок своего списка не меняется между прогонами, поэтому обработанные
    получатели без id — это первые из них по списку. `done` — оценка сверху
    числа попыток отправки до исправления: пропускаем столько первых таких
    получателей (лишний пропуск — недоставка, недостача — повторная ЛС, и
    из двух ошибок выбрана первая). Для аудитории, порядок которой между
    прогонами не гарантирован (сегмент контактов), — `skip_all`.
    """
    kept: list[dict] = []
    skipped = 0
    budget = max(0, int(done or 0))
    for t in targets:
        if int(t.get("user_id") or 0) <= 0 and (skip_all or skipped < budget):
            skipped += 1
            continue
        kept.append(t)
    return kept, skipped


async def legacy_username_done(pool, campaign: dict) -> int | None:
    """Сколько получателей без id могла обработать запись до schema_v539.

    None — следа старой записи у кампании нет. Иначе — оценка сверху: число
    попыток ЛС в операциях кампании (по строке на попытку в operation_audit)
    и не меньше суммы её счётчиков. Считается один раз и сохраняется в
    params кампании: следующие прогоны добавят свои попытки, и пересчёт
    выдал бы уже не старое число.
    """
    import json as _json

    campaign_id = int(campaign["id"])
    has_legacy = await pool.fetchval(
        "SELECT EXISTS(SELECT 1 FROM dm_campaign_log WHERE campaign_id=$1 "
        "AND tg_user_id=0 AND username IS NULL)", campaign_id)
    if not has_legacy:
        return None
    params = campaign.get("params") or {}
    if isinstance(params, str):
        try:
            params = _json.loads(params)
        except (TypeError, ValueError):
            params = {}
    if isinstance(params, dict) and LEGACY_USERNAME_KEY in params:
        try:
            return max(0, int(params[LEGACY_USERNAME_KEY]))
        except (TypeError, ValueError):
            pass
    attempts = int(await pool.fetchval(
        "SELECT count(*) FROM operation_audit a WHERE a.action='dm' "
        "AND a.operation_id IN (SELECT q.id FROM operation_queue q "
        " WHERE q.owner_id=$1 AND q.op_type='dm_campaign' "
        " AND q.params->>'campaign_id'=$2)",
        int(campaign["owner_id"]), str(campaign_id)) or 0)
    # Пропуски ('skip') счётчики кампании не ведут — их добираем из журнала.
    skips = int(await pool.fetchval(
        "SELECT count(*) FROM dm_campaign_log WHERE campaign_id=$1 "
        "AND tg_user_id=0 AND username IS NULL AND status='skip'", campaign_id) or 0)
    floor = (int(campaign.get("sent_count") or 0)
             + int(campaign.get("fail_count") or 0) + skips)
    done = max(attempts, floor)
    await pool.execute(
        "UPDATE dm_campaigns SET params = COALESCE(params, '{}'::jsonb) "
        "|| jsonb_build_object($2::text, $3::int) WHERE id=$1",
        campaign_id, LEGACY_USERNAME_KEY, done)
    return done


def _reliability_metric(name: str, value: float = 1.0, **labels) -> None:
    """Счётчик механизма надёжности. Никогда не бросает и ничего не ждёт.

    Такой же, как в исполнителе операций: сбой защитной записи виден на
    графике, а не только в логах, которые читают после жалобы владельца.
    """
    try:
        from services import metrics as _m

        _m.inc(name, {k: str(v) for k, v in labels.items() if v is not None}, value)
    except Exception:
        pass


def log_username(username: str | None) -> str | None:
    """@username получателя в том виде, в каком его хранит журнал кампании.

    Без «@» и пробелов, регистр как в списке (дедуп сравнивает lower()).
    Пусто — None: получатель с числовым id адресуется по id.
    """
    u = (username or "").strip().lstrip("@").strip()
    return u or None


# «Та же цель» в журнале кампании (условие в _unmark/_settle, литералом —
# без склейки строк SQL): получатель с id — по id; получатель без id (только
# @username из своего списка) — по username без учёта регистра. Параметры:
# $2 — tg_user_id, $3 — username. Получатель без id и без username в журнал
# не попадает (_get_targets отсекает его раньше).


async def _insert_dm_outcome(pool, campaign_id: int, acc_id, user_id: int,
                             username: str | None, status: str,
                             error_msg: str = "") -> None:
    """Строка исхода цели, который НЕ ограничивает следующий прогон.

    Одна форма записи для всех путей, чтобы username не терялся ни на одном:
    именно потерянный username и свёл получателей из списка в «Пользователь 0».
    """
    await pool.execute(
        "INSERT INTO dm_campaign_log(campaign_id, account_id, tg_user_id, username, status, error_msg) "
        "VALUES ($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING",
        campaign_id, acc_id, user_id, log_username(username), status,
        (error_msg or "")[:200],
    )


async def _premark_dm_target(pool, campaign_id: int, acc_id, user_id: int,
                             username: str | None = None,
                             variant: int | None = None) -> bool:
    """Пометить цель в журнале ДО отправки ЛС.

    Строка «отправлено» писалась ПОСЛЕ ответа Telegram, и между доставленным
    сообщением и записью было окно. Пауза между целями 2–4с, SIGTERM на
    деплое приходит в это окно штатно (пуш в рабочую ветку уезжает в прод), и
    следующий прогон кампании писал тому же человеку ВТОРОЕ такое же
    сообщение. Повторная ЛС от незнакомого аккаунта — первая причина жалобы
    на спам, то есть бан аккаунта. Тот же выбор уже сделан для инвайта
    (`_premark_invite_targets` в исполнителе операций): метка ставится до
    необратимого действия, а с тех, кого Telegram не рассматривал, снимается
    по ответу (`_unmark_dm_target`).

    Цена обрыва теперь в другую сторону: одна цель может остаться помеченной,
    не получив сообщения. Для ЛС это дешевле дубля — ровно тот же выбор, что
    и у остальных необратимых действий.

    Частичные уникальные индексы (только status='sent', schema_v539) делают
    повторную метку безвредной: по id для получателя с id и по @username для
    получателя, у которого в списке есть только @username (tg_user_id=0).
    Раньше ключом был один tg_user_id, и все такие получатели делили одну
    строку «Пользователь 0» — журнал не знал, кому уже написали.

    False — метка не подтверждена, и тогда ЛС не отправляется: дедуп
    необратимого действия пишется ДО действия и является его ценой.
    """
    for _attempt in (1, 2):
        try:
            await pool.execute(
                "INSERT INTO dm_campaign_log(campaign_id, account_id, tg_user_id, "
                "username, status, variant) "
                "VALUES ($1,$2,$3,$4,'sent',$5) ON CONFLICT DO NOTHING",
                campaign_id, acc_id, user_id, log_username(username), variant,
            )
            return True
        except asyncio.CancelledError:
            _note_write_cancelled(
                "dm_dedup", f"[campaign={campaign_id} target={user_id}]",
                "предзапись цели потеряна; сообщение не ушло, но следующий "
                "прогон увидит цель неотправленной")
            raise
        except Exception as e:
            if _attempt == 1:
                await asyncio.sleep(0.5)
                continue
            log.error(
                "dm dedup: ПРЕДЗАПИСЬ НЕ УДАЛАСЬ campaign=%s target=%s (%s) — "
                "сообщение не отправляем, иначе следующий прогон мог бы "
                "написать этому человеку второй раз",
                campaign_id, user_id, str(e)[:120])
            _reliability_metric("infragram_dm_dedup_write_failures_total",
                                op_type="dm_campaign")
    return False


async def _unmark_dm_target(pool, campaign_id: int, user_id: int,
                            username: str | None = None) -> None:
    """Снять метку с цели, которую Telegram не рассматривал.

    Флуд-пауза, мёртвая сессия, флаг спама на аккаунте, сетевой сбой — это
    отказ НАШЕЙ стороны, человек сообщения не получил. Метка, оставшаяся на
    такой цели, вычла бы её из кампании навсегда: сообщение не придёт никогда,
    и владелец об этом не узнает.
    """
    try:
        await pool.execute(
            "DELETE FROM dm_campaign_log "
            " WHERE campaign_id=$1 AND status='sent' AND tg_user_id=$2 "
            " AND ($2::bigint <> 0 OR lower(username)=lower($3::text))",
            campaign_id, user_id, log_username(username),
        )
    except asyncio.CancelledError:
        _note_write_cancelled(
            "dm_unmark", f"[campaign={campaign_id} target={user_id}]",
            "метка с неотправленной цели не снята — этот человек выпал из "
            "кампании")
        raise
    except Exception as e:
        log.error(
            "dm dedup: метка с неотправленной цели НЕ снялась campaign=%s "
            "target=%s (%s) — этот человек выпал из кампании",
            campaign_id, user_id, str(e)[:120])
        _reliability_metric("infragram_dm_unmark_failures_total",
                            op_type="dm_campaign")


async def _settle_dm_target(pool, campaign_id: int, acc_id, user_id: int,
                            status: str, error_msg: str = "",
                            username: str | None = None) -> None:
    """Перевести предзапись в реальный исход (не 'sent') одним запросом.

    Цель, которую Telegram рассмотрел и отказал окончательно (закрытая личка,
    удалённый аккаунт), повторять незачем — она остаётся вычтенной из
    кампании. Но в журнале она обязана стоять своим статусом: иначе экраны
    кампании показали бы владельцу отправку, которой не было.
    """
    try:
        _res = await pool.execute(
            "UPDATE dm_campaign_log SET status=$4, error_msg=$5 "
            " WHERE campaign_id=$1 AND status='sent' AND tg_user_id=$2 "
            " AND ($2::bigint <> 0 OR lower(username)=lower($3::text))",
            campaign_id, user_id, log_username(username), status,
            (error_msg or "")[:200],
        )
        if isinstance(_res, str) and _res.strip().endswith(" 0"):
            # Предзаписи не было (потеряна, или это строка прошлых прогонов) —
            # пишем исход обычной вставкой, как до появления предзаписи.
            await _insert_dm_outcome(pool, campaign_id, acc_id, user_id,
                                     username, status, error_msg)
    except asyncio.CancelledError:
        _note_write_cancelled(
            "dm_settle", f"[campaign={campaign_id} target={user_id}]",
            "исход цели не записан — экраны кампании покажут отправку, "
            "которой не было")
        raise
    except Exception as e:
        log.error("dm dedup: исход цели не записался campaign=%s target=%s "
                  "status=%s (%s)", campaign_id, user_id, status, str(e)[:120])
        _reliability_metric("infragram_dm_settle_write_failures_total",
                            op_type="dm_campaign")


async def run_campaign(
    pool: asyncpg.Pool,
    bot: Bot,
    campaign_id: int,
    op_id: int | None = None,
) -> str | None:
    """Запустить или продолжить DM-кампанию. Вызывается из operation_queue.

    Возвращает CAMPAIGN_DAILY_CAP / CAMPAIGN_LIMIT_UNREADABLE, когда кампания
    встала САМА и должна продолжиться без владельца; иначе None."""
    campaign = await pool.fetchrow(
        "SELECT * FROM dm_campaigns WHERE id=$1", campaign_id
    )
    if not campaign:
        log.error("dm_engine: campaign %d not found", campaign_id)
        return

    campaign = dict(campaign)
    owner_id = campaign["owner_id"]

    # Пометить как running
    await pool.execute(
        "UPDATE dm_campaigns SET status='running', started_at=COALESCE(started_at, now()) WHERE id=$1",
        campaign_id,
    )

    async def _fail(reason: str, hint: str = "") -> None:
        """Пометить кампанию упавшей И СКАЗАТЬ, почему.

        Раньше все три пути отказа молча ставили status='failed': пользователь
        видел в списке «ошибка» без единого слова причины и не мог понять, чинить
        ему аккаунты, аудиторию или сегмент.
        """
        await pool.execute(
            "UPDATE dm_campaigns SET status='failed' WHERE id=$1", campaign_id
        )
        try:
            from database import db as _db

            await _db.notify_if_enabled(
                pool, bot, owner_id, "op_complete",
                f"⚠️ <b>DM «{campaign.get('name') or campaign_id}» не запущена</b>\n\n"
                f"{reason}" + (f"\n\n💡 {hint}" if hint else ""),
                dedup_key=f"dm-fail:{campaign_id}",
            )
        except Exception:
            log_exc_swallow(log, "dm_engine: failure notification failed")

    try:
        from services.flood_engine import get_active_accounts

        accounts = await get_active_accounts(pool, owner_id)
    except Exception:
        log.exception(
            "dm_engine: get_active_accounts failed for campaign %d", campaign_id
        )
        await _fail("Не удалось получить список аккаунтов для отправки.",
                    "Попробуйте запустить кампанию ещё раз.")
        return

    # Назначенные отправители (params.account_ids): кампания пишет ТОЛЬКО с
    # них — с тех аккаунтов флота, которые владелец выбрал для этой рассылки. Пустой список — весь живой флот, как раньше.
    _only = _assigned_accounts(campaign.get("params"))
    if _only:
        accounts = [a for a in (accounts or []) if int(a["id"]) in _only]
        if not accounts:
            await _fail("Выбранные для рассылки аккаунты сейчас недоступны.",
                        "Проверьте их в разделе «Аккаунты» или выберите другие.")
            return

    if not accounts:
        log.error(
            "dm_engine: no active accounts for campaign %d owner=%d",
            campaign_id,
            owner_id,
        )
        await _fail("Нет активных аккаунтов для отправки ЛС.",
                    "Подключите аккаунт или снимите с них паузу/кулдаун.")
        return

    try:
        targets = await _get_targets(pool, campaign)
    except Exception as _texc:
        log.exception("dm_engine: _get_targets failed for campaign %d", campaign_id)
        await _fail(f"Не удалось собрать аудиторию: {str(_texc)[:150]}",
                    "Проверьте выбранную аудиторию — она могла быть удалена.")
        return

    # Реестр «не писать»: тот, кто явно просил больше не писать, не должен
    # получить НИ ОДНУ следующую кампанию. Читаем строго: пустой набор на сбое
    # означал бы «никто не отказывался», и кампания ушла бы тем, кто прямо
    # просил не писать. Отказ поднимается до исполнителя операции, тот ставит
    # обычный повтор — кампания уйдёт позже и уже с фильтром.
    opt_out_removed = 0
    try:
        from services import contact_opt_out as _coo

        _opted = await _coo.load_opted_out(pool, owner_id, strict=True)
        if _opted:
            targets, opt_out_removed = filter_opted_out(targets, _opted)
            if opt_out_removed:
                log.info(
                    "dm_engine campaign=%d: отфильтровано %d получателей из реестра «не писать»",
                    campaign_id, opt_out_removed,
                )
    except _coo_mod.OptOutUnreadable:
        raise      # без реестра рассылать нельзя (см. выше)
    except Exception:
        log_exc_swallow(log, "dm_engine: opt-out filter failed")

    # Уже обработанные в ПРОШЛЫХ прогонах (возобновление/повтор): _get_targets
    # отдаёт только НЕотправленных, поэтому прогресс обязан считаться от
    # кумулятива, иначе возобновлённая кампания показывает «0/осталось» и
    # выглядит как начатая заново — жалоба владельца «упавшая операция не
    # продолжается, а начинается заново». Сами отправки при этом не дублируются
    # (цели из dm_campaign_log исключены), чинится именно прогресс.
    #
    # Цель считается по своему ключу: id, а у получателя без id — @username.
    # Строки старой записи (tg_user_id=0 без username) сюда не входят: кому
    # они принадлежат, журнал не знает — их учитывает пропуск ниже.
    already_done = int(await pool.fetchval(
        "SELECT count(DISTINCT CASE WHEN tg_user_id<>0 THEN tg_user_id::text "
        "ELSE '@' || lower(username) END) FROM dm_campaign_log "
        "WHERE campaign_id=$1 AND status IN ('sent','blocked','skip','unconfirmed')",
        campaign_id,
    ) or 0)
    # Кампания, начатая до исправления журнала (schema_v539): её получатели
    # без id записаны одной строкой «0», и кому из них уже написали, журнал
    # не знает. Писать им снова нельзя — повторная ЛС от незнакомого аккаунта
    # первая причина жалобы на спам. Пропускаем столько первых таких
    # получателей, сколько попыток отправки было (оценка сверху).
    legacy_skipped = 0
    _legacy = await legacy_username_done(pool, campaign)
    if _legacy is not None:
        targets, legacy_skipped = apply_legacy_username_skip(
            targets, _legacy, skip_all=campaign["target_type"] != "import_list")
        if legacy_skipped:
            log.warning(
                "dm_engine campaign=%d: %d получателей без id пропущены — журнал "
                "до исправления не сохранил, кому из них уже написали",
                campaign_id, legacy_skipped)
    already_done += legacy_skipped
    total = already_done + len(targets)
    # total_targets — полная аудитория кампании; на возобновлении НЕ ужимаем её
    # до остатка (GREATEST), иначе «2800» превратилось бы в «остаток».
    await pool.execute(
        "UPDATE dm_campaigns SET total_targets=GREATEST(COALESCE(total_targets,0),$1) WHERE id=$2",
        total, campaign_id,
    )
    if op_id and total:
        try:
            await pool.execute(
                "UPDATE operation_queue SET total_items=GREATEST(COALESCE(total_items,0),$1) "
                "WHERE id=$2", total, op_id
            )
        except Exception as _e:
            log.warning("dm_engine: failed to set total_items for op=%s: %s", op_id, _e)

    if not targets:
        await pool.execute(
            "UPDATE dm_campaigns SET status='done', finished_at=now() WHERE id=$1",
            campaign_id,
        )
        # Пустая аудитория без объяснения выглядит как поломка. Если её обнулил
        # реестр отказов — говорим об этом прямо, иначе пользователь будет
        # перезапускать кампанию и гадать, почему «0 отправлено».
        try:
            from database import db as _db

            _why = (
                f"\n\n🚫 Все {opt_out_removed} получателей в реестре «не писать»."
                if opt_out_removed else
                "\n\nВ выбранной аудитории нет новых получателей "
                "(всем уже отправляли или список пуст)."
            )
            await _db.notify_if_enabled(
                pool, bot, owner_id, "op_complete",
                f"📨 <b>DM «{campaign['name']}»</b> — отправлять некому{_why}",
                dedup_key=f"dm-empty:{campaign_id}",
            )
        except Exception:
            log_exc_swallow(log, "dm_engine: empty-audience notification failed")
        return

    template = campaign["text_template"]
    # Brand injection for free-tier users (plain text — DMs don't use HTML parse_mode)
    try:
        from services import brand_injection as _bi
        if await _bi.is_user_free_tier(pool, owner_id):
            template = _bi.add_promo(template, html=False, context="dm")
    except Exception as e:
        log_exc_swallow(log, "run_campaign: import")

    # A/B-варианты текста (services/dm_variants.py). Один текст — список из
    # одного элемента, и кампания ведёт себя ровно как прежде.
    from services import dm_variants as _dv
    _texts = _dv.texts(template, campaign.get("params") or {}) or [template]
    # Победителя A/B владелец может «оставить» одной кнопкой: тексты при этом
    # не переписываются, меняется только номер, которым пишут всем — иначе
    # номера в журнале поменяли бы смысл и отчёт смешал бы старый B с новым A.
    _forced = _dv.forced(campaign.get("params") or {}, len(_texts))

    _delay_min, _delay_max = _DELAYS_BY_TARGET_TYPE.get(
        campaign.get("target_type", ""), _DEFAULT_DELAY_RANGE
    )
    # Пользовательский темп (params.pace): slow безопаснее, fast быстрее (риск),
    # max — максимально быстро (минимум пауз; предохранители флуда/карантина/
    # губернатора по-прежнему тормозят).
    _cp = campaign.get("params") or {}
    if isinstance(_cp, str):
        try:
            import json as _json
            _cp = _json.loads(_cp)
        except Exception:
            log.debug('campaign params parse error')
            _cp = {}
    # Чем заменить {name}, если у получателя нет ни имени, ни ника.
    _name_fallback = (_cp or {}).get("name_fallback") or None
    # Тихие часы включены по умолчанию: ночная рассылка живым людям — это и
    # низкий отклик, и жалобы на спам. Отключается явным quiet_hours=false.
    _quiet_hours = (_cp or {}).get("quiet_hours", True) is not False
    _media_url = (_cp or {}).get("media_url") or None
    # Массовая рассылка с медиа: скачиваем файл ОДИН раз, дальше уникализируем под
    # каждого получателя (анти-детект — иначе у всех одинаковый серверный хэш).
    # Скачивание не удалось → откат на прежний путь (Telethon качает URL сам).
    _media_bytes: bytes | None = None
    _media_filename: str | None = None
    if _media_url:
        try:
            _media_bytes, _media_filename = await _download_media(_media_url)
        except Exception as _mexc:  # noqa: BLE001 — не срываем кампанию из-за медиа
            log_exc_swallow(log, f"dm_engine: медиа не скачано ({_mexc}), шлём по URL")
            _media_bytes = None
    try:
        _pace = (_cp or {}).get("pace")
        if _pace == "auto":
            # «Авто»: темп из состояния ВСЕГО флота за сегодня (flood_engine),
            # а не три числа, выбранные вслепую. Паритет с масс-инвайтом: Telegram
            # смотрит на аккаунты как на группу, флуд у одного тормозит всех.
            # «Авто» не имеет права быть опаснее обычного — при сбое расчёта normal.
            try:
                from services.flood_engine import auto_strategy
                _st = await auto_strategy(pool, owner_id)
                _pace_mult = float(_st.get("pace_mult") or 1.0)
                log.info("dm_engine campaign=%s: авто-темп ×%.2f (%s)",
                         campaign_id, _pace_mult, _st.get("reason") or "")
            except Exception:
                log.debug("dm_engine: auto strategy unavailable campaign=%s", campaign_id)
                _pace_mult = 1.0
            _delay_min *= _pace_mult
            _delay_max *= _pace_mult
        else:
            # Те же множители, по которым UI считает срок кампании, — иначе
            # экран обещал бы одно, а движок выдерживал другое.
            _pace_mult = _PACE_MULTIPLIERS.get(_pace)
            if _pace_mult:
                _delay_min *= _pace_mult
                _delay_max *= _pace_mult
    except Exception as e:
        log.warning('dm_engine: pace_multiplier load failed: %s', e)

    # Лимит отправок на аккаунт В ДЕНЬ (params.per_account_daily). Есть ВСЕГДА
    # (см. effective_daily_cap): не заданный владельцем — безопасный дефолт.
    # Считаем честно: префиллим уже отправленное сегодня по всем путям ЛС
    # владельца, дальше доучитываем в этом прогоне. Аккаунт, достигший лимита,
    # выбывает из ротации — ключевая защита аккаунтов от массовой рассылки.
    # Лимит у КАЖДОГО аккаунта свой (dm_caps_for): явный лимит владельца —
    # общий, без него — по возрасту, профилю и истории ЛС аккаунта за неделю.
    _per_acc_cap = await dm_caps_for(
        pool, owner_id, [a["id"] for a in accounts],
        (_cp or {}).get("per_account_daily"))
    try:
        _sent_by_acc: dict[int, int] = await dm_sent_today(pool, owner_id)
    except DailyCountUnreadable:
        # Без счёта за сегодня лимит перестаёт существовать: кампания встаёт
        # на паузу, исполнитель вернёт операцию в очередь ненадолго.
        await pool.execute(
            "UPDATE dm_campaigns SET status='paused' WHERE id=$1", campaign_id)
        return CAMPAIGN_LIMIT_UNREADABLE

    acc_cycle = list(accounts)
    # Риск-пульс (Волна S/1B + M, fail-open): DM с флагнутого аккаунта = быстрый бан.
    # Отсеиваем карантинные; если фильтр опустошает — НЕ обнуляем (лучше рискнуть).
    try:
        from services import infra_memory as _im
        # ОДИН запрос на весь список: поштучно это был round-trip на аккаунт
        # перед кампанией, а под fail-open запрос, упёршийся в таймаут,
        # читался как «аккаунт чист» — гейт отключал себя на большом флоте.
        _quar = await _im.quarantined_accounts(pool, [_a["id"] for _a in acc_cycle])
        _kept = [_a for _a in acc_cycle if int(_a["id"]) not in _quar]
        if _only and not _kept:
            # Выбранные аккаунты все в карантине. Во «весь флот» правило
            # «лучше рискнуть» терпимо, а здесь это значило бы писать людям с
            # флагнутого аккаунта, которому они доверяют, — ждём до завтра.
            await pool.execute(
                "UPDATE dm_campaigns SET status='paused' WHERE id=$1", campaign_id)
            return CAMPAIGN_DAILY_CAP
        if _kept and len(_kept) != len(acc_cycle):
            log.info("dm_engine campaign=%s: пропущено %d аккаунтов в карантине",
                     campaign_id, len(acc_cycle) - len(_kept))
            acc_cycle = _kept
    except Exception:
        log_exc_swallow(log, "dm_engine: quarantine filter failed")
    # Радар жалоб (schema_v399): отводим аккаунты с высокой долей блоков за
    # сутки ДО бана. Карантин — по факту ограничения, радар — по следу жалоб.
    try:
        from services import complaint_radar, fleet_governor as _fg
        if await _fg.radar_enabled(pool, owner_id) and acc_cycle:
            _rest = await complaint_radar.accounts_to_rest(
                pool, owner_id, [_a["id"] for _a in acc_cycle])
            if _rest:
                _kept2 = [_a for _a in acc_cycle if int(_a["id"]) not in _rest]
                if _kept2 and len(_kept2) != len(acc_cycle):
                    log.info("dm_engine campaign=%s: радар жалоб отвёл %d аккаунтов",
                             campaign_id, len(acc_cycle) - len(_kept2))
                    acc_cycle = _kept2
                elif not _kept2:
                    log.warning("dm_engine campaign=%s: радар жалоб отвёл весь флот",
                                campaign_id)
                    if _only:
                        # Выбранные аккаунты радар отвёл на отдых — не пишем с них.
                        await pool.execute(
                            "UPDATE dm_campaigns SET status='paused' WHERE id=$1",
                            campaign_id)
                        return CAMPAIGN_DAILY_CAP
    except Exception:
        log_exc_swallow(log, "dm_engine: complaint radar filter failed")
    # Тёплые пути (schema_v400): первый контакт — с аккаунта, у которого есть
    # общий чат с целями (он собрал их парсером, значит co-member). Ставим его
    # первым в ротацию, чтобы ценные первые цели получили контакт от «своего».
    try:
        from services import warm_paths, fleet_governor as _fg
        if await _fg.warm_paths_enabled(pool, owner_id) and len(acc_cycle) > 1:
            _warm = await warm_paths.warm_accounts(
                pool, owner_id, [_a["id"] for _a in acc_cycle],
                campaign.get("target_type"), campaign.get("target_id"))
            if _warm:
                acc_cycle = warm_paths.order_warm_first(acc_cycle, _warm)
                log.info("dm_engine campaign=%s: тёплые пути — %d аккаунтов с общим "
                         "чатом в начало ротации", campaign_id, len(_warm))
    except Exception:
        log_exc_swallow(log, "dm_engine: warm paths ordering failed")
    # Поведенческая маскировка (schema_v401): аккаунт, у которого за неделю
    # только рассылка и ноль органики, — чистый спам-профиль. Двигаем его в
    # конец ротации, чтобы рассылка шла прежде всего с прикрытых, а засвеченные
    # успевали набрать прогрев. Хвост, а не отвод: совсем лишать работы нельзя.
    try:
        from services import behavioral_camouflage as _bc, fleet_governor as _fg2
        if await _fg2.camouflage_enabled(pool, owner_id) and len(acc_cycle) > 1:
            _exp = await _bc.exposed_accounts(
                pool, owner_id, [_a["id"] for _a in acc_cycle])
            # Не двигаем в конец ВЕСЬ флот: если засвечены все, двигать некого.
            if _exp and len(_exp) < len(acc_cycle):
                acc_cycle = _bc.order_covered_first(acc_cycle, _exp)
                log.info("dm_engine campaign=%s: маскировка — %d засвеченных "
                         "аккаунтов в конец ротации", campaign_id, len(_exp))
    except Exception:
        log_exc_swallow(log, "dm_engine: behavioral camouflage ordering failed")
    # Ночь у ПОЛУЧАТЕЛЯ. Тихие часы выше считаются по гео аккаунта-отправителя:
    # для адресата в другом поясе это ничего не значит, а сообщение в три ночи
    # по его часам — это отписка и жалоба, а не продажа. Своё время человек
    # показал сам, когда писал нам (services/peer_night.py). Хвост, а не отвод:
    # выбрасывать его из рассылки мы не вправе, а пока очередь дойдёт до
    # хвоста, у него может уже настать утро.
    _night_n = 0
    if _quiet_hours:
        try:
            from services import peer_night as _pn
            _ids = [int(t.get("user_id") or 0) for t in targets]
            _night = {k for k, v in (await _pn.night_for(
                pool, owner_id, _ids)).items() if v}
            if _night and len(_night) < len(targets):
                targets = _pn.order_awake_first(targets, _night)
                _night_n = len(_night)
                log.info("dm_engine campaign=%s: ночь у получателя — %d целей "
                         "в конец очереди", campaign_id, _night_n)
        except Exception:
            log_exc_swallow(log, "dm_engine: ночь получателей не посчитана")
    acc_idx = 0
    sent = 0
    failed = 0
    # Цели, которым не поставилась метка дедупа: сообщение им не отправлялось,
    # и в этом прогоне они не обработаны. Не 'failed': следующий прогон возьмёт
    # их снова (в журнале их нет), а счёт неудач кампании иначе врал бы в обе
    # стороны — сначала посчитал бы их навсегда провалившимися, потом ещё раз
    # при повторе. Их подберёт учёт необработанных в конце прогона.
    deferred = 0
    # Прогресс кампании — ОДНО живое уведомление (live_key, schema_v388), а не
    # сообщение на каждую веху. Вехи 25/50/75% были тем же спамом, на который
    # жаловался владелец по операциям: три сообщения об одном деле. Шлём не
    # чаще раза в 30 с и только когда процент сдвинулся — правка сообщения
    # дешёвая, но вхолостую её делать незачем.
    _live_pct = -1
    _live_at = 0.0

    # Журнал ОПЕРАЦИИ — по строке на каждую цель, с аккаунтом-отправителем.
    # Кампания писала только свой журнал (dm_campaign_log), а экран операции
    # читает operation_log: у операции рассылки было «по журналу завершено 0»,
    # пустые «Цели» и «Исполнители» при четырёх отправленных сообщениях.
    # Это отчёт, а не дверь от дублей (дверь — предзапись в журнале
    # кампании), поэтому сбой записи рассылку не останавливает.
    _journal_step = already_done

    async def _journal(tgt: dict, acc_id, kind: str, error: str = "") -> None:
        nonlocal _journal_step
        if not op_id:
            return
        _journal_step += 1
        # Громкий писатель журнала (повтор, затем log.error и счётчик), как у
        # остальных исполнителей со своим журналом: пропавшая строка видна на
        # графике, а не только в логе.
        from services import op_worker as _ow
        await _ow._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
            "VALUES($1,$2,$3,$4,$5,$6,$7)",
            *dm_journal_row(int(op_id), _journal_step, tgt.get("user_id"),
                            tgt.get("username"), kind, acc_id, error),
            log_ctx=f"[dm_campaign op={op_id} campaign={campaign_id}]",
            where="dm_campaign")

    for target in targets:
        # target is a dict: {user_id: int, username: str | None}
        user_id: int = target["user_id"]
        username: str | None = target.get("username")

        # Проверить не отменена ли кампания (из UI кампаний → status='paused')
        current = await pool.fetchrow(
            "SELECT status FROM dm_campaigns WHERE id=$1", campaign_id
        )
        if current is None:
            # Кампанию удалили прямо во время рассылки. Прежняя проверка
            # (`if current and ...`) на отсутствие строки не реагировала: цикл
            # шёл дальше и отправлял ЛС РЕАЛЬНЫМ ЛЮДЯМ по удалённой кампании,
            # пока не падал на FK-вставке в журнал. Удаление — однозначное
            # намерение остановить, останавливаемся немедленно.
            log.info("dm_engine: campaign %d удалена во время рассылки — стоп", campaign_id)
            return
        if current["status"] == "paused":
            log.info("dm_engine: campaign %d paused", campaign_id)
            return

        # Реагировать на отмену операции из очереди (operation_queue.status='cancelled').
        # Без этого «Отмена» во вью операций не останавливала рассылку — DM продолжали
        # уходить до конца, хотя пользователь её отменил.
        if op_id:
            op_row = await pool.fetchrow(
                "SELECT status FROM operation_queue WHERE id=$1", op_id
            )
            # Общая дверь: ОТСУТСТВИЕ строки — тоже «стоп». Условие
            # `op_row and ...` удалённую операцию не замечало, и кампания
            # продолжала писать РЕАЛЬНЫМ людям по операции, которой уже нет —
            # ровно то, что строкой выше уже учтено для удалённой кампании.
            if op_status.stop_requested(op_row):
                log.info(
                    "dm_engine: operation %s отменена или удалена → "
                    "останавливаю кампанию %d",
                    op_id, campaign_id,
                )
                await pool.execute(
                    "UPDATE dm_campaigns SET status='paused' WHERE id=$1", campaign_id
                )
                return

        # Выбираем следующий аккаунт, пропуская достигших дневного лимита.
        # Тихие часы: не пишем живым людям среди ночи. Берём только аккаунты,
        # у которых сейчас не локальная ночь (страна прокси); если ночь у всех —
        # ждём, а не шлём. Ожидание дробим по минуте, чтобы пауза и отмена
        # кампании продолжали работать, а не блокировались до утра.
        _pool_now = acc_cycle
        if _quiet_hours:
            _awake = accounts_awake(acc_cycle)
            _slept = 0
            while not _awake and acc_cycle:
                if _slept == 0:
                    log.info("dm_engine campaign=%d: у всех аккаунтов ночь — ждём утра",
                             campaign_id)
                await _guarded_sleep(op_id, 60, pool=pool)
                _slept += 60
                _cur = await pool.fetchrow(
                    "SELECT status FROM dm_campaigns WHERE id=$1", campaign_id)
                # Кампанию могли удалить прямо во время ночного ожидания —
                # это такое же «стоп», как пауза (см. проверку в начале цикла).
                if _cur is None or _cur["status"] == "paused":
                    log.info("dm_engine: campaign %d остановлена во время "
                             "ночного ожидания", campaign_id)
                    return
                if op_id:
                    _oq = await pool.fetchrow(
                        "SELECT status FROM operation_queue WHERE id=$1", op_id)
                    if op_status.stop_requested(_oq):
                        await pool.execute(
                            "UPDATE dm_campaigns SET status='paused' WHERE id=$1", campaign_id)
                        return
                if _slept >= _QUIET_MAX_WAIT_S:
                    # Предохранитель: гео у всех могло оказаться кривым — лучше
                    # продолжить, чем встать навсегда.
                    log.warning("dm_engine campaign=%d: ночное ожидание превысило предел — продолжаем",
                                campaign_id)
                    break
                _awake = accounts_awake(acc_cycle)
            if _awake:
                _pool_now = _awake

        acc, acc_idx = pick_account_under_cap(_pool_now, acc_idx, _sent_by_acc, _per_acc_cap)
        if acc is None:
            # Все аккаунты исчерпали дневной лимит — пауза до следующего дня
            # (кампания возобновляема). Не failed: это штатная защита, не ошибка.
            log.info(
                "dm_engine: все аккаунты достигли дневного лимита (%s) — пауза кампании %d",
                _per_acc_cap, campaign_id,
            )
            await pool.execute(
                "UPDATE dm_campaigns SET status='paused' WHERE id=$1", campaign_id
            )
            # Пауза дневного лимита — НЕ пауза владельца: исполнитель отложит
            # ту же операцию до следующих суток, и кампания продолжится сама.
            # Раньше здесь был голый return, и кампания стояла, пока владелец
            # не нажмёт «Продолжить», хотя комментарий обещал «до завтра».
            return CAMPAIGN_DAILY_CAP

        # Персонализация ДО spintax: иначе spintax-движок увидит `{name}` как
        # группу из одного варианта и подставит голое слово «name».
        # Кому какой вариант — по остатку от id, а не случайно: при
        # перезапуске человек получит тот же текст, а не второе письмо.
        _vi = _forced if _forced is not None else _dv.pick(user_id, len(_texts))
        _vlog = _vi if len(_texts) > 1 else None
        text = expand_spintax(personalize(_texts[_vi], target, _name_fallback))
        # Метка ДО отправки: см. _premark_dm_target. Не подтвердилась — ЛС не
        # уходит, и человек остаётся в кампании: он получит сообщение в
        # следующем прогоне, а не два сообщения.
        if not await _premark_dm_target(pool, campaign_id, acc["id"], user_id,
                                        username, _vlog):
            deferred += 1
            # Пауза: при недоступной базе цикл иначе прошёл бы всю аудиторию
            # вплотную, добивая её же запросами.
            await _guarded_sleep(op_id, 1.0, pool=pool)
            continue
        t0_dm = time.monotonic()
        result = await send_dm(
            acc["session_str"], user_id, text, _acc=acc, username=username,
            media_url=_media_url, media_bytes=_media_bytes,
            media_filename=_media_filename, uniquify_media=_media_bytes is not None,
        )
        status = result["status"]
        # Построчная запись ЛС — общий счёт «отправлено сегодня» для дневных
        # лимитов кампаний и разовых рассылок. Общий бюджет её не считает.
        try:
            from services import account_budget as _abudget
            await _abudget.record_actions(pool, owner_id, int(acc["id"]), "dm",
                                          result=str(status), operation_id=op_id)
        except Exception:
            log_exc_swallow(log, "dm_engine: budget record failed")

        if status == "sent":
            sent += 1
            _sent_by_acc[int(acc["id"])] = _sent_by_acc.get(int(acc["id"]), 0) + 1
            # Строка журнала уже стоит: её поставила предзапись ДО отправки
            # (_premark_dm_target). Повторная вставка была бы лишним
            # round-trip'ом на каждую цель и ничего бы не добавила.
            await pool.execute(
                "UPDATE dm_campaigns SET sent_count=sent_count+1 WHERE id=$1",
                campaign_id,
            )
            await _journal(target, acc["id"], "sent")
            infra_memory.record_account_op(
                acc["id"], "dm_campaign", True, duration_s=time.monotonic() - t0_dm
            )
        elif status == "flood":
            # Человек сообщения не получил — снимаем предзапись, иначе он
            # выпал бы из кампании навсегда.
            await _unmark_dm_target(pool, campaign_id, user_id, username)
            await _journal(target, acc["id"], "flood", result.get("error", ""))
            wait = result.get("wait") or _FLOOD_PAUSE
            log.info(
                "dm_engine: flood wait %ds acc=%d (campaign %d)",
                wait,
                acc["id"],
                campaign_id,
            )
            # Установить cooldown_until для аккаунта
            # Одна дверь на запись паузы: только продлевает (короткий флуд не
            # срезает суточную паузу за PeerFlood), повторяет попытку и шумит в
            # метрику, если запись всё же потеряна.
            await _flood_engine.apply_cooldown(
                pool, acc["id"], min(wait, 3600),
                reason="dm flood_wait", bump_flood_count=True)
            # Убрать аккаунт из цикла временно и подождать
            if wait <= 60:
                await _guarded_sleep(op_id, min(wait, 60), pool=pool)
            else:
                # Для долгих флуд-вейтов — убираем аккаунт из ротации, продолжаем другими
                acc_cycle_without = [a for a in acc_cycle if a["id"] != acc["id"]]
                if acc_cycle_without:
                    acc_cycle = acc_cycle_without
                    log.info(
                        "dm_engine: removed flooded acc %d from rotation, %d remaining",
                        acc["id"],
                        len(acc_cycle),
                    )
                else:
                    await _guarded_sleep(op_id, min(wait, 300), pool=pool)
            infra_memory.record_account_op(
                acc["id"], "dm_campaign", False, "flood_wait"
            )
            continue
        elif status in ("blocked", "peer_flood", "auth"):
            # Цель в любом случае не доставлена — фиксируем как failed.
            log.warning(
                "dm_engine: acc %d target %d status %s", acc["id"], user_id, status
            )
            failed += 1
            if status == "blocked":
                # Telegram цель рассмотрел и отказал окончательно: метка
                # остаётся, но переводится в свой статус.
                await _settle_dm_target(pool, campaign_id, acc["id"], user_id,
                                        status, result.get("error", ""), username)
            else:
                # peer_flood/auth — отказ НАШЕЙ стороны: цель обязана вернуться
                # в кампанию, поэтому метку снимаем, а исход пишем строкой,
                # которая следующий прогон не ограничивает.
                await _unmark_dm_target(pool, campaign_id, user_id, username)
                await _insert_dm_outcome(pool, campaign_id, acc["id"], user_id,
                                         username, status, result.get("error", ""))
            await pool.execute(
                "UPDATE dm_campaigns SET fail_count=fail_count+1 WHERE id=$1",
                campaign_id,
            )
            await _journal(target, acc["id"], status, result.get("error", ""))
            infra_memory.record_account_op(
                acc["id"], "dm_campaign", False, result.get("error", "")
            )

            if status == "blocked":
                # PER-TARGET (юзер заблокировал/запретил запись) — аккаунт ЗДОРОВ.
                # НЕ убираем его из ротации: раньше один недружелюбный таргет
                # выкидывал здоровый аккаунт из всей кампании. Идём дальше тем же пулом.
                pass
            else:
                # auth (сессия мертва) или peer_flood (аккаунт флагнут за спам) —
                # account-level: убираем аккаунт из ротации кампании.
                if status == "peer_flood":
                    # Длинный cooldown, чтобы СЛЕДУЮЩАЯ операция не добила флагнутый
                    # аккаунт (per-campaign удаления мало — флаг живёт на аккаунте).
                    await _flood_engine.apply_cooldown(
                        pool, acc["id"], _PEER_FLOOD_COOLDOWN,
                        reason="dm peer_flood", bump_flood_count=True)
                acc_cycle = [a for a in acc_cycle if a["id"] != acc["id"]]
                if not acc_cycle:
                    log.error(
                        "dm_engine: no more accounts for campaign %d, stopping", campaign_id
                    )
                    break  # Оставшиеся цели будут учтены после цикла
        elif status == "skip":
            # Пользователь заблокировал бота или деактивирован — не ошибка, пропускаем тихо
            log.debug(
                "dm_engine: user %d blocked/deactivated, skipping silently", user_id
            )
            # Цель рассмотрена и окончательно недоступна: предзапись
            # переводится в 'skip', повторять её не нужно.
            await _settle_dm_target(pool, campaign_id, acc["id"], user_id,
                                    "skip", result.get("error", ""), username)
            await _journal(target, acc["id"], "skip", result.get("error", ""))
            # Не считаем как fail — пользователь просто недоступен.
            # Применяем задержку, чтобы не спамить API при большом числе неактивных.
            if op_id:
                try:
                    await pool.execute(
                        "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
                        already_done + sent + failed,
                        op_id,
                    )
                except Exception as e:
                    log_exc_swallow(log, "run_campaign: update operation")
            await _guarded_sleep(op_id, random.uniform(_delay_min, _delay_max), pool=pool)
            continue
        elif status == "unconfirmed":
            # Таймаут: Telegram мог принять сообщение, а мог и нет. В отчёт
            # как доставленное не идёт, но и повторно этому человеку не пишем —
            # повторная ЛС от незнакомца хуже недоставленной.
            failed += 1
            await _settle_dm_target(pool, campaign_id, acc["id"], user_id,
                                    "unconfirmed",
                                    "доставка не подтверждена (таймаут): "
                                    + (result.get("error") or "")[:150], username)
            await _journal(target, acc["id"], "unconfirmed", result.get("error", ""))
            await pool.execute(
                "UPDATE dm_campaigns SET fail_count=fail_count+1 WHERE id=$1",
                campaign_id,
            )
            infra_memory.record_account_op(
                acc["id"], "dm_campaign", False, "timeout"
            )
        else:
            # retry — логируем как ошибку
            # Сообщение не доставлено: предзапись снимаем, иначе цель выпала
            # бы из кампании, так и не получив ЛС.
            await _unmark_dm_target(pool, campaign_id, user_id, username)
            failed += 1
            await _insert_dm_outcome(pool, campaign_id, acc["id"], user_id,
                                     username, status, result.get("error", ""))
            await _journal(target, acc["id"], status, result.get("error", ""))
            await pool.execute(
                "UPDATE dm_campaigns SET fail_count=fail_count+1 WHERE id=$1",
                campaign_id,
            )
            infra_memory.record_account_op(
                acc["id"], "dm_campaign", False, result.get("error", "")
            )

        # Sync done_items into operation_queue for progress bar in ops list.
        # Кумулятив (already_done + этот прогон): прогресс-бар продолжается с
        # того места, где прервался, а не стартует с нуля на возобновлении.
        if op_id:
            try:
                await pool.execute(
                    "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
                    already_done + sent + failed,
                    op_id,
                )
            except Exception as e:
                log_exc_swallow(log, "run_campaign: update operation")

        # Прогресс кампании: одна живая строка, обновляемая на месте.
        if total > 0:
            # Кумулятив, а не этот прогон: иначе на возобновлении проценты
            # считались бы заново.
            _done = already_done + sent + failed
            _pct = int(_done * 100 / total)
            _now_ts = time.time()
            if _pct != _live_pct and _now_ts - _live_at >= 30:
                _live_pct = _pct
                _live_at = _now_ts
                try:
                    from database import db as _db

                    await _db.notify_if_enabled(
                        pool,
                        bot,
                        owner_id,
                        "op_complete",
                        f"📨 <b>DM «{campaign['name']}»</b> — {_pct}%\n"
                        f"✅ {_done} из {total} обработано",
                        dedup_key=f"dm-progress:{campaign_id}",
                        live_key=f"dm-progress:{campaign_id}",
                    )
                except Exception:
                    log_exc_swallow(
                        log,
                        f"dm_engine: progress notification failed campaign={campaign.get('id')} owner={owner_id}",
                    )

        # «Живое поведение» между сообщениями: аккаунт иногда делает обычные
        # человеческие действия (онлайн, открыть диалоги, что-то прочитать), а не
        # только шлёт ЛС. Аккаунт, у которого в API только send_message, —
        # машина по СОСТАВУ вызовов, сколько ни разноси паузы. Тот же механизм,
        # что у инвайта (invite_behavior.humanize): read-only, best-effort,
        # никогда не роняет кампанию. Между сообщениями сессия свободна (send_dm
        # подключается и отключается сам) — временный клиент humanize не
        # конфликтует с мьютексом сессии.
        try:
            from services import invite_behavior
            await invite_behavior.humanize(acc)
        except Exception:
            log_exc_swallow(log, "dm_engine: humanize failed")

        # Humanized delay (per target-type range), растянутая по давлению флота.
        # DM-кампании были единственным массовым расходником ВНЕ губернатора:
        # инвайт, разовая рассылка и ещё два десятка операций уважают общее
        # давление, а кампания долбила своим темпом, даже когда флот уже ловил
        # флуды и баны от других операций. Telegram смотрит на аккаунты как на
        # группу — не замедлиться здесь значило добивать уже просевший флот.
        delay = random.uniform(_delay_min, _delay_max) * await _fleet_tempo_mult(pool, owner_id)
        await _guarded_sleep(op_id, delay, pool=pool)

    # Учесть необработанные цели (напр., при исчерпании всех аккаунтов).
    # total теперь кумулятивный (already_done + остаток), а sent/failed — только
    # этот прогон, поэтому вычитаем и уже обработанное в прошлых прогонах.
    if deferred:
        log.error(
            "dm_engine campaign=%s: %d целей пропущено из-за несработавшей "
            "метки дедупа — сообщения им не отправлялись, их возьмёт следующий "
            "прогон", campaign_id, deferred)
    unprocessed = max(0, total - already_done - sent - failed)
    if unprocessed > 0:
        failed += unprocessed
        await pool.execute(
            "UPDATE dm_campaigns SET fail_count=fail_count+$1 WHERE id=$2",
            unprocessed,
            campaign_id,
        )
        log.warning(
            "dm_engine: campaign %d — %d targets unprocessed (accounts exhausted)",
            campaign_id,
            unprocessed,
        )

    await pool.execute(
        "UPDATE dm_campaigns SET status='done', finished_at=now() WHERE id=$1",
        campaign_id,
    )

    # Для итога берём КУМУЛЯТИВНЫЕ счётчики кампании (sent_count/fail_count), а не
    # этот прогон: иначе у возобновлённой кампании итог показал бы только
    # дослано сейчас, занизив реально отправленное за всю кампанию.
    _fin = await pool.fetchrow(
        "SELECT sent_count, fail_count FROM dm_campaigns WHERE id=$1", campaign_id)
    _sent_total = int((_fin and _fin["sent_count"]) or sent)
    _fail_total = int((_fin and _fin["fail_count"]) or failed)

    try:
        from database import db as _db

        # Кампания кончилась — живой строки прогресса больше нет: иначе рядом с
        # «завершена» висел бы её же процент и врал, что рассылка идёт.
        await _db.notify_live_done(pool, owner_id, f"dm-progress:{campaign_id}")
        await _db.notify_if_enabled(
            pool,
            bot,
            owner_id,
            "op_complete",
            f"📨 <b>DM-кампания «{campaign['name']}» завершена</b>\n\n"
            f"✅ Отправлено: <b>{_sent_total}</b>\n"
            f"❌ Ошибок: <b>{_fail_total}</b>\n"
            f"📊 Всего целей: <b>{total}</b>"
            + (f"\n🚫 Пропущено по реестру «не писать»: <b>{opt_out_removed}</b>"
               if opt_out_removed else "")
            # Отчёт обязан назвать и это: владелец видит, что часть людей
            # получила сообщение позже остальных, и знает почему.
            + (f"\n🌙 Писали в конце очереди (у них была ночь): <b>{_night_n}</b>"
               if _night_n else ""),
            dedup_key=f"dm-done:{campaign_id}",
        )
    except Exception:
        log_exc_swallow(
            log, "Сбой уведомления о завершении DM-кампании", campaign_id=campaign_id
        )

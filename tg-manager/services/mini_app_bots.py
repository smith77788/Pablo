"""Боты владельца — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 36 маршрутов `/api/miniapp/bot/*` и
`/api/miniapp/bots*` и 35 функций лежали в файле на 24 тысячи строк вперемешку
с контактами, флотом, облаком и A/B. Это второй по размеру связный блок
приложения после хранилища контактов: подключение бота по токену, автоответы,
воронки, расписание, рассылка подписчикам бота, скан найденных ботов,
диалоги и статистика.

Здесь — только разбор запроса, скоуп владельца (`_user_can_use_bot`), русские
ошибки и вызов движка; логика живёт в `services/bot_*`. Поведение при переносе
не менялось: тела обработчиков и строки регистрации маршрутов перенесены
дословно.

`bots_bulk_edit` оставлен в монолите: это двухстрочная обёртка над общим
замыканием `_bulk_edit_op`, которым пользуются ещё массовая правка каналов и
профилей аккаунтов — переносить вместе с ним пришлось бы и их.
"""
from __future__ import annotations

import asyncio
import base64
import json as _json
import re
import time
from collections import OrderedDict

import aiohttp
import asyncpg
from aiohttp import web


# Сколько найденных ботов подключается за ОДИН запуск. Кнопка говорила
# «Подключить найденных ботов?» и подключала эту пачку, а не всех: число должно
# быть одно и называться владельцу до запуска.
_CONNECT_DISCOVERED_CAP = 20


def auto_reply_hours(body: dict) -> tuple[int | None, int | None]:
    """Рабочее окно правила из тела запроса: (с, по) в часах 0–23 или (None, None).

    Окно имеет смысл только целиком: один час без второго, мусор или число
    вне суток — это «круглосуточно», а не наполовину заданное окно, которое
    исполнитель (auto_responder._within_active_window) всё равно бы не взял.
    Чистая функция — тестируема.
    """
    def _hour(v):
        if v is None or v == "" or isinstance(v, bool):
            return None
        try:
            h = int(v)
        except (TypeError, ValueError):
            return None
        return h if 0 <= h <= 23 else None
    f, t = _hour(body.get("active_from_hour")), _hour(body.get("active_to_hour"))
    if f is None or t is None:
        return None, None
    return f, t



_AVATAR_LIMIT = 64 * 1024


async def _telegram_bot_thumbnail(token: str, bot_id: int) -> bytes | None:
    """Fetch a thumbnail from Telegram, without returning a bot file URL."""
    from services import bot_api

    async with asyncio.timeout(6), aiohttp.ClientSession() as session:
        photos = await bot_api._call(session, token, "getUserProfilePhotos", user_id=bot_id, limit=1)
        info = photos.get("result") if photos.get("ok") is True else None
        groups = info.get("photos") if isinstance(info, dict) else None
        if not (isinstance(groups, list) and groups and isinstance(groups[0], list)):
            return None
        sizes = [size for size in groups[0] if isinstance(size, dict)
                 and type(size.get("width")) is int and type(size.get("height")) is int]
        small = min(sizes, key=lambda size: size["width"] * size["height"], default={})
        file_id = small.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            return None
        return await _telegram_thumbnail_file(session, token, file_id)


async def _telegram_thumbnail_file(session, token: str, file_id: str) -> bytes | None:
    """Fetch a bounded Telegram JPEG; never expose file paths or follow redirects."""
    from services import bot_api

    file = await bot_api._call(session, token, "getFile", file_id=file_id)
    info = file.get("result") if file.get("ok") is True else None
    if not isinstance(info, dict):
        return None
    path = info.get("file_path")
    if not isinstance(path, str) or not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:jpg|jpeg)", path, re.I):
        return None
    async with session.get("https://api.telegram.org/file/bot" + token + "/" + path,
                           allow_redirects=False) as resp:
        if resp.status != 200 or (resp.content_length or 0) > _AVATAR_LIMIT:
            return None
        data = bytearray()
        async for chunk in resp.content.iter_chunked(8192):
            data.extend(chunk)
            if len(data) > _AVATAR_LIMIT:
                return None
        return bytes(data) if data[:3] == b"\xff\xd8\xff" else None

def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты ботов на приложении мини-аппа."""
    from services import operation_bus as _obus
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _BOTS_VISIBLE_SQL, _cached_user, _csv_resp, _err,
        _get_uid, _json_resp, _list_limit, _list_offset, _page_meta,
        _safe_count, _safe_fetch, _safe_fetchrow, _str_list, _text,
        _user_can_use_bot, log, schedule_repeat_minutes,
    )
    from services.mini_app_find import like_or_all
    from services.security import (
        escape_html, resolve_url_is_public, selection_ids, tg_id, validate_bot_token,
        validate_integer, validate_start_param, validate_string,
    )

    @_cached_user()
    async def bots(request: web.Request) -> web.Response:
        """Боты пользователя: страница по limit/offset и честное общее число.

        Эндпоинт не умел offset: «загрузить ещё» перезапрашивало срез побольше
        (500 → 1000 → …) с потолком в 5000, и на этом потолке экран писал
        «больше сервер за раз не отдаёт, сузьте поиск». Совет было невозможно
        выполнить: поиск шёл по тем же загруженным строкам, и боты за потолком
        оставались недостижимы в принципе. Теперь страница идёт по offset, и
        потолка нет.

        Серверный поиск и срез по состоянию — отдельная задача: на клиенте
        `BOTS` служит ещё и источником для выбора бота и для рассылки по сети,
        и сузить этот набор молча нельзя.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = request.rel_url.query
        try:
            limit = min(validate_integer(q.get("limit", "500"), min_val=1, max_val=5000) or 500, 5000)
        except (ValueError, TypeError):
            limit = 500
        try:
            offset = max(validate_integer(q.get("offset", "0"), min_val=0) or 0, 0)
        except (ValueError, TypeError):
            offset = 0
        # Колонки здоровья добавляет inline-миграция на старте. Если она не
        # прошла, список ботов не должен исчезнуть целиком: _safe_fetch вернул
        # бы пустоту, неотличимую от «ботов нет». Поэтому — запасной запрос
        # без них (см. ту же защиту в обзоре прогрева).
        # extra_username (schema_v261) — сюда же: без миграции запасной запрос
        # просто не покажет второй username, а список останется.
        _BOT_HEALTH_COLS = ("mb.last_error, mb.fail_streak, mb.last_ok_at, mb.extra_username, "
                            "mb.tg_blocked_at, mb.tg_block_reason,")
        # Подписчики всех видимых ботов — ОДНИМ проходом по индексу bot_id
        # (подзапрос subs). Раньше LEFT JOIN строк bot_users и
        # COUNT(DISTINCT user_id) сортировали ВСЕХ подписчиков владельца:
        # 4,7 с на 1,5 млн. Пара (bot_id, user_id) уникальна, поэтому
        # COUNT(*) по боту — то же число (services/audience_sql.py).
        _BOTS_SQL = """SELECT DISTINCT mb.bot_id, mb.username, mb.first_name, mb.is_active,
                      {health}
                      BOOL_OR(mb.added_by=$1) AS is_owned,
                      COALESCE(MAX(subs.active), 0) AS subscriber_count,
                      COALESCE(MAX(subs.total), 0) AS total_users
               FROM managed_bots mb
               LEFT JOIN (
                   SELECT bu.bot_id,
                          COUNT(*) FILTER (WHERE bu.is_active=true) AS active,
                          COUNT(*) AS total
                   FROM bot_users bu
                   WHERE bu.bot_id = ANY(ARRAY(
                       SELECT mb.bot_id FROM managed_bots mb WHERE ({visible})))
                   GROUP BY bu.bot_id
               ) subs ON subs.bot_id=mb.bot_id
               WHERE ({visible}){needle}
               GROUP BY mb.bot_id, mb.username, mb.first_name, mb.is_active{group}
               ORDER BY {order}, mb.bot_id LIMIT $2 OFFSET $3"""
        # Поиск по ботам шёл ТОЛЬКО по загруженным строкам: у владельца с
        # большим парком «ничего не найдено» означало «нет среди загруженных»,
        # и докопаться до остальных можно было лишь кнопкой «загрузить ещё».
        # Сам докстринг выше называл серверный поиск отдельной задачей — вот
        # она. Срез НЕ сужает общий набор `BOTS` на клиенте: найденные боты
        # ДОГРУЖАЮТСЯ в него, поэтому выбор бота в других экранах и рассылка
        # по сети по-прежнему видят всех.
        needle = (q.get("q") or "").strip()[:64]
        bare = needle.lstrip("@").strip()
        _NEEDLE_SQL = (
            " AND ($4 = '' OR mb.username ILIKE $4 ESCAPE '\\'"
            "               OR mb.first_name ILIKE $4 ESCAPE '\\'"
            "               OR mb.bot_id::text = $5)"
        )
        from services import list_sort
        order = list_sort.order_by("bots", q.get("sort"), q.get("dir"))
        try:
            rows = await pool.fetch(
                _BOTS_SQL.format(health=_BOT_HEALTH_COLS, visible=_BOTS_VISIBLE_SQL,
                                 needle=_NEEDLE_SQL,
                                 group=",\n mb.last_error, mb.fail_streak, mb.last_ok_at, mb.extra_username,"
                                       " mb.tg_blocked_at, mb.tg_block_reason",
                                 order=order),
                uid, limit, offset, like_or_all(bare), bare)
        except Exception:
            log.warning("bots uid=%d: нет колонок здоровья, показываем список без них", uid)
            # Без колонок здоровья сортировать по сбоям нечем — порядок по умолчанию.
            rows = await _safe_fetch(
                pool, _BOTS_SQL.format(health="", visible=_BOTS_VISIBLE_SQL, group="",
                                       needle=_NEEDLE_SQL,
                                       order=list_sort.order_by("bots", None)),
                uid, limit, offset, like_or_all(bare), bare)
        # Честное состояние каждого бота. Раньше бот с отозванным токеном
        # выглядел здесь ровно как рабочий: подписчики ему писали, ответа не
        # было, и об этом знал только серверный лог.
        try:
            from services import bot_health as _bh

            rows = [{**dict(r), "health": _bh.describe(dict(r))} for r in (rows or [])]
        except Exception:
            log.debug("bots: состояние ботов недоступно uid=%s", uid)
        # Считаем то же поле, что отдаёт список (DISTINCT mb.bot_id): один бот
        # лежит отдельной строкой у каждого владельца, и счёт по строкам обещал
        # бы страницы, которых нет.
        # Общее число — ПО ТОМУ ЖЕ срезу, что список: иначе «показано 3 из 412»
        # стояло бы под тремя найденными и читалось как обрыв загрузки.
        total = await _safe_count(pool,
            f"""SELECT COUNT(DISTINCT mb.bot_id) FROM managed_bots mb
                WHERE ({_BOTS_VISIBLE_SQL})"""
            + _NEEDLE_SQL.replace("$4", "$2").replace("$5", "$3"),
            uid, like_or_all(bare), bare)
        rows = [{**dict(row), "bot_id_text": str(row["bot_id"])} for row in (rows or [])]
        # Чипы срезов («⚠️ Проблема 3», «🟢 Работают 12») считались по
        # ЗАГРУЖЕННОЙ странице, а она приезжает по 500 штук. У владельца с
        # парком больше страницы чип врал числом, а чип с нулём среди
        # загруженных вообще не показывался — то есть боты с отозванным
        # токеном за границей страницы оставались и непосчитанными, и
        # недостижимыми. Считаем по ВСЕМУ парку, одним лёгким запросом без
        # присоединения подписчиков, и тем же `bot_health.describe`, что
        # отдаёт состояние строкам списка: второго источника правды о
        # здоровье бота здесь не появляется.
        counts = None
        try:
            from services import bot_health as _bh

            light = await pool.fetch(
                f"""SELECT DISTINCT mb.bot_id, mb.is_active, mb.last_error,
                           mb.fail_streak, mb.tg_blocked_at, mb.tg_block_reason
                    FROM managed_bots mb WHERE ({_BOTS_VISIBLE_SQL})""", uid)
            counts = {"total": len(light), "ok": 0, "off": 0,
                      "problem": 0, "attention": 0}
            for r in light:
                h = _bh.describe(dict(r))
                st = h.get("state")
                counts["ok" if st == "ok" else "off" if st == "off"
                       else "problem"] += 1
                if h.get("attention"):
                    counts["attention"] += 1
        except Exception:
            # Без агрегата экран честно падает на счёт по загруженному —
            # список ботов из-за счётчиков не ломается.
            log.debug("bots: срезы по парку недоступны uid=%s", uid, exc_info=True)
            counts = None
        return _json_resp({"bots": rows, "total": int(total or 0),
                           "counts": counts,
                           "resource_menu": True, "q": needle,
                           "offset": offset, "limit": limit})

    async def bot_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        # Проверяем доступ: личный бот ИЛИ бот из экосистемы/рабочего пространства
        owns = await _user_can_use_bot(pool, uid, bot_id)
        if not owns:
            return _err("Бот не найден или нет доступа", 404)
        bot = await _safe_fetchrow(pool,
            """SELECT mb.*, EXISTS (
                   SELECT 1 FROM managed_bots owned
                   WHERE owned.bot_id=mb.bot_id AND owned.added_by=$2 AND owned.deleted_at IS NULL
               ) AS is_owned
               FROM managed_bots mb WHERE mb.bot_id=$1 AND mb.deleted_at IS NULL""", bot_id, uid)
        if not bot:
            return _err("Бот не найден", 404)
        # Токен клиенту не отдаём. `SELECT *` тянул и его: у ботов, добавленных
        # до включения шифрования, он лежит в открытом виде (decrypt_token
        # намеренно пропускает legacy-строки как есть), то есть ответ отдавал
        # полный контроль над ботом всякому, кто видит эту выдачу — включая
        # участника рабочего пространства, которому доступ к боту дан только
        # на чтение. Заодно убираем метку уведомления — она внутренняя.
        bot = {k: v for k, v in dict(bot).items()
               if k not in ("token", "dead_notified_at")}
        # Same exact decimal ID as in the list; JSON numbers can round in JS.
        bot["bot_id_text"] = str(bot["bot_id"])
        try:
            from services import bot_health as _bh

            bot["health"] = _bh.describe(bot)
        except Exception:
            log.debug("bot_detail: состояние бота недоступно bot=%s", bot_id)
        subs_active = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND is_active=true", bot_id)
        subs_total = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1", bot_id)
        funnels_count = await _safe_count(pool,
            "SELECT COUNT(*) FROM funnels WHERE bot_id=$1 AND is_active=true", bot_id)
        autoreplies_count = await _safe_count(pool,
            "SELECT COUNT(*) FROM auto_replies WHERE bot_id=$1 AND is_active=true", bot_id)
        recent_broadcasts = await _safe_fetch(pool,
            """SELECT id, message_text, status, sent_count, failed_count, total_users, created_at,
                      status_note
               FROM broadcasts WHERE bot_id=$1 ORDER BY created_at DESC LIMIT 5""", bot_id)
        recent_users = await _safe_fetch(pool,
            """SELECT user_id, username, first_name, last_seen, is_active
               FROM bot_users WHERE bot_id=$1 ORDER BY last_seen DESC NULLS LAST LIMIT 10""", bot_id)
        keywords = await _safe_fetch(pool,
            "SELECT keyword, is_active FROM tracked_keywords WHERE bot_id=$1 ORDER BY created_at DESC LIMIT 10",
            bot_id)
        return _json_resp({
            "bot": bot,
            "active_subscribers": subs_active,
            "total_subscribers": subs_total,
            "active_funnels": funnels_count,
            "auto_replies": autoreplies_count,
            "recent_broadcasts": recent_broadcasts,
            "recent_users": recent_users,
            "keywords": keywords,
        })

    async def bot_auto_replies(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        owns = await _user_can_use_bot(pool, uid, bot_id)
        if not owns:
            return _err("Бот не найден", 404)
        # Счётчик срабатываний из auto_reply_log — аналитика прямо в списке.
        # LEFT JOIN, чтобы правила без срабатываний тоже вернулись (fired=0).
        # Фолбэк на простой SELECT, если новых колонок/лога ещё нет.
        try:
            rows = await pool.fetch(
                """SELECT ar.id, ar.trigger_type, ar.keyword, ar.response_text,
                          ar.is_active, ar.created_at, ar.match_mode,
                          ar.reply_delay_sec, ar.active_from_hour, ar.active_to_hour, ar.priority,
                          ar.buttons, COALESCE(l.fired, 0) AS fired
                   FROM auto_replies ar
                   LEFT JOIN (
                       SELECT rule_id, COUNT(*) AS fired FROM auto_reply_log
                       WHERE bot_id=$1 AND rule_type='auto_reply' GROUP BY rule_id
                   ) l ON l.rule_id = ar.id
                   WHERE ar.bot_id=$1
                   ORDER BY ar.priority DESC, ar.created_at DESC""",
                bot_id)
            rows = [dict(r) for r in rows]
        except Exception:
            rows = await _safe_fetch(pool,
                "SELECT id, trigger_type, keyword, response_text, is_active, created_at, "
                "COALESCE(match_mode,'contains') AS match_mode FROM auto_replies WHERE bot_id=$1 ORDER BY created_at DESC",
                bot_id)
        return _json_resp({"auto_replies": rows})

    def _ar_parse(body: dict) -> dict:
        """Поля правила автоответа из тела запроса — одни для создания и правки.

        Правка заведена отдельной ручкой, и разбирать поля второй раз своим
        кодом нельзя: класс «поле принято, но не записано» здесь уже ловили
        четырежды (match_mode, кнопки, приоритет, рабочие часы)."""
        trigger_type = str(body.get("trigger_type") or "keyword")
        # `null` в поле (а форма шлёт `keyword: null` у правил /start и «любое»)
        # ронял `.strip()` в 500.
        keyword = str(body.get("keyword") or "").strip()
        response_text = str(body.get("response_text") or "").strip()
        # match_mode принимался из UI, но НЕ персистился → выбор exact/starts молча
        # игнорировался (правило всегда работало как contains). Валидируем и пишем.
        match_mode = (body.get("match_mode") or "contains").lower()
        if match_mode not in ("contains", "exact", "starts"):
            match_mode = "contains"
        # buttons/priority/reply_delay_sec принимались из UI, но НЕ персистились
        # (тот же класс #3, что и match_mode) → инлайн-кнопки, приоритет правила и
        # человекоподобная задержка молча терялись при создании. Send-путь
        # (_rule_buttons, ORDER BY priority DESC, reply_delay_sec) их потребляет.
        buttons = []
        for b in (body.get("buttons") or [])[:10]:
            try:
                bt = validate_string(b.get("text"), max_len=64) or ""
                bu = validate_string(b.get("url"), max_len=2048) or ""
            except Exception:
                continue
            if bt and bu.lower().startswith(("http://", "https://")):
                buttons.append({"text": escape_html(bt), "url": bu})
        buttons_json = _json.dumps(buttons) if buttons else None
        try:
            priority = max(0, min(1000, int(body.get("priority") or 0)))
        except (TypeError, ValueError):
            priority = 0
        try:
            reply_delay_sec = max(0, min(300, int(body.get("reply_delay_sec") or 0)))
        except (TypeError, ValueError):
            reply_delay_sec = 0
        # Рабочие часы тоже приходили с экрана и терялись в INSERT (тот же
        # класс, что match_mode и кнопки выше): форма их принимала, карточка
        # правила их не показывала, а правило отвечало круглосуточно.
        from_hour, to_hour = auto_reply_hours(body)
        return {"trigger_type": trigger_type, "keyword": keyword or None,
                "response_text": response_text, "match_mode": match_mode,
                "buttons": buttons_json, "priority": priority,
                "reply_delay_sec": reply_delay_sec,
                "active_from_hour": from_hour, "active_to_hour": to_hour}

    async def create_auto_reply(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        f = _ar_parse(body)
        if not f["response_text"]:
            return _err("Нужен текст ответа", 400)
        # Создание автоответа — МУТАЦИЯ, и доступ к ней ýже видимости.
        # `_user_can_use_bot` (своё + экосистема + пространство) — это правило
        # ВИДИМОСТИ: участник рабочего пространства с ролью viewer ВИДИТ бота
        # (bot_detail, bot_auto_replies), но ПИСАТЬ ему правила нельзя. Все
        # прочие мутации ботов в этом файле скоупятся по `added_by` (токен,
        # заметка, swarm, роль, relay) — здесь так же, тем же способом, что и
        # create_deeplink/bot_funnels: проверка владельца, затем вставка.
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL",
            bot_id, uid)
        if not owns:
            return _err("Бот не найден", 404)
        try:
            row = await pool.fetchrow(
                """INSERT INTO auto_replies
                       (bot_id, trigger_type, keyword, response_text, is_active,
                        match_mode, buttons, priority, reply_delay_sec,
                        active_from_hour, active_to_hour)
                   VALUES ($1,$2,$3,$4,TRUE,$5,$6,$7,$8,$9,$10)
                   RETURNING id""",
                bot_id, f["trigger_type"], f["keyword"], f["response_text"], f["match_mode"],
                f["buttons"], f["priority"], f["reply_delay_sec"],
                f["active_from_hour"], f["active_to_hour"])
            if row is None:
                return _err("Не удалось создать автоответ", 500)
            return _json_resp({"ok": True, "id": row["id"]})
        except Exception as e:
            log.warning("create_auto_reply bot=%d: %s", bot_id, e)
            return _owner_reason.response(e, fallback="Не удалось создать автоответ")

    async def update_auto_reply(request: web.Request) -> web.Response:
        """Правка правила автоответа. Раньше правила можно было только создать,
        включить и удалить: опечатку в ответе исправляли удалением и созданием
        заново, и вместе с правилом пропадал его счётчик срабатываний.
        Доступ — как у создания: только владелец бота (added_by), не зритель."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            reply_id = int(request.match_info["reply_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        f = _ar_parse(body)
        if not f["response_text"]:
            return _err("Нужен текст ответа", 400)
        if f["trigger_type"] == "keyword" and not f["keyword"]:
            return _err("Нужно ключевое слово", 400)
        try:
            row = await pool.fetchrow(
                """UPDATE auto_replies
                      SET trigger_type=$3, keyword=$4, response_text=$5, match_mode=$6,
                          buttons=$7, priority=$8, reply_delay_sec=$9,
                          active_from_hour=$10, active_to_hour=$11
                    WHERE id=$1
                      AND bot_id IN (SELECT bot_id FROM managed_bots
                                      WHERE added_by=$2 AND deleted_at IS NULL)
                RETURNING id""",
                reply_id, uid, f["trigger_type"], f["keyword"], f["response_text"],
                f["match_mode"], f["buttons"], f["priority"], f["reply_delay_sec"],
                f["active_from_hour"], f["active_to_hour"])
        except Exception as e:
            log.warning("update_auto_reply id=%d: %s", reply_id, e)
            return _owner_reason.response(e, fallback="Не удалось сохранить автоответ")
        if not row:
            return _err("Не найдено", 404)
        return _json_resp({"ok": True, "id": row["id"]})

    async def bot_funnels(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid)
        if not owns:
            return _err("Бот не найден", 404)
        rows = await _safe_fetch(pool,
            """SELECT f.id, f.name, f.trigger_type, f.keyword, f.is_active, f.created_at,
                      COUNT(fs.id) AS total_subs,
                      COUNT(fs.id) FILTER (WHERE fs.completed=false) AS active_subs
               FROM funnels f
               LEFT JOIN funnel_subscriptions fs ON fs.funnel_id=f.id
               WHERE f.bot_id=$1
               GROUP BY f.id ORDER BY f.created_at DESC""", bot_id)
        return _json_resp({"funnels": rows})

    # Срез подписчиков: тег и поиск. ОДНА дверь на просмотр, счётчик и
    # выгрузку — иначе экран показывает одно, а CSV отдаёт другое, и заметить
    # это можно только по факту (разбор того же класса — у аудитории парсера).
    # `%` и `_` в запросе — БУКВЫ, а не джокеры: без экранирования «_» находил
    # бы любого подписчика, а «100%» — «100» и что угодно после. Шаблон собирает
    # общая дверь (`mini_app_find.like_or_all`), пустой запрос остаётся пустой
    # строкой — ею условие и выключается.
    _SUBS_SLICE = (
        " AND ($TAG = '' OR EXISTS (SELECT 1 FROM user_tags ut"
        "        WHERE ut.bot_id=bu.bot_id AND ut.user_id=bu.user_id AND ut.tag=$TAG))"
        " AND ($PAT = '' OR bu.username ILIKE $PAT ESCAPE '\\'"
        "                OR bu.first_name ILIKE $PAT ESCAPE '\\'"
        "                OR bu.user_id::text = $BARE)"
        # «Активен» на экране обязан значить ровно то же, что у рассылки:
        # достижимость там считается по ТРЁМ колонкам (is_active, is_blocked,
        # suspect — broadcaster, auto_funnel, consent_campaign, dm_engine), а
        # список знал только первую. Поэтому человек, заблокировавший бота,
        # стоял в списке «Активен», а в число получателей не попадал, и два
        # честных числа продукта расходились без объяснения.
        " AND ($ACT = '' OR ($ACT = 'yes') = (COALESCE(bu.is_active, TRUE)"
        "                                     AND NOT COALESCE(bu.is_blocked, FALSE)"
        "                                     AND NOT COALESCE(bu.suspect, FALSE)))"
    )

    def _subs_slice(tag_ph: int, pat_ph: int, bare_ph: int, act_ph: int) -> str:
        return (_SUBS_SLICE.replace("$TAG", f"${tag_ph}")
                .replace("$PAT", f"${pat_ph}").replace("$BARE", f"${bare_ph}")
                .replace("$ACT", f"${act_ph}"))

    def _subs_active_value(raw) -> str:
        """Срез по состоянию: 'yes' (активные), 'no' (заблокировали), '' (все)."""
        s = str(raw or "").strip().lower()
        return s if s in ("yes", "no") else ""

    def _subs_active(request: web.Request) -> str:
        return _subs_active_value(request.query.get("active"))

    # Потолок массовой пометки за одно нажатие: больше — честный отказ с
    # числом, а не молчаливая пометка первых.
    _TAG_ALL_CAP = 50000

    async def bot_subscribers(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        owns = await _user_can_use_bot(pool, uid, bot_id)
        if not owns:
            return _err("Бот не найден", 404)
        try:
            offset = max(0, int(request.query.get("offset", 0)))
        except (TypeError, ValueError):
            offset = 0
        # Тег подписчика был числом в таблице «Теги подписчиков» и больше ничем:
        # кто эти «#vip 48», посмотреть было нельзя. Срез по тегу открывает тот
        # же список подписчиков, только суженный, — и дальше работает карточка.
        tag = (request.query.get("tag") or "").strip()[:64]
        # Потолок — параметром: страница в пятьдесят человек была зашита в
        # запрос, и «показать ещё» у бота с тысячами подписчиков означало
        # двадцать нажатий.
        limit = _list_limit(request, 50, 500)
        # Поиск по имени / @нику / числовому id. У бота бывают десятки тысяч
        # подписчиков, и найти одного человека можно было только прокруткой:
        # срез по тегу есть, а поиска не было вовсе. Условие — ОДНО и то же в
        # выборке и в счётчике, иначе «найдено N» разойдётся со списком.
        needle = (request.query.get("q") or "").strip()[:64]
        bare = needle.lstrip("@").strip()
        active = _subs_active(request)
        # Срез — условием в ОДНОМ запросе, а не вторым запросом с JOIN: во-первых
        # тег может стоять на человеке дважды и строка бы удвоилась, во-вторых
        # ручку с двумя выборками на один ключ перестаёт разбирать сторож
        # контракта (tests/test_api_contract_row_fields.py) — и ключ молча
        # выпадает из сверки «что отдаёт сервер против того, что читает экран».
        # Запрос — ЛИТЕРАЛОМ, без f-строки: сторож контракта выводит форму
        # элемента из текста выборки, а собранную по частям строку он не
        # читает, и ключ выпадает из сверки молча.
        rows = await _safe_fetch(pool,
            "SELECT bu.user_id, bu.username, bu.first_name, bu.last_seen,"
            "       bu.is_active, bu.is_blocked, bu.suspect, bu.first_seen,"
            # Теги строкой списком: без них снять тег с человека было бы не с
            # чего — экран не знает, что на нём стоит.
            "       COALESCE((SELECT array_agg(ut2.tag ORDER BY ut2.tag)"
            "                   FROM user_tags ut2"
            "                  WHERE ut2.bot_id=bu.bot_id AND ut2.user_id=bu.user_id),"
            "                '{}')::text[] AS tags"
            " FROM bot_users bu"
            " WHERE bu.bot_id=$1" + _subs_slice(2, 5, 6, 7) +
            " ORDER BY bu.last_seen DESC NULLS LAST, bu.user_id"
            " LIMIT $4 OFFSET $3", bot_id, tag, offset, limit,
            like_or_all(bare), bare, active)
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users bu WHERE bu.bot_id=$1"
            + _subs_slice(2, 3, 4, 5), bot_id, tag, like_or_all(bare), bare, active)
        return _json_resp({"subscribers": rows, "total": total, "offset": offset,
                           "tag": tag, "q": needle, "active": active,
                           "page": _page_meta(offset, limit, len(rows or []), total)})

    async def bot_subscribers_tag_all(request: web.Request) -> web.Response:
        """Поставить или снять тег ВСЕМУ текущему срезу подписчиков.

        Срез (тег, поиск, состояние) уже есть на экране, выгрузка его уважает,
        рассылка умеет ходить по тегу — не хватало только способа пометить
        найденных: помечать тысячу человек по одному не работа. Срез берётся
        ТОЙ ЖЕ дверью (`_subs_slice`), что список и счётчик, иначе пометится
        не то, что владелец видел.

        Операция массовая, но работает только с базой: живых действий в
        Telegram нет, поэтому канарейка тут не нужна. Нужны потолок, честный
        счётчик и идемпотентность — UNIQUE (bot_id, user_id, tag) делает
        повтор пустой операцией, а ответ называет, сколько строк РЕАЛЬНО
        изменилось, а не сколько человек в срезе.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        if not await _user_can_use_bot(pool, uid, bot_id):
            return _err("Бот не найден", 404)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        tag = validate_string(body.get("tag"), max_len=64) or ""
        tag = tag.strip().lstrip("#").strip()
        if not tag:
            return _err("Тег не указан", 400)
        action = str(body.get("action") or "add").lower()
        if action not in ("add", "remove"):
            return _err("Неизвестное действие с тегом", 400)
        slice_tag = (body.get("slice_tag") or "").strip()[:64]
        needle = (body.get("q") or "").strip()[:64]
        bare = needle.lstrip("@").strip()
        active = _subs_active_value(body.get("active"))
        # Потолок — чтобы одно нажатие не переписывало миллион строк одной
        # транзакцией. Срез больше потолка — честный отказ с числом, а не
        # молчаливая пометка первых пятидесяти тысяч.
        in_slice = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users bu WHERE bu.bot_id=$1"
            + _subs_slice(2, 3, 4, 5),
            bot_id, slice_tag, like_or_all(bare), bare, active)
        if int(in_slice or 0) > _TAG_ALL_CAP:
            return _err(
                f"В срезе {int(in_slice)} подписчиков — это больше потолка "
                f"{_TAG_ALL_CAP} за одно нажатие. Сузьте срез поиском или "
                f"состоянием.", 400)
        if not in_slice:
            return _err("В этом срезе никого нет", 400)
        try:
            if action == "add":
                res = await pool.execute(
                    "INSERT INTO user_tags (bot_id, user_id, tag)"
                    " SELECT bu.bot_id, bu.user_id, $6 FROM bot_users bu"
                    " WHERE bu.bot_id=$1" + _subs_slice(2, 3, 4, 5) +
                    " ON CONFLICT (bot_id, user_id, tag) DO NOTHING",
                    bot_id, slice_tag, like_or_all(bare), bare, active, tag)
            else:
                res = await pool.execute(
                    "DELETE FROM user_tags ut WHERE ut.bot_id=$1 AND ut.tag=$6"
                    " AND EXISTS (SELECT 1 FROM bot_users bu"
                    "             WHERE bu.bot_id=ut.bot_id AND bu.user_id=ut.user_id"
                    "               AND bu.bot_id=$1" + _subs_slice(2, 3, 4, 5) + ")",
                    bot_id, slice_tag, like_or_all(bare), bare, active, tag)
        except Exception as exc:
            log.exception("bot_subscribers_tag_all uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Не удалось проставить тег срезу подписчиков")
        # Честный счётчик: сколько строк изменилось, а не сколько человек в
        # срезе. Повторное нажатие даёт ноль — и это правда, а не поломка.
        try:
            changed = int(str(res).rsplit(" ", 1)[-1])
        except (TypeError, ValueError):
            changed = 0
        return _json_resp({"ok": True, "action": action, "tag": tag,
                           "in_slice": int(in_slice or 0), "changed": changed})

    async def bot_tags(request: web.Request) -> web.Response:
        """Теги подписчиков бота с числом людей — для срезов и рассылки по тегу.

        Статистика бота отдаёт десять самых частых, и этого хватает картинке,
        но не выбору: тег, которым помечены пятеро, в десятку не попадёт, а
        рассылать по нему надо.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        if not await _user_can_use_bot(pool, uid, bot_id):
            return _err("Бот не найден", 404)
        rows = await _safe_fetch(pool,
            "SELECT tag, COUNT(*) AS cnt FROM user_tags WHERE bot_id=$1"
            " GROUP BY tag ORDER BY cnt DESC, tag LIMIT 200", bot_id)
        # Двести тегов — потолок без признака обрезки: у бота, где их больше,
        # экран показал бы кусок за целое, а тег двести первый не выбрать и
        # не разослать по нему. Отдаём общее число и признак обрезки.
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM (SELECT tag FROM user_tags WHERE bot_id=$1"
            " GROUP BY tag) t", bot_id)
        tags = [{"tag": r["tag"], "count": int(r["cnt"])} for r in (rows or [])]
        return _json_resp({"tags": tags, "total": int(total or len(tags)),
                           "has_more": int(total or 0) > len(tags)})

    async def bot_tag_rename(request: web.Request) -> web.Response:
        """Переименовать тег у ВСЕХ подписчиков бота.

        Переименования не было нигде: ни в мини-аппе, ни в боте (там есть
        только удаление тега у всех). Опечатка в теге, который уже раздала
        автоматизация, лечилась снятием у всех и расстановкой заново — то
        есть никак.

        Перенос идёт в два шага, потому что у тега есть UNIQUE
        (bot_id, user_id, tag): у кого новый тег уже стоял, строка не
        задваивается, а старая снимается. Счётчик честный — сколько человек
        РЕАЛЬНО получили новый тег.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        if not await _user_can_use_bot(pool, uid, bot_id):
            return _err("Бот не найден", 404)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        old = (validate_string(body.get("tag"), max_len=64) or "").strip().lstrip("#").strip()
        new = (validate_string(body.get("new_tag"), max_len=64) or "").strip().lstrip("#").strip()
        if not old or not new:
            return _err("Нужны старый и новый тег", 400)
        if old == new:
            return _err("Теги совпадают — нечего менять", 400)
        had = await _safe_count(pool,
            "SELECT COUNT(*) FROM user_tags WHERE bot_id=$1 AND tag=$2", bot_id, old)
        if not had:
            return _err(f"Тег #{old} сейчас ни на ком не стоит", 404)
        try:
            res = await pool.execute(
                "INSERT INTO user_tags (bot_id, user_id, tag)"
                " SELECT bot_id, user_id, $3 FROM user_tags"
                " WHERE bot_id=$1 AND tag=$2"
                " ON CONFLICT (bot_id, user_id, tag) DO NOTHING",
                bot_id, old, new)
            await pool.execute(
                "DELETE FROM user_tags WHERE bot_id=$1 AND tag=$2", bot_id, old)
        except Exception as exc:
            log.exception("bot_tag_rename uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Не удалось переименовать тег")
        try:
            moved = int(str(res).rsplit(" ", 1)[-1])
        except (TypeError, ValueError):
            moved = 0
        return _json_resp({"ok": True, "tag": new, "old_tag": old,
                           "had": int(had or 0), "moved": moved})

    async def bot_tag_delete(request: web.Request) -> web.Response:
        """Снять тег со ВСЕХ подписчиков бота. В боте это умеет CRM, в
        мини-аппе не умел никто, хотя срез и рассылка по тегу живут здесь."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        if not await _user_can_use_bot(pool, uid, bot_id):
            return _err("Бот не найден", 404)
        tag = (request.query.get("tag") or "").strip().lstrip("#").strip()[:64]
        if not tag:
            return _err("Тег не указан", 400)
        try:
            res = await pool.execute(
                "DELETE FROM user_tags WHERE bot_id=$1 AND tag=$2", bot_id, tag)
        except Exception as exc:
            log.exception("bot_tag_delete uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Не удалось снять тег")
        try:
            removed = int(str(res).rsplit(" ", 1)[-1])
        except (TypeError, ValueError):
            removed = 0
        return _json_resp({"ok": True, "tag": tag, "removed": removed})

    async def bot_subscriber_tag(request: web.Request) -> web.Response:
        """Поставить или снять тег подписчику бота — руками.

        Теги подписчиков писала только автоматизация (`workflow_runtime`), а
        владелец мог их лишь СМОТРЕТЬ: в боте есть удаление тега у всех сразу,
        и больше ничего. Сегмент «эти пятеро спрашивали про опт» завести было
        нечем, хотя срез по тегу на экране подписчиков уже работает.

        Идемпотентно по построению: UNIQUE (bot_id, user_id, tag) — повторное
        нажатие не плодит строку, снятие несуществующего тега не ошибка.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            user_id = int(request.match_info["user_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        if not await _user_can_use_bot(pool, uid, bot_id):
            return _err("Бот не найден", 404)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        tag = validate_string(body.get("tag"), max_len=64) or ""
        tag = tag.strip().lstrip("#").strip()
        if not tag:
            return _err("Тег не указан", 400)
        action = str(body.get("action") or "add").lower()
        if action not in ("add", "remove"):
            return _err("Неизвестное действие с тегом", 400)
        # Подписчик обязан быть у ЭТОГО бота: user_id приходит из адреса, а
        # user_tags своего владельца не имеет — скоуп держит только бот.
        known = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND user_id=$2",
            bot_id, user_id)
        if not known:
            return _err("Подписчик не найден у этого бота", 404)
        try:
            if action == "add":
                await pool.execute(
                    "INSERT INTO user_tags (bot_id, user_id, tag) VALUES ($1,$2,$3)"
                    " ON CONFLICT (bot_id, user_id, tag) DO NOTHING",
                    bot_id, user_id, tag)
            else:
                await pool.execute(
                    "DELETE FROM user_tags WHERE bot_id=$1 AND user_id=$2 AND tag=$3",
                    bot_id, user_id, tag)
        except Exception as exc:
            log.exception("bot_subscriber_tag uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Не удалось изменить теги подписчика")
        rows = await _safe_fetch(pool,
            "SELECT tag FROM user_tags WHERE bot_id=$1 AND user_id=$2 ORDER BY tag",
            bot_id, user_id)
        return _json_resp({"ok": True, "action": action, "tag": tag,
                           "tags": [r["tag"] for r in (rows or [])]})

    async def bot_subscribers_export(request: web.Request) -> web.Response:
        """Выгрузка подписчиков бота в CSV — ТЕМ ЖЕ срезом, что на экране.

        Выгрузка, которая не повторяет фильтр, хуже отсутствия выгрузки:
        владелец сузил список тегом и поиском, нажал «Скачать» и получил всю
        аудиторию, а узнал бы об этом только в Excel.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        if not await _user_can_use_bot(pool, uid, bot_id):
            return _err("Бот не найден", 404)
        tag = (request.query.get("tag") or "").strip()[:64]
        bare = (request.query.get("q") or "").strip()[:64].lstrip("@").strip()
        active = _subs_active(request)
        rows = await _safe_fetch(pool,
            "SELECT bu.user_id, bu.username, bu.first_name, bu.last_seen,"
            "       bu.is_active, bu.is_blocked, bu.suspect, bu.first_seen"
            " FROM bot_users bu"
            " WHERE bu.bot_id=$1" + _subs_slice(2, 3, 4, 5) +
            " ORDER BY bu.last_seen DESC NULLS LAST, bu.user_id"
            " LIMIT 50000", bot_id, tag, like_or_all(bare), bare, active)
        # Пятьдесят тысяч — защита от выгрузки, которая не влезет в память, а
        # не правда о числе: у бота с бо́льшей аудиторией файл молча уносил
        # кусок. Считаем срез целиком и говорим об обрезке ПЕРВОЙ строкой
        # файла, иначе про неё узнают, пересчитав строки в Excel.
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users bu WHERE bu.bot_id=$1"
            + _subs_slice(2, 3, 4, 5),
            bot_id, tag, like_or_all(bare), bare, active)
        has_more = int(total or 0) > len(rows or [])
        def _reach(r) -> str:
            if not r.get("is_active"):
                return "нет: неактивен"
            if r.get("is_blocked"):
                return "нет: заблокировал бота"
            if r.get("suspect"):
                return "нет: помечен подозрительным"
            return "да"

        data = [[r.get("user_id"), r.get("username"), r.get("first_name"),
                 r.get("last_seen"), r.get("first_seen"), _reach(r)]
                for r in (rows or [])]
        # Колонка называется «получит рассылку», а не «активен»: активность —
        # одна из трёх причин, и выгрузку несут наружу как ответ на вопрос
        # «кому дойдёт».
        if has_more:
            data.insert(0, [f"ВЫГРУЖЕНЫ ПЕРВЫЕ {len(rows or [])} ИЗ {int(total or 0)}",
                            "", "", "", "", "сузьте отбор тегом или поиском"])
        return _csv_resp(f"subscribers_{bot_id}.csv",
                         ["user_id", "username", "first_name", "last_seen",
                          "first_seen", "will_receive"], data)

    async def bot_deeplinks(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        # Имя бота — не украшение: без него ссылку нельзя собрать, а значит и
        # отдать человеку. Экран показывал «?start=promo» и кнопку удаления,
        # то есть всё, кроме самой ссылки, ради которой экран и существует.
        own = await _safe_fetchrow(pool,
            "SELECT username FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL",
            bot_id, uid)
        if not own:
            return _err("Бот не найден", 404)
        # Тридцать ссылок были потолком без признака обрезки: ссылку после
        # тридцатой нельзя было ни скопировать, ни удалить. А плитки сверху
        # считались по ЭТОЙ тридцатке и назывались «Ссылок» и «Кликов», то
        # есть обещали всё: у бота с сорока ссылками обе цифры были неправдой.
        # Теперь это страница, а итоги считает запрос по всем ссылкам.
        limit = _list_limit(request, 30, 200)
        try:
            offset = max(validate_integer(request.rel_url.query.get("offset", "0"),
                                          min_val=0, max_val=1000000) or 0, 0)
        except (ValueError, TypeError):
            offset = 0
        links = await _safe_fetch(pool,
            """SELECT id, name, start_param, click_count, unique_users, created_at
               FROM bot_deep_links WHERE bot_id=$1
               ORDER BY click_count DESC, id DESC LIMIT $2 OFFSET $3""",
            bot_id, limit, offset)
        # Клики и число ссылок — по ВСЕМ ссылкам бота, а не по показанной
        # странице: иначе плитка «Кликов» падает при пролистывании вниз.
        totals = await _safe_fetchrow(pool,
            """SELECT COUNT(*) AS n, COALESCE(SUM(click_count), 0) AS clicks
               FROM bot_deep_links WHERE bot_id=$1""", bot_id)
        links_total = int((totals or {}).get("n") or 0)
        total_clicks = int((totals or {}).get("clicks") or 0)
        referrals = await _safe_count(pool,
            "SELECT COUNT(*) FROM referrals WHERE bot_id=$1", bot_id)
        for ln in links:
            if ln.get("created_at") is not None:
                ln["created_at"] = ln["created_at"].isoformat()
        return _json_resp({"links": links, "total_clicks": total_clicks,
                           "referrals": referrals,
                           "total": links_total,
                           "page": {"offset": offset, "limit": limit,
                                    "has_more": offset + len(links) < links_total},
                           "bot_username": own["username"] or ""})

    async def create_deeplink(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid)
        if not owns:
            return _err("Бот не найден", 404)
        name = validate_string(body.get("name"), max_len=200)
        start_param = validate_string(body.get("start_param"), max_len=64)
        if not name or not start_param:
            return _err("Нужны название и start_param")
        if not validate_start_param(start_param):
            return _err("start_param: только латиница, цифры, _ и -, не длиннее 64 символов")
        try:
            row = await pool.fetchrow(
                "INSERT INTO bot_deep_links(bot_id, name, start_param) "
                "SELECT $1,$2,$3 FROM managed_bots WHERE bot_id=$1 AND added_by=$4 AND deleted_at IS NULL "
                "FOR SHARE ON CONFLICT DO NOTHING RETURNING id",
                bot_id, name, start_param, uid)
            if not row:
                if not await _safe_count(pool,
                    "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL",
                    bot_id, uid):
                    return _err("Бот не найден", 404)
                return _err("Такой start_param у бота уже есть")
            return _json_resp({"ok": True, "id": row["id"]})
        except Exception as exc:
            log.exception("create_deeplink bot=%d uid=%d", bot_id, uid)
            return _owner_reason.response(exc, fallback="Не удалось создать ссылку")

    async def bot_engagement(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid)
        if not owns:
            return _err("Бот не найден", 404)
        # Try user_activity table first, fallback to bot_users.last_seen
        # Источник важен не для отладки: кампания по когорте (target_type=cohort)
        # ВСЕГДА считает по user_activity. Если здесь сработал запасной путь по
        # bot_users, экран показал бы «🔥 142», а рассылка по той же когорте
        # нашла бы ноль получателей — и выглядело бы это как поломка рассылки.
        source = "user_activity"
        try:
            row = await pool.fetchrow(
                """SELECT
                     COUNT(*) FILTER (WHERE last_seen >= now()-INTERVAL '1 day') AS hot,
                     COUNT(*) FILTER (WHERE last_seen >= now()-INTERVAL '7 days'
                                      AND last_seen < now()-INTERVAL '1 day') AS warm,
                     COUNT(*) FILTER (WHERE last_seen >= now()-INTERVAL '30 days'
                                      AND last_seen < now()-INTERVAL '7 days') AS cold,
                     COUNT(*) FILTER (WHERE last_seen < now()-INTERVAL '30 days') AS lost,
                     COUNT(*) AS total
                   FROM user_activity WHERE bot_id=$1""", bot_id)
        except Exception as e:
            log.warning("bot_engagement user_activity uid=%d bot=%d: %s", uid, bot_id, e)
            source = "bot_users"
            try:
                row = await pool.fetchrow(
                    """SELECT
                         COUNT(*) FILTER (WHERE last_seen >= now()-INTERVAL '1 day') AS hot,
                         COUNT(*) FILTER (WHERE last_seen >= now()-INTERVAL '7 days'
                                          AND last_seen < now()-INTERVAL '1 day') AS warm,
                         COUNT(*) FILTER (WHERE last_seen >= now()-INTERVAL '30 days'
                                          AND last_seen < now()-INTERVAL '7 days') AS cold,
                         COUNT(*) FILTER (WHERE last_seen < now()-INTERVAL '30 days') AS lost,
                         COUNT(*) AS total
                       FROM bot_users WHERE bot_id=$1""", bot_id)
            except Exception as e2:
                log.warning("bot_engagement bot_users uid=%d bot=%d: %s", uid, bot_id, e2)
                row = None
                source = "none"
        if not row:
            return _json_resp({"hot": 0, "warm": 0, "cold": 0, "lost": 0, "total": 0,
                               "source": source, "cohort_ready": False})
        out = {k: int(row[k] or 0) for k in ("hot", "warm", "cold", "lost", "total")}
        out["source"] = source
        # Кампанию по когорте можно обещать только когда числа посчитаны по
        # тому же журналу, по которому её считает движок.
        out["cohort_ready"] = source == "user_activity"
        return _json_resp(out)

    async def bot_note(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            row = await pool.fetchrow(
                "SELECT note FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL",
                bot_id, uid,
            )
        except Exception as exc:
            log.exception("bot_note uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Не найдено", 404)
        return _json_resp({"note": row["note"] or ""})

    async def save_bot_note(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            body = await request.json()
            note = validate_string(body.get("note"), max_len=2000, required=False)
        except Exception:
            return _err("Неверное тело запроса", 400)
        try:
            res = await pool.execute(
                "UPDATE managed_bots SET note=$3 WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL",
                bot_id, uid, note or None,
            )
        except Exception as exc:
            log.exception("save_bot_note uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if res == "UPDATE 0":
            return _err("Не найдено", 404)
        return _json_resp({"ok": True})

    async def set_bot_extra_username(request: web.Request) -> web.Response:
        """Привязать/снять дополнительный @username (…app/ai/agent/game)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            body = await request.json()
            raw = body.get("username") if isinstance(body, dict) else None
            if raw is not None and not isinstance(raw, str):
                raise ValueError("username")
        except Exception:
            return _err("Неверное тело запроса", 400)
        from services import managed_bots as _mb
        try:
            res = await _mb.set_extra_username(pool, uid, bot_id, (raw or "")[:64])
        except Exception as exc:
            log.exception("set_bot_extra_username uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not res.get("ok"):
            return _err(res.get("error") or "Ошибка", res.get("status") or 400)
        return _json_resp(res)

    async def bot_commands(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            row = await pool.fetchrow(
                "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL AND is_active",
                bot_id, uid,
            )
        except Exception as exc:
            log.exception("bot_commands uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Не найдено", 404)
        from services import bot_api
        try:
            async with aiohttp.ClientSession() as sess:
                cmds = await bot_api.get_my_commands(sess, row["token"], strict=True)
        except bot_api.BotCommandsUnavailable:
            # След в логе обязателен и здесь. Отказ был «мягким» — владельцу
            # 502 и «повторите», — поэтому повторяющийся отказ Telegram по
            # этому боту не видел НИКТО: ни владелец (он думает, что не
            # повезло), ни тот, кто смотрит логи. warning, не exception:
            # исключение здесь ожидаемое, стек ничего не добавит.
            log.warning("bot_commands telegram unavailable uid=%d bot=%d", uid, bot_id)
            return _err("Не удалось получить команды из Telegram. Повторите попытку.", 503)
        except Exception as exc:
            log.exception("bot_commands get_my_commands uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        return _json_resp({"commands": cmds})

    async def set_bot_commands(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            body = await request.json()
            commands = body.get("commands", [])
            if not isinstance(commands, list):
                return _err("Команды должны быть списком", 400)
            for c in commands:
                if not isinstance(c, dict) or not c.get("command") or not c.get("description"):
                    return _err("У каждой команды должны быть имя и описание", 400)
                if len(c["command"]) > 32 or len(c["description"]) > 256:
                    return _err("Команда или описание слишком длинные", 400)
        except Exception:
            return _err("Неверное тело запроса", 400)
        try:
            row = await pool.fetchrow(
                "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL AND is_active",
                bot_id, uid,
            )
        except Exception as exc:
            log.exception("set_bot_commands uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Не найдено", 404)
        try:
            from services import bot_api
            import aiohttp as _ahttp
            async with _ahttp.ClientSession() as sess:
                if commands:
                    ok = await bot_api.set_my_commands(sess, row["token"], commands)
                else:
                    ok = await bot_api.delete_my_commands(sess, row["token"])
        except Exception as exc:
            log.exception("set_bot_commands tg_api uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if ok:
            return _json_resp({"ok": True, "count": len(commands)})
        return _err("Telegram отклонил запрос", 500)

    async def bot_profile(request: web.Request) -> web.Response:
        """Изменить профиль бота: имя, описание, краткое описание (Bot API)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        name = (body.get("name") or "").strip()[:64]
        description = (body.get("description") or "").strip()[:512]
        short_description = (body.get("short_description") or "").strip()[:120]
        if not (name or description or short_description):
            return _err("Укажите хотя бы одно поле", 400)
        row = await _safe_fetchrow(pool,
            "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL AND is_active", bot_id, uid)
        if not row:
            return _err("Бот не найден", 404)
        try:
            from services.token_vault import decrypt_token as _dt
            token = _dt(row["token"])
        except Exception:
            token = row["token"]
        import aiohttp as _aio
        results: dict = {}
        calls = []
        if name:
            calls.append(("setMyName", {"name": name}, "name"))
        if description:
            calls.append(("setMyDescription", {"description": description}, "description"))
        if short_description:
            calls.append(("setMyShortDescription", {"short_description": short_description}, "short_description"))
        try:
            async with _aio.ClientSession() as sess:
                for method, params, key in calls:
                    try:
                        async with sess.post(
                            f"https://api.telegram.org/bot{token}/{method}",
                            json=params, timeout=_aio.ClientTimeout(total=10),
                        ) as resp:
                            jd = await resp.json()
                        results[key] = bool(jd.get("ok"))
                        if not jd.get("ok"):
                            results[key + "_error"] = jd.get("description", "error")
                    except Exception:
                        results[key] = False
                        results[key + "_error"] = "Не удалось получить ответ Telegram"
        except Exception as exc:
            log.exception("bot_profile uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        ok_any = any(v is True for k, v in results.items() if not k.endswith("_error"))
        return _json_resp({"ok": ok_any, "results": results})

    avatar_cache: OrderedDict[tuple[int, int], tuple[float, str | None]] = OrderedDict()
    avatar_slots = asyncio.Semaphore(4)

    def thumbnail_response(value: str | None) -> web.Response:
        response = _json_resp({"avatar": value})
        response.headers["Cache-Control"] = "private, no-store"
        return response

    async def bot_avatar_read(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Нужна авторизация", 401)
        raw_id = request.match_info.get("bot_id", "")
        if not re.fullmatch(r"[1-9][0-9]{0,18}", raw_id) or int(raw_id) > 2**63 - 1:
            return _err("Неверный идентификатор бота", 400)
        bot_id = int(raw_id)
        row = await _safe_fetchrow(
            pool, "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL",
            bot_id, uid)
        if not row:
            return _err("Бот не найден", 404)
        key = uid, bot_id
        cached = avatar_cache.get(key)
        if cached and cached[0] > time.monotonic():
            avatar_cache.move_to_end(key)
            return thumbnail_response(cached[1])
        if avatar_slots.locked():
            return thumbnail_response(None)
        value = None
        async with avatar_slots:
            try:
                from services.token_vault import decrypt_token

                token = decrypt_token(row["token"])
                if re.fullmatch(fr"{bot_id}:[A-Za-z0-9_-]+", token or ""):
                    data = await _telegram_bot_thumbnail(token, bot_id)
                    if data:
                        value = base64.b64encode(data).decode("ascii")
            except Exception:
                # URL and exception details may contain the credential.
                log.debug("bot thumbnail unavailable")
        avatar_cache[key] = (time.monotonic() + (300 if value else 30), value)
        avatar_cache.move_to_end(key)
        if len(avatar_cache) > 128:
            avatar_cache.popitem(last=False)
        return thumbnail_response(value)

    async def bot_avatar(request: web.Request) -> web.Response:
        """Сменить/удалить аватар бота (bot_api.set_photo/delete_my_photo — были мертвы).
        POST {photo_url}: скачать по URL (SSRF-гард) и загрузить. DELETE: удалить фото."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        row = await _safe_fetchrow(pool,
            "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL AND is_active", bot_id, uid)
        if not row:
            return _err("Бот не найден", 404)
        try:
            from services.token_vault import decrypt_token as _dt
            token = _dt(row["token"])
        except Exception:
            token = row["token"]
        from services import bot_api
        import aiohttp as _aio

        if request.method == "DELETE":
            try:
                async with _aio.ClientSession() as sess:
                    ok = await bot_api.delete_my_photo(sess, token)
                if ok:
                    avatar_cache.pop((uid, bot_id), None)
                return _json_resp({"ok": bool(ok)})
            except Exception as exc:
                log.exception("bot_avatar delete uid=%d bot=%d", uid, bot_id)
                return _owner_reason.response(exc, fallback="Ошибка удаления аватара")

        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        photo_url = (body.get("photo_url") or "").strip()
        # Здесь сервер скачивает по URL СРАЗУ (несколькими строками ниже),
        # поэтому нужен авторитетный гард с резолвом DNS, а не синтаксический.
        # is_safe_public_url по своей же документации ловит только литеральные
        # внутренние адреса: имя, которое резолвится в 169.254.169.254 или
        # 127.0.0.1, он пропускает — а это и есть SSRF на metadata-эндпоинт.
        if not await resolve_url_is_public(photo_url):
            return _err("Нужен публичный https URL картинки (внутренние адреса запрещены)", 400)
        try:
            from services.security import public_http_session

            # Соединитель не пускает во внутреннюю сеть и после переадресации:
            # проверка адреса выше её не видит (302 на 169.254.169.254).
            async with public_http_session() as sess:
                # Скачиваем с потолком размера (5 МБ) и таймаутом.
                async with sess.get(photo_url, timeout=_aio.ClientTimeout(total=15)) as resp:
                    if resp.status != 200:
                        return _err(f"Не удалось скачать картинку (HTTP {resp.status})", 400)
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if "image" not in ctype:
                        return _err("URL не является картинкой", 400)
                    data = await resp.content.read(5 * 1024 * 1024 + 1)
                    if len(data) > 5 * 1024 * 1024:
                        return _err("Картинка слишком большая (макс. 5 МБ)", 400)
                ok = await bot_api.set_photo(sess, token, data)
            if ok:
                avatar_cache.pop((uid, bot_id), None)
                return _json_resp({"ok": True})
            return _err("Telegram отклонил картинку (формат/размер)", 400)
        except Exception as exc:
            log.exception("bot_avatar set uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Ошибка установки аватара")

    async def bot_stats(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            owned = await pool.fetchval(
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid
            )
        except Exception as exc:
            log.exception("bot_stats uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not owned:
            return _err("Не найдено", 404)
        from database import db as _db
        try:
            stats = await _db.get_bot_stats(pool, bot_id)
            daily = await _db.get_audience_daily_growth(pool, bot_id, days=7)
        except Exception as exc:
            log.exception("bot_stats bot=%d uid=%d", bot_id, uid)
            return _owner_reason.response(exc)
        daily_list = [{"date": str(r["d"]), "count": int(r["cnt"])} for r in daily]
        return _json_resp({**stats, "daily_growth": daily_list})

    async def bot_add(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        token = validate_string(data.get("token"), max_len=200)
        if not token:
            return _err("Укажите токен бота", 400)
        if not validate_bot_token(token):
            return _err("Неверный формат токена. Пример: 1234567890:AAHxxxxxxxx...", 400)
        try:
            import aiohttp as _aio
            async with _aio.ClientSession() as _http:
                async with _http.get(
                    f"https://api.telegram.org/bot{token}/getMe",
                    timeout=_aio.ClientTimeout(total=10),
                ) as _resp:
                    me = await _resp.json()
            if not me.get("ok"):
                desc = me.get("description") or "неверный токен"
                return _err(f"Telegram отказал: {desc}", 400)
            bot_info = me["result"]
            bot_id = bot_info["id"]
            username = bot_info.get("username", "")
            first_name = bot_info.get("first_name", "")
            from database import db as _db
            # Лимит тарифа: enforce только для нового бота (повторное добавление
            # уже своего бота идемпотентно и не должно блокироваться).
            already_owned = await _safe_count(pool,
                "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2", bot_id, uid)
            if not already_owned:
                from bot.utils.subscription import get_bot_limit, get_effective_bot_count
                _lim = await get_bot_limit(pool, uid)
                if await get_effective_bot_count(pool, uid) >= _lim:
                    return _err(f"Достигнут лимит ботов ({_lim}) для вашего тарифа. Оформите подписку для снятия ограничений.", 403)
            result = await _db.add_bot(pool, token, bot_id, username, first_name, uid)
            if result == "taken":
                return _err("Этот бот уже добавлен другим пользователем", 409)
            already = (result is False)
            if already:
                # Бот уже наш — значит человек, скорее всего, вставляет НОВЫЙ
                # токен взамен отозванного. Раньше здесь просто отвечали «уже
                # добавлен», токен не обновлялся, и бот продолжал молчать; а
                # единственный обходной путь — удалить и добавить заново —
                # стирал всю аудиторию (bot_users висит на ON DELETE CASCADE).
                # bot_id тот же, поэтому подписчики, воронки и правила целы.
                replaced = await _db.replace_bot_token(
                    pool, uid, bot_id, token, username, first_name)
                return _json_resp({
                    "ok": True, "already_exists": True,
                    "token_replaced": bool(replaced),
                    "bot_id": bot_id, "username": username, "first_name": first_name,
                })
            return _json_resp({
                "ok": True, "already_exists": False,
                "bot_id": bot_id, "username": username, "first_name": first_name,
            })
        except Exception as exc:
            log.exception("bot_add uid=%d", uid)
            return _owner_reason.response(exc)

    async def bot_remove(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        # Удаление, а не пауза: бот пропадает из списков и из работы. Пауза —
        # это PUT …/toggle. Раньше этот маршрут тоже только снимал is_active, и
        # «удалённый» бот оставался в списке с кнопкой «Вернуть в работу».
        try:
            from database import db as _db

            if not await _db.delete_bot(pool, bot_id, uid):
                return _err("Бот не найден", 404)
            return _json_resp({"ok": True, "deleted": True})
        except Exception as exc:
            log.exception("bot_remove uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    async def bot_webhook_info(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            row = await pool.fetchrow(
                "SELECT id, token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL AND is_active",
                bot_id, uid,
            )
        except Exception as exc:
            log.exception("bot_webhook_info uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Бот не найден", 404)
        try:
            import aiohttp as _ahttp
            async with _ahttp.ClientSession() as sess:
                from services import bot_api as _bapi
                info = await _bapi.get_webhook_info(sess, row["token"])
            if _get_uid(request) != uid:
                return _err("Сеанс завершён", 401)
            if not isinstance(info, dict) or not isinstance(info.get("url"), str):
                return _err("Telegram не подтвердил статус вебхука", 503)
            pending = info.get("pending_update_count")
            if type(pending) is not int or pending < 0:
                return _err("Telegram не подтвердил очередь обновлений", 503)
            # Telegram may have responded after a pause, token change or
            # reconnect. Render only diagnostics from the current owned row.
            try:
                current = await pool.fetchrow(
                    """SELECT username FROM managed_bots
                       WHERE id=$1 AND bot_id=$2 AND added_by=$3 AND token=$4
                         AND deleted_at IS NULL AND is_active""",
                    row["id"], bot_id, uid, row["token"], timeout=3,
                )
            except Exception as exc:
                log.warning("bot_webhook_info: current configuration read failed (%s)",
                            type(exc).__name__)
                return _err("Не удалось подтвердить текущие настройки бота", 503)
            if _get_uid(request) != uid:
                return _err("Сеанс завершён", 401)
            if current is None:
                return _err("Бот не найден", 404)
            return _json_resp({
                "url": info["url"],
                "pending_update_count": pending,
                "last_error_date": info.get("last_error_date"),
                "last_error_message": info.get("last_error_message", ""),
                "max_connections": info.get("max_connections", 0),
                "allowed_updates": info.get("allowed_updates", []),
                "bot_username": current["username"],
            })
        except Exception as exc:
            log.exception("bot_webhook_info uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    async def bot_webhook_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            row = await pool.fetchrow(
                "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL AND is_active", bot_id, uid
            )
        except Exception as exc:
            log.exception("bot_webhook_delete uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Бот не найден", 404)
        try:
            import aiohttp as _ahttp
            async with _ahttp.ClientSession() as sess:
                from services import bot_api as _bapi
                result = await _bapi.delete_webhook(sess, row["token"])
            if not isinstance(result, dict) or result.get("ok") is not True or result.get("result") is not True:
                return _err("Telegram не подтвердил отключение вебхука", 503)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("bot_webhook_delete uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    async def bots_scan_fleet(request: web.Request) -> web.Response:
        """Запустить скан флота на ботов (@BotFather /mybots по каждому аккаунту).

        Разрыв: скан ресурсов находил каналы и чаты, но ботов — никогда, и
        подключить бота можно было только вручную по токену. На живом флоте это
        «164 канала/чата, 32 аккаунта и 0 ботов»."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        acc_ids = [int(x) for x in (body.get("account_ids") or []) if str(x).isdigit()]
        # Пустой флот означал операцию, которая уходит в очередь только ради
        # ответа «⚠️ Нет аккаунтов с сессией для скана»: владелец видел «Скан
        # запущен», ждал и получал отказ. Отказ дешевле и честнее здесь.
        if not acc_ids:
            ready = await _safe_count(pool,
                "SELECT COUNT(*) FROM tg_accounts "
                "WHERE owner_id=$1 AND is_active=TRUE AND session_str IS NOT NULL", uid)
            if not ready:
                return _err("Сканировать нечем: ни одного активного аккаунта с сессией. "
                            "Добавьте аккаунт в разделе «Аккаунты».", 409)
        try:
            op_id = await _obus.submit(
                pool, uid, "scan_owned_bots", {"account_ids": acc_ids},
                total_items=len(acc_ids) or 1, label="Скан флота на ботов")
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        return _json_resp({"ok": True, "op_id": op_id})

    async def bots_connect_discovered(request: web.Request) -> web.Response:
        """Подключить найденных ботов пакетом (токены забирает у @BotFather).

        Без этого скан был тупиком: найденного бота видно, а подключить нечем —
        токена у него нет. Пустой usernames = подключить всех неподключённых.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        names = [u.lstrip("@") for u in _str_list(body.get("usernames"))]
        try:
            limit = max(1, min(50, int(body.get("limit") or _CONNECT_DISCOVERED_CAP)))
        except (TypeError, ValueError):
            limit = _CONNECT_DISCOVERED_CAP
        pending = await _safe_count(pool,
            "SELECT COUNT(*) FROM discovered_bots "
            "WHERE owner_id=$1 AND linked_bot_id IS NULL AND acc_id IS NOT NULL", uid)
        if not pending:
            return _err("Нечего подключать: найденных неподключённых ботов нет — "
                        "запустите скан флота", 409)
        try:
            op_id = await _obus.submit(
                pool, uid, "connect_discovered_bots",
                {"usernames": names, "limit": limit},
                total_items=len(names) or min(int(pending), limit),
                label="Подключение найденных ботов")
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        return _json_resp({"ok": True, "op_id": op_id,
                           "pending": int(pending)})

    async def bots_enable_b2b(request: web.Request) -> web.Response:
        """Queue explicit owner-scoped bots for the official Bot API settings method."""
        from services import bot_b2b_settings_job

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return _err("Не удалось разобрать запрос", 400)
        if not isinstance(body, dict) or set(body) - {"limit", "only_disabled"}:
            return _err("Неверные параметры операции", 400)
        limit = body.get("limit", 50)
        only_disabled = body.get("only_disabled", True)
        if type(limit) is not int or not 1 <= limit <= bot_b2b_settings_job.CAP or type(only_disabled) is not bool:
            return _err("Неверные параметры операции", 400)
        try:
            bot_ids, pending = await bot_b2b_settings_job.plan(
                pool, uid, limit=limit, only_disabled=only_disabled,
            )
        except Exception as exc:
            # Отказ без строки в логе — поломка, о которой не узнает никто:
            # владелец видит «временно недоступен», а причина нигде не осталась.
            log.warning("bots_b2b_settings: plan unavailable uid=%s error_type=%s",
                        uid, type(exc).__name__)
            return _err("Список подключённых ботов временно недоступен", 503)
        if not bot_ids:
            return _err("Нет подключённых ботов, которым нужно включить этот режим", 409)
        try:
            op_id = await _obus.submit(
                pool, uid, "enable_bot_settings_b2b",
                {"settings_bot_ids": bot_ids},
                total_items=len(bot_ids),
                label="Включение bot-to-bot")
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        return _json_resp({"ok": True, "op_id": op_id, "pending": int(pending)})

    async def bots_discovered_list(request: web.Request) -> web.Response:
        """Найденные на флоте боты: что есть, на каком аккаунте, подключён ли."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lim = _list_limit(request, 200, 500)
        off = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT d.username, d.acc_id, d.linked_bot_id, d.last_seen,
                      a.first_name, a.phone
                 FROM discovered_bots d
                 LEFT JOIN tg_accounts a ON a.id = d.acc_id
                WHERE d.owner_id=$1
                ORDER BY (d.linked_bot_id IS NULL) DESC, d.username, d.id
                LIMIT $2 OFFSET $3""", uid, lim, off)
        # Плитки «Найдено / Подключено / Осталось» считались по ЗАГРУЖЕННОЙ
        # странице: `total` равнялся длине куска, то есть пятистам при любом
        # числе найденных ботов, а «Осталось» выходило нулём ровно тогда, когда
        # неподключённые не влезли. Счёт — в базе, по всей выборке.
        _tally = await _safe_fetchrow(pool,
            "SELECT COUNT(*) AS n, COUNT(linked_bot_id) AS linked"
            " FROM discovered_bots WHERE owner_id=$1", uid)
        total_n = int((_tally or {}).get("n") or 0)
        connected_n = int((_tally or {}).get("linked") or 0)
        out = []
        for r in (rows or []):
            d = dict(r)
            d["last_seen"] = d["last_seen"].isoformat() if d.get("last_seen") else None
            d["connected"] = d.get("linked_bot_id") is not None
            d["account"] = d.get("first_name") or d.get("phone") or (
                f"#{d['acc_id']}" if d.get("acc_id") else "")
            out.append(d)
        return _json_resp({"ok": True, "bots": out,
                           "connected": connected_n,
                           **_page_meta(off, lim, len(out), total_n)})

    async def set_bot_swarm_api(request: web.Request) -> web.Response:
        """Включить или выключить бота в «Рое».

        Экран «Рой» показывал «🟢 В рою / ⚫ Выключен» и прямо отсылал владельца
        наружу: «Рой включается на карточке бота в Telegram-боте». Переключателя
        у мини-аппа не было — только у бота (`bot/handlers/swarm.py`).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id = validate_integer(request.match_info.get("bot_id"),
                                  min_val=1, max_val=2**63 - 1)
        if bot_id is None:
            return _err("Неверный идентификатор бота")
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if "enabled" not in body:
            return _err("Не указано, включать или выключать")
        enabled = bool(body["enabled"])
        res = await pool.execute(
            "UPDATE managed_bots SET swarm_enabled=$2 WHERE bot_id=$1 AND added_by=$3 AND deleted_at IS NULL",
            bot_id, enabled, uid,
        )
        if res == "UPDATE 0":
            return _err("Бот не найден", 404)
        return _json_resp({"ok": True, "enabled": enabled})

    async def set_bot_role_api(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            body = await request.json()
            role = str(body.get("role", "general")).strip()
            raw_cluster = body.get("cluster")
        except Exception:
            return _err("Неверный запрос", 400)
        valid_roles = ("entry", "conversion", "retention", "general")
        if role not in valid_roles:
            return _err("Роль бота: вход, конверсия, удержание или общая", 400)
        # Кластер МЕНЯЕТСЯ ТОЛЬКО когда его прислали. Раньше отсутствующий
        # кластер подставлялся значением по умолчанию, а экран сети шлёт одну
        # роль — и смена роли молча сбрасывала группу бота: он выпадал из
        # сетевых рассылок своего кластера, и нигде об этом не говорилось.
        cluster = (str(raw_cluster).strip()[:64]
                   if isinstance(raw_cluster, str) and raw_cluster.strip() else None)
        try:
            res = await pool.execute(
                "UPDATE managed_bots SET bot_role=$1, cluster=COALESCE($2, cluster) "
                "WHERE bot_id=$3 AND added_by=$4 AND deleted_at IS NULL",
                role, cluster, bot_id, uid,
            )
            if res == "UPDATE 0":
                return _err("Не найдено", 404)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("set_bot_role_api uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    async def relay_sessions_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            owned = await pool.fetchval(
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid
            )
        except Exception as exc:
            log.exception("relay_sessions_list ownership uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not owned:
            return _err("Не найдено", 404)
        limit = _list_limit(request, 50, 500)
        offset = _list_offset(request)
        try:
            rows = await pool.fetch(
                """SELECT id, user_id, username, first_name, last_activity, messages_count
                   FROM relay_sessions WHERE bot_id=$1
                   ORDER BY last_activity DESC, id DESC
                   LIMIT $2 OFFSET $3""",
                bot_id, limit, offset,
            )
        except Exception as exc:
            log.exception("relay_sessions uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        # Итог по всем диалогам бота, а не по показанной странице: у бота с
        # тысячей написавших список обрывался на пятидесятом молча, и диалог
        # старше пятидесятого был недостижим вовсе.
        total = await _safe_count(
            pool, "SELECT COUNT(*) FROM relay_sessions WHERE bot_id=$1", bot_id)
        return _json_resp({
            "total": total,
            "page": _page_meta(offset, limit, len(rows), total),
            "sessions": [
            {
                "id": r["id"],
                "user_id": r["user_id"],
                "username": r["username"] or "",
                "name": r["first_name"] or r["username"] or str(r["user_id"]),
                "last_activity": r["last_activity"].isoformat() if r["last_activity"] else None,
                "messages_count": r["messages_count"] or 0,
            }
            for r in rows
        ]})

    async def relay_toggle(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            body = await request.json()
            enabled = bool(body.get("enabled", True))
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            res = await pool.execute(
                "UPDATE managed_bots SET relay_enabled=$1 WHERE bot_id=$2 AND added_by=$3 AND deleted_at IS NULL",
                enabled, bot_id, uid,
            )
            if res == "UPDATE 0":
                return _err("Не найдено", 404)
            return _json_resp({"ok": True, "relay_enabled": enabled})
        except Exception as exc:
            log.exception("relay_toggle uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    # ── Языки бота (модуль «Гео-сеть») ──────────────────────────────────────
    # Общая основа — services/bot_localization: один список языков, запись с
    # причинами по-русски, сброс языка, черновой ИИ-перевод.

    async def _mg_bot_token(request: web.Request):
        """(uid, bot_id, token) своего активного бота или готовый ответ-ошибка."""
        uid = _get_uid(request)
        if not uid:
            return None, _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return None, _err("Неверный идентификатор бота", 400)
        try:
            row = await pool.fetchrow(
                "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL AND is_active",
                bot_id, uid,
            )
        except Exception as e:
            log.warning("multigeo db error: %s", e)
            return None, _owner_reason.response(e)
        if not row:
            return None, _err("Бот не найден", 404)
        return (uid, bot_id, row["token"]), None

    async def multigeo_get(request: web.Request) -> web.Response:
        ctx, err = await _mg_bot_token(request)
        if err:
            return err
        _uid, _bot_id, token = ctx
        import aiohttp as _aiohttp
        from services import bot_api as _bapi
        from services import bot_localization as _bl
        langs = [""] + _bl.LANG_CODES
        try:
            async with _aiohttp.ClientSession() as session:
                # Параллельно: последовательно это по три запроса на язык подряд.
                result = await _bapi.get_localized_profiles(
                    session, token, langs, concurrency=12)
        except Exception as exc:
            log.exception("multigeo_get")
            return _owner_reason.response(exc)
        for p in result:
            p["label"] = _bl.lang_label(p.get("lang") or "")
        return _json_resp({"profiles": result, **_bl.catalog()})

    async def multigeo_set(request: web.Request) -> web.Response:
        """Сохранить профиль одного языка.

        Пришедший ключ — записать, отсутствующий — не трогать. Пустое поле
        сбрасывает его только при `replace: true` (форма правки шлёт все три
        поля и сама решает, что значит пустое); без отметки пустое поле, как и
        раньше, не трогаем."""
        ctx, err = await _mg_bot_token(request)
        if err:
            return err
        _uid, _bot_id, token = ctx
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос")
        from services import bot_localization as _bl
        lang = _bl.normalize_lang(body.get("lang"))
        if lang is None:
            return _err("Неверный код языка", 400)
        fields = _bl.clean_fields(body)
        if body.get("replace") is not True:
            fields = {k: v for k, v in fields.items() if v}
        if not fields:
            return _err("Заполните хотя бы одно поле", 400)
        import aiohttp as _aiohttp
        try:
            async with _aiohttp.ClientSession() as session:
                res = await _bl.apply_profile(session, token, lang, fields)
        except Exception as exc:
            log.exception("multigeo_set")
            return _owner_reason.response(exc)
        if not res["ok"]:
            # errors — список ключей (прежний контракт экрана), reasons — почему.
            return _json_resp({"ok": False, "errors": list(res["errors"]),
                               "reasons": res["errors"], "saved": res["saved"]})
        return _json_resp({"ok": True, "saved": res["saved"]})

    async def multigeo_reset(request: web.Request) -> web.Response:
        """Убрать отдельный профиль языка: человек с этим языком снова видит
        профиль по умолчанию. Профиль по умолчанию так не убирается."""
        ctx, err = await _mg_bot_token(request)
        if err:
            return err
        _uid, _bot_id, token = ctx
        from services import bot_localization as _bl
        lang = _bl.normalize_lang(request.match_info.get("lang"))
        if lang is None:
            return _err("Неверный код языка", 400)
        if not lang:
            return _err("Профиль по умолчанию сбросить нельзя — его можно только изменить", 400)
        import aiohttp as _aiohttp
        try:
            async with _aiohttp.ClientSession() as session:
                res = await _bl.apply_profile(
                    session, token, lang, {f: "" for f in _bl.FIELDS})
        except Exception as exc:
            log.exception("multigeo_reset")
            return _owner_reason.response(exc)
        return _json_resp({"ok": res["ok"], "reasons": res["errors"]})

    async def multigeo_translate(request: web.Request) -> web.Response:
        """Черновой ИИ-перевод профиля на выбранные языки. В Telegram ничего
        не пишет: черновики возвращаются на экран, владелец правит и сохраняет."""
        ctx, err = await _mg_bot_token(request)
        if err:
            return err
        uid, _bot_id, token = ctx
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос")
        from services import bot_localization as _bl
        src_lang = _bl.normalize_lang(body.get("source_lang"))
        if src_lang is None:
            return _err("Неверный язык-источник", 400)
        targets: list[str] = []
        for x in (body.get("target_langs") or []):
            lc = _bl.normalize_lang(x)
            if lc and lc != src_lang and lc not in targets:
                targets.append(lc)
        if not targets:
            return _err("Выберите хотя бы один язык для перевода", 400)
        if len(targets) > 30:
            return _err("За один раз — не больше 30 языков", 400)
        import aiohttp as _aiohttp
        from services import bot_api as _bapi
        try:
            async with _aiohttp.ClientSession() as session:
                prof = await _bapi.get_localized_profiles(session, token, [src_lang])
        except Exception as exc:
            log.exception("multigeo_translate read")
            return _owner_reason.response(exc)
        source = prof[0] if prof else {}
        if not any((source.get(f) or "").strip() for f in _bl.FIELDS):
            return _err(f"У языка «{_bl.lang_label(src_lang)}» пустой профиль — переводить нечего", 400)
        try:
            res = await _bl.translate_profile(
                source, targets, owner_id=uid,
                translate_name=body.get("translate_name") is True)
        except Exception as exc:
            log.exception("multigeo_translate uid=%d", uid)
            return _owner_reason.response(exc)
        if not res["drafts"]:
            return _err("ИИ не ответил — проверьте подключение ИИ в настройках или повторите позже", 409)
        return _json_resp({"ok": True, "source": {f: source.get(f) or "" for f in _bl.FIELDS},
                           **res})

    async def multigeo_apply(request: web.Request) -> web.Response:
        """Сохранить профили нескольких языков разом (черновики перевода).
        Итог — по каждому языку отдельно: что сохранилось и почему нет."""
        ctx, err = await _mg_bot_token(request)
        if err:
            return err
        _uid, _bot_id, token = ctx
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        items = body.get("profiles") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items:
            return _err("Нет профилей для сохранения", 400)
        if len(items) > 30:
            return _err("За один раз — не больше 30 языков", 400)
        from services import bot_localization as _bl
        plan: list[tuple[str, dict]] = []
        seen: set[str] = set()
        for it in items:
            if not isinstance(it, dict):
                continue
            lang = _bl.normalize_lang(it.get("lang"))
            if lang is None or lang in seen:
                continue
            fields = {k: v for k, v in _bl.clean_fields(it).items() if v}
            if fields:
                seen.add(lang)
                plan.append((lang, fields))
        if not plan:
            return _err("Нет заполненных профилей для сохранения", 400)
        import aiohttp as _aiohttp
        results = []
        try:
            async with _aiohttp.ClientSession() as session:
                # Подряд, а не параллельно: setMy* у Telegram лимитирован
                # сильнее прочих методов, а флуд-паузу apply_profile отсыпает сам.
                for lang, fields in plan:
                    r = await _bl.apply_profile(session, token, lang, fields)
                    results.append({"lang": lang or "default",
                                    "label": _bl.lang_label(lang), **r})
        except Exception as exc:
            log.exception("multigeo_apply")
            return _owner_reason.response(exc)
        ok_n = sum(1 for r in results if r["ok"])
        return _json_resp({"ok": ok_n == len(results), "saved": ok_n,
                           "total": len(results), "results": results})

    async def multigeo_copy(request: web.Request) -> web.Response:
        """Перенести языковые профили бота на другие свои боты.

        Это массовое изменение профиля, поэтому оно идёт той же операцией
        bulk_bot_profile, что и экран «Массовый профиль»: по-ботный журнал,
        снимок «как было» и откат. Одна операция на язык — у каждой свой
        снимок и свой откат."""
        ctx, err = await _mg_bot_token(request)
        if err:
            return err
        uid, src_bot_id, token = ctx
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос")
        from services import bot_localization as _bl
        langs: list[str] = []
        for x in (body.get("langs") or []):
            lc = _bl.normalize_lang(x)
            if lc is not None and lc not in langs:
                langs.append(lc)
        if not langs:
            return _err("Выберите языки, которые переносить", 400)
        from services.security import selection_ids as _sel_ids
        # Перенос «на всех» без явного выбора не делаем: нет ключа — тоже ошибка.
        _picked, _serr = _sel_ids(body, "bot_ids", what="бот", cap=500)
        if _serr:
            return _err(_serr, 400)
        bot_ids = [b for b in (_picked or []) if b != src_bot_id]
        if not bot_ids:
            return _err("Выберите боты, на которые переносить", 400)
        try:
            _rows = await pool.fetch(
                "SELECT DISTINCT bot_id FROM managed_bots WHERE added_by=$1 "
                "AND is_active AND bot_id = ANY($2::bigint[])", uid, bot_ids)
        except Exception as exc:
            log.exception("multigeo_copy: выбор ботов uid=%d", uid)
            return _owner_reason.response(exc)
        live = {int(r["bot_id"]) for r in _rows}
        bot_ids = [b for b in bot_ids if b in live]
        if not bot_ids:
            return _err("Нет подходящих ботов", 400)
        import aiohttp as _aiohttp
        from services import bot_api as _bapi
        try:
            async with _aiohttp.ClientSession() as session:
                profs = await _bapi.get_localized_profiles(session, token, langs)
        except Exception as exc:
            log.exception("multigeo_copy read")
            return _owner_reason.response(exc)
        by_lang = {("" if p["lang"] == "default" else p["lang"]): p for p in profs}
        ops: list[dict] = []
        skipped: list[str] = []
        for lang in langs:
            p = by_lang.get(lang)
            fields = {f: (p.get(f) or "").strip() for f in _bl.FIELDS} if p else {}
            if not any(fields.values()):
                skipped.append(_bl.lang_label(lang))
                continue
            params = {**fields, "language_code": lang, "bot_ids": bot_ids,
                      "source_bot_id": src_bot_id}
            try:
                op_id = await _obus.submit(
                    pool, uid, "bulk_bot_profile", params, total_items=len(bot_ids),
                    label=f"Профиль ботов ({_bl.lang_label(lang)}): {len(bot_ids)} шт.")
            except PermissionError as exc:
                return _err(f"Перенос профилей доступен на тарифе "
                            f"«{getattr(exc, 'required_plan', '')}» и выше — продлите подписку", 403)
            except Exception as exc:
                log.exception("multigeo_copy submit uid=%d", uid)
                return _owner_reason.response(exc)
            if op_id:
                ops.append({"lang": lang or "default", "label": _bl.lang_label(lang),
                            "op_id": op_id})
        if not ops:
            return _err("У выбранных языков пустые профили — переносить нечего", 400)
        return _json_resp({"ok": True, "ops": ops, "bots": len(bot_ids),
                           "skipped": skipped})

    async def toggle_bot(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        # Явное состояние {"active": true|false} — чтобы «поставить на паузу»
        # не превращалось в «включить», если экран показывал устаревшее
        # состояние. Без тела — прежнее переключение. Удалённого бота пауза не
        # трогает: вернуть его можно только повторным добавлением токена.
        # can_read_body=False при живом теле терял {"active": false} — пауза
        # превращалась в «включить». Тело читаем всегда; его отсутствие —
        # прежнее переключение.
        want = None
        try:
            body = await request.json()
        except Exception:
            body = None
        if body is not None:
            if not isinstance(body, dict) or not isinstance(body.get("active"), bool):
                return _err("Укажите состояние бота", 400)
            want = body["active"]
        try:
            from database.db import toggle_managed_bot_with_history

            row = await toggle_managed_bot_with_history(pool, bot_id, uid, want)
            if not row:
                return _err("Бот не найден", 404)
            return _json_resp({"ok": True, "is_active": row["is_active"]})
        except Exception as exc:
            log.exception("toggle_bot")
            return _owner_reason.response(exc, fallback="Не удалось переключить бота")

    async def create_funnel(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid)
        if not owns:
            return _err("Бот не найден", 404)
        name = (body.get("name") or "").strip()
        trigger_type = body.get("trigger_type", "start")
        keyword = (body.get("keyword") or "").strip() or None
        first_message = (body.get("first_message") or "").strip()
        if not name:
            return _err("Нужно название")
        if trigger_type not in ("start", "keyword"):
            return _err("Тип триггера: команда /start или ключевое слово")
        if trigger_type == "keyword" and not keyword:
            return _err("Для триггера по ключевому слову нужно само слово")
        if not first_message:
            return _err("Нужно первое сообщение")
        try:
            async with pool.acquire() as conn:
                async with conn.transaction():
                    funnel_row = await conn.fetchrow(
                        "INSERT INTO funnels(bot_id, name, trigger_type, keyword) "
                        "SELECT $1,$2,$3,$4 FROM managed_bots WHERE bot_id=$1 AND added_by=$5 "
                        "AND deleted_at IS NULL FOR SHARE RETURNING id",
                        bot_id, name, trigger_type, keyword, uid)
                    if not funnel_row:
                        return _err("Бот не найден", 404)
                    funnel_id = funnel_row["id"]
                    await conn.execute(
                        "INSERT INTO funnel_steps(funnel_id, step_order, message_text, delay_minutes) VALUES($1,1,$2,0)",
                        funnel_id, first_message)
            return _json_resp({"ok": True, "funnel_id": funnel_id})
        except Exception as exc:
            log.exception("create_funnel bot=%d uid=%d", bot_id, uid)
            return _owner_reason.response(exc, fallback="Не удалось создать воронку")

    async def bot_audience_scan(request: web.Request) -> web.Response:
        """Собрать аудиторию бота из необработанных обновлений Telegram.

        Это умел только бот (меню «Аудитория» → «Сканировать»). В мини-аппе —
        ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3) — экран аудитории
        только ПОКАЗЫВАЛ базу: пополнить её тем, кто уже написал боту, было
        нечем (замыслы 8 и 9).

        Оффсет НЕ двигаем, как и в боте: сбор аудитории читает обновления, не
        подтверждая их. Иначе разобранные сообщения пропали бы для
        автоответчика — подписчик написал бы боту, попал в базу и не получил
        ни авто-ответа, ни воронки, ни ответа оператора.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, TypeError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        from database import db as _db
        try:
            row = await _db.get_bot(pool, bot_id, uid)
        except Exception as exc:
            log.exception("bot_audience_scan uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Бот не найден", 404)
        from services.token_vault import decrypt_token as _dt
        try:
            token = _dt(row["token"])
        except Exception:
            log.warning("bot_audience_scan: токен бота %s не расшифрован", bot_id)
            token = ""
        if not token:
            return _err("Токен бота недоступен — переподключите бота", 409)
        from services import bot_api as _api
        try:
            start_offset = await _db.get_update_offset(pool, bot_id)
            async with asyncio.timeout(60), aiohttp.ClientSession() as http:
                users, last_id = await _api.scan_all_users(
                    http, token, start_offset=start_offset)
        except _api.UpdatesUnavailable as exc:
            # Телеграм не отдаёт обновления, пока у бота стоит вебхук. Это не
            # сбой сервера: текст самого исключения — готовое объяснение
            # владельцу, и экран показывает его как причину, а не как падение.
            reason = str(exc).strip() or ("Telegram не отдаёт обновления этому боту. "
                                          "Снимите вебхук и попробуйте снова.")
            return _json_resp({"scanned": False, "reason": reason})
        except asyncio.TimeoutError:
            return _json_resp({"scanned": False,
                               "reason": "Telegram не ответил вовремя. "
                                         "Попробуйте ещё раз через минуту."})
        except Exception as exc:
            log.exception("bot_audience_scan uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        try:
            # Сколько людей ДОБАВИЛОСЬ — это разница в базе до и после.
            # Сам upsert возвращает число затронутых строк: при повторном
            # сборе того же хвоста getUpdates он вернул бы столько же, и
            # экран соврал бы владельцу «+N новых», хотя не пришёл никто.
            before = await _db.get_audience_count(pool, bot_id)
            if users:
                await _db.upsert_users(pool, bot_id, users)
            total = await _db.get_audience_count(pool, bot_id)
        except Exception as exc:
            log.exception("bot_audience_scan persist uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)
        return _json_resp({"scanned": True, "seen": len(users or ()),
                           "added": max(0, int(total or 0) - int(before or 0)),
                           "total": int(total or 0),
                           "last_update_id": last_id, "reason": ""})

    async def bot_audience(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid)
        if not owns:
            return _err("Бот не найден", 404)
        total = await _safe_count(pool, "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1", bot_id)
        active = await _safe_count(pool, "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND is_active=true", bot_id)
        new_today = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND first_seen >= now()-INTERVAL '1 day'", bot_id)
        new_7d = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND first_seen >= now()-INTERVAL '7 days'", bot_id)
        new_30d = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND first_seen >= now()-INTERVAL '30 days'", bot_id)
        # Growth by day (last 14 days)
        growth = await _safe_fetch(pool,
            """SELECT DATE(first_seen) AS day, COUNT(*) AS new_users
               FROM bot_users WHERE bot_id=$1 AND first_seen >= now()-INTERVAL '14 days'
               GROUP BY day ORDER BY day""", bot_id)
        # Tags distribution
        tags = await _safe_fetch(pool,
            """SELECT tag, COUNT(*) AS cnt FROM user_tags WHERE bot_id=$1
               GROUP BY tag ORDER BY cnt DESC LIMIT 10""", bot_id)
        return _json_resp({
            "total": total, "active": active,
            "new_today": new_today, "new_7d": new_7d, "new_30d": new_30d,
            "growth": growth, "tags": tags,
        })

    async def bot_schedules(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid)
        if not owns:
            return _err("Бот не найден", 404)
        # Страницами и с общим числом: было жёсткое LIMIT 20 по времени
        # отправки, то есть у бота с регулярной рассылкой экран показывал
        # последние двадцать как всё расписание.
        limit = _list_limit(request, 20, 200)
        offset = _list_offset(request)
        total = await _safe_count(
            pool, "SELECT COUNT(*) FROM scheduled_broadcasts WHERE bot_id=$1", bot_id)
        rows = await _safe_fetch(pool,
            """SELECT id, message_text, execute_at, status, created_at,
                      COALESCE(repeat_interval_min, 0) AS repeat_interval_min
               FROM scheduled_broadcasts WHERE bot_id=$1
               ORDER BY execute_at DESC, id DESC
               LIMIT $2 OFFSET $3""", bot_id, limit, offset)
        return _json_resp({
            "schedules": rows,
            "page": _page_meta(offset, limit, len(rows or []), total),
        })

    async def create_schedule(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        text = _text(body.get("text"))
        execute_at = _text(body.get("execute_at"))
        if not text:
            return _err("Нужен текст")
        if not execute_at:
            return _err("Нужно время запуска в формате ISO")
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid)
        if not owns:
            return _err("Бот не найден", 404)
        try:
            import datetime
            dt = datetime.datetime.fromisoformat(execute_at.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                import datetime as _dt
                dt = dt.replace(tzinfo=_dt.timezone.utc)
        except ValueError:
            return _err("Время запуска должно быть в формате ISO, например 2025-12-31T15:00:00Z")
        repeat_min = schedule_repeat_minutes(body.get("repeat"))
        try:
            try:
                row = await pool.fetchrow(
                    "INSERT INTO scheduled_broadcasts(bot_id, message_text, execute_at, created_by, repeat_interval_min) "
                    "SELECT $1,$2,$3,$4,$5 FROM managed_bots WHERE bot_id=$1 AND added_by=$4 "
                    "AND deleted_at IS NULL FOR SHARE RETURNING id",
                    bot_id, text, dt, uid, repeat_min)
            except asyncpg.UndefinedColumnError:
                # schema_v145 ещё не применена — падаем на одноразовое.
                row = await pool.fetchrow(
                    "INSERT INTO scheduled_broadcasts(bot_id, message_text, execute_at, created_by) "
                    "SELECT $1,$2,$3,$4 FROM managed_bots WHERE bot_id=$1 AND added_by=$4 "
                    "AND deleted_at IS NULL FOR SHARE RETURNING id",
                    bot_id, text, dt, uid)
            if not row:
                return _err("Бот не найден", 404)
            return _json_resp({"ok": True, "id": row["id"], "repeat_min": repeat_min})
        except Exception as exc:
            log.exception("create_schedule bot=%d uid=%d", bot_id, uid)
            return _owner_reason.response(exc, fallback="Не удалось создать расписание")

    async def bots_check_all(request: web.Request) -> web.Response:
        """Проверить живость всех ботов владельца: getMe по каждому токену.

        Только чтение, ничего не удаляет. Возвращает статус каждого бота
        (alive/dead/unknown), чтобы владелец видел, кого можно снести.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        rows = await _safe_fetch(
            pool,
            "SELECT bot_id, username, first_name, token FROM managed_bots "
            "WHERE added_by=$1 AND deleted_at IS NULL ORDER BY bot_id", uid)
        rows = rows or []
        if not rows:
            return _json_resp({"bots": [], "alive": 0, "dead": 0, "unknown": 0})
        from services import bot_api
        import aiohttp as _aio
        tokens = [r["token"] for r in rows]
        try:
            async with _aio.ClientSession() as sess:
                statuses = await bot_api.batch_check_alive(sess, tokens)
        except Exception as exc:
            log.exception("bots_check_all uid=%d", uid)
            return _owner_reason.response(exc)
        out = []
        counts = {bot_api.BOT_ALIVE: 0, bot_api.BOT_DEAD: 0, bot_api.BOT_UNKNOWN: 0}
        for r, st in zip(rows, statuses):
            counts[st] = counts.get(st, 0) + 1
            out.append({"bot_id": int(r["bot_id"]), "username": r["username"],
                        "first_name": r["first_name"], "status": st})
        return _json_resp({"bots": out,
                           "alive": counts[bot_api.BOT_ALIVE],
                           "dead": counts[bot_api.BOT_DEAD],
                           "unknown": counts[bot_api.BOT_UNKNOWN]})

    def _parse_bot_ids(raw) -> list[int] | None:
        """Список bot_id из тела запроса, либо None при негодном вводе."""
        if not isinstance(raw, list) or not raw:
            return None
        try:
            return [int(x) for x in raw]
        except (TypeError, ValueError):
            return None

    def _profile_targets(body) -> "tuple[list[int] | None, str | None]":
        """Кого меняет массовая правка профиля: (bot_ids | None=все, ошибка).

        «Все боты» — только ЯВНО (`all: true`). Раньше пустой или
        отсутствующий список означал «все», и это стоило владельцу правки ВСЕХ
        ботов: окно профиля одного бота делило id с массовым окном, на экран
        вставало массовое, оно слало `bot_ids: []` — и описание одного бота
        уходило на весь парк. Отсутствие выбора — это ошибка, а не «все».
        """
        if body.get("all") is True:
            return None, None
        raw = body.get("bot_ids")
        bot_ids = _parse_bot_ids(raw)
        if not bot_ids:
            return None, "Не выбран ни один бот"
        return bot_ids, None

    async def bots_bulk_delete(request: web.Request) -> web.Response:
        """Убрать выбранных ботов владельца, сохранив аудиторию."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Некорректный запрос", 400)
        bot_ids, error = selection_ids(body, "bot_ids", what="бот")
        if error or not bot_ids or any(tg_id(bot_id, positive=True) is None for bot_id in bot_ids):
            return _err(error or "Выберите ботов с действительными идентификаторами", 400)
        try:
            from database.db import delete_bots, record_manual_action

            removed = await delete_bots(pool, uid, bot_ids)
            if removed:
                await record_manual_action(
                    pool, uid, "bots_bulk_delete",
                    target=",".join(str(bot_id) for bot_id in removed[:50]))
            return _json_resp({"ok": True, "deleted": len(removed), "requested": len(bot_ids)})
        except Exception as exc:
            log.exception("bots_bulk_delete uid=%d n=%d", uid, len(bot_ids))
            return _owner_reason.response(exc)

    async def bots_mass_preview(request: web.Request) -> web.Response:
        """Сколько тронет каждое массовое действие вкладки «Боты» — ДО запуска.

        Три кнопки обещали работу и молчали о её объёме: «Спросить @BotFather на
        каждом аккаунте флота» не называла число аккаунтов и запускалась на
        пустом флоте (операция уходила в очередь, чтобы вернуть «нет аккаунтов с
        сессией»); «Подключить найденных ботов?» обещала всех, а подключает
        пачку не больше `connect_cap` за раз; «Проверить ботов» молчала и о
        числе ботов, и о том, что боты на паузе проверки не проверяются вовсе.
        Один снимок на все три: экран один, и лишние запросы ему ни к чему.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            scan_accounts = await _safe_count(pool,
                "SELECT COUNT(*) FROM tg_accounts "
                "WHERE owner_id=$1 AND is_active=TRUE AND session_str IS NOT NULL", uid)
            scan_busy = await _safe_count(pool,
                "SELECT COUNT(*) FROM tg_accounts "
                "WHERE owner_id=$1 AND is_active=TRUE AND session_str IS NOT NULL "
                "AND COALESCE(in_operation, FALSE)", uid)
            connect_pending = await _safe_count(pool,
                "SELECT COUNT(*) FROM discovered_bots "
                "WHERE owner_id=$1 AND linked_bot_id IS NULL AND acc_id IS NOT NULL", uid)
            cleanup_checked = await _safe_count(pool,
                "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
                "AND deleted_at IS NULL AND NOT cleanup_paused", uid)
            cleanup_paused = await _safe_count(pool,
                "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
                "AND deleted_at IS NULL AND cleanup_paused", uid)
            return _json_resp({
                "scan_accounts": int(scan_accounts or 0), "scan_busy": int(scan_busy or 0),
                "connect_pending": int(connect_pending or 0), "connect_cap": _CONNECT_DISCOVERED_CAP,
                "cleanup_checked": int(cleanup_checked or 0),
                "cleanup_paused": int(cleanup_paused or 0),
            })
        except Exception as exc:
            log.exception("bots_mass_preview uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось посчитать, скольких затронет действие")

    async def bots_cleanup_dead(request: web.Request) -> web.Response:
        """Скрыть ботов с подтверждённо отозванным токеном, сохранив данные."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from database.db import delete_bots, record_manual_action
        from services import bot_api
        import aiohttp as _aio

        try:
            rows = await pool.fetch(
                "SELECT bot_id, token FROM managed_bots WHERE added_by=$1 "
                "AND deleted_at IS NULL AND NOT cleanup_paused ORDER BY bot_id", uid)
            statuses = []
            if rows:
                async with _aio.ClientSession() as sess:
                    statuses = await bot_api.batch_check_alive(sess, [r["token"] for r in rows])
            if len(rows) != len(statuses):
                return _err("Проверка вернула неполный результат. Повторите проверку.", 409)

            checked_tokens = {row["bot_id"]: row["token"] for row, status in zip(rows, statuses)
                              if status == bot_api.BOT_DEAD}
            removed = []
            if checked_tokens:
                removed = await delete_bots(pool, uid, list(checked_tokens), checked_tokens=checked_tokens)
            if removed:
                await record_manual_action(
                    pool, uid, "bots_cleanup_dead",
                    target=",".join(str(bot_id) for bot_id in removed[:50]))
            return _json_resp({
                "checked": len(rows), "deleted": len(removed), "dead": len(checked_tokens),
                "unknown": statuses.count(bot_api.BOT_UNKNOWN), "alive": statuses.count(bot_api.BOT_ALIVE),
                "deleted_ids": removed, "changed_since_check": len(checked_tokens) - len(removed),
            })
        except Exception as exc:
            # Сетевое исключение может содержать URL с токеном.
            log.warning("bots_cleanup_dead uid=%d error=%s", uid, type(exc).__name__)
            return _owner_reason.response(exc)

    async def bots_bulk_profile(request: web.Request) -> web.Response:
        """Массово изменить профиль выбранных (или ВСЕХ) ботов владельца:
        имя, описание, короткое описание (Bot API) и приветствие на /start.

        Пустое поле — не трогаем. Цели — `bot_ids`; ВСЕ боты только при явном
        `all: true` (см. _profile_targets). Ставит операцию bulk_bot_profile (по-ботный журнал, прогресс,
        идемпотентность — в исполнителе)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Некорректный запрос", 400)

        def _field(key: str, cap: int) -> str:
            v = body.get(key)
            return "" if v is None else str(v).strip()[:cap]

        name = _field("name", 64)
        description = _field("description", 512)
        short_description = _field("short_description", 120)
        greeting = _field("greeting", 4096)
        if not (name or description or short_description or greeting):
            return _err("Укажите хотя бы одно поле: имя, описание или приветствие", 400)

        bot_ids, _terr = _profile_targets(body)   # None — «все», только по all:true
        if _terr:
            return _err(_terr, 400)

        if bot_ids:
            # В операцию пишем только тех выбранных, кто реально есть и активен:
            # иначе в карточке «Профиль ботов: 87 шт.», а в параметрах
            # «Боты: 89» — удалённые/выключенные боты из выбора, которых
            # исполнитель всё равно пропустит.
            try:
                _rows = await pool.fetch(
                    "SELECT DISTINCT bot_id FROM managed_bots WHERE added_by=$1 "
                    "AND is_active AND bot_id = ANY($2::bigint[])", uid, bot_ids)
                _live = {int(r["bot_id"]) for r in _rows}
                bot_ids = [b for b in dict.fromkeys(bot_ids) if b in _live]
            except Exception as exc:
                log.exception("bots_bulk_profile: выбор ботов uid=%d", uid)
                return _owner_reason.response(exc)
            cnt = len(bot_ids)
            if not cnt:
                return _err("Нет подходящих ботов", 400)
        else:
            cnt = await _safe_count(
                pool, "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 AND is_active", uid)
        if not cnt:
            return _err("Нет подходящих ботов", 400)

        params = {"name": name, "description": description,
                  "short_description": short_description, "greeting": greeting}
        if bot_ids:
            params["bot_ids"] = bot_ids
        else:
            # «Все боты» записывается в операцию явно: исполнитель без выбора и
            # без этой отметки править никого не станет (см. _exec_bulk_bot_profile).
            params["all"] = True
        try:
            op_id = await _obus.submit(
                pool, uid, "bulk_bot_profile", params,
                total_items=int(cnt), label=f"Профиль ботов: {cnt} шт.")
        except PermissionError as exc:
            return _err(f"Массовое изменение профиля доступно на тарифе "
                        f"«{getattr(exc, 'required_plan', '')}» и выше — продлите подписку", 403)
        except Exception as exc:
            log.exception("bots_bulk_profile uid=%d", uid)
            return _owner_reason.response(exc)
        if not op_id:
            return _err("Не удалось поставить операцию", 500)
        return _json_resp({"ok": True, "op_id": op_id, "count": int(cnt)})

    async def bots_profile_preview(request: web.Request) -> web.Response:
        """Предпросмотр массового изменения профиля: «было → станет» по образцу
        выбранных ботов, ДО применения. Текущие значения читаются из Telegram у
        НЕБОЛЬШОГО образца (чтобы не ждать сотни запросов и не ловить флуд) —
        остальные показываем числом. Полную подстраховку даёт откат."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Некорректный запрос", 400)

        def _field(key: str, cap: int) -> str:
            v = body.get(key)
            return "" if v is None else str(v).strip()[:cap]

        after = {"name": _field("name", 64), "description": _field("description", 512),
                 "short_description": _field("short_description", 120),
                 "greeting": _field("greeting", 4096)}
        after = {k: v for k, v in after.items() if v}
        if not after:
            return _err("Укажите хотя бы одно поле", 400)

        bot_ids, _terr = _profile_targets(body)   # None — «все», только по all:true
        if _terr:
            return _err(_terr, 400)
        if bot_ids:
            total = await _safe_count(
                pool, "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
                "AND is_active AND bot_id = ANY($2::bigint[])", uid, bot_ids)
            rows = await _safe_fetch(
                pool, "SELECT bot_id, token, first_name, username FROM managed_bots "
                "WHERE added_by=$1 AND is_active AND bot_id = ANY($2::bigint[]) ORDER BY bot_id LIMIT 8",
                uid, bot_ids)
        else:
            total = await _safe_count(
                pool, "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 AND is_active", uid)
            rows = await _safe_fetch(
                pool, "SELECT bot_id, token, first_name, username FROM managed_bots "
                "WHERE added_by=$1 AND is_active ORDER BY bot_id LIMIT 8", uid)
        if not total:
            return _err("Нет подходящих ботов", 400)
        from services.token_vault import decrypt_token
        from services import bot_api
        import aiohttp as _aio

        async def _before_of(sess, r) -> dict:
            tok = decrypt_token(r["token"])
            out: dict = {}
            try:
                if "name" in after:
                    out["name"] = await bot_api.get_my_name(sess, tok)
                if "description" in after:
                    out["description"] = await bot_api.get_my_description(sess, tok)
                if "short_description" in after:
                    out["short_description"] = await bot_api.get_my_short_description(sess, tok)
            except Exception:
                pass
            if "greeting" in after:
                out["greeting"] = await _safe_fetchrow(
                    pool, "SELECT response_text FROM auto_replies WHERE bot_id=$1 "
                    "AND trigger_type='start' ORDER BY id LIMIT 1", r["bot_id"])
                out["greeting"] = (out["greeting"] or {}).get("response_text", "") if out["greeting"] else ""
            return {"bot_id": r["bot_id"],
                    "title": r["first_name"] or (("@" + r["username"]) if r["username"] else str(r["bot_id"])),
                    "before": out}

        targets = []
        try:
            async with _aio.ClientSession() as sess:
                targets = await asyncio.gather(*[_before_of(sess, r) for r in (rows or [])])
        except Exception:
            log.exception("bots_profile_preview uid=%d", uid)
        return _json_resp({"total": int(total), "shown": len(targets),
                           "after": after, "targets": list(targets)})

    async def bots_bulk_profile_rollback_preview(request: web.Request) -> web.Response:
        """Скольким ботам вернёт прежний профиль откат — ДО запуска.

        Кнопка «Вернуть прежние имя/описание/приветствие у изменённых ботов?»
        называла число ПОСЛЕ запуска, в тосте. До запуска владелец не знал,
        тронет откат трёх ботов или триста, а откат профиля — действие по живым
        ботам, видимое их подписчикам.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            src_op_id = int(request.query.get("op_id") or 0)
        except (TypeError, ValueError):
            return _err("Неверная операция", 400)
        if not src_op_id:
            return _err("Не указана операция для отката", 400)
        cnt = await _safe_count(
            pool, "SELECT COUNT(*) FROM bulk_edit_snapshots "
            "WHERE owner_id=$1 AND op_id=$2 AND entity_type='bot' AND reverted_at IS NULL",
            uid, src_op_id)
        return _json_resp({"count": int(cnt or 0)})

    async def bots_bulk_profile_rollback(request: web.Request) -> web.Response:
        """Откатить массовое изменение профиля ботов (вернуть как было).

        Берёт op_id операции применения, проверяет, что снимок принадлежит
        владельцу и ещё не откачен, и ставит операцию отката."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Некорректный запрос", 400)
        try:
            src_op_id = int(body.get("op_id") or 0)
        except (TypeError, ValueError):
            return _err("Неверная операция", 400)
        if not src_op_id:
            return _err("Не указана операция для отката", 400)
        cnt = await _safe_count(
            pool, "SELECT COUNT(*) FROM bulk_edit_snapshots "
            "WHERE owner_id=$1 AND op_id=$2 AND entity_type='bot' AND reverted_at IS NULL",
            uid, src_op_id)
        if not cnt:
            return _err("Нечего откатывать: снимок не найден или уже откачен", 400)
        try:
            op_id = await _obus.submit(
                pool, uid, "bulk_bot_profile_rollback", {"source_op_id": src_op_id},
                total_items=int(cnt), label=f"Откат профиля ботов: {cnt} шт.")
        except PermissionError as exc:
            return _err(f"Откат доступен на тарифе "
                        f"«{getattr(exc, 'required_plan', '')}» и выше — продлите подписку", 403)
        except Exception as exc:
            log.exception("bots_bulk_profile_rollback uid=%d src=%d", uid, src_op_id)
            return _owner_reason.response(exc)
        if not op_id:
            return _err("Не удалось поставить откат", 500)
        return _json_resp({"ok": True, "op_id": op_id, "count": int(cnt)})

    app.router.add_get("/api/miniapp/bots", bots)
    app.router.add_post("/api/miniapp/bots/check_all", bots_check_all)
    app.router.add_post("/api/miniapp/bots/bulk_delete", bots_bulk_delete)
    app.router.add_post("/api/miniapp/bots/bulk_profile", bots_bulk_profile)
    app.router.add_post("/api/miniapp/bots/profile_preview", bots_profile_preview)
    app.router.add_post("/api/miniapp/bots/bulk_profile_rollback", bots_bulk_profile_rollback)
    app.router.add_get("/api/miniapp/bots/bulk_profile_rollback/preview",
                       bots_bulk_profile_rollback_preview)
    app.router.add_get("/api/miniapp/bots/mass/preview", bots_mass_preview)
    app.router.add_post("/api/miniapp/bots/cleanup_dead", bots_cleanup_dead)
    app.router.add_post("/api/miniapp/bot/add", bot_add)
    app.router.add_delete("/api/miniapp/bot/{bot_id}", bot_remove)
    app.router.add_get("/api/miniapp/bot/{bot_id}", bot_detail)
    app.router.add_get("/api/miniapp/bot/{bot_id}/auto_replies", bot_auto_replies)
    app.router.add_post("/api/miniapp/bot/{bot_id}/auto_reply", create_auto_reply)
    app.router.add_put("/api/miniapp/auto_reply/{reply_id}", update_auto_reply)
    app.router.add_get("/api/miniapp/bot/{bot_id}/funnels", bot_funnels)
    app.router.add_get("/api/miniapp/bot/{bot_id}/subscribers", bot_subscribers)
    app.router.add_get("/api/miniapp/bot/{bot_id}/subscribers/export", bot_subscribers_export)
    app.router.add_post("/api/miniapp/bot/{bot_id}/subscriber/{user_id}/tag", bot_subscriber_tag)
    app.router.add_get("/api/miniapp/bot/{bot_id}/tags", bot_tags)
    app.router.add_patch("/api/miniapp/bot/{bot_id}/tag", bot_tag_rename)
    app.router.add_delete("/api/miniapp/bot/{bot_id}/tag", bot_tag_delete)
    app.router.add_post("/api/miniapp/bot/{bot_id}/subscribers/tag_all", bot_subscribers_tag_all)
    app.router.add_put("/api/miniapp/bot/{bot_id}/toggle", toggle_bot)
    app.router.add_post("/api/miniapp/bot/{bot_id}/funnel", create_funnel)
    app.router.add_get("/api/miniapp/bot/{bot_id}/audience", bot_audience)
    app.router.add_post("/api/miniapp/bot/{bot_id}/audience/scan", bot_audience_scan)
    app.router.add_get("/api/miniapp/bot/{bot_id}/schedules", bot_schedules)
    app.router.add_post("/api/miniapp/bot/{bot_id}/schedule", create_schedule)
    app.router.add_get("/api/miniapp/bot/{bot_id}/deeplinks", bot_deeplinks)
    app.router.add_post("/api/miniapp/bot/{bot_id}/deeplink", create_deeplink)
    app.router.add_get("/api/miniapp/bot/{bot_id}/engagement", bot_engagement)
    app.router.add_get("/api/miniapp/bot/{bot_id}/stats", bot_stats)
    app.router.add_get("/api/miniapp/bot/{bot_id}/note", bot_note)
    app.router.add_put("/api/miniapp/bot/{bot_id}/note", save_bot_note)
    app.router.add_put("/api/miniapp/bot/{bot_id}/extra_username", set_bot_extra_username)
    app.router.add_get("/api/miniapp/bot/{bot_id}/commands", bot_commands)
    app.router.add_put("/api/miniapp/bot/{bot_id}/commands", set_bot_commands)
    app.router.add_post("/api/miniapp/bot/{bot_id}/profile", bot_profile)
    app.router.add_get("/api/miniapp/bot/{bot_id}/avatar", bot_avatar_read, allow_head=False)
    app.router.add_post("/api/miniapp/bot/{bot_id}/avatar", bot_avatar)
    app.router.add_delete("/api/miniapp/bot/{bot_id}/avatar", bot_avatar)
    app.router.add_put("/api/miniapp/bot/{bot_id}/role", set_bot_role_api)
    app.router.add_post("/api/miniapp/bot/{bot_id}/swarm", set_bot_swarm_api)
    async def relay_session_close(request: web.Request) -> web.Response:
        """Закрыть диалог «Входящих» (в боте: «🗑 Закрыть диалог»).

        Как и в боте, диалог удаляется вместе с перепиской (relay_messages
        ON DELETE CASCADE). Новое сообщение того же человека откроет новый.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            session_id = int(request.match_info["session_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор диалога", 400)
        try:
            gone = await pool.fetchval(
                """DELETE FROM relay_sessions rs USING managed_bots mb
                    WHERE rs.id=$1 AND mb.bot_id=rs.bot_id AND mb.added_by=$2
                      AND mb.deleted_at IS NULL
                RETURNING rs.id""", session_id, uid)
        except Exception as exc:
            log.exception("relay_session_close uid=%d sess=%d", uid, session_id)
            return _owner_reason.response(exc)
        if not gone:
            return _err("Диалог не найден", 404)
        return _json_resp({"ok": True})

    app.router.add_get("/api/miniapp/bot/{bot_id}/relay/sessions", relay_sessions_list)
    app.router.add_delete("/api/miniapp/relay/session/{session_id}", relay_session_close)
    app.router.add_put("/api/miniapp/bot/{bot_id}/relay/toggle", relay_toggle)
    app.router.add_get("/api/miniapp/bot/{bot_id}/multigeo", multigeo_get)
    app.router.add_post("/api/miniapp/bot/{bot_id}/multigeo", multigeo_set)
    app.router.add_delete("/api/miniapp/bot/{bot_id}/multigeo/{lang}", multigeo_reset)
    app.router.add_post("/api/miniapp/bot/{bot_id}/multigeo/translate", multigeo_translate)
    app.router.add_post("/api/miniapp/bot/{bot_id}/multigeo/apply", multigeo_apply)
    app.router.add_post("/api/miniapp/bot/{bot_id}/multigeo/copy", multigeo_copy)
    app.router.add_post("/api/miniapp/bots/scan_fleet", bots_scan_fleet)
    app.router.add_get("/api/miniapp/bots/discovered", bots_discovered_list)
    app.router.add_post("/api/miniapp/bots/connect_discovered", bots_connect_discovered)
    app.router.add_post("/api/miniapp/bots/enable_b2b", bots_enable_b2b)
    app.router.add_get("/api/miniapp/bot/{bot_id}/webhook", bot_webhook_info)
    app.router.add_delete("/api/miniapp/bot/{bot_id}/webhook", bot_webhook_delete)

    # ── Охрана чатов ────────────────────────────────────────────────────────
    # Модуль `services/chat_guard` (чистка системного шума, приветствие,
    # антиспам, капча, антифлуд, стоп-слова, ночной режим, ограничение
    # новичков, предупреждения) был подключён к ОДНОМУ входу — панели /guard
    # в боте. В мини-аппе его не было вовсе: ни экрана, ни ручки. То есть
    # настроить охрану своей группы владелец мог только из переписки с ботом,
    # а посмотреть, кому выданы предупреждения, не мог нигде.
    #
    # ОТДЕЛЬНО про скоуп: `chat_guard.get_chat/set_setting/toggle_setting`
    # принимают chat_id БЕЗ владельца — они писались под бота, где чат уже
    # опознан апдейтом. Здесь chat_id приходит из адреса, то есть его
    # перебирают, поэтому владелец проверяется калиткой с РАННИМ ВОЗВРАТОМ
    # (`_own_guard_chat`) до любого вызова движка.
    _GUARD_BOOL = (
        "clean_service", "clean_join", "clean_leave", "clean_other",
        "antispam_links", "antispam_forward", "captcha", "antiflood",
        "night_mode", "newbie_restrict",
    )
    # Числовые настройки и их разумные границы: сервер не должен принимать
    # «мьют на 10^9 минут» и «порог флуда 0», потому что это не настройка, а
    # выключенная защита с виду включённой.
    _GUARD_INT = {
        "welcome_ttl": (0, 3600), "max_warns": (1, 20),
        "mute_minutes": (1, 10080), "captcha_timeout": (10, 3600),
        "flood_count": (2, 100), "flood_window": (2, 600),
        "night_from": (0, 23), "night_to": (0, 23), "night_tz": (-12, 14),
        "newbie_minutes": (1, 1440),
    }
    _GUARD_CHOICE = {
        "warn_action": ("mute", "ban", "kick"),
        "captcha_action": ("kick", "ban"),
        "flood_action": ("mute", "warn", "delete"),
        "stopwords_action": ("delete", "warn", "mute"),
    }

    async def _own_guard_chat(chat_id: int, uid: int):
        """Калитка: чат под охраной И принадлежит этому владельцу, иначе None."""
        return await _safe_fetchrow(
            pool,
            "SELECT chat_id, title, username, is_active, settings FROM guard_chats "
            "WHERE chat_id=$1 AND owner_id=$2",
            chat_id, uid)

    async def guard_chats(request: web.Request) -> web.Response:
        """Чаты под охраной: состояние, ключевые настройки и число варнов."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import chat_guard
        limit = _list_limit(request, 50, 500)
        offset = _list_offset(request)
        try:
            # Страница берётся из БАЗЫ, а не срезом по всему списку: срез в
            # памяти тянул тысячу строк с jsonb-настройками, чтобы показать
            # пятьдесят, и вдобавок ехал по неоднозначной сортировке.
            page = await chat_guard.list_chats(pool, uid, limit=limit,
                                               offset=offset)
            total = await chat_guard.count_chats(pool, uid)
        except Exception as exc:
            log.exception("guard_chats uid=%d", uid)
            return _owner_reason.response(exc)
        out = []
        for r in page:
            st = r.get("settings") or {}
            try:
                warns = await chat_guard.count_warnings(pool, int(r["chat_id"]))
            except Exception:
                # Счётчик — украшение строки, а не её смысл: его сбой не должен
                # прятать от владельца сам чат.
                warns = 0
            out.append({
                "chat_id": r["chat_id"], "title": r.get("title") or "",
                "username": r.get("username") or "",
                "is_active": bool(r.get("is_active")),
                "warned": warns,
                "settings": st,
            })
        return _json_resp({"chats": out, "total": total,
                           "page": _page_meta(offset, limit, len(out), total),
                           "defaults": chat_guard.DEFAULT_SETTINGS})

    async def guard_chat_setting(request: web.Request) -> web.Response:
        """Изменить одну настройку охраны чата (или инвертировать тумблер)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        chat_id = tg_id(request.match_info.get("chat_id"))
        if not chat_id:
            return _err("Неверный идентификатор чата", 400)
        if not await _own_guard_chat(chat_id, uid):
            return _err("Этот чат не под вашей охраной", 404)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        key = str(body.get("key") or "").strip()
        from services import chat_guard
        if key not in chat_guard.DEFAULT_SETTINGS:
            return _err("Неизвестная настройка охраны", 400)
        try:
            if key in _GUARD_BOOL and "value" not in body:
                settings = await chat_guard.toggle_setting(pool, chat_id, key)
            else:
                raw = body.get("value")
                if key in _GUARD_BOOL:
                    value = bool(raw)
                elif key in _GUARD_INT:
                    lo, hi = _GUARD_INT[key]
                    num = validate_integer(raw, min_val=lo, max_val=hi)
                    if num is None:
                        return _err(f"Значение вне допустимого: от {lo} до {hi}", 400)
                    value = int(num)
                elif key in _GUARD_CHOICE:
                    value = str(raw or "").strip()
                    if value not in _GUARD_CHOICE[key]:
                        return _err("Такого действия нет", 400)
                elif key == "stopwords":
                    # Список слов: по строке на слово или массивом. Пустые и
                    # дубли отбрасываются, регистр снимается — движок ищет в
                    # нижнем регистре, и «СПАМ» иначе не сработал бы никогда.
                    src = raw if isinstance(raw, list) else str(raw or "").splitlines()
                    seen, value = set(), []
                    for w in src:
                        w = (validate_string(w, max_len=64) or "").lower().strip()
                        if w and w not in seen:
                            seen.add(w)
                            value.append(w)
                        if len(value) >= 200:
                            break
                elif key == "welcome_text":
                    value = validate_string(raw, max_len=1000) if raw else None
                else:
                    return _err("Эту настройку пока нельзя менять из приложения", 400)
                settings = await chat_guard.set_setting(pool, chat_id, key, value)
        except ValueError as exc:
            return _err(str(exc) or "Настройка не принята", 400)
        except Exception as exc:
            log.exception("guard_chat_setting uid=%d chat=%s key=%s", uid, chat_id, key)
            return _owner_reason.response(exc, fallback="Не удалось сохранить настройку")
        return _json_resp({"ok": True, "settings": settings,
                           "message": "Настройка охраны сохранена"})

    async def guard_warnings(request: web.Request) -> web.Response:
        """Кому в чате выданы предупреждения — страницей и с честным итогом."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        chat_id = tg_id(request.match_info.get("chat_id"))
        if not chat_id:
            return _err("Неверный идентификатор чата", 400)
        if not await _own_guard_chat(chat_id, uid):
            return _err("Этот чат не под вашей охраной", 404)
        from services import chat_guard
        limit = _list_limit(request, 50, 500)
        offset = _list_offset(request)
        try:
            rows = await chat_guard.list_warnings(pool, chat_id, limit, offset)
            total = await chat_guard.count_warnings(pool, chat_id)
        except Exception as exc:
            log.exception("guard_warnings uid=%d chat=%s", uid, chat_id)
            return _owner_reason.response(exc)
        return _json_resp({
            "warnings": [
                {"user_id": r["user_id"], "warns": int(r["warns"] or 0),
                 "updated_at": (r["updated_at"].isoformat()
                                if r.get("updated_at") else None)}
                for r in rows
            ],
            "total": total,
            "page": _page_meta(offset, limit, len(rows), total)})

    async def guard_warnings_reset(request: web.Request) -> web.Response:
        """Снять предупреждения с одного участника чата.

        В боте это делалось командой `/unwarn` в ОТВЕТ на сообщение человека,
        то есть сначала надо было найти это сообщение в чате. Отсюда — по id
        из списка.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        chat_id = tg_id(request.match_info.get("chat_id"))
        if not chat_id:
            return _err("Неверный идентификатор чата", 400)
        if not await _own_guard_chat(chat_id, uid):
            return _err("Этот чат не под вашей охраной", 404)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        user_id = tg_id(body.get("user_id"))
        if not user_id:
            return _err("Укажите участника", 400)
        from services import chat_guard
        try:
            had = await chat_guard.get_warnings(pool, chat_id, user_id)
            if not had:
                return _err("У этого участника предупреждений нет", 404)
            await chat_guard.reset_warnings(pool, chat_id, user_id)
        except Exception as exc:
            log.exception("guard_warnings_reset uid=%d chat=%s user=%s",
                          uid, chat_id, user_id)
            return _owner_reason.response(exc, fallback="Не удалось снять предупреждения")
        return _json_resp({"ok": True, "cleared": int(had),
                           "message": f"Снято предупреждений: {int(had)}"})

    app.router.add_get("/api/miniapp/guard/chats", guard_chats)
    app.router.add_post("/api/miniapp/guard/chat/{chat_id}/setting", guard_chat_setting)
    app.router.add_get("/api/miniapp/guard/chat/{chat_id}/warnings", guard_warnings)
    app.router.add_post("/api/miniapp/guard/chat/{chat_id}/warnings/reset",
                        guard_warnings_reset)

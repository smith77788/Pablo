"""Позиции в поиске Telegram: слежение за ключевыми словами.

Постановка слов на слежение, история позиций, сводка и оповещения. Вся работа
идёт через `services/ranking_engine.py`, который обработчики импортируют у себя;
на соседей по `mini_app_api` группа не завязана вовсе.

Вынесено из `services/mini_app_api.py`: тот файл — больше 23 тысяч строк и 926
маршрутов в одной функции, искать в нём дороже, чем править.

Что маршруты не потерялись, стережёт слепок в
`tests/test_miniapp_routes_are_not_lost.py`.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Регистрирует маршруты на общем приложении мини-аппа."""
    # Общие помощники живут в mini_app_api, а он импортирует этот модуль —
    # импорт сверху дал бы цикл. К моменту вызова mini_app_api уже загружен.
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _BAD_BODY, _err, _get_uid, _json_resp, _list_limit,
        _page_meta, log, bad_body_response, _list_offset,
    )
    from services.security import validate_integer

    # asyncio.TimeoutError и TimeoutError — один и тот же класс с 3.11, но
    # писать его именем из asyncio понятнее на месте вызова wait_for.
    from asyncio import TimeoutError as _TIMEOUT

    async def reopt_setting(request: web.Request) -> web.Response:
        """Тумблер авто-переоптимизации ботов при падении позиции (opt-in).
        body: {enabled: bool}. Хранится в visibility_alert_settings.auto_reoptimize."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        enabled = bool(body.get("enabled"))
        try:
            await pool.execute(
                """INSERT INTO visibility_alert_settings(owner_id, auto_reoptimize, alerts_enabled)
                   VALUES($1,$2,TRUE)
                   ON CONFLICT(owner_id) DO UPDATE SET auto_reoptimize=$2""",
                uid, enabled)
        except Exception as exc:
            log.exception("reopt_setting uid=%d", uid)
            return _owner_reason.response(
                exc, fallback="Настройка переоптимизации не сохранена.")
        # Перечитываем: тумблер обязан показывать сохранённое, а не
        # отправленное. Молчаливо не записавшаяся настройка — это «включено» на
        # экране и выключенная переоптимизация на деле.
        saved = await pool.fetchval(
            "SELECT auto_reoptimize FROM visibility_alert_settings WHERE owner_id=$1",
            uid)
        if saved is None:
            return _err("Настройка не сохранилась — повторите", 503)
        return _json_resp({"ok": True, "enabled": bool(saved)})

    async def ranking_track(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            data = await request.json()
            from services.ranking_engine import track_keyword
            # Модель подсистемы — «бот + ключевое слово». Прежние channel_id и
            # check_interval не существовали ни в схеме, ни в форме экрана.
            result = await track_keyword(pool, uid, data.get('keyword', ''),
                                         data.get('bot_id'),
                                         data.get('region') or 'ru')
            if not result.get('ok'):
                return _err(result.get('error') or 'Не удалось добавить', 400)
            return _json_resp(result)
        except Exception as exc:
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            log.exception("ranking_track uid=%s", uid)
            return _err("Не удалось поставить слово на слежение", 500)

    async def ranking_untrack(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            data = await request.json()
            from services.ranking_engine import untrack_keyword
            try:
                kw_id = int(data.get('keyword_id') or data.get('id') or 0)
            except (TypeError, ValueError):
                return _err('Неверный идентификатор ключевого слова', 400)
            if not kw_id:
                return _err('Укажите ключевое слово', 400)
            result = await untrack_keyword(pool, uid, kw_id)
            if not result.get('ok'):
                return _err('Ключевое слово не найдено', 404)
            return _json_resp(result)
        except Exception as exc:
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            log.exception("ranking_untrack uid=%s", uid)
            return _err("Не удалось снять слово со слежения", 500)

    async def ranking_record(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            data = await request.json()
            from services.ranking_engine import record_position
            try:
                kw_id = int(data.get('keyword_id') or 0)
            except (TypeError, ValueError):
                return _err('Неверный идентификатор ключевого слова', 400)
            if not kw_id:
                return _err('Укажите ключевое слово', 400)
            pos = data.get('position')
            result = await record_position(pool, uid, kw_id,
                                           int(pos) if pos is not None else None)
            if not result.get('ok'):
                return _err(result.get('error') or 'Не удалось записать', 400)
            return _json_resp(result)
        except Exception as exc:
            # Пустое тело POST'а — ошибка запроса, а не поломка сервера.
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            log.exception("ranking_record uid=%s", uid)
            return _err("Не удалось записать позицию", 500)

    async def ranking_history(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        # Мусор в адресе — ошибка запроса (400), а не «внутренняя ошибка
        # сервера»: раньше `int('abc')` улетал в except и экран получал 500.
        kw_id = validate_integer(request.match_info.get('keyword_id'), min_val=1)
        if not kw_id:
            return _err("Неверный идентификатор ключевого слова", 400)
        limit = _list_limit(request, 30, 365)
        offset = _list_offset(request)
        try:
            from services.ranking_engine import (count_position_history,
                                                  get_position_history)
            history = await get_position_history(pool, uid, kw_id, limit, offset)
            # Потолок обязан быть назван: экран истории показывает последние
            # замеры, и без итога «30 из 200» выглядит как все двести.
            total = await count_position_history(pool, uid, kw_id)
            # Идёт ли по слову автопроверка: экран истории даёт её выключить.
            active = await pool.fetchval(
                "SELECT is_active FROM tracked_keywords WHERE id=$1 AND owner_id=$2", kw_id, uid)
            return _json_resp({'history': history, 'is_active': active,
                               'page': _page_meta(offset, limit, len(history), total)})
        except Exception:
            log.exception("ranking_history uid=%s", uid)
            return _err("Не удалось загрузить историю позиций", 500)

    async def ranking_keywords(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services.ranking_engine import get_tracked_keywords
            keywords = await get_tracked_keywords(pool, uid)
            return _json_resp({'keywords': keywords})
        except Exception:
            log.exception("ranking_keywords uid=%s", uid)
            return _err("Не удалось загрузить слова на слежении", 500)

    async def ranking_overview(request: web.Request) -> web.Response:
        """Свод для экрана «Рейтинг»: ключи + последние позиции + оповещения.

        Форма ответа — ровно та, что читает фронт (renderRankingList):
        keyword, position, trend, region, bot_username, last_checked.
        trend = предыдущая позиция минус текущая (положительный = рост).
        """
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services.ranking_engine import (
                get_tracked_keywords, get_all_positions, get_alerts,
                get_history_for_all)
            tracked = await get_tracked_keywords(pool, uid)
            positions = {p["keyword_id"]: p for p in await get_all_positions(pool, uid)}
            alerts = await get_alerts(pool, uid)
            # История нужна графику позиций. Без неё фронт отфильтровывал все
            # ключи (`k.history && k.history.length > 1`) и холст не рисовался
            # НИ РАЗУ, сколько бы замеров ни накопилось.
            history = await get_history_for_all(pool, uid)
            # Пойдёт ли автопроверка. Без этого «не проверено» у ключа означало
            # и «ещё не успели», и «проверять нечем» — одно и то же слово на
            # два разных состояния.
            from services.ranking_checker import checker_readiness
            checker = await checker_readiness(pool, uid)
            keywords = []
            for k in tracked:
                p = positions.get(k["id"]) or {}
                cur, prev = p.get("position"), p.get("previous_position")
                last = p.get("last_checked")
                keywords.append({
                    "id": k["id"],
                    "keyword": k.get("keyword"),
                    "bot_id": k.get("bot_id"),
                    "bot_username": k.get("bot_username"),
                    "position": cur,
                    "trend": (prev - cur) if (cur is not None and prev is not None) else 0,
                    "region": k.get("region") or "ru",
                    "last_checked": last.isoformat() if last else None,
                    "history": history.get(k["id"], []),
                })
            return _json_resp({"keywords": keywords, "alerts": alerts,
                               "checker": checker})
        except Exception:
            log.exception("ranking_overview uid=%s", uid)
            return _err("Не удалось загрузить сводку по позициям", 500)

    async def ranking_check_now(request: web.Request) -> web.Response:
        """Проверить позиции бота сейчас — то же, что кнопка в боте.

        В БОТЕ проверка по требованию была с самого начала
        (`bot/handlers/ranking.py` → `ranking_checker.check_bot_keywords`), а в
        мини-аппе её не было: экран «Рейтинг» умел только ждать часового
        обхода. Дверь одна и та же, второй реализации проверки не появляется.

        Пустой список результатов означает РАЗНОЕ — «нет свободного аккаунта»,
        «у бота нет ключей», «ключи есть, но ни один не проверился», — и
        молчаливый пустой ответ владелец читал бы как «ничего не нашлось».
        Поэтому причина называется здесь, до вызова.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception as exc:
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            return _err(_BAD_BODY, 400)
        from services.security import tg_id as _tg_id
        # id бота — 64-битный: validate_integer с границей по умолчанию
        # (2**31-1) отбрасывал новых ботов как «не передан».
        bot_id = _tg_id(body.get("bot_id"), positive=True)
        if not bot_id:
            return _err("Укажите бота", 400)
        own = await pool.fetchrow(
            "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2 "
            "AND is_active=TRUE", int(bot_id), uid)
        if not own:
            return _err("Бот не найден", 404)
        from services.ranking_checker import checker_readiness
        ready = await checker_readiness(pool, uid)
        if ready.get("ok") is False:
            return _err("Нет свободного аккаунта для проверки: позицию в поиске "
                        "смотрят вашим аккаунтом Telegram. Подключите аккаунт "
                        "или дождитесь, пока освободится занятый операцией.", 409)
        try:
            from services.ranking_checker import check_bot_keywords
            # Проверка идёт живым аккаунтом и с паузами между словами против
            # флуда, поэтому у запроса есть потолок времени: иначе соединение
            # висело бы, а владелец смотрел бы на вечный спиннер.
            import asyncio as _aio
            results = await _aio.wait_for(
                check_bot_keywords(pool, int(bot_id), uid, None), timeout=150)
        except _TIMEOUT:
            # Пятисотку без следа в журнале никто не разберёт: отсюда видно,
            # у кого и на каком боте проверка не укладывается в потолок.
            log.warning("ranking_check_now timeout uid=%s bot=%s", uid, bot_id)
            return _err("Проверка не успела за отведённое время. Часть слов уже "
                        "проверена — обновите экран; остальные доберёт часовой "
                        "обход.", 504)
        except Exception:
            log.exception("ranking_check_now uid=%s bot=%s", uid, bot_id)
            return _err("Не удалось проверить позиции", 500)
        if not results:
            return _err("У этого бота нет слов на слежении", 400)
        return _json_resp({"ok": True, "results": results,
                           "checked": len(results)})

    app.router.add_post("/api/miniapp/ranking/check", ranking_check_now)
    app.router.add_post("/api/miniapp/ranking/untrack", ranking_untrack)
    app.router.add_post("/api/miniapp/ranking/record", ranking_record)
    async def ranking_keyword_active(request: web.Request) -> web.Response:
        """Пауза автопроверки слова (в боте: «⏸/▶» у слова в «Рейтинге»).

        Слово на паузе остаётся в списке с историей, но фоновый обход
        (ranking_checker._check_all берёт только is_active) его не проверяет
        и аккаунты на него не тратит.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        kw_id = validate_integer(request.match_info.get('keyword_id'), min_val=1)
        if not kw_id:
            return _err("Неверный идентификатор ключевого слова", 400)
        try:
            body = await request.json()
        except Exception as exc:  # noqa: BLE001 — разбор тела
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            return _err(_BAD_BODY, 400)
        active = body.get("active") if isinstance(body, dict) else None
        if not isinstance(active, bool):
            return _err("Укажите, включить проверку или поставить на паузу", 400)
        try:
            row = await pool.fetchval(
                "UPDATE tracked_keywords SET is_active=$3 WHERE id=$1 AND owner_id=$2 RETURNING is_active",
                kw_id, uid, active)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("ranking_keyword_active uid=%s kw=%s", uid, kw_id)
            return _err("Не удалось изменить проверку слова", 500)
        if row is None:
            return _err("Слово не найдено", 404)
        return _json_resp({"ok": True, "is_active": bool(row)})

    app.router.add_get("/api/miniapp/ranking/history/{keyword_id}", ranking_history)
    app.router.add_post("/api/miniapp/ranking/keyword/{keyword_id}/active", ranking_keyword_active)
    # 29.11.2026 удалены четыре пути без двери: GET /ranking/positions,
    # /ranking/alerts, /ranking/stats (каждый — подмножество свода, который
    # экран и читает) и POST /ranking/track (алиас того же обработчика, что
    # POST /ranking/keywords). Ни один экран не звал их НИ РАЗУ за всю
    # историю репозитория (проверено `git log -S`), то есть и кэш мини-аппа
    # в Telegram их не спросит.
    # Подписи события — НА СЕРВЕРЕ: CHECK в схеме знает ровно три значения
    # (schema_v18), и собери их экран у себя, на четвёртом он покажет
    # машинное слово, а бот — своё.
    _SEARCH_EVENT_RU = {
        "APPEARED": "🟢 Появился в выдаче",
        "DISAPPEARED": "🔴 Исчез из выдачи",
        "POSITION_CHANGED": "↕️ Сменил позицию",
    }

    async def ranking_search_events(request: web.Request) -> web.Response:
        """ПОДТВЕРЖДЁННЫЕ изменения в поиске Telegram.

        РАЗРЫВ. В продукте два ряда оповещений о поиске, и мини-апп показывал
        ХУДШИЙ. `ranking_engine` пишет `ranking_alerts` по одному наблюдению:
        выдача Telegram дрожит, бот то виден, то нет, и такое оповещение
        приходит на каждое дрожание. А `services/search_observer` — конвейер
        с ОКНОМ ПОДТВЕРЖДЕНИЯ: событие («появился», «исчез», «сменил
        позицию») записывается неподтверждённым и становится правдой только
        после того, как второе независимое наблюдение в течение шести часов
        его повторит. В этом весь смысл модуля: он отличает настоящее
        изменение от шума.

        Эти подтверждённые события уходили одним сообщением в Telegram и
        больше не показывались НИГДЕ: ни экрана, ни ручки, ни истории.
        Владелец, который пропустил сообщение, восстановить картину не мог.

        Скоуп держит JOIN на `tracked_keywords`: у самих событий owner_id
        нет (schema_v18), ключ слова — обычное целое, и без этого JOIN'а по
        чужому keyword_id отдавались бы чужие боты и их позиции.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 30, 200)
        offset = _list_offset(request)
        try:
            rows = await pool.fetch(
                """SELECT e.id, e.event_type, e.old_rank, e.new_rank,
                          e.occurred_at, e.confirmed_at, e.alerted,
                          tk.keyword, mb.username AS bot_username
                     FROM search_change_events e
                     JOIN tracked_keywords tk ON tk.id = e.keyword_id
                     LEFT JOIN managed_bots mb ON mb.bot_id = tk.bot_id
                    WHERE tk.owner_id = $1 AND e.confirmed
                    ORDER BY e.confirmed_at DESC, e.id DESC
                    LIMIT $2 OFFSET $3""", uid, limit, offset)
            total = await pool.fetchval(
                """SELECT COUNT(*) FROM search_change_events e
                     JOIN tracked_keywords tk ON tk.id = e.keyword_id
                    WHERE tk.owner_id = $1 AND e.confirmed""", uid)
            items = [{**dict(r),
                      "event_label": _SEARCH_EVENT_RU.get(
                          r["event_type"], "⚪ Изменение")}
                     for r in rows]
            return _json_resp({
                "items": items,
                "page": _page_meta(offset, limit, len(items), int(total or 0)),
            })
        except Exception as exc:
            log.exception("ranking_search_events uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать события поиска.")

    app.router.add_get("/api/miniapp/ranking", ranking_overview)
    app.router.add_get("/api/miniapp/ranking/search_events", ranking_search_events)
    app.router.add_get("/api/miniapp/ranking/keywords", ranking_keywords)
    # Фронт добавляет ключ POST-ом на этот же путь. Маршрута не было вовсе:
    # кнопка «Добавить» отвечала 405, и экран нельзя было наполнить.
    app.router.add_post("/api/miniapp/ranking/keywords", ranking_track)
    app.router.add_post("/api/miniapp/ranking/reopt_setting", reopt_setting)

"""Рассылки, CRM и кампании — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 16 маршрутов четырёх смежных блоков,
которые владелец видит как одну работу «написать людям и довести до сделки».

* `/api/miniapp/broadcast*` — запуск рассылки, список получателей, повтор по
  неудавшимся, A/B-тест и аналитика по рассылке.
* `/api/miniapp/crm*` — сделки (список, создание, перенос стадии, удаление) и
  контакты (список, создание, удаление).
* `/api/miniapp/campaign/*` — план кампании, запуск и состояние.
* `/api/miniapp/template*` и `/api/miniapp/asset_template*` — шаблоны
  постов: список, создание, карточка, удаление. Создание зарегистрировано
  по двум путям (`/template` и `/asset_template`) — так было в монолите, и
  экран зовёт оба.
* `/api/miniapp/broadcasts` и `/api/miniapp/broadcast(s)/schedule` —
  история рассылок и отложенная рассылка. Они оставались в монолите, пока
  остальной блок рассылок уже жил здесь: один блок в двух файлах.

Рассылка — массовая операция, поэтому она НЕ пишет в `operation_queue`
напрямую, а уходит через `operation_bus.submit` (`_obus`): это стережёт
`tests/test_operation_bus_ratchet.py`. Честный счётчик обещанного и
отправленного держит `tests/test_op_progress_is_reported.py`.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

import json as _json
import re

from aiohttp import web

from services import operation_bus as _obus


# Условия сегментов аудитории живут В ОДНОМ месте
# (`broadcaster.BROADCAST_SEGMENTS`). Здесь их было две копии, а рядом —
# третий список тех же ключей кортежем в проверке A/B-рассылки: это
# значило, что «Спящие» в предпросмотре, в отправке и в A/B могли
# разойтись и стать тремя разными аудиториями.
from services.broadcaster import is_known_segment as _is_known_segment
from services.broadcaster import segment_clause as _segment_clause

# Подписи стадий — те же, что пишет в историю сделки бот (bot/handlers/crm.py),
# чтобы история одной сделки читалась одинаково, откуда её ни двигали.
_DEAL_STAGE_LABELS = {
    "lead": "🆕 Лид", "contact": "📞 Контакт", "proposal": "📄 Предложение",
    "negotiation": "🤝 Переговоры", "won": "🏆 Выиграно", "lost": "❌ Проиграно",
}


# Типы актива по-русски и короткий предпросмотр пресета. Подписи — на
# сервере: те же пресеты печатает бот, и собери их экран сам, на новом типе
# два интерфейса продукта сказали бы разное.
_PRESET_TYPE_RU = {
    "channel": "Канал",
    "group": "Группа",
    "bot": "Бот",
    "post": "Пост",
}


def _preset_preview(asset_type: str, tpl: dict) -> dict:
    """Что показать в карточке пресета — по типу актива.

    Шаблон бота несёт команды и приветствие, канал — название и описание,
    пост — только текст. Одну «универсальную» выжимку собрать нельзя: у
    бота в ней не осталось бы команд, а это главное, что о нём спрашивают.
    """
    t = tpl or {}
    if asset_type in ("channel", "group"):
        return {"title": t.get("title") or "",
                "description": (t.get("description") or "")[:600]}
    if asset_type == "bot":
        return {
            "title": t.get("name") or "",
            "short": (t.get("short_description") or "")[:200],
            "description": (t.get("description") or "")[:600],
            "welcome": (t.get("welcome_message") or "")[:400],
            "commands": [{"command": c.get("command") or "",
                          "description": c.get("description") or ""}
                         for c in (t.get("commands") or ())],
        }
    return {"text": (t.get("text") or "")[:600]}


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты рассылок, CRM и кампаний."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset, _page_meta,
        _safe_count, _safe_fetch, _safe_fetchrow, _text, log,
    )
    from services.security import (
        escape_html, tg_id, validate_integer, validate_string,
    )
    from services import post_format


    async def create_broadcast(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        bot_id = tg_id(body.get("bot_id"), positive=True)
        text = validate_string(body.get("text"), max_len=4096)
        if not bot_id or not text:
            return _err("Нужны идентификатор бота и текст")
        # Лимит Telegram — по ВИДИМЫМ символам (разметка их не раздувает),
        # поэтому проверяем до перевода в HTML.
        if len(text) > 4096:
            return _err("Сообщение длиннее 4096 символов")
        # Разметку владельца (Markdown-подобную и теги Telegram) — в безопасный
        # HTML. Запись в БД параметризована, так что экранируем ради Telegram:
        # одиночный «<» больше не роняет отправку. См. services/post_format.py.
        text = post_format.to_telegram_html(text)
        try:
            bot_id_int = int(bot_id)
        except (TypeError, ValueError):
            return _err("Неверный идентификатор бота")
        silent = bool(body.get("silent"))
        # Сегмент аудитории: all | active_7d | active_30d | tag:<тег>
        segment = validate_string(body.get("segment") or "all", max_len=80) or "all"
        # Незнакомый сегмент — ОТКАЗ, а не «вся аудитория»: опечатка в ключе
        # означала бы сообщение всем подписчикам вместо среза, и узнал бы об
        # этом владелец уже по жалобам.
        if not _is_known_segment(segment):
            return _err("Неизвестный сегмент аудитории")
        _seg_sql, _seg_args = _segment_clause(segment)
        # Инлайн-кнопки (необязательно): [{text, url}] — валидируем и ограничиваем.
        buttons = []
        for b in (body.get("buttons") or [])[:10]:
            try:
                bt = validate_string(b.get("text"), max_len=64) or ""
                bu = validate_string(b.get("url"), max_len=2048) or ""
            except Exception:
                continue
            if bt and bu.lower().startswith(("http://", "https://")):
                buttons.append({"text": escape_html(bt), "url": bu})
        bot_row = await _safe_fetchrow(pool,
            "SELECT bot_id, token, username FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
            bot_id_int, uid)
        if not bot_row:
            return _err("Бот не найден", 404)
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND is_active=true "
            "AND is_blocked=false AND suspect=false" + _seg_sql, bot_id_int, *_seg_args)
        # Отложенная отправка: schedule_minutes минут от текущего момента.
        try:
            schedule_minutes = max(0, min(int(body.get("schedule_minutes") or 0), 60 * 24 * 30))
        except (TypeError, ValueError):
            schedule_minutes = 0
        try:
            bot_label = bot_row.get("username") or bot_id_int
            label = f"Рассылка боту @{bot_label}: {text[:40]}…" if len(text) > 40 else f"Рассылка: {text[:60]}"
            _op_params = {"bot_id": bot_id_int, "text": text}
            if buttons:
                _op_params["buttons"] = buttons
            if silent:
                _op_params["silent"] = True
            if _seg_sql:
                _op_params["segment"] = segment
            # Autopost v2: рекуррентная рассылка (0 = разовая). Движок op_worker
            # сам переочередит следующий запуск через repeat_interval_min минут.
            try:
                _rmin = max(0, min(int(body.get("repeat_interval_min") or 0), 60 * 24 * 30))
            except (TypeError, ValueError):
                _rmin = 0
            if _rmin > 0:
                _op_params["repeat_interval_min"] = _rmin
                _rc = body.get("repeat_count")
                if _rc is not None:
                    try:
                        _op_params["repeat_count"] = max(1, min(int(_rc), 1000))
                    except (TypeError, ValueError):
                        pass

            broadcast_id = None
            if schedule_minutes <= 0:
                # Немедленная отправка: создаём запись рассылки сразу (прогресс/resume).
                try:
                    row = await pool.fetchrow(
                        "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by, buttons, silent) "
                        "VALUES($1,$2,$3,'pending',$4,$5::jsonb,$6) RETURNING id",
                        bot_id_int, text, total, uid, _json.dumps(buttons) if buttons else None, silent)
                except Exception:
                    try:
                        row = await pool.fetchrow(
                            "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by, buttons) "
                            "VALUES($1,$2,$3,'pending',$4,$5::jsonb) RETURNING id",
                            bot_id_int, text, total, uid, _json.dumps(buttons) if buttons else None)
                    except Exception:
                        row = await pool.fetchrow(
                            "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by) VALUES($1,$2,$3,'pending',$4) RETURNING id",
                            bot_id_int, text, total, uid)
                broadcast_id = row["id"]
                _op_params["broadcast_id"] = broadcast_id
                try:
                    op_id = await _obus.submit(
                        pool, uid, "run_broadcast", _op_params,
                        total_items=total, label=label)
                except Exception:
                    # Постановка имеет право отказать (тариф, предохранитель Ban
                    # Weather), и тогда созданная выше запись рассылки обязана
                    # перестать быть «ожидающей»: иначе старт процесса поднимет
                    # её и отправит всей аудитории мимо отказа.
                    from services import broadcaster as _bc
                    await _bc.abandon_unstarted(pool, broadcast_id)
                    raise
                # Двойной тап: шина отдала уже стоящую операцию первого тапа —
                # своя строка второго снимается, в ответ идёт рассылка первого.
                from services import broadcaster as _bc
                broadcast_id = await _bc.adopt_submitted_broadcast(
                    pool, op_id, broadcast_id)
            else:
                # Отложенная: НЕ создаём запись рассылки заранее (иначе resume
                # отправит её сразу при рестарте). Воркер создаст её, когда
                # наступит scheduled_for. Планировщик воркера уважает scheduled_for.
                label = f"⏰ {label}"
                # Время запуска округляется до минуты (quantized_schedule_iso):
                # «сейчас + N минут» у двух тапов различается микросекундами, и
                # окно идемпотентности, сравнивающее scheduled_for точно, не
                # срабатывает ни разу — подписчики получают рассылку дважды.
                op_id = await _obus.submit(
                    pool, uid, "run_broadcast", _op_params,
                    total_items=total, label=label,
                    scheduled_for=_obus.quantized_schedule_iso(schedule_minutes))
            return _json_resp({"ok": True, "broadcast_id": broadcast_id, "op_id": op_id,
                               "total_users": total, "scheduled_minutes": schedule_minutes})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception:
            log.exception("create_broadcast bot=%d uid=%d", bot_id_int, uid)
            return _err("Не удалось создать рассылку", 500)

    async def broadcast_recipients(request: web.Request) -> web.Response:
        """Точное число получателей для бота+сегмента — честный предпросмотр.

        Раньше UI показывал ПОЛНОЕ число подписчиков даже при выборе сегмента
        «Активным 7д/30д» → предпросмотр врал (бэк слал по сегменту, а число было
        от всей аудитории). Тот же _seg_sql, что и в create_broadcast/исполнителе.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id = tg_id(request.rel_url.query.get("bot_id"), positive=True)
        if not bot_id:
            return _err("Нужен идентификатор бота", 400)
        segment = validate_string(request.rel_url.query.get("segment") or "all", max_len=80) or "all"
        if not _is_known_segment(segment):
            return _err("Неизвестный сегмент аудитории", 400)
        _seg_sql, _seg_args = _segment_clause(segment)
        # Владение ботом обязательно (иначе можно посчитать чужую аудиторию).
        owns = await _safe_fetchrow(pool,
            "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
            int(bot_id), uid)
        if not owns:
            return _err("Бот не найден", 404)
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND is_active=true "
            "AND is_blocked=false AND suspect=false" + _seg_sql,
            int(bot_id), *_seg_args)
        return _json_resp({"count": int(total or 0), "segment": segment})

    async def broadcast_best_time(request: web.Request) -> web.Response:
        """Когда у аудитории этого бота утро.

        Рассылка в 23:00 по владельцу — это ночь получателя, и человек
        просыпается от неё с мыслью отписаться. Считаем по тем, чьё время мы
        узнали по их же сообщениям (services/subscriber_hours), и честно
        говорим, скольких ещё не знаем: обещать «попадём в день всем» на
        четверти аудитории нельзя.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id = tg_id(request.rel_url.query.get("bot_id"), positive=True)
        if not bot_id:
            return _err("Нужен идентификатор бота", 400)
        owns = await _safe_fetchrow(
            pool, "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2 "
                  "AND is_active=TRUE", int(bot_id), uid)
        if not owns:
            return _err("Бот не найден", 404)
        try:
            from datetime import datetime, timezone

            from services import subscriber_hours

            offsets = await subscriber_hours.audience_offsets(pool, int(bot_id))
            hour = datetime.now(timezone.utc).hour
            delay, covered, known = subscriber_hours.best_delay_hours(hour, offsets)
            return _json_resp({
                "known": known,
                "awake_now": subscriber_hours.awake_count(hour, offsets),
                "best_delay_hours": delay,
                "best_covered": covered,
                "day_from": subscriber_hours.DAY_FROM,
                "day_to": subscriber_hours.DAY_TO,
            })
        except Exception:
            log.exception("broadcast_best_time uid=%d bot=%s", uid, bot_id)
            return _err("Не удалось посчитать время аудитории", 500)

    async def broadcast_resend_preview(request: web.Request) -> web.Response:
        """Скольким уйдёт повтор — ДО подтверждения. Только чтение.

        GET /api/miniapp/broadcast/{bc_id}/resend/preview. Отбор берётся из
        той же двери, что и сама отправка (broadcaster.undelivered_selection),
        поэтому число в подтверждении и число в работе совпадают.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bc_id = int(request.match_info["bc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор рассылки", 400)
        from services import broadcaster
        res = await broadcaster.undelivered_preview(pool, uid, bc_id)
        if not res.get("ok"):
            return _err(res.get("error", "Ошибка"), res.get("code", 400))
        return _json_resp(res)

    async def broadcast_resend(request: web.Request) -> web.Response:
        """Повторная отправка рассылки только НЕдоставленным получателям."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bc_id = int(request.match_info["bc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор рассылки", 400)
        # Единая реализация (общая с ботом) — не дублируем логику недоставленных.
        from services import broadcaster
        res = await broadcaster.resend_undelivered(pool, uid, bc_id)
        if not res.get("ok"):
            return _err(res.get("error", "Ошибка"), res.get("code", 400))
        return _json_resp(res)

    async def broadcast_ab_test(request: web.Request) -> web.Response:
        """A/B тестирование рассылок: POST /api/miniapp/broadcast/ab_test"""
        uid = _get_uid(request)
        if not uid:
            return _err("Нужно войти заново", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        bot_id = tg_id(body.get("bot_id"), positive=True)
        variants = body.get("variants")
        if not bot_id or not variants:
            return _err("Нужны идентификатор бота и варианты")
        try:
            bot_id_int = int(bot_id)
        except (TypeError, ValueError):
            return _err("Неверный идентификатор бота")
        if not isinstance(variants, list) or len(variants) < 2:
            return _err("Вариантов должно быть не меньше двух, списком")
        for v in variants:
            if not isinstance(v, dict) or not v.get("text"):
                return _err("У каждого варианта должен быть текст")
            # Разметку каждого варианта — в безопасный HTML Telegram (как в
            # обычной рассылке). Длину уже ограничит исполнитель.
            v["text"] = post_format.to_telegram_html(str(v["text"]))
        segment = str(body.get("segment") or "all")
        if not _is_known_segment(segment):
            return _err("Неизвестный сегмент аудитории")
        buttons = body.get("buttons") if isinstance(body.get("buttons"), list) else None
        try:
            sched = max(0, min(int(body.get("schedule_minutes") or 0), 7 * 24 * 60))
        except (TypeError, ValueError):
            return _err("Неверная отсрочка отправки")
        try:
            from services.broadcaster import ab_test_broadcast
            result = await ab_test_broadcast(
                pool, uid, bot_id_int, variants,
                segment=segment, buttons=buttons,
                silent=bool(body.get("silent")), schedule_minutes=sched)
            if result.get("ok"):
                return _json_resp(result)
            return _err(result.get("error") or "Не удалось поставить рассылку", 400)
        except Exception:
            log.exception("broadcast_ab_test uid=%d bot=%d", uid, bot_id_int)
            return _err("Не удалось создать A/B-рассылку", 500)

    async def broadcast_analytics(request: web.Request) -> web.Response:
        """Аналитика рассылки: GET /api/miniapp/broadcast/{id}/analytics"""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bc_id = int(request.match_info["bc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор рассылки", 400)
        try:
            from services.broadcaster import get_broadcast_analytics
            result = await get_broadcast_analytics(pool, uid, bc_id)
            if result.get("ok"):
                return _json_resp(result)
            return _err(result.get("error") or "Рассылка не найдена", 404)
        except Exception:
            log.exception("broadcast_analytics uid=%d bc=%d", uid, bc_id)
            return _err("Не удалось получить аналитику", 500)

    async def campaign_plan(request: web.Request) -> web.Response:
        """Планировщик кампании: цель (+N участников к сроку) → ёмкостная раскладка."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        goal = validate_integer(body.get("goal_count"), min_val=1, max_val=1000000)
        if not goal:
            return _err("Укажите цель (+N участников)", 400)
        deadline = validate_integer(body.get("deadline_days"), min_val=1, max_val=365) or 7
        method = str(body.get("method") or "direct").strip().lower()
        if method not in ("direct", "admin", "link"):
            method = "direct"
        try:
            from services import campaign_planner
            rep = await campaign_planner.plan(pool, uid, goal, deadline, method)
            # Цель становится общим состоянием организма (мозг о ней знает).
            try:
                from services.organism import spine
                await spine.state_set(pool, uid, "goal", {
                    "goal": goal, "deadline_days": deadline, "method": method,
                    "label": f"+{goal} за {deadline} дн."})
            except Exception:
                pass
            return _json_resp(rep)
        except Exception as exc:
            log.exception("campaign_plan uid=%s", uid)
            return _owner_reason.response(exc)

    async def crm_deals(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        stage = request.rel_url.query.get("stage")
        # Пятьдесят сделок были не страницей, а молчаливым потолком: ни
        # смещения, ни признака обрезки. Сделка пятьдесят первая не
        # открывалась НИКАК — срез по этапу обрывался на тех же пятидесяти, —
        # а чипы над списком считают всю воронку и писали «Переговоры 70» над
        # пятьюдесятью строками. Теперь это страница: смещение, честный итог
        # по тому же условию и признак продолжения.
        limit = _list_limit(request, 50, 200)
        try:
            offset = max(validate_integer(request.rel_url.query.get("offset", "0"),
                                          min_val=0, max_val=1000000) or 0, 0)
        except (ValueError, TypeError):
            offset = 0
        cond = ["owner_id=$1"]
        args: list = [uid]
        if stage:
            args.append(stage)
            cond.append(f"stage=${len(args)}")
        where = " AND ".join(cond)
        try:
            # Добор по id обязателен: у сделок одного дня `updated_at`
            # совпадает, и без него страницы теряли бы и повторяли строки.
            rows = await pool.fetch(
                "SELECT id, title, contact, stage, value, currency, notes, created_at, updated_at "
                f"FROM crm_deals WHERE {where} "
                f"ORDER BY updated_at DESC, id DESC LIMIT {limit} OFFSET ${len(args) + 1}",
                *args, offset,
            )
        except Exception as exc:
            log.exception("crm_deals uid=%d", uid)
            return _owner_reason.response(exc)
        # Итог считается ПО ТОМУ ЖЕ условию, что и страница: иначе шапка
        # описывала бы один набор, а список — другой.
        total = await _safe_count(
            pool, f"SELECT COUNT(*) FROM crm_deals WHERE {where}", *args)
        # Валюта у каждой сделки своя; пустая — основная валюта владельца.
        # Карточка та же, что у доски сделок (deal_payload), чтобы «Показать
        # ещё» в колонке доски дорисовывало такие же карточки.
        from services.mini_app_deals_board import deal_payload, owner_main_currency
        main_cur = await owner_main_currency(pool, uid)
        # Итог по воронке. Суммы складываются ПО ВАЛЮТАМ: одно число на этап
        # означало бы рубли, сложенные с долларами, — число красивое и
        # неверное, а по нему владелец решает, куда вести сделку.
        try:
            summary_rows = await pool.fetch(
                "SELECT stage, COALESCE(NULLIF(currency,''), $2) AS currency, "
                "COUNT(*) AS cnt, COALESCE(SUM(value),0) AS total "
                "FROM crm_deals WHERE owner_id=$1 GROUP BY stage, 2",
                uid, main_cur,
            )
        except Exception:
            summary_rows = []
        summary: dict = {}
        for r in summary_rows:
            cell = summary.setdefault(r["stage"], {"count": 0, "by_currency": {}})
            cell["count"] += int(r["cnt"])
            cur = str(r["currency"] or "RUB").upper()
            cell["by_currency"][cur] = cell["by_currency"].get(cur, 0.0) + float(r["total"])
        return _json_resp({
            "deals": [{**deal_payload(r, main_cur), "id": r["id"]} for r in rows],
            "summary": summary,
            "total": total,
            "page": {"offset": offset, "limit": limit,
                     "has_more": offset + len(rows) < total},
        })

    async def create_crm_deal(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
            title = str(body.get("title", "")).strip()
            contact = str(body.get("contact", "")).strip()
            stage = str(body.get("stage", "lead")).strip()
            value = float(body.get("value", 0) or 0)
            notes = str(body.get("notes", "")).strip()
            currency = str(body.get("currency") or "").strip().upper()
        except Exception:
            return _err("Неверное тело запроса", 400)
        if not title:
            return _err("Укажите название сделки", 400)
        if value < 0:
            return _err("Сумма сделки не может быть отрицательной", 400)
        from services.owner_currency import MAIN_CURRENCIES
        if currency and currency not in MAIN_CURRENCIES:
            return _err("Такой валюты нет в списке", 400)
        if not currency:
            from services.mini_app_deals_board import owner_main_currency
            currency = await owner_main_currency(pool, uid)
        valid_stages = ("lead", "contact", "proposal", "negotiation", "won", "lost")
        if stage not in valid_stages:
            stage = "lead"
        try:
            deal_id = await pool.fetchval(
                """INSERT INTO crm_deals(owner_id, title, contact, stage, value, notes, currency)
                   VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id""",
                uid, title, contact or None, stage, value, notes or None, currency,
            )
        except Exception as exc:
            log.exception("create_crm_deal uid=%d", uid)
            return _owner_reason.response(exc)
        from database import db as _db
        await _db.emit_deal_created(pool, uid, deal_id, title, "manual")
        await _deal_note(uid, deal_id, "Сделка создана")
        return _json_resp({"ok": True, "deal_id": deal_id})

    async def update_crm_deal_stage(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            deal_id = int(request.match_info["deal_id"])
            body = await request.json()
            stage = str(body.get("stage", "")).strip()
            # Причина проигрыша необязательна: отказ отвечать не должен мешать
            # закрыть сделку. Пустая строка — «не указана», это отдельная
            # строка разбора, а не дыра в нём.
            reason = str(body.get("reason") or "")
        except Exception:
            return _err("Неверный запрос", 400)
        valid_stages = ("lead", "contact", "proposal", "negotiation", "won", "lost")
        if stage not in valid_stages:
            return _err("Неверная стадия", 400)
        try:
            from database import db as _db
            if not await _db.move_crm_deal_stage(pool, deal_id, uid, stage):
                return _err("Не найдено", 404)
        except Exception as exc:
            log.exception("update_crm_deal_stage uid=%d deal=%d", uid, deal_id)
            return _owner_reason.response(exc)
        note = f"Стадия изменена на «{_DEAL_STAGE_LABELS[stage]}»"
        saved = False
        if stage == "lost" and reason.strip():
            # Причина пишется ПОСЛЕ смены стадии: запрос требует stage='lost',
            # иначе он молча не нашёл бы строку.
            try:
                from services import crm_loss_reasons as _loss
                saved = await _loss.save(pool, uid, "d", deal_id, reason)
                if saved:
                    note += f". Причина: {_loss.normalize(reason)}"
            except Exception:
                log.exception("update_crm_deal_stage: причина uid=%d deal=%d", uid, deal_id)
        await _deal_note(uid, deal_id, note)
        return _json_resp({"ok": True, "reason_saved": saved})

    # Правка сделки. Опечатка в сумме или названии лечилась только удалением
    # и созданием заново: сделка теряла дату и историю стадий. Стадия здесь не
    # меняется — у неё своя дверь (move_crm_deal_stage) с событием сценариям.
    async def update_crm_deal(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            deal_id = int(request.match_info["deal_id"])
            body = await request.json()
            title = str(body.get("title", "")).strip()
            # Поля, которых нет в запросе, не трогаются: доска отдаёт контакт
            # и заметки обрезанными, и экран их не присылает, если их не правили.
            keep_contact = "contact" not in body
            keep_notes = "notes" not in body
            contact = str(body.get("contact") or "").strip()
            value = float(body.get("value", 0) or 0)
            notes = str(body.get("notes") or "").strip()
            currency = str(body.get("currency") or "").strip().upper()
        except Exception:
            return _err("Неверное тело запроса", 400)
        if not title:
            return _err("Укажите название сделки", 400)
        if len(title) > 200 or len(contact) > 200:
            return _err("Слишком длинное название или контакт", 400)
        if value < 0:
            return _err("Сумма сделки не может быть отрицательной", 400)
        from services.owner_currency import MAIN_CURRENCIES
        if currency and currency not in MAIN_CURRENCIES:
            return _err("Такой валюты нет в списке", 400)
        try:
            res = await pool.execute(
                """UPDATE crm_deals
                      SET title=$3, value=$5,
                          contact=CASE WHEN $8 THEN contact ELSE $4 END,
                          notes=CASE WHEN $9 THEN notes ELSE $6 END,
                          currency=COALESCE(NULLIF($7, ''), currency), updated_at=now()
                    WHERE id=$1 AND owner_id=$2""",
                deal_id, uid, title, contact or None, value, notes or None, currency,
                keep_contact, keep_notes,
            )
        except Exception as exc:
            log.exception("update_crm_deal uid=%d deal=%d", uid, deal_id)
            return _owner_reason.response(exc)
        if res == "UPDATE 0":
            return _err("Не найдено", 404)
        return _json_resp({"ok": True})

    async def crm_deal_lost_reason(request: web.Request) -> web.Response:
        """Записать причину проигрыша отдельной дверью.

        Стадию меняет своя ручка, и спрашивать причину в тот же миг нельзя:
        карточку уже перетащили, а вопрос появляется следом. Поэтому причина
        приходит вторым запросом — и только проигранной сделке.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            deal_id = int(request.match_info["deal_id"])
            body = await request.json()
            reason = str(body.get("reason") or "")
        except Exception:
            return _err("Неверный запрос", 400)
        from services import crm_loss_reasons as _loss
        if not _loss.normalize(reason):
            return _err("Напишите причину или пропустите вопрос", 400)
        try:
            if not await _loss.save(pool, uid, "d", deal_id, reason):
                return _err("Сделка не найдена или она не проиграна", 404)
        except Exception:
            log.exception("crm_deal_lost_reason uid=%d deal=%d", uid, deal_id)
            return _err("Не удалось сохранить причину: попробуйте ещё раз", 500)
        await _deal_note(uid, deal_id, f"Причина проигрыша: {_loss.normalize(reason)}")
        return _json_resp({"ok": True, "reason": _loss.normalize(reason)})

    async def crm_loss_reasons(request: web.Request) -> web.Response:
        """Разбор «почему проигрываем» за период — по обеим системам сделок.

        Доска говорила «3 из 10», и на этом знание кончалось. Почему ушли
        семеро — самое дорогое, что есть у продавца: «дорого» лечится
        рассрочкой, «выбрали другого» — сравнением, «не сейчас» — возвратом
        через месяц. Считаем и простые сделки, и карточки воронки: закрывают
        их одним действием, и разбор по одной из них врал бы.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = int(request.rel_url.query.get("days") or 90)
        except (TypeError, ValueError):
            days = 90
        try:
            from services import crm_loss_reasons as _loss
            data = await _loss.breakdown(pool, uid, days)
            data["presets"] = list(_loss.PRESETS)
            return _json_resp(data)
        except Exception:
            log.exception("crm_loss_reasons uid=%d", uid)
            return _err("Не удалось собрать разбор причин: попробуйте ещё раз", 500)

    async def crm_deal_reminder(request: web.Request) -> web.Response:
        """Напомнить об этой сделке в срок — и правда прислать сообщение.

        Доска показывала «⏳ 21 дн. без движения» и давала написать, но
        назначить возврат к сделке было нечем: напоминание жило только у
        карточки клиента, а у простой сделки карточки может не быть вовсе.
        Срок ложится в ``crm_deals.next_reminder_at``, и тот же цикл
        ``services/crm_reminders.py`` присылает владельцу сообщение.

        Пустой срок снимает напоминание: отменять поставленное надо чем-то.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        deal_id = _deal_id(request)
        if deal_id is None:
            return _err("Неверный идентификатор сделки", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        # TIMESTAMPTZ биндится asyncpg без каста и требует datetime: строка с
        # фронта роняла бы запрос. Разбираем на границе; время без пояса
        # (старый клиент) считаем UTC, чтобы не сдвинуть срок на часовой пояс.
        import datetime as _dtm

        raw = (body or {}).get("remind_at")
        remind_dt = None
        if raw:
            try:
                remind_dt = _dtm.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return _err("Некорректная дата напоминания", 400)
            if remind_dt.tzinfo is None:
                remind_dt = remind_dt.replace(tzinfo=_dtm.timezone.utc)
            # Напоминание в прошлом цикл доставки не отправит (у него порог в
            # двое суток), поэтому молча принять его значило бы соврать.
            if remind_dt <= _dtm.datetime.now(_dtm.timezone.utc):
                return _err("Этот срок уже прошёл: выберите будущее время", 400)
        text = str((body or {}).get("text") or "").strip()[:300]
        try:
            res = await pool.execute(
                "UPDATE crm_deals SET next_reminder_at=$3, next_reminder_text=$4, "
                # Перенос срока «взводит» напоминание заново: отметку отправки
                # снимаем здесь, иначе перенесённое не придёт никогда.
                "reminder_sent_at=NULL WHERE id=$1 AND owner_id=$2",
                deal_id, int(uid), remind_dt, text or None)
        except Exception as exc:
            log.exception("crm_deal_reminder uid=%s deal=%s", uid, deal_id)
            return _owner_reason.response(
                exc, fallback="Не удалось поставить напоминание по сделке.")
        if res == "UPDATE 0":
            return _err("Не найдено", 404)
        # Срок владелец выбирал в своих часах, и журнал обязан назвать тот же
        # час, а не его UTC-двойника (services/owner_time.py).
        if remind_dt is None:
            _note = "Напоминание снято"
        else:
            from services import owner_time as _ot
            _zone = await _ot.owner_zone(pool, int(uid))
            _note = ("Напоминание на " + _ot.fmt_local(remind_dt, _zone)
                     + " " + _ot.zone_hint(_zone)
                     + (": " + text if text else ""))
        await _deal_note(int(uid), deal_id, _note)
        return _json_resp({"ok": True, "next_reminder_at":
                           remind_dt.isoformat() if remind_dt else None})

    # История сделки (таблица crm_activity): та же, что ведёт бот. Создание
    # и смена стадии пишут строку теми же словами, что и бот, поэтому история
    # одна, откуда бы ни работали со сделкой. Сбой записи истории не отменяет
    # уже сделанное действие: оно сохранено, теряется только строка журнала.
    async def _deal_note(uid: int, deal_id: int, note: str) -> None:
        try:
            await pool.execute(
                "INSERT INTO crm_activity(owner_id, deal_id, note) "
                "SELECT $1, id, $3 FROM crm_deals WHERE id=$2 AND owner_id=$1",
                uid, deal_id, note[:500])
        except Exception:  # noqa: BLE001 — журнал вторичен к действию
            log.exception("crm_activity uid=%d deal=%d", uid, deal_id)

    def _deal_id(request: web.Request) -> int | None:
        try:
            deal_id = int(request.match_info["deal_id"])
        except (KeyError, TypeError, ValueError):
            return None
        return deal_id if 0 < deal_id < 2**31 else None

    async def crm_deal_activity(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        deal_id = _deal_id(request)
        if deal_id is None:
            return _err("Неверный идентификатор сделки", 400)
        try:
            async with pool.acquire() as conn:
                if not await conn.fetchval(
                        "SELECT 1 FROM crm_deals WHERE id=$1 AND owner_id=$2", deal_id, uid):
                    return _err("Не найдено", 404)
                rows = await conn.fetch(
                    "SELECT id, note, created_at FROM crm_activity "
                    "WHERE deal_id=$1 AND owner_id=$2 ORDER BY created_at DESC, id DESC LIMIT 50",
                    deal_id, uid)
                total = await conn.fetchval(
                    "SELECT COUNT(*) FROM crm_activity WHERE deal_id=$1 AND owner_id=$2", deal_id, uid)
        except Exception as exc:
            log.exception("crm_deal_activity uid=%d deal=%d", uid, deal_id)
            return _owner_reason.response(exc)
        # Показываем последние 50 записей и говорим, что есть старше.
        total = int(total or 0)
        return _json_resp({"total": total, "has_more": total > len(rows), "items": [
            {"id": int(r["id"]), "note": r["note"],
             "created_at": r["created_at"].isoformat() if r["created_at"] else None}
            for r in rows]})

    async def crm_deal_add_note(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        deal_id = _deal_id(request)
        if deal_id is None:
            return _err("Неверный идентификатор сделки", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        note = body.get("note") if isinstance(body, dict) else None
        note = note.strip() if isinstance(note, str) else ""
        if not note or len(note) > 500 or "\x00" in note:
            return _err("Заметка: от 1 до 500 символов", 400)
        try:
            row = await pool.fetchrow(
                "INSERT INTO crm_activity(owner_id, deal_id, note) "
                "SELECT $1, id, $3 FROM crm_deals WHERE id=$2 AND owner_id=$1 "
                "RETURNING id, note, created_at",
                uid, deal_id, note)
        except Exception as exc:
            log.exception("crm_deal_add_note uid=%d deal=%d", uid, deal_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Не найдено", 404)
        return _json_resp({"ok": True, "item": {
            "id": int(row["id"]), "note": row["note"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None}})

    async def delete_crm_deal(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            deal_id = int(request.match_info["deal_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор сделки", 400)
        try:
            res = await pool.execute(
                "DELETE FROM crm_deals WHERE id=$1 AND owner_id=$2", deal_id, uid
            )
            if res == "DELETE 0":
                return _err("Не найдено", 404)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("delete_crm_deal uid=%d deal=%d", uid, deal_id)
            return _owner_reason.response(exc)

    async def crm_contacts(request: web.Request) -> web.Response:
        """Вкладка «Клиенты» модуля CRM — это «Контакты» (одна база людей).

        До 09.11.2026 вкладка читала свою таблицу crm_contacts, а сделки,
        воронка денег, когорты и рассылки по контактам — unified_contacts:
        человек из «Клиентов» не попадал ни в одну сделку. Теперь список, поиск
        и теги берутся из «Контактов» тем же get_contacts, что и экран
        «Контакты» (одно условие для среза и счётчика). Старые клиенты туда
        перенесены (contacts_hub/legacy_crm), новые зеркалятся при записи.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        search = (request.query.get("q") or "").strip() or None
        tag = None if search else ((request.query.get("tag") or "").strip() or None)
        try:
            offset = max(0, int(request.query.get("offset", 0)))
        except (TypeError, ValueError):
            offset = 0
        from services.contacts_hub.crm_engine import STAGE_LABELS
        from services.contacts_hub.repository import CRM_OPEN_SLICE, get_contacts
        # Срез CRM: этап воронки или «все, кто в воронке». Неизвестный этап —
        # 400, а не тихо пустой список, будто клиентов нет.
        stage = (request.query.get("stage") or "").strip() or None
        crm_open_only = stage == CRM_OPEN_SLICE and request.query.get("open") == "1"
        if stage is not None and not crm_open_only and stage not in STAGE_LABELS:
            return _err("Неизвестный этап воронки", 400)
        in_crm = request.query.get("in_crm") == "1"
        crm_due = request.query.get("due") == "1"
        crm_cold = request.query.get("cold") == "1"
        crm_promises = request.query.get("promises") == "1"
        crm_wishes = request.query.get("wishes") == "1"
        # Порядок: новые (как было), ближайшее напоминание, последнее касание.
        sort_by = {"new": "discovered", "reminder": "reminder",
                   "touched": "touched"}.get(request.query.get("sort") or "new",
                                             "discovered")
        try:
            page = await get_contacts(pool, uid, search=search, tag=tag,
                                      crm_stage=None if crm_open_only else stage,
                                      in_crm=in_crm, crm_due=crm_due,
                                      crm_open_only=crm_open_only,
                                      crm_cold=crm_cold,
                                      crm_promises=crm_promises, crm_wishes=crm_wishes,
                                      sort_by=sort_by, limit=50, offset=offset,
                                      with_crm=True, crm_people=True)
        except Exception as exc:
            log.exception("crm_contacts uid=%d", uid)
            return _owner_reason.response(exc)
        rows = []
        for c in page["contacts"]:
            phones = c.get("phones") or []
            cf = c.get("custom_fields") or {}
            rows.append({
                "id": str(c["id"]),
                "tg_user_id": c.get("telegram_user_id"),
                "username": c.get("username"),
                "first_name": c.get("first_name"),
                "last_name": c.get("last_name"),
                "phone": phones[0] if phones else None,
                "tags": c.get("tags") or [],
                "notes": c.get("notes") or None,
                "source": ("CRM" if isinstance(cf, dict)
                           and (cf.get("legacy_crm_id") or cf.get("crm_client")) else None),
                "created_at": c.get("discovered_at") or c.get("created_at"),
                # Этап, сумма, напоминание и последнее касание: None — не в воронке.
                "crm": c.get("crm"),
            })
        result = {"contacts": rows, "total": page["total"], "offset": offset}
        # The tag catalogue is owner-wide, not a facet of the result page.
        # New clients can reuse it; legacy requests still get all_tags.
        if request.query.get("facets") != "0":
            tags_row = await _safe_fetch(pool,
                "SELECT DISTINCT unnest(tags) AS tag FROM unified_contacts "
                "WHERE owner_id=$1 ORDER BY tag", uid)
            result["all_tags"] = [r["tag"] for r in tags_row]
        return _json_resp(result)

    async def crm_contact_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        first_name = str(data.get("first_name", "")).strip()
        last_name = str(data.get("last_name", "")).strip() or None
        username = str(data.get("username", "")).strip().lstrip("@") or None
        phone = str(data.get("phone", "")).strip() or None
        tg_user_id_raw = data.get("tg_user_id")
        tags = [str(t).strip() for t in (data.get("tags") or []) if str(t).strip()]
        notes = str(data.get("notes", "")).strip() or None
        if not first_name and not username and not phone:
            return _err("Укажите имя, @username или номер телефона", 400)
        try:
            tg_user_id = int(tg_user_id_raw) if tg_user_id_raw else None
        except (TypeError, ValueError):
            return _err("Telegram ID — это число", 400)
        # Шаг 5 сведения двух баз: клиент пишется прямо в «Контакты», старая
        # таблица crm_contacts больше не пополняется. Придуманный Telegram ID
        # (раньше — случайное число, если поле пустое) больше не нужен.
        from services.contacts_hub.legacy_crm import add_crm_client
        cid = await add_crm_client(
            pool, uid, tg_user_id=tg_user_id, username=username,
            first_name=first_name, last_name=last_name, phone=phone,
            tags=tags, notes=notes)
        if not cid:
            log.error("crm_contact_create uid=%d: контакт не сохранён", uid)
            return _err("Контакт не сохранён.", 500)
        return _json_resp({"id": cid, "ok": True})

    async def crm_contact_delete(request: web.Request) -> web.Response:
        """Удалить человека из «Клиентов» = из «Контактов» (база одна).

        id — uuid контакта. Если у контакта есть пара в старой таблице
        (custom_fields.legacy_crm_id), она удаляется тоже: иначе старые
        читатели crm_contacts продолжали бы писать удалённому. Числовой id —
        старая строка crm_contacts (страница, открытая до выкладки): удаляется
        она и её зеркало.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        raw = (request.match_info.get("contact_id") or "").strip()
        import uuid as _uuid

        from services.contacts_hub.legacy_crm import forget_legacy_row
        try:
            if raw.isdigit():
                legacy_id = int(raw)
                mirror = await pool.fetchval(
                    "DELETE FROM unified_contacts WHERE owner_id=$1 "
                    "AND custom_fields->>'legacy_crm_id' = $2::text RETURNING id",
                    uid, str(legacy_id))
                gone = await forget_legacy_row(pool, uid, legacy_id)
                if mirror is None and not gone:
                    # Ни зеркала, ни старой строки: либо уже удалён, либо чужой.
                    # «Удалено» здесь было бы ложью — список перезагрузится и
                    # покажет человека на месте.
                    return _err("Клиент не найден", 404)
                return _json_resp({"ok": True})
            try:
                cid = _uuid.UUID(raw)
            except ValueError:
                return _err("Неверный идентификатор контакта", 400)
            row = await pool.fetchrow(
                "DELETE FROM unified_contacts WHERE id=$1 AND owner_id=$2 "
                "RETURNING id, custom_fields->>'legacy_crm_id' AS legacy", cid, uid)
            if row is None:
                return _err("Клиент не найден", 404)
            legacy = row["legacy"]
            if legacy and str(legacy).isdigit():
                await forget_legacy_row(pool, uid, int(legacy))
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("crm_contact_delete uid=%d id=%s", uid, raw[:40])
            return _owner_reason.response(exc)

    async def delete_template(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tpl_id = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            # Та же таблица, что у asset_template_delete, и ответ обязан быть
            # таким же честным: без RETURNING «удалено» приходило и на чужой,
            # и на уже удалённый шаблон.
            gone = await pool.fetchval(
                "DELETE FROM asset_templates WHERE id=$1 AND owner_id=$2 RETURNING id",
                tpl_id, uid)
            if gone is None:
                return _err("Шаблон не найден", 404)
            return _json_resp({"ok": True})
        except Exception:
            log.exception("delete_template")
            return _err("Не удалось удалить", 500)

    # Группы, в которые «💬 В чаты» может написать: импортированные группы
    # активных аккаунтов владельца. Тот же набор читает исполнитель
    # group_announce, когда ему передан chat_ids, — список не обещает того,
    # чего рассылка не найдёт.
    _CAMPAIGN_CHATS_LIMIT = 500

    async def campaign_chats(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = (request.rel_url.query.get("q") or "").strip()[:100]
        where = ("mc.owner_id=$1 AND mc.type IN ('megagroup','supergroup','group','chat','gigagroup') "
                 "AND a.is_active=TRUE AND a.session_str IS NOT NULL")
        args: list = [uid]
        if q:
            args.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
            where += " AND (mc.title ILIKE $2 OR mc.username ILIKE $2)"
        base = ("FROM managed_channels mc JOIN tg_accounts a "
                "ON a.id=mc.acc_id AND a.owner_id=mc.owner_id WHERE " + where)
        rows = await _safe_fetch(pool,
            "SELECT mc.channel_id AS chat_id, mc.acc_id, mc.title, mc.username, "
            "mc.members_count AS members, COALESCE(NULLIF(a.first_name,''), a.phone) AS acc_label "
            + base + f" ORDER BY mc.members_count DESC NULLS LAST, mc.channel_id LIMIT {_CAMPAIGN_CHATS_LIMIT}",
            *args)
        total = await _safe_count(pool, "SELECT COUNT(*) " + base, *args)
        return _json_resp({"chats": [dict(r) for r in rows], "total": int(total or 0),
                           "limit": _CAMPAIGN_CHATS_LIMIT})

    async def campaign_launch(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            spec = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        from services import campaign_hub
        try:
            res = await campaign_hub.launch_campaign(pool, uid, spec)
        except campaign_hub.CampaignSpecError as exc:
            return _err(str(exc), 400)
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("campaign_launch uid=%s", uid)
            return _owner_reason.response(exc)
        if not res.get("children"):
            why = "; ".join(res.get("errors") or []) or "нет целей для запуска"
            return _err(f"Кампания не запущена: {why}", 400)
        return _json_resp({"ok": True, **res})

    async def campaign_status_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            cid = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        from services import campaign_hub
        try:
            st = await campaign_hub.campaign_status(pool, uid, cid)
        except Exception as exc:
            log.exception("campaign_status uid=%s cid=%s", uid, cid)
            return _owner_reason.response(exc)
        if st is None:
            return _err("Кампания не найдена", 404)
        return _json_resp(st)

    async def campaigns_launched(request: web.Request) -> web.Response:
        """Запущенные кампании со своим прогрессом: GET /api/miniapp/campaigns/launched.

        Посмотреть ОДНУ кампанию можно было по id, а списка не было совсем:
        идентификатор жил в памяти экрана, и закрытое приложение уносило волну
        навсегда — ни истории, ни отчёта.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 20, 100)
        offset = _list_offset(request)
        from services import campaign_hub
        try:
            data = await campaign_hub.list_campaigns(
                pool, uid, limit=limit, offset=offset)
        except Exception as exc:
            log.exception("campaigns_launched uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать список кампаний.")
        return _json_resp({"ok": True, **data,
                           **_page_meta(offset, limit,
                                        len(data["items"]), data["total"])})

    async def broadcasts_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # История была обрезана тридцатью без признака обрезки: тридцать первая
        # рассылка просто не существовала для владельца, и понять это было
        # неоткуда. Плюс срез по статусу — неудачные рассылки ищут именно так.
        try:
            limit = min(validate_integer(request.query.get("limit", "30"),
                                         min_val=1, max_val=200) or 30, 200)
        except (ValueError, TypeError):
            limit = 30
        try:
            offset = max(validate_integer(request.query.get("offset", "0"),
                                          min_val=0, max_val=100000) or 0, 0)
        except (ValueError, TypeError):
            offset = 0
        status = (request.query.get("status") or "").strip().lower()
        # Поиск по истории рассылок. Без него найти «ту рассылку про скидку»
        # среди сотен можно было только прокруткой: срез по статусу сужает до
        # сотни, а дальше — глазами. Ищем по тексту сообщения и по нику бота,
        # то есть по двум вещам, которые владелец и помнит.
        q = (request.query.get("q") or "").strip()[:100]

        counts: dict = {}
        totals_error = ""
        try:
            agg = await pool.fetch(
                "SELECT status, COUNT(*) AS n, "
                "       COALESCE(SUM(sent_count), 0)   AS sent, "
                "       COALESCE(SUM(failed_count), 0) AS failed "
                "FROM broadcasts WHERE created_by=$1 GROUP BY status", uid)
            sent_all = failed_all = 0
            for r in agg:
                counts[(r["status"] or "").lower() or "unknown"] = int(r["n"] or 0)
                sent_all += int(r["sent"] or 0)
                failed_all += int(r["failed"] or 0)
            # Доставляемость по ВСЕЙ истории: экран расписания считал её по
            # странице в тридцать строк и показывал как общий процент.
            totals = {"sent": sent_all, "failed": failed_all}
        except Exception as exc:
            # Без итога экран показывал доставляемость как ноль процентов —
            # «ничего не дошло» вместо «мы не посчитали».
            log.warning("broadcasts uid=%d: агрегат недоступен: %s", uid, exc)
            totals = {}
            totals_error = _owner_reason.classify(exc).message
        total = sum(counts.values()) if counts else await _safe_count(
            pool, "SELECT COUNT(*) FROM broadcasts WHERE created_by=$1", uid)
        # Неизвестный статус не отбрасываем молча: если его нет среди
        # существующих, список по нему пуст, и это честный ответ.
        if status and status not in counts:
            status = ""

        cols = """b.id, b.bot_id, mb.username AS bot_username,
                  b.message_text, b.status, b.sent_count, b.failed_count,
                  b.total_users, b.created_at, b.status_note, b.buttons"""
        # Условие собирается ОДНО на оба случая: две почти одинаковые ветки
        # запроса расходятся при первой же правке (так срез по статусу однажды
        # уже существовал только в одной из них).
        where = ["b.created_by=$1"]
        args: list = [uid]
        if status:
            args.append(status)
            where.append(f"lower(b.status)=${len(args)}")
        if q:
            args.append(f"%{q}%")
            where.append(f"(b.message_text ILIKE ${len(args)} "
                         f"OR mb.username ILIKE ${len(args)})")
        cond = " AND ".join(where)
        rows = await _safe_fetch(pool,
            f"""SELECT {cols} FROM broadcasts b
                JOIN managed_bots mb ON mb.bot_id=b.bot_id
                WHERE {cond}
                ORDER BY b.created_at DESC, b.id
                LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}""",
            *args, limit, offset)
        if q:
            # Под поиском «всего» — это найденное, а не вся история: число из
            # агрегата здесь означало бы «показано 30 из 412», где 412 никак
            # не связано с тем, что на экране. Считаем ровно по тому же
            # условию, что и выдача.
            shown_total = await _safe_count(
                pool,
                f"""SELECT COUNT(*) FROM broadcasts b
                    JOIN managed_bots mb ON mb.bot_id=b.bot_id
                    WHERE {cond}""",
                *args)
        elif status:
            shown_total = counts.get(status, len(rows) + offset)
        else:
            shown_total = total
        return _json_resp({
            "broadcasts": rows,
            "total": total,
            "counts": counts,
            "totals": totals,
            "totals_error": totals_error,
            "status": status,
            "q": q,
            "found": shown_total if q else None,
            "page": {"offset": offset, "limit": limit,
                     "has_more": offset + len(rows) < shown_total},
        })

    async def broadcast_schedule(request: web.Request) -> web.Response:
        """Рассылка с расписанием: POST /api/miniapp/broadcasts/schedule.

        Адрес один. Был ещё алиас в единственном числе (`/broadcast/schedule`)
        на тот же обработчик — экран его не звал, а второй адрес одной ручки
        только путает того, кто ищет, откуда приходит запрос."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        bot_id = tg_id(body.get("bot_id"), positive=True)
        # Фронт (submitScheduledBroadcast) шлёт message_text/scheduled_at — принимаем
        # оба контракта (иначе кнопка «Запланировать» отдавала бы 400/404).
        text = validate_string(body.get("text") or body.get("message_text"), max_len=4096)
        if not bot_id or not text:
            return _err("Нужны идентификатор бота и текст")
        text = post_format.to_telegram_html(text)
        try:
            bot_id_int = int(bot_id)
        except (TypeError, ValueError):
            return _err("Неверный идентификатор бота")
        _segment = str(body.get("segment") or "all")
        if not _is_known_segment(_segment):
            return _err("Неизвестный сегмент аудитории")
        schedule = {
            "schedule_minutes": body.get("schedule_minutes"),
            "scheduled_for": body.get("scheduled_for") or body.get("scheduled_at"),
            "segment": _segment,
            "buttons": body.get("buttons"),
        }
        try:
            from services.broadcaster import mass_broadcast_with_scheduling
            result = await mass_broadcast_with_scheduling(pool, uid, bot_id_int, text, schedule)
            if result.get("ok"):
                return _json_resp(result)
            return _err(result.get("error") or "Не удалось поставить рассылку", 400)
        except Exception:
            log.exception("broadcast_schedule uid=%d bot=%d", uid, bot_id_int)
            return _err("Не удалось создать отложенную рассылку", 500)

    async def templates(request: web.Request) -> web.Response:
        """A consistent owner-scoped page with a version for optimistic editing."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = (request.query.get("q") or "").strip()[:100]
        try:
            rows = await pool.fetch(
                """WITH matching AS MATERIALIZED (
                       SELECT id, created_at FROM asset_templates
                       WHERE owner_id=$1 AND asset_type='post'
                         AND ($2='' OR strpos(lower(name),lower($2))>0
                              OR strpos(lower(template->>'text'),lower($2))>0)
                   ), page AS (
                       SELECT t.id,t.name,t.asset_type,t.template,t.created_at,
                              md5(jsonb_build_array(t.name,t.template)::text) AS revision
                       FROM (
                           SELECT id,created_at FROM matching
                           ORDER BY created_at DESC,id DESC LIMIT $3 OFFSET $4
                       ) p JOIN asset_templates t ON t.id=p.id
                   )
                   SELECT c.total,page.* FROM (SELECT count(*) AS total FROM matching) c
                   LEFT JOIN page ON true ORDER BY page.created_at DESC,page.id DESC""",
                uid, q, _list_limit(request, 30, 200), _list_offset(request),
            )
            out = []
            for row in rows:
                if row["id"] is None:
                    continue
                entry = dict(row)
                del entry["total"]
                if isinstance(entry["template"], str):
                    entry["template"] = _json.loads(entry["template"])
                out.append(entry)
            return _json_resp({"templates": out, "total": rows[0]["total"]})
        except Exception:
            log.exception("post_templates_list uid=%s", uid)
            return _err("Не удалось загрузить шаблоны", 503)

    async def update_template(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        tpl_id = validate_integer(request.match_info.get("tpl_id"), min_val=1, max_val=2**63-1)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        if not tpl_id or not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        revision = body.get("expected_revision")
        if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{32}", revision)):
            return _err("Неверная версия шаблона", 400)
        name = _text(body.get("name"))
        text = _text(body.get("text"))
        if not name or not text:
            return _err("Укажите название и текст")
        if len(text) > 4096:
            return _err("Текст длиннее 4096 символов")
        try:
            row = await pool.fetchrow(
                """WITH current AS MATERIALIZED (
                       SELECT id,name,template,md5(jsonb_build_array(name,template)::text) AS revision
                       FROM asset_templates
                       WHERE id=$1 AND owner_id=$2 AND asset_type='post' FOR NO KEY UPDATE
                   ), written AS (
                       UPDATE asset_templates t
                       SET name=$3, template=c.template || jsonb_build_object('text',$4::text)
                       FROM current c WHERE t.id=c.id AND t.owner_id=$2
                         AND ($5::text IS NULL OR c.revision=$5)
                         AND (c.name,c.template->>'text') IS DISTINCT FROM ($3::text,$4::text)
                       RETURNING md5(jsonb_build_array(t.name,t.template)::text) AS revision
                   )
                   SELECT c.id,COALESCE(w.revision,c.revision) AS revision,
                          w.revision IS NULL AND (c.name,c.template->>'text')
                            IS DISTINCT FROM ($3::text,$4::text) AS conflict
                   FROM current c LEFT JOIN written w ON true""",
                tpl_id, uid, name, text, revision,
            )
        except Exception as exc:
            log.exception("update_template uid=%s tpl=%s", uid, tpl_id)
            return _owner_reason.response(exc)
        if not row:
            return _err("Шаблон не найден", 404)
        if row["conflict"]:
            return _err("Шаблон изменился. Ваш текст не сохранён поверх новой версии.", 409)
        return _json_resp({"ok": True, "id": row["id"], "revision": row["revision"]})

    async def create_template(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        name = _text(body.get("name"))
        text = _text(body.get("text"))
        if not name:
            return _err("Нужно название")
        if not text:
            return _err("Нужен текст")
        if len(text) > 4096:
            return _err("Текст длиннее 4096 символов")
        try:
            row = await pool.fetchrow(
                "INSERT INTO asset_templates(owner_id, asset_type, name, template) VALUES($1,'post',$2,$3::jsonb) RETURNING id",
                uid, name, _json.dumps({"text": text}))
            return _json_resp({"ok": True, "id": row["id"]})
        except Exception:
            log.exception("create_template uid=%d", uid)
            return _err("Не удалось создать шаблон", 500)

    async def asset_template_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tpl_id = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            tpl = await pool.fetchrow(
                "SELECT * FROM asset_templates WHERE id=$1 AND owner_id=$2", tpl_id, uid
            )
            if not tpl:
                return _err("Не найдено", 404)
            return _json_resp(dict(tpl))
        except Exception as exc:
            log.exception("asset_template_detail uid=%d tpl=%d", uid, tpl_id)
            return _owner_reason.response(exc)

    async def asset_template_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tpl_id = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            result = await pool.execute(
                "DELETE FROM asset_templates WHERE id=$1 AND owner_id=$2", tpl_id, uid
            )
            if result == "DELETE 0":
                return _err("Не найдено", 404)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("asset_template_delete uid=%d tpl=%d", uid, tpl_id)
            return _owner_reason.response(exc)

    app.router.add_post("/api/miniapp/campaign/plan", campaign_plan)
    app.router.add_post("/api/miniapp/broadcast", create_broadcast)
    app.router.add_get("/api/miniapp/broadcast/recipients", broadcast_recipients)
    app.router.add_get("/api/miniapp/broadcast/best_time", broadcast_best_time)
    app.router.add_get("/api/miniapp/broadcast/{bc_id}/resend/preview",
                       broadcast_resend_preview)
    app.router.add_post("/api/miniapp/broadcast/{bc_id}/resend", broadcast_resend)
    app.router.add_post("/api/miniapp/broadcast/ab_test", broadcast_ab_test)
    app.router.add_get("/api/miniapp/broadcast/{bc_id}/analytics", broadcast_analytics)
    app.router.add_get("/api/miniapp/crm/contacts", crm_contacts)
    app.router.add_post("/api/miniapp/crm/contact", crm_contact_create)
    app.router.add_delete("/api/miniapp/crm/contact/{contact_id}", crm_contact_delete)
    app.router.add_delete("/api/miniapp/template/{tpl_id}", delete_template)
    app.router.add_put("/api/miniapp/template/{tpl_id}", update_template)
    app.router.add_get("/api/miniapp/crm/deals", crm_deals)
    app.router.add_post("/api/miniapp/crm/deal", create_crm_deal)
    app.router.add_put("/api/miniapp/crm/deal/{deal_id}/stage", update_crm_deal_stage)
    app.router.add_put("/api/miniapp/crm/deal/{deal_id}", update_crm_deal)
    app.router.add_delete("/api/miniapp/crm/deal/{deal_id}", delete_crm_deal)
    app.router.add_get("/api/miniapp/crm/deal/{deal_id}/activity", crm_deal_activity)
    app.router.add_post("/api/miniapp/crm/deal/{deal_id}/note", crm_deal_add_note)
    app.router.add_put("/api/miniapp/crm/deal/{deal_id}/reminder", crm_deal_reminder)
    app.router.add_get("/api/miniapp/crm/loss_reasons", crm_loss_reasons)
    app.router.add_put("/api/miniapp/crm/deal/{deal_id}/lost_reason",
                       crm_deal_lost_reason)
    # До /campaign/{campaign_id}: иначе «chats» уйдёт туда как номер кампании.
    app.router.add_get("/api/miniapp/campaign/chats", campaign_chats)
    app.router.add_post("/api/miniapp/campaign/launch", campaign_launch)
    app.router.add_get("/api/miniapp/campaigns/launched", campaigns_launched)
    app.router.add_get("/api/miniapp/campaign/{campaign_id}", campaign_status_get)
    app.router.add_get("/api/miniapp/broadcasts", broadcasts_list)
    app.router.add_post("/api/miniapp/broadcasts/schedule", broadcast_schedule)
    app.router.add_get("/api/miniapp/templates", templates)
    app.router.add_post("/api/miniapp/template", create_template)
    # ── Библиотека готовых пресетов ───────────────────────────────────────
    # `services/preset_templates` — 67 КБ готовых настроек: 26 пресетов на
    # четыре типа актива (канал, группа, бот, пост), у каждого название,
    # описание, настраиваемые поля с подстановками {{KEY}} и готовый шаблон.
    # Дверь была одна, в боте (`bot/handlers/asset_templates.py`). Мини-апп
    # показывал только СВОИ шаблоны владельца: библиотеки, из которой их
    # берут, там не было вовсе — то есть владелец мини-аппа начинал с пустого
    # списка и сочинял описание канала с нуля.

    async def preset_library(request: web.Request) -> web.Response:
        """Пресеты по типам актива с полями настройки и предпросмотром."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import preset_templates as _pt
        want = validate_string(request.query.get("asset_type"), 16,
                               required=False) or ""
        if want and want not in _pt.PRESETS:
            return _err("Неизвестный тип актива", 400)
        types = [want] if want else list(_pt.PRESETS)
        out = []
        for atype in types:
            for pr in _pt.get_presets(atype):
                # Предпросмотр считаем ПОДСТАВЛЕННЫМ: сырые {{COMPANY}} на
                # экране — это то самое, от чего `render_template` и спасает,
                # и один раз они уже утекали людям.
                subs = _pt.default_subs(pr)
                tpl = _pt.render_template(pr.get("template") or {}, subs)
                out.append({
                    "key": f"{atype}__{pr['id']}",
                    "asset_type": atype,
                    "asset_label": _PRESET_TYPE_RU.get(atype, atype),
                    "id": pr.get("id"),
                    "name": pr.get("name") or "",
                    "description": pr.get("description") or "",
                    "fields": [{
                        "key": f.get("key"),
                        "label": f.get("label") or f.get("key"),
                        "default": f.get("default") or "",
                    } for f in (pr.get("customize_fields") or []) if f.get("key")],
                    "preview": _preset_preview(atype, tpl),
                })
        return _json_resp({
            "items": out,
            "total": len(out),
            "types": [{"key": k, "label": _PRESET_TYPE_RU.get(k, k),
                       "count": len(v)} for k, v in _pt.PRESETS.items()],
        })

    async def preset_library_clone(request: web.Request) -> web.Response:
        """Скопировать пресет в свои шаблоны. body: {key, subs: {KEY: value}}.

        Подстановки прогоняются через `render_template` — единственный
        источник правды для {{KEY}}. Копия отменяема: это строка в
        `asset_templates`, её можно удалить тут же на экране.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        from services import preset_templates as _pt
        key = validate_string(body.get("key"), 64, required=False) or ""
        preset = _pt.get_preset_by_key(key)
        if not preset:
            return _err("Такого пресета нет", 404)
        atype = key.split("__")[0]
        subs = _pt.default_subs(preset)
        given = body.get("subs")
        if isinstance(given, dict):
            allowed = {f.get("key") for f in (preset.get("customize_fields") or ())}
            for k, v in given.items():
                # Подставляем ТОЛЬКО объявленные пресетом поля: иначе телом
                # запроса можно было бы заменить любую строку шаблона.
                if k in allowed and k:
                    subs[k] = validate_string(v, 400, required=False) or ""
            op = (subs.get("OPERATOR") or "").lstrip("@")
            subs["OPERATOR"] = f"@{op}" if op else ""
            subs["OPERATOR_LINE"] = f" пишите @{op}" if op else ""
        tpl = _pt.render_template(preset.get("template") or {}, subs)
        name = validate_string(body.get("name"), 120, required=False) \
            or preset.get("name") or "Шаблон"
        try:
            row = await _safe_fetchrow(
                pool,
                "INSERT INTO asset_templates(owner_id, asset_type, name, template) "
                "VALUES($1,$2,$3,$4::jsonb) RETURNING id",
                uid, atype, name, _json.dumps(tpl, ensure_ascii=False))
        except Exception as exc:
            log.exception("preset_library_clone uid=%s key=%s", uid, key)
            return _owner_reason.response(exc)
        if not row:
            return _err("Не удалось сохранить шаблон", 500)
        return _json_resp({"ok": True, "id": int(row["id"]),
                           "asset_type": atype, "name": name})

    app.router.add_post("/api/miniapp/asset_template", create_template)
    app.router.add_get("/api/miniapp/preset_library", preset_library)
    app.router.add_post("/api/miniapp/preset_library/clone", preset_library_clone)
    app.router.add_get("/api/miniapp/asset_template/{tpl_id}", asset_template_detail)
    app.router.add_delete("/api/miniapp/asset_template/{tpl_id}", asset_template_delete)

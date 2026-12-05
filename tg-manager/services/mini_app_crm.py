"""Единый инбокс и воронка денег — маршруты мини-аппа.

* `/api/miniapp/inbox*` — разговоры со всех аккаунтов, Хранилища, релея и
  ботов-продавцов одним списком (services/unified_inbox.py) и ответ через
  релей бота;
* `/api/miniapp/money_funnel*` — охват → подписка → ответ → покупка по
  кампаниям, расход и стоимость лида (services/money_funnel.py);
* `/api/miniapp/cohorts` — когорты по месяцу/неделе прихода, удержание и LTV
  по источникам (services/cohorts.py);
* `/api/miniapp/money_settings` — основная валюта отчётов и ручные курсы
  (services/owner_currency.py).

Всё скоупится по владельцу из сессии: чужой peer_user_id даёт пустую ленту,
а не чужую переписку, потому что каждая выборка фильтруется owner_id.
"""
from __future__ import annotations

import html as _html

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import cohorts as _co
    from services import money_funnel as _mf
    from services import owner_currency as _oc
    from services import unified_inbox as _ui
    from services.mini_app_api import (
        _INTERNAL_ERROR, _err, _get_uid, _json_resp, bad_body_response, log,
    )

    from datetime import datetime, timezone
    import uuid
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    from services.contacts_hub import workbench

    def _workbench_zone(raw):
        if not isinstance(raw, str) or not 1 <= len(raw) <= 80:
            raise ValueError
        if raw in ("UTC", "Etc/UTC", "Etc/GMT", "GMT"):
            return timezone.utc
        # Older ICU/WebViews and system TZDBs expose different names for Kyiv.
        names = ("Europe/Kyiv", "Europe/Kiev") if raw in ("Europe/Kyiv", "Europe/Kiev") else (raw,)
        for name in names:
            try:
                return ZoneInfo(name)
            except ZoneInfoNotFoundError:
                pass
        raise ValueError

    def _workbench_time(raw):
        if not isinstance(raw, str) or not 1 <= len(raw) <= 64:
            raise ValueError
        value = datetime.fromisoformat(raw)
        if value.tzinfo is None:
            raise ValueError
        return value

    async def crm_workbench(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bucket = request.query.get("bucket", "overdue")
        try:
            offset = int(request.query.get("offset", "0"))
            if (bucket not in (*workbench.BUCKETS, workbench.ATTENTION)
                    or not 0 <= offset <= 100_000 or (bucket == workbench.ATTENTION and offset)):
                raise ValueError
        except ValueError:
            return _err("Неверный фильтр напоминаний", 400)
        try:
            zone = _workbench_zone(request.query.get("tz", "UTC"))
        except ValueError:
            return _json_resp({"error": "Часовой пояс устройства не распознан", "code": "unknown_timezone"},
                              status=400)
        return _json_resp(await workbench.queue(pool, uid, zone, datetime.now(timezone.utc), bucket, offset))

    async def crm_workbench_reminder_action(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            contact_id = uuid.UUID(request.match_info["contact_id"])
            data = await request.json()
            if not isinstance(data, dict) or "version" not in data:
                raise ValueError
            due = _workbench_time(data.get("due"))
            version = _workbench_time(data["version"]) if data["version"] is not None else None
            action = data.get("action")
            if action == "complete":
                new_due = None
            elif action == "tomorrow":
                zone = _workbench_zone(data.get("tz", "UTC"))
                # Preserve a reminder already scheduled past tomorrow morning.
                target = workbench.local_morning(datetime.now(timezone.utc), zone, 9)
                if target <= due:
                    return _err("Срок уже позже завтрашнего утра. Выберите дату в карточке.", 400)
                new_due = target
            else:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            return _err("Некорректное напоминание или действие", 400)
        result = await workbench.apply_reminder_action(
            pool, uid, contact_id, due=due, version=version, new_due=new_due)
        if result == "missing":
            return _err("Контакт не найден", 404)
        if result == "stale":
            return _err("Напоминание уже изменено. Обновите рабочий центр.", 409)
        return _json_resp({"ok": True})

    app.router.add_get("/api/miniapp/crm/workbench", crm_workbench)
    app.router.add_post("/api/miniapp/crm/workbench/{contact_id}/reminder", crm_workbench_reminder_action)

    def _peer(request):
        try:
            v = int(request.match_info["peer_user_id"])
        except (KeyError, ValueError):
            return None
        return v if v > 0 else None

    async def inbox_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        waiting = request.query.get("waiting") in ("1", "true", "yes")
        try:
            limit = max(1, min(int(request.query.get("limit") or 100), 300))
        except ValueError:
            limit = 100
        try:
            out = await _ui.list_threads(pool, uid, only_waiting=waiting, limit=limit)
            # Тип входящего у ждущих: «готов купить», «цена», «жалоба» —
            # services/ai_inbox_assist.label_threads.
            from services.ai_inbox_assist import label_threads
            label_threads(out.get("threads") or [])
            return _json_resp(out)
        except Exception:
            log.exception("inbox_list uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    async def inbox_thread(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        try:
            return _json_resp(await _ui.get_thread(pool, uid, pid, limit=200))
        except Exception:
            log.exception("inbox_thread uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    async def inbox_read(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        try:
            return _json_resp({"ok": True, "marked": await _ui.mark_read(pool, uid, pid)})
        except Exception:
            log.exception("inbox_read uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    async def inbox_reply(request: web.Request) -> web.Response:
        """Ответить человеку через релей бота, которому он написал.

        Только релей: ответ от имени аккаунта флота требует захвата сессии,
        которую в этот момент держит слушатель, а второй коннект на ту же
        сессию — AUTH_KEY_DUPLICATED. Для аккаунтов экран даёт ссылку в Telegram.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        text = str((body or {}).get("text") or "").strip()
        if not text:
            return _err("Пустой ответ", 400)
        if len(text) > 4000:
            return _err("Слишком длинный ответ (больше 4000 знаков)", 400)
        try:
            bot_id = int((body or {}).get("bot_id") or 0)
        except (TypeError, ValueError):
            bot_id = 0
        try:
            from database import db as _db
            sess = await _db.fetchrow_bot(pool,
                """SELECT rs.id, rs.user_id, mb.token
                     FROM relay_sessions rs
                     JOIN managed_bots mb ON mb.bot_id = rs.bot_id
                    WHERE rs.user_id=$1 AND mb.added_by=$2
                      AND ($3::bigint = 0 OR rs.bot_id = $3)
                    ORDER BY rs.last_activity DESC LIMIT 1""", pid, uid, bot_id)
            if not sess:
                return _err("Этому человеку можно ответить только в Telegram: "
                            "через релей бота он не писал", 404)
            import aiohttp as _aiohttp
            from services import bot_api as _bapi
            async with _aiohttp.ClientSession() as http:
                # Бот шлёт с parse_mode=HTML: текст владельца экранируем, иначе
                # «<» в ответе ломает отправку целиком.
                ok, _ = await _bapi.send_message(http, sess["token"], sess["user_id"],
                                                 _html.escape(text))
            if not ok:
                return _err("Не удалось отправить: человек мог заблокировать бота", 409)
            await _db.save_relay_message(pool, sess["id"], "out", text)
            return _json_resp({"ok": True})
        except Exception:
            log.exception("inbox_reply uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    async def money_funnel_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = int(request.query.get("days") or 30)
        except ValueError:
            days = 30
        try:
            return _json_resp(await _mf.build(pool, uid, days))
        except Exception:
            log.exception("money_funnel uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    async def money_funnel_spend(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        try:
            cid = int((body or {}).get("campaign_id") or 0)
        except (TypeError, ValueError):
            cid = 0
        if cid <= 0:
            return _err("Не выбрана кампания", 400)
        try:
            res = await _mf.set_spend(pool, uid, cid, (body or {}).get("amount"),
                                      (body or {}).get("currency") or "RUB")
            return _json_resp({"ok": True, **res})
        except LookupError as e:
            return _err(str(e), 404)
        except ValueError as e:
            return _err(str(e), 400)
        except Exception:
            log.exception("money_funnel_spend uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    async def cohorts_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        grain = request.query.get("grain") or "month"
        try:
            periods = int(request.query.get("periods") or 0) or None
        except ValueError:
            periods = None
        try:
            return _json_resp(await _co.report(pool, uid, grain=grain, periods=periods))
        except Exception:
            log.exception("cohorts uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    async def money_settings_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            conv, money = await _oc.load(pool, uid)
            money["effective_rates"] = {
                c: conv.rate(c) for c in (*_oc.MAIN_CURRENCIES, "XTR")
                if c != conv.main and conv.rate(c) is not None}
            return _json_resp(money)
        except Exception:
            log.exception("money_settings uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    async def money_settings_set(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос", 400)
        try:
            res = await _oc.set_settings(pool, uid, body.get("currency"),
                                         body.get("manual_rates"))
            return _json_resp({"ok": True, **res})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception:
            log.exception("money_settings_set uid=%s", uid)
            return _err(_INTERNAL_ERROR, 500)

    app.router.add_get("/api/miniapp/inbox", inbox_list)
    app.router.add_get("/api/miniapp/inbox/{peer_user_id}", inbox_thread)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/read", inbox_read)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/reply", inbox_reply)
    app.router.add_get("/api/miniapp/money_funnel", money_funnel_get)
    app.router.add_post("/api/miniapp/money_funnel/spend", money_funnel_spend)
    app.router.add_get("/api/miniapp/cohorts", cohorts_get)
    app.router.add_get("/api/miniapp/money_settings", money_settings_get)
    app.router.add_post("/api/miniapp/money_settings", money_settings_set)

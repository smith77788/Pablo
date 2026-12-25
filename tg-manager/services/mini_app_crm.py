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
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _cached_user,
        _err, _get_uid, _json_resp, bad_body_response, log,
    )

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
        except _ui.InboxUnavailable:
            log.warning("inbox_list: unavailable")
            return _err("Входящие временно недоступны. Обновите список.", 503)
        except Exception as exc:
            log.warning("inbox_list: failed")
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать входящие.")


    async def inbox_thread(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        try:
            return _json_resp(await _ui.get_thread(pool, uid, pid, limit=200))
        except Exception as exc:
            log.exception("inbox_thread uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать переписку.")

    async def inbox_read(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        try:
            return _json_resp({"ok": True, "marked": await _ui.mark_read(pool, uid, pid)})
        except Exception as exc:
            log.exception("inbox_read uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось отметить переписку прочитанной.")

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
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        text = str(body.get("text") or "").strip()
        if not text:
            return _err("Пустой ответ", 400)
        if len(text) > 4000:
            return _err("Слишком длинный ответ (больше 4000 знаков)", 400)
        try:
            bot_id = int(body.get("bot_id") or 0)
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
        except Exception:
            log.warning("inbox_reply: lookup unavailable")
            return _err("Не удалось определить диалог. Ответ не отправлялся.", 503)
        if not sess:
            return _err("Этому человеку можно ответить только в Telegram: "
                        "через релей бота он не писал", 404)

        def unknown():
            return _json_resp({"ok": False, "code": "delivery_unknown",
                               "delivery": "unknown",
                               "error": "Telegram не подтвердил итог отправки. "
                                        "Проверьте переписку перед повтором."}, 503)

        try:
            import aiohttp as _aiohttp
            from services import bot_api as _bapi
            async with _aiohttp.ClientSession() as http:
                # Неидемпотентный POST: потерянный ответ не даёт права повторить.
                receipt = await _bapi._call(http, sess["token"], "sendMessage",
                    chat_id=sess["user_id"], text=_html.escape(text),
                    parse_mode="HTML", retry_ambiguous=False)
            if not isinstance(receipt, dict) or receipt.get("outcome_unknown") is True:
                return unknown()
            if receipt.get("ok") is not True:
                code = receipt.get("error_code")
                if receipt.get("ok") is not False or type(code) is not int or code not in {400, 401, 403, 404, 429}:
                    return unknown()
                payload = {"ok": False, "code": "telegram_rejected", "delivery": "rejected",
                           "error": "Telegram отклонил отправку."}
                if code == 429:
                    payload["error"] = "Telegram ограничил отправку. Дождитесь окончания паузы."
                    retry_after = _bapi.retry_after_of(receipt)
                    if retry_after is not None:
                        payload["retry_after"] = retry_after
                return _json_resp(payload, 429 if code == 429 else 409)
            result = receipt.get("result")
            chat = result.get("chat") if isinstance(result, dict) else None
            mid = result.get("message_id") if isinstance(result, dict) else None
            if (type(mid) is not int or mid <= 0 or not isinstance(chat, dict)
                    or type(chat.get("id")) is not int or chat["id"] != pid):
                return unknown()
        except Exception:
            log.warning("inbox_reply: delivery unconfirmed")
            return unknown()

        try:
            await _db.save_relay_message(pool, sess["id"], "out", text, require_receipt=True)
        except Exception:
            # Доставка уже подтверждена. Ошибка записи не означает, что
            # Telegram не получил ответ, и не является сигналом для повтора.
            log.warning("inbox_reply: confirmed delivery, journal unconfirmed")
            return _json_resp({"ok": False, "code": "delivery_record_unavailable",
                               "delivery": "confirmed", "journal": "unconfirmed",
                               "error": "Telegram подтвердил отправку, но запись в журнале "
                                        "не подтверждена. Не отправляйте ответ повторно."}, 503)
        return _json_resp({"ok": True})

    @_cached_user(ttl=30, stale=300)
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
        except Exception as exc:
            log.exception("money_funnel uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось посчитать воронку денег.")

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
        except Exception as exc:
            log.exception("money_funnel_spend uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Расход не сохранён.")

    @_cached_user(ttl=30, stale=300)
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
        except Exception as exc:
            log.exception("cohorts uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось посчитать когорты.")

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
        except Exception as exc:
            log.exception("money_settings uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать денежные настройки.")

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
        except Exception as exc:
            log.exception("money_settings_set uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Денежные настройки не сохранены.")

    app.router.add_get("/api/miniapp/inbox", inbox_list)
    app.router.add_get("/api/miniapp/inbox/{peer_user_id}", inbox_thread)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/read", inbox_read)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/reply", inbox_reply)
    app.router.add_get("/api/miniapp/money_funnel", money_funnel_get)
    app.router.add_post("/api/miniapp/money_funnel/spend", money_funnel_spend)
    app.router.add_get("/api/miniapp/cohorts", cohorts_get)
    app.router.add_get("/api/miniapp/money_settings", money_settings_get)
    app.router.add_post("/api/miniapp/money_settings", money_settings_set)

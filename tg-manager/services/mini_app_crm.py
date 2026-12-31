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
        _csv_resp,
        _err, _get_uid, _json_resp, bad_body_response, log,
    )
    from services.security import validate_string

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
            offset = max(0, min(int(request.query.get("offset") or 0), 1_000_000))
        except ValueError:
            offset = 0
        try:
            overday = request.query.get("overday") in ("1", "true", "yes")
            out = await _ui.list_threads(pool, uid, only_waiting=waiting,
                                         limit=limit, offset=offset,
                                         only_overday=overday,
                                         source=request.query.get("source"),
                                         # «Без карточки» — отбор ЧИТАЮЩИЙ:
                                         # значение приходит всегда и на
                                         # одном месте.
                                         unknown=request.query.get("unknown")
                                         in ("1", "true", "yes"),
                                         # Поиск — тоже отбор, и ищет СЕРВЕР
                                         # по всем разговорам: по загруженной
                                         # сотне «ничего не найдено» значило
                                         # «нет среди ста».
                                         query=request.query.get("q"),
                                         # Тип входящего («готов купить») —
                                         # тоже отбор, и его делает сервер по
                                         # всем ждущим, а не экран по сотне.
                                         intent=request.query.get("intent"),
                                         # «Отложенные» — срез, а не вкладка:
                                         # отбирает сервер по всему ящику,
                                         # иначе «отложил» значило «потерял».
                                         snoozed_only=request.query.get("snoozed")
                                         in ("1", "true", "yes"))
            # Тип входящего у ждущих: «готов купить», «цена», «жалоба» —
            # services/ai_inbox_assist.label_threads.
            from services.ai_inbox_assist import label_threads, money_first
            label_threads(out.get("threads") or [])
            # Очередь ждущих: забытые, потом деньги, потом остальные. Метка
            # типа ставится выше по этой же ручке, поэтому и порядок — здесь:
            # в unified_inbox типов ещё нет.
            if waiting:
                out["threads"] = money_first(out.get("threads") or [])
            # Просьба «больше не пишите» видна и в списке: очередь разбирают по
            # нему, и отказ в ней ничем не отличался от вопроса о цене
            # (services/refusal_words). В реестр ничего не пишем.
            try:
                from services import refusal_words as _rw
                await _rw.mark_threads(pool, uid, out.get("threads") or [])
            except Exception:
                log.warning("inbox_list: просьбы не писать не проверены",
                            exc_info=True)
            return _json_resp(out)
        except Exception as exc:
            log.exception("inbox_list uid=%s", uid)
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
            data = await _ui.get_thread(pool, uid, pid, limit=200)
            # Журнал доступа к клиенту (изобретение №31): открытие переписки
            # записывает та же ручка, что её отдала.
            from services import client_access_log as _cal
            await _cal.record(pool, owner_id=int(uid), actor_id=int(uid),
                              client=pid, what=_cal.VIEW)
            return _json_resp(data)
        except Exception as exc:
            log.exception("inbox_thread uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать переписку.")

    async def inbox_opt_out(request: web.Request) -> web.Response:
        """«Не писать» прямо из переписки — там, где отказ и приходит.

        Реестр (services/contact_opt_out) наполнялся из карточки контакта и из
        результатов инвайта. Но человек пишет «не пишите мне» именно в ЛС, и
        оператор, читающий этот отказ, не мог ничего с ним сделать, не уйдя с
        экрана: отказ оставался словами в переписке, а следующая кампания шла
        тому же человеку.

        Тело {"on": false} возвращает человека в рассылки: отметить можно было
        по ошибке, и снять её должно быть нечем иным, как тем же тапом.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        on = (body or {}).get("on", True) is not False
        try:
            from services import contact_opt_out as _coo
            if on:
                got = await _coo.add(pool, int(uid), str(int(pid)),
                                     reason="попросил не писать в переписке",
                                     source="inbox")
                if not got:
                    return _err("Этого собеседника нечем записать в реестр", 400)
            else:
                await _coo.remove(pool, int(uid), str(int(pid)))
            return _json_resp({"ok": True, "opted_out": on})
        except Exception as exc:
            log.exception("inbox_opt_out uid=%s peer=%s", uid, pid)
            return _owner_reason.response(
                exc, fallback="Не удалось изменить реестр «не писать».")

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

    async def inbox_snooze(request: web.Request) -> web.Response:
        """«Вернусь к этому позже»: убрать разговор из ждущих до срока.

        Это не «прочитано»: ответа не было, и разговор вернётся сам, когда срок
        пройдёт. Срок считает сервер по пресету — телу запроса здесь верить
        нечем, а произвольная метка времени от клиента ушла бы в прошлое или на
        годы вперёд.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        from services import inbox_snooze as _snz
        until = _snz.period_until(body.get("period"))
        if until is None:
            return _err("Выберите, на сколько отложить", 400)
        note = validate_string(body.get("note"), max_len=200) or ""
        try:
            saved = await _snz.set_snooze(pool, uid, pid, until, note)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("inbox_snooze uid=%s peer=%s", uid, pid)
            return _owner_reason.response(exc, fallback="Разговор не отложен.")
        return _json_resp({"ok": True, "until_at": saved.isoformat(),
                           "words": _snz.until_words(saved)})

    async def inbox_wake(request: web.Request) -> web.Response:
        """Вернуть отложенный разговор в «ждут ответа» прямо сейчас."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        from services import inbox_snooze as _snz
        try:
            woke = await _snz.wake(pool, uid, pid)
        except Exception as exc:
            log.exception("inbox_wake uid=%s peer=%s", uid, pid)
            return _owner_reason.response(exc, fallback="Разговор не возвращён.")
        if not woke:
            return _err("Этот разговор не был отложен", 404)
        return _json_resp({"ok": True})

    async def inbox_make_contact(request: web.Request) -> web.Response:
        """Завести клиента прямо из разговора: входящий покупатель — не гость.

        Разговор без контакта в CRM был тупиком: написал покупатель, оператор
        прочитал — и дальше ни карточки, ни воронки, ни обещаний, потому что
        всё это ключуется по ``unified_contacts.id``. Завести человека можно
        было только руками в хабе контактов, по id, который там не виден.

        Имя и ник берутся из самого разговора на СЕРВЕРЕ: телу запроса здесь
        верить нечему, это переписка, то есть данные. Запись идёт одной
        общей дверью (``ensure_contact_by_telegram_id``), чтобы второй
        набор правил не разошёлся с первым.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return _err("Неверный собеседник", 400)
        try:
            from services.contacts_hub.repository import ensure_contact_by_telegram_id

            data = await _ui.get_thread(pool, uid, pid, limit=1)
            if data.get("contact_id"):
                # Карточка уже есть — это не ошибка и не вторая карточка:
                # возвращаем ту же, экран просто её откроет.
                return _json_resp({"ok": True, "contact_id": data["contact_id"],
                                   "created": False})
            name = str(data.get("name") or "").strip()[:120]
            nick = str(data.get("username") or "").strip().lstrip("@")[:32]
            cid = await ensure_contact_by_telegram_id(
                pool, int(uid), pid, username=nick or None,
                display_name=name or None)
            if not cid:
                # Не 502: фронт подменяет такой ответ на «Сервис временно
                # недоступен», и владелец читает поломку одной кнопки как
                # падение всего мини-аппа (tests/test_miniapp_no_gateway_status).
                return _err("Не удалось завести клиента: попробуйте ещё раз", 409)
            return _json_resp({"ok": True, "contact_id": str(cid), "created": True})
        except Exception as exc:
            log.exception("inbox_make_contact uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось завести клиента из разговора.")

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
        confirmed = bool((body or {}).get("confirm"))
        # Сверка ДО отправки — та же, что у релея бота (services/crm_presend):
        # «есть 5 шт.» при остатке 2, просроченное обещание этому же клиенту,
        # скидка выше потолка. В боте она была, в мини-аппе — нет, и один и
        # тот же ответ проверялся или не проверялся в зависимости от того,
        # откуда владелец его отправил. Проверка стоит на СЕРВЕРЕ: экран не
        # может её обойти, а замечания не держат ответ — владелец подтверждает
        # отправку и шлёт.
        if not confirmed:
            from services import crm_presend as _presend
            warnings = await _presend.check(pool, uid, pid, text)
            if warnings:
                # 428 (нужно условие), а не 409: у этой же ручки 409 значит
                # «человек заблокировал бота», и экран обязан отличать
                # «спросить владельца» от «отправить нельзя».
                return _json_resp({
                    "error": "Проверьте перед отправкой: "
                             + "; ".join(warnings)
                             + ". Ответ клиенту ещё не ушёл.",
                    "needs_confirm": True,
                    "warnings": warnings,
                }, status=428)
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
        except Exception as exc:
            log.exception("inbox_reply uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Ответ не отправлен.")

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
            out = await _mf.build(pool, uid, days)
            # Доля мусора в заявках по ссылкам приглашения: рекламщик платит
            # за подписчиков, а счётчик показывает мусор наравне с людьми.
            # Падение этого блока не должно уносить воронку денег.
            try:
                from services import junk_filter as _jf
                out["join_junk"] = await _jf.by_campaign(pool, uid, days)
            except Exception as junk_exc:
                # Причину называем здесь же: дальше owner_reason разбирает
                # ошибку ВОРОНКИ, а эта к ней отношения не имеет.
                log.exception("money_funnel join_junk uid=%s: %s", uid, junk_exc)
            return _json_resp(out)
        except Exception as exc:
            log.exception("money_funnel uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось посчитать воронку денег.")

    async def join_junk_csv(request: web.Request) -> web.Response:
        """Заявки по ссылкам файлом: показать рекламной площадке, вернуть деньги.

        Срез берётся ТОТ ЖЕ, что на экране (junk_filter.by_campaign): вторая
        сборка разошлась бы с первой, и спорить с площадкой пришлось бы
        числами, которых владелец не видел.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = int(request.query.get("days") or 30)
        except ValueError:
            days = 30
        try:
            from services import junk_filter as _jf
            d = await _jf.by_campaign(pool, uid, days)
            rows = _jf.csv_rows(d.get("campaigns") or [])
            if not rows:
                return _err("Заявок за период нет: собирать нечего", 404)
            return _csv_resp("infragram-join-requests.csv", _jf.CSV_HEADER, rows)
        except Exception:
            # Молчаливая пятисотка — поломка, о которой не узнает никто.
            log.exception("join_junk_csv uid=%s", uid)
            return _err("Не удалось собрать файл заявок.", 500)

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
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/opt_out", inbox_opt_out)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/read", inbox_read)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/snooze", inbox_snooze)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/wake", inbox_wake)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/contact", inbox_make_contact)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/reply", inbox_reply)
    app.router.add_get("/api/miniapp/money_funnel", money_funnel_get)
    app.router.add_get("/api/miniapp/join_junk.csv", join_junk_csv)
    app.router.add_post("/api/miniapp/money_funnel/spend", money_funnel_spend)
    app.router.add_get("/api/miniapp/cohorts", cohorts_get)
    app.router.add_get("/api/miniapp/money_settings", money_settings_get)
    app.router.add_post("/api/miniapp/money_settings", money_settings_set)

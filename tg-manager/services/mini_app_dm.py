"""Кампании личных сообщений — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: маршруты `/api/miniapp/dm_campaign/{id}*`
— правка, запуск, пауза, отчёт, журнал, удаление.

Создание кампании здесь НЕ живёт и не должно: создаёт её одна ручка
`POST /api/miniapp/dm_campaigns` (`mini_app_api.dm_campaign_create`) — сегменты,
когорты, полный список целей. Здесь была вторая, `POST /api/miniapp/dm_campaign`,
со своей проверкой и половиной целей (crm и parsed_audience ложились с нулём
получателей); экран её не звал, но она ждала, пока её выберут вместо живой.
Стережёт `tests/test_dm_campaign_single_create_route.py`.

Рассылка в личные — самая баноопасная операция после инвайта, и отвечает за
неё не этот файл: темп, лимиты и карантин аккаунтов живут в
`services/op_worker.py` и `services/dm_*`, постановка — в
`services/operation_bus.py`. Здесь только разбор запроса, скоуп владельца и
русские ошибки. Поведение при переносе не менялось: тела обработчиков и строки
регистрации маршрутов перенесены дословно.
"""
from __future__ import annotations

from aiohttp import web


LEGACY_LOG_NOTE = (
    "Кампания начата до исправления журнала: получатели, заданные только "
    "@username, записаны без имени. Кому из них уже ушло сообщение, журнал не "
    "знает, поэтому повторно им не пишем. Счётчики «Дошло» и «Не дошло» верные.")
UNKNOWN_RECIPIENT = "Получатель не записан (старая запись журнала)"


def _label_unknown_recipients(rows) -> None:
    """Строка без id и без @username — след старой записи журнала.

    Экран называл её «Пользователь 0», и это читалось как реальный человек.
    """
    for r in rows or []:
        if not r.get("tg_user_id") and not r.get("username") and not r.get("name"):
            r["name"] = UNKNOWN_RECIPIENT


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты кампаний личных сообщений на приложении мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _csv_resp, _err, _get_uid, _json, _json_resp, _list_limit,
        _list_offset, _obus, _page_meta, _safe_count, _safe_fetch,
        _safe_fetchrow, log,
    )
    from services.security import (
        is_safe_public_url, validate_string,
    )

    async def dm_campaign_keep_winner(request: web.Request) -> web.Response:
        """Оставить победивший вариант текста для ОСТАВШЕЙСЯ аудитории.

        body: {"off": true} — вернуть обычное чередование вариантов.

        Текст кампании при этом не переписывается: меняется только номер
        варианта, которым пишут всем. Перепиши мы сам текст — номера в журнале
        отправок поменяли бы смысл, и отчёт смешал бы старый B с новым A.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        off = bool(body.get("off"))
        row = await _safe_fetchrow(
            pool, "SELECT id, text_template, params FROM dm_campaigns "
            "WHERE id=$1 AND owner_id=$2", campaign_id, uid)
        if not row:
            return _err("Не найдено", 404)
        from services import campaign_replies as _cr
        from services import dm_variants as _dv
        if off:
            try:
                await pool.execute(
                    "UPDATE dm_campaigns SET params = COALESCE(params,'{}'::jsonb) "
                    "- 'force_variant' WHERE id=$1 AND owner_id=$2",
                    campaign_id, uid)
            except Exception as exc:
                log.exception("dm_campaign_keep_winner off uid=%d cid=%d", uid, campaign_id)
                return _owner_reason.response(
                    exc, fallback="Не удалось вернуть чередование вариантов.")
            return _json_resp({"ok": True, "forced": None})
        texts_n = len(_dv.texts(row.get("text_template") or "", row.get("params") or {}))
        if texts_n < 2:
            return _err("У кампании один текст — оставлять нечего", 409)
        rows = await _cr.by_variant(pool, uid, campaign_id)
        items = _dv.compare(rows) if rows else []
        win = _dv.winner(items)
        if win is None:
            # Назвать победителем шум — хуже, чем не назвать никого.
            return _err(_dv.verdict(items)
                        or "Победителя ещё нет: данных слишком мало", 409)
        try:
            await pool.execute(
                "UPDATE dm_campaigns SET params = "
                "COALESCE(params,'{}'::jsonb) || jsonb_build_object('force_variant', $3::int) "
                "WHERE id=$1 AND owner_id=$2", campaign_id, uid, int(win))
        except Exception as exc:
            log.exception("dm_campaign_keep_winner uid=%d cid=%d", uid, campaign_id)
            return _owner_reason.response(
                exc, fallback="Не удалось закрепить победивший вариант.")
        return _json_resp({"ok": True, "forced": int(win),
                           "label": _dv.label(int(win))})

    async def dm_campaign_followup(request: web.Request) -> web.Response:
        """Дожим по молчавшим: кого дожимать и с каким текстом.

        Отдаёт счёт, объяснение и готовый список получателей в форме
        ``import_list``. САМУ кампанию эта ручка не создаёт: создаёт её одна
        дверь на весь продукт — ``POST /api/miniapp/dm_campaigns`` (ратчет
        ``tests/test_dm_campaign_single_create_route.py``), и экран зовёт её с
        этим списком. Так дожим проходит ту же проверку текста, тот же разбор
        списка и тот же счёт получателей, что любая другая кампания.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        row = await _safe_fetchrow(
            pool, "SELECT id, name, text_template FROM dm_campaigns "
            "WHERE id=$1 AND owner_id=$2", campaign_id, uid)
        if not row:
            return _err("Не найдено", 404)
        from services import campaign_followup as _cf
        st = await _cf.stat(pool, uid, campaign_id)
        if st is None:
            return _err("Не удалось посчитать молчавших — попробуйте позже", 503)
        out = {"ok": True, **st, "note": _cf.note(st),
               "name": _cf.name_for(row.get("name")),
               "text": row.get("text_template") or "", "targets": []}
        if st["silent"]:
            # Потолок списка — свой, здесь же: молчавших больше MAX_TARGETS
            # экран называет прямо, а не делает вид, что взял всех.
            items = await _cf.targets(pool, uid, campaign_id, limit=_cf.MAX_TARGETS)
            if items is None:
                return _err("Не удалось собрать список молчавших — попробуйте позже", 503)
            out["targets"] = items
            out["targets_capped"] = int(st["silent"] or 0) > len(items)
        return _json_resp(out)

    async def dm_campaign_audience(request: web.Request) -> web.Response:
        """Кого тронет запуск: получатели, отказы, прошлые прогоны, срок."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            from services import dm_audience as _da
            got = await _da.preview(pool, uid, campaign_id)
        except Exception as exc:
            log.exception("dm_campaign_audience uid=%d cid=%d", uid, campaign_id)
            return _owner_reason.response(
                exc, fallback="Не удалось посчитать аудиторию кампании.")
        if got is None:
            # Ноль на этом месте читался бы как «рассылка никого не тронет».
            return _json_resp({"ok": False,
                               "reason": "Аудиторию посчитать не удалось"})
        return _json_resp({"ok": True, **got})

    async def dm_campaign_launch(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            row = await pool.fetchrow(
                "SELECT id, name, status FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
                campaign_id, uid,
            )
        except Exception as exc:
            log.exception("dm_campaign_launch fetch uid=%d", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать кампанию перед запуском.")
        if not row:
            return _err("Не найдено", 404)
        if row["status"] == "running":
            # Статус 'running' мог залипнуть: операция упала с исключением или
            # контейнер перезапустился, а строка кампании осталась в работе.
            # Тогда запуск отвечал 409 навсегда — кампанию было не спасти, только
            # удалить. Считаем её идущей, ТОЛЬКО если под неё есть живая операция.
            _alive = await _safe_count(
                pool,
                """SELECT COUNT(*) FROM operation_queue
                   WHERE owner_id=$1 AND op_type='dm_campaign'
                     AND status IN ('pending','running')
                     AND (params->>'campaign_id') = $2""",
                uid, str(campaign_id),
            )
            if _alive:
                return _err("Кампания уже выполняется", 409)
            log.warning(
                "dm_campaign_launch: кампания %d висела в 'running' без операции — перезапускаем",
                campaign_id,
            )
        # Тот же предохранитель, что в боте: под высоким риском бана или без
        # живых аккаунтов кампанию не запускаем, а говорим почему. Раньше
        # мини-апп его пропускал, и запуск отсюда шёл в обход.
        from services import infra_orchestrator as _infra
        _ready, _why = await _infra.is_ready_for_op(pool, uid, "dm_campaign")
        if not _ready:
            return _err(_why or "Сейчас запускать кампанию небезопасно", 409)
        try:
            label = f"DM-кампания: {row['name']}"
            op_id = await _obus.submit(
                pool, uid, "dm_campaign", {"campaign_id": campaign_id},
                total_items=1, label=label)
            await pool.execute(
                "UPDATE dm_campaigns SET status='running', started_at=now() WHERE id=$1 AND owner_id=$2", campaign_id, uid
            )
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("dm_campaign_launch uid=%d cid=%d", uid, campaign_id)
            return _owner_reason.response(
                exc, fallback="Кампания не запущена.")

    async def dm_campaign_update(request: web.Request) -> web.Response:
        """Отредактировать неидущую кампанию: название, текст и настройки темпа.

        Эндпоинта правки не было вовсе: опечатка в тексте означала удалить
        кампанию и собрать заново — заново выбрать аудиторию, темп, лимит на
        аккаунт, медиа. Аудиторию здесь СОЗНАТЕЛЬНО не меняем: часть получателей
        уже может быть обработана, и смена аудитории на полпути превратила бы
        журнал отправок в кашу — это отдельная кампания.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)

        row = await _safe_fetchrow(
            pool,
            "SELECT status, params FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
            campaign_id, uid,
        )
        if not row:
            return _err("Не найдено", 404)
        if row["status"] == "running":
            return _err("Нельзя править идущую кампанию — сначала поставьте на паузу", 409)

        sets: list[str] = []
        args: list = []

        if body.get("name") is not None:
            name = (body.get("name") or "").strip()
            if not name:
                return _err("Название не может быть пустым", 400)
            args.append(name[:100])
            sets.append(f"name=${len(args)}")

        if body.get("text") is not None:
            text = validate_string(body.get("text"), max_len=4096)
            if not text:
                return _err("Текст не может быть пустым", 400)
            args.append(text)
            sets.append(f"text_template=${len(args)}")

        # Настройки живут в params — читаем текущие и правим точечно, чтобы не
        # затереть то, чего нет в запросе (медиа, список получателей, когорту).
        _p = row["params"] or {}
        if isinstance(_p, str):
            try:
                _p = _json.loads(_p)
            except Exception:
                _p = {}
        if not isinstance(_p, dict):
            _p = {}
        _params_touched = False

        if body.get("pace") is not None:
            pace = (body.get("pace") or "normal").strip()
            if pace not in ("slow", "normal", "fast", "max", "auto"):
                return _err("Неизвестный темп", 400)
            _p["pace"] = pace
            _params_touched = True

        if "per_account_daily" in body:
            raw = body.get("per_account_daily")
            if raw in (None, "", 0):
                _p.pop("per_account_daily", None)
            else:
                try:
                    _p["per_account_daily"] = max(1, min(200, int(raw)))
                except (TypeError, ValueError):
                    return _err("Дневной лимит на аккаунт должен быть числом", 400)
            _params_touched = True

        if "quiet_hours" in body:
            if body.get("quiet_hours") is False:
                _p["quiet_hours"] = False
            else:
                _p.pop("quiet_hours", None)  # умолчание живёт в движке
            _params_touched = True

        if "media_url" in body:
            media_url = (body.get("media_url") or "").strip()
            if media_url:
                if not is_safe_public_url(media_url):
                    return _err("Нужен публичный https URL медиа", 400)
                _p["media_url"] = media_url
            else:
                _p.pop("media_url", None)
            _params_touched = True

        # A/B-варианты текста: дополнительные тексты рядом с основным
        # (services/dm_variants.py). Пустой список убирает их совсем.
        if "variants" in body:
            from services import dm_variants as _dv
            _vs = _dv.clean(body.get("variants"))
            if _vs:
                _p["variants"] = _vs
            else:
                _p.pop("variants", None)
            _params_touched = True

        if "name_fallback" in body:
            _nf = (body.get("name_fallback") or "").strip()
            if _nf:
                _p["name_fallback"] = _nf[:32]
            else:
                _p.pop("name_fallback", None)   # вернуться к умолчанию движка
            _params_touched = True

        if _params_touched:
            args.append(_json.dumps(_p))
            sets.append(f"params=${len(args)}::jsonb")

        if not sets:
            return _err("Нечего изменять", 400)

        args.extend([campaign_id, uid])
        try:
            await pool.execute(
                f"UPDATE dm_campaigns SET {', '.join(sets)} "
                f"WHERE id=${len(args) - 1} AND owner_id=${len(args)}",
                *args,
            )
        except Exception as exc:
            log.exception("dm_campaign_update uid=%d cid=%d", uid, campaign_id)
            return _owner_reason.response(
                exc, fallback="Кампания не сохранена.")
        return _json_resp({"ok": True})

    async def dm_campaign_report(request: web.Request) -> web.Response:
        """Отчёт по кампании: исходы, разбивка по аккаунтам, последние записи.

        dm_campaign_log писался с самого начала, но не читался НИ ОДНИМ экраном:
        пользователь видел только «✅ N ❌ M» и не мог узнать, кому не дошло,
        почему и какой аккаунт даёт сбои. Данные собирались и выбрасывались.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        # IDOR: отчёт только по своей кампании.
        row = await _safe_fetchrow(
            pool,
            "SELECT id, name, status, sent_count, fail_count, total_targets, target_type "
            "FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
            campaign_id, uid,
        )
        if not row:
            return _err("Не найдено", 404)

        by_status = await _safe_fetch(
            pool,
            "SELECT status, COUNT(*) AS n FROM dm_campaign_log "
            "WHERE campaign_id=$1 GROUP BY status ORDER BY n DESC",
            campaign_id,
        )
        # Разбивка по аккаунтам: так виден аккаунт, который сыпет ошибками,
        # пока остальные работают — иначе это тонет в общем счётчике.
        #
        # Сортировка СНАЧАЛА по сбоям, и это не вкусовщина. Раньше стояло
        # `ORDER BY sent DESC LIMIT 50`: аккаунт, у которого не ушло НИЧЕГО
        # (sent=0, failed=200), оказывался в самом конце и на флоте больше
        # пятидесяти не попадал в ответ вовсе. То есть ровно тот аккаунт, ради
        # которого разбивку и открывают, был единственным, которого она не
        # показывала. Комментарий обещал обратное — проверять надо запрос.
        # Потолки — параметрами, а не константой в запросе: на флоте в сотню
        # аккаунтов и кампании на тысячи целей разбивка и лента обрезались
        # молча, и экран показывал часть как целое.
        acc_limit = _list_limit(request, 50, 500)
        recent_limit = _list_limit(request, 100, 1000, key="recent_limit")
        recent_offset = _list_offset(request, key="recent_offset")
        acc_total = await _safe_count(
            pool,
            "SELECT COUNT(DISTINCT account_id) FROM dm_campaign_log WHERE campaign_id=$1",
            campaign_id,
        )
        by_account = await _safe_fetch(
            pool,
            """SELECT l.account_id,
                      COALESCE(a.first_name, a.phone, 'Аккаунт ' || l.account_id) AS label,
                      COUNT(*) FILTER (WHERE l.status='sent')  AS sent,
                      COUNT(*) FILTER (WHERE l.status<>'sent') AS failed
                 FROM dm_campaign_log l
            LEFT JOIN tg_accounts a ON a.id = l.account_id
                WHERE l.campaign_id=$1
             GROUP BY l.account_id, a.first_name, a.phone
             ORDER BY failed DESC, sent DESC, l.account_id
                LIMIT $2""",
            campaign_id, acc_limit,
        )
        # Частые причины недоставки — сразу подсказывают, что чинить.
        top_errors = await _safe_fetch(
            pool,
            "SELECT COALESCE(NULLIF(error_msg,''),'без описания') AS reason, COUNT(*) AS n "
            "FROM dm_campaign_log WHERE campaign_id=$1 AND status<>'sent' "
            "GROUP BY reason ORDER BY n DESC LIMIT 10",
            campaign_id,
        )
        # Имя получателя вместо голого id: «id 783215441» владельцу ничего не
        # говорит, а имя у нас почти всегда есть — цели берутся из CRM или из
        # спарсенной аудитории, и обе таблицы хранят имя и @username. «Клиенты»
        # CRM с 09.11.2026 живут в «Контактах» — имя берётся оттуда.
        recent = await _safe_fetch(
            pool,
            """SELECT l.tg_user_id, l.status, l.error_msg, l.sent_at,
                      COALESCE(c.first_name, p.first_name) AS name,
                      COALESCE(c.username, p.username, l.username) AS username
                 FROM dm_campaign_log l
            LEFT JOIN LATERAL (SELECT first_name, username FROM unified_contacts
                                WHERE owner_id=$2 AND l.tg_user_id<>0 AND telegram_user_id=l.tg_user_id
                                LIMIT 1) c ON TRUE
            LEFT JOIN LATERAL (SELECT first_name, username FROM parsed_audiences
                                WHERE owner_id=$2 AND l.tg_user_id<>0 AND tg_user_id=l.tg_user_id
                                LIMIT 1) p ON TRUE
                WHERE l.campaign_id=$1
             ORDER BY l.sent_at DESC NULLS LAST, l.id DESC
                LIMIT $3 OFFSET $4""",
            campaign_id, uid, recent_limit, recent_offset,
        )
        recent_total = await _safe_count(
            pool, "SELECT COUNT(*) FROM dm_campaign_log WHERE campaign_id=$1",
            campaign_id,
        )
        _label_unknown_recipients(recent)
        for r in recent:
            if r.get("sent_at") is not None:
                r["sent_at"] = r["sent_at"].isoformat()
        # Кампания, начатая до исправления журнала: часть её получателей без id
        # записана одной строкой «0». Экран говорит об этом словами, а не
        # показывает «Пользователь 0».
        legacy_note = None
        if await _safe_count(
                pool,
                "SELECT COUNT(*) FROM dm_campaign_log WHERE campaign_id=$1 "
                "AND tg_user_id=0 AND username IS NULL", campaign_id):
            legacy_note = LEGACY_LOG_NOTE
        # Ответили ли вообще: ради ответов рассылку и запускают, а отчёт знал
        # только судьбу отправки (services/campaign_replies.py). Сбой расчёта
        # отчёт не роняет — ключа просто нет, и экран о нём молчит.
        from services import campaign_replies as _cr
        replies = await _cr.for_campaign(pool, uid, campaign_id)
        # Сравнение вариантов — только когда вариантов больше одного: иначе это
        # одна и та же строка дважды.
        variants = None
        _rows = await _cr.by_variant(pool, uid, campaign_id)
        if _rows and len(_rows) > 1:
            from services import dm_variants as _dv
            _cmp = _dv.compare(_rows)
            _texts_n = len(_dv.texts(row.get("text_template") or "",
                                     row.get("params") or {}))
            # Деньги по вариантам: продают не ответы (services/campaign_money).
            _money = _cm = None
            try:
                from services import campaign_money as _cm
                _money = await _cm.by_variant(pool, uid, campaign_id)
            except Exception:
                log.warning("dm_campaign_report: деньги по вариантам", exc_info=True)
            if _money:
                _by_var = {int(m["variant"]): m for m in _money}
                for _it in _cmp:
                    _m = _by_var.get(int(_it["variant"]))
                    if _m and (_m.get("buyers") or _m.get("revenue")):
                        _it["buyers"] = _m["buyers"]
                        _it["revenue"] = _m["revenue"]
            variants = {"items": _cmp, "winner": _dv.winner(_cmp),
                        "verdict": _dv.verdict(_cmp),
                        **({"money_verdict": _cm.verdict(_money)}
                           if _cm and _money and _cm.verdict(_money) else {}),
                        **({"forced": _dv.forced(row.get("params") or {}, _texts_n)}
                           if _dv.forced(row.get("params") or {}, _texts_n) is not None
                           else {})}
        return _json_resp({
            "legacy_note": legacy_note,
            **({"replies": replies} if replies else {}),
            **({"variants": variants} if variants else {}),
            "campaign": dict(row),
            "by_status": by_status,
            "by_account": by_account,
            # Сколько аккаунтов участвовало всего: разбивка обрезана
            # пятьюдесятью, и экран обязан сказать об этом, а не выдавать
            # страницу за весь флот.
            "accounts_total": acc_total,
            "accounts_shown": len(by_account),
            "accounts_page": _page_meta(0, acc_limit, len(by_account), acc_total),
            "top_errors": top_errors,
            "recent": recent,
            # Лента получателей тоже обрезана, и раньше об этом не говорил
            # никто: сто последних из кампании на три тысячи читались как вся
            # кампания.
            "recent_total": recent_total,
            "recent_page": _page_meta(
                recent_offset, recent_limit, len(recent or []), recent_total),
        })

    async def dm_campaign_report_csv(request: web.Request) -> web.Response:
        """Отчёт кампании файлом: по строке на получателя (замысел 7).

        На экране отчёт листают, а работают с ним в таблице: вычистить
        мёртвые контакты, отдать коллеге, сверить с площадкой. Столбец
        «Ответил» честный: «неизвестно» там, где входящие аккаунта не
        собираются, а не пустая клетка, которую прочтут как «нет».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        own = await _safe_fetchrow(
            pool, "SELECT name FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
            campaign_id, uid)
        if not own:
            return _err("Не найдено", 404)
        from services import campaign_replies as _cr
        # Потолок файла — свой, здесь же; упёрлись — последняя строка говорит об этом.
        rows = await _cr.csv_for_campaign(pool, uid, campaign_id, limit=_cr.CSV_LIMIT + 1)
        if rows is None:
            log.warning("dm_campaign_report_csv uid=%s cid=%s: не собрано",
                        uid, campaign_id)
            return _err("Не удалось собрать файл отчёта.", 500)
        if not rows:
            return _err("Отправок по этой кампании ещё не было: собирать нечего", 404)
        if len(rows) > _cr.CSV_LIMIT:
            rows = rows[:_cr.CSV_LIMIT] + [[f"… файл обрезан: показаны первые {_cr.CSV_LIMIT} строк"]
                                           + [""] * (len(_cr.CSV_HEADER) - 1)]
        return _csv_resp(f"infragram-campaign-{campaign_id}.csv",
                         _cr.CSV_HEADER, rows)

    async def dm_campaign_replies(request: web.Request) -> web.Response:
        """Кто именно ответил на рассылку — с переходом в саму переписку.

        Доля отвечает «сколько», а разговор ведут с людьми: из отчёта надо
        попадать в переписку, иначе ответы остаются числом (замысел 8).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        own = await _safe_fetchrow(
            pool, "SELECT name FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
            campaign_id, uid)
        if not own:
            return _err("Не найдено", 404)
        limit = _list_limit(request, 100, 500)
        offset = _list_offset(request)
        from services import campaign_replies as _cr
        items = await _cr.who_replied(pool, uid, campaign_id,
                                      limit=limit, offset=offset)
        if items is None:
            log.warning("dm_campaign_replies uid=%s cid=%s: не посчитано",
                        uid, campaign_id)
            return _err("Не удалось собрать ответивших: попробуйте ещё раз", 500)
        _label_unknown_recipients(items)
        # Среди ответивших бывают наши же покупатели. Ответ покупателя стоит
        # дороже ответа незнакомца: ему не продают заново, а дожимают счёт или
        # предлагают следующее. Сводки берутся ПАЧКОЙ одним запросом
        # (services/customer_orders), и сбой чтения список не роняет.
        try:
            from services import customer_orders as _co

            _buy = await _co.for_peers(
                pool, uid, [i.get("peer_user_id") for i in items])
            for _it in items:
                _got = _buy.get(int(_it.get("peer_user_id") or 0))
                if _got:
                    _it["orders"] = {"paid_n": _got["paid_n"],
                                     "waiting_n": _got["waiting_n"],
                                     "note": _co.note(_got),
                                     "overdue": _co.overdue(_got)}
        except Exception:
            log.warning("dm_campaign_replies: заказы не прочитаны uid=%s", uid,
                        exc_info=True)
        return _json_resp({"items": items, "shown": len(items),
                           "page": _page_meta(offset, limit, len(items), None)})

    async def dm_campaign_log_list(request: web.Request) -> web.Response:
        """Кому именно не дошло — список получателей с фильтром по исходу/причине.

        Сводка отвечала «заблокировали: 54», но не «кто» — а это ровно тот
        вопрос, ради которого отчёт и открывают: вычистить мёртвые контакты,
        переслать другим каналом, понять, одна ли это аудитория.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        # IDOR: лог только по своей кампании.
        own = await _safe_fetchrow(
            pool,
            "SELECT name FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
            campaign_id, uid,
        )
        if not own:
            return _err("Не найдено", 404)
        status = validate_string(request.query.get("status"), 32, required=False) or None
        reason = validate_string(request.query.get("reason"), 200, required=False) or None
        limit = _list_limit(request, 100, 500)
        # Смещение, а не растущий потолок: экран доклеивал страницы, удваивая
        # limit, и на пятистах — собственном пределе ручки — упирался в стену.
        # Кнопка «Показать ещё» при этом оставалась (total был больше) и
        # обещала записи, которые уже никак не достать, а «Скопировать номера»
        # отдавала пятьсот из тысячи, не сказав об этом.
        offset = _list_offset(request)

        # Фильтры подставляются как параметры, а не склейкой условий: так в
        # обоих запросах (счётчик и список) одинаковое число аргументов и
        # неподставленный $N не разъедется при добавлении третьего фильтра.
        # 'без описания' — та же подпись, которой сводка называет пустую
        # причину, поэтому тап по ней фильтрует именно пустые error_msg.
        # «Не дошло» — это не один статус: доставка ломается blocked,
        # peer_flood, auth и retry. Поэтому отдельный фильтр, а не перечисление
        # статусов на стороне экрана, которое разъедется с движком.
        failed_only = request.query.get("failed") in ("1", "true", "yes")
        _f = ("($%d::text IS NULL OR l.status=$%d) AND "
              "($%d::text IS NULL OR COALESCE(NULLIF(l.error_msg,''),"
              "'без описания')=$%d) AND "
              "($%d::bool IS NOT TRUE OR l.status<>'sent')")

        total = await _safe_count(
            pool,
            "SELECT COUNT(*) FROM dm_campaign_log l WHERE l.campaign_id=$1 AND "
            + _f % (2, 2, 3, 3, 4),
            campaign_id, status, reason, failed_only,
        )
        rows = await _safe_fetch(
            pool,
            f"""SELECT l.tg_user_id, l.status, l.error_msg, l.sent_at,
                       COALESCE(c.first_name, p.first_name) AS name,
                       COALESCE(c.username, p.username, l.username) AS username
                  FROM dm_campaign_log l
             LEFT JOIN LATERAL (SELECT first_name, username FROM unified_contacts
                                 WHERE owner_id=$2 AND l.tg_user_id<>0 AND telegram_user_id=l.tg_user_id
                                 LIMIT 1) c ON TRUE
             LEFT JOIN LATERAL (SELECT first_name, username FROM parsed_audiences
                                 WHERE owner_id=$2 AND l.tg_user_id<>0 AND tg_user_id=l.tg_user_id
                                 LIMIT 1) p ON TRUE
                 WHERE l.campaign_id=$1 AND {_f % (3, 3, 4, 4, 5)}
              ORDER BY l.sent_at DESC, l.id DESC
                 LIMIT {limit} OFFSET {offset}""",
            campaign_id, uid, status, reason, failed_only,
        )
        _label_unknown_recipients(rows)
        for r in rows:
            if r.get("sent_at") is not None:
                r["sent_at"] = r["sent_at"].isoformat()
        return _json_resp({
            "campaign_name": own["name"],
            "items": rows,
            "total": total,
            "shown": len(rows),
            # Конверт страницы — общей формы (_page_meta), а не своей: экраны
            # читают его одним помощником, и вторая форма рядом означает, что
            # у «Загрузить ещё» будет два разных поведения.
            "page": _page_meta(offset, limit, len(rows), total),
        })

    async def dm_campaign_pause(request: web.Request) -> web.Response:
        """Поставить идущую кампанию на паузу.

        Движок проверяет статус кампании перед каждым получателем, поэтому
        смены статуса достаточно — цикл выйдет сам и кампанию можно будет
        возобновить с места остановки. Раньше кнопка «Возобновить» была, а
        поставить на паузу было нечем: остановить рассылку можно было только
        отменой операции в другом экране.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            row = await pool.fetchrow(
                "SELECT status FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
                campaign_id, uid,
            )
            if not row:
                return _err("Не найдено", 404)
            if row["status"] != "running":
                return _err("Пауза возможна только для идущей кампании", 409)
            await pool.execute(
                "UPDATE dm_campaigns SET status='paused' WHERE id=$1 AND owner_id=$2",
                campaign_id, uid,
            )
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("dm_campaign_pause uid=%d cid=%d", uid, campaign_id)
            return _owner_reason.response(
                exc, fallback="Кампанию не удалось поставить на паузу.")

    async def dm_campaign_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            campaign_id = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            from services.dm_campaign_delete import MISSING_REFUSAL, delete_campaign
            refusal = await delete_campaign(pool, uid, campaign_id)
            if refusal:
                return _err(refusal, 404 if refusal == MISSING_REFUSAL else 409)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("dm_campaign_delete uid=%d cid=%d", uid, campaign_id)
            return _owner_reason.response(
                exc, fallback="Кампания не удалена.")

    app.router.add_post("/api/miniapp/dm_campaign/{campaign_id}/keep_winner",
                        dm_campaign_keep_winner)
    app.router.add_get("/api/miniapp/dm_campaign/{campaign_id}/followup",
                       dm_campaign_followup)
    app.router.add_get("/api/miniapp/dm_campaign/{campaign_id}/audience",
                       dm_campaign_audience)
    app.router.add_post("/api/miniapp/dm_campaign/{campaign_id}/launch", dm_campaign_launch)
    app.router.add_post("/api/miniapp/dm_campaign/{campaign_id}/pause", dm_campaign_pause)
    app.router.add_get("/api/miniapp/dm_campaign/{campaign_id}/report", dm_campaign_report)
    app.router.add_get("/api/miniapp/dm_campaign/{campaign_id}/report.csv",
                       dm_campaign_report_csv)
    app.router.add_get("/api/miniapp/dm_campaign/{campaign_id}/replies", dm_campaign_replies)
    app.router.add_get("/api/miniapp/dm_campaign/{campaign_id}/log", dm_campaign_log_list)
    app.router.add_patch("/api/miniapp/dm_campaign/{campaign_id}", dm_campaign_update)
    app.router.add_delete("/api/miniapp/dm_campaign/{campaign_id}", dm_campaign_delete)

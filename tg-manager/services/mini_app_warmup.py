"""Прогрев — маршруты мини-аппа: аккаунты и чаты.

Вынесено из `services/mini_app_api.py`: восемь маршрутов
`/api/miniapp/warmup*` и восемь функций — обзор, создание плана, массовый
старт, журнал, пауза, возобновление, отмена, удаление. Плюс четыре маршрута
`/api/miniapp/chatwarmup/*` — разогрев ЧАТОВ: список сессий, создание,
смена состояния, список пригодных аккаунтов.

Разогрев чатов живёт здесь, а не отдельным модулем, потому что для владельца
это та же работа «сделать аккаунт похожим на живой»: прогрев аккаунта и
беседа в чате — две её половины, и расходиться им нельзя. Обе берут живые
аккаунты через одну дверь `_alive_accounts` (правду о живости знает
`mini_app_api.alive_accounts`: пульс, карантин, сессия), и обе ограничены
сверху — прогрев планом, беседа `_CW_FLEET_CAP`.

Прогрев — это долгая мягкая активность, которая делает аккаунт похожим на
живой ПЕРЕД массовыми действиями; сам он живёт в `services/warmup_*` и
исполняется через `services/operation_bus.py`. Здесь только разбор запроса,
скоуп владельца и русские ошибки. Поведение при переносе не менялось: тела
обработчиков и строки регистрации маршрутов перенесены дословно.
"""
from __future__ import annotations

from aiohttp import web

# Сколько аккаунтов можно передать одним запросом на заведение планов.
_WARMUP_MANY_MAX = 5000


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты прогрева на приложении мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _obus, _owner_ru, _page_meta, _safe_count, _safe_fetch, _safe_fetchrow,
        _warmup_bulk_core, alive_accounts, bad_body_response, log,
    )
    from services.mini_app_find import like_or_all
    from services import account_status as _acc_status
    from services.security import (
        validate_integer, validate_string,
    )

    # Сколько аккаунтов максимум греют один чат: выше этого числа разогрев
    # перестаёт быть похожим на живую беседу.
    _CW_FLEET_CAP = 30

    async def _alive_accounts(uid: int, wanted: list[int] | None = None) -> list[int]:
        """Живые аккаунты владельца — тонкая обёртка над общей функцией.

        Правду о «живости» знает mini_app_api.alive_accounts: пульс здоровья,
        карантин, наличие сессии. Здесь только удобная подпись, как было в
        монолите, откуда разогрев чатов переехал.
        """
        return await alive_accounts(pool, uid, wanted)

    async def warmup_overview(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            # Колонки причин добавляются inline-миграцией на старте. Если она
            # почему-то не прошла, экран прогрева не должен исчезать целиком:
            # откатываемся на старый набор полей — статус будет беднее, но
            # список планов человек увидит. История с cf_relay_url показала,
            # чем заканчивается жёсткая зависимость от свежей колонки.
            _PLAN_COLS = """wp.id, wp.account_id, wp.plan_type, wp.current_day,
                          wp.target_days, wp.daily_actions, wp.status,
                          wp.started_at, wp.last_action_at,
                          ta.phone, ta.first_name, ta.username"""
            _PLAN_SQL = """SELECT {cols}
                   FROM account_warmup_plans wp
                   JOIN tg_accounts ta ON ta.id = wp.account_id
                   WHERE wp.owner_id=$1
                   ORDER BY wp.started_at DESC, wp.id DESC
                   LIMIT $2 OFFSET $3"""
            # Страницами: флот из двух сотен аккаунтов давал ровно 50 планов
            # и ни слова о том, что остальные есть. Общее число тут уже
            # считалось (`total`) — экран показывал его рядом с усечённым
            # списком, то есть сам себе противоречил.
            limit = _list_limit(request, 50, 200)
            offset = _list_offset(request)
            try:
                plans = await pool.fetch(
                    _PLAN_SQL.format(cols=_PLAN_COLS + """,
                          wp.pause_reason, wp.pause_detail,
                          wp.last_skip_reason, wp.last_skip_at"""),
                    uid, limit, offset,
                )
            except Exception:
                log.warning("warmup_overview uid=%d: нет колонок причин, "
                            "показываем план без диагностики", uid)
                plans = await pool.fetch(
                    _PLAN_SQL.format(cols=_PLAN_COLS), uid, limit, offset)
            total = await pool.fetchval(
                "SELECT COUNT(*) FROM account_warmup_plans WHERE owner_id=$1", uid
            )
            active = await pool.fetchval(
                "SELECT COUNT(*) FROM account_warmup_plans WHERE owner_id=$1 AND status='active'", uid
            )
            # Честное состояние каждого плана. Без этого «🟢 Активен · День 3/21»
            # показывался и на плане, который стоит третью неделю, потому что
            # аккаунт забанен, — и человек не имел ни одного способа это увидеть.
            from services import warmup_status as _ws

            out = []
            attention = 0
            for p in plans:
                d = dict(p)
                st = _ws.classify(d)
                for _k in ("started_at", "last_action_at", "last_skip_at"):
                    d[_k] = d[_k].isoformat() if d.get(_k) else None
                d["health"] = st
                if st["attention"]:
                    attention += 1
                out.append(d)
            return _json_resp({
                "total": total, "active": active,
                "attention": attention,
                "plans": out,
                "page": _page_meta(offset, limit, len(out), total),
            })
        except Exception as exc:
            log.exception("warmup_overview uid=%d", uid)
            return _owner_reason.response(exc)

    async def warmup_plan_log(request: web.Request) -> web.Response:
        """Журнал действий прогрева по плану.

        `account_warmup_log` пишется с самого первого дня существования
        прогрева и НИ РАЗУ не показывался пользователю. Из-за этого на вопрос
        «он вообще греется?» ответить было нечем: экран знал только номер дня,
        который движок мог не двигать неделями. Здесь — что именно делал
        аккаунт, что получилось и на чём споткнулось.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор плана", 400)
        _BASE = """wp.id, wp.account_id, wp.status, wp.current_day,
                      wp.target_days, wp.last_action_at, wp.started_at"""
        _SQL = ("SELECT {cols} FROM account_warmup_plans wp "
                "WHERE wp.id=$1 AND wp.owner_id=$2")
        plan = await _safe_fetchrow(
            pool,
            _SQL.format(cols=_BASE + """, wp.pause_reason, wp.pause_detail,
                      wp.last_skip_reason, wp.last_skip_at"""),
            plan_id, uid)
        if not plan:
            # Либо плана правда нет, либо колонки диагностики ещё не накатились
            # (см. warmup_overview). Второй случай не должен выглядеть как
            # «план не найден» — журнал ценен и без причин.
            plan = await _safe_fetchrow(pool, _SQL.format(cols=_BASE), plan_id, uid)
        if not plan:
            return _err("План не найден", 404)
        lim = _list_limit(request, 60, 200)
        off = _list_offset(request)
        rows = await _safe_fetch(
            pool,
            """SELECT action_type, target, success, error, performed_at
                 FROM account_warmup_log
                WHERE account_id=$1
                ORDER BY performed_at DESC, id DESC
                LIMIT $2 OFFSET $3""",
            plan["account_id"], lim, off)
        log_total = await _safe_count(
            pool, "SELECT COUNT(*) FROM account_warmup_log WHERE account_id=$1",
            plan["account_id"])
        # Сводка за неделю — по ней сразу видно, идёт работа или только ошибки.
        agg = await _safe_fetchrow(
            pool,
            """SELECT COUNT(*) FILTER (WHERE success) AS ok,
                      COUNT(*) FILTER (WHERE NOT success) AS fail
                 FROM account_warmup_log
                WHERE account_id=$1 AND performed_at > NOW() - INTERVAL '7 days'""",
            plan["account_id"])
        from services import warmup_status as _ws
        from services import account_warmer as _aw

        pd = dict(plan)
        # Круг каналов аккаунта: сколько в обороте и сколько он нашёл сам.
        # Без этого расширение круга — невидимая механика: владелец не сможет
        # ни подтвердить, что она работает, ни заметить, что она встала.
        _found = await _safe_fetch(
            pool,
            """SELECT channel_ref FROM account_warmup_interests
                WHERE account_id=$1
                ORDER BY COALESCE(last_seen_at, found_at) DESC
                LIMIT 12""",
            pd["account_id"])
        _found_refs = [r["channel_ref"] for r in (_found or [])]
        return _json_resp({
            "ok": True,
            "plan": {
                "id": pd["id"], "status": pd["status"],
                "current_day": pd["current_day"], "target_days": pd["target_days"],
                "health": _ws.classify(pd),
                "last_action_at": pd["last_action_at"].isoformat() if pd["last_action_at"] else None,
                "skip_label": _ws.skip_label(pd.get("last_skip_reason")),
            },
            "circle": {
                "size": _aw.channel_pool_size(pd["current_day"]),
                "found": len(_found_refs),
                "examples": _found_refs[:6],
            },
            "week": {"ok": int(agg["ok"] or 0) if agg else 0,
                     "fail": int(agg["fail"] or 0) if agg else 0},
            "actions": [
                {"action": r["action_type"], "target": r["target"],
                 "success": bool(r["success"]),
                 "error": _owner_ru(r["error"] or "", quiet=True),
                 "at": r["performed_at"].isoformat() if r["performed_at"] else None}
                for r in rows
            ],
            **_page_meta(off, lim, len(rows or []), log_total),
        })

    async def warmup_create_plan(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        plan_type = body.get("plan_type", "standard")
        if plan_type not in ("gentle", "standard", "aggressive"):
            return _err("Режим прогрева: мягкий, обычный или интенсивный", 400)
        # Один аккаунт (account_id) или несколько сразу (account_ids): раньше
        # план заводился строго по одному, и десять аккаунтов — это десять
        # раз открыть форму и выставить одно и то же.
        raw_ids = body.get("account_ids")
        if raw_ids is None:
            if not body.get("account_id"):
                return _err("Выберите аккаунт", 400)
            raw_ids = [body.get("account_id")]
        if not isinstance(raw_ids, list) or not raw_ids:
            return _err("Выберите аккаунт", 400)
        # Заведение плана — запись в базе, не действие в Telegram: выбранные
        # аккаунты берутся все (раньше — не больше 200, остальное руками).
        # Потолок — только от мусорного запроса.
        if len(raw_ids) > _WARMUP_MANY_MAX:
            return _err(f"За раз — не больше {_WARMUP_MANY_MAX} аккаунтов", 400)
        account_ids: list[int] = []
        for x in raw_ids:
            # Нечисловой id уезжал параметром в запрос и давал DataError → 500.
            v = validate_integer(x, min_val=1)
            if not v:
                return _err("Неверный идентификатор аккаунта", 400)
            if v not in account_ids:
                account_ids.append(int(v))
        if len(account_ids) > 1:
            return await _warmup_create_many(uid, account_ids, plan_type, body)
        account_id = account_ids[0]

        # ── Расширенные настройки поведения прогрева (движок читает их из
        # account_niche_profiles) — раньше не выводились в UI, аккаунт всегда
        # грелся как mixed/general. Теперь пользователь задаёт характер. ──
        from services.account_warmer import (
            WARMUP_PROFILES, WARMUP_NICHES, normalize_warmup_channels,
        )
        profile_type = (body.get("profile_type") or "mixed").strip().lower()
        if profile_type not in WARMUP_PROFILES:
            return _err(f"profile_type должен быть одним из: {', '.join(WARMUP_PROFILES)}", 400)
        niche = (body.get("niche") or "general").strip().lower()
        if niche not in WARMUP_NICHES:
            return _err(f"niche должен быть одним из: {', '.join(WARMUP_NICHES)}", 400)
        custom_channels = normalize_warmup_channels(body.get("custom_channels"))

        daily_actions = target_days = None
        # Опциональные переопределения (продвинутый режим); клампит общая
        # функция создания плана.
        if body.get("daily_actions") is not None:
            try:
                daily_actions = int(body["daily_actions"])
            except (TypeError, ValueError):
                return _err("Действий в день: число от 3 до 20", 400)
        if body.get("target_days") is not None:
            try:
                target_days = int(body["target_days"])
            except (TypeError, ValueError):
                return _err("Длительность прогрева: число дней от 5 до 45", 400)

        # Владелец, сессия, пригодность аккаунта (can_resume: не выключен, не
        # забанен, не в спам-блоке), тариф, профиль поведения и сам план —
        # всё в одной функции, общей для всех шести путей создания плана.
        # Пригодность раньше проверялась здесь, а карточка аккаунта и бот
        # заводили план на забаненном аккаунте; ответ 409 на такой аккаунт
        # теперь даёт `WarmupNotAllowed.status`.
        from services import account_warmer as _aw

        try:
            plan_id = await _aw.create_warmup_plan(
                pool, uid, account_id, plan_type,
                profile_type=profile_type, niche=niche,
                custom_channels=custom_channels,
                daily_actions=daily_actions, target_days=target_days)
            plan = await pool.fetchrow(
                "SELECT daily_actions, target_days FROM account_warmup_plans "
                "WHERE id=$1 AND owner_id=$2", plan_id, uid)
            # Операция — след в истории и в «Операциях». План уже записан,
            # поэтому исполнитель операции его не пересоздаёт.
            label = f"Прогрев аккаунта ({plan_type}, {profile_type})"
            op_id = await _obus.submit(
                pool, uid, "account_warmup", {
                    "account_id": account_id, "plan_type": plan_type,
                    "profile_type": profile_type, "niche": niche,
                }, total_items=1, label=label)
            return _json_resp({
                "ok": True, "op_id": op_id, "plan_id": plan_id, "label": label,
                # Та же форма, что у пакетного ответа (_warmup_create_many):
                # экран читает итог одинаково для одного и для многих.
                "started": 1, "account_ids": [account_id], "refused": [],
                "profile_type": profile_type, "niche": niche,
                "custom_channels": len(custom_channels),
                "daily_actions": plan["daily_actions"] if plan else daily_actions,
                "target_days": plan["target_days"] if plan else target_days,
            })
        except _aw.WarmupNotAllowed as exc:
            return _err(str(exc), exc.status)
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("warmup_create_plan uid=%d acc=%s", uid, account_id)
            return _owner_reason.response(exc)

    def _warmup_settings(body: dict):
        """Настройки плана из тела запроса: (profile, niche, channels, daily, days)
        или строка-ошибка для человека."""
        from services.account_warmer import (
            WARMUP_PROFILES, WARMUP_NICHES, normalize_warmup_channels,
        )
        profile_type = (body.get("profile_type") or "mixed").strip().lower()
        if profile_type not in WARMUP_PROFILES:
            return "Неизвестный характер поведения"
        niche = (body.get("niche") or "general").strip().lower()
        if niche not in WARMUP_NICHES:
            return "Неизвестная ниша"
        channels = normalize_warmup_channels(body.get("custom_channels"))
        try:
            daily = None if body.get("daily_actions") in (None, "") else int(body["daily_actions"])
            days = None if body.get("target_days") in (None, "") else int(body["target_days"])
        except (TypeError, ValueError):
            return "Действий в день: 3–20, дней: 5–45"
        return profile_type, niche, channels, daily, days

    async def _warmup_create_many(uid: int, account_ids: list[int], plan_type: str,
                                  body: dict) -> web.Response:
        """Планы на несколько выбранных аккаунтов — через ту же
        create_warmup_plan, что и одиночный: все проверки пригодности и тарифа
        одни. Неподходящий аккаунт не валит пакет, а попадает в отчёт с причиной."""
        from services import account_warmer as _aw

        st = _warmup_settings(body)
        if isinstance(st, str):
            return _err(st, 400)
        profile_type, niche, channels, daily, days = st
        started: list[int] = []
        refused: list[dict] = []
        for aid in account_ids:
            try:
                await _aw.create_warmup_plan(
                    pool, uid, aid, plan_type, profile_type=profile_type, niche=niche,
                    custom_channels=channels, daily_actions=daily, target_days=days)
                started.append(aid)
            except _aw.WarmupNotAllowed as exc:
                refused.append({"account_id": aid, "reason": str(exc)})
            except PermissionError as exc:
                # Тариф или Ban Weather — дальше по пакету будет то же самое.
                if not started:
                    return _err(str(exc) or "Требуется подписка", 403)
                refused.append({"account_id": aid, "reason": str(exc)})
                break
            except Exception:
                log.exception("warmup_create_many uid=%d acc=%d", uid, aid)
                refused.append({"account_id": aid, "reason": "внутренняя ошибка"})
        # След в «Операциях» — как у одиночного запуска, по операции на
        # аккаунт: исполнитель account_warmup работает с одним аккаунтом.
        # Планы уже записаны и пойдут фоновым циклом; сбой следа — не отказ.
        op_ids: list[int] = []
        for aid in started:
            try:
                op_ids.append(int(await _obus.submit(
                    pool, uid, "account_warmup", {
                        "account_id": aid, "plan_type": plan_type,
                        "profile_type": profile_type, "niche": niche,
                    }, total_items=1,
                    label=f"Прогрев аккаунта ({plan_type}, {profile_type})")))
            except Exception:
                log.warning("warmup_create_many: op trace failed uid=%d acc=%d", uid, aid)
        op_id = op_ids[0] if op_ids else None
        return _json_resp({"ok": bool(started), "started": len(started),
                           "account_ids": started, "refused": refused, "op_id": op_id})

    async def warmup_update_plan(request: web.Request) -> web.Response:
        """Правка идущего плана: темп, длительность, характер, ниша, свои каналы.
        Пауза и текущий день сохраняются."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        from services import account_warmer as _aw

        def _opt_int(k):
            v = body.get(k)
            return None if v in (None, "") else int(v)

        try:
            daily, days = _opt_int("daily_actions"), _opt_int("target_days")
        except (TypeError, ValueError):
            return _err("Действий в день: 3–20, дней: 5–45", 400)
        profile_type = (body.get("profile_type") or "").strip().lower() or None
        niche = (body.get("niche") or "").strip().lower() or None
        channels = None
        if "custom_channels" in body and body.get("custom_channels") is not None:
            channels = _aw.normalize_warmup_channels(body.get("custom_channels"))
        try:
            row = await _aw.update_warmup_plan(
                pool, uid, plan_id, daily_actions=daily, target_days=days,
                profile_type=profile_type, niche=niche, custom_channels=channels)
        except _aw.WarmupNotAllowed as exc:
            return _err(str(exc), exc.status)
        except Exception as exc:
            log.exception("warmup_update_plan uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "daily_actions": row["daily_actions"],
                           "target_days": row["target_days"], "status": row["status"],
                           "current_day": row["current_day"]})

    async def warmup_bulk_start(request: web.Request) -> web.Response:
        """Массовый прогрев: создать планы для ВСЕХ подходящих аккаунтов сразу
        (активные, с сессией, ещё без активного плана). Раньше прогрев запускался
        строго по одному аккаунту — масс-действие отсутствовало. Фоновый
        run_warmup_loop подхватит новые active-планы, отдельные op не нужны."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        try:
            result = await _warmup_bulk_core(
                pool, uid,
                plan_type=body.get("plan_type") or "standard",
                profile_type=body.get("profile_type") or "mixed",
                niche=body.get("niche") or "general",
            )
            return _json_resp(result)
        except PermissionError as exc:
            # Нет подписки или предохранитель Ban Weather.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("warmup_bulk_start uid=%d", uid)
            return _owner_reason.response(exc)

    async def warmup_delete_plan(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор плана", 400)
        try:
            await pool.execute(
                "DELETE FROM account_warmup_plans WHERE id=$1 AND owner_id=$2", plan_id, uid
            )
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("warmup_delete_plan uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)

    async def warmup_pause_plan(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор плана", 400)
        try:
            # pause_reason='user' + метка «уже сообщили»: о своей же паузе
            # уведомлять человека незачем, а причина отличает её от паузы,
            # которую движок ставит при бане или спам-блоке.
            row = await pool.fetchrow(
                """UPDATE account_warmup_plans
                      SET status='paused', pause_reason='user', pause_detail=NULL,
                          paused_at=NOW(), pause_notified_at=NOW()
                   WHERE id=$1 AND owner_id=$2 AND status='active'
                   RETURNING id""",
                plan_id, uid)
            if not row:
                return _err("Активный план не найден", 404)
            return _json_resp({"ok": True, "status": "paused"})
        except Exception as exc:
            log.exception("warmup_pause_plan uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)

    async def warmup_resume_plan(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор плана", 400)
        try:
            # Возобновление — не нейтральное действие: на забаненном или
            # флагнутом аккаунте оно снова гонит действия и добивает его.
            # Раньше пауза движка выглядела как обычная, и кнопка «▶» делала
            # ровно это. Проверяем ДО записи.
            pre = await pool.fetchrow(
                """SELECT wp.pause_reason, a.acc_status, a.is_active
                     FROM account_warmup_plans wp
                     JOIN tg_accounts a ON a.id = wp.account_id
                    WHERE wp.id=$1 AND wp.owner_id=$2 AND wp.status='paused'""",
                plan_id, uid)
            if not pre:
                return _err("Приостановленный план не найден", 404)
            from services import warmup_status as _ws

            ok, why = _ws.can_resume(
                pre["pause_reason"], pre["acc_status"], pre["is_active"])
            if not ok:
                return _err(why, 409)
            row = await pool.fetchrow(
                """UPDATE account_warmup_plans
                      SET status='active', pause_reason=NULL, pause_detail=NULL,
                          paused_at=NULL, pause_notified_at=NULL,
                          last_skip_reason=NULL, last_skip_at=NULL
                   WHERE id=$1 AND owner_id=$2 AND status='paused'
                   RETURNING id, account_id""",
                plan_id, uid)
            if not row:
                return _err("Приостановленный план не найден", 404)
            try:
                await pool.execute(
                    """UPDATE tg_accounts SET acc_status='warming'
                       WHERE id=$1 AND is_active=TRUE
                         AND COALESCE(acc_status,'active')='active'""",
                    row["account_id"])
            except Exception:
                log.warning("warmup_resume_plan: acc_status update failed plan=%d", plan_id)
            return _json_resp({"ok": True, "status": "active"})
        except Exception as exc:
            log.exception("warmup_resume_plan uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)

    async def warmup_cancel_plan(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор плана", 400)
        try:
            row = await pool.fetchrow(
                """UPDATE account_warmup_plans
                   SET status='cancelled', completed_at=NOW()
                   WHERE id=$1 AND owner_id=$2
                     AND status IN ('active','paused')
                   RETURNING id, account_id""",
                plan_id, uid)
            if not row:
                return _err("Активный план не найден", 404)
            try:
                await pool.execute(
                    """UPDATE tg_accounts SET acc_status='active'
                       WHERE id=$1 AND COALESCE(acc_status,'active')='warming'""",
                    row["account_id"])
            except Exception:
                log.warning("warmup_cancel_plan: acc_status reset failed plan=%d", plan_id)
            return _json_resp({"ok": True, "status": "cancelled"})
        except Exception as exc:
            log.exception("warmup_cancel_plan uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)

    async def chatwarmup_sessions(request: web.Request) -> web.Response:
        """Список сессий разогрева чатов владельца."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services import chat_warmup
            return _json_resp({"ok": True, "sessions": await chat_warmup.list_sessions(pool, uid)})
        except Exception as exc:
            log.exception("chatwarmup_sessions uid=%s", uid)
            return _owner_reason.response(exc)

    async def chatwarmup_create(request: web.Request) -> web.Response:
        """Создать сессию разогрева: {chat_ref, account_ids[], mode, topics, intensity}.
        Флот вступит в чат и начнёт осмысленный диалог (фоновый цикл chat_warmup)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        chat_ref = validate_string(body.get("chat_ref"), max_len=256)
        if not chat_ref:
            return _err("Укажите чат (@username, ссылка или ID)", 400)
        ids = [int(x) for x in (body.get("account_ids") or []) if str(x).isdigit()]
        acc_ids = await _alive_accounts(uid, ids or None)
        if not acc_ids:
            return _err("Выберите хотя бы один живой аккаунт для разогрева", 400)
        from services import chat_warmup
        # ПОТОЛОК РЕЗАЛ СПИСОК ПО id, то есть по дате заливки аккаунта. У
        # владельца флот больше потолка и почти всегда частично занят другими
        # делами: в сессию попадали тридцать самых старых аккаунтов, среди них
        # держащие операции и вовсе негодные (`_alive_accounts` спрашивает
        # только про выключатель и строку сессии — ни про статус, ни про
        # паузу). Снаружи это и есть «разогрев берёт максимум 30, и в них могут
        # быть занятые»: место в сессии конечно, а тратилось оно на тех, кто
        # говорить не мог.
        #
        # Теперь участников выбирает `chat_warmup.pick_fleet`: негодные не
        # занимают места вовсе, остальные — по длительности занятости (аренда
        # под операцию проходит за минуты, карантин — за сутки), при равной — по
        # доверию к аккаунту. И состав больше не молчаливый: кто не вошёл и
        # почему, возвращается владельцу.
        requested_accs = len(acc_ids)
        acc_ids, omitted_detail = await chat_warmup.pick_fleet(
            pool, acc_ids, _CW_FLEET_CAP, owner_id=uid)
        if not acc_ids:
            _why = "; ".join(f"{d['reason']} — {d['count']}"
                             for d in omitted_detail) or "нет годных аккаунтов"
            return _err(
                "Ни один из выбранных аккаунтов не годится для разогрева "
                f"({_why}). Выберите другие или почините эти", 400)
        mode = chat_warmup.valid_mode(body.get("mode"))
        topics = validate_string(body.get("topics"), max_len=500) or ""
        intensity = (body.get("intensity") or "normal")
        if intensity not in ("calm", "normal", "active"):
            intensity = "normal"
        try:
            settings = chat_warmup.clean_settings(body)
        except ValueError as exc:
            return _err(str(exc), 400)
        try:
            s = await chat_warmup.create_session(pool, uid, chat_ref, acc_ids,
                                                 mode=mode, topics=topics, intensity=intensity,
                                                 settings=settings)
            return _json_resp({"ok": True, "session": s, "accounts": len(acc_ids),
                               "requested": requested_accs,
                               "omitted": requested_accs - len(acc_ids),
                               "omitted_detail": omitted_detail})
        except Exception as exc:
            log.exception("chatwarmup_create uid=%s", uid)
            return _owner_reason.response(exc)

    async def chatwarmup_status(request: web.Request) -> web.Response:
        """Сменить статус сессии: {status: active|paused|stopped}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            sid = int(request.match_info["sid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        status = body.get("status")
        from services import chat_warmup
        ok = await chat_warmup.set_status(pool, uid, sid, status)
        return _json_resp({"ok": ok}) if ok else _err("Сессия не найдена или неверный статус", 404)

    async def chatwarmup_settings(request: web.Request) -> web.Response:
        """Поправить запущенную сессию: режим, темы, интенсивность, флот и
        настройки (язык, часы работы, лимиты, длина, реакции, автостоп).

        Раньше запущенную сессию можно было только поставить на паузу или
        остановить: поправить тему или убрать аккаунт значило завести новую и
        потерять журнал ходов. Меняется только пришедшее.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            sid = int(request.match_info["sid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос", 400)
        from services import chat_warmup
        try:
            settings = chat_warmup.clean_settings(body)
        except ValueError as exc:
            return _err(str(exc), 400)
        if "mode" in body:
            settings["mode"] = chat_warmup.valid_mode(body.get("mode"))
        if "topics" in body:
            settings["topics"] = validate_string(body.get("topics"), max_len=500) or ""
        if "intensity" in body:
            if body.get("intensity") not in ("calm", "normal", "active"):
                return _err("Интенсивность: спокойно, обычно или активно", 400)
            settings["intensity"] = body["intensity"]
        try:
            if "account_ids" in body:
                ids = [int(x) for x in (body.get("account_ids") or []) if str(x).isdigit()]
                acc_ids = await _alive_accounts(uid, ids or None)
                acc_ids, _omitted = await chat_warmup.pick_fleet(
                    pool, acc_ids, _CW_FLEET_CAP, owner_id=uid)
                if not acc_ids:
                    return _err("Ни один из выбранных аккаунтов не годится для разогрева", 400)
                settings["account_ids"] = [int(a) for a in acc_ids]
            sess = await chat_warmup.update_settings(pool, uid, sid, settings)
        except Exception as exc:
            log.exception("chatwarmup_settings uid=%s sid=%s", uid, sid)
            return _owner_reason.response(exc)
        if not sess:
            return _err("Сессия не найдена", 404)
        return _json_resp({"ok": True, "accounts": len(sess.get("account_ids") or [])})

    async def chatwarmup_detail(request: web.Request) -> web.Response:
        """Ход одной сессии разогрева: сводка, вклад каждого аккаунта и журнал.

        До этого у разогрева снаружи был ровно один показатель — «отправлено N».
        Строку в списке нельзя было даже открыть, поэтому вопрос «почему флот
        молчит» не имел ответа в принципе: причин у молчаливого хода десяток
        (аккаунт на кулдауне, в карантине, занят операцией, флот не вошёл в чат,
        ночное окно, генератор ответов недоступен, пауза Telegram), и ни одна
        никуда не попадала. Теперь каждый ход пишется в chat_warmup_log, а этот
        экран его показывает.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            sid = int(request.match_info["sid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        from services import chat_warmup

        sess = await chat_warmup.get_session(pool, uid, sid)
        if not sess:
            return _err("Сессия не найдена", 404)

        # Вклад каждого аккаунта: сколько написал и сколько ходов не состоялось.
        # Подпись берём из флота — владелец узнаёт аккаунт по имени, не по id.
        by_acc = await _safe_fetch(pool,
            """SELECT l.account_id,
                      COALESCE(a.username, a.first_name, a.phone, '#' || l.account_id::text) AS label,
                      COUNT(*) FILTER (WHERE l.status='ok') AS sent,
                      SUM(CASE WHEN l.status<>'ok' THEN l.repeats ELSE 0 END) AS missed,
                      MAX(l.created_at) AS last_at
                 FROM chat_warmup_log l
                 LEFT JOIN tg_accounts a ON a.id = l.account_id
                WHERE l.session_id=$1 AND l.owner_id=$2 AND l.account_id IS NOT NULL
                GROUP BY l.account_id, a.username, a.first_name, a.phone
                ORDER BY sent DESC, missed DESC""", sid, uid) or []

        _lim = _list_limit(request, 60, 200)
        _off = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT l.id, l.account_id, l.kind, l.status, l.reason, l.text,
                      l.reply_to, l.repeats, l.created_at,
                      COALESCE(a.username, a.first_name, a.phone, '#' || l.account_id::text) AS label
                 FROM chat_warmup_log l
                 LEFT JOIN tg_accounts a ON a.id = l.account_id
                WHERE l.session_id=$1 AND l.owner_id=$2
                ORDER BY l.created_at DESC, l.id DESC LIMIT $3 OFFSET $4""",
            sid, uid, _lim, _off) or []
        _log_total = await _safe_count(pool,
            "SELECT COUNT(*) FROM chat_warmup_log WHERE session_id=$1 AND owner_id=$2",
            sid, uid)

        def _iso(v):
            try:
                return v.isoformat()
            except Exception:
                return None

        # Подсказка на случай пустого журнала: сразу после обновления записей
        # ещё нет, а вопрос «почему флот молчит» уже есть. Самая частая причина
        # отвечается без единого хода — писать нечем, ключа ИИ нет.
        hint = ""
        if not any(r["status"] == "ok" for r in rows):
            try:
                from services import ai_claude
                from services.ai_providers import configured_providers

                if not (ai_claude.enabled() or configured_providers()):
                    from services.ai_providers import ai_missing_hint
                    from services.mini_app_api import _is_admin
                    hint = ai_missing_hint("флот вступает в чат, но писать ему нечем",
                                           admin=_is_admin(uid))
            except Exception:
                log.debug("chatwarmup_detail: статус ИИ недоступен", exc_info=True)

        # Живая проверка тех же гейтов, что отказывают ходу: ответ нужен в ту
        # секунду, когда владелец открыл экран, а не после следующего хода.
        diag = await chat_warmup.diagnose(pool, uid, sess)

        return _json_resp({
            "ok": True,
            "hint": hint,
            "diagnose": diag,
            "session": {
                **{k: v for k, v in dict(sess).items()
                   if k in ("id", "chat_ref", "mode", "topics", "intensity",
                            "status", "messages_sent", "lang", "active_from",
                            "active_to", "daily_limit", "per_account_daily",
                            "reply_len", "react_pct", "max_messages")},
                "accounts": len(sess.get("account_ids") or []),
                "account_ids": [int(a) for a in (sess.get("account_ids") or [])],
                "last_run_at": _iso(sess.get("last_run_at")),
                "created_at": _iso(sess.get("created_at")),
                "ends_at": _iso(sess.get("ends_at")),
            },
            "by_account": [
                {"account_id": r["account_id"], "label": r["label"],
                 "sent": int(r["sent"] or 0), "missed": int(r["missed"] or 0),
                 "last_at": _iso(r["last_at"])}
                for r in by_acc
            ],
            "log": [
                {"id": r["id"], "account_id": r["account_id"], "label": r["label"],
                 "kind": r["kind"], "status": r["status"], "reason": r["reason"],
                 "text": r["text"], "reply_to": r["reply_to"],
                 "repeats": int(r["repeats"] or 1), "at": _iso(r["created_at"])}
                for r in rows
            ],
            **_page_meta(_off, _lim, len(rows), _log_total),
        })

    async def chatwarmup_accounts(request: web.Request) -> web.Response:
        """Живой флот владельца для выбора под разогрев чата.

        Подпись и ЗАНЯТОСТЬ каждого. Список был просто перечнем галочек, и
        владелец с флотом больше потолка отмечал тридцать аккаунтов, не зная,
        что половина из них держит операции: сессия создавалась, а разогрев
        молчал. Состав теперь выбирается по готовности (см. chatwarmup_create),
        но и видеть её человек должен ДО того, как нажал «запустить».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # Потолок был жёстким (200) и молчал: у владельца с флотом больше
        # двухсот сто аккаунтов в выборе не существовало вовсе, а подпись под
        # списком писала «свободны N из 200» — долю от куска, выданную за долю
        # от флота. Порядок (доверие, затем давность) сохранён, так что первая
        # страница — те же аккаунты, что и раньше.
        limit = _list_limit(request, 200, 500)
        offset = _list_offset(request)
        # Запрос — ОДНИМ литералом (условие живости подставляется f-строкой из
        # services.account_status, пользовательского в нём нет): сторож
        # листания выводит форму запроса из текста, а собранную плюсами строку
        # он не читает — и молча не проверяет её вовсе.
        # Добивка по id обязательна: порядок внутри равного доверия и равной
        # даты Postgres не обещает, то есть страницы повторяли бы и теряли
        # аккаунты.
        # Поиск по флоту. Страницы по двести — это всё ещё двести чипов, в
        # которых нужный аккаунт ищут глазами; у владельца с флотом в сотни
        # «вот тот, с которого я вступал» не находился никак. Ищем по тому,
        # что человек и видит в чипе: имя, @ник, телефон. Пустой запрос —
        # прежнее поведение.
        q = validate_string(request.query.get("q"), max_len=64) or ""
        rows = await _safe_fetch(pool, f"""
            SELECT id, phone, first_name, username FROM tg_accounts
             WHERE owner_id=$1 AND is_active AND session_str IS NOT NULL
               AND {_acc_status.sql_not_dead()}
               AND ($4 = '' OR first_name ILIKE $4 ESCAPE '\\'
                            OR username ILIKE $4 ESCAPE '\\'
                            OR phone ILIKE $4 ESCAPE '\\')
             ORDER BY trust_score DESC NULLS LAST, added_at, id
             LIMIT $2 OFFSET $3""", uid, limit, offset, like_or_all(q))
        rows = rows or []
        # Итог считается ПОД ТЕМ ЖЕ запросом: иначе «найдено 3 из 412»
        # отвечало бы на другой вопрос, чем список под ним.
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM tg_accounts "
            "WHERE owner_id=$1 AND is_active AND session_str IS NOT NULL "
            "AND " + _acc_status.sql_not_dead() + " "
            "AND ($2 = '' OR first_name ILIKE $2 ESCAPE '\\' "
            "             OR username ILIKE $2 ESCAPE '\\' "
            "             OR phone ILIKE $2 ESCAPE '\\')", uid, like_or_all(q))
        total = max(int(total or 0), offset + len(rows))
        from services import chat_warmup
        avail = await chat_warmup.fleet_availability(
            pool, [int(r["id"]) for r in rows], owner_id=uid)
        accs = []
        for r in rows:
            info = avail.get(int(r["id"])) or {}
            accs.append({
                "id": r["id"],
                "label": (r["username"] or r["first_name"] or r["phone"]
                          or f"#{r['id']}"),
                # Пустая причина = свободен. Без данных о готовности
                # (fail-open) причин нет ни у кого — список выглядит как раньше.
                "busy": bool(info.get("reason")),
                "reason": info.get("reason") or "",
            })
        return _json_resp({"ok": True, "accounts": accs,
                           "free": sum(1 for a in accs if not a["busy"]),
                           "cap": _CW_FLEET_CAP,
                           "total": total,
                           "q": q,
                           "page": _page_meta(offset, limit, len(accs), total)})

    app.router.add_get("/api/miniapp/warmup", warmup_overview)
    app.router.add_post("/api/miniapp/warmup", warmup_create_plan)
    app.router.add_post("/api/miniapp/warmup/bulk_start", warmup_bulk_start)
    app.router.add_get("/api/miniapp/warmup/{plan_id}/log", warmup_plan_log)
    app.router.add_delete("/api/miniapp/warmup/{plan_id}", warmup_delete_plan)
    app.router.add_put("/api/miniapp/warmup/{plan_id}", warmup_update_plan)
    app.router.add_post("/api/miniapp/warmup/{plan_id}/pause", warmup_pause_plan)
    app.router.add_post("/api/miniapp/warmup/{plan_id}/resume", warmup_resume_plan)
    app.router.add_post("/api/miniapp/warmup/{plan_id}/cancel", warmup_cancel_plan)
    app.router.add_get("/api/miniapp/chatwarmup/sessions", chatwarmup_sessions)
    app.router.add_post("/api/miniapp/chatwarmup/session", chatwarmup_create)
    app.router.add_post("/api/miniapp/chatwarmup/session/{sid}/status", chatwarmup_status)
    app.router.add_post("/api/miniapp/chatwarmup/session/{sid}/settings", chatwarmup_settings)
    app.router.add_get("/api/miniapp/chatwarmup/session/{sid}", chatwarmup_detail)
    app.router.add_get("/api/miniapp/chatwarmup/accounts", chatwarmup_accounts)

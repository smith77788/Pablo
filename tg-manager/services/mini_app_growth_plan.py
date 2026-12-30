"""«🎯 План роста» в мини-аппе: цели по каналам и ботам.

Логика — services/growth_plan.py; здесь только двери. Цель и её канал/бот
сверяются с владельцем запросом к базе: чужое — «не найдено».

Здесь же дверь к планировщику намерений (`services/intent_planner`):
описание задачи словами → тип задачи, запас ресурсов и план по шагам. Она
рядом с целями роста, потому что отвечает на тот же вопрос владельца («что
делать дальше»), только с другого конца: не от цифры, а от фразы.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    import json as _json

    from database import db

    # Стратегия по умолчанию — та же, что рекомендует движок
    # (services/intent_planner.STRATEGY_DESCRIPTIONS: «Рекомендуется»).
    DEFAULT_STRATEGY = "balanced"
    # Состояния, которые владелец ставит цели сам. «executing» сюда не входит:
    # его ставит исполнение, а не кнопка.
    STATUS_CHOICES = {
        "completed": "Сделана",
        "failed": "Не вышло",
        "cancelled": "Отменена",
    }
    FEEDBACK_NOTE_MAX = 500
    from services import growth_plan as gp
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _cached_user,
        _err, _get_uid, _json_resp, bad_body_response, log,
    )
    from services.security import validate_string

    def _tool_for(plan: dict) -> dict | None:
        from services import intent_planner as _ip
        return _ip.miniapp_tool(plan)

    def _strategy_choices() -> list[dict]:
        """Стратегии с подписями и описаниями — из движка, а не копией в JS:
        вторая копия списка разойдётся с первой на первой же правке."""
        from services import intent_planner as _ip
        return [{"key": k, "label": v,
                 "hint": _ip.STRATEGY_DESCRIPTIONS.get(k, "")}
                for k, v in _ip.STRATEGY_LABELS.items()]

    def _as_plan(raw) -> dict:
        """plan из jsonb: драйвер отдаёт dict или строку — важны оба случая."""
        if isinstance(raw, dict):
            return raw
        try:
            val = _json.loads(raw or "{}")
        except Exception:
            return {}
        return val if isinstance(val, dict) else {}

    async def _goal_body(request):
        try:
            data = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return None, (bad if bad is not None else _err("Не удалось разобрать запрос", 400))
        if not isinstance(data, dict):
            return None, _err("Не удалось разобрать запрос", 400)
        return data, None

    async def _own_goal(uid: int, gid) -> dict | None:
        return await gp.get_goal(pool, uid, gid)

    @_cached_user(ttl=30, stale=300)
    async def growth_goals(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp({"goals": await gp.list_goals(pool, uid),
                               "assets": await gp.assets(pool, uid)})
        except Exception as exc:
            log.exception("growth_goals uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать цели роста.")

    async def growth_goal_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _goal_body(request)
        if bad is not None:
            return bad
        try:
            gid = await gp.create_goal(pool, uid, data)
        except gp.GoalError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("growth_goal_create uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Цель не создана.")
        return _json_resp({"ok": True, "id": gid})

    async def growth_goal_plan(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        goal = await _own_goal(uid, request.match_info.get("gid"))
        if not goal:
            return _err("Цель не найдена", 404)
        try:
            return _json_resp(await gp.plan(pool, uid, goal))
        except Exception as exc:
            log.exception("growth_goal_plan uid=%s gid=%s", uid, goal["id"])
            return _owner_reason.response(
                exc, fallback="План по цели не собран.")

    async def growth_goal_update(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _goal_body(request)
        if bad is not None:
            return bad
        goal = await _own_goal(uid, request.match_info.get("gid"))
        if not goal:
            return _err("Цель не найдена", 404)
        try:
            await gp.update_goal(pool, uid, goal, data)
        except gp.GoalError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("growth_goal_update uid=%s gid=%s", uid, goal["id"])
            return _owner_reason.response(
                exc, fallback="Цель не сохранена.")
        return _json_resp({"ok": True})

    async def growth_goal_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        goal = await _own_goal(uid, request.match_info.get("gid"))
        if not goal:
            return _err("Цель не найдена", 404)
        await gp.delete_goal(pool, uid, goal["id"])
        return _json_resp({"ok": True})

    async def intent_plan(request: web.Request) -> web.Response:
        """«Опишите задачу словами — соберу план». body: {description}.

        РАЗРЫВ. `services/intent_planner` разбирает описание на человеческом
        языке («хочу каналы по европейским столицам»), определяет тип задачи,
        гео-пресет и тип объекта, считает, хватает ли аккаунтов и прокси, и
        отдаёт план по шагам — семь готовых построителей (присутствие, сеть,
        аудит, синхронизация, удар, видимость, рост). Дверь была одна, в боте
        (`bot/handlers/intent_engine.py`).

        Мини-апп требовал от владельца знать, КАКИМ из сорока инструментов
        решается его задача, — то есть ровно то знание, ради отсутствия
        которого этот движок и написан.

        Только ПЛАН: ничего не ставится в очередь и не запускается. План
        читают и запускают шаги сами, уже понимая, что будет.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(exc)
            return bad if bad is not None else _err("Не удалось прочитать тело", 400)
        if not isinstance(body, dict):
            body = {}
        desc = validate_string(body.get("description"), 1000, required=False) or ""
        desc = desc.strip()
        if len(desc) < 3:
            return _err("Опишите задачу хотя бы несколькими словами", 400)
        try:
            from services import intent_planner as _ip
            intent_type = _ip.classify_intent(desc)
            resources = await _ip.assess_resources(pool, uid)
            plan = await _ip.build_plan(pool, uid, intent_type, desc, resources)
        except Exception as exc:
            log.exception("intent_plan uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="План по намерению не собран.")
        # `account_ids` из плана наружу не отдаём: экрану он не нужен, а это
        # список чужих для него сущностей, который незачем выносить за дверь.
        plan = {k: v for k, v in (plan or {}).items() if k != "account_ids"}
        # План, собранный в мини-аппе, ИСЧЕЗАЛ: окно закрыли — и описание,
        # разбор и шаги пропали, вернуться к ним было нельзя. В боте тот же
        # движок пишет цель в `intents` и показывает «Историю целей», поэтому
        # у мини-аппа истории просто не было — не потому, что она не нужна.
        # Сбой записи не отнимает у владельца готовый план: отдаём его и
        # говорим `saved: false`, чтобы экран не обещал историю, которой нет.
        saved_id = None
        try:
            saved_id = await db.create_intent(
                pool, uid, intent_type, desc, plan, DEFAULT_STRATEGY,
                _ip.forecast_execution(plan, DEFAULT_STRATEGY))
        except Exception as save_exc:
            log.warning("intent_plan: цель не записана в историю uid=%s: %s",
                        uid, save_exc, exc_info=True)
        return _json_resp({
            "intent_type": intent_type,
            # Описание возвращаем тем же, что прочитали: план строится от
            # него, и человек должен видеть, ЧТО именно разобрали.
            "description": desc,
            "resources": resources,
            "plan": plan,
            # Шаги — отдельным ключом: это главное, что читают с экрана, и
            # они уже по-русски из движка.
            "steps": list((plan or {}).get("steps") or ()),
            "intent_id": saved_id,
            "saved": saved_id is not None,
            # Куда идти руками: план называл шаги, а двери к инструменту не
            # давал — в мини-аппе его некуда было открыть.
            "tool": _ip.miniapp_tool(plan),
        })

    async def intent_history(request: web.Request) -> web.Response:
        """Последние цели владельца: что просил, что разобрали, когда.

        Была только в боте (`cb_intent_history`). Без неё план в мини-аппе —
        одноразовый лист бумаги: посмотрел и потерял.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await db.list_intents(pool, uid, limit=20)
        except Exception as exc:
            log.exception("intent_history uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="История целей не прочитана.")
        return _json_resp({"intents": [{
            "id": r["id"],
            "intent_type": r["intent_type"],
            "description": r["description"],
            "status": r["status"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        } for r in rows]})

    async def intent_detail(request: web.Request) -> web.Response:
        """План одной цели целиком. Чужая цель — «не найдена»: `get_intent`
        сверяет owner_id в самом запросе."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            iid = int(request.match_info["iid"])
        except (KeyError, TypeError, ValueError):
            return _err("Цель не найдена", 404)
        try:
            row = await db.get_intent(pool, iid, uid)
        except Exception as exc:
            log.exception("intent_detail uid=%s id=%s", uid, iid)
            return _owner_reason.response(exc, fallback="Цель не прочитана.")
        if not row:
            return _err("Цель не найдена", 404)
        plan = _as_plan(row["plan"])
        return _json_resp({
            "id": row["id"],
            "intent_type": row["intent_type"],
            "description": row["description"],
            "status": row["status"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            # `account_ids` наружу не отдаём — по той же причине, что и выше.
            "plan": {k: v for k, v in plan.items() if k != "account_ids"},
            "steps": list(plan.get("steps") or ()),
            "strategy": row["strategy"],
            "forecast": _as_plan(row["forecast"]),
            "strategies": _strategy_choices(),
            "tool": _tool_for(plan),
            "gate": _gate_for(plan, _as_plan(row["forecast"])),
            "statuses": [{"key": k, "title": t} for k, t in STATUS_CHOICES.items()],
        })

    def _gate_for(plan: dict, forecast: dict) -> dict:
        """Можно ли запускать и что мешает — тем же счётом, что у бота.

        Бот перед запуском зовёт `autonomous_engine.execution_gate` и, если
        ворота закрыты, называет причины. Мини-апп показывал план и
        стратегию, но молчал о том, запускается ли это вообще: владелец
        видел «план готов» там, где бот сказал бы «нужна ручная проверка»
        (docs/INTENT.md, замысел 8 — никакой лжи).
        """
        from services import autonomous_engine as _ae
        try:
            gate = _ae.execution_gate(plan, forecast or None)
        except Exception:
            log.exception("intent gate")
            return {"known": False}
        return {
            "known": True,
            "go": bool(gate.get("go")),
            "blockers": [str(b) for b in (gate.get("blockers") or [])][:5],
            "warnings": [str(w) for w in (gate.get("warnings") or [])][:5],
        }

    async def intent_status(request: web.Request) -> web.Response:
        """Отметить цель своими руками: сделана, не вышла, отменена.

        Жизненный цикл цели закрывался только в боте. В мини-аппе цель
        оставалась «запланированной» навсегда, и история целей копила то,
        что владелец давно закрыл руками (замыслы 3 и 8).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            iid = int(request.match_info["iid"])
        except (KeyError, TypeError, ValueError):
            return _err("Цель не найдена", 404)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return _err("Ожидается объект с состоянием цели", 400)
        status = str(body.get("status") or "").strip()
        if status not in STATUS_CHOICES:
            return _err("Состояние: " + ", ".join(STATUS_CHOICES), 400)
        try:
            # Сверяем владельца ДО записи: `update_intent_status` о чужой
            # строке молчит, и ответ «готово» был бы ложью.
            row = await db.get_intent(pool, iid, uid)
            if not row:
                return _err("Цель не найдена", 404)
            await db.update_intent_status(pool, iid, uid, status)
            now = await db.get_intent(pool, iid, uid)
        except Exception as exc:
            log.exception("intent_status uid=%s id=%s", uid, iid)
            return _owner_reason.response(exc, fallback="Состояние цели не записано.")
        if not now or now["status"] != status:
            return _err("База не подтвердила новое состояние цели", 503)
        return _json_resp({"id": iid, "status": status})

    async def intent_feedback(request: web.Request) -> web.Response:
        """Отзыв владельца о цели: помогло или нет, и почему.

        `db.save_intent_feedback` писал только бот. Без отзыва планировщику
        нечем отличить сработавший план от бесполезного.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            iid = int(request.match_info["iid"])
        except (KeyError, TypeError, ValueError):
            return _err("Цель не найдена", 404)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return _err("Ожидается объект с отзывом", 400)
        helpful = body.get("helpful")
        if not isinstance(helpful, bool):
            return _err("Скажите, помогло или нет", 400)
        note = str(body.get("note") or "").strip()[:FEEDBACK_NOTE_MAX]
        try:
            row = await db.get_intent(pool, iid, uid)
            if not row:
                return _err("Цель не найдена", 404)
            await db.save_intent_feedback(
                pool, iid, uid, {"helpful": helpful, "note": note})
            now = await db.get_intent(pool, iid, uid)
        except Exception as exc:
            log.exception("intent_feedback uid=%s id=%s", uid, iid)
            return _owner_reason.response(exc, fallback="Отзыв не записан.")
        if not now or now["status"] != "completed":
            return _err("База не подтвердила отзыв", 503)
        return _json_resp({"id": iid, "helpful": helpful, "note": note,
                           "status": "completed"})

    async def intent_strategy(request: web.Request) -> web.Response:
        """Сменить стратегию цели и пересчитать прогноз. body: {strategy}.

        Выбор стратегии (безопасная / сбалансированная / быстрая /
        масштабируемая) был только в боте (`cb_intent_strategy`), а мини-апп
        всегда записывал «сбалансированную» и прогноза не показывал вовсе:
        настройка с реальным влиянием на срок и риск для владельца не
        существовала.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            iid = int(request.match_info["iid"])
        except (KeyError, TypeError, ValueError):
            return _err("Цель не найдена", 404)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос", 400)
        strategy = str(body.get("strategy") or "")
        from services import intent_planner as _ip
        if strategy not in _ip.STRATEGY_LABELS:
            return _err("Неизвестная стратегия", 400)
        try:
            # Владельца сверяет сам запрос get_intent: update_intent_strategy
            # о чужой строке молчит, и «сохранено» было бы неправдой.
            row = await db.get_intent(pool, iid, uid)
            if not row:
                return _err("Цель не найдена", 404)
            plan = _as_plan(row["plan"])
            forecast = _ip.forecast_execution(plan, strategy)
            await db.update_intent_strategy(pool, iid, uid, strategy, forecast)
        except Exception as exc:
            log.exception("intent_strategy uid=%s id=%s", uid, iid)
            return _owner_reason.response(exc, fallback="Стратегия не сохранена.")
        return _json_resp({"strategy": strategy, "forecast": forecast})

    app.router.add_get("/api/miniapp/growth/goals", growth_goals)
    app.router.add_post("/api/miniapp/growth/goal", growth_goal_create)
    app.router.add_get("/api/miniapp/growth/goal/{gid}/plan", growth_goal_plan)
    app.router.add_post("/api/miniapp/growth/goal/{gid}/update", growth_goal_update)
    app.router.add_post("/api/miniapp/growth/goal/{gid}/delete", growth_goal_delete)
    app.router.add_post("/api/miniapp/intent/plan", intent_plan)
    app.router.add_get("/api/miniapp/intent/history", intent_history)
    app.router.add_post("/api/miniapp/intent/{iid}/strategy", intent_strategy)
    app.router.add_post("/api/miniapp/intent/{iid}/status", intent_status)
    app.router.add_post("/api/miniapp/intent/{iid}/feedback", intent_feedback)
    app.router.add_get("/api/miniapp/intent/{iid}", intent_detail)

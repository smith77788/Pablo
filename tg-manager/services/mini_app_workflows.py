"""Сценарии автоматизации (воркфлоу) мини-аппа.

Вынесено из `services/mini_app_api.py`: тот файл — больше 25 тысяч строк в
одной функции `setup_routes`, и двенадцать маршрутов сценариев лежали в нём
двумя разными кусками, в двух тысячах строк друг от друга. Именно поэтому они
и разъехались.

ЧТО БЫЛО РАЗЪЕХАВШИМСЯ. На каждое действие со сценарием здесь жили ДВЕ
реализации: аккуратная в `services/workflow_engine.py` и переписанная заново
рядом с маршрутом. Кнопка в мини-аппе нажимала наивную.

  * Удаление. Экран зовёт `DELETE /workflows/{id}` — там стоял голый
    `DELETE FROM workflow_definitions` с безусловным `{"ok": true}`. Удаление
    чужого или уже удалённого сценария отвечало «🗑 Удалён», после чего список
    перезагружался и показывал сценарий на месте. А прогоны оставались:
    `workflow_runs.workflow_id` в развёрнутой схеме (schema_v183.sql) стоит с
    `ON DELETE SET NULL`, так что незавершённый прогон не падал ошибкой, а
    навсегда оставался в состоянии `running` и терял имя сценария — найти и
    закрыть его после этого нечем. (Утверждение «запрос падает ошибкой БД» из
    сообщения коммита 5b32f71 неверно: без `ON DELETE` объявлена только копия
    схемы в мёртвой `init_workflow_tables`, которую никто не вызывает.)
    Готовый `delete_workflow` в
    движке именно это и разбирает: отменяет незавершённые прогоны, отвязывает
    остальные, возвращает False, если у владельца такого сценария нет. Его
    звал только `DELETE /workflow/{id}` — маршрут, которого нет во фронте.
  * Пауза и активация. `PATCH /workflows/{id}` переписывал тот же UPDATE, что
    и `_set_active` в движке, со своим ответом.
  * Создание. `POST /workflows` писал свой INSERT.

ЧТО БЫЛО С ЯЗЫКОМ ШАГОВ. Экран умеет рисовать шаг `{"type": ...}` и только его
(`s.type.toUpperCase()` в деталях). `POST /workflow/create` требовал вместо
этого ключ `action`, а `POST /workflows/{id}/steps` принимал любой непустой
`type`. Шаг без `type` ронял ВЕСЬ экран деталей, шаг с опечаткой в типе
превращался в безымянную точку. Словарь допустимых типов лежал в движке и не
вызывался ниоткуда. Теперь язык один, проверка одна — `workflow_engine.validate_steps`.

ЧТО БЫЛО С СОСТОЯНИЕМ. `GET /workflow/{id}/status` передавал id СЦЕНАРИЯ в
аргумент, который означает id ПРОГОНА, и отдавал чужой прогон как состояние
этого сценария; если совпадения id не было — тело `null` с кодом 200. А блок
«📊 Последние запуски» на экране деталей был написан по полю `runs`, которого
обработчик не отдавал: разметка существовала и не показывалась никогда.

ИСПОЛНЕНИЕ. Раньше сценарий не исполнялся: `execute_workflow` только заводил
строку в `workflow_runs`. Теперь шаги выполняет `services/workflow_runtime.py`:
по способу запуска (триггеру) — сам, по кнопке «Тестовый запуск» — на
владельце или на указанном подписчике.

Что маршруты не потерялись, стережёт слепок в
`tests/test_miniapp_routes_are_not_lost.py`.
"""
from __future__ import annotations

import json

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Регистрирует маршруты сценариев на общем приложении мини-аппа."""
    # Общие помощники живут в mini_app_api, а он импортирует этот модуль —
    # импорт сверху дал бы цикл. К моменту вызова mini_app_api уже загружен.
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _safe_fetch,
        _safe_fetchrow, log,
    )
    from services.security import validate_string
    from services.mini_app_integrations import _public_base

    def _wf_id(request: web.Request):
        """id сценария из пути или None."""
        try:
            return int(request.match_info["wf_id"])
        except (KeyError, ValueError, TypeError):
            return None

    def _stale_edit() -> web.Response:
        return _err("Сценарий уже изменился. Откройте свежую версию.", 412)

    async def _legacy_block(wid: int, uid: int):
        """Сценарий-зеркало воронки: шаги, включение и удаление — в разделе
        воронок (иначе следующий круг моста молча вернул бы правку назад).
        Ответ-ошибка или None."""
        row = await _safe_fetchrow(pool,
            "SELECT legacy_kind FROM workflow_definitions WHERE id=$1 AND owner_id=$2",
            wid, uid)
        if row and row.get("legacy_kind"):
            from services import legacy_funnels as _lf
            return _err(_lf.guard_message(row["legacy_kind"]), 409)
        return None

    def _steps_of(row) -> list:
        """steps из jsonb-колонки: без кодека asyncpg отдаёт строку."""
        steps = row["steps"] if row is not None else None
        if isinstance(steps, str):
            try:
                steps = json.loads(steps)
            except Exception:
                steps = []
        return steps if isinstance(steps, list) else []

    # ── Список и создание ────────────────────────────────────────────────────

    async def workflow_list(request: web.Request) -> web.Response:
        """Список сценариев в форме экрана: статус из is_active, число шагов из
        inline-jsonb, last_run из workflow_runs."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await _safe_fetch(pool,
                """SELECT wd.id, wd.name,
                          CASE WHEN COALESCE(wd.is_active,FALSE) THEN 'active' ELSE 'paused' END AS status,
                          COALESCE(jsonb_array_length(wd.steps), 0) AS step_count,
                          wd.legacy_kind,
                          (SELECT MAX(r.started_at) FROM workflow_runs r
                           WHERE r.workflow_id = wd.id) AS last_run,
                          (SELECT r.status FROM workflow_runs r
                            WHERE r.workflow_id = wd.id
                            ORDER BY r.id DESC LIMIT 1) AS run_status
                   FROM workflow_definitions wd
                   WHERE wd.owner_id=$1 ORDER BY wd.name""", uid)
            workflows = [{
                "id": r["id"], "name": r["name"], "status": r["status"],
                "step_count": int(r["step_count"] or 0),
                "last_run": r["last_run"].isoformat() if r["last_run"] else None,
                # Состояние ПРОГОНА отдельно от состояния определения. Экран
                # считал плитки «Выполняется» и «Ошибки» по `status`, а там
                # бывает только active/paused из is_active — обе плитки
                # показывали ноль при любых данных.
                "run_status": r["run_status"],
                # Зеркало воронки или автоворонки: шаги меняются в их разделе.
                "legacy_kind": r.get("legacy_kind") or "",
            } for r in (rows or [])]
            # Здоровье исполнителя за сутки: сколько прошли, сколько упали и
            # сколько шагов опаздывают дольше пяти минут. «Активен» без этого
            # ничего не говорит о том, работает ли сценарий на деле.
            health = await _safe_fetchrow(pool,
                """SELECT count(*) FILTER (WHERE status='completed'
                                              AND finished_at > now() - interval '1 day') AS done,
                          count(*) FILTER (WHERE status='failed'
                                              AND finished_at > now() - interval '1 day') AS failed,
                          count(*) FILTER (WHERE status='running'
                                              AND next_run_at < now() - interval '5 minutes') AS overdue
                     FROM workflow_runs WHERE owner_id=$1""", uid)
            return _json_resp({"workflows": workflows,
                               "health": {"done_24h": int((health or {}).get("done") or 0),
                                          "failed_24h": int((health or {}).get("failed") or 0),
                                          "overdue": int((health or {}).get("overdue") or 0)}})
        except Exception as exc:
            log.exception("workflow_list uid=%d", uid)
            return _owner_reason.response(exc)

    async def workflow_create_plural(request: web.Request) -> web.Response:
        """Создать сценарий (контракт экрана: POST /workflows {name,template?,description?})."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        name = validate_string(body.get("name"), max_len=120)
        if not name:
            return _err("Укажите название сценария", 400)
        desc = validate_string(body.get("description"), max_len=500) or None
        # Шаги этой ручкой НЕ создаются: их добавляет `POST /workflows/{id}/steps`,
        # который один и проверяет язык шага. Раньше рядом жил бездверный дубль
        # `POST /workflow/create`, принимавший список шагов, — он удалён
        # 29.11.2026. Молчаливое игнорирование ключа означало бы сценарий,
        # созданный ПУСТЫМ при ответе «200 создан», поэтому отказываем явно.
        if body.get("steps"):
            return _err("Шаги добавляются по одному после создания сценария", 400)
        # Бот. Экран присылает bot_id с самого начала, обработчик его не читал,
        # и выбор владельца исчезал без следа. Пустая строка из селекта
        # («Не привязан») — это отсутствие бота, а не ноль.
        raw_bot = body.get("bot_id")
        bot_id = None
        if raw_bot not in (None, "", 0, "0"):
            try:
                bot_id = int(raw_bot)
            except (TypeError, ValueError):
                return _err("Неверный идентификатор бота", 400)
            # Чужой бот привязать нельзя: иначе по номеру бота можно повесить
            # свой сценарий на бота соседа.
            own = await _safe_fetchrow(pool,
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2",
                bot_id, uid)
            if not own:
                return _err("Бот не найден", 404)
        from services import workflow_engine as _wf
        # Шаблон экран присылал с самого начала («Создать воркфлоу по шаблону
        # "💧 Дрип-серия"?» → «✅ создан»), а обработчик его не читал: сценарий
        # получался пустой. Неизвестный шаблон — отказ, а не пустой сценарий.
        template = (validate_string(body.get("template"), max_len=40,
                                    required=False) or "").strip().lower()
        tpl = _wf.workflow_template(template) if template else None
        if template and not tpl:
            return _err("Неизвестный шаблон сценария", 400)
        # Свои тексты вместо заготовок шаблона — мастер создания присылает их
        # сразу, чтобы сценарий не родился с «Письмо 1: с чего начать».
        texts = body.get("texts")
        if tpl and isinstance(texts, dict):
            for key, val in texts.items():
                try:
                    i = int(key)
                except (TypeError, ValueError):
                    return _err("Неверный номер шага в текстах", 400)
                if not 0 <= i < len(tpl["steps"]) or not isinstance(val, str):
                    return _err("Неверный номер шага в текстах", 400)
                if tpl["steps"][i].get("type") in ("message", "ask") and val.strip():
                    tpl["steps"][i]["text"] = val.strip()
        try:
            # Шаблоны проверяются тем же словарём, что и шаги от владельца:
            # шаблон, разошедшийся со словарём, нарисовал бы «⚫ undefined» на
            # экране ровно так же.
            steps = _wf.validate_steps(tpl["steps"] if tpl else [])
        except ValueError as e:
            return _err(str(e), 400)
        # Сценарий создаётся ВЫКЛЮЧЕННЫМ: включать то, что ещё не исполняется,
        # значит обещать работу, которой не будет.
        from services import workflow_runtime as _rt
        try:
            # Способ запуска: с экрана или из шаблона («Приветствие» — по /start).
            trig = _rt.validate_trigger(
                body.get("trigger_type") or (tpl or {}).get("trigger_type"),
                body.get("trigger_value") or (tpl or {}).get("trigger_value"))
        except ValueError as e:
            return _err(str(e), 400)
        res = await _wf.create_workflow(pool, uid, name,
                                        description=desc or "", steps=steps,
                                        is_active=False, bot_id=bot_id)
        if not res.get("ok"):
            log.warning("workflow_create_plural uid=%s: %s", uid, res.get("error"))
            # Это не исключение, а отказ движка: причина у него есть, но она
            # для журнала (английская и внутренняя). Владельцу — что именно не
            # получилось, а не «Повторите позже»: повтор ничего не изменит.
            return _err("Сценарий не создан.", 500)
        if trig[0]:
            try:
                await _wf.set_trigger(pool, uid, res["id"], trig[0], trig[1])
            except ValueError as e:
                # Сценарий создан, но без способа запуска — сказать почему.
                return _json_resp({"ok": True, "id": res["id"], "steps": len(steps),
                                   "bot_id": bot_id, "trigger_type": "manual",
                                   "warning": str(e)})
        out = {"ok": True, "id": res["id"], "steps": len(steps),
               "bot_id": bot_id, "trigger_type": trig[0] or "manual"}
        if tpl:
            out.update(template=tpl["key"], template_label=tpl["label"])
        return _json_resp(out)

    async def workflow_templates(request: web.Request) -> web.Response:
        """GET /workflows/templates — шаблоны для мастера: шаги и тексты,
        которые владелец заменит своими до создания сценария."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import workflow_engine as _wf
        from services import workflow_runtime as _rt
        out = []
        for key in _wf.WORKFLOW_TEMPLATES:
            tpl = _wf.workflow_template(key)
            out.append({"key": key, "label": tpl["label"],
                        "trigger": _rt.TRIGGER_TYPES.get(tpl.get("trigger_type") or "manual"),
                        "steps": tpl["steps"]})
        return _json_resp({"templates": out})

    # ── Детали и шаги ────────────────────────────────────────────────────────

    async def workflow_detail_plural(request: web.Request) -> web.Response:
        """Детали сценария: {id,name,active,steps[],runs[]}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        row = await _safe_fetchrow(pool,
            "SELECT wd.id, wd.name, wd.description, wd.steps, wd.bot_id, wd.bot_ids, "
            "       COALESCE(wd.is_active,FALSE) AS is_active, "
            "       wd.trigger_type, wd.trigger_value, "
            "       COALESCE(wd.allow_reentry,FALSE) AS allow_reentry, "
            "       wd.goal_type, wd.goal_value, wd.legacy_kind, wd.send_window, "
            "       wd.max_per_day, wd.inbound_token, "
            "       wd.draft_steps, COALESCE(wd.steps_version,1) AS steps_version, "
            "       wd.published_at, "
            "       b.username AS bot_username "
            "  FROM workflow_definitions wd "
            "  LEFT JOIN managed_bots b ON b.bot_id = wd.bot_id "
            "       AND b.added_by = wd.owner_id "
            " WHERE wd.id=$1 AND wd.owner_id=$2", wid, uid)
        if not row:
            return _err("Сценарий не найден", 404)
        from services import workflow_engine as _wf
        from services import workflow_runtime as _rt
        from services import automation_events as _bus
        from services import legacy_funnels as _lf
        runs_error = problems_error = ""
        try:
            runs = await _wf.recent_runs(pool, uid, wid)
        except Exception as exc:
            # Прогоны — дополнение к экрану, а не он сам: без них сценарий всё
            # равно показываем, иначе ошибка в одном блоке гасит весь экран.
            # Но пустой список читается как «прогонов не было» — поэтому
            # причина уходит владельцу отдельным полем.
            log.exception("workflow_detail runs uid=%s wf=%s", uid, wid)
            runs = []
            runs_error = _owner_reason.classify(exc).message
        try:
            stats = await _wf.workflow_stats(pool, uid, wid, row.get("goal_type"))
        except Exception:
            log.exception("workflow_detail stats uid=%s wf=%s", uid, wid)
            stats = None
        try:
            problems = await _wf.activation_problems(pool, uid, wid) or []
        except Exception as exc:
            # САМОЕ опасное молчание на этом экране: пустой список помех
            # означает «можно включать». Сбой проверки — это не «всё готово».
            log.exception("workflow_detail check uid=%s wf=%s", uid, wid)
            problems = []
            problems_error = _owner_reason.classify(exc).message
        return _json_resp({"id": row["id"], "name": row["name"],
                           "problems": problems,
                           "problems_error": problems_error,
                           "runs_error": runs_error,
                           "description": row["description"] or "",
                           "active": bool(row["is_active"]),
                           "bot_id": row["bot_id"],
                           "bot_username": row["bot_username"],
                           # Сценарий на нескольких ботах: весь список.
                           "bot_ids": list(row.get("bot_ids") or []),
                           "trigger_type": row.get("trigger_type") or "manual",
                           "trigger_value": row.get("trigger_value") or "",
                           "allow_reentry": bool(row.get("allow_reentry")),
                           "goal_type": row.get("goal_type") or "",
                           "goal_value": row.get("goal_value") or "",
                           "send_window": row.get("send_window") or "",
                           "max_per_day": row.get("max_per_day") or 0,
                           "inbound_url": (_wf.inbound_url(_public_base(request),
                                                           row["inbound_token"])
                                           if row.get("inbound_token") else ""),
                           "legacy_kind": row.get("legacy_kind") or "",
                           "legacy_note": (_lf.guard_message(row["legacy_kind"])
                                           if row.get("legacy_kind") else ""),
                           # Есть черновик — экран правит его; люди идут
                           # по опубликованным шагам (published_steps).
                           "steps": (_wf._steps_list(row["draft_steps"])
                                     if row.get("draft_steps") is not None
                                     else _steps_of(row)),
                           "draft": row.get("draft_steps") is not None,
                           "published_steps": _steps_of(row),
                           "steps_version": row.get("steps_version") or 1,
                           "edit_revision": _wf.edit_revision(row),
                           "published_at": (row["published_at"].isoformat()
                                            if row.get("published_at") else None),
                           "runs": runs,
                           "stats": stats,
                           "goals": _rt.GOAL_TYPES,
                           # Словари для экрана: что умеет исполнитель.
                           "triggers": _rt.TRIGGER_TYPES,
                           "events": _bus.EVENT_LABELS,
                           "actions": _wf.WORKFLOW_ACTIONS,
                           "conditions": _wf.WORKFLOW_CONDITIONS})

    async def workflow_add_step(request: web.Request) -> web.Response:
        """Добавить шаг: POST /workflows/{id}/steps {type,...} — аппенд в steps jsonb."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        blocked = await _legacy_block(wid, uid)
        if blocked is not None:
            return blocked
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        from services import workflow_engine as _wf
        try:
            added = await _wf.append_step(pool, uid, wid, body, expected_revision=request.headers.get("If-Match"))
        except _wf.WorkflowRevisionConflict:
            return _stale_edit()
        except ValueError as e:
            return _err(str(e), 400)
        if added is None:
            return _err("Сценарий не найден", 404)
        step, in_draft = added
        return _json_resp({"ok": True, "step": step, "draft": in_draft})

    async def _draft_action(request: web.Request, publish: bool) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        blocked = await _legacy_block(wid, uid)
        if blocked is not None:
            return blocked
        from services import workflow_engine as _wf
        expected = request.headers.get("If-Match")
        try:
            if publish:
                version = await _wf.publish_draft(pool, uid, wid, expected_revision=expected)
                if version is None:
                    return _err("Черновика нет: публиковать нечего", 404)
                return _json_resp({"ok": True, "steps_version": version})
            if not await _wf.discard_draft(pool, uid, wid, expected_revision=expected):
                return _err("Черновика нет", 404)
        except _wf.WorkflowRevisionConflict:
            return _stale_edit()
        return _json_resp({"ok": True})

    async def workflow_publish(request: web.Request) -> web.Response:
        """POST /workflows/{id}/publish — черновик шагов становится рабочим."""
        return await _draft_action(request, True)

    async def workflow_discard_draft(request: web.Request) -> web.Response:
        """POST /workflows/{id}/discard_draft — выбросить черновик шагов."""
        return await _draft_action(request, False)

    # ── Пауза, активация, удаление ───────────────────────────────────────────

    async def _toggle(request: web.Request, active: bool) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        blocked = await _legacy_block(wid, uid)
        if blocked is not None:
            return blocked
        from services import workflow_engine as _wf
        if active:
            # Включить можно только то, что заработает: иначе сценарий
            # числится «активным» и молчит.
            problems = await _wf.activation_problems(pool, uid, wid)
            if problems is None:
                return _err("Сценарий не найден", 404)
            refusal = _wf.blocking_text(problems)
            if refusal:
                return _err(refusal, 400)
        try:
            res = await (_wf.resume_workflow if active else _wf.pause_workflow)(
                pool, uid, wid)
        except LookupError as e:
            return _err(str(e), 404)
        except Exception as exc:
            log.exception("workflow_toggle uid=%s wf=%s active=%s", uid, wid, active)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, **res})

    async def workflow_toggle_plural(request: web.Request) -> web.Response:
        """PATCH /workflows/{id}: {active} — пауза/активация;
        {trigger_type, trigger_value, allow_reentry} — способ запуска.

        Ключ, которого нет в теле, не меняется: раньше отсутствие `active`
        читалось как False, и любая другая правка ставила сценарий на паузу.

        Вход проверяется ДО разбора тела: иначе посторонний без токена
        получал 400 «Нечего менять» вместо 401.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        if "goal_type" in body:
            wid = _wf_id(request)
            if wid is None:
                return _err("Неверный идентификатор", 400)
            from services import workflow_engine as _wf
            from services import workflow_runtime as _rt
            try:
                gtype, gval = _rt.validate_goal(body.get("goal_type"),
                                                body.get("goal_value"))
            except ValueError as e:
                return _err(str(e), 400)
            if not await _wf.set_goal(pool, uid, wid, gtype, gval):
                return _err("Сценарий не найден", 404)
            if "active" not in body and "trigger_type" not in body \
                    and "allow_reentry" not in body:
                return _json_resp({"ok": True, "goal_type": gtype or "",
                                   "goal_value": gval or ""})
        if "trigger_type" in body or "allow_reentry" in body:
            wid = _wf_id(request)
            if wid is None:
                return _err("Неверный идентификатор", 400)
            blocked = await _legacy_block(wid, uid)
            if blocked is not None:
                return blocked
            from services import workflow_engine as _wf
            from services import workflow_runtime as _rt
            cur = await _safe_fetchrow(pool,
                "SELECT trigger_type, trigger_value FROM workflow_definitions "
                "WHERE id=$1 AND owner_id=$2", wid, uid)
            if not cur:
                return _err("Сценарий не найден", 404)
            try:
                ttype, tval = _rt.validate_trigger(
                    body.get("trigger_type", cur["trigger_type"]),
                    body.get("trigger_value", cur["trigger_value"]))
            except ValueError as e:
                return _err(str(e), 400)
            reentry = body.get("allow_reentry")
            try:
                await _wf.set_trigger(pool, uid, wid, ttype, tval,
                                      None if reentry is None else bool(reentry))
            except ValueError as e:
                return _err(str(e), 400)
            if "active" not in body:
                return _json_resp({"ok": True, "trigger_type": ttype or "manual",
                                   "trigger_value": tval or ""})
        if "active" not in body:
            return _err("Нечего менять", 400)
        return await _toggle(request, bool(body.get("active")))

    async def workflow_delete_step(request: web.Request) -> web.Response:
        """Удалить шаг: DELETE /workflows/{id}/steps/{idx} (idx с нуля).

        Без этого ошибочный шаг можно было убрать только вместе со всем
        сценарием. Идущие прогоны это не задевает: у них снимок шагов.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        try:
            idx = int(request.match_info["idx"])
        except (KeyError, ValueError, TypeError):
            idx = None
        if wid is None or idx is None or idx < 0:
            return _err("Неверный идентификатор", 400)
        blocked = await _legacy_block(wid, uid)
        if blocked is not None:
            return blocked
        from services import workflow_engine as _wf
        try:
            left = await _wf.delete_step(pool, uid, wid, idx, expected_revision=request.headers.get("If-Match"))
        except _wf.WorkflowRevisionConflict:
            return _stale_edit()
        if left is None:
            return _err("Шаг не найден", 404)
        return _json_resp({"ok": True, "steps": left})

    def _step_idx(request: web.Request):
        try:
            idx = int(request.match_info["idx"])
        except (KeyError, ValueError, TypeError):
            return None
        return idx if idx >= 0 else None

    async def workflow_update_step(request: web.Request) -> web.Response:
        """Изменить шаг на месте: PUT /workflows/{id}/steps/{idx} {type,...}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        idx = _step_idx(request)
        if wid is None or idx is None:
            return _err("Неверный идентификатор", 400)
        blocked = await _legacy_block(wid, uid)
        if blocked is not None:
            return blocked
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        from services import workflow_engine as _wf
        try:
            res = await _wf.update_step(pool, uid, wid, idx, body, expected_revision=request.headers.get("If-Match"))
        except _wf.WorkflowRevisionConflict:
            return _stale_edit()
        except ValueError as e:
            return _err(str(e), 400)
        if res is None:
            return _err("Шаг не найден", 404)
        step, in_draft = res
        return _json_resp({"ok": True, "step": step, "draft": in_draft})

    async def workflow_move_step(request: web.Request) -> web.Response:
        """Переставить шаг: POST /workflows/{id}/steps/{idx}/move {to} (с нуля)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        idx = _step_idx(request)
        if wid is None or idx is None:
            return _err("Неверный идентификатор", 400)
        blocked = await _legacy_block(wid, uid)
        if blocked is not None:
            return blocked
        try:
            body = await request.json()
            to = int(body.get("to"))
        except Exception:
            return _err("Укажите, куда переставить шаг", 400)
        from services import workflow_engine as _wf
        try:
            res = await _wf.move_step(pool, uid, wid, idx, to, expected_revision=request.headers.get("If-Match"))
        except _wf.WorkflowRevisionConflict:
            return _stale_edit()
        if res is None:
            return _err("Шаг не найден", 404)
        pos, in_draft = res
        return _json_resp({"ok": True, "to": pos, "draft": in_draft})

    async def workflow_set_bots(request: web.Request) -> web.Response:
        """POST /workflows/{id}/bots {bot_ids: [...]} — на каких ботах работает
        сценарий. Пустой список — все боты владельца. Ответ — итог по каждому
        боту: подключён или пропущен и почему."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        blocked = await _legacy_block(wid, uid)
        if blocked is not None:
            return blocked
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        raw = body.get("bot_ids") if isinstance(body, dict) else None
        if not isinstance(raw, list):
            return _err("Передайте список ботов", 400)
        from services import workflow_engine as _wf
        try:
            res = await _wf.set_bots(pool, uid, wid, raw)
        except ValueError as e:
            return _err(str(e), 400)
        if res is None:
            return _err("Сценарий не найден", 404)
        return _json_resp({"ok": True, **res})

    async def workflow_check(request: web.Request) -> web.Response:
        """GET /workflows/{id}/check — заработает ли сценарий, если включить."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        from services import workflow_engine as _wf
        problems = await _wf.activation_problems(pool, uid, wid)
        if problems is None:
            return _err("Сценарий не найден", 404)
        return _json_resp({"ok": not _wf.blocking_text(problems),
                           "problems": problems})

    async def workflow_cancel_run(request: web.Request) -> web.Response:
        """Остановить прогон: POST /workflow/run/{run_id}/cancel."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            run_id = int(request.match_info["run_id"])
        except (KeyError, ValueError, TypeError):
            return _err("Неверный идентификатор", 400)
        from services import workflow_engine as _wf
        res = await _wf.cancel_workflow(pool, uid, run_id)
        if not res.get("ok"):
            return _err("Прогон не найден или уже завершён", 404)
        return _json_resp({"ok": True})

    async def workflow_send_window(request: web.Request) -> web.Response:
        """Окно отправки «ЧЧ-ЧЧ» по времени человека:
        POST /workflows/{wf_id}/send_window, тело {send_window: "09-21" | ""}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос", 400)
        from services import workflow_engine as _wf
        try:
            stored = await _wf.set_send_window(pool, uid, wid,
                                               str(body.get("send_window") or "")[:20])
            cap = None
            if "max_per_day" in body:
                cap = await _wf.set_max_per_day(pool, uid, wid, body.get("max_per_day"))
        except LookupError:
            return _err("Сценарий не найден", 404)
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "send_window": stored or "",
                           "max_per_day": cap or 0})

    async def workflow_inbound_rotate(request: web.Request) -> web.Response:
        """Новый адрес входящего вебхука: POST /workflows/{wf_id}/inbound_token.
        Старый адрес сразу перестаёт запускать сценарий."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        from services import workflow_engine as _wf
        token = await _wf.rotate_inbound_token(pool, uid, wid)
        if not token:
            return _err("Сначала выберите запуск «Входящий вебхук»", 404)
        return _json_resp({"ok": True,
                           "inbound_url": _wf.inbound_url(_public_base(request), token)})

    async def workflow_inbound(request: web.Request) -> web.Response:
        """Внешняя система запускает сценарий: POST /webhook/scenario/{token}.
        Без входа — секрет в адресе. Тело — JSON {user_id, vars}."""
        if request.content_length and request.content_length > 64 * 1024:
            return web.json_response({"ok": False, "error": "too large"}, status=413)
        try:
            raw = await request.read()
            body = json.loads(raw[:64 * 1024] or b"{}")
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        from services import workflow_runtime as _rt
        try:
            code, out = await _rt.start_from_webhook(
                pool, request.match_info.get("token", ""), body,
                _rt.inbound_idempotency_key(
                    request.headers.get("Idempotency-Key"), body))
        except Exception:
            log.exception("workflow_inbound")
            return web.json_response({"ok": False, "error": "internal"}, status=500)
        return web.json_response(out, status=code)

    async def workflow_export(request: web.Request) -> web.Response:
        """Выгрузка сценария JSON: GET /workflows/{wf_id}/export."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        from services import workflow_engine as _wf
        try:
            return _json_resp(await _wf.export_workflow(pool, uid, wid))
        except LookupError:
            return _err("Сценарий не найден", 404)
        except ValueError as e:
            return _err(str(e), 400)

    async def workflow_import(request: web.Request) -> web.Response:
        """Загрузка сценария из выгрузки: POST /workflows/import,
        тело {data: <выгрузка или её текст>, bot_id?}. Создаётся выключенным."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос", 400)
        raw_bot = body.get("bot_id")
        bot_id = None
        if raw_bot not in (None, "", 0, "0"):
            try:
                bot_id = int(raw_bot)
            except (TypeError, ValueError):
                return _err("Неверный идентификатор бота", 400)
            own = await _safe_fetchrow(pool,
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2",
                bot_id, uid)
            if not own:
                return _err("Бот не найден", 404)
        from services import workflow_engine as _wf
        try:
            res = await _wf.import_workflow(pool, uid, body.get("data"), bot_id=bot_id)
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp(res)

    async def workflow_copy(request: web.Request) -> web.Response:
        """Копия сценария (выключенная): POST /workflows/{wf_id}/copy,
        тело {bot_id?, name?} — бот для копии, по умолчанию тот же."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            wf_id = int(request.match_info["wf_id"])
        except (KeyError, ValueError, TypeError):
            return _err("Неверный идентификатор", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        raw_bot = body.get("bot_id")
        bot_id = None
        if raw_bot not in (None, "", 0, "0"):
            try:
                bot_id = int(raw_bot)
            except (TypeError, ValueError):
                return _err("Неверный идентификатор бота", 400)
            own = await _safe_fetchrow(pool,
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2",
                bot_id, uid)
            if not own:
                return _err("Бот не найден", 404)
        name = validate_string(body.get("name"), max_len=120, required=False) or None
        from services import workflow_engine as _wf
        try:
            res = await _wf.copy_workflow(pool, uid, wf_id, bot_id=bot_id, name=name)
        except LookupError:
            return _err("Сценарий не найден", 404)
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp(res)

    async def workflow_retry_run(request: web.Request) -> web.Response:
        """Повторить упавший прогон с шага сбоя: POST /workflow/run/{run_id}/retry."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            run_id = int(request.match_info["run_id"])
        except (KeyError, ValueError, TypeError):
            return _err("Неверный идентификатор", 400)
        from services import workflow_engine as _wf
        res = await _wf.retry_runs(pool, uid, run_id=run_id)
        if not res["retried"]:
            return _err("Повторить нельзя: прогон не найден, не упал или у "
                        "человека уже идёт этот сценарий", 409)
        return _json_resp(res)

    async def workflow_retry_failed(request: web.Request) -> web.Response:
        """Повторить все упавшие прогоны сценария за неделю:
        POST /workflow/{wf_id}/retry_failed."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            wf_id = int(request.match_info["wf_id"])
        except (KeyError, ValueError, TypeError):
            return _err("Неверный идентификатор", 400)
        from services import workflow_engine as _wf
        return _json_resp(await _wf.retry_runs(pool, uid, workflow_id=wf_id))

    async def workflow_run_log(request: web.Request) -> web.Response:
        """Журнал прогона: GET /workflow/run/{run_id}/log — что сценарий
        сделал с этим человеком, по шагам."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            run_id = int(request.match_info["run_id"])
        except (KeyError, ValueError, TypeError):
            return _err("Неверный идентификатор", 400)
        from services import workflow_engine as _wf
        data = await _wf.run_log(pool, uid, run_id)
        if data is None:
            return _err("Прогон не найден", 404)
        data["outcome_labels"] = _wf.STEP_OUTCOMES
        return _json_resp(data)

    async def workflow_pause(request: web.Request) -> web.Response:
        return await _toggle(request, False)

    async def workflow_resume(request: web.Request) -> web.Response:
        return await _toggle(request, True)

    async def workflow_delete_any(request: web.Request) -> web.Response:
        """Удалить сценарий. Один путь на оба маршрута — через движок.

        Движок отменяет незавершённые прогоны и отвязывает остальные: без
        этого прогон в состоянии `running` оставался бы таким навсегда, а по
        `ON DELETE SET NULL` терял бы ещё и имя сценария.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор", 400)
        blocked = await _legacy_block(wid, uid)
        if blocked is not None:
            return blocked
        from services import workflow_engine as _wf
        try:
            ok = await _wf.delete_workflow(pool, uid, wid)
        except Exception as exc:
            log.exception("workflow_delete uid=%s wf=%s", uid, wid)
            return _owner_reason.response(exc)
        if not ok:
            # Разницу «нет такого» и «чужой» не раскрываем: иначе по коду
            # ответа можно перебирать чужие id.
            return _err("Сценарий не найден", 404)
        return _json_resp({"ok": True})

    # ── Запуск и состояние ───────────────────────────────────────────────────

    async def workflow_execute(request: web.Request) -> web.Response:
        """Тестовый запуск сценария: POST /workflow/{id}/execute {chat_id?}.

        Шаги выполняет исполнитель сценариев. Получатель — указанный
        подписчик бота или сам владелец (проверить сценарий на себе).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор сценария", 400)
        chat_id = None
        try:
            body = await request.json()
        except Exception:
            body = {}
        raw = (body or {}).get("chat_id") if isinstance(body, dict) else None
        if raw not in (None, "", 0, "0"):
            try:
                chat_id = int(raw)
            except (TypeError, ValueError):
                return _err("Неверный получатель", 400)
        from services import workflow_engine as _wf
        try:
            result = await _wf.execute_workflow(pool, uid, wid, chat_id=chat_id)
        except Exception as exc:
            log.exception("workflow_execute uid=%s wf=%s", uid, wid)
            return _owner_reason.response(exc)
        if not result.get("ok"):
            # Раньше здесь стояло `{"ok": True, **result}`: отказ уходил кодом
            # 200, и экран показывал успех на несуществующем сценарии.
            return _err(result.get("error") or "Сценарий не найден",
                        int(result.get("code") or 404))
        return _json_resp({"ok": True, "run_id": result.get("run_id"),
                           "total_steps": result.get("total_steps", 0),
                           "chat_id": result.get("chat_id"),
                           "executed": True,
                           "note": "Прогон запущен: первые шаги уйдут в течение "
                                   "нескольких секунд."})

    async def workflow_status(request: web.Request) -> web.Response:
        """Состояние сценария — его ПОСЛЕДНИЙ прогон (GET /workflow/{id}/status)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        wid = _wf_id(request)
        if wid is None:
            return _err("Неверный идентификатор сценария", 400)
        from services import workflow_engine as _wf
        owns = await _safe_fetchrow(pool,
            "SELECT 1 FROM workflow_definitions WHERE id=$1 AND owner_id=$2",
            wid, uid)
        if not owns:
            return _err("Сценарий не найден", 404)
        try:
            run = await _wf.latest_run(pool, uid, wid)
        except Exception as exc:
            log.exception("workflow_status uid=%s wf=%s", uid, wid)
            return _owner_reason.response(exc)
        if not run:
            # Пустое тело `null` с кодом 200 экран читал как «что-то есть».
            return _json_resp({"ok": True, "run": None,
                               "note": "Сценарий ещё не запускали."})
        return _json_resp({"ok": True, "run": run})

    app.router.add_get("/api/miniapp/workflows", workflow_list)
    app.router.add_get("/api/miniapp/workflows/templates", workflow_templates)
    app.router.add_post("/api/miniapp/workflows", workflow_create_plural)
    app.router.add_get("/api/miniapp/workflows/{wf_id}", workflow_detail_plural)
    app.router.add_patch("/api/miniapp/workflows/{wf_id}", workflow_toggle_plural)
    app.router.add_delete("/api/miniapp/workflows/{wf_id}", workflow_delete_any)
    app.router.add_post("/api/miniapp/workflows/{wf_id}/steps", workflow_add_step)
    app.router.add_delete("/api/miniapp/workflows/{wf_id}/steps/{idx}", workflow_delete_step)
    app.router.add_put("/api/miniapp/workflows/{wf_id}/steps/{idx}", workflow_update_step)
    app.router.add_post("/api/miniapp/workflows/{wf_id}/steps/{idx}/move", workflow_move_step)
    app.router.add_get("/api/miniapp/workflows/{wf_id}/check", workflow_check)
    app.router.add_post("/api/miniapp/workflows/{wf_id}/bots", workflow_set_bots)
    app.router.add_post("/api/miniapp/workflows/{wf_id}/publish", workflow_publish)
    app.router.add_post("/api/miniapp/workflows/{wf_id}/discard_draft", workflow_discard_draft)
    app.router.add_post("/api/miniapp/workflow/run/{run_id}/cancel", workflow_cancel_run)
    app.router.add_get("/api/miniapp/workflow/run/{run_id}/log", workflow_run_log)
    app.router.add_post("/api/miniapp/workflows/import", workflow_import)
    app.router.add_get("/api/miniapp/workflows/{wf_id}/export", workflow_export)
    app.router.add_post("/api/miniapp/workflows/{wf_id}/copy", workflow_copy)
    app.router.add_post("/api/miniapp/workflows/{wf_id}/send_window", workflow_send_window)
    app.router.add_post("/api/miniapp/workflows/{wf_id}/inbound_token", workflow_inbound_rotate)
    app.router.add_post("/webhook/scenario/{token}", workflow_inbound)
    app.router.add_post("/api/miniapp/workflow/run/{run_id}/retry", workflow_retry_run)
    app.router.add_post("/api/miniapp/workflow/{wf_id}/retry_failed", workflow_retry_failed)
    # `/api/miniapp/workflow/create` удалён 29.11.2026: он умел меньше живого
    # `POST /api/miniapp/workflows` (у того шаблон, тексты и привязка бота), и
    # экран ходит в живой. Ни один экран не звал его НИ РАЗУ за всю историю
    # репозитория (проверено `git log -S`).
    app.router.add_post("/api/miniapp/workflow/{wf_id}/execute", workflow_execute)
    app.router.add_get("/api/miniapp/workflow/{wf_id}/status", workflow_status)
    app.router.add_post("/api/miniapp/workflow/{wf_id}/pause", workflow_pause)
    app.router.add_post("/api/miniapp/workflow/{wf_id}/resume", workflow_resume)
    app.router.add_delete("/api/miniapp/workflow/{wf_id}", workflow_delete_any)

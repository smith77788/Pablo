"""Правила автоматизации бота в мини-аппе (эпик S3, паритет с ботом).

Раньше правила «триггер → действие» (таблица automation_rules) заводились,
включались и удалялись только в боте: раздел CRM → «Автоматизация». В
мини-аппе их не было вовсе, хотя auto_responder исполняет их для каждого
подключённого бота. Здесь — тот же набор действий: список, создание,
включение и выключение, удаление.

Отличия от бота — сознательные:
* Предлагаются только триггеры и действия, которые есть в ограничении
  таблицы (CHECK) и которые исполнитель умеет выполнять. Бот показывает ещё
  «Неактивность», «Создать сделку» и «Вебхук», но таблица их не принимает, и
  сохранение такого правила падает; это передано в COORDINATION.md.
* Каждый запрос проверяет, что бот принадлежит вошедшему, а правило — боту.
  В боте выключение и удаление шли по номеру правила и номеру бота из
  кнопки без проверки владельца бота.
* Включение задаётся желаемым состоянием, а не «переключить»: повторное
  нажатие или повтор запроса не возвращает правило обратно.
"""
from __future__ import annotations

from aiohttp import web

MIN_PLAN = "starter"
MAX_RULES_PER_BOT = 100
MAX_NAME = 100
MAX_TRIGGER_VALUE = 64
MAX_TAG = 64
MAX_MESSAGE = 4096

# Подписи совпадают с ботом (bot/handlers/crm.py), чтобы правило выглядело
# одинаково в обоих местах.
TRIGGERS = {
    "message_received": {"label": "Сообщение получено", "value": None},
    "user_joined": {"label": "Новый пользователь", "value": None},
    "keyword": {"label": "Ключевое слово", "value": "Ключевое слово"},
    "tag_added": {"label": "Тег добавлен", "value": "Название тега"},
}
ACTIONS = {
    "send_message": {"label": "Отправить сообщение", "value": "Текст сообщения"},
    "add_tag": {"label": "Добавить тег", "value": "Название тега"},
    "remove_tag": {"label": "Удалить тег", "value": "Название тега"},
    "subscribe_funnel": {"label": "Подписать на цепочку", "value": "Цепочка"},
}

_BOT_SQL = ("SELECT bot_id, username, first_name FROM managed_bots "
            "WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL")
_RULES_SQL = ("SELECT id, name, trigger_type, trigger_value, action_type, action_value, "
              "is_active, created_at FROM automation_rules WHERE bot_id=$1 ORDER BY id")


def _clean(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > limit or "\x00" in value:
        return None
    return value


def validate_rule(body, funnel_ids: set[int]) -> tuple[dict | None, str | None]:
    """Проверка нового правила. Возвращает (поля, None) или (None, текст ошибки)."""
    if not isinstance(body, dict):
        return None, "Не удалось разобрать правило"
    trigger, action = body.get("trigger_type"), body.get("action_type")
    if trigger not in TRIGGERS:
        return None, "Выберите триггер из списка"
    if action not in ACTIONS:
        return None, "Выберите действие из списка"
    trigger_value = None
    if TRIGGERS[trigger]["value"]:
        trigger_value = _clean(body.get("trigger_value"), MAX_TRIGGER_VALUE)
        if trigger_value is None:
            return None, f"{TRIGGERS[trigger]['value']}: от 1 до {MAX_TRIGGER_VALUE} символов"
    if action == "send_message":
        action_value = _clean(body.get("action_value"), MAX_MESSAGE)
        if action_value is None:
            return None, f"Текст сообщения: от 1 до {MAX_MESSAGE} символов"
    elif action in ("add_tag", "remove_tag"):
        action_value = _clean(body.get("action_value"), MAX_TAG)
        if action_value is None:
            return None, f"Название тега: от 1 до {MAX_TAG} символов"
    else:
        raw = body.get("action_value")
        try:
            funnel = int(raw)
        except (TypeError, ValueError):
            funnel = 0
        if isinstance(raw, bool) or funnel not in funnel_ids:
            return None, "Выберите цепочку этого бота"
        action_value = str(funnel)
    name = body.get("name")
    if name in (None, ""):
        name = TRIGGERS[trigger]["label"] + " → " + ACTIONS[action]["label"]
    else:
        name = _clean(name, MAX_NAME)
        if name is None:
            return None, f"Название: до {MAX_NAME} символов"
    return {"name": name, "trigger_type": trigger, "trigger_value": trigger_value,
            "action_type": action, "action_value": action_value}, None


def _rule(r) -> dict:
    return {"id": int(r["id"]), "name": r["name"] or "", "trigger_type": r["trigger_type"],
            "trigger_value": r["trigger_value"], "action_type": r["action_type"],
            "action_value": r["action_value"], "is_active": bool(r["is_active"]),
            "created_at": r["created_at"].isoformat() if r["created_at"] else None}


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _plan_ok(uid: int) -> bool:
        from bot.utils.subscription import require_plan
        return await require_plan(pool, uid, MIN_PLAN)

    def _ids(request) -> tuple[int | None, int | None]:
        try:
            bot_id = int(request.match_info["bot_id"])
            rule_raw = request.match_info.get("rule_id")
            rule_id = int(rule_raw) if rule_raw is not None else None
        except (KeyError, TypeError, ValueError):
            return None, None
        if not 0 < bot_id <= 2**52 or (rule_id is not None and not 0 < rule_id < 2**31):
            return None, None
        return bot_id, rule_id

    async def _funnels(conn, bot_id: int, uid: int) -> list[dict]:
        rows = await conn.fetch(
            "SELECT f.id, f.name, f.is_active FROM funnels f "
            "JOIN managed_bots mb ON mb.bot_id=f.bot_id AND mb.added_by=$2 AND mb.deleted_at IS NULL "
            "WHERE f.bot_id=$1 ORDER BY f.id", bot_id, uid)
        return [{"id": int(r["id"]), "name": r["name"] or f"Цепочка #{r['id']}",
                 "is_active": bool(r["is_active"])} for r in rows]

    async def automation_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        bot_id, _ = _ids(request)
        if bot_id is None:
            return _err("Неверный номер бота", 400)
        try:
            async with pool.acquire() as conn:
                bot = await conn.fetchrow(_BOT_SQL, bot_id, uid)
                if not bot:
                    return _err("Бот не найден", 404)
                rules = [_rule(r) for r in await conn.fetch(_RULES_SQL, bot_id)]
                funnels = await _funnels(conn, bot_id, uid)
            plan_ok = await _plan_ok(uid)
        except Exception:  # noqa: BLE001 — граница маршрута: ответ без подробностей базы
            log.exception("bot_automation list uid=%s bot=%s", uid, bot_id)
            return _err("Не удалось загрузить правила. Повторите позже.", 503)
        resp = _json_resp({
            "bot": {"bot_id": bot_id, "username": bot["username"], "first_name": bot["first_name"]},
            "rules": rules, "funnels": funnels, "can_edit": plan_ok, "min_plan": MIN_PLAN,
            "max_rules": MAX_RULES_PER_BOT,
            "triggers": [{"key": k, **v} for k, v in TRIGGERS.items()],
            "actions": [{"key": k, **v} for k, v in ACTIONS.items()],
        })
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def automation_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        bot_id, _ = _ids(request)
        if bot_id is None:
            return _err("Неверный номер бота", 400)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return _err("Не удалось разобрать правило", 400)
        try:
            if not await _plan_ok(uid):
                return _err(f"Автоматизация доступна с тарифа {MIN_PLAN.title()}", 403)
            async with pool.acquire() as conn, conn.transaction():
                # Блокируем строку бота: два одновременных создания не
                # перешагнут предел правил.
                bot = await conn.fetchrow(_BOT_SQL + " FOR UPDATE", bot_id, uid)
                if not bot:
                    return _err("Бот не найден", 404)
                funnel_ids = {int(r["id"]) for r in await conn.fetch(
                    "SELECT id FROM funnels WHERE bot_id=$1", bot_id)}
                fields, error = validate_rule(body, funnel_ids)
                if error:
                    return _err(error, 400)
                count = await conn.fetchval(
                    "SELECT count(*) FROM automation_rules WHERE bot_id=$1", bot_id)
                if count >= MAX_RULES_PER_BOT:
                    return _err(f"У бота уже {MAX_RULES_PER_BOT} правил. Удалите лишние.", 409)
                row = await conn.fetchrow(
                    "INSERT INTO automation_rules(bot_id, name, trigger_type, trigger_value, "
                    "action_type, action_value) VALUES ($1,$2,$3,$4,$5,$6) "
                    "RETURNING id, name, trigger_type, trigger_value, action_type, action_value, "
                    "is_active, created_at",
                    bot_id, fields["name"], fields["trigger_type"], fields["trigger_value"],
                    fields["action_type"], fields["action_value"])
        except Exception:  # noqa: BLE001 — граница маршрута: ответ без подробностей базы
            log.exception("bot_automation create uid=%s bot=%s", uid, bot_id)
            return _err("Правило не сохранено. Повторите позже.", 503)
        return _json_resp({"ok": True, "rule": _rule(row)})

    async def automation_update(request: web.Request) -> web.Response:
        """Изменить правило: POST /api/miniapp/bot/{bot_id}/automation/{rule_id}.

        Правило можно было завести, включить, выключить и удалить — но не
        поправить. Опечатка в приветствии или не то ключевое слово лечились
        «удалить и создать заново»: правило теряло свой номер, а при полном
        потолке правил владелец сперва оставался без него совсем. Разбор
        полей — той же дверью `validate_rule`, что и у создания, иначе
        правка принимала бы не то, что принимает создание.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        bot_id, rule_id = _ids(request)
        if bot_id is None or rule_id is None:
            return _err("Неверный номер правила", 400)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return _err("Не удалось разобрать правило", 400)
        try:
            if not await _plan_ok(uid):
                return _err(f"Автоматизация доступна с тарифа {MIN_PLAN.title()}", 403)
            async with pool.acquire() as conn:
                bot = await conn.fetchrow(_BOT_SQL, bot_id, uid)
                if not bot:
                    return _err("Бот не найден", 404)
                funnel_ids = {int(r["id"]) for r in await conn.fetch(
                    "SELECT id FROM funnels WHERE bot_id=$1", bot_id)}
                fields, error = validate_rule(body, funnel_ids)
                if error:
                    return _err(error, 400)
                row = await conn.fetchrow(
                    "UPDATE automation_rules r SET name=$4, trigger_type=$5, "
                    "trigger_value=$6, action_type=$7, action_value=$8 "
                    "FROM managed_bots b "
                    "WHERE r.id=$1 AND r.bot_id=$2 AND b.bot_id=r.bot_id "
                    "AND b.added_by=$3 AND b.deleted_at IS NULL "
                    "RETURNING r.id, r.name, r.trigger_type, r.trigger_value, "
                    "r.action_type, r.action_value, r.is_active, r.created_at",
                    rule_id, bot_id, uid, fields["name"], fields["trigger_type"],
                    fields["trigger_value"], fields["action_type"],
                    fields["action_value"])
        except Exception:  # noqa: BLE001 — граница маршрута: ответ без подробностей базы
            log.exception("bot_automation update uid=%s bot=%s rule=%s", uid, bot_id, rule_id)
            return _err("Правило не сохранено. Повторите позже.", 503)
        if not row:
            return _err("Правило не найдено — возможно, оно удалено", 404)
        return _json_resp({"ok": True, "rule": _rule(row)})

    async def automation_set_active(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        bot_id, rule_id = _ids(request)
        if bot_id is None or rule_id is None:
            return _err("Неверный номер правила", 400)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("active"), bool):
            return _err("Укажите, включить правило или выключить", 400)
        try:
            if body["active"] and not await _plan_ok(uid):
                return _err(f"Автоматизация доступна с тарифа {MIN_PLAN.title()}", 403)
            row = await pool.fetchrow(
                "UPDATE automation_rules r SET is_active=$4 FROM managed_bots b "
                "WHERE r.id=$1 AND r.bot_id=$2 AND b.bot_id=r.bot_id AND b.added_by=$3 "
                "AND b.deleted_at IS NULL RETURNING r.id, r.is_active",
                rule_id, bot_id, uid, body["active"])
        except Exception:  # noqa: BLE001 — граница маршрута: ответ без подробностей базы
            log.exception("bot_automation set_active uid=%s bot=%s rule=%s", uid, bot_id, rule_id)
            return _err("Не удалось изменить правило. Повторите позже.", 503)
        if not row:
            return _err("Правило не найдено", 404)
        return _json_resp({"ok": True, "id": int(row["id"]), "is_active": bool(row["is_active"])})

    async def automation_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        bot_id, rule_id = _ids(request)
        if bot_id is None or rule_id is None:
            return _err("Неверный номер правила", 400)
        try:
            row = await pool.fetchrow(
                "DELETE FROM automation_rules r USING managed_bots b "
                "WHERE r.id=$1 AND r.bot_id=$2 AND b.bot_id=r.bot_id AND b.added_by=$3 "
                "AND b.deleted_at IS NULL RETURNING r.id",
                rule_id, bot_id, uid)
        except Exception:  # noqa: BLE001 — граница маршрута: ответ без подробностей базы
            log.exception("bot_automation delete uid=%s bot=%s rule=%s", uid, bot_id, rule_id)
            return _err("Не удалось удалить правило. Повторите позже.", 503)
        if not row:
            return _err("Правило не найдено", 404)
        return _json_resp({"ok": True, "id": int(row["id"])})

    app.router.add_get("/api/miniapp/bot/{bot_id}/automation", automation_list)
    app.router.add_post("/api/miniapp/bot/{bot_id}/automation", automation_create)
    app.router.add_post("/api/miniapp/bot/{bot_id}/automation/{rule_id}", automation_update)
    app.router.add_post("/api/miniapp/bot/{bot_id}/automation/{rule_id}/active", automation_set_active)
    app.router.add_delete("/api/miniapp/bot/{bot_id}/automation/{rule_id}", automation_delete)

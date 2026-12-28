"""Оживление СВОИХ каналов, групп и ботов — двери мини-аппа.

РАЗРЫВ, который закрывает этот модуль. `services/activity_engine` — движок
органической активности в СОБСТВЕННЫХ ресурсах владельца: несколько его
аккаунтов день за днём читают его каналы, отмечают прочитанным, ставят
реакции, голосуют в опросах и оставляют комментарии. Это не разогрев
аккаунта через чужие публичные каналы (это `account_warmer`, и у него дверь в
мини-аппе есть), а ровно обратное: канал владельца перестаёт выглядеть
мёртвым, и у постов появляются просмотры и реакции не от одного человека.

У движка есть фоновый цикл (`run_activity_loop` из `main.py`), профили с
весами действий, адаптивный пейсинг на FloodWait и аренда аккаунтов у
арбитра. Дверь к нему была ОДНА — раздел в боте
(`bot/handlers/account_warmup.py`). В мини-аппе экран «Разогрев» показывал
`account_warmer` и ни словом не упоминал этот движок: владелец, живущий в
мини-аппе, о функции не знал.

ЧТО ЗДЕСЬ ДЕЛАЕТСЯ, А ЧЕГО НЕТ. Создание сессии, пауза, возврат в работу,
отмена и чтение журнала — обычные операции над своими строками, идут
напрямую. Сам обход ресурсов остаётся фоновым циклом движка: один день — это
часы (пауза между действиями 20–60 секунд), и второго планировщика не
заводим.

ЛОВУШКА ЭТОГО МЕСТА. Аккаунты приходят СПИСКОМ ИЗ ТЕЛА запроса, то есть их
id перебирают. Сессия с чужим аккаунтом заставила бы движок открыть чужую
сессию Telegram — поэтому принадлежность проверяет сам ЗАПРОС
(`id = ANY($1) AND owner_id=$2`), и в сессию уходит только то, что он вернул.
"""
from __future__ import annotations

from services import activity_engine as _ae

# Планы — те же три, что предлагает бот: совпадать обязаны и дни, и действия,
# иначе «Стандарт» в двух интерфейсах означал бы разную нагрузку на аккаунт.
PLANS = {
    "short": {"days": 7, "daily": 6, "label": "⚡ Короткий — 7 дней, 6 действий в день"},
    "standard": {"days": 14, "daily": 8, "label": "🌿 Стандарт — 14 дней, 8 действий в день"},
    "long": {"days": 30, "daily": 5, "label": "🌱 Долгий — 30 дней, 5 действий в день"},
}


def setup_routes(app, pool) -> None:
    from aiohttp import web

    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _page_meta, _safe_count, _safe_fetch, _safe_fetchrow,
        bad_body_response, log,
    )
    from services.security import validate_integer, validate_string

    _ALLOWED_STATUS = {"paused", "active", "cancelled"}

    async def ract_options(request: web.Request) -> web.Response:
        """Из чего собирать сессию: аккаунты, ресурсы, профили, планы.

        Ресурсы считает САМ ДВИЖОК (`get_own_resources`) — тем же запросом,
        которым он потом будет их обходить. Собери этот список экран своим
        запросом, и он мог бы предложить канал, который движок не возьмёт.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            resources = await _ae.get_own_resources(pool, uid)
        except Exception:
            log.debug("ract_options: ресурсы uid=%s", uid, exc_info=True)
            resources = []
        # Список выбора обрезался двумя сотнями БЕЗ слова об остатке: у
        # владельца с большим флотом аккаунты за двухсотым нельзя было ни
        # увидеть, ни выбрать — галочки существуют только у нарисованной
        # строки. Потолок поднят, а остаток теперь считается и называется.
        accounts = await _safe_fetch(pool,
            """SELECT id, COALESCE(NULLIF(first_name,''), phone, '') AS name
                 FROM tg_accounts
                WHERE owner_id=$1 AND session_str IS NOT NULL
                ORDER BY id
                LIMIT 1000""", uid) or []
        accounts_total = await _safe_count(pool,
            "SELECT COUNT(*) FROM tg_accounts"
            " WHERE owner_id=$1 AND session_str IS NOT NULL", uid)
        return _json_resp({
            "accounts": [dict(a) for a in accounts],
            "accounts_total": int(accounts_total or 0),
            "resources": resources,
            "profiles": [{"key": k, "label": v}
                         for k, v in _ae.PROFILE_LABELS.items()],
            "plans": [{"key": k, "label": v["label"], "days": v["days"],
                       "daily": v["daily"]} for k, v in PLANS.items()],
        })

    async def ract_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 30, 200)
        offset = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT s.id, s.name, s.account_ids, s.resource_refs,
                      s.profile_type, s.status, s.current_day, s.target_days,
                      s.daily_actions, s.last_run_at, s.created_at,
                      (SELECT COUNT(*) FROM resource_activity_log l
                        WHERE l.session_id = s.id AND l.success) AS actions_ok,
                      (SELECT COUNT(*) FROM resource_activity_log l
                        WHERE l.session_id = s.id AND NOT l.success) AS actions_fail
                 FROM resource_activity_sessions s
                WHERE s.owner_id=$1
                ORDER BY s.created_at DESC, s.id DESC
                LIMIT $2 OFFSET $3""", uid, limit, offset) or []
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM resource_activity_sessions WHERE owner_id=$1",
            uid)
        items = []
        for r in rows:
            d = dict(r)
            d["profile_label"] = _ae.PROFILE_LABELS.get(
                d.get("profile_type"), "⚪ Профиль неизвестен")
            d["status_label"] = _ae.STATUS_LABELS.get(
                d.get("status"), "⚪ Неизвестно")
            d["accounts_count"] = len(d.get("account_ids") or [])
            items.append(d)
        return _json_resp({
            "items": items,
            "page": _page_meta(offset, limit, len(items), total),
        })

    async def ract_create(request: web.Request) -> web.Response:
        """Завести сессию активности.

        Принадлежность аккаунтов проверяет ЗАПРОС, а не обработчик: id
        приходят списком из тела, их перебирают, и чужой аккаунт означал бы
        чтение чужой сессией Telegram. В сессию уходит ровно то, что вернул
        запрос, а не то, что присланo.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception as exc:
            return bad_body_response(request, exc) or _err("Неверный запрос", 400)
        raw_ids = body.get("account_ids") or []
        if not isinstance(raw_ids, list) or not raw_ids:
            return _err("Выберите хотя бы один аккаунт", 400)
        ids = []
        for a in raw_ids[:50]:
            v = validate_integer(a, 1, 2_147_483_647)
            if v is not None:
                ids.append(int(v))
        if not ids:
            return _err("Выберите хотя бы один аккаунт", 400)
        profile = validate_string(body.get("profile"), 32, required=False) or "mixed"
        if profile not in _ae.PROFILE_LABELS:
            return _err("Такого профиля активности нет", 400)
        plan_key = validate_string(body.get("plan"), 32, required=False) or "standard"
        plan = PLANS.get(plan_key)
        if plan is None:
            return _err("Такого плана нет", 400)
        name = validate_string(body.get("name"), 120, required=False) or ""
        raw_refs = body.get("resource_refs") or []
        refs = []
        if isinstance(raw_refs, list):
            for r in raw_refs[:50]:
                v = validate_string(r, 120, required=False)
                if v:
                    refs.append(v)
        try:
            mine = await _safe_fetch(pool,
                """SELECT id FROM tg_accounts
                    WHERE id = ANY($1::bigint[]) AND owner_id=$2
                      AND session_str IS NOT NULL""", ids, uid) or []
            own_ids = [int(r["id"]) for r in mine]
            if not own_ids:
                return _err(
                    "Ни один из выбранных аккаунтов не ваш или у него нет "
                    "живой сессии — активничать нечем", 400)
            sess_id = await pool.fetchval(
                """INSERT INTO resource_activity_sessions
                     (owner_id, name, account_ids, resource_refs, profile_type,
                      target_days, daily_actions)
                   VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING id""",
                uid, name or None, own_ids, refs, profile,
                plan["days"], plan["daily"])
            # Честно говорим, сколько аккаунтов взято: присланных могло быть
            # больше, и молчаливая потеря выглядела бы как работа.
            return _json_resp({
                "ok": True, "id": sess_id,
                "accounts_taken": len(own_ids),
                "accounts_sent": len(ids),
            })
        except Exception:
            log.exception("ract_create uid=%s", uid)
            return _err("Не удалось создать сессию активности", 500)

    async def ract_status(request: web.Request) -> web.Response:
        """Пауза, возврат в работу, отмена — скоуп держит сам запрос."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = validate_integer(request.match_info.get("session_id"))
        if not sid:
            return _err("Сессия не найдена", 404)
        try:
            body = await request.json()
        except Exception as exc:
            return bad_body_response(request, exc) or _err("Неверный запрос", 400)
        status = validate_string(body.get("status"), 16, required=True)
        if status not in _ALLOWED_STATUS:
            return _err("Такого состояния нет", 400)
        try:
            res = await pool.execute(
                """UPDATE resource_activity_sessions SET status=$1
                    WHERE id=$2 AND owner_id=$3""", status, int(sid), uid)
            if str(res).endswith("0"):
                return _err("Сессия не найдена", 404)
            return _json_resp({
                "ok": True,
                "status": status,
                "status_label": _ae.STATUS_LABELS.get(status, "⚪ Неизвестно"),
            })
        except Exception as exc:
            log.exception("ract_status uid=%s sid=%s", uid, sid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать активность ресурса.")

    async def ract_delete(request: web.Request) -> web.Response:
        """Удалить сессию оживления вместе с журналом (как «🗑» в боте).

        Только отменённую или завершённую: работающую или на паузе сначала
        отменяют — иначе удаление обрывало бы ход на середине без следа.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = validate_integer(request.match_info.get("session_id"))
        if not sid:
            return _err("Сессия не найдена", 404)
        try:
            row = await pool.fetchrow(
                """WITH gone AS (
                       DELETE FROM resource_activity_sessions
                        WHERE id=$1 AND owner_id=$2 AND status IN ('cancelled', 'completed')
                    RETURNING id)
                   SELECT (SELECT id FROM gone) AS id,
                          (SELECT status FROM resource_activity_sessions
                            WHERE id=$1 AND owner_id=$2) AS status""", int(sid), uid)
        except Exception:
            log.exception("ract_delete uid=%s sid=%s", uid, sid)
            return _err("Не удалось удалить сессию", 500)
        if row and row["id"] is not None:
            return _json_resp({"ok": True, "deleted": int(row["id"])})
        if row and row["status"]:
            return _err("Сначала отмените сессию — удалить можно отменённую или завершённую", 409)
        return _err("Сессия не найдена", 404)

    async def ract_log(request: web.Request) -> web.Response:
        """Журнал действий сессии: что именно делали аккаунты и где.

        Порядок добит `id DESC`: у действий одного прогона `performed_at`
        совпадает до секунды, и на одном поле страницы перемешивались бы.
        Скоуп — через саму сессию: у журнала своего owner_id нет (schema_v70).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = validate_integer(request.match_info.get("session_id"))
        if not sid:
            return _err("Сессия не найдена", 404)
        own = await _safe_fetchrow(pool,
            "SELECT id FROM resource_activity_sessions WHERE id=$1 AND owner_id=$2",
            int(sid), uid)
        if not own:
            return _err("Сессия не найдена", 404)
        limit = _list_limit(request, 50, 300)
        offset = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT l.id, l.account_id, l.action_type, l.resource_ref,
                      l.success, l.error, l.performed_at,
                      COALESCE(NULLIF(a.first_name,''), a.phone, '') AS account_name
                 FROM resource_activity_log l
                 LEFT JOIN tg_accounts a
                        ON a.id = l.account_id AND a.owner_id=$2
                WHERE l.session_id=$1
                ORDER BY l.performed_at DESC, l.id DESC
                LIMIT $3 OFFSET $4""", int(sid), uid, limit, offset) or []
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM resource_activity_log WHERE session_id=$1",
            int(sid))
        return _json_resp({
            "items": [{**dict(r),
                       "action_label": _ae.ACTION_LABELS.get(
                           r["action_type"], "⚪ Действие неизвестно")}
                      for r in rows],
            "page": _page_meta(offset, limit, len(rows), total),
        })

    app.router.add_get("/api/miniapp/resource_activity/options", ract_options)
    app.router.add_get("/api/miniapp/resource_activity", ract_list)
    app.router.add_post("/api/miniapp/resource_activity", ract_create)
    app.router.add_post("/api/miniapp/resource_activity/{session_id}/status", ract_status)
    app.router.add_get("/api/miniapp/resource_activity/{session_id}/log", ract_log)
    app.router.add_delete("/api/miniapp/resource_activity/{session_id}", ract_delete)

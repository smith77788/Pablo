"""Новые люди: лиды из уведомлений и быстрые действия по ним — в мини-аппе.

РАЗРЫВ. Модуль «новый пользователь» построен целиком: таблицы `user_leads`,
`lead_actions` и `virtual_managers` (schema_v402), движок
`services/lead_desk.py` и кнопки в уведомлении — отметить в CRM, написать от
бота, написать от менеджера, пригласить, «не писать», карточка и аналитика. В
мини-аппе этого не было НИ ОДНОЙ ручки: владелец, открывший приложение, не
видел ни одного нового человека, пришедшего к нему за день, и не мог сделать с
ним ничего. Самое срочное событие продукта жило только в переписке с ботом, и
листать её назад приходилось руками.

Этот слой закрывает то, что безопасно отдать экрану:

* список лидов страницами, с честным итогом и отбором по источнику;
* сводка за период — считает СЕРВЕР по всей выборке, а не по странице;
* карточка лида с журналом действий по нему;
* три действия, у каждого из которых нет ничего необратимого наружу:
  «📇 В CRM» (идемпотентно — повтор не плодит вторую сделку),
  «⭐ В избранное» и «🚫 Не писать» (реестр отказов, его читают рассылки ЛС и
  инвайт, то есть это ЗАЩИТНОЕ действие).

Чего здесь сознательно нет: отправка сообщений человеку от бота и от
виртуального менеджера. Это необратимое действие наружу, и его шаги
(выбор текста в личке, проверка пульса аккаунта, операция ЛС) живут в боте.
Экран об этом говорит прямо, а не делает вид, что кнопки просто нет.
"""
from __future__ import annotations

from aiohttp import web

from services import lead_desk as _ld

# Источники лида по-русски — НА СЕРВЕРЕ: те же подписи печатает бот
# (`lead_desk.KINDS`), и собери их экран сам, на новом источнике два
# интерфейса продукта сказали бы разное.
_SOURCE_RU = {
    "start": "Запустил бота",
    "join": "Вступил",
    "join_request": "Подал заявку",
}

_ACTION_RU = {
    "crm": "📇 В CRM",
    "message": "✉️ Сообщение",
    "invite": "🔗 Приглашение",
    "favorite": "⭐ В избранное",
    "opt_out": "🚫 Не писать",
    "kick": "🚪 Удалён",
}


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import (
        _err,
        _get_uid,
        _json_resp,
        _list_limit,
        _list_offset,
        _page_meta,
        _safe_count,
        _safe_fetch,
        log,
    )

    def _lead_row(r) -> dict:
        d = dict(r)
        return {
            "id": int(d["id"]),
            "tg_user_id": int(d["tg_user_id"]),
            "username": d.get("username"),
            "name": (" ".join(x for x in (d.get("first_name"),
                                          d.get("last_name")) if x).strip()
                     or (("@" + d["username"]) if d.get("username")
                         else str(d["tg_user_id"]))),
            "is_premium": bool(d.get("is_premium")),
            "source_kind": d.get("source_kind"),
            "source_label": _SOURCE_RU.get(d.get("source_kind"), "Пришёл"),
            "source_title": d.get("source_title") or "",
            "in_crm": bool(d.get("contact_id")),
            "contact_id": str(d["contact_id"]) if d.get("contact_id") else None,
            "status": d.get("status") or "new",
            "events": int(d.get("events") or 1),
            "last_action": d.get("last_action"),
            "last_action_label": _ACTION_RU.get(d.get("last_action") or "", ""),
            "first_seen_at": (d["first_seen_at"].isoformat()
                              if d.get("first_seen_at") else None),
            "last_event_at": (d["last_event_at"].isoformat()
                              if d.get("last_event_at") else None),
        }

    async def leads_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        kind = (request.query.get("kind") or "").strip()
        if kind and kind not in _SOURCE_RU:
            return _err("Неизвестный источник", 400)
        lim = _list_limit(request, 50, 200)
        off = _list_offset(request)
        try:
            days = max(1, min(int(request.query.get("days") or 7), 365))
        except (TypeError, ValueError):
            days = 7
        # Порядок дополнен первичным ключом: у двух лидов одной секунды
        # `last_event_at` равен, и страницы без уникального ключа теряли бы
        # людей — ровно тех, кого владелец и пришёл разобрать.
        rows = await _safe_fetch(pool,
            "SELECT * FROM user_leads"
            " WHERE owner_id=$1 AND ($2::text = '' OR source_kind = $2)"
            " ORDER BY last_event_at DESC, id DESC LIMIT $3 OFFSET $4",
            uid, kind, lim, off) or []
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM user_leads"
            " WHERE owner_id=$1 AND ($2::text = '' OR source_kind = $2)",
            uid, kind) or 0
        # Сводку считает движок — тем же запросом, которым её печатает бот.
        try:
            summary = await _ld.stats(pool, uid, days)
        except Exception:
            log.warning("leads_list: сводка недоступна uid=%s", uid,
                        exc_info=True)
            summary = {}
        return _json_resp({
            "leads": [_lead_row(r) for r in rows],
            "total": int(total),
            "kinds": [{"key": k, "label": v} for k, v in _SOURCE_RU.items()],
            "days": days,
            "summary": summary.get("leads") or {},
            **_page_meta(off, lim, len(rows), int(total)),
        })

    async def lead_card(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            lead_id = int(request.match_info["lead_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        lead = await _ld.get_lead(pool, uid, lead_id)
        if not lead:
            return _err("Человек не найден", 404)
        acts = await _ld.recent_actions(pool, uid, lead_id, limit=20)
        return _json_resp({
            "lead": _lead_row(lead),
            "actions": [{
                "action": a.get("action"),
                "label": _ACTION_RU.get(a.get("action") or "", "Действие"),
                "via": a.get("via") or "",
                "ok": bool(a.get("ok")),
                "detail": a.get("detail") or "",
                "at": (a["created_at"].isoformat()
                       if a.get("created_at") else None),
            } for a in acts],
            # Почему тут нет кнопки «написать»: шаги отправки (текст в личке,
            # пульс аккаунта, операция ЛС) живут в боте, и обещать их экраном
            # значило бы обещать то, чего он не делает.
            "messaging_in_bot": True,
        })

    async def _lead_or_404(uid: int, request: web.Request):
        try:
            lead_id = int(request.match_info["lead_id"])
        except (KeyError, ValueError):
            return None, _err("Неверный идентификатор", 400)
        lead = await _ld.get_lead(pool, uid, lead_id)
        if not lead:
            return None, _err("Человек не найден", 404)
        return lead, None

    async def lead_to_crm(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lead, bad = await _lead_or_404(uid, request)
        if bad is not None:
            return bad
        try:
            res = await _ld.to_crm(pool, uid, lead)
        except Exception:
            log.exception("lead_to_crm uid=%s lead=%s", uid, lead["id"])
            return _err("Не удалось завести контакт", 500)
        await _ld.log_action(pool, uid, int(lead["id"]), "crm",
                             via="miniapp", detail="Из мини-аппа")
        # `created=False` значит «уже был в CRM», а не отказ: кнопка
        # идемпотентна по построению движка.
        return _json_resp({"ok": True, "created": bool(res.get("created")),
                           "contact_id": res.get("contact_id"),
                           "stage": res.get("stage"),
                           "stage_label": res.get("stage_label")})

    async def lead_favorite(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lead, bad = await _lead_or_404(uid, request)
        if bad is not None:
            return bad
        try:
            state = await _ld.toggle_favorite(pool, uid, lead)
        except Exception:
            log.exception("lead_favorite uid=%s lead=%s", uid, lead["id"])
            return _err("Не удалось отметить", 500)
        await _ld.log_action(pool, uid, int(lead["id"]), "favorite",
                             via="miniapp",
                             detail="Включено" if state else "Выключено")
        return _json_resp({"ok": True, "favorite": bool(state)})

    async def lead_opt_out(request: web.Request) -> web.Response:
        """«Не писать»: защитное действие, его читают рассылки ЛС и инвайт."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lead, bad = await _lead_or_404(uid, request)
        if bad is not None:
            return bad
        try:
            added = await _ld.opt_out(pool, uid, lead)
        except Exception:
            log.exception("lead_opt_out uid=%s lead=%s", uid, lead["id"])
            return _err("Не удалось записать отказ", 500)
        await _ld.log_action(pool, uid, int(lead["id"]), "opt_out",
                             via="miniapp", detail=", ".join(added)[:300])
        return _json_resp({"ok": True, "targets": added})

    async def lead_actions_feed(request: web.Request) -> web.Response:
        """Журнал действий по всем лидам — страницами.

        Своего экрана у журнала не было: отметка о действии дописывалась
        строкой в само уведомление, то есть жила в одном сообщении бота.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lim = _list_limit(request, 50, 200)
        off = _list_offset(request)
        rows = await _safe_fetch(pool,
            "SELECT a.id, a.action, a.via, a.ok, a.detail, a.created_at,"
            "       a.lead_id, l.username, l.first_name, l.last_name,"
            "       l.tg_user_id"
            "  FROM lead_actions a"
            "  JOIN user_leads l ON l.id = a.lead_id AND l.owner_id = a.owner_id"
            " WHERE a.owner_id=$1"
            " ORDER BY a.created_at DESC, a.id DESC LIMIT $2 OFFSET $3",
            uid, lim, off) or []
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM lead_actions WHERE owner_id=$1", uid) or 0
        items = []
        for r in rows:
            d = dict(r)
            who = (" ".join(x for x in (d.get("first_name"),
                                        d.get("last_name")) if x).strip()
                   or (("@" + d["username"]) if d.get("username")
                       else str(d["tg_user_id"])))
            items.append({
                "id": int(d["id"]),
                "lead_id": int(d["lead_id"]),
                "who": who,
                "action": d.get("action"),
                "label": _ACTION_RU.get(d.get("action") or "", "Действие"),
                "via": d.get("via") or "",
                "ok": bool(d.get("ok")),
                "detail": d.get("detail") or "",
                "at": (d["created_at"].isoformat()
                       if d.get("created_at") else None),
            })
        return _json_resp({
            "actions": items,
            "total": int(total),
            **_page_meta(off, lim, len(items), int(total)),
        })

    # Литеральные маршруты — ДО шаблонных.
    app.router.add_get("/api/miniapp/leads", leads_list)
    app.router.add_get("/api/miniapp/leads/actions", lead_actions_feed)
    app.router.add_get("/api/miniapp/leads/{lead_id}", lead_card)
    app.router.add_post("/api/miniapp/leads/{lead_id}/crm", lead_to_crm)
    app.router.add_post("/api/miniapp/leads/{lead_id}/favorite", lead_favorite)
    app.router.add_post("/api/miniapp/leads/{lead_id}/opt_out", lead_opt_out)

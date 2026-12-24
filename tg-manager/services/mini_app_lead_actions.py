"""Действия над новым пользователем — в мини-аппе (S3, раздел lead_actions).

В боте у уведомления о новом человеке были кнопки «В CRM», «Стадия»,
«Заметка», «Напомнить», «⭐ Избранное» и выбор аккаунта-менеджера. Экран
«Новые пользователи» мини-аппа показывал только список: всё это делалось лишь
из уведомления в боте. Здесь те же действия через services/lead_desk — тот же
путь, что у бота, с той же записью в журнал лида (lead_actions).

POST /api/miniapp/lead/{lead_id}/crm         — завести в CRM (стадия «Лид»)
POST /api/miniapp/lead/{lead_id}/stage       — {stage}
POST /api/miniapp/lead/{lead_id}/note        — {text}
POST /api/miniapp/lead/{lead_id}/remind      — {key: 1h|3h|1d|3d|7d}
POST /api/miniapp/lead/{lead_id}/favorite    — переключить ⭐
GET  /api/miniapp/leads/manager_candidates   — живые аккаунты владельца
POST /api/miniapp/leads/manager              — {account_id}
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import lead_desk as ld
    from services import owner_reason as _owner_reason
    from services.contacts_hub import crm_engine
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _lead(request: web.Request):
        """(uid, lead, ошибка). Чужой или несуществующий лид — 404."""
        uid = _get_uid(request)
        if not uid:
            return None, None, _err("Unauthorized", 401)
        try:
            lead_id = int(request.match_info["lead_id"])
        except (KeyError, ValueError):
            return uid, None, _err("Неверный идентификатор", 400)
        try:
            lead = await ld.get_lead(pool, uid, lead_id)
        except Exception as exc:
            log.exception("lead_action get uid=%d lead=%d", uid, lead_id)
            return uid, None, _owner_reason.response(exc)
        if not lead:
            return uid, None, _err("Человек не найден", 404)
        return uid, lead, None

    async def _body(request: web.Request) -> dict:
        try:
            body = await request.json()
        except Exception:
            return {}
        return body if isinstance(body, dict) else {}

    async def lead_crm(request: web.Request) -> web.Response:
        uid, lead, err = await _lead(request)
        if err:
            return err
        try:
            res = await ld.to_crm(pool, uid, lead)
        except Exception as exc:
            log.exception("lead_crm uid=%d lead=%d", uid, lead["id"])
            await ld.log_action(pool, uid, lead["id"], "crm", ok=False, via="app",
                                detail="ошибка записи")
            return _owner_reason.response(exc, fallback="Не удалось завести в CRM")
        if res["created"]:
            await ld.log_action(pool, uid, lead["id"], "crm", via="app",
                                detail=res["stage_label"], status="in_crm")
        return _json_resp({"ok": True, "created": res["created"],
                           "stage": res["stage"], "stage_label": res["stage_label"]})

    async def lead_stage(request: web.Request) -> web.Response:
        uid, lead, err = await _lead(request)
        if err:
            return err
        stage = str((await _body(request)).get("stage") or "")
        if stage not in crm_engine.STAGE_LABELS:
            return _err("Неизвестная стадия сделки", 400)
        try:
            res = await ld.set_stage(pool, uid, lead, stage)
        except Exception as exc:
            log.exception("lead_stage uid=%d lead=%d", uid, lead["id"])
            return _owner_reason.response(exc, fallback="Стадию не сохранить")
        await ld.log_action(pool, uid, lead["id"], "stage", via="app",
                            detail=res["stage_label"], status="in_crm")
        return _json_resp({"ok": True, "stage": stage, "stage_label": res["stage_label"]})

    async def lead_note(request: web.Request) -> web.Response:
        uid, lead, err = await _lead(request)
        if err:
            return err
        text = " ".join(str((await _body(request)).get("text") or "").split())[:1000]
        if not text:
            return _err("Напишите заметку", 400)
        try:
            await ld.add_note(pool, uid, lead, text)
        except Exception as exc:
            log.exception("lead_note uid=%d lead=%d", uid, lead["id"])
            return _owner_reason.response(exc, fallback="Заметку не сохранить")
        await ld.log_action(pool, uid, lead["id"], "note", via="app",
                            detail=text[:100], status="in_crm")
        return _json_resp({"ok": True})

    async def lead_remind(request: web.Request) -> web.Response:
        uid, lead, err = await _lead(request)
        if err:
            return err
        key = str((await _body(request)).get("key") or "")
        if key not in ld.REMIND_OPTIONS:
            return _err("Выберите срок напоминания", 400)
        try:
            res = await ld.schedule_reminder(pool, uid, lead, key)
        except Exception as exc:
            log.exception("lead_remind uid=%d lead=%d", uid, lead["id"])
            return _owner_reason.response(exc, fallback="Напоминание не поставить")
        await ld.log_action(pool, uid, lead["id"], "remind", via="app",
                            ok=bool(res["queued"]), detail=res["label"])
        if not res["queued"]:
            return _err("Срок записан в CRM, но очередь напоминаний его не приняла — "
                        "повторите через минуту", 409)
        return _json_resp({"ok": True, "label": res["label"], "due": res["due"].isoformat()})

    async def lead_favorite(request: web.Request) -> web.Response:
        uid, lead, err = await _lead(request)
        if err:
            return err
        try:
            fav = await ld.toggle_favorite(pool, uid, lead)
        except Exception as exc:
            log.exception("lead_favorite uid=%d lead=%d", uid, lead["id"])
            return _owner_reason.response(exc, fallback="Избранное не изменить")
        await ld.log_action(pool, uid, lead["id"], "favorite", via="app",
                            detail="добавлен" if fav else "убран", status="in_crm")
        return _json_resp({"ok": True, "favorite": bool(fav)})

    async def manager_candidates(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await ld.manager_candidates(pool, uid, limit=50)
            cur = await ld.get_manager(pool, uid)
        except Exception as exc:
            log.exception("lead manager_candidates uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({
            "current": int(cur["account_id"]) if cur else None,
            "accounts": [{"id": int(r["id"]), "label": ld.account_label(r)} for r in rows],
        })

    async def manager_set(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int((await _body(request)).get("account_id"))
        except (TypeError, ValueError):
            return _err("Выберите аккаунт", 400)
        try:
            ok = await ld.set_manager(pool, uid, acc_id)
        except Exception as exc:
            log.exception("lead manager_set uid=%d acc=%d", uid, acc_id)
            return _owner_reason.response(exc, fallback="Менеджера не назначить")
        if not ok:
            return _err("Аккаунт выключен или без сессии — выберите другой", 409)
        return _json_resp({"ok": True, "account_id": acc_id})

    app.router.add_post("/api/miniapp/lead/{lead_id}/crm", lead_crm)
    app.router.add_post("/api/miniapp/lead/{lead_id}/stage", lead_stage)
    app.router.add_post("/api/miniapp/lead/{lead_id}/note", lead_note)
    app.router.add_post("/api/miniapp/lead/{lead_id}/remind", lead_remind)
    app.router.add_post("/api/miniapp/lead/{lead_id}/favorite", lead_favorite)
    app.router.add_get("/api/miniapp/leads/manager_candidates", manager_candidates)
    app.router.add_post("/api/miniapp/leads/manager", manager_set)

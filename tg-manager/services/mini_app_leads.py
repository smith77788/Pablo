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

СТОЛ МЕНЕДЖЕРА. Параллельная ветка построила по тому же движку второй экран —
обзор виртуального менеджера со сводкой за неделю и шаблонами ответов
(`screens/lead_desk.js`). Обе работы сохранены: список лидов остался на
`GET /api/miniapp/leads`, обзор переехал на `GET /api/miniapp/leads/desk`
(менеджер, сводка, последние лиды, шаблоны), шаблоны — своими ручками.
Сливать их в одну ручку не стали: у списка листание и отбор, у обзора — срез
«что сейчас», и общий ответ был бы вдвое тяжелее для обоих.

ГДЕ ЧТО ЛЕЖИТ. Всё в рамках владельца из initData: лиды, журнал и шаблоны
читаются с WHERE owner_id. Действия над человеком (CRM, стадия, заметка,
напоминание, ⭐) и выбор менеджера — services/mini_app_lead_actions.py;
написать человеку — из уведомления о нём.
"""
from __future__ import annotations

from aiohttp import web

from services import lead_desk as _ld
from services import owner_reason as _owner_reason

# Сколько последних лидов показывает обзор («стол менеджера»): у него нет
# листания, это срез «что сейчас».
_DESK_LIMIT = 50

# Источники лида по-русски — НА СЕРВЕРЕ: те же подписи печатает бот
# (`lead_desk.KINDS`), и собери их экран сам, на новом источнике два
# интерфейса продукта сказали бы разное.
_SOURCE_RU = {
    "start": "Запустил бота",
    "join": "Вступил",
    "join_request": "Подал заявку",
}

# Подписи действий — по ОДНОЙ на каждый вид, который пишет журнал. Трёх не
# хватало («note», «remind», «stage»), и журнал печатал для них общее слово
# «Действие»: заметка, напоминание и перевод по воронке, сделанные из бота,
# в приложении выглядели одинаково и безымянно.
_ACTION_RU = {
    "crm": "📇 В CRM",
    "message": "✉️ Сообщение",
    "invite": "🔗 Приглашение",
    "favorite": "⭐ В избранное",
    "opt_out": "🚫 Не писать",
    "kick": "🚪 Удалён",
    "note": "📝 Заметка",
    "remind": "⏰ Напоминание",
    "stage": "🎯 Стадия сделки",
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
        _safe_fetchval,
        log,
        validate_string,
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
        summary_error = ""
        try:
            summary = await _ld.stats(pool, uid, days)
        except Exception as exc:
            # Пустая сводка рисовалась НУЛЯМИ: «0 за 7 дней, 0 запустили» —
            # это не «никто не пришёл», это «мы не посчитали».
            log.warning("leads_list: сводка недоступна uid=%s", uid,
                        exc_info=True)
            summary = {}
            summary_error = _owner_reason.classify(exc).message
        return _json_resp({
            "leads": [_lead_row(r) for r in rows],
            "total": int(total),
            "summary_error": summary_error,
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
        # Текущая стадия — чтобы кнопка «Стадия сделки» называла, ГДЕ человек
        # стоит сейчас, а не открывала выбор вслепую. Подпись — из единого
        # списка (`crm_engine.STAGE_LABELS`). Сбой чтения не стоит карточки:
        # без стадии кнопка просто не называет её.
        row = _lead_row(lead)
        if lead.get("contact_id"):
            try:
                from services.contacts_hub import crm_engine as _crm

                _st = await _safe_fetchval(
                    pool,
                    "SELECT stage FROM contact_crm WHERE contact_id=$1::uuid "
                    "AND owner_id=$2",
                    str(lead["contact_id"]), uid)
                if _st:
                    row["stage"] = _st
                    row["stage_label"] = _crm.STAGE_LABELS.get(_st, "")
            except Exception:
                log.debug("lead_card: стадия не прочитана lead=%s", lead_id,
                          exc_info=True)
        return _json_resp({
            "lead": row,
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

    async def lead_stage(request: web.Request) -> web.Response:
        """Перевести человека по воронке CRM.

        Умение было ТОЛЬКО в боте (`bot/handlers/lead_actions.py`), а владелец
        работает в мини-аппе: действие, доступное лишь в боте, для него почти
        не существует. Стадии — один список на продукт
        (`crm_engine.STAGE_LABELS`), своего здесь не держим.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lead, bad = await _lead_or_404(uid, request)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        stage = validate_string((body or {}).get("stage"), 32, required=False) or ""
        from services.contacts_hub import crm_engine as _crm
        if stage not in _crm.STAGE_LABELS:
            return _err("Неизвестная стадия сделки", 400)
        try:
            res = await _ld.set_stage(pool, uid, lead, stage)
        except _crm.BadStage:
            return _err("Неизвестная стадия сделки", 400)
        except Exception:
            log.exception("lead_stage uid=%s lead=%s", uid, lead["id"])
            return _err("Не удалось перевести по воронке", 500)
        await _ld.log_action(pool, uid, int(lead["id"]), "stage",
                             via="miniapp", detail=res.get("stage_label") or stage)
        return _json_resp({"ok": True, "stage": res.get("stage"),
                           "stage_label": res.get("stage_label"),
                           "contact_id": res.get("contact_id")})

    async def lead_note(request: web.Request) -> web.Response:
        """Заметка о человеке — касание «Заметка» в его CRM. Тоже была только в боте."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lead, bad = await _lead_or_404(uid, request)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        text = validate_string((body or {}).get("text"), 1000, required=False) or ""
        if not text.strip():
            return _err("Заметка пустая", 400)
        try:
            res = await _ld.add_note(pool, uid, lead, text)
        except Exception:
            log.exception("lead_note uid=%s lead=%s", uid, lead["id"])
            return _err("Не удалось сохранить заметку", 500)
        await _ld.log_action(pool, uid, int(lead["id"]), "note",
                             via="miniapp", detail=text[:200])
        return _json_resp({"ok": True, "contact_id": res.get("contact_id")})

    async def lead_remind(request: web.Request) -> web.Response:
        """«Напомнить связаться»: срок в CRM плюс напоминание в очередь доставки.

        Сроки — закрытый список движка (`lead_desk.REMIND_OPTIONS`), чтобы
        кнопка экрана и кнопка бота означали ровно одно и то же. Очередь могла
        не принять напоминание — тогда срок в CRM записан, а напоминания не
        будет, и владельцу об этом говорим честно (`queued`).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lead, bad = await _lead_or_404(uid, request)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        key = validate_string((body or {}).get("when"), 8, required=False) or ""
        if key not in _ld.REMIND_OPTIONS:
            return _err("Неизвестный срок напоминания", 400)
        try:
            res = await _ld.schedule_reminder(pool, uid, lead, key)
        except Exception:
            log.exception("lead_remind uid=%s lead=%s", uid, lead["id"])
            return _err("Не удалось поставить напоминание", 500)
        await _ld.log_action(pool, uid, int(lead["id"]), "remind",
                             ok=bool(res.get("queued")), via="miniapp",
                             detail=res.get("label") or key)
        return _json_resp({"ok": True, "queued": bool(res.get("queued")),
                           "label": res.get("label"),
                           "due": (res["due"].isoformat() if res.get("due") else None)})

    async def lead_remind_options(request: web.Request) -> web.Response:
        """Сроки напоминания и стадии воронки — списками С СЕРВЕРА.

        Экран не держит своей копии: разъехавшись, кнопка показывала бы срок,
        которого движок не знает, и отвечала бы отказом «кнопка устарела».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services.contacts_hub import crm_engine as _crm
        return _json_resp({
            "remind": [{"key": k, "label": v[1], "hours": v[0]}
                       for k, v in _ld.REMIND_OPTIONS.items()],
            "stages": [{"key": k, "label": v} for k, v in _crm.STAGE_LABELS.items()],
        })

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

    # ── Стол менеджера: работа параллельной ветки, сохранена целиком ────────

    async def leads_desk(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mgr = await _ld.get_manager(pool, uid)
            listening = bool(mgr) and await pool.fetchval(
                "SELECT listener_enabled FROM tg_accounts WHERE id = $1 AND owner_id = $2",
                int(mgr["account_id"]), uid)
            stats = await _ld.stats(pool, uid, 7)
            replies = await pool.fetchval(
                "SELECT count(*) FROM lead_actions WHERE owner_id = $1 AND action = 'reply' "
                "AND created_at > now() - interval '7 days'", uid)
            rows = await pool.fetch(
                "SELECT id, tg_user_id, username, first_name, last_name, source_kind, "
                " source_title, status, replies, contact_id IS NOT NULL AS in_crm, "
                " last_event_at, last_inbound_at "
                "FROM user_leads WHERE owner_id = $1 "
                "ORDER BY GREATEST(last_event_at, COALESCE(last_inbound_at, last_event_at)) DESC "
                "LIMIT $2", uid, _DESK_LIMIT)
            templates = await _ld.list_templates(pool, uid)
        except Exception:
            log.exception("leads desk uid=%s", uid)
            return _err("Не удалось загрузить лидов", 500)
        leads = [{
            "id": int(r["id"]),
            "tg_user_id": int(r["tg_user_id"]),
            "username": r["username"] or "",
            "name": " ".join(x for x in (r["first_name"], r["last_name"]) if x),
            "source": _ld.KINDS.get(r["source_kind"] or "", ""),
            "source_title": r["source_title"] or "",
            "status": _ld.STATUS_LABELS.get(r["status"] or "new", r["status"] or ""),
            "replies": int(r["replies"] or 0),
            "in_crm": bool(r["in_crm"]),
            "last_at": max(x for x in (r["last_event_at"], r["last_inbound_at"]) if x).isoformat(),
        } for r in rows or ()]
        return _json_resp({
            "manager": ({"label": _ld.account_label(mgr), "listening": bool(listening)}
                        if mgr else None),
            "stats": {**{k: int(v or 0) for k, v in (stats.get("leads") or {}).items()},
                      "replies": int(replies or 0)},
            "leads": leads,
            "templates": [{"key": t["key"], "title": t["title"], "body": t["body"],
                           "custom": t["custom"],
                           "id": int(t["key"][1:]) if t["custom"] else None}
                          for t in templates],
            "templates_max": _ld.TEMPLATES_MAX,
        })

    async def lead_template_add(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос: нужен текст шаблона", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос: нужен текст шаблона", 400)
        try:
            res = await _ld.add_template(pool, uid, str(body.get("body") or ""),
                                         str(body.get("title") or ""))
        except Exception:
            log.exception("leads template add uid=%s", uid)
            return _err("Не удалось сохранить шаблон", 500)
        if not res.get("ok"):
            return _err(res.get("error") or "Шаблон не сохранён", 400)
        return _json_resp({"ok": True, "id": res["id"]})

    async def lead_template_update(request: web.Request) -> web.Response:
        """Поправить свой шаблон, не стирая и не набирая заново."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tid = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос: нужен текст шаблона", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос: нужен текст шаблона", 400)
        try:
            res = await _ld.update_template(pool, uid, tid,
                                            str(body.get("body") or ""),
                                            str(body.get("title") or ""))
        except Exception:
            log.exception("leads template update uid=%s", uid)
            return _err("Не удалось изменить шаблон", 500)
        if not res.get("ok"):
            return _err(res.get("error") or "Шаблон не изменён",
                        res.get("status") or 400)
        return _json_resp({"ok": True, "id": res["id"], "title": res["title"],
                           "body": res["body"]})

    async def lead_template_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tid = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            ok = await _ld.delete_template(pool, uid, tid)
        except Exception:
            log.exception("leads template delete uid=%s", uid)
            return _err("Не удалось удалить шаблон", 500)
        if not ok:
            return _err("Шаблон не найден", 404)
        return _json_resp({"ok": True})

    # Литеральные маршруты — ДО шаблонных.
    app.router.add_get("/api/miniapp/leads", leads_list)
    app.router.add_get("/api/miniapp/leads/desk", leads_desk)
    app.router.add_post("/api/miniapp/leads/templates", lead_template_add)
    app.router.add_post("/api/miniapp/leads/templates/{tpl_id}", lead_template_update)
    app.router.add_delete("/api/miniapp/leads/templates/{tpl_id}", lead_template_delete)
    app.router.add_get("/api/miniapp/leads/actions", lead_actions_feed)
    app.router.add_get("/api/miniapp/leads/options", lead_remind_options)
    app.router.add_get("/api/miniapp/leads/{lead_id}", lead_card)
    app.router.add_post("/api/miniapp/leads/{lead_id}/crm", lead_to_crm)
    app.router.add_post("/api/miniapp/leads/{lead_id}/favorite", lead_favorite)
    app.router.add_post("/api/miniapp/leads/{lead_id}/opt_out", lead_opt_out)
    app.router.add_post("/api/miniapp/leads/{lead_id}/stage", lead_stage)
    app.router.add_post("/api/miniapp/leads/{lead_id}/note", lead_note)
    app.router.add_post("/api/miniapp/leads/{lead_id}/remind", lead_remind)

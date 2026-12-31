"""Пульт продаж в мини-аппе: диалоги, которые бот-продавец передал человеку.

В боте у уведомления о передаче были кнопки «🙋 Взять диалог» и «↩️ Вернуть
боту», а ответ клиенту уходил «ответом на сообщение» (bot/handlers/sales_desk.py,
bot/handlers/relay.py). В мини-аппе этих диалогов не было видно вовсе. Здесь те
же функции services/sales_desk: права (владелец бота или его команда продаж)
проверяет сам сервис запросом, кнопка несёт только бота и клиента.

GET  /api/miniapp/sales/desk                          — диалоги у людей и моя смена в командах
POST /api/miniapp/sales/desk/shift                    — {on}: выйти на смену или уйти с неё (как /team)
POST /api/miniapp/sales/desk/{bot_id}/{chat_id}/take   — забрать себе: бот молчит
POST /api/miniapp/sales/desk/{bot_id}/{chat_id}/return — вернуть боту
POST /api/miniapp/sales/desk/{bot_id}/{chat_id}/reply  — {text}: ответ клиенту от имени бота
GET  /api/miniapp/sales/order/{oid}/invoice.docx        — счёт по заказу (как «📄 Счёт» в боте), по пропуску

Ответ бота-продавца (bot_id > 0) — сообщение этого бота через Bot API.
Клиенты менеджера на аккаунте флота (bot_id < 0, services/account_sales) здесь
тоже есть, но только у владельца аккаунта; ответ им уходит от имени аккаунта
через бизнес-бота (services/sales_desk.deliver_staff_text), а без него — с
причиной, почему не ушёл.
"""
from __future__ import annotations

from typing import Optional

from aiohttp import web

LIMIT = 50
TEXT_MAX = 4000
_PREVIEW = 300

# Диалоги у людей по ботам, где спрашивающий — владелец или в его команде
# (то же условие, что services/sales_desk._CAN_ACT).
_LIST_SQL = """
SELECT d.bot_id, d.customer_chat_id, d.handed_off_at, d.last_at, d.assigned_user_id, d.history,
       mb.username AS bot_username, mb.first_name AS bot_first_name,
       bu.username, bu.first_name, bu.last_name
  FROM bot_sales_dialogs d
  JOIN managed_bots mb ON mb.bot_id = d.bot_id AND mb.deleted_at IS NULL
  LEFT JOIN bot_users bu ON bu.bot_id = d.bot_id AND bu.user_id = d.customer_chat_id
 WHERE d.handed_off
   AND (mb.added_by = $1 OR EXISTS (SELECT 1 FROM sales_team t
                                     WHERE t.owner_id = mb.added_by AND t.user_id = $1))
 ORDER BY d.last_at DESC
 LIMIT $2
"""

# Диалоги менеджера на аккаунте флота у людей: только аккаунты спрашивающего.
_ACC_SQL = """
SELECT d.bot_id, d.customer_chat_id, d.handed_off_at, d.last_at, d.assigned_user_id, d.history,
       a.username AS bot_username, a.first_name AS bot_first_name,
       NULL::text AS username, NULL::text AS first_name, NULL::text AS last_name
  FROM bot_sales_dialogs d
  JOIN tg_accounts a ON a.id = -d.bot_id AND a.owner_id = $1
 WHERE d.handed_off AND d.bot_id < 0
 ORDER BY d.last_at DESC
 LIMIT $2
"""


def row_view(r: dict, me: int) -> dict:
    """Строка списка для мини-аппа. ЧИСТАЯ."""
    from services import sales_desk as sd

    def iso(v):
        return v.isoformat() if v is not None and hasattr(v, "isoformat") else None
    assigned = r.get("assigned_user_id")
    return {"bot_id": int(r["bot_id"]), "chat_id": int(r["customer_chat_id"]),
            "bot": (sd.bot_label({"username": r.get("bot_username"),
                                  "first_name": r.get("bot_first_name")}, int(r["bot_id"]))
                    + (" · аккаунт" if int(r["bot_id"]) < 0 else "")),
            "client": sd.who({"username": r.get("username"), "first_name": r.get("first_name"),
                              "last_name": r.get("last_name")}, int(r["customer_chat_id"])),
            "last": sd.last_customer_text(r.get("history"))[:_PREVIEW],
            "handed_off_at": iso(r.get("handed_off_at")), "last_at": iso(r.get("last_at")),
            "mine": assigned is not None and int(assigned) == int(me),
            "taken": assigned is not None}


def shift_view(teams: list[dict]) -> dict:
    """Смена человека в командах продаж, как на экране /team. ЧИСТАЯ."""
    return {"teams": len(teams), "on": any(bool(t.get("on_shift")) for t in teams)}


def clean_text(raw) -> tuple[Optional[str], Optional[str]]:
    """Текст ответа → (текст, ошибка по-русски). ЧИСТАЯ."""
    text = str(raw or "").strip()
    if not text:
        return None, "Напишите ответ клиенту"
    if len(text) > TEXT_MAX:
        return None, f"Слишком длинный ответ: больше {TEXT_MAX} знаков"
    return text, None


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services import sales_desk as sd
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def _ids(request: web.Request):
        try:
            bot_id = int(request.match_info["bot_id"])
            chat_id = int(request.match_info["chat_id"])
        except (KeyError, ValueError):
            return None, None
        return (bot_id, chat_id) if bot_id != 0 and chat_id != 0 else (None, None)

    async def desk(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services import sales_team as st
            rows = list(await pool.fetch(_LIST_SQL, int(uid), LIMIT)) + list(
                await pool.fetch(_ACC_SQL, int(uid), LIMIT))
            rows.sort(key=lambda r: r["last_at"] or r["handed_off_at"], reverse=True)
            rows = rows[:LIMIT]
            return _json_resp({"dialogs": [row_view(dict(r), uid) for r in rows],
                               "shift": shift_view(await st.teams_of(pool, uid)),
                               "limit": LIMIT, "auto_return_hours": sd.AUTO_RETURN_HOURS})
        except Exception as exc:
            log.exception("sales_desk list uid=%s", uid)
            return _owner_reason.response(exc)

    async def take(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id, chat_id = _ids(request)
        if not bot_id:
            return _err("Неверный диалог", 400)
        try:
            if not await sd.take_dialog(pool, uid, bot_id, chat_id):
                return _err("Этот диалог не найден среди ваших ботов", 404)
            # Журнал доступа к клиенту (изобретение №31): запись ставит сама
            # ручка, отдавшая клиента, поэтому её не обойти мимо кода.
            from services import client_access_log as _cal
            await _cal.record_by_ids(pool, uid, bot_id, chat_id, _cal.TAKE)
            notice = await _cal.notice_once(pool, uid)
            return _json_resp({"ok": True, "notice": notice})
        except Exception as exc:
            log.exception("sales_desk take uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(exc)

    async def back(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id, chat_id = _ids(request)
        if not bot_id:
            return _err("Неверный диалог", 400)
        try:
            ok = await sd.return_to_bot(pool, uid, bot_id, chat_id)
            return _json_resp({"ok": True, "returned": bool(ok)})
        except Exception as exc:
            log.exception("sales_desk return uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(exc)

    async def reply(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id, chat_id = _ids(request)
        if not bot_id:
            return _err("Неверный диалог", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        text, error = clean_text((body or {}).get("text"))
        if error:
            return _err(error, 400)
        try:
            if bot_id < 0:
                owner = await pool.fetchval(
                    "SELECT owner_id FROM tg_accounts WHERE id = $2 AND owner_id = $1",
                    int(uid), -bot_id)
            else:
                owner = await pool.fetchval(
                    "SELECT mb.added_by FROM managed_bots mb WHERE mb.bot_id = $2 AND mb.deleted_at IS NULL AND "
                    "(mb.added_by = $1 OR EXISTS (SELECT 1 FROM sales_team t "
                    " WHERE t.owner_id = mb.added_by AND t.user_id = $1))", int(uid), bot_id)
            if not owner:
                return _err("Этот диалог не найден среди ваших ботов", 404)
            import aiohttp
            async with aiohttp.ClientSession() as http:
                why = await sd.deliver_staff_text(pool, http, None, int(owner), bot_id, chat_id, text)
            if why:
                return _err(why, 409)
            from services import client_access_log as _cal
            await _cal.record(pool, owner_id=int(owner), actor_id=int(uid),
                              client=chat_id, what=_cal.REPLY)
            # Сторож увода (изобретение №32): сообщение уже ушло, здесь только
            # предупреждение человеку — один раз и только когда повод был.
            from services import leak_guard as _lg
            notice = None
            if _lg.findings(text, await _lg.known_contacts(pool, int(owner))):
                notice = await _lg.notice_once(pool, int(uid))
            return _json_resp({"ok": True, "notice": notice})
        except Exception as exc:
            log.exception("sales_desk reply uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(exc)

    async def invoice(request: web.Request) -> web.Response:
        """Счёт по заказу (services/crm_invoice): файл получает только спросивший."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            oid = int(request.match_info["oid"])
        except (KeyError, ValueError):
            return _err("Неверный заказ", 400)
        try:
            from services import crm_invoice
            order = await crm_invoice.for_actor(pool, uid, oid)
            if not order:
                return _err("Этот заказ не найден среди ваших ботов", 404)
            return web.Response(body=crm_invoice.build_docx(order), headers={
                "Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "Content-Disposition": f'attachment; filename="invoice-{oid}.docx"',
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        except Exception as exc:
            log.exception("sales_desk invoice uid=%s order=%s", uid, oid)
            return _owner_reason.response(exc)

    async def shift(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        on = (body or {}).get("on")
        if not isinstance(on, bool):
            return _err("Укажите, на смене вы или нет", 400)
        try:
            from services import sales_team as st
            if not await st.set_shift(pool, uid, on):
                return _err("Вы не состоите ни в одной команде продаж", 404)
            # Передача смены за 30 секунд (services/shift_handover): что осталось
            # за уходящим и что числится за приходящим.
            from services import shift_handover as _ho
            return _json_resp({"ok": True,
                               "shift": shift_view(await st.teams_of(pool, uid)),
                               "handover": await _ho.notify_api(pool, uid, leaving=not on)})
        except Exception as exc:
            log.exception("sales_desk shift uid=%s", uid)
            return _owner_reason.response(exc)

    app.router.add_post("/api/miniapp/sales/desk/shift", shift)
    app.router.add_get("/api/miniapp/sales/order/{oid}/invoice.docx", invoice)
    async def desk_queue(request: web.Request) -> web.Response:
        """Очередь по сгорающим деньгам (изобретение №19). Только чтение.

        РАЗРЫВ. Порядок «сначала самые дорогие минуты» считался только для
        команды бота `/queue` и часового напоминания. На пульте продаж в
        мини-аппе диалоги шли как придётся, и человек брал верхний, а не тот,
        где деньги горят быстрее всего.

        Ни расчёт, ни подписи здесь не повторяются: и порядок, и «сгорает за
        минуту», и «оценка по среднему заказу» даёт services/money_queue —
        иначе бот и мини-апп на новой валюте сказали бы разное. Ручка ничего
        не пишет и никому не отправляет.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import money_queue as _mq
        try:
            rows = await _mq.queue(pool, uid)
        except Exception as exc:
            log.exception("desk queue uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось собрать очередь по деньгам.")
        out = []
        for r in rows[:int(_mq.TOP)]:
            lab = _mq.labels(r)
            out.append({
                "bot_id": int(r["bot_id"]),
                "chat_id": int(r["chat_id"]),
                "currency": r["currency"],
                "summary": (r.get("summary") or "")[:120],
                "taken_by": int(r.get("assigned_user_id") or 0),
                "unknown": r["source"] == "unknown",
                "wait": lab["wait"],
                "burn": lab["burn"],
                "value": lab["value"],
                "source": lab["source"],
            })
        return _json_resp({
            "rows": out,
            # Суммы НЕ складываются между валютами: общего «итого» здесь нет.
            "note": ("Порядок — по деньгам, которые сгорают с каждой минутой "
                     "ожидания. Это оценка, а не прогноз: суммы считаются "
                     "по валютам, общего итога нет."),
        })

    async def desk_draft(request: web.Request) -> web.Response:
        """Черновик ответа по последней реплике клиента (изобретение №21).

        РАЗРЫВ. «Голос клиента в работу» жил ТОЛЬКО карточкой в боте: там
        расшифровка, суть и готовый черновик приходили сообщением с кнопкой.
        Человек, который ведёт диалоги с пульта в мини-аппе, этого не получал
        вовсе — ему оставалось слушать голосовое и писать ответ заново.

        Ручка только ЧИТАЕТ и ничего клиенту не отправляет: черновик
        подставляется в поле ответа, а отправляет его человек той же кнопкой
        «Отправить», что и свой текст. Черновик не торгуется — ни скидок, ни
        обещаний сроков: его собирает services/voice_to_work по прайсу.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id, chat_id = _ids(request)
        if not bot_id:
            return _err("Неверный диалог", 400)
        from services import voice_to_work as _vw
        try:
            # Владелец — в самом запросе draft_for: чужой диалог даёт пусто.
            said, draft = await _vw.draft_for(pool, bot_id, chat_id, uid)
        except Exception as exc:
            log.exception("desk draft uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось собрать черновик ответа.")
        if not said:
            return _json_resp({
                "said": "", "draft": "", "gist": "",
                "reason": ("Последней реплики клиента в этом диалоге нет —"
                           " черновик собирать не из чего."),
            })
        return _json_resp({
            "said": said,
            "draft": draft,
            "gist": _vw.gist(said),
            "reason": "",
            "note": ("Черновик собран по словам клиента и вашему прайсу."
                     " Ничего клиенту не ушло: прочитайте, поправьте и"
                     " отправьте сами."),
        })

    app.router.add_get("/api/miniapp/sales/desk", desk)
    app.router.add_get("/api/miniapp/sales/desk/{bot_id}/{chat_id}/draft",
                       desk_draft)
    app.router.add_get("/api/miniapp/sales/desk/queue", desk_queue)
    app.router.add_post("/api/miniapp/sales/desk/{bot_id}/{chat_id}/take", take)
    app.router.add_post("/api/miniapp/sales/desk/{bot_id}/{chat_id}/return", back)
    app.router.add_post("/api/miniapp/sales/desk/{bot_id}/{chat_id}/reply", reply)

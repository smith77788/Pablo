"""«Ответ, который учится у лучшего оператора» (№26) — маршруты мини-аппа.

Пары «вопрос → ответ», после которых клиент купил (services/best_answers),
жили ТОЛЬКО в скрытой команде бота `/best`. Владелец, который ведёт продажи
в мини-аппе, не видел этих пар и не мог перенести ни одну в образцы
менеджера — знание лучшего оператора оставалось в переписке.

Отбор пар, порог «годится в образец» и запись — ТЕ ЖЕ, что у бота; здесь
только разбор запроса, скоуп владельца и русская причина отказа.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import best_answers as _ba
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def best_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pairs = await _ba.winning_pairs(pool, uid)
        except Exception as exc:
            log.exception("best answers owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать лучшие ответы.")
        out = []
        for p in pairs:
            # «Уже в образцах» считает САМ сервис — экран не угадывает: иначе
            # кнопка обещала бы запись, которую запись же и отвергнет.
            try:
                done = await _ba.already_example(
                    pool, p.get("persona_id"), p["question"])
            except Exception:
                log.debug("best answers: образцы не прочитаны", exc_info=True)
                done = False
            out.append({
                "dialog_id": int(p["dialog_id"]),
                "question": p["question"],
                "answer": p["answer"],
                "order_id": int(p.get("order_id") or 0),
                "total_cents": int(p.get("total_cents") or 0),
                "currency": str(p.get("currency") or ""),
                "already": bool(done),
            })
        return _json_resp({"pairs": out, "window_days": int(_ba.WINDOW_DAYS)})

    async def best_promote(request: web.Request) -> web.Response:
        """Перенести пару в образцы менеджера. Решение владельца."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            dialog_id = int(request.match_info["dialog_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор диалога", 400)
        try:
            pair = await _ba.pair_of(pool, uid, dialog_id)
            if not pair:
                return _err("Диалог не найден", 404)
            why = await _ba.refusal(pool, uid, pair)
            if why:
                return _err(why, 409)
            if not await _ba.promote(pool, uid, pair):
                return _err("Образец не сохранился, попробуйте ещё раз", 503)
        except Exception as exc:
            log.exception("best answers promote owner=%s dialog=%s", uid, dialog_id)
            return _owner_reason.response(exc, fallback="Образец не сохранён.")
        return _json_resp({"ok": True})

    app.router.add_get("/api/miniapp/best_answers", best_list)
    app.router.add_post("/api/miniapp/best_answers/{dialog_id}/promote", best_promote)

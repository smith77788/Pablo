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


def setup_rival_routes(app: web.Application, pool) -> None:
    """«Ответ на чужое предложение» (№17) — тот же разбор, что у бота /rival.

    Менеджер пересылал чужое предложение боту и получал готовый ответ. В
    мини-аппе этого не было вовсе: владелец, которому клиент прислал «а там
    дешевле» прямо в приложении, уходил в бота. Ручка НИЧЕГО не пишет и
    никому не отправляет: считает по своему прайсу и потолку скидки и
    возвращает слова, которые отправляет сам владелец.
    """
    from services import owner_reason as _owner_reason
    from services import rival_offer as _ro
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def rival_answer(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            data = {}
        said = str((data or {}).get("text") or "").strip()
        if not said:
            return _err("Пришлите текст чужого предложения", 400)
        if len(said) > 2000:
            return _err("Текст длиннее 2000 знаков — пришлите только суть", 400)
        try:
            persona = await pool.fetchrow(
                "SELECT * FROM bot_sales_personas WHERE owner_id=$1 AND is_active "
                " ORDER BY id LIMIT 1", int(uid))
            if not persona:
                return _err("Сначала запустите менеджера продаж: сравнивать "
                            "не с чем", 409)
            product = await _ro.match_own(pool, int(persona["id"]), said)
            if not product:
                # Честнее отказать, чем ответить про случайный товар.
                return _json_resp({
                    "ok": False,
                    "reason": "Не понял, о каком вашем товаре речь. Напишите "
                              "название так, как оно в прайсе, и цену "
                              "конкурента: «кроссовки Nike 2500».",
                })
            rival = _ro.price_from_text(said) or 0
            from services.bot_sales_persona import catalog_currency
            cap = int(persona["discount_max_percent"] or 0)
            own = int(product.get("price_cents") or 0)
            v = _ro.verdict(own, rival, cap)
        except Exception as exc:
            log.exception("rival offer owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось сравнить предложение.")
        if v["kind"] == "unknown":
            return _json_resp({
                "ok": False,
                "product": str(product.get("name") or ""),
                "reason": "Цены в присланном не видно, а свою ставить вместо "
                          "неё нельзя. Спросите цену у клиента словами.",
            })
        return _json_resp({
            "ok": True,
            "product": str(product.get("name") or ""),
            "currency": catalog_currency(dict(persona)),
            "own_cents": own,
            "rival_cents": int(rival),
            "cap_percent": cap,
            "floor_cents": int(v["floor_cents"]),
            "offer_cents": int(v["offer_cents"]),
            "kind": v["kind"],
            "reply": _ro.reply_line(dict(product), rival, dict(persona)),
        })

    app.router.add_post("/api/miniapp/rival_offer", rival_answer)


def setup_link_watch_routes(app: web.Application, pool) -> None:
    """«Сторож подключений» (№30) — связи и их цена прямо сейчас.

    Сторож (services/link_watch) жил только в команде бота `/links`: владелец,
    у которого отозвали токен бота или кончился ключ ИИ, узнавал об этом из
    бота или из письма, а в мини-аппе — главном интерфейсе — видел продажи
    без единого слова о том, что продавец отвечает клиентам дежурной фразой.

    Состояние НЕ считается заново: боты берутся у `bot_health`, аккаунты у
    `infra_memory`, ИИ — по следу в диалогах; настоящая проверка провайдера
    делается только по нажатию, потому что стоит запроса.
    """
    from services import link_watch as _lw
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def links_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await _lw.links(pool, uid)
        except Exception as exc:
            log.exception("link watch owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать состояние связей.")
        return _json_resp({"links": [{
            "kind": str(r.get("kind") or ""),
            "id": int(r.get("id") or 0),
            "name": str(r.get("name") or ""),
            "ok": bool(r.get("ok")),
            "label": str(r.get("label") or ""),
            "hint": str(r.get("hint") or ""),
            # Цена поломки — не оценка, а счёт: сколько клиентов ждут ответа
            # именно на этой связи. Для здоровой связи его не считают.
            "waiting": int(r.get("waiting") or 0),
            "fix": str(r.get("fix") or ""),
        } for r in rows]})

    async def links_check_ai(request: web.Request) -> web.Response:
        """Спросить провайдера по-настоящему. Только по нажатию владельца."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            persona_id = int(request.match_info["persona_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор продавца", 400)
        try:
            res = await _lw.check_ai(pool, uid, persona_id)
        except Exception as exc:
            log.exception("link watch ai owner=%s persona=%s", uid, persona_id)
            return _owner_reason.response(
                exc, fallback="Проверка не выполнена.")
        if not res.get("ok") and str(res.get("error") or "") == "Эта персона не ваша.":
            return _err("Продавец не найден", 404)
        return _json_resp({
            "ok": bool(res.get("ok")),
            "provider": str(res.get("provider") or ""),
            # Ответ провайдера — причина для владельца, а не наш вывод.
            "error": " ".join(str(res.get("error") or "").split())[:400],
        })

    app.router.add_get("/api/miniapp/link_watch", links_get)
    app.router.add_post("/api/miniapp/link_watch/ai/{persona_id}/check",
                        links_check_ai)

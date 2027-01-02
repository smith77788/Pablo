"""Магазин «Услуги и поставщики» — маршруты мини-аппа.

Покупатель: страница товара, заказ и счёт в звёздах, свои покупки, действия
по заказу (подтвердить, спор, отменить), переписка, отзыв. Поставщик: склад
автовыдачи, способ выдачи, свои заказы и выдача, баланс и заявка на выплату.
Администратор площадки: рубильники продаж и выплат, комиссия и окно спора,
споры и заявки на выплату.

Логика и база — services/mp_shop.py; здесь только скоуп и ответы. Скоуп
поставщика — `_owned_provider` (владелец провайдера), скоуп заказа — внутри
`mp_shop.get_order/act` (покупатель, владелец поставщика или админ).
"""
from __future__ import annotations

import html

from aiohttp import web


def _bot():
    from aiogram import Bot
    from config import BOT_TOKEN
    return Bot(token=BOT_TOKEN)


def _stars_per_usd() -> int:
    """Курс звёзд для НОВЫХ счетов; 0 — звёздами не платят (services/stars_payments)."""
    from services import stars_payments
    if not stars_payments.enabled():
        return 0
    from bot.handlers.subscription import _stars_per_usd as rate
    return rate()


def _usdt_on() -> bool:
    """Можно ли платить в USDT: кошелёк платформы задан и это адрес TRON."""
    from services import usdt_checkout
    return bool(usdt_checkout.platform_wallet())


async def _invoice_link(res: dict) -> str:
    """Один счёт в звёздах на всю корзину: открывается в мини-аппе через openInvoice.
    Telegram принимает в счёте за звёзды ровно одну строку цены."""
    from aiogram.types import LabeledPrice
    from services import mp_shop
    orders = res["orders"]
    first = orders[0]
    title = ((first.get("title") or "Заказ") if len(orders) == 1
             else f"Корзина: {len(orders)} позиций")[:32]
    desc = "; ".join(f"{o['title']} × {o['qty']}" for o in orders)
    bot = _bot()
    try:
        return await bot.create_invoice_link(
            title=title, description=desc[:255] or title,
            payload=mp_shop.make_payload(res["checkout_ref"]), currency="XTR",
            prices=[LabeledPrice(label=title, amount=int(res["pay_amount"]))],
        )
    finally:
        await bot.session.close()


async def _refund_stars(order: dict) -> None:
    bot = _bot()
    try:
        await bot.refund_star_payment(user_id=int(order["buyer_id"]),
                                      telegram_payment_charge_id=order["charge_id"])
    finally:
        await bot.session.close()


def setup_routes(app: web.Application, pool) -> None:
    from services import mp_shop as S
    from services import provider_marketplace as _mp
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _is_admin, _json_resp, _list_limit,
        _list_offset, _page_meta, deny_admin, int_field, log,
    )

    async def _owned_provider(uid, pid):
        p = await _mp.get_provider(pool, pid)
        return p if (p and int(p["owner_id"]) == int(uid)) else None

    async def _owned_service(uid, sid):
        s = await _mp.get_service(pool, sid)
        if not s:
            return None, None
        p = await _owned_provider(uid, s["provider_id"])
        return (s, p) if p else (None, None)

    def _known(e: Exception) -> web.Response | None:
        if isinstance(e, LookupError):
            return _err(str(e) or "Не найдено", 404)
        if isinstance(e, PermissionError):
            return _err(str(e), 403)
        if isinstance(e, ValueError):
            return _err(str(e), 400)
        return None

    async def _body(request) -> dict:
        try:
            d = await request.json()
        except Exception:
            return {}
        return d if isinstance(d, dict) else {}

    def _id(request, key):
        try:
            return int(request.match_info[key])
        except (KeyError, ValueError):
            return None

    # ── Покупатель ──────────────────────────────────────────────────────────
    async def service_page(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = _id(request, "sid")
        if sid is None:
            return _err("Неверный идентификатор", 400)
        try:
            page = await S.service_page(pool, sid, uid)
            if not page or (not page["service"]["is_active"] and not _is_admin(uid)):
                return _err("Услуга не найдена", 404)
            per_usd = _stars_per_usd()
            split = S.order_split(int(page["service"]["price_cents"]), 1,
                                  await S.commission_bps(pool))
            page["buy"] = {
                "sales_on": S.sales_enabled(),
                "stars_on": per_usd > 0,
                "usdt_on": _usdt_on(),
                "unit_total_cents": split["final_cents"],
                "unit_stars": S.stars_for(split["final_cents"], per_usd),
                "test_allowed": _is_admin(uid),
                "own": False,
                "credit_cents": await S.credit(pool, uid),
            }
            prov = await _mp.get_provider(pool, page["service"]["provider_id"])
            page["buy"]["own"] = bool(prov and int(prov["owner_id"]) == int(uid))
            return _json_resp(page)
        except Exception as exc:
            log.exception("mp_shop service_page uid=%s sid=%s", uid, sid)
            return _owner_reason.response(exc)

    async def checkout(request):
        """Оформить корзину: перевод USDT (по умолчанию), баланс магазина, тест (админ)
        или счёт в звёздах, если они включены (services/stars_payments)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        raw = d.get("items") if isinstance(d.get("items"), list) else []
        try:
            items = [{"service_id": int_field(i.get("service_id"), "Услуга"),
                      "qty": int_field(i.get("qty"), "Количество", default=1, min_val=1),
                      "note": str(i.get("note") or ""),
                      "params": i.get("params") if isinstance(i.get("params"), dict) else {}}
                     for i in raw if isinstance(i, dict)]
            res = await S.checkout(pool, uid, items, method=str(d.get("method") or "usdt"),
                                   is_admin=_is_admin(uid), stars_per_usd=_stars_per_usd())
        except Exception as e:
            known = _known(e)
            if known is not None:
                return known
            log.exception("mp_shop checkout uid=%s", uid)
            return _owner_reason.response(e)
        out = {"ok": True, **res}
        if res["orders"][0]["pay_method"] == "usdt":
            # Ждёт перевода: выдаёт автопроверка, кнопки и сумма — в ответе (res["usdt"]).
            return _json_resp(out)
        if res["orders"][0]["pay_method"] == "stars":
            try:
                out["invoice_url"] = await _invoice_link(res)
            except Exception:
                log.exception("mp_shop: счёт не выставлен ref=%s", res["checkout_ref"])
                for o in res["orders"]:
                    await S.act(pool, o["id"], uid, "cancel")
                return _err("Не удалось выставить счёт в звёздах. Попробуйте ещё раз.", 409)
        else:
            from bot.handlers.mp_shop_pay import after_paid
            for o in res["orders"]:
                await after_paid(pool, o, None)
        return _json_resp(out)

    async def cart_view(request):
        """Корзина хранится в мини-аппе; здесь — свежие цены и наличие по ней."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        ids = []
        for i in (d.get("items") if isinstance(d.get("items"), list) else [])[:S.CART_MAX]:
            try:
                ids.append(int(i.get("service_id")))
            except (TypeError, ValueError, AttributeError):
                continue
        try:
            bps = await S.commission_bps(pool)
            per_usd = _stars_per_usd()
            rows = await pool.fetch(
                """SELECT s.*, p.name AS provider_name, p.status AS provider_status
                     FROM mp_services s JOIN mp_providers p ON p.id=s.provider_id
                    WHERE s.id = ANY($1::bigint[])""", ids)
            out = []
            for r in rows:
                svc = dict(r)
                svc["fields"] = S.norm_fields(S.as_json(svc.get("params_schema")))
                svc["available"] = bool(svc["is_active"] and svc["provider_status"] == "verified"
                                        and (svc["stock"] < 0 or svc["stock"] > 0))
                unit = S.order_split(int(svc["price_cents"]), 1, bps)["final_cents"]
                svc["unit_total_cents"] = unit
                svc["unit_stars"] = S.stars_for(unit, per_usd)
                out.append(svc)
            return _json_resp({"items": out, "sales_on": S.sales_enabled(),
                               "stars_on": per_usd > 0, "stars_per_usd": per_usd,
                               "usdt_on": _usdt_on(),
                               "credit_cents": await S.credit(pool, uid),
                               "test_allowed": _is_admin(uid)})
        except Exception as exc:
            log.exception("mp_shop cart_view uid=%s", uid)
            return _owner_reason.response(exc)

    async def home(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp({**await S.home(pool), "me": await S.counters(pool, uid)})
        except Exception as exc:
            log.exception("mp_shop home uid=%s", uid)
            return _owner_reason.response(exc)

    async def me(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await S.counters(pool, uid))
        except Exception as exc:
            log.exception("mp_shop me uid=%s", uid)
            return _owner_reason.response(exc)

    async def favorites_list(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 50, 100)
        offset = _list_offset(request)
        try:
            items = await S.favorites(pool, uid, limit=limit, offset=offset)
            total = await S.count_favorites(pool, uid)
            return _json_resp({"items": items,
                               "page": _page_meta(offset, limit, len(items), total)})
        except Exception as exc:
            log.exception("mp_shop favorites uid=%s", uid)
            return _owner_reason.response(exc)

    async def favorite_toggle(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = _id(request, "sid")
        if sid is None:
            return _err("Неверный идентификатор", 400)
        try:
            return _json_resp({"ok": True, "favorite": await S.toggle_favorite(pool, uid, sid)})
        except LookupError as e:
            return _err(str(e), 404)
        except Exception as exc:
            log.exception("mp_shop favorite uid=%s sid=%s", uid, sid)
            return _owner_reason.response(exc)

    async def provider_public(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _id(request, "pid")
        if pid is None:
            return _err("Неверный идентификатор", 400)
        try:
            page = await S.provider_page(pool, pid)
        except Exception as exc:
            log.exception("mp_shop provider_public uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)
        if not page:
            return _err("Магазин не найден", 404)
        return _json_resp(page)

    async def orders_list(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = request.query
        limit = _list_limit(request, 30, 100)
        offset = _list_offset(request)
        try:
            await S.release_due(pool)
            if q.get("role") == "provider":
                try:
                    pid = int(q.get("provider_id") or 0)
                except ValueError:
                    return _err("Неверный идентификатор", 400)
                if not await _owned_provider(uid, pid):
                    return _err("Не найдено", 404)
                flt = {"provider_id": pid}
            elif q.get("role") == "admin":
                if not _is_admin(uid):
                    return await deny_admin(pool, request, uid, "marketplace")
                flt = {"status": q.get("status") or "disputed"}
            else:
                flt = {"buyer_id": uid}
            if q.get("status") and "status" not in flt:
                flt["status"] = q.get("status")
            items = await S.list_orders(pool, limit=limit, offset=offset, **flt)
            total = await S.count_orders(pool, **flt)
            # Срезы по состоянию — числами по ВСЕМ заказам отбора, а не по
            # странице. Без них на вкладке «Заказы» был один плоский список:
            # «спор» и «ждёт оплаты» приходилось искать прокруткой, хотя сам
            # срез ручка умеет давно (им пользуется админский экран).
            counts = {}
            try:
                base = {k: v for k, v in flt.items() if k != "status"}
                if base:
                    counts = await S.count_orders_by_status(pool, **base)
            except Exception:
                log.debug("mp_shop orders_list: срезы недоступны uid=%s", uid,
                          exc_info=True)
            return _json_resp({"items": items, "counts": counts,
                               "status": flt.get("status") or "",
                               "status_ru": S.STATUS_RU,
                               "page": _page_meta(offset, limit, len(items), total)})
        except Exception as exc:
            log.exception("mp_shop orders_list uid=%s", uid)
            return _owner_reason.response(exc)

    async def order_detail(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        oid = _id(request, "oid")
        if oid is None:
            return _err("Неверный идентификатор", 400)
        try:
            o = await S.get_order(pool, oid, uid, is_admin=_is_admin(uid))
        except Exception as exc:
            log.exception("mp_shop order_detail uid=%s oid=%s", uid, oid)
            return _owner_reason.response(exc)
        if not o:
            return _err("Заказ не найден", 404)
        return _json_resp({"order": o})

    async def _tell(order_id: int, to_uid: int, text: str) -> None:
        from bot.handlers.mp_shop_pay import open_kb
        kb = open_kb(f"o{order_id}", "🧾 Открыть заказ") if order_id else None
        try:
            await S.notify(pool, to_uid, text, reply_markup=kb)
        except Exception:
            log.warning("mp_shop: уведомление по заказу %s не ушло", order_id, exc_info=True)

    async def order_action(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        oid = _id(request, "oid")
        if oid is None:
            return _err("Неверный идентификатор", 400)
        d = await _body(request)
        action = str(d.get("action") or "")
        try:
            new = await S.act(pool, oid, uid, action, text=str(d.get("text") or ""),
                              is_admin=_is_admin(uid), refund_fn=_refund_stars)
        except Exception as e:
            known = _known(e)
            if known is not None:
                return known
            log.exception("mp_shop order_action uid=%s oid=%s action=%s", uid, oid, action)
            return _owner_reason.response(e)
        owner = await pool.fetchval("SELECT owner_id FROM mp_providers WHERE id=$1",
                                    new["provider_id"])
        head = f"Заказ №{oid} «{html.escape(new.get('title') or '')}»: "
        if action == "deliver":
            await _tell(oid, new["buyer_id"], "📦 " + head + "поставщик выдал заказ. "
                        "Откройте его в мини-аппе: «Услуги и поставщики» → «Покупки».")
        elif action in ("dispute", "confirm", "cancel") and owner:
            what = {"dispute": "покупатель открыл спор.", "confirm": "покупатель подтвердил получение.",
                    "cancel": "покупатель отменил заказ."}[action]
            await _tell(oid, owner, "🛒 " + head + what)
        elif action in ("refund", "release"):
            res = ("деньги возвращены покупателю." if action == "refund"
                   else "спор закрыт в пользу поставщика.")
            for to in {int(new["buyer_id"]), int(owner or 0)} - {0}:
                await _tell(oid, to, "⚖️ " + head + res)
        elif action == "start":
            await _tell(oid, new["buyer_id"], "🛠 " + head + "поставщик взял заказ в работу.")
        return _json_resp({"ok": True, "order": await S.get_order(
            pool, oid, uid, is_admin=_is_admin(uid))})

    async def order_message(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        oid = _id(request, "oid")
        if oid is None:
            return _err("Неверный идентификатор", 400)
        d = await _body(request)
        try:
            m = await S.post_message(pool, oid, uid, str(d.get("body") or ""),
                                     is_admin=_is_admin(uid))
        except Exception as e:
            known = _known(e)
            if known is not None:
                return known
            log.exception("mp_shop order_message uid=%s oid=%s", uid, oid)
            return _owner_reason.response(e)
        to = m["provider_owner"] if m["role"] == "buyer" else m["buyer_id"]
        if int(to) != int(uid):
            await _tell(oid, to, f"💬 Заказ №{oid}: новое сообщение.\n"
                                 f"{html.escape(m['body'][:300])}")
        return _json_resp({"ok": True, "message": {k: m[k] for k in ("id", "role", "body", "created_at")}})

    async def order_review(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        oid = _id(request, "oid")
        if oid is None:
            return _err("Неверный идентификатор", 400)
        d = await _body(request)
        try:
            r = await S.add_review(pool, oid, uid,
                                   int_field(d.get("rating"), "Оценка", min_val=1, max_val=5),
                                   str(d.get("body") or ""))
        except Exception as e:
            known = _known(e)
            if known is not None:
                return known
            log.exception("mp_shop order_review uid=%s oid=%s", uid, oid)
            return _owner_reason.response(e)
        return _json_resp({"ok": True, "review": r})

    # ── Поставщик ───────────────────────────────────────────────────────────
    async def stock_add(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = _id(request, "sid")
        s, p = await _owned_service(uid, sid) if sid is not None else (None, None)
        if not p:
            return _err("Не найдено", 404)
        d = await _body(request)
        try:
            res = await S.add_stock(pool, sid, p["id"], str(d.get("text") or ""), actor_id=uid)
        except Exception as e:
            known = _known(e)
            if known is not None:
                return known
            log.exception("mp_shop stock_add uid=%s sid=%s", uid, sid)
            return _owner_reason.response(e)
        return _json_resp({"ok": True, **res, "counts": await S.stock_counts(pool, sid)})

    async def stock_clear(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = _id(request, "sid")
        s, p = await _owned_service(uid, sid) if sid is not None else (None, None)
        if not p:
            return _err("Не найдено", 404)
        try:
            res = await S.clear_free_stock(pool, sid, p["id"], actor_id=uid)
        except Exception as exc:
            log.exception("mp_shop stock_clear uid=%s sid=%s", uid, sid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, **res, "counts": await S.stock_counts(pool, sid)})

    async def stock_view(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = _id(request, "sid")
        s, p = await _owned_service(uid, sid) if sid is not None else (None, None)
        if not p:
            return _err("Не найдено", 404)
        s["params_schema"] = S.norm_fields(S.as_json(s.get("params_schema")))
        return _json_resp({"service": s, "counts": await S.stock_counts(pool, sid)})

    async def delivery_mode(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        sid = _id(request, "sid")
        s, p = await _owned_service(uid, sid) if sid is not None else (None, None)
        if not p:
            return _err("Не найдено", 404)
        d = await _body(request)
        try:
            svc = await S.set_delivery_mode(pool, sid, p["id"], str(d.get("mode") or ""),
                                            actor_id=uid)
        except Exception as exc:
            log.exception("mp_shop delivery_mode uid=%s sid=%s", uid, sid)
            return _owner_reason.response(exc)
        if svc:
            svc["params_schema"] = S.norm_fields(S.as_json(svc.get("params_schema")))
        return _json_resp({"ok": True, "service": svc,
                           "counts": await S.stock_counts(pool, sid)})

    async def provider_shop(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _id(request, "pid")
        if pid is None or not await _owned_provider(uid, pid):
            return _err("Не найдено", 404)
        try:
            await S.release_due(pool)
            return _json_resp({"balance": await S.balance(pool, pid),
                               "payouts": await S.list_payouts(pool, provider_id=pid, limit=10),
                               "stats": await S.provider_stats(pool, pid),
                               "commission_bps": await S.commission_bps(pool)})
        except Exception as exc:
            log.exception("mp_shop provider_shop uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)

    async def payout_request(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        pid = _id(request, "pid")
        if pid is None or not await _owned_provider(uid, pid):
            return _err("Не найдено", 404)
        d = await _body(request)
        try:
            amount = _mp.to_cents(d.get("amount", "0"))
            row = await S.request_payout(pool, pid, amount, method=str(d.get("method") or ""),
                                         wallet=str(d.get("wallet") or ""), actor_id=uid)
        except Exception as e:
            known = _known(e)
            if known is not None:
                return known
            log.exception("mp_shop payout_request uid=%s pid=%s", uid, pid)
            return _owner_reason.response(e)
        from bot.utils.subscription import platform_alert_recipients
        for admin in await platform_alert_recipients(pool):
            await _tell(0, admin, f"💸 Заявка на выплату №{row['id']}: "
                                  f"{_mp.format_cents(row['amount_cents'])}. "
                                  "Мини-апп → «Услуги и поставщики» → «Модерация».")
        return _json_resp({"ok": True, "payout": row})

    # ── Администратор площадки ──────────────────────────────────────────────
    async def admin_shop(request):
        uid = _get_uid(request)
        if not _is_admin(uid):
            return await deny_admin(pool, request, uid, "marketplace")
        from services import platform_switches
        try:
            await S.release_due(pool)
            return _json_resp({
                "switches": platform_switches.view(shop=True),
                "settings": await S.settings_view(pool),
                "stars_per_usd": _stars_per_usd(),
                "disputes": await S.count_orders(pool, status="disputed"),
                "payouts": await S.list_payouts(pool, status="pending", limit=50),
            })
        except Exception as exc:
            log.exception("mp_shop admin_shop uid=%s", uid)
            return _owner_reason.response(exc)

    async def admin_shop_set(request):
        uid = _get_uid(request)
        if not _is_admin(uid):
            return await deny_admin(pool, request, uid, "marketplace")
        from services import platform_switches
        d = await _body(request)
        try:
            sw = d.get("switch")
            if isinstance(sw, dict):
                key = str(sw.get("key") or "")
                if key not in platform_switches.SHOP_KEYS:
                    return _err("Неизвестный переключатель", 400)
                await platform_switches.set_switch(pool, key, bool(sw.get("on")), uid)
            bps = d.get("commission_pct")
            await S.set_settings(
                pool,
                commission_bps_value=(None if bps in (None, "")
                                      else round(float(str(bps).replace(",", ".")) * 100)),
                hold_hours_value=(None if d.get("hold_hours") in (None, "")
                                  else int_field(d.get("hold_hours"), "Окно спора, часов")))
        except ValueError as e:
            return _err(str(e) or "Неверное значение", 400)
        except Exception as exc:
            log.exception("mp_shop admin_shop_set uid=%s", uid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "switches": platform_switches.view(shop=True),
                           "settings": await S.settings_view(pool)})

    async def admin_payout(request):
        uid = _get_uid(request)
        if not _is_admin(uid):
            return await deny_admin(pool, request, uid, "marketplace")
        xid = _id(request, "xid")
        if xid is None:
            return _err("Неверный идентификатор", 400)
        d = await _body(request)
        try:
            row = await S.set_payout_status(pool, xid, str(d.get("status") or ""), by=uid,
                                            note=str(d.get("note") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("mp_shop admin_payout uid=%s xid=%s", uid, xid)
            return _owner_reason.response(exc)
        if not row:
            return _err("Заявка не найдена или уже обработана", 404)
        owner = await pool.fetchval("SELECT owner_id FROM mp_providers WHERE id=$1",
                                    row["provider_id"])
        if owner:
            word = "проведена" if row["status"] == "paid" else "отклонена"
            await _tell(0, owner, f"💸 Заявка на выплату №{xid} {word}."
                                  + (f"\n{html.escape(row['admin_note'])}" if row["admin_note"] else ""))
        return _json_resp({"ok": True, "payout": row})


    app.router.add_get("/api/miniapp/mp/item/{sid}", service_page)
    app.router.add_post("/api/miniapp/mp/checkout", checkout)
    app.router.add_post("/api/miniapp/mp/cart", cart_view)
    app.router.add_get("/api/miniapp/mp/home", home)
    app.router.add_get("/api/miniapp/mp/me", me)
    app.router.add_get("/api/miniapp/mp/favorites", favorites_list)
    app.router.add_post("/api/miniapp/mp/favorite/{sid}", favorite_toggle)
    app.router.add_get("/api/miniapp/mp/shop/{pid}", provider_public)
    app.router.add_get("/api/miniapp/mp/orders", orders_list)
    app.router.add_get("/api/miniapp/mp/order/{oid}", order_detail)
    app.router.add_post("/api/miniapp/mp/order/{oid}/action", order_action)
    app.router.add_post("/api/miniapp/mp/order/{oid}/message", order_message)
    app.router.add_post("/api/miniapp/mp/order/{oid}/review", order_review)
    app.router.add_get("/api/miniapp/mp/service/{sid}/stock", stock_view)
    app.router.add_post("/api/miniapp/mp/service/{sid}/stock", stock_add)
    app.router.add_post("/api/miniapp/mp/service/{sid}/stock/clear", stock_clear)
    app.router.add_post("/api/miniapp/mp/service/{sid}/delivery", delivery_mode)
    app.router.add_get("/api/miniapp/mp/provider/{pid}/shop", provider_shop)
    app.router.add_post("/api/miniapp/mp/provider/{pid}/payout", payout_request)
    app.router.add_get("/api/miniapp/mp/admin/shop", admin_shop)
    app.router.add_post("/api/miniapp/mp/admin/shop", admin_shop_set)
    app.router.add_post("/api/miniapp/mp/admin/payout/{xid}", admin_payout)

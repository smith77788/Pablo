"""Менеджер по продажам — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 24 маршрута `/api/miniapp/sales/*` и
25 функций — персона бота-продавца, её товары, база знаний (FAQ), эталонные
примеры ответов, способы доставки, промокоды и заказы.

Весь скоуп владельца здесь держится на `_sp_owned`: персона читается по id из
пути и отдаётся только своему владельцу, а всё, что к ней цепляется (товар,
FAQ, пример, доставка, промокод), проверяется ЧЕРЕЗ персону — иначе чужой
владелец мог бы подвесить свой ответ к чужому боту-продавцу, и тот отвечал бы
им покупателям. Удаления и правки дополнительно скоупятся по owner_id уже в
`services/bot_sales_persona.py`, то есть защита стоит в два слоя.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты менеджера по продажам на приложении мини-аппа."""
    from services import bot_sales_persona as _bsp
    from services import provider_marketplace as _mp
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _is_admin, _json_resp, _list_limit,
        _list_offset, _owner_ru, _safe_fetchrow,
        int_field, log,
    )
    from services.security import validate_string

    def _with_photo_urls(products):
        """У каждого товара — photo_url: то фото, что видит покупатель, или ''."""
        from services import sales_photos
        base = sales_photos.server_base()
        return [{**p, "photo_url": sales_photos.buyer_url(p, base)} for p in products or []]

    def _with_platform(uid, out):
        """Администратору платформы — ещё и общие рубильники (больше нигде их нет)."""
        if out is not None and _is_admin(uid):
            from services import platform_switches
            out["platform"] = platform_switches.view()
        return out

    async def _sp_owned(uid, pid):
        p = await _bsp.get_persona(pool, pid)
        return p if (p and int(p["owner_id"]) == int(uid)) else None

    async def sp_list(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # Аккаунты, которым можно назначить менеджера (services/account_sales):
        # форма показывает их рядом с ботами.
        from services import account_sales as _acs
        try:
            accounts = await _acs.accounts_for_owner(pool, uid)
        except Exception:
            log.warning("sp_list: аккаунты для менеджера не прочитаны uid=%s", uid)
            accounts = []
        return _json_resp({"personas": await _bsp.list_personas(pool, uid),
                           "accounts": accounts})

    async def sp_create(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            d = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        try:
            name = d.pop("name", "")
            # Мастер запуска (spWiz) создаёт точку черновиком: компания, валюта
            # и is_active=false, пока владелец не прошёл проверку.
            if "company_name" in d:
                d["company_name"] = str(d["company_name"] or "").strip()
            if "currency" in d:
                d["currency"] = str(d["currency"] or "").strip().upper()[:3] or "UAH"
            if "is_active" in d:
                d["is_active"] = bool(d["is_active"])
            p = await _bsp.create_persona(pool, uid, name, **d)
            return _json_resp({"ok": True, "persona": p})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_create uid=%s", uid)
            return _owner_reason.response(exc)

    async def sp_detail(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        p = await _sp_owned(uid, pid)
        if not p:
            return _err("Не найдено", 404)
        from services import persona_targets
        return _json_resp({"persona": p,
                           "targets": await persona_targets.targets(pool, pid),
                           "products": _with_photo_urls(await _bsp.list_products(pool, pid)),
                           "faqs": await _bsp.list_faq(pool, pid),
                           "examples": await _bsp.list_examples(pool, pid),
                           "delivery": await _bsp.list_delivery(pool, pid),
                           "promos": await _bsp.list_promos(pool, pid)})

    async def sp_update(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not await _sp_owned(uid, pid):
            return _err("Не найдено", 404)
        try:
            return _json_resp({"ok": True,
                               "persona": await _bsp.update_persona(pool, pid, uid, **d)})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_update uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)

    async def sp_delete(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        return _json_resp({"ok": await _bsp.delete_persona(pool, pid, uid)})

    async def sp_assign(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
            if d.get("account_id") is not None:
                return await _sp_assign_account(uid, pid, d)
            bot_id = int(d["bot_id"])
        except Exception:
            return _err("Неверный запрос", 400)
        # бот должен принадлежать пользователю (added_by)
        own = await pool.fetchval(
            "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2", bot_id, uid)
        if not own:
            return _err("бот не найден или не ваш", 403)
        if not await _sp_owned(uid, pid):
            return _err("Не найдено", 404)
        r = await _bsp.assign_to_bot(pool, pid, uid, bot_id)
        return _json_resp({"ok": bool(r), "persona": r})

    async def _sp_assign_account(uid, pid, d):
        """Назначить менеджера подключённому аккаунту: он отвечает в личных
        сообщениях аккаунта и/или в выбранных чатах (services/account_sales)."""
        from services import account_sales as _acs
        try:
            account_id = int(d["account_id"])
        except (KeyError, TypeError, ValueError):
            return _err("Неверный аккаунт", 400)
        if not await _sp_owned(uid, pid):
            return _err("Не найдено", 404)
        scope = {k: d[k] for k in ("account_all_dms", "account_skip_contacts",
                                   "account_chats") if k in d}
        try:
            if "account_chats" in scope:
                scope["account_chats"] = _acs.parse_chat_refs(scope["account_chats"])
            r = await _bsp.assign_to_account(pool, pid, uid, account_id, **scope)
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_assign_account uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)
        if not r:
            return _err("Аккаунт не найден, выключен или без сессии", 403)
        _acs.forget_account(account_id)
        return _json_resp({"ok": True, "persona": r})

    async def sp_product_add(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        persona = await _sp_owned(uid, pid)
        if not persona:
            return _err("Не найдено", 404)
        try:
            price_cents = (int_field(d["price_cents"], "Цена")
                           if d.get("price_cents") is not None
                           else _mp.to_cents(d.get("price", "0")))
            prod = await _bsp.add_product(
                pool, pid, uid, d.get("name", ""), description=d.get("description", ""),
                sku=d.get("sku", ""), price_cents=price_cents,
                # Форма товара валюту не шлёт: прайс — в валюте менеджера.
                currency=_bsp.catalog_currency(persona), in_stock=bool(d.get("in_stock", True)),
                min_qty=int_field(d.get("min_qty"), "Минимальное количество", default=1),
                unit=d.get("unit", "шт") or "шт",
                stock_qty=d.get("stock_qty"), related_skus=d.get("related_skus", "") or "",
                variants=d.get("variants") or [],
                attributes=d.get("attributes") or {})
            return _json_resp({"ok": True, "product": prod})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_product_add uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)

    async def sp_product_update(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            prid = int(request.match_info["prid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            if d.get("price") is not None and d.get("price_cents") is None:
                d["price_cents"] = _mp.to_cents(d.pop("price"))
            if "photo" in d:
                # Фото товара — ссылка https в attributes.photo (services/sales_photos).
                from services import sales_photos
                raw = str(d.pop("photo") or "").strip()
                url = sales_photos.clean_url(raw)
                if raw and not url:
                    return _err("Ссылка на фото должна начинаться с https://", 400)
                attrs = await pool.fetchval(
                    "SELECT attributes FROM bot_sales_products WHERE id=$1 AND owner_id=$2",
                    prid, uid)
                if isinstance(attrs, str):
                    import json as _json
                    attrs = _json.loads(attrs or "{}")
                attrs = dict(attrs or {})
                attrs["photo"] = url
                d["attributes"] = attrs
            r = await _bsp.update_product(pool, prid, uid, **d)
            if not r:
                return _err("Не найдено", 404)
            return _json_resp({"ok": True, "product": r})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_product_update uid=%s prid=%s", uid, prid)
            return _owner_reason.response(exc)

    async def sp_product_photo(request):
        """Фото товара с устройства: multipart, поле file (services/sales_photos)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            prid = int(request.match_info["prid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        from services import sales_photos
        from services.mini_app_api import read_upload
        try:
            reader = await request.multipart()
            data = b""
            async for part in reader:
                if part.name == "file":
                    data = await read_upload(part, sales_photos.MAX_UPLOAD)
                    break
        except ValueError:
            return _err("Фото больше 5 МБ", 413)
        except Exception:
            return _err("Неверный запрос", 400)
        if not data:
            return _err("Файл не пришёл", 400)
        try:
            why = await sales_photos.save_upload(pool, prid, uid, data)
        except Exception as exc:
            log.exception("sp_product_photo uid=%s prid=%s", uid, prid)
            return _owner_reason.response(exc)
        if why:
            return _err(why, 404 if why == "Товар не найден" else 400)
        return _json_resp({"ok": True, "photo_url": sales_photos.buyer_url(
            {"id": prid, "attributes": {"photo": sales_photos.UPLOADED, "photo_v": sales_photos.version_of(data)}},
            sales_photos.server_base())})

    async def sales_photo_public(request):
        """GET /media/p/{prid}/{sig}: фото товара для покупателя, без входа."""
        from services import sales_photos
        try:
            prid = int(request.match_info["prid"])
        except (KeyError, ValueError):
            return web.Response(status=404, text="not found")
        got = await sales_photos.load_public(pool, prid, request.match_info.get("sig", ""))
        if not got:
            return web.Response(status=404, text="not found")
        mime, data = got
        return web.Response(body=data, headers={
            "Content-Type": mime,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Content-Disposition": "inline",
            "Cache-Control": "public, max-age=300",
            "Referrer-Policy": "no-referrer",
        })

    async def sp_product_delete(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            prid = int(request.match_info["prid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        return _json_resp({"ok": await _bsp.delete_product(pool, prid, uid)})

    async def sp_test(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        p = await _sp_owned(uid, pid)
        if not p:
            return _err("Не найдено", 404)
        products = await _bsp.list_products(pool, pid, active_only=True)
        return _json_resp(await _bsp.diagnose_generation(p, products))

    async def sp_stats(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        if not await _sp_owned(uid, pid):
            return _err("Не найдено", 404)
        from services import sales_funnel
        return _json_resp({"stats": await _bsp.persona_stats(pool, pid, uid),
                           "funnel": await sales_funnel.funnel(pool, pid, uid)})

    async def sp_chat(request):
        """Песочница: владелец тестирует бота, история — на клиенте."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        p = await _sp_owned(uid, pid)
        if not p:
            return _err("Не найдено", 404)
        text = (d.get("text") or "").strip()
        if not text:
            return _err("пустое сообщение", 400)
        try:
            # Тот же ход, что у живого клиента, и объяснение под ответом (services/sales_why).
            from services import sales_why
            res = await sales_why.explain(pool, p, text, d.get("history") or [])
            return _json_resp({"ok": True, "reply": res["reply"], "why": res["why"]})
        except Exception as exc:
            # Тест-чат может содержать приватную переписку и базу знаний.
            # Классификатор возвращает фиксированную причину по типу ошибки;
            # исходное исключение, traceback и идентификаторы в журнал не идут.
            try:
                reason = _owner_reason.classify(exc)
            except Exception:
                reason = _owner_reason.Reason(500, _owner_reason.GENERIC, "error")
            log.error("sp_chat failed code=%s status=%d", reason.code, reason.status)
            return _json_resp({"error": _owner_ru(reason.message, quiet=True), "code": reason.code}, reason.status)

    async def sp_faq_add(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not await _sp_owned(uid, pid):
            return _err("Не найдено", 404)
        try:
            faq = await _bsp.add_faq(
                pool, pid, uid, d.get("question", ""), d.get("answer", ""),
                keywords=d.get("keywords", "") or "",
                priority=int_field(d.get("priority"), "Приоритет", default=0))
            return _json_resp({"ok": True, "faq": faq})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_faq_add uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)

    async def sp_faq_update(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            fid = int(request.match_info["fid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        r = await _bsp.update_faq(pool, fid, uid, **d)
        if not r:
            return _err("Не найдено", 404)
        return _json_resp({"ok": True, "faq": r})

    async def sp_faq_delete(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            fid = int(request.match_info["fid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        return _json_resp({"ok": await _bsp.delete_faq(pool, fid, uid)})

    async def sp_example_add(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not await _sp_owned(uid, pid):
            return _err("Не найдено", 404)
        try:
            ex = await _bsp.add_example(
                pool, pid, uid, d.get("user_msg", ""), d.get("assistant_msg", ""),
                ord=int_field(d.get("ord"), "Порядок", default=0))
            return _json_resp({"ok": True, "example": ex})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_example_add uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)

    async def sp_example_delete(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eid = int(request.match_info["eid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        return _json_resp({"ok": await _bsp.delete_example(pool, eid, uid)})

    async def sp_delivery_add(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not await _sp_owned(uid, pid):
            return _err("Не найдено", 404)
        try:
            price_cents = (int_field(d["price_cents"], "Стоимость доставки")
                           if d.get("price_cents") is not None
                           else _mp.to_cents(d.get("price", "0")))
            r = await _bsp.add_delivery(
                pool, pid, uid, d.get("name", ""), price_cents=price_cents,
                eta=d.get("eta", "") or "", zones=d.get("zones", "") or "")
            return _json_resp({"ok": True, "delivery": r})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_delivery_add uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)

    async def sp_delivery_update(request):
        """Правка способа доставки. Раньше его можно было только удалить и
        завести заново: поднял цену — набирай название, срок и зоны снова.
        Движок правку умел (`update_delivery`), ручки к нему не было, то есть
        механизм был исправен и не выполнялся ни разу."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            did = int(request.match_info["did"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            if d.get("price") is not None and d.get("price_cents") is None:
                d["price_cents"] = _mp.to_cents(d.pop("price"))
            r = await _bsp.update_delivery(pool, did, uid, **d)
            if not r:
                return _err("Не найдено", 404)
            return _json_resp({"ok": True, "delivery": r})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_delivery_update uid=%s did=%s", uid, did)
            return _owner_reason.response(exc, fallback="Не удалось сохранить доставку")

    async def sp_delivery_delete(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            did = int(request.match_info["did"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        return _json_resp({"ok": await _bsp.delete_delivery(pool, did, uid)})

    async def sp_promo_add(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not await _sp_owned(uid, pid):
            return _err("Не найдено", 404)
        try:
            min_total = (int_field(d["min_total_cents"], "Минимальная сумма заказа")
                         if d.get("min_total_cents") is not None
                         else _mp.to_cents(d.get("min_total", "0")))
            r = await _bsp.add_promo(
                pool, pid, uid, d.get("code", ""),
                int_field(d.get("percent"), "Процент скидки", default=0),
                min_total_cents=min_total)
            return _json_resp({"ok": True, "promo": r})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_promo_add uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)

    async def sp_promo_update(request):
        """Правка промокода: процент и минимальная сумма заказа.

        Удаление промокода гасит его СРАЗУ (о чём честно предупреждает экран),
        поэтому «удалить и завести заново» ради смены процента — это окно, в
        котором клиент получает отказ по живому коду.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            prid = int(request.match_info["prid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            if d.get("min_total") is not None and d.get("min_total_cents") is None:
                d["min_total_cents"] = _mp.to_cents(d.pop("min_total"))
            if d.get("percent") is not None:
                d["percent"] = int_field(d.get("percent"), "Процент скидки", default=0)
            r = await _bsp.update_promo(pool, prid, uid, **d)
            if not r:
                return _err("Не найдено", 404)
            return _json_resp({"ok": True, "promo": r})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sp_promo_update uid=%s prid=%s", uid, prid)
            return _owner_reason.response(exc, fallback="Не удалось сохранить акцию")

    async def sp_promo_delete(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            prid = int(request.match_info["prid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        return _json_resp({"ok": await _bsp.delete_promo(pool, prid, uid)})

    async def sp_orders(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = request.query
        bid = None
        if "bot_id" in q:
            # Отсутствие фильтра и неверный фильтр — разные запросы.
            # Отрицательный ключ принадлежит подключённому аккаунту.
            raw = q["bot_id"]
            digits = raw.removeprefix("-")
            if (sum(key == "bot_id" for key, _ in q.items()) != 1 or not digits.isascii()
                    or not digits.isdecimal() or len(digits) > 19):
                return _err("Неверный источник заказов", 400)
            bid = int(raw)
            if not -(2 ** 63) <= bid < 2 ** 63:
                return _err("Неверный источник заказов", 400)
        _st = q.get("status") or None
        lim = _list_limit(request, 100, 500)
        off = _list_offset(request)
        if _st is not None and _st not in _bsp.ORDER_STATUSES:
            return _err("Неизвестное состояние заказа", 400)
        # Поиск идёт в ТЕ ЖЕ условия, что список, итог и суммы: иначе «показано
        # 3 из 128» под найденной тройкой, а деньги под ней — от всех ста
        # двадцати восьми (тот же разрыв «вижу одно — считаю другое»).
        _q = validate_string(q.get("q"), max_len=64, required=False) or ""
        orders = await _bsp.list_orders(pool, uid, bot_id=bid, status=_st,
                                        search=_q, limit=lim, offset=off)
        total = await _bsp.count_orders(pool, uid, bot_id=bid, status=_st,
                                        search=_q)
        # Подпись состояния — С СЕРВЕРА: своя копия словаря на экране печатала
        # машинное слово всему, чего в ней не было.
        for o in orders:
            o["status_ru"] = _bsp.order_status_ru(o.get("status"))
        # Напоминание об оплате уже уходило сегодня? Строка без этой отметки
        # выглядела как нетронутая, владелец жал ещё раз и узнавал об отказе
        # только после тапа — то есть продукт делал вид, что действие доступно.
        try:
            from database import db as _db_rem
            from services import sales_orders as _so_rem

            _keys = {f"pay_remind:{int(o['id'])}": int(o["id"]) for o in orders
                     if o.get("id") is not None}
            _seen = await _db_rem.notify_dedup_seen(
                pool, uid, list(_keys), _so_rem.REMIND_EVERY_S)
            if _seen is None:
                for o in orders:
                    o["remind_unknown"] = True
            elif _seen:
                _by_id = {_keys[k]: v for k, v in _seen.items() if k in _keys}
                for o in orders:
                    _when = _by_id.get(int(o["id"])) if o.get("id") is not None else None
                    if _when is not None:
                        o["reminded_at"] = _when.isoformat()
        except Exception:
            for o in orders:
                o["remind_unknown"] = True
            log.warning("sp_orders: отметки напоминаний не прочитаны", exc_info=True)
        return _json_resp({"orders": orders, "total": total, "q": _q,
                           "status_counts": await _bsp.order_status_counts(
                               pool, uid, bot_id=bid, search=_q),
                           "sums": await _bsp.order_totals(
                               pool, uid, bot_id=bid, status=_st, search=_q),
                           "statuses": _bsp.ORDER_STATUSES,
                           "page": {"limit": lim, "offset": off,
                                    "has_more": off + len(orders) < total}})

    async def sp_order_payment_reminder(request):
        """Одно напоминание об оплате по выставленному и неоплаченному счёту.

        Напоминание уходит ЧЕЛОВЕКУ, поэтому у двери три предохранителя: счёт
        должен существовать и быть неоплаченным, заказ — принадлежать
        владельцу, и чаще одного раза в сутки напоминание не уходит. Иначе
        один двойной тап превращает напоминание в давление.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            oid = int(request.match_info["oid"])
        except (KeyError, ValueError):
            return _err("Неверный запрос", 400)
        row = await _safe_fetchrow(
            pool,
            "SELECT id, owner_id, bot_id, customer_chat_id, status, total_cents, "
            "currency, invoice_amount, invoice_currency, invoice_sent_at, paid_at "
            "FROM bot_sales_orders WHERE id=$1 AND owner_id=$2", oid, uid)
        if not row:
            return _err("Заказ не найден", 404)
        order = dict(row)
        from services import sales_orders
        if not sales_orders.payment_reminder_text(order):
            return _err("Напоминать не о чем: счёт не выставлен, уже оплачен "
                        "или заказ закрыт", 409)
        from database import db
        key = f"pay_remind:{oid}"
        try:
            claimed = await db.notify_dedup_ok(pool, uid, key, sales_orders.REMIND_EVERY_S,
                                              fail_closed=True)
        except Exception:
            log.warning("sp_order_payment_reminder: не подтверждена отметка uid=%d oid=%d", uid, oid)
            return _err("Защита от повтора недоступна. Отправка не началась.", 503)
        if not claimed:
            return _err("По этому счёту пока действует защита от повтора", 429)
        try:
            import aiohttp as _aio
            async with _aio.ClientSession() as _http:
                sent = bool(await sales_orders.remind_payment(pool, _http, order))
        except sales_orders.PaymentReminderDeferred:
            return _err("Telegram запросил паузу; отметка сохранена, повтор недоступен.", 429)
        except Exception:
            log.warning("sp_order_payment_reminder: нет квитанции uid=%d oid=%d", uid, oid)
            # Unknown is not a proven rejection. Keep the existing day claim.
            # 409, не 502: шлюзовой статус фронт заменяет общей фразой и повторяет
            # чтение, а здесь человек должен прочитать, что повтор недоступен.
            return _err("Результат отправки не подтверждён. Защита от повтора сохранена в текущем суточном окне.", 409)
        if not sent:
            # Отметку снимаем: неотправленное напоминание не должно занимать
            # сутки молчания.
            try:
                await db.notify_dedup_forget(pool, uid, key)
            except Exception:
                log.warning("sp_order_payment_reminder: отметка не снята oid=%d", oid)
            return _err("Бот не смог написать покупателю — проверьте, что бот "
                        "подключён и покупатель его не заблокировал", 502)
        return _json_resp({"ok": True, "sent": True})


    # Потолок на один тап. Напоминания уходят ЖИВЫМ людям, и сотня сообщений
    # с одного нажатия — это уже не напоминание, а рассылка. Остальные уйдут
    # следующим тапом, и экран скажет, сколько осталось.
    _REMIND_BATCH = 50

    def _reminders_halted(sent: int, failed: int, rest: str, status: int) -> web.Response:
        # Пачка напоминаний остановлена посередине. Текст собран из счётчиков и
        # русских фраз этого файла, не из исключения; счётчики уходят и полями.
        return _json_resp({"error": f"Подтверждено отправок: {sent}. Отказов: {failed}. {rest}",
                           "sent": sent, "failed": failed}, status=status)

    async def sp_payment_reminders(request):
        """Напомнить об оплате сразу по всем забытым счетам.

        GET/HEAD — только посмотреть: сколько счетов ждёт, на скольких
        действует защита от повтора, сколько можно предложить к отправке.
        reminded_today — прежнее имя счётчика отметок, не факт отправки;
        protected_today — его точное значение. POST — отправить.

        Те же предохранители, что у одиночного напоминания, на каждом заказе:
        счёт выставлен и не оплачен, заказ принадлежит владельцу, чаще раза в
        сутки одному человеку не пишем. Реестр отказов здесь НЕ смотрим: это
        не рассылка, а счёт по собственному заказу человека, и молчать о нём —
        значит потерять деньги обеим сторонам.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # aiohttp add_get also registers HEAD. Only an explicit POST may
        # cross the delivery boundary; safe methods are read-only.
        if request.method not in ("GET", "HEAD", "POST"):
            raise web.HTTPMethodNotAllowed(request.method, ("GET", "HEAD", "POST"))
        from database import db

        from services import sales_orders
        from services import unpaid_invoices as _ui
        rows = await _ui.unpaid_rows(pool, uid, limit=_REMIND_BATCH * 4)
        if rows is None:
            return _err("Не удалось прочитать счета — попробуйте позже", 503)
        due = [o for o in rows if sales_orders.payment_reminder_text(o)]
        fresh, recent = [], 0
        for o in due:
            key = f"pay_remind:{o['id']}"
            try:
                already_claimed = await db.notify_dedup_peek(
                    pool, uid, key, sales_orders.REMIND_EVERY_S, fail_closed=True)
            except Exception:
                log.warning("sp_payment_reminders: отметка не прочитана uid=%d", uid)
                return _err("Не удалось проверить защиту от повтора. Отправка не началась.", 503)
            if already_claimed:
                recent += 1
            else:
                fresh.append(o)
        batch = fresh[:_REMIND_BATCH]
        if request.method != "POST":
            return _json_resp({"ok": True, "waiting": len(due),
                               "protected_today": recent, "reminded_today": recent,
                               "will_send": len(batch),
                               "left": max(0, len(fresh) - len(batch))})
        if not batch:
            return _err(
                "По этим счетам пока действует защита от повтора"
                if recent else "Счетов без оплаты нет", 409)
        sent = failed = 0
        import aiohttp as _aio
        async with _aio.ClientSession() as _http:
            for idx, o in enumerate(batch):
                key = f"pay_remind:{o['id']}"
                try:
                    claimed = await db.notify_dedup_ok(pool, uid, key,
                                                      sales_orders.REMIND_EVERY_S, fail_closed=True)
                except Exception:
                    log.warning("sp_payment_reminders: не подтверждена отметка uid=%d", uid)
                    return _reminders_halted(
                        sent, failed, f"Защита от повтора недоступна; не начинали: {len(fresh) - idx}.", 503)
                if not claimed:
                    recent += 1
                    continue
                try:
                    ok = bool(await sales_orders.remind_payment(pool, _http, o))
                except sales_orders.PaymentReminderDeferred:
                    return _reminders_halted(
                        sent, failed, f"Telegram запросил паузу; остальные не начинали: {len(fresh) - idx - 1}.", 429)
                except Exception:
                    log.warning("sp_payment_reminders: нет квитанции uid=%d oid=%s", uid, o["id"])
                    return _reminders_halted(
                        sent, failed,
                        "Одна отправка не подтверждена; защита от повтора сохранена на текущее суточное окно. "
                        f"Остальные не начинали: {len(fresh) - idx - 1}.", 409)
                if ok:
                    sent += 1
                else:
                    failed += 1
                    # Неотправленное напоминание не должно занимать сутки.
                    try:
                        await db.notify_dedup_forget(pool, uid, key)
                    except Exception:
                        log.warning("sp_payment_reminders: отметка не снята oid=%s",
                                    o["id"])
        return _json_resp({"ok": True, "sent": sent, "failed": failed,
                           "protected_today": recent, "reminded_today": recent,
                           "left": max(0, len(fresh) - len(batch))})

    async def sp_order_update(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            oid = int(request.match_info["oid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(d, dict):
            return _err("Неверный запрос", 400)
        # Экран правит ровно две вещи: состояние заказа и заметку к нему.
        # Остальные поля (сумма, состав, скидка) — это то, о чём договорился
        # бот с покупателем; правка их отсюда сделала бы заказ и переписку
        # разными документами. Раньше тело запроса уходило в движок целиком,
        # то есть дверь принимала любое поле его белого списка и обещала
        # больше, чем экран умеет показать.
        fields: dict = {}
        if "status" in d:
            st = validate_string(d.get("status"), max_len=32)
            if st not in _bsp.ORDER_STATUSES:
                return _err("Неизвестное состояние заказа", 400)
            fields["status"] = st
        if "note" in d:
            fields["note"] = validate_string(d.get("note"), max_len=500,
                                             required=False) or ""
        if not fields:
            return _err("Нечего менять: передайте состояние или заметку", 400)
        # Состояние ДО правки: сообщение клиенту уходит только на смену, иначе
        # повторное сохранение заметки слало бы ему то же самое второй раз.
        before = await pool.fetchval(
            "SELECT status FROM bot_sales_orders WHERE id=$1 AND owner_id=$2", oid, uid)
        r = await _bsp.update_order(pool, oid, uid, **fields)
        if not r:
            return _err("Заказ не найден", 404)
        r["status_ru"] = _bsp.order_status_ru(r.get("status"))
        # Новый статус (в пути, выполнен, отменён) клиент узнаёт от бота.
        from services import sales_orders
        notified = False
        if r.get("status") != before and r.get("status") in sales_orders.STAFF_STATUSES:
            import aiohttp as _aio
            async with _aio.ClientSession() as _http:
                notified = bool(await sales_orders.notify_customer(pool, _http, r))
        # Доска заказов говорит «клиент получил сообщение» только по этому флагу.
        return _json_resp({"ok": True, "order": r, "customer_notified": notified})

    # ── Качество ответов ИИ: журнал, оценка владельца, сводка и расход ──────
    from services import ai_gateway as _gw
    from services import ai_quality as _aq

    async def ai_journal(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        only = request.rel_url.query.get("only") or None
        if only not in (None, "bad", "guard"):
            return _err("Фильтр журнала: bad, guard или без фильтра", 400)
        page = await _aq.list_replies(pool, uid, limit=_list_limit(request, 30, 100),
                                      offset=_list_offset(request), only=only)
        # Итог и остаток — в ответе явно: экран пишет «Показать ещё · N из M».
        return _json_resp({"items": page["items"], "total": page["total"],
                           "offset": page["offset"], "remaining": page["remaining"]})

    async def ai_journal_rate(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rid = int(request.match_info["rid"])
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        rating = d.get("rating") if isinstance(d, dict) else "нет"
        if rating not in (1, -1, None):
            return _err("Оценка: 1 — хорошо, -1 — плохо, пусто — снять", 400)
        if not await _aq.rate_reply(pool, uid, rid, rating):
            return _err("Не найдено", 404)
        return _json_resp({"ok": True, "id": rid, "rating": rating})

    async def ai_quality(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = int(request.rel_url.query.get("days") or 7)
        except ValueError:
            return _err("Период в днях — целое число", 400)
        out = await _aq.summary(pool, uid, days=days)
        out["funnel"] = await _aq.sales_funnel(pool, uid, days=days)
        return _json_resp(out)

    async def ai_usage(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = int(request.rel_url.query.get("days") or 30)
        except ValueError:
            return _err("Период в днях — целое число", 400)
        rows = await _gw.owner_usage(pool, uid, days=days)
        for r in rows:
            r["day"] = r["day"].isoformat()
        # Дневной потолок по тарифу: сколько уже потрачено сегодня и сколько можно.
        _, cust = await _gw.check_limit(uid, _gw.TASK_CUSTOMER, pool=pool)
        _, other = await _gw.check_limit(uid, _gw.TASK_ASSISTANT, pool=pool)
        return _json_resp({"days": rows, "plan": _gw.plan_label(cust.get("plan") or other.get("plan") or ""),
                           "today": {"customer": {"used": cust.get("used"), "limit": cust.get("limit")},
                                     "other": {"used": other.get("used"), "limit": other.get("limit")}}})

    app.router.add_get("/api/miniapp/sales/ai-journal", ai_journal)
    app.router.add_post("/api/miniapp/sales/ai-journal/{rid}/rate", ai_journal_rate)
    app.router.add_get("/api/miniapp/sales/ai-quality", ai_quality)
    app.router.add_get("/api/miniapp/sales/ai-usage", ai_usage)
    async def autopilot_get(request):
        """«Сделки на автопилоте»: переключатели, цифры, адрес представителя."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_autopilot
        return _json_resp(_with_platform(uid, await sales_autopilot.state(pool, uid)))

    async def autopilot_set(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_autopilot
        try:
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            if (d or {}).get("field"):
                return _json_resp(_with_platform(uid, await sales_autopilot.set_field(
                    pool, uid, str(d["field"]), d.get("value"))))
            return _json_resp(_with_platform(uid, await sales_autopilot.set_switch(
                pool, uid, str((d or {}).get("key") or ""), bool((d or {}).get("on")))))
        except ValueError as e:
            return _err(str(e), 400)

    async def platform_switch(request):
        """Общий рубильник функции, которая пишет клиентам. Только админ платформы."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services.mini_app_api import deny_admin
        if not _is_admin(uid):
            return await deny_admin(pool, request, uid, "platform_switches")
        from services import platform_switches
        try:
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            return _json_resp({"platform": await platform_switches.set_switch(
                pool, str((d or {}).get("key") or ""), bool((d or {}).get("on")), uid)})
        except ValueError as e:
            return _err(str(e), 400)

    async def agent_create(request):
        """Адрес представителя из мини-аппа: имя, чем занимаетесь, что можно, согласие."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_autopilot
        try:
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        d = d or {}
        try:
            return _json_resp({"addresses": await sales_autopilot.create_agent(
                pool, uid, name=str(d.get("name") or ""), about=str(d.get("about") or ""),
                preset=str(d.get("preset") or "collect"),
                purposes=[str(p) for p in (d.get("purposes") or [])][:8])})
        except ValueError as e:
            return _err(str(e), 400)

    async def agent_pause(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_autopilot
        from services.mini_app_api import int_field
        try:
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            aid = int_field(request.match_info["aid"], "Адрес", min_val=1)
            return _json_resp({"addresses": await sales_autopilot.pause_agent(
                pool, uid, aid, bool((d or {}).get("paused")))})
        except ValueError as e:
            return _err(str(e), 400)

    async def agent_host_add(request):
        """Администратор: сделать своего бота хозяином адресов (как /agent_hosts)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_autopilot
        from services.mini_app_api import int_field
        try:
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            bot_id = int_field((d or {}).get("bot_id"), "Бот", min_val=1)
            return _json_resp({"agent_hosts": await sales_autopilot.make_host(pool, uid, bot_id)})
        except ValueError as e:
            return _err(str(e), 400)

    app.router.add_post("/api/miniapp/sales/agent-hosts", agent_host_add)
    app.router.add_post("/api/miniapp/sales/agent-address", agent_create)
    app.router.add_post("/api/miniapp/sales/agent-address/{aid}/pause", agent_pause)
    app.router.add_get("/api/miniapp/sales/autopilot", autopilot_get)
    app.router.add_post("/api/miniapp/sales/autopilot", autopilot_set)
    app.router.add_post("/api/miniapp/sales/platform-switch", platform_switch)
    app.router.add_get("/api/miniapp/sales/personas", sp_list)
    app.router.add_post("/api/miniapp/sales/persona", sp_create)
    app.router.add_get("/api/miniapp/sales/persona/{pid}", sp_detail)
    app.router.add_patch("/api/miniapp/sales/persona/{pid}", sp_update)
    app.router.add_delete("/api/miniapp/sales/persona/{pid}", sp_delete)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/assign", sp_assign)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/product", sp_product_add)
    app.router.add_patch("/api/miniapp/sales/product/{prid}", sp_product_update)
    app.router.add_delete("/api/miniapp/sales/product/{prid}", sp_product_delete)
    app.router.add_post("/api/miniapp/sales/product/{prid}/photo", sp_product_photo)
    app.router.add_get("/media/p/{prid}/{sig}", sales_photo_public)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/test", sp_test)
    app.router.add_get("/api/miniapp/sales/persona/{pid}/stats", sp_stats)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/chat", sp_chat)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/faq", sp_faq_add)
    app.router.add_patch("/api/miniapp/sales/faq/{fid}", sp_faq_update)
    app.router.add_delete("/api/miniapp/sales/faq/{fid}", sp_faq_delete)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/example", sp_example_add)
    app.router.add_delete("/api/miniapp/sales/example/{eid}", sp_example_delete)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/delivery", sp_delivery_add)
    app.router.add_patch("/api/miniapp/sales/delivery/{did}", sp_delivery_update)
    app.router.add_delete("/api/miniapp/sales/delivery/{did}", sp_delivery_delete)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/promo", sp_promo_add)
    app.router.add_patch("/api/miniapp/sales/promo/{prid}", sp_promo_update)
    app.router.add_delete("/api/miniapp/sales/promo/{prid}", sp_promo_delete)
    app.router.add_get("/api/miniapp/sales/orders", sp_orders)
    app.router.add_patch("/api/miniapp/sales/order/{oid}", sp_order_update)
    app.router.add_post("/api/miniapp/sales/order/{oid}/payment_reminder",
                        sp_order_payment_reminder)
    app.router.add_get("/api/miniapp/sales/orders/payment_reminders",
                       sp_payment_reminders)
    app.router.add_post("/api/miniapp/sales/orders/payment_reminders",
                        sp_payment_reminders)
    # Быстрый запуск точки: прайс списком, копия точки, готовность, «О бизнесе».
    from services import mini_app_sales_setup
    mini_app_sales_setup.setup_routes(app, pool)
    # Сеть магазинов по городам Гео-сети: экран сети, подписи городов, посты со ссылкой.
    from services import mini_app_shop_network
    mini_app_shop_network.setup_routes(app, pool)
    from services import mini_app_sales_home
    mini_app_sales_home.setup_routes(app, pool)
    # «Сеть Infragram»: показ в поиске, открытая история, заявки-лиды.
    from services import mini_app_sales_network
    mini_app_sales_network.setup_routes(app, pool)
    from services import mini_app_sales_targets
    mini_app_sales_targets.setup_routes(app, pool)
    # Открытый адрес посредника сделки для ИИ-агентов покупателей.
    from services import deal_mediator_http
    deal_mediator_http.setup_routes(app, pool)

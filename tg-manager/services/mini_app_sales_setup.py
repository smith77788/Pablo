"""Быстрый запуск точки продаж — маршруты мини-аппа (services/sales_setup.py).

Каждый маршрут проверяет, что персона принадлежит владельцу запроса, и только
потом читает или пишет её прайс, базу знаний и настройки.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import bot_sales_persona as _bsp
    from services import sales_setup as _ss
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _owned(request):
        """(uid, persona, body) или web.Response с ошибкой."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            body = await request.json() if request.method != "GET" else {}
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        p = await _bsp.get_persona(pool, pid)
        if not p or int(p["owner_id"]) != int(uid):
            return _err("Не найдено", 404)
        return uid, p, body

    async def price_preview(request):
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        rows, bad = _ss.parse_price_list(str(d.get("text") or ""))
        diff = _ss.price_diff(rows, await _bsp.list_products(pool, p["id"]))
        return _json_resp({"rows": len(rows), "diff": diff, "skipped": bad[:50],
                           "currency": _bsp.catalog_currency(p)})

    async def price_apply(request):
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        try:
            res = await _ss.apply_price(pool, p, uid, str(d.get("text") or ""),
                                        hide_missing=bool(d.get("hide_missing")))
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales price_apply uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, **res, "skipped": res["skipped"][:50]})

    async def clone(request):
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        bot_id = d.get("bot_id")
        try:
            bot_id = int(bot_id) if bot_id not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            return _err("Неверный бот", 400)
        if bot_id and not await pool.fetchval(
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2", bot_id, uid):
            return _err("Этот бот не найден среди ваших", 404)
        try:
            new = await _ss.clone_persona(pool, uid, p["id"], str(d.get("name") or ""), bot_id)
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales clone uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)
        if not new:
            return _err("Не найдено", 404)
        return _json_resp({"ok": True, "persona": new})

    async def geo_deploy(request):
        """Копия точки в выбранные города Гео-сети (services/geo_shop_network.py).

        keys — ключи городов с экрана сети (нет ключа — все города с ботом без
        менеджера); currency — same или local; dry_run — только показать, что будет."""
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        from services import geo_shop_network as _gsn
        keys = d.get("keys")
        if keys is not None and (not isinstance(keys, list) or len(keys) > _gsn.MAX_CITIES
                                 or not all(isinstance(k, str) for k in keys)):
            return _err("Неверный список городов", 400)
        try:
            res = await _gsn.deploy_persona(
                pool, uid, p, keys=keys,
                reference_city=str(d.get("reference_city") or ""),
                currency_mode=str(d.get("currency") or "same"),
                dry_run=bool(d.get("dry_run")))
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales geo_deploy uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, **res})

    async def readiness(request):
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, _ = got
        try:
            items = await _ss.readiness(pool, p)
        except Exception as exc:
            log.exception("sales readiness uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)
        return _json_resp({"items": items,
                           "ready": all(i["ok"] is not False for i in items)})

    async def autofill(request):
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        text = str(d.get("text") or "")
        try:
            out = await _ss.autofill(uid, text)
        except _ss.AutofillError as e:
            # Не записываем исходный текст до отдельного применения.
            try:
                out = _ss.keep_own_words(text, e)
            except ValueError as invalid:
                return _err(str(invalid), 400)
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales autofill uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, **out})

    async def autofill_apply(request):
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        fields = {k: str(v) for k, v in (d.get("fields") or {}).items()
                  if k in _ss.AUTOFILL_FIELDS and str(v or "").strip()}
        try:
            if fields:
                await _bsp.update_persona(pool, p["id"], uid, **fields)
            added = 0
            for item in (d.get("faq") or [])[:20]:
                if isinstance(item, dict) and item.get("q") and item.get("a"):
                    await _bsp.add_faq(pool, p["id"], uid, str(item["q"])[:500],
                                       str(item["a"])[:1000])
                    added += 1
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales autofill_apply uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "fields": len(fields), "faq": added})

    async def niche(request):
        """Сценарий под нишу (services/sales_niche): пустые поля и примеры для мастера."""
        from services import sales_niche
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        try:
            return _json_resp({"ok": True, **await sales_niche.apply(pool, p, uid, str(d.get("niche") or ""))})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales niche uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)

    async def learn(request):
        """Ссылка на свой ресурс или конкурента → поля менеджера и кандидаты Куратору."""
        from services import sales_source as _src
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        try:
            url = _src.normalize(str(d.get("url") or ""))
            text = await _src.fetch(url)
            out = await _src.learn(pool, uid, p["id"], text, rival=bool(d.get("rival")))
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales learn uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, **out})

    async def learn_file(request):
        """Файл владельца: выгрузка переписки Telegram или текст о бизнесе."""
        from services import sales_source as _src
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, d = got
        try:
            out = await _src.learn_file(pool, uid, p["id"], str(d.get("name") or ""),
                                        str(d.get("content") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales learn file uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, **out})

    async def crash(request):
        """Краш-тест: экзамен менеджера на покупателях-тестировщиках."""
        from services import sales_crash as _crash
        got = await _owned(request)
        if isinstance(got, web.Response):
            return got
        uid, p, _d = got
        try:
            return _json_resp(await _crash.run(pool, p))
        except Exception as exc:
            log.exception("sales crash uid=%s pid=%s", uid, p["id"])
            return _owner_reason.response(exc)

    app.router.add_post("/api/miniapp/sales/persona/{pid}/price/preview", price_preview)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/crash", crash)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/learn", learn)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/learn/file", learn_file)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/price/apply", price_apply)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/clone", clone)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/geo_deploy", geo_deploy)
    app.router.add_get("/api/miniapp/sales/persona/{pid}/readiness", readiness)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/autofill", autofill)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/autofill/apply", autofill_apply)
    app.router.add_post("/api/miniapp/sales/persona/{pid}/niche", niche)

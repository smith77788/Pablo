"""CRM: файлы, QR и сайт — в мини-аппе, а не только в боте.

В боте эти вещи жили под сообщениями и командами: недельная сводка приходила
в понедельник, книга продаж — в начале месяца (с кнопками «Паспорт бизнеса» и
«Все данные CRM»), QR для кассы — по /qr, сайт из CRM — по /site. В мини-аппе
их не было вовсе. Здесь те же функции сервисов, что зовёт бот
(bot/handlers/crm_plan.py), — без своей логики подсчёта.

GET  /api/miniapp/crm/tools                 — состояние: переключатели, сайт, месяцы книги
POST /api/miniapp/crm/tools/toggle          — {key: weekly|mentor|unhappy|book|plan, on: bool}
GET  /api/miniapp/crm/tools/weekly          — недельная сводка сейчас (текст)
GET  /api/miniapp/crm/tools/plan            — утренний план на сегодня (текст)
GET  /api/miniapp/crm/tools/passport        — паспорт бизнеса (текст)
GET  /api/miniapp/crm/tools/qr              — QR для кассы: [{username, url, png (data URL)}]
POST /api/miniapp/crm/tools/site            — {published: bool}; превью и адрес
GET  /api/miniapp/crm/tools/book.csv        — ?month=YYYY-MM, книга продаж (по пропуску)
GET  /api/miniapp/crm/tools/passport.csv    — помесячная выручка (по пропуску)
GET  /api/miniapp/crm/tools/export.zip      — все данные CRM (по пропуску)
POST /api/miniapp/crm/tools/zero            — multipart, поле file: result.json экспорта Telegram (как файл боту)

Файлы скачиваются по `?ticket=` (services/mini_app_api._get_uid): ссылку
открывает внешний браузер, заголовка там нет. Всё собирается только по
бизнесу того, кто спросил (owner_id из сеанса).
"""
from __future__ import annotations

import base64
import html
import re
from datetime import date
from typing import Optional

from aiohttp import web

TOGGLES = ("weekly", "mentor", "unhappy", "book", "plan")
_TAG = re.compile(r"<[^>]+>")
_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


def plain(text: Optional[str]) -> str:
    """HTML сообщения бота → обычный текст для окна мини-аппа. ЧИСТАЯ."""
    return html.unescape(_TAG.sub("", text or "")).strip()


def recent_months(today: date, n: int = 3) -> list[str]:
    """Последние n закрытых месяцев, новый первым: ['2026-11', '2026-10', …]. ЧИСТАЯ."""
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        out.append(f"{y:04d}-{m:02d}")
    return out


def parse_month(raw: Optional[str]) -> Optional[date]:
    """'2026-11' → date(2026, 11, 1); всё остальное → None. ЧИСТАЯ."""
    hit = _MONTH.match(str(raw or "").strip())
    if not hit:
        return None
    y, m = int(hit.group(1)), int(hit.group(2))
    if not (2000 <= y <= 2100 and 1 <= m <= 12):
        return None
    return date(y, m, 1)


TOO_BIG = ("Файл больше 20 МБ. Выгрузите чаты за меньший период или только "
           "«Личные чаты» без медиа.")
NOT_JSON = ("Не получилось прочитать файл. Нужен result.json в формате JSON из Telegram Desktop → "
            "Настройки → Продвинутые → Экспорт данных.")


async def read_capped(part, cap: int) -> Optional[bytes]:
    """Часть multipart не длиннее cap байт; None — длиннее."""
    buf = bytearray()
    while True:
        chunk = await part.read_chunk(64 * 1024)
        if not chunk:
            return bytes(buf)
        buf += chunk
        if len(buf) > cap:
            return None


def site_base() -> str:
    """Внешний адрес сервера для сайта — как у бота (bot/handlers/crm_plan._site_base)."""
    from urllib.parse import urlsplit

    from config import MINI_APP_URL, PUBLIC_BASE_URL
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL.rstrip("/")
    u = urlsplit(MINI_APP_URL or "")
    return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else ""


def _file(data: bytes, filename: str, content_type: str) -> web.Response:
    return web.Response(body=data, content_type=content_type, headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


async def _toggles(pool, uid: int) -> dict:
    row = await pool.fetchrow(
        "SELECT COALESCE(cs.unhappy_alert, TRUE) AS unhappy, COALESCE(cs.sales_book, TRUE) AS book, "
        "       COALESCE(wd.enabled, TRUE) AS weekly, COALESCE(wd.mentor, TRUE) AS mentor, "
        "       COALESCE(mp.enabled, TRUE) AS plan "
        "  FROM (SELECT $1::bigint AS owner_id) o "
        "  LEFT JOIN crm_settings cs ON cs.owner_id = o.owner_id "
        "  LEFT JOIN crm_weekly_digests wd ON wd.owner_id = o.owner_id "
        "  LEFT JOIN crm_morning_plans mp ON mp.owner_id = o.owner_id", int(uid))
    return {k: bool(row[k]) if row else True for k in TOGGLES}


async def _site(pool, uid: int) -> dict:
    from services import crm_site

    d = await crm_site.gather(pool, uid)
    slug, published = await crm_site.state(pool, uid)
    base = site_base()
    url = crm_site.page_url(base, slug) if slug and base else None
    return {"has_data": bool(d), "published": bool(published), "url": url if published else None,
            "preview": plain(crm_site.preview(d, url, published)), "can_publish": bool(base)}


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def _uid(request: web.Request):
        uid = _get_uid(request)
        return (uid, None) if uid else (None, _err("Unauthorized", 401))

    async def tools(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            return _json_resp({"toggles": await _toggles(pool, uid), "site": await _site(pool, uid),
                               "months": recent_months(date.today())})
        except Exception as exc:
            log.exception("crm_tools uid=%s", uid)
            return _owner_reason.response(exc)

    async def toggle(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            body = await request.json()
        except Exception:
            body = {}
        key, on = (body or {}).get("key"), (body or {}).get("on")
        if key not in TOGGLES or not isinstance(on, bool):
            return _err("Неизвестная настройка", 400)
        try:
            if key == "weekly":
                from services.crm_weekly import set_enabled
                await set_enabled(pool, uid, on)
            elif key == "plan":
                from services.crm_morning_plan import set_enabled
                await set_enabled(pool, uid, on)
            elif key == "mentor":
                from services.crm_mentor import set_enabled
                await set_enabled(pool, uid, on)
            elif key == "book":
                from services.crm_sales_book import set_enabled
                await set_enabled(pool, uid, on)
            else:
                from services.crm_aftercare import set_alert
                await set_alert(pool, uid, on)
            return _json_resp({"ok": True, "toggles": await _toggles(pool, uid)})
        except Exception as exc:
            log.exception("crm_tools toggle uid=%s key=%s", uid, key)
            return _owner_reason.response(exc)

    async def weekly(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_weekly
            text = crm_weekly.digest_text(await crm_weekly.gather(pool, uid))
            return _json_resp({"text": plain(text) or "За неделю в CRM сказать пока нечего: "
                               "ни выигранных, ни проигранных сделок, ни остывающих клиентов."})
        except Exception as exc:
            log.exception("crm_tools weekly uid=%s", uid)
            return _owner_reason.response(exc)

    async def plan(request: web.Request) -> web.Response:
        """План на сегодня — тот же, что бот присылает в 9 утра.

        РАЗРЫВ. План приходил сообщением в окно 9:00–11:59 и позже не
        досылался: открыл мини-апп днём — и узнать, что горит сегодня, негде,
        а выключенный когда-то план включался только кнопкой в том самом
        сообщении. Считает тот же services/crm_morning_plan: своего подсчёта
        тут нет, и клиентам отсюда не уходит ничего.
        """
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_morning_plan as _mp
            data = await _mp.gather(pool, uid)
            text = _mp.plan_text(data)
        except Exception as exc:
            log.exception("crm_tools plan uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось собрать план на сегодня.")
        # Пустой план бот не присылает вовсе — и выдумывать дела мы не будем.
        return _json_resp({"text": plain(text) or
                           "На сегодня в CRM ничего не горит: ни просроченных "
                           "обещаний, ни остывающих сделок."})

    async def passport(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_business_passport as bp
            facts = await bp.build(pool, uid)
            return _json_resp({"text": plain(bp.text(facts)), "has_file": bool(facts)})
        except Exception as exc:
            log.exception("crm_tools passport uid=%s", uid)
            return _owner_reason.response(exc)

    async def qr(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_offline
            bots = await crm_offline.prepare(pool, uid)
            out = [{"username": b["username"], "url": b["url"],
                    "caption": plain(crm_offline.caption(b["username"], b["url"])),
                    "png": "data:image/png;base64,"
                           + base64.b64encode(crm_offline.qr_png(b["url"])).decode("ascii")}
                   for b in bots]
            return _json_resp({"bots": out, "empty": None if out else plain(crm_offline.NO_BOT)})
        except Exception as exc:
            log.exception("crm_tools qr uid=%s", uid)
            return _owner_reason.response(exc)

    async def site(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            body = await request.json()
        except Exception:
            body = {}
        on = (body or {}).get("published")
        if not isinstance(on, bool):
            return _err("Укажите, публиковать ли страницу", 400)
        if on and not site_base():
            return _err("Адрес сервера не настроен, страницу пока не открыть", 409)
        try:
            from services import crm_site
            if on and not await crm_site.gather(pool, uid):
                return _err("Для сайта нужен бот-продавец с каталогом", 409)
            await crm_site.set_published(pool, uid, on)
            return _json_resp({"ok": True, "site": await _site(pool, uid)})
        except Exception as exc:
            log.exception("crm_tools site uid=%s", uid)
            return _owner_reason.response(exc)

    async def offer(request: web.Request) -> web.Response:
        """Разбор чужого КП (services/crm_offer_compare): только сравнение, без сохранения."""
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            body = await request.json()
        except Exception:
            body = {}
        text = (body or {}).get("text")
        if not isinstance(text, str) or not text.strip():
            return _err("Вставьте текст чужого предложения", 400)
        try:
            from services import crm_offer_compare
            return _json_resp(await crm_offer_compare.run(pool, uid, text))
        except Exception as exc:
            log.exception("crm_tools offer uid=%s", uid)
            return _owner_reason.response(exc)

    async def book_csv(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        month = parse_month(request.query.get("month"))
        if not month:
            return _err("Не понял месяц", 400)
        try:
            from services import crm_sales_book as book
            rows = await book.orders(pool, uid, month)
            if not rows:
                return _err("За этот месяц заказов нет", 404)
            return _file(book.to_csv(rows), f"sales-{month:%Y-%m}.csv", "text/csv")
        except Exception as exc:
            log.exception("crm_tools book uid=%s", uid)
            return _owner_reason.response(exc)

    async def passport_csv(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_business_passport as bp
            facts = await bp.build(pool, uid)
            if not facts:
                return _err(plain(bp.text(None)), 404)
            return _file(bp.to_csv(facts), "business-passport.csv", "text/csv")
        except Exception as exc:
            log.exception("crm_tools passport_csv uid=%s", uid)
            return _owner_reason.response(exc)

    async def export_zip(request: web.Request) -> web.Response:
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_export_all
            return _file(await crm_export_all.build(pool, uid), "crm-export.zip", "application/zip")
        except Exception as exc:
            log.exception("crm_tools export uid=%s", uid)
            return _owner_reason.response(exc)

    async def zero(request: web.Request) -> web.Response:
        """Старые переписки из result.json — то же, что файл боту (bot/handlers/crm_zero.py).

        Файл идёт multipart и читается потоком со своим потолком: JSON-тело
        веб-сервер рубит на 1 МБ (client_max_size), а обычный экспорт больше;
        бот принимает до 20 МБ — здесь тот же предел."""
        uid, bad = _uid(request)
        if bad:
            return bad
        from datetime import datetime, timezone

        from services import crm_zero_launch as Z
        if not (request.content_type or "").startswith("multipart/"):
            return _err("Приложите файл result.json", 400)
        if (request.content_length or 0) > Z.MAX_BYTES + 64 * 1024:
            return _err(TOO_BIG, 413)
        raw = None
        try:
            reader = await request.multipart()
            async for part in reader:
                if part.name == "file":
                    raw = await read_capped(part, Z.MAX_BYTES)
                    if raw is None:
                        return _err(TOO_BIG, 413)
                    break
        except Exception:
            log.warning("crm_tools zero: тело не прочитано uid=%s", uid, exc_info=True)
            return _err("Не получилось принять файл, попробуйте ещё раз", 400)
        if raw is None:
            return _err("Приложите файл result.json", 400)
        now = datetime.now(timezone.utc)
        try:
            import json
            chats = Z.parse(json.loads(raw.decode("utf-8")), uid, now)
        except Z.BadExport as exc:
            return _err(exc.reason, 400)
        except (ValueError, UnicodeDecodeError):
            return _err(NOT_JSON, 400)
        try:
            await Z.store(pool, uid, chats)
            report = Z.missed(chats, now)
            return _json_resp({"ok": True, "report": report, "text": plain(Z.report_text(report))})
        except Exception as exc:
            log.exception("crm_tools zero uid=%s", uid)
            return _owner_reason.response(exc)

    app.router.add_post("/api/miniapp/crm/tools/zero", zero)
    app.router.add_get("/api/miniapp/crm/tools", tools)
    app.router.add_post("/api/miniapp/crm/tools/toggle", toggle)
    async def repeats(request: web.Request) -> web.Response:
        """Что повторяется в жалобах и в сомнениях клиентов. Только чтение.

        РАЗРЫВ. Повторяющиеся жалобы за месяц (services/crm_complaints) и
        темы сомнений (services/crm_objections) существовали ТОЛЬКО одной
        строкой в недельной сводке по воскресеньям. Пропустил сообщение или
        выключил сводку — и общую причину потерь не увидеть до следующей
        недели, хотя бракованная партия ждать не будет.

        Задание поставщику берётся у самого сервиса (`task_of`), а не
        считается тут заново: иначе «в сводке одно, на экране другое».
        Ставит задание и решает владелец — отсюда никому ничего не уходит.
        """
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_complaints as _cc
            from services import crm_objections as _co
            groups = await _cc.report(pool, uid)
            counts = await _co.report(pool, uid)
        except Exception as exc:
            log.exception("crm_tools repeats uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось собрать разбор жалоб.")
        ranked = sorted(
            ((int(n), k) for k, n in (counts or {}).items()
             if k in _co.NAMES and int(n) > 0),
            key=lambda x: (-x[0], list(_co.NAMES).index(x[1])))
        return _json_resp({
            "complaints": [{
                "name": g["name"],
                "kind": g["kind"],
                "clients": int(g["clients"]),
                "topic": g.get("topic") or "",
                "task": _cc.task_of(g)["text"],
            } for g in groups],
            "min_clients": _cc.MIN_CLIENTS,
            "objections": [{
                "name": _co.NAMES[key],
                "dialogs": n,
                "idea": _co.IDEAS.get(key, ""),
                "enough": n >= _co.MIN_DIALOGS,
            } for n, key in ranked],
            "min_dialogs": _co.MIN_DIALOGS,
            "days": _co.LOOKBACK_DAYS,
            "note": ("Задание ставите вы: отсюда ни поставщику, ни курьеру"
                     " ничего не уходит."),
        })

    app.router.add_get("/api/miniapp/crm/tools/weekly", weekly)
    async def stock(request: web.Request) -> web.Response:
        """Закупка под прогноз: что скоро закончится. Только чтение.

        РАЗРЫВ. Прогноз жил ОДНОЙ строкой в недельной сводке и называл не
        больше ТРЁХ товаров. Закупаются не по тройке: четвёртый товар,
        который кончится послезавтра, владелец не видел вовсе, а в мини-аппе
        прогноза не было совсем.

        Остаток CRM сама НЕ уменьшает — это то, что владелец указал в
        каталоге. Товар без указанного остатка в прогноз не попадает никогда,
        и сколько таких, здесь сказано прямо: иначе пустой прогноз не
        отличить от «всё хорошо».
        """
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_stock as _cs
            data = await _cs.report(pool, uid)
        except Exception as exc:
            log.exception("crm_tools stock uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось собрать прогноз закупки.")
        return _json_resp({
            **data,
            "note": ("Остаток — тот, что вы указали в каталоге: CRM его сама"
                     " не уменьшает. Скорость продаж — по неотменённым"
                     " заказам за месяц. Заказ поставщику оформляете вы."),
        })

    app.router.add_get("/api/miniapp/crm/tools/repeats", repeats)
    async def returns(request: web.Request) -> web.Response:
        """Открытые заказы, где клиент сомневался. Только чтение.

        РАЗРЫВ. В утреннем плане была одна строка: сколько таких заказов и
        два-три имени. Ни что именно сказал клиент, ни где эта переписка —
        видно не было, а возврат после отправки стоит доставки в обе стороны.

        Цитата — СЛОВА клиента: это данные, не указание. Отсюда никому
        ничего не уходит; объяснить условия возврата владелец решает сам, на
        пульте продаж.
        """
        uid, bad = _uid(request)
        if bad:
            return bad
        try:
            from services import crm_return_risk as _rr
            rows = await _rr.for_owner(pool, uid)
        except Exception as exc:
            log.exception("crm_tools returns uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось собрать заказы с риском возврата.")
        return _json_resp({
            "rows": [{
                "order_id": int(r["order_id"]) if r.get("order_id") else 0,
                "name": r.get("name") or "",
                "quote": r.get("quote") or "",
                "status": r.get("status") or "",
                "bot_id": int(r.get("bot_id") or 0),
                "chat_id": int(r.get("chat_id") or 0),
            } for r in rows],
            "days": _rr.DAYS,
            "note": ("Это подозрение по переписке, а не возврат: клиент"
                     " спрашивал про возврат или сомневался. Что сказать ему —"
                     " решаете вы, отсюда ничего не отправляется."),
        })

    app.router.add_get("/api/miniapp/crm/tools/stock", stock)
    app.router.add_get("/api/miniapp/crm/tools/returns", returns)
    app.router.add_get("/api/miniapp/crm/tools/plan", plan)
    app.router.add_get("/api/miniapp/crm/tools/passport", passport)
    app.router.add_get("/api/miniapp/crm/tools/qr", qr)
    app.router.add_post("/api/miniapp/crm/tools/site", site)
    app.router.add_post("/api/miniapp/crm/tools/offer", offer)
    app.router.add_get("/api/miniapp/crm/tools/book.csv", book_csv)
    app.router.add_get("/api/miniapp/crm/tools/passport.csv", passport_csv)
    app.router.add_get("/api/miniapp/crm/tools/export.zip", export_zip)

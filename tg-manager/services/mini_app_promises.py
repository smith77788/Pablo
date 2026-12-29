"""Обещания по ВСЕМ клиентам одним экраном, а не по одному в карточке.

Реестр обещаний («пришлём счёт до пятницы», «оплачу в понедельник») живёт в
`services/crm_promises.py`, и до сих пор его можно было увидеть только внутри
карточки одного клиента. Владелец с сотней клиентов так не узнаёт, где горит:
в «Итогах» появилось «Наши обещания просрочены: 3», а куда идти — непонятно.

Что здесь честно:

* всё считается **по владельцу** (uid входа), чужие обещания сюда не попадают;
* «нарушено» берётся из того же `BROKEN_SQL`, что и карточка клиента, —
  второе определение разошлось бы с первым;
* нарушенные — сверху, и **старшее нарушение первым**: теряют как раз тех,
  кто внизу;
* клиенту отсюда **ничего не уходит**: это список для владельца, а закрывает
  обещание человек;
* имя клиента показывается тем же способом, что и в напоминаниях бота, а
  текст обещания — это слова человека, то есть данные, и экран их экранирует.
"""
import logging
import re

from aiohttp import web

from services import crm_promises

log = logging.getLogger(__name__)

SHOW = 50          # столько строк отдаём экрану за раз
RECENT_DAYS = 30   # закрытые за столько дней — чтобы видеть, что уже сделано
DEMAND_SHOW = 500  # товаров в списке закупки; сверх того файл честно говорит, сколько ещё


def who_is_ours(who: str) -> bool:
    """Наше это обещание или клиента. ЧИСТАЯ. Неизвестное — не наше.

    За своё обещание отвечаем мы, и путать эти две беды нельзя: «клиент не
    заплатил» и «мы не прислали счёт» требуют разных действий.
    """
    return str(who or "") == "us"


def nick_of(row: dict) -> str | None:
    """Ник клиента в Telegram — только если по нему и правда можно написать.

    ЧИСТАЯ. Ссылка t.me работает лишь для ника из букв, цифр и подчёркиваний
    длиной от 5; всё прочее («+79990000000», пустая строка, чужая ссылка) дало
    бы кнопку, ведущую в никуда, а это хуже её отсутствия.
    """
    nick = str(row.get("username") or "").strip().lstrip("@")
    return nick if re.fullmatch(r"[A-Za-z0-9_]{5,32}", nick) else None


def name_of(row: dict) -> str:
    """Имя клиента для строки списка. ЧИСТАЯ.

    Тем же способом, что и в напоминаниях бота (`crm_promises.overdue_text`):
    имя, иначе ник, иначе честное «клиент без имени» — выдумывать имя нельзя.
    """
    name = " ".join(
        str(x) for x in (row.get("first_name"), row.get("last_name")) if x
    ).strip()
    if name:
        return name
    display = str(row.get("display_name") or "").strip()
    if display:
        return display
    username = str(row.get("username") or "").strip().lstrip("@")
    return ("@" + username) if username else "клиент без имени"


def overdue_days(due_at, now) -> int | None:
    """Сколько полных дней назад прошёл срок. ЧИСТАЯ. None — срок не прошёл."""
    if due_at is None:
        return None
    days = int((now - due_at).total_seconds() // 86400)
    return days if days >= 0 else None


MAX_OFFSET = 5000   # дальше листать нечего: это уже не чтение, а выгрузка


def _offset(request) -> int:
    """Смещение страницы из запроса: число, не меньше нуля, не больше потолка.

    ЧИСТАЯ по сути: ни в базу, ни наружу отсюда ничего не уходит. «?offset=-1»
    и «?offset=1e9» приходят от кого угодно, а подставляется это прямо в SQL.
    """
    try:
        value = int(request.query.get("offset") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(value, MAX_OFFSET))


QUERY_MAX = 64   # длиннее никто не ищет: это уже вставка текста, а не поиск


def _needle(request) -> str:
    """Запрос поиска из адреса: обрезанный, без пробелов по краям и собаки.

    ЧИСТАЯ по сути. Подставляется он ПАРАМЕТРОМ, а не в текст запроса: это
    слова человека, то есть данные.
    """
    return str(request.query.get("q") or "").strip().lstrip("@")[:QUERY_MAX]


PROMISE_EXPORT = 1000  # строк в файле обещаний; сверх того файл говорит, сколько ещё


def _filters(only: str | None, due: str | None, day_from, day_to,
             needle: str = "") -> tuple[str, list]:
    """Отбор экрана как кусок WHERE и его значения. ЧИСТАЯ.

    Экран и файл обязаны отбирать ОДИНАКОВО: иначе владелец нажимает
    «Сегодня», скачивает файл и получает в нём совсем другие строки. Второе
    описание отбора разошлось бы с первым, поэтому оно здесь одно.
    """
    where = ""
    extra: list = []
    if only in ("us", "client"):
        extra.append(only)
        where = f" AND p.who = ${len(extra) + 1}"
    if due == "today":
        extra.extend([day_from, day_to])
        where += (f" AND p.status = 'open' AND p.due_at >= ${len(extra)} "
                  f"AND p.due_at < ${len(extra) + 1}")
    # Поиск по человеку и по словам обещания: владелец помнит «Соколов» или
    # «счёт», а не строку списка. Ищет БАЗА по всем строкам владельца.
    if needle:
        extra.append(f"%{needle}%")
        n = len(extra) + 1
        where += (f" AND (c.display_name ILIKE ${n} OR c.first_name ILIKE ${n} "
                  f"      OR c.last_name ILIKE ${n} OR c.username ILIKE ${n} "
                  f"      OR p.text ILIKE ${n})")
    return where, extra


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def promises_list(request):
        """Обещания владельца по всем клиентам: нарушенные сверху."""
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        import datetime as _dt

        now = _dt.datetime.now(_dt.timezone.utc)
        only = request.query.get("who")
        # «Сегодня» — день ВЛАДЕЛЬЦА, а не UTC: вечернее обещание киевлянина
        # иначе попало бы во «вчера». Срок считается по его поясу.
        # Страница: 50 строк на экран, остальное — по кнопке. Смещение
        # приходит числом и обрезается, иначе «?offset=-1» или «?offset=1e9»
        # уедут в базу как есть.
        offset = _offset(request)
        tz = await crm_promises.owner_tz(pool, int(uid))
        day_from, day_to = crm_promises.day_bounds(now, tz)
        needle = _needle(request)
        where, extra = _filters(only, request.query.get("due"), day_from, day_to, needle)
        args: list = [int(uid), *extra]
        try:
            rows = await pool.fetch(
                "SELECT p.id, p.who, p.text, p.due_at, p.status, p.source, "
                "       p.contact_id, c.display_name, c.first_name, c.last_name, c.username "
                "  FROM crm_promises p "
                "  LEFT JOIN unified_contacts c "
                "    ON c.id = p.contact_id AND c.owner_id = p.owner_id "
                f" WHERE p.owner_id = $1{where} "
                "   AND (p.status IN ('open','check') "
                f"        OR p.updated_at > NOW() - INTERVAL '{RECENT_DAYS} days') "
                "  ORDER BY (p.status = 'open' AND p.due_at IS NOT NULL AND p.due_at < NOW()) DESC, "
                "           p.due_at NULLS LAST, p.id "
                f" LIMIT {SHOW + 1} OFFSET {offset}",
                *args)
        except Exception:
            # Молчаливая пятисотка — поломка, о которой не узнает никто.
            log.exception("promises_list uid=%s", uid)
            return _err("Не удалось прочитать обещания.", 500)
        more = len(rows) > SHOW
        items = []
        for r in rows[:SHOW]:
            view = crm_promises.promise_view(dict(r), now)
            items.append({
                **view,
                "ours": who_is_ours(r["who"]),
                "contact_id": str(r["contact_id"]) if r["contact_id"] else None,
                "name": name_of(dict(r)),
                "username": nick_of(dict(r)),
                "overdue_days": overdue_days(r["due_at"], now) if view["broken"] else None,
            })
        broken = [i for i in items if i["broken"]]
        try:
            # Как мы держим слово: своё обещание со сроком либо закрыто до
            # срока, либо после. Считается по НАШИМ обещаниям за то же окно,
            # что показывает список, и по всем строкам, а не по видимым.
            kept = await pool.fetchrow(
                "SELECT COUNT(*) FILTER (WHERE updated_at <= due_at) AS in_time, "
                "       COUNT(*) FILTER (WHERE updated_at > due_at) AS late "
                "  FROM crm_promises "
                " WHERE owner_id = $1 AND who = 'us' AND status = 'done' "
                "   AND due_at IS NOT NULL "
                f"  AND updated_at > NOW() - INTERVAL '{RECENT_DAYS} days'",
                int(uid))
        except Exception:
            log.exception("promises_list kept uid=%s", uid)
            kept = None
        try:
            # Число на кнопке «Сегодня» не зависит от того, сколько строк
            # влезло на экран: его считает база по всем обещаниям владельца.
            today_cnt = int(await pool.fetchval(
                "SELECT COUNT(*) FROM crm_promises "
                " WHERE owner_id = $1 AND status = 'open' AND due_at >= $2 AND due_at < $3",
                int(uid), day_from, day_to) or 0)
        except Exception:
            log.exception("promises_list today uid=%s", uid)
            today_cnt = 0
        return _json_resp({
            "items": items,
            "broken": len(broken),
            "broken_ours": sum(1 for i in broken if i["ours"]),
            "open": sum(1 for i in items if i["status"] in ("open", "check")),
            "today": today_cnt,
            "kept_in_time": int(kept["in_time"]) if kept else 0,
            "kept_late": int(kept["late"]) if kept else 0,
            "more": more,
            "show": SHOW,
            "offset": offset,
            "next_offset": offset + SHOW if more else None,
            "recent_days": RECENT_DAYS,
            # Экран должен знать, что искал СЕРВЕР: иначе он снова начал бы
            # отбирать показанные строки и звать это поиском.
            "q": needle,
        })

    async def promise_status(request):
        """Закрыть обещание или снять его. Закрывает ЧЕЛОВЕК, не система.

        Автозакрытия в реестре нет нарочно: «сделано» решает владелец. Отсюда
        клиенту по-прежнему ничего не уходит — меняется только наша отметка.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        try:
            pid = int(request.match_info.get("promise_id") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid <= 0:
            return _err("Неверное обещание", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        status = str((body or {}).get("status") or "")
        # Из приложения доступны только эти три перехода: «проверьте» → «ждём»
        # (владелец подтвердил разбор ИИ), «сделано» и «снято». Остальные
        # статусы реестра тут не нужны, и выдумывать их мы не вправе.
        if status not in ("open", "done", "cancelled"):
            return _err("Такого действия у обещания нет", 400)
        try:
            ok = await crm_promises.set_status(pool, int(uid), pid, status)
        except Exception:
            log.exception("promise_status uid=%s id=%s", uid, pid)
            return _err("Не удалось изменить обещание.", 500)
        if not ok:
            # Чужое обещание и несуществующее отвечают одинаково: по ответу
            # нельзя узнать, есть ли у соседа обещание с таким номером.
            return _err("Обещание не найдено", 404)
        return _json_resp({"ok": True, "status": status})

    async def promise_defer(request):
        """Перенести срок обещания: оно осталось обещанием, сдвинулся срок.

        Были только «Сделано» и «Снять»: сорванный на день срок владелец
        закрывал ложным «сделано» или снимал обещание вовсе. И то и другое
        врёт о том, что он обещал клиенту.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        try:
            pid = int(request.match_info.get("promise_id") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid <= 0:
            return _err("Неверное обещание", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        import datetime as _dt

        raw = (body or {}).get("due_at")
        try:
            due = _dt.datetime.fromisoformat(str(raw or "").replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return _err("Некорректный срок", 400)
        if due.tzinfo is None:
            due = due.replace(tzinfo=_dt.timezone.utc)
        now = _dt.datetime.now(_dt.timezone.utc)
        if due <= now:
            return _err("Этот срок уже прошёл: выберите будущее время", 400)
        if due > now + _dt.timedelta(days=crm_promises.MAX_DEFER_DAYS):
            return _err(
                f"Дальше {crm_promises.MAX_DEFER_DAYS} дней переносить незачем", 400)
        try:
            ok = await crm_promises.defer(pool, int(uid), pid, due)
        except Exception:
            log.exception("promise_defer uid=%s id=%s", uid, pid)
            return _err("Не удалось перенести срок обещания.", 500)
        if not ok:
            # Закрытое, чужое и несуществующее отвечают одинаково: по ответу
            # нельзя узнать, есть ли у соседа обещание с таким номером.
            return _err("Обещание не найдено или уже закрыто", 404)
        return _json_resp({"ok": True, "due_at": due.isoformat()})

    async def wishes_list(request):
        """Желания клиентов по всем клиентам: кто ждёт — первым.

        «Ждёт» — это флаг notify: человек САМ просил сообщить, когда появится.
        Остальные просто спрашивали, и догонять их нечем — но знать, что
        спрашивали, владельцу всё равно нужно: это спрос.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        only_waiting = request.query.get("waiting") in ("1", "true", "yes")
        offset = _offset(request)
        where = " AND w.notify" if only_waiting else ""
        args: list = [int(uid)]
        needle = _needle(request)
        if needle:
            # Поиск по товару и по человеку: «ищут красные кружки» и «что
            # просил Соколов» — один и тот же вопрос к одному списку.
            args.append(f"%{needle}%")
            where += (" AND (w.item ILIKE $2 OR c.display_name ILIKE $2 "
                      "      OR c.first_name ILIKE $2 OR c.last_name ILIKE $2 "
                      "      OR c.username ILIKE $2)")
        try:
            rows = await pool.fetch(
                "SELECT w.id, w.item, w.kind, w.want_price, w.notify, w.quote, "
                "       w.contact_id, c.display_name, c.first_name, c.last_name, c.username "
                "  FROM crm_wishes w "
                "  LEFT JOIN unified_contacts c "
                "    ON c.id = w.contact_id AND c.owner_id = w.owner_id "
                f" WHERE w.owner_id = $1 AND w.status = 'open'{where} "
                "  ORDER BY w.notify DESC, w.updated_at DESC, w.id "
                f" LIMIT {SHOW + 1} OFFSET {offset}",
                *args)
            groups = await crm_promises.wish_groups(pool, int(uid), limit=5)
        except Exception:
            log.exception("wishes_list uid=%s", uid)
            return _err("Не удалось прочитать желания.", 500)
        items = []
        for r in rows[:SHOW]:
            items.append({
                "id": int(r["id"]),
                "item": r["item"],
                "kind": r["kind"],
                "kind_label": crm_promises.WISH_LABELS.get(r["kind"], "просил"),
                "want_price": float(r["want_price"]) if r["want_price"] is not None else None,
                "waiting": bool(r["notify"]),
                "quote": r["quote"],
                "contact_id": str(r["contact_id"]) if r["contact_id"] else None,
                "name": name_of(dict(r)),
                "username": nick_of(dict(r)),
            })
        return _json_resp({
            "items": items,
            "waiting": sum(1 for i in items if i["waiting"]),
            "groups": groups,
            "more": len(rows) > SHOW,
            "show": SHOW,
            "offset": offset,
            "next_offset": offset + SHOW if len(rows) > SHOW else None,
            "q": needle,
        })

    async def wishes_csv(request):
        """Список закупки: что везти и скольким это обещано.

        Экран показывает 50 строк и пять самых частых товаров — этого хватает
        глазами, но не хватает, чтобы собрать заказ поставщику. Файл отдаёт
        весь открытый спрос по товарам, крупный первым.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        try:
            rows = await crm_promises.demand_rows(pool, int(uid), limit=DEMAND_SHOW)
            total = await crm_promises.demand_total(pool, int(uid))
        except Exception:
            log.exception("wishes_csv uid=%s", uid)
            return _err("Не удалось собрать список закупки.", 500)
        if not rows:
            return _err("Спроса пока нет: собирать нечего", 404)
        return web.Response(
            body=crm_promises.demand_csv(rows, total), content_type="text/csv", headers={
                "Content-Disposition": 'attachment; filename="infragram-demand.csv"',
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    async def promises_csv(request):
        """Обещания файлом: разложить по дням, отдать помощнику, распечатать.

        Отбор берётся ТОТ ЖЕ, что на экране («наши», «Сегодня»), иначе
        владелец нажал бы «Сегодня», скачал файл и получил в нём чужие
        строки. Строк в файле тысяча, и обрезка о себе говорит.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        import datetime as _dt

        now = _dt.datetime.now(_dt.timezone.utc)
        try:
            tz = await crm_promises.owner_tz(pool, int(uid))
            day_from, day_to = crm_promises.day_bounds(now, tz)
            where, extra = _filters(
                request.query.get("who"), request.query.get("due"), day_from, day_to,
                _needle(request))
            args: list = [int(uid), *extra]
            rows = await pool.fetch(
                "SELECT p.id, p.who, p.text, p.due_at, p.status, p.source, "
                "       c.display_name, c.first_name, c.last_name, c.username "
                "  FROM crm_promises p "
                "  LEFT JOIN unified_contacts c "
                "    ON c.id = p.contact_id AND c.owner_id = p.owner_id "
                f" WHERE p.owner_id = $1{where} "
                "   AND (p.status IN ('open','check') "
                f"        OR p.updated_at > NOW() - INTERVAL '{RECENT_DAYS} days') "
                "  ORDER BY (p.status = 'open' AND p.due_at IS NOT NULL AND p.due_at < NOW()) DESC, "
                "           p.due_at NULLS LAST, p.id "
                f" LIMIT {PROMISE_EXPORT}",
                *args)
            total = int(await pool.fetchval(
                # Соединение с контактами нужно и счёту: отбор ищет по имени
                # клиента, и без соединения запрос просто не выполнится.
                "SELECT COUNT(*) FROM crm_promises p "
                "  LEFT JOIN unified_contacts c "
                "    ON c.id = p.contact_id AND c.owner_id = p.owner_id "
                f" WHERE p.owner_id = $1{where} "
                "   AND (p.status IN ('open','check') "
                f"        OR p.updated_at > NOW() - INTERVAL '{RECENT_DAYS} days')",
                *args) or 0)
        except Exception:
            # Молчаливая пятисотка — поломка, о которой не узнает никто.
            log.exception("promises_csv uid=%s", uid)
            return _err("Не удалось собрать файл обещаний.", 500)
        if not rows:
            return _err("Обещаний по этому отбору нет: собирать нечего", 404)
        items = []
        for r in rows:
            view = crm_promises.promise_view(dict(r), now)
            items.append({
                "who": r["who"], "text": r["text"], "due_at": r["due_at"],
                "status": r["status"], "source": r["source"],
                "name": name_of(dict(r)), "username": r["username"],
                "overdue_days": overdue_days(r["due_at"], now) if view["broken"] else None,
            })
        return web.Response(
            body=crm_promises.promises_csv(items, total), content_type="text/csv", headers={
                "Content-Disposition": 'attachment; filename="infragram-promises.csv"',
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    async def wish_status(request):
        """Закрыть желание: привезли или больше не ждём. Решает владелец."""
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        try:
            wid = int(request.match_info.get("wish_id") or 0)
        except (TypeError, ValueError):
            wid = 0
        if wid <= 0:
            return _err("Неверное желание", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        status = str((body or {}).get("status") or "")
        if status not in ("done", "dropped"):
            return _err("Такого действия у желания нет", 400)
        try:
            ok = await crm_promises.set_wish_status(pool, int(uid), wid, status)
        except Exception:
            log.exception("wish_status uid=%s id=%s", uid, wid)
            return _err("Не удалось изменить желание.", 500)
        if not ok:
            # Чужое и несуществующее отвечают одинаково.
            return _err("Желание не найдено", 404)
        return _json_resp({"ok": True, "status": status})

    app.router.add_get("/api/miniapp/promises", promises_list)
    app.router.add_get("/api/miniapp/promises.csv", promises_csv)
    app.router.add_get("/api/miniapp/wishes", wishes_list)
    app.router.add_get("/api/miniapp/wishes.csv", wishes_csv)
    app.router.add_post("/api/miniapp/wishes/{wish_id}/status", wish_status)
    app.router.add_post("/api/miniapp/promises/{promise_id}/status", promise_status)
    app.router.add_post("/api/miniapp/promises/{promise_id}/defer", promise_defer)

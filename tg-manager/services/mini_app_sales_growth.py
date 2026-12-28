"""Цифры экрана «Рост продаж» (сводка счётчиков денег) в самом приложении, а не только в боте.

Экран показывал, какой инструмент на какой вопрос отвечает, но ответа не
давал: за каждым числом надо было идти в бота. Здесь — те самые числа, по
собственным таблицам владельца.

Что здесь честно:

* всё считается **по владельцу** (uid входа), и ничужие данные сюда не
  попадают;
* числа — те же, что у инструментов в боте: кто ждёт ответа, что было вчера,
  сколько источников уже можно судить;
* **суммы по валютам**, без складывания в одну кучу;
* нечего показать — так и сказано словом, а не нулём, выданным за факт;
* **сравнение с позавчера** — только когда тот день вообще был в данных:
  пустой день не выдаётся за падение, а первый день работы — за рост.
"""
from aiohttp import web

from services import author_payouts, hour_map, live_buyer, owner_voice, source_verdict


UP = "вверх"
DOWN = "вниз"
SAME = "ровно"


def direction(now_value: int, before_value: int, before_known: bool) -> str | None:
    """Куда двинулось число. ЧИСТАЯ.

    Вернуть None — значит «сравнивать не с чем»: позавчерашнего дня в данных
    нет. Ноль позавчера — это ноль, а не отсутствие дня, поэтому решает
    отдельный признак before_known, а не само значение.
    """
    if not before_known:
        return None
    if int(now_value) > int(before_value):
        return UP
    if int(now_value) < int(before_value):
        return DOWN
    return SAME


def compare(day: dict, before: dict, before_known: bool) -> dict:
    """Сравнение вчера с позавчера. ЧИСТАЯ. Деньги — ПО ВАЛЮТАМ."""
    now_money = dict(day.get("money") or {})
    old_money = dict(before.get("money") or {})
    money = {}
    for cur in sorted(set(now_money) | set(old_money)):
        money[cur] = {
            "was": int(old_money.get(cur) or 0),
            "now": int(now_money.get(cur) or 0),
            "where": direction(now_money.get(cur) or 0, old_money.get(cur) or 0, before_known),
        }
    return {
        "known": bool(before_known),
        "orders": direction(day.get("orders") or 0, before.get("orders") or 0, before_known),
        "orders_was": int(before.get("orders") or 0),
        "money": money,
    }


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def growth_summary(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        import datetime as dt

        now = dt.datetime.now(dt.timezone.utc)
        day = await owner_voice.numbers(pool, int(uid), owner_voice.YESTERDAY, now=now)
        before = await owner_voice.numbers(pool, int(uid), owner_voice.YESTERDAY,
                                           now=now - dt.timedelta(days=1))
        # День считается бывшим, если в нём была хоть какая-то жизнь: люди,
        # заказы или деньги. Иначе сравнивать не с чем, и так и сказано.
        before_known = bool(int(before.get("people") or 0) or int(before.get("orders") or 0)
                            or any((before.get("money") or {}).values()))
        rows = await source_verdict.report(pool, int(uid))
        judged = [r for r in rows if r.get("verdict") not in (source_verdict.EARLY,
                                                              source_verdict.THIN)]
        return _json_resp({
            "waiting": int(day.get("waiting") or 0),
            "yesterday": {"people": int(day.get("people") or 0),
                          "orders": int(day.get("orders") or 0),
                          "money": dict(day.get("money") or {})},
            "sources": {"seen": len(rows), "judged": len(judged)},
            "change": compare(day, before, before_known),
        })

    async def growth_sources(request):
        """Сами вердикты по источникам, а не только их число.

        Экран показывал «3 из 7 источников можно судить» и отправлял за
        списком в бота. Здесь тот же отчёт, что и в боте: один расчёт,
        source_verdict.report, с теми же порогами и теми же оговорками.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        rows = await source_verdict.report(pool, int(uid))
        out = []
        for row in rows:
            out.append({
                "name": row.get("name") or "",
                "verdict": row.get("verdict"),
                # Подпись вердикта берётся из того же словаря, что в боте:
                # разойтись словам неоткуда.
                "label": source_verdict._LABEL.get(row.get("verdict"), ""),
                "people": int(row.get("people") or 0),
                "replied": int(row.get("replied") or 0),
                "buyers": int(row.get("buyers") or 0),
                "hours": round(float(row.get("hours") or 0.0)),
                "average": dict(row.get("average") or {}),
            })
        return _json_resp({"sources": out, "min_people": source_verdict.MIN_PEOPLE})

    async def growth_hours(request):
        """Карта потерь по часам — в приложении, а не только в боте.

        Тот же расчёт, services/hour_map.report: час без данных не
        оценивается, мерило — верхняя треть часов, а не один удачный час.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        data = await hour_map.report(pool, int(uid))
        top = []
        for row in (data.get("top") or [])[: hour_map.SHOW]:
            top.append({
                "dow": int(row.get("dow") or 0),
                "day": hour_map.DOW[int(row.get("dow") or 0)],
                "hour": int(row.get("hour") or 0),
                "dialogs": int(row.get("dialogs") or 0),
                "orders": int(row.get("orders") or 0),
                "cents": int(row.get("cents") or 0),
                "currency": str(row.get("currency") or ""),
            })
        return _json_resp({
            "top": top,
            # Мерила нет — значит часов с данными меньше трёх, и потери
            # считать не из чего. Это не ноль потерь.
            "measured": data.get("best") is not None,
            "min_dialogs": hour_map.MIN_DIALOGS,
            "hint": hour_map.shift_hint(data.get("top") or []),
        })

    async def growth_buyers(request):
        """Цена живого покупателя по каждой ссылке — в приложении.

        Тот же расчёт, services/live_buyer.report: цены нет, пока не внесён
        расход или пока нет покупателей, и доля оставшихся считается только
        среди тех, кому уже есть неделя.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        rows = await live_buyer.report(pool, int(uid))
        out = []
        for row in rows:
            out.append({
                "name": row.get("name") or "",
                "came": int(row.get("came") or 0),
                "wrote": int(row.get("wrote") or 0),
                "buyers": int(row.get("buyers") or 0),
                "money": dict(row.get("money") or {}),
                "spent_cents": int(row.get("spent_cents") or 0),
                "spent_currency": str(row.get("spent_currency") or ""),
                # None — не ноль: расход не внесён или покупателей ещё нет.
                "per_buyer": row.get("per_buyer"),
                "settled": int(row.get("settled") or 0),
                "share": row.get("share"),
            })
        return _json_resp({"links": out, "settle_days": live_buyer.SETTLE_DAYS})

    async def growth_authors(request):
        """Что принёс каждый автор по своей ссылке — в приложении.

        Тот же расчёт, services/author_payouts: без ставки выплаты не
        считаются вовсе, и ставка в чужой валюте не пересчитывается по курсу.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        rate = await author_payouts.rate_of(pool, int(uid))
        authors = await author_payouts.by_author(pool, int(uid))
        out = []
        for item in authors[: author_payouts.SHOW]:
            money = dict(item.get("money") or {})
            payouts = {}
            for code, cents in money.items():
                # None — не ноль: ставки нет или она в другой валюте.
                payouts[code] = author_payouts.payout_of(
                    rate, int(item.get("orders") or 0), int(cents), code)
            out.append({
                "name": item.get("name") or "",
                "param": item.get("param") or "",
                "people": int(item.get("people") or 0),
                "orders": int(item.get("orders") or 0),
                "money": money,
                "payouts": payouts,
            })
        return _json_resp({
            "authors": out,
            "rate": author_payouts.rate_text(rate),
            "has_rate": rate is not None,
            "days": author_payouts.DAYS,
        })

    async def morning_state(request):
        """Включён ли утренний голос — тем же ключом, что у бота."""
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        return _json_resp({"on": await owner_voice.enabled(pool, int(uid))})

    async def morning_switch(request):
        """Включить или выключить утренний голос из приложения.

        Раньше этот переключатель жил только в боте командой, и владелец,
        открывший приложение, выключить утреннюю сводку не мог никак.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        want = bool(body.get("on"))
        # Переключатель общий с ботом: один ключ, одна функция, разойтись
        # состояниям неоткуда.
        await owner_voice.switch(pool, int(uid), want)
        return _json_resp({"on": await owner_voice.enabled(pool, int(uid))})

    app.router.add_get("/api/miniapp/sales_growth/summary", growth_summary)
    app.router.add_get("/api/miniapp/sales_growth/morning", morning_state)
    app.router.add_post("/api/miniapp/sales_growth/morning", morning_switch)
    app.router.add_get("/api/miniapp/sales_growth/authors", growth_authors)
    app.router.add_get("/api/miniapp/sales_growth/buyers", growth_buyers)
    app.router.add_get("/api/miniapp/sales_growth/hours", growth_hours)
    app.router.add_get("/api/miniapp/sales_growth/sources", growth_sources)

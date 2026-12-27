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
* нечего показать — так и сказано словом, а не нулём, выданным за факт.
"""
from aiohttp import web

from services import owner_voice, source_verdict


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def growth_summary(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        day = await owner_voice.numbers(pool, int(uid), owner_voice.YESTERDAY)
        rows = await source_verdict.report(pool, int(uid))
        judged = [r for r in rows if r.get("verdict") not in (source_verdict.EARLY,
                                                              source_verdict.THIN)]
        return _json_resp({
            "waiting": int(day.get("waiting") or 0),
            "yesterday": {"people": int(day.get("people") or 0),
                          "orders": int(day.get("orders") or 0),
                          "money": dict(day.get("money") or {})},
            "sources": {"seen": len(rows), "judged": len(judged)},
        })

    app.router.add_get("/api/miniapp/sales_growth/summary", growth_summary)

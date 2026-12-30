"""Числа на плитках каталога «Все функции».

РАЗРЫВ. У каждой плитки каталога есть место под живое число
(`<div class="mgmt-tile-val" id="m-…">`), и CSS прячет его пустым
(`.mgmt-tile-val:empty{display:none}`). Заполняли это место САМИ ЭКРАНЫ,
каждый свой, в момент собственной загрузки: `txt('m-acc-cnt', …)` в
`screens/accounts_list.js`, `txt('m-infra-val', …)` в `screens/infra.js` и
так далее. Отсюда два следствия, и оба хуже, чем кажется.

Первое: у ДЕСЯТИ плиток наполнителя не было вообще. Дашборд, Операции,
Аналитика аудитории, Уведомления, Боты, Короткие ссылки, Облако, Сценарии,
Сетки и Мотор роста показывали пустое место там, где у соседей стоит число.
Место есть, стиль есть, числа нет — ровно тот класс, что пустой журнал
касаний и предложение Хранилища, которое никто не звал.

Второе, и оно касается всех плиток: число появлялось ТОЛЬКО после того, как
владелец уже сходил на этот экран. Каталог нужен, чтобы решить, КУДА идти, а
его числа отвечали на этот вопрос лишь там, где ходить уже не нужно.

Поэтому счётчики считаются одной дверью и приходят все сразу, при открытии
каталога. Каждый счётчик fail-soft ПО ОТДЕЛЬНОСТИ: сломанный запрос не имеет
права погасить девять остальных, поэтому отсутствующий ключ значит «не знаю»
и плитка остаётся пустой — она и была пустой. Ноль от «не знаю» отличается:
ноль мы печатаем словами («пока нет»), а «не знаю» молчит.

Скоуп у каждого запроса — в самом запросе, по owner_id (у ботов — общая
дверь видимости `_BOTS_VISIBLE_SQL`, та же, что у списка ботов).
"""
from __future__ import annotations

import asyncio
import logging

from aiohttp import web

log = logging.getLogger(__name__)

# (ключ, SQL, аргументы-после-uid). Один запрос — один ключ, и ни один из
# них не трогает таблицу без owner_id: счёт по всей платформе здесь был бы
# утечкой, а не неточностью.
_COUNTERS: tuple[tuple[str, str], ...] = (
    # Операции: в работе и ждущие. Два числа, потому что «5 операций» ничего
    # не говорит о том, занят ли флот сейчас.
    ("ops", """SELECT COUNT(*) FILTER (WHERE status='running') AS running,
                      COUNT(*) FILTER (WHERE status='pending') AS pending
                 FROM operation_queue WHERE owner_id=$1"""),
    # Дашборд: что произошло за сутки. Сам дашборд про это и есть.
    ("dash", """SELECT COUNT(*) AS done
                  FROM operation_queue
                 WHERE owner_id=$1 AND status='completed'
                   AND finished_at > NOW() - INTERVAL '24 hours'"""),
    ("audience", "SELECT COUNT(*) AS total FROM unified_contacts WHERE owner_id=$1"),
    ("notif", """SELECT COUNT(*) AS unread FROM notification_feed
                  WHERE owner_id=$1 AND read_at IS NULL"""),
    ("links", """SELECT COUNT(*) AS total, COALESCE(SUM(clicks),0) AS clicks
                   FROM short_links WHERE owner_id=$1 AND NOT disabled"""),
    ("cloud", """SELECT COUNT(*) AS files, COALESCE(SUM(size_bytes),0) AS bytes
                   FROM tg_cloud_files
                  WHERE owner_id=$1 AND status IN ('stored','degraded')
                    AND trashed_at IS NULL"""),
    ("workflows", """SELECT COUNT(*) AS total,
                            COUNT(*) FILTER (WHERE is_active) AS active
                       FROM workflow_definitions WHERE owner_id=$1"""),
    ("networks", """SELECT COUNT(*) AS total,
                           COUNT(*) FILTER (WHERE status='launched') AS launched
                      FROM network_instances WHERE owner_id=$1"""),
    ("growth", """SELECT COUNT(*) AS active FROM growth_goals
                   WHERE owner_id=$1 AND status='active'"""),
    # Обещания: сколько просрочено и сколько всего ждёт. Просроченное важнее
    # общего счёта: «12 обещаний» не говорит, горит ли что-нибудь сейчас.
    # Условие «нарушено» — то же, что у реестра и у карточки «Итогов».
    ("promises", """SELECT COUNT(*) FILTER (
                               WHERE status='open' AND due_at IS NOT NULL AND due_at < NOW()
                           ) AS broken,
                           COUNT(*) FILTER (WHERE status IN ('open','check')) AS waiting
                      FROM crm_promises WHERE owner_id=$1"""),
    # Здоровье флота: потерянные, в спамблоке и на паузе. Условия ДОСЛОВНО те
    # же, что у экрана «Здоровье» (health_overview): плитка, говорящая одно, а
    # экран другое, хуже плитки, которая молчит. «Потеряно» — бан, деактивация
    # и протухшая сессия: из всех трёх аккаунт в работу сам не вернётся.
    ("health", """SELECT COUNT(*) AS total,
                          COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok')
                                           IN ('banned','deactivated','session_expired')) AS dead,
                          COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok') = 'spamblock') AS spamblock,
                          COUNT(*) FILTER (WHERE cooldown_until IS NOT NULL
                                             AND cooldown_until > now()) AS cooling
                     FROM tg_accounts WHERE owner_id=$1"""),
    # Прогрев: сколько аккаунтов греются прямо сейчас. Запрос ДОСЛОВНО как у
    # экрана «Здоровье» (warmup_active): план прогрева переживает свой аккаунт,
    # и без связки с живым аккаунтом выходило «на прогреве 49» при 34 аккаунтах.
    ("warmup", """SELECT COUNT(*) AS active FROM account_warmup_plans wp
                          JOIN tg_accounts ta ON ta.id = wp.account_id
                                             AND ta.owner_id = wp.owner_id
                          WHERE wp.owner_id=$1 AND wp.status='active'"""),
    # Восстановление: в работе, застрявшие и вернувшиеся. Фазы — те же, что
    # складывает account_rehab.rehab_overview для экрана; «застряли» важнее
    # «вернулись», потому что застрявшими владельцу ещё предстоит заняться.
    ("rehab", """SELECT COUNT(*) FILTER (WHERE phase IN ('appeal','warming','recheck'))
                            AS in_progress,
                         COUNT(*) FILTER (WHERE phase='stuck') AS stuck,
                         COUNT(*) FILTER (WHERE phase='freed') AS freed
                    FROM account_rehab_state WHERE owner_id=$1"""),
)


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import (_BOTS_VISIBLE_SQL, _err, _get_uid,
                                       _json_resp)

    _BOTS = (f"SELECT COUNT(DISTINCT mb.bot_id) AS total FROM managed_bots mb "
             f"WHERE ({_BOTS_VISIBLE_SQL})")

    async def _one(key: str, sql: str, uid: int) -> tuple[str, dict | None]:
        try:
            row = await pool.fetchrow(sql, uid)
        except Exception:
            # Отсутствующий ключ значит «не знаю», и плитка остаётся пустой —
            # такой она и была. Подставить ноль было бы утверждением.
            log.debug("catalog_counters: %s uid=%s", key, uid, exc_info=True)
            return key, None
        if row is None:
            return key, None
        return key, {k: int(v or 0) for k, v in dict(row).items()}

    async def catalog_counters(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        jobs = [_one(k, q, uid) for k, q in _COUNTERS]
        jobs.append(_one("bots", _BOTS, uid))
        out: dict[str, dict] = {}
        for key, value in await asyncio.gather(*jobs):
            if value is not None:
                out[key] = value
        return _json_resp({"counters": out})

    app.router.add_get("/api/miniapp/catalog_counters", catalog_counters)

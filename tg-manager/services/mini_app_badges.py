"""Живые счётчики на вкладках мини-аппа: одна ручка на весь таббар.

ЗАЧЕМ. Нижние вкладки были статичны: ни «Итоги», ни «Аккаунты», ни
«Сообщения» не говорили, что там что-то изменилось. Чтобы узнать, не
ограничили ли аккаунт и не идёт ли рассылка, владелец открывал экраны по
очереди — а единственное, что он хочет знать, зайдя в приложение: есть ли
где-то то, с чем надо что-то делать. Значок на вкладке отвечает на это сразу.

ОДНА РУЧКА, А НЕ ТРИ. Значки обновляются вместе и часто (раз в минуту, плюс
при возврате в приложение), поэтому три запроса с экрана означали бы три
круга по сети на каждое обновление. Здесь один ответ на все вкладки.

КАЖДЫЙ СЧЁТЧИК ФЕЙЛИТСЯ ОТДЕЛЬНО И ЗАКРЫТО В НОЛЬ. Значок — украшение: из-за
упавшего счётчика рассылок не должен пропадать счётчик уведомлений, и ни один
из них не должен ронять ответ. Ноль в значке означает «нечего показать», и это
честнее выдуманного числа: соврать «3 аккаунта в беде» хуже, чем промолчать.

СКОУП ДЕРЖИТ ЗАПРОС. owner_id/created_by стоят в самих условиях, а не в
обработчике: без этого значок показывал бы владельцу чужую беду.
"""
from __future__ import annotations

import logging

from aiohttp import web

log = logging.getLogger(__name__)

# Аккаунты, с которыми надо что-то делать: заблокированные, в спамблоке и
# простаивающие из-за мёртвого прокси (сам аккаунт цел — чинить надо прокси).
# Кулдаун сюда НЕ входит: он проходит сам, и значок о нём — ложная тревога.
# Само условие — отдельной строкой, потому что по нему обязаны совпадать ДВА
# места: число на значке вкладки и срез списка аккаунтов, который этот значок
# открывает (`filter=attention` в services/mini_app_accounts.py). Значок,
# обещающий «3 требуют внимания», и список из двух — это и есть жалоба
# владельца «значок есть, а внутри ничего, что ему соответствовало бы».
ACCOUNTS_ATTENTION_SQL = """
(COALESCE(acc_status,'ok') IN ('banned','spamblock','deactivated','session_expired')
 OR (proxy_id IS NOT NULL AND EXISTS (
       SELECT 1 FROM user_proxies p
        WHERE p.id = tg_accounts.proxy_id AND p.is_alive IS FALSE)))
"""

_ACCOUNTS_SQL = """
SELECT COUNT(*) FROM tg_accounts
 WHERE owner_id = $1 AND """ + ACCOUNTS_ATTENTION_SQL

# Рассылки в работе: 'pending' поднимает докатка при старте процесса, 'running'
# идёт прямо сейчас — и то и другое означает «сообщения ещё уходят».
_BROADCASTS_SQL = """
SELECT COUNT(*) FROM broadcasts
 WHERE created_by = $1 AND lower(status) IN ('pending','running')
"""

_NOTIFICATIONS_SQL = """
SELECT COUNT(*) FROM notification_feed WHERE owner_id = $1 AND read_at IS NULL
"""

# Плановые ходы прогрева в чатах (S1): список операций сворачивает их в сводку
# по сессиям, значок их тоже не считает — иначе «1 в работе» горел бы
# при активной сессии всегда и вёл бы в пустой срез.
NOT_WARMUP_TURN = (" AND NOT (op_type = 'chat_warmup'"
                   " AND params @> '{\"scheduled\":true}'::jsonb)")

# Операции в работе: их значок висит на «Разделах», где лежит экран операций.
_OPERATIONS_SQL = """
SELECT COUNT(*) FROM operation_queue
 WHERE owner_id = $1 AND status IN ('pending','running')
""" + NOT_WARMUP_TURN

_COUNTS: dict[str, str] = {
    "notifications": _NOTIFICATIONS_SQL,
    "accounts": _ACCOUNTS_SQL,
    "broadcasts": _BROADCASTS_SQL,
    "operations": _OPERATIONS_SQL,
}


# Операция, которая идёт прямо сейчас: её показывает плашка поверх всех
# экранов. Берём САМУЮ СВЕЖУЮ из работающих — если их несколько, плашка
# говорит «и ещё N», а не притворяется, что работа одна.
_RUNNING_OP_SQL = """
SELECT id, COALESCE(NULLIF(label,''), op_type) AS label, op_type,
       COALESCE(done_items,0) AS done_items, COALESCE(total_items,0) AS total_items,
       started_at
  FROM operation_queue
 WHERE owner_id = $1 AND status = 'running'
   -- Плановые прогоны фонового цикла (отлёжка фермы каждые 15 минут, прогрев)
   -- владелец не запускал: плашка «идёт операция» над всеми экранами
   -- показывает только то, что запустил он сам.
   AND NOT (params @> '{"scheduled": true}'::jsonb)
 ORDER BY COALESCE(started_at, now()) DESC, id DESC
 LIMIT 1
"""


async def running_op(pool, uid: int) -> tuple[dict | None, bool]:
    """Текущая операция и флаг недоступности; пустая очередь не равна сбою."""
    try:
        r = await pool.fetchrow(_RUNNING_OP_SQL, uid)
    except Exception as exc:
        log.debug("badges: текущая операция uid=%s: %s", uid, str(exc)[:120])
        return None, True
    if not r:
        return None, False
    return {
        "id": int(r["id"]),
        "label": (r["label"] or "Операция")[:60],
        "done": int(r["done_items"] or 0),
        "total": int(r["total_items"] or 0),
        "started_at": r["started_at"].isoformat() if r["started_at"] else None,
    }, False


# Все счётчики одним запросом. Прод 14–17.12.2026: значки отвечали с p50
# 1,4 с — пять последовательных COUNT по отдельности, каждый ждёт соединение
# из пула в момент открытия приложения. Один круг вместо пяти; если запрос
# целиком упал (нет таблицы на старом стенде), считаем по одному, как раньше,
# чтобы упавший счётчик оставался нулём, а не ронял остальные.
_ALL_COUNTS_SQL = "SELECT " + ", ".join(
    f"({sql.strip()}) AS {key}" for key, sql in _COUNTS.items())


async def _counts_at_once(pool, uid: int) -> dict | None:
    try:
        row = await pool.fetchrow(_ALL_COUNTS_SQL, uid)
    except Exception as exc:
        log.debug("badges: общий запрос не прошёл uid=%s: %s", uid, str(exc)[:120])
        return None
    if row is None:
        return None
    return {key: int(row[key] or 0) for key in _COUNTS}


async def collect(pool, uid: int) -> dict:
    """Счётчики для таббара. Упавший счётчик — ноль, а не упавший ответ."""
    out: dict = await _counts_at_once(pool, uid) or {}
    for key, sql in _COUNTS.items():
        if key in out:
            continue
        try:
            out[key] = int(await pool.fetchval(sql, uid) or 0)
        except Exception as exc:
            log.debug("badges: счётчик %s не прочитан uid=%s: %s", key, uid, str(exc)[:120])
            out[key] = 0
            if key == "operations":
                # Поля счётчиков сохраняют форму для старых клиентов.
                out["operations_unavailable"] = True
    # Плашка «идёт операция» берёт своё из того же ответа: отдельный опрос
    # означал бы второй круг по сети каждые двадцать секунд.
    out["op"], op_unavailable = await running_op(pool, uid)
    if op_unavailable:
        out["op_unavailable"] = True
    return out


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def badges(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        return _json_resp(await collect(pool, uid))

    app.router.add_get("/api/miniapp/badges", badges)

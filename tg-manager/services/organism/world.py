"""Мир-снимок организма: ОДИН живой контекст из всех подсистем.

Раньше каждый модуль собирал своё состояние сам (next_actions._gather_state,
ecosystem_copilot._analyze_owner, …) — отсюда «россыпь островов». Здесь единый
snapshot композит: флот+губернатор, операции, граф контактов/CRM, хранилище,
активная цель, счётчики событий за сутки. Каждый блок fail-open — сбой одной
подсистемы не рушит картину.
"""
from __future__ import annotations

import asyncio
import logging
from services import account_status as _acc_status

log = logging.getLogger(__name__)

HOT_TAGS = ["горячий", "интерес-цена"]
HOT_STAGES = ("proposal", "negotiation")

# Потолок на ОДНУ секцию снимка. Секции независимы и fail-soft, поэтому зависшая
# подсистема (медленный запрос, недоступный сервис) не должна держать весь пульс
# до клиентского таймаута «Сервер не отвечает (30с)»: лучше пульс без одной
# секции, чем пустой экран. Общий бюджет снимка ≈ этому потолку, т.к. секции
# идут параллельно.
_SECTION_TIMEOUT_S = 12.0


async def snapshot(pool, owner_id: int) -> dict:
    # Секции собираются ПАРАЛЛЕЛЬНО, а не одна за другой. Их 14, каждая делает по
    # несколько запросов и дёргает подсистемы (губернатор, vault, geo, sentry);
    # последовательно на крупном флоте (десятки ботов/аккаунтов, сотни каналов)
    # это суммировалось в >30с — и «Пульс» падал по таймауту клиента. Секции
    # независимы и fail-soft (см. докстринг модуля), поэтому gather безопасен, а
    # общий бюджет снимка сжимается с суммы до самой долгой секции. На каждую —
    # свой потолок: зависшая подсистема не утягивает весь пульс.
    _sections = (
        ("fleet", _fleet), ("ops", _ops), ("graph", _graph), ("vault", _vault),
        ("goal", _goal), ("growth", _growth), ("seo", _seo),
        ("retention", _retention), ("anomalies", _anomalies),
        ("invite_chats", _invite_chats), ("bots", _bots),
        ("chat_warmup", _chat_warmup), ("events_24h", _events),
        ("vlayer", _vlayer),
    )

    async def _run(name, fn):
        try:
            return await asyncio.wait_for(
                fn(pool, owner_id), timeout=_SECTION_TIMEOUT_S)
        except asyncio.TimeoutError:
            log.warning("world.snapshot: секция %s не успела за %.0fс",
                        name, _SECTION_TIMEOUT_S)
            return {}
        except Exception:
            log.debug("world.snapshot: секция %s упала owner=%s", name, owner_id)
            return {}

    results = await asyncio.gather(
        *(_run(name, fn) for name, fn in _sections))
    return {name: res for (name, _), res in zip(_sections, results)}


async def _vlayer(pool, owner_id: int) -> dict:
    """Модель поведения: что слой НАСЧИТАЛ и что он ТОЛЬКО ЧТО ПОНЯЛ.

    Счётчики состояний («сколько всего готовых») отвечают на вопрос «как дела»,
    но не меняются от того, что человек дошёл до решения минуту назад. Поэтому
    рядом — виртуальные события за сутки: они и есть момент, ради которого слой
    строился. На событие мозг реагирует один раз и вовремя, а не повторяет одно
    и то же про один и тот же остывающий список.
    """
    out = {"ready": 0, "hot": 0, "audience": None,
           "became_ready_24h": 0, "cooled_24h": 0, "hot_bot": None,
           "bouncing": 0}
    try:
        r = await pool.fetchrow(
            "SELECT COUNT(*) FILTER (WHERE value='ready') AS ready, "
            "COUNT(*) FILTER (WHERE value IN ('ready','qualified')) AS hot "
            "FROM virtual_states WHERE owner_id=$1 AND entity_type='user' "
            "AND state_key='funnel'", owner_id)
        if r:
            out["ready"] = int(r["ready"] or 0)
            out["hot"] = int(r["hot"] or 0)
        aud = await pool.fetchval(
            "SELECT value FROM virtual_states WHERE owner_id=$1 "
            "AND entity_type='network' AND entity_id='audience' "
            "AND state_key='funnel'", owner_id)
        out["audience"] = aud
    except Exception:
        log.debug("world._vlayer failed owner=%s", owner_id)

    try:
        rows = await pool.fetch(
            "SELECT kind, COUNT(*) AS c FROM organism_events "
            "WHERE owner_id=$1 AND created_at > now() - interval '24 hours' "
            "AND kind = ANY($2::text[]) GROUP BY kind",
            owner_id, ["purchase_intent_detected", "user_lost_interest"])
        counts = {r["kind"]: int(r["c"] or 0) for r in rows}
        out["became_ready_24h"] = counts.get("purchase_intent_detected", 0)
        out["cooled_24h"] = counts.get("user_lost_interest", 0)
    except Exception:
        log.debug("world._vlayer events failed owner=%s", owner_id)

    # Ходят по кругу: невидимый триггер, которого нет как события Telegram.
    # Купившие (state funnel='purchased', оплаченный заказ, «Купил» в
    # Хранилище) и те, с кем владелец уже говорит после отметки, по кругу
    # больше не ходят — условие общее со списком на экране
    # (virtual_layer.BOUNCING_STILL_ACTIVE_SQL), число и список совпадают.
    from services import virtual_layer as _vl
    ids = await _vl.active_bouncing_ids(pool, owner_id)
    out["bouncing"] = len(ids)
    out["bouncing_ids"] = ids[:200]

    # Самый горячий бот: по состоянию, посчитанному каскадом «бот ← люди».
    try:
        out["hot_bot"] = await pool.fetchval(
            "SELECT COALESCE(mb.username, mb.first_name, 'id'||vs.entity_id) "
            "FROM virtual_states vs "
            "LEFT JOIN managed_bots mb ON mb.bot_id::text = vs.entity_id "
            "WHERE vs.owner_id=$1 AND vs.entity_type='bot' "
            "AND vs.state_key='funnel' AND vs.value='hot' "
            "ORDER BY vs.updated_at DESC LIMIT 1", owner_id)
    except Exception:
        log.debug("world._vlayer hot bot failed owner=%s", owner_id)
    return out


async def _bots(pool, owner_id: int) -> dict:
    """Сеть управляемых ботов: всего/активны/неактивны — для заметки мозга.

    Плюс РАЗБИВКА неработающих по причине, чтобы подсказка называла её точно и
    не пугала «проверьте токен» того, кого владелец сам поставил на паузу:
      broken_token   — отозван токен (Telegram не принимает; бот снят из работы);
      broken_webhook — обновления перехватывает вебхук (чинится само, bot_healer);
      paused         — выключен владельцем, а не поломкой (last_error не 'unauthorized').
    Колонки здоровья добавляет inline-миграция (schema_v198). Если её нет —
    запасной запрос без разбивки: подсказка откатится к общему сигналу.
    """
    out = {"total": 0, "active": 0, "inactive": 0}
    try:
        r = await pool.fetchrow(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE is_active) AS active, "
            "COUNT(*) FILTER (WHERE fail_streak > 0 AND last_error='unauthorized') "
            "  AS broken_token, "
            "COUNT(*) FILTER (WHERE fail_streak > 0 AND last_error='conflict' "
            "                 AND is_active) AS broken_webhook, "
            "COUNT(*) FILTER (WHERE NOT is_active "
            "                 AND COALESCE(last_error,'') <> 'unauthorized') "
            "  AS paused "
            "FROM managed_bots WHERE added_by=$1", owner_id)
        if r:
            out["total"] = int(r["total"] or 0)
            out["active"] = int(r["active"] or 0)
            out["inactive"] = out["total"] - out["active"]
            out["broken_token"] = int(r["broken_token"] or 0)
            out["broken_webhook"] = int(r["broken_webhook"] or 0)
            out["paused"] = int(r["paused"] or 0)
    except Exception:
        log.debug("world._bots health breakdown unavailable owner=%s", owner_id)
        # Запасной запрос без колонок здоровья — список сети не должен пропасть.
        try:
            r = await pool.fetchrow(
                "SELECT COUNT(*) AS total, "
                "COUNT(*) FILTER (WHERE is_active) AS active "
                "FROM managed_bots WHERE added_by=$1", owner_id)
            if r:
                out["total"] = int(r["total"] or 0)
                out["active"] = int(r["active"] or 0)
                out["inactive"] = out["total"] - out["active"]
        except Exception:
            log.debug("world._bots failed owner=%s", owner_id)
    # Ноды-комьюнити: всего и «пустых» (без каналов) — для подсказки «наполните».
    try:
        r2 = await pool.fetchrow(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE (SELECT COUNT(*) FROM community_channels c WHERE c.node_id=n.id)=0) AS empty "
            "FROM community_nodes n WHERE n.owner_id=$1 AND n.is_active", owner_id)
        if r2:
            out["community_nodes"] = int(r2["total"] or 0)
            out["community_empty"] = int(r2["empty"] or 0)
    except Exception:
        log.debug("world._bots community failed owner=%s", owner_id)
    return out


async def _chat_warmup(pool, owner_id: int) -> dict:
    """Разогрев чатов флотом: активные/простаивающие сессии + сколько групп-чатов
    у владельца — для подсказки «чаты тихие, оживите флотом»."""
    out = {"active": 0, "stalled": 0, "chats": 0}
    try:
        r = await pool.fetchrow(
            "SELECT COUNT(*) FILTER (WHERE status='active') AS active, "
            "COUNT(*) FILTER (WHERE status='active' AND (last_run_at IS NULL "
            "  OR last_run_at < NOW() - INTERVAL '30 minutes')) AS stalled "
            "FROM chat_warmup_sessions WHERE owner_id=$1", owner_id)
        if r:
            out["active"] = int(r["active"] or 0)
            out["stalled"] = int(r["stalled"] or 0)
    except Exception:
        log.debug("world._chat_warmup failed owner=%s", owner_id)
    try:
        out["chats"] = int(await pool.fetchval(
            "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1 "
            "AND type IN ('megagroup','supergroup','group','chat')", owner_id) or 0)
    except Exception:
        log.debug("world._chat_warmup chats failed owner=%s", owner_id)
    return out


async def _growth(pool, owner_id: int) -> dict:
    """Активность роста и наличие каналов — для подсказки «застой роста»."""
    out = {"channels": 0, "growth_ops_7d": 0}
    try:
        from services import growth_center
        out["channels"] = int(await pool.fetchval(
            "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1", owner_id) or 0)
        out["growth_ops_7d"] = int(await pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 "
            "AND op_type = ANY($2::text[]) AND created_at > NOW() - interval '7 days'",
            owner_id, list(growth_center.GROWTH_OP_TYPES)) or 0)
    except Exception:
        log.debug("world._growth failed owner=%s", owner_id)
    # Дозор роста: подозрение на накрутку подписчиков по ряду снимков.
    try:
        from services import growth_sentry
        s = await growth_sentry.summary(pool, owner_id)
        out["suspicious"] = s.get("suspicious", 0)
        out["fake_top"] = s.get("fake_top")
    except Exception:
        log.debug("world._growth sentry failed owner=%s", owner_id)
    # Отдача роста (обучение по запросам): жив ли рост в целом. Раньше это знал
    # только агент роста локально — теперь входит в общий мир, чтобы мозг видел
    # не только безопасность, но и РЕЗУЛЬТАТ («запросы ниши выдохлись»).
    try:
        from services import growth_learning as _gl
        rows = await pool.fetch(
            "SELECT keyword, outcome, alive FROM niche_growth_targets "
            "WHERE owner_id=$1 AND keyword IS NOT NULL "
            "AND created_at > now() - interval '30 days'", owner_id)
        _stats = _gl.keyword_stats([dict(r) for r in (rows or [])])
        _ys = _gl.yield_summary(_stats)
        out["yield_rate"] = _ys["yield_rate"]
        out["dead_keywords"] = _ys["dead_keywords"]
        out["yield_low"] = _gl.yield_is_low(_ys)
    except Exception:
        log.debug("world._growth yield failed owner=%s", owner_id)
    return out


async def _seo(pool, owner_id: int) -> dict:
    """Находимость своих каналов в поиске Telegram: сколько объектов слабо
    оптимизированы (grade 'red' по seo_advisor) — чистая эвристика по
    заголовку/@username/описанию, без сети. Для подсказки мозга «оптимизируйте SEO».
    """
    out = {"scored": 0, "weak": 0, "worst": None}
    try:
        from services import seo_advisor
        rows = await pool.fetch(
            "SELECT title, username, about FROM managed_channels "
            "WHERE owner_id=$1 LIMIT 200", owner_id)
        worst_score = 101
        for r in (rows or []):
            res = seo_advisor.analyze(
                title=r["title"] or "", username=r["username"] or "",
                description=r["about"] or "")
            out["scored"] += 1
            if res["grade"] == "red":
                out["weak"] += 1
            if res["score"] < worst_score:
                worst_score = res["score"]
                name = (r["title"] or "").strip() \
                    or (("@" + r["username"]) if r["username"] else "Канал")
                out["worst"] = name
    except Exception:
        log.debug("world._seo failed owner=%s", owner_id)
    return out


async def _retention(pool, owner_id: int) -> dict:
    """Ретеншен инвайта за 30 дн.: приток (успешные вступления по инвайт-операциям)
    vs отток (события 'left' из chat_guard). Переиспускает те же выборки, что и
    эндпоинт, + чистую свёртку invite_retention. Для подсказки мозга «отток —
    welcome не удерживает». fail-open."""
    out = {"joined": 0, "left": 0, "retained": None,
           "retention_pct": None, "churn_pct": None, "health": "unknown"}
    try:
        from services import invite_retention
        joined = int(await pool.fetchval(
            """SELECT COUNT(*) FROM operation_log ol
               JOIN operation_queue oq ON oq.id = ol.op_id
               WHERE oq.owner_id=$1 AND oq.op_type LIKE '%invite%'
                 AND ol.status='ok' AND ol.message='joined'
                 -- журнал за окно — только у операций, закончившихся в окне
                 -- или ещё идущих (см. mini_app_invite)
                 AND (oq.finished_at IS NULL
                      OR oq.finished_at > NOW() - INTERVAL '30 days')
                 AND ol.created_at > NOW() - INTERVAL '30 days'""", owner_id) or 0)
        left = int(await pool.fetchval(
            "SELECT COUNT(*) FROM organism_events WHERE owner_id=$1 AND kind='left' "
            "AND created_at > NOW() - INTERVAL '30 days'", owner_id) or 0)
        s = invite_retention.summarize(joined, left)
        s["health"] = invite_retention.health(s["retention_pct"])
        out = s
    except Exception:
        log.debug("world._retention failed owner=%s", owner_id)
    return out


async def _anomalies(pool, owner_id: int) -> dict:
    """Активные аномалии за 24ч (детектор аномалий): critical/warning + верхняя.
    Прямой сигнал риска для флота — для срочной подсказки мозга. fail-open."""
    out = {"critical": 0, "warning": 0, "top": None}
    try:
        r = await pool.fetchrow(
            "SELECT COUNT(*) FILTER (WHERE severity='critical') AS crit, "
            "COUNT(*) FILTER (WHERE severity='warning') AS warn "
            "FROM anomaly_events WHERE owner_id=$1 AND is_active=TRUE "
            "AND detected_at > NOW() - INTERVAL '24 hours'", owner_id)
        if r:
            out["critical"] = int(r["crit"] or 0)
            out["warning"] = int(r["warn"] or 0)
        if out["critical"] or out["warning"]:
            t = await pool.fetchval(
                "SELECT title FROM anomaly_events WHERE owner_id=$1 AND is_active=TRUE "
                "AND detected_at > NOW() - INTERVAL '24 hours' "
                "ORDER BY (severity='critical') DESC, detected_at DESC LIMIT 1", owner_id)
            out["top"] = t
    except Exception:
        log.debug("world._anomalies failed owner=%s", owner_id)
    return out


async def _invite_chats(pool, owner_id: int) -> dict:
    """Безопасный инвайтинг (governor уровня чата): сколько чатов сейчас на паузе
    приёма (chat-flood/негатив) и сколько «мёртвых» по живости. Сигнал: приём в
    эти чаты флудит — лить нельзя. fail-open."""
    out = {"frozen": 0, "dead": 0}
    try:
        r = await pool.fetchrow(
            "SELECT COUNT(*) FILTER (WHERE paused_until IS NOT NULL AND paused_until > NOW()) AS frozen, "
            "COUNT(*) FILTER (WHERE liveness_score IS NOT NULL AND liveness_score <= 0.05) AS dead "
            "FROM chat_invite_state WHERE owner_id=$1", owner_id)
        if r:
            out["frozen"] = int(r["frozen"] or 0)
            out["dead"] = int(r["dead"] or 0)
    except Exception:
        log.debug("world._invite_chats failed owner=%s", owner_id)
    return out


async def _fleet(pool, owner_id: int) -> dict:
    out = {"accounts": 0, "active": 0, "dead": 0, "restricted": 0, "bans_24h": 0,
           "pressure": 0, "governor_mult": 1.0, "governor_level": "green"}

    # Четыре части независимы, пишут в разные ключи и каждая глушит свой сбой
    # сама — идут разом. Подряд это была самая долгая секция снимка, то есть
    # время всего «Пульса» на главной.
    async def _counts():
        try:
            r = await pool.fetchrow(
                "SELECT COUNT(*) AS total, "
                "COUNT(*) FILTER (WHERE is_active AND "
                + _acc_status.sql_not_dead(default="ok") + ") AS active, "
                "COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok') "
                "  IN ('banned','deactivated','session_expired')) AS dead, "
                "COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok') = 'spamblock') AS restricted "
                "FROM tg_accounts WHERE owner_id=$1", owner_id)
            if r:
                out["accounts"], out["active"], out["dead"] = int(r["total"]), int(r["active"]), int(r["dead"])
                out["restricted"] = int(r["restricted"] or 0)
        except Exception:
            log.debug("world._fleet failed owner=%s", owner_id)

    async def _governor():
        try:
            from services import fleet_governor
            g = await fleet_governor.status(pool, owner_id)
            out["pressure"] = g.get("score", 0)
            out["governor_mult"] = g.get("multiplier", 1.0)
            out["governor_level"] = g.get("level", "green")
            if g.get("storm"):
                out["storm"] = g["storm"]
        except Exception:
            log.debug("world._fleet governor failed owner=%s", owner_id)

    async def _bans():
        try:
            from services.organism import spine
            out["bans_24h"] = int((await spine.event_counts(pool, owner_id, hours=24)).get("ban", 0))
        except Exception:
            pass

    async def _geo():
        try:
            from services import geo_router
            dist = await geo_router.get_geo_distribution(pool, owner_id)
            out["geo"] = geo_router.summarize_distribution(dist)
        except Exception:
            log.debug("world._fleet geo failed owner=%s", owner_id)

    await asyncio.gather(_counts(), _governor(), _bans(), _geo())
    return out


async def _ops(pool, owner_id: int) -> dict:
    out = {"running": 0, "pending": 0, "failed_24h": 0, "last_failed": None}
    try:
        r = await pool.fetchrow(
            "SELECT COUNT(*) FILTER (WHERE status='running') AS running, "
            "COUNT(*) FILTER (WHERE status='pending') AS pending, "
            "COUNT(*) FILTER (WHERE status='failed' AND finished_at > now()-interval '24 hours') AS failed "
            "FROM operation_queue WHERE owner_id=$1", owner_id)
        if r:
            out["running"], out["pending"], out["failed_24h"] = int(r["running"]), int(r["pending"]), int(r["failed"])
        from services import op_status as _ost_reason

        lf = await pool.fetchrow(
            "SELECT id, op_type, "
            f"COALESCE({_ost_reason.sql_error_reason()}, '') AS err "
            "FROM operation_queue "
            "WHERE owner_id=$1 AND status='failed' ORDER BY finished_at DESC LIMIT 1", owner_id)
        if lf:
            out["last_failed"] = {"op_id": int(lf["id"]), "op_type": lf["op_type"],
                                  "reason": (lf["err"] or "")[:200]}
    except Exception:
        log.debug("world._ops failed owner=%s", owner_id)
    return out


async def _graph(pool, owner_id: int) -> dict:
    out = {"contacts": 0, "hot_leads": 0, "intents_24h": 0}
    try:
        out["contacts"] = int(await pool.fetchval(
            "SELECT COUNT(*) FROM unified_contacts WHERE owner_id=$1", owner_id) or 0)
        out["hot_leads"] = int(await pool.fetchval(
            "SELECT COUNT(DISTINCT uc.id) FROM unified_contacts uc "
            "LEFT JOIN contact_crm cc ON cc.contact_id=uc.id "
            "WHERE uc.owner_id=$1 AND (cc.stage = ANY($2::text[]) OR uc.tags && $3::text[])",
            owner_id, list(HOT_STAGES), HOT_TAGS) or 0)
    except Exception:
        log.debug("world._graph failed owner=%s", owner_id)
    try:
        from services.organism import spine
        counts = await spine.event_counts(pool, owner_id, hours=24)
        out["intents_24h"] = int(counts.get("intent", 0))
    except Exception:
        pass
    return out


async def _vault(pool, owner_id: int) -> dict:
    out = {"health": None, "stale_days": None, "waiting_reply": 0}
    try:
        from services import vault_service
        d = await vault_service.diagnostics(pool, owner_id)
        out["health"] = d.get("health")
        out["stale_days"] = d.get("stale_days")
    except Exception:
        return out
    # Кто ждёт ответа — то же решение, что у списка «Ждут ответа» в Хранилище
    # (services.vault_dialogs): число в напоминании и список под «Открыть»
    # обязаны совпадать. Раньше здесь был свой агрегат «последнее входящее
    # позже последнего исходящего», и он напоминал про тех, кто написал
    # «спасибо», кому ответили другим путём и кто уже купил. fail-open.
    try:
        from services import vault_dialogs
        waiting = await vault_dialogs.waiting_chats(pool, owner_id, days=7)
        out["waiting_reply"] = len(waiting)
        out["waiting"] = [
            {"chat_id": w["chat_id"], "name": w["peer_name"],
             "since": w["since"].isoformat() if w["since"] else None}
            for w in waiting[:50]]
    except Exception:
        log.debug("world._vault waiting failed owner=%s", owner_id)
    return out


async def _goal(pool, owner_id: int):
    try:
        from services.organism import spine
        return await spine.state_get(pool, owner_id, "goal", None)
    except Exception:
        return None


async def _events(pool, owner_id: int) -> dict:
    try:
        from services.organism import spine
        return await spine.event_counts(pool, owner_id, hours=24)
    except Exception:
        return {}

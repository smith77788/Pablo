"""AI Administration — виртуальная команда администрации сообщества.

Девять агентов с собственной ролью, инструментами, расписанием, критериями
качества и полномочиями. Все устроены одинаково, и это сознательно:

  1. агент читает РЕАЛЬНЫЕ данные сообщества своими инструментами (граф,
     аналитика, биржа, база знаний, журнал модерации, источники новостей);
  2. кладёт ПРЕДЛОЖЕНИЯ в общий журнал `cb_agent_actions` — с объяснением и
     ключом дедупликации (повтор прогона не плодит копий);
  3. предложение применяется решением владельца, а при автономности «авто» —
     само, но только если его вид в списке безопасных (`SAFE_AUTO`): это
     создание черновиков и внутренние правки, не публикация и не письмо
     живому человеку.

Координация: агенты делят один журнал и одну очередь; планировщик
(`tick`) запускает тех, у кого подошёл срок, по очереди, а не параллельно —
чтобы два агента не предложили одно и то же на основе разных снимков.

Агенты не пишут от имени участников и не изображают активность: всё, что
они публикуют, проходит как материал администрации через редакторское
согласование (`community_ai`).
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

import asyncpg

log = logging.getLogger(__name__)

AUTONOMY = {"manual": "Только по кнопке", "review": "По расписанию, применяю я",
            "auto": "По расписанию, безопасное — само"}
# Согласие на сбор/разбор архива не разрешает передачу всей базы внешней модели.
DEFAULT_AUTONOMY = {"knowledge_curator": "review"}

AGENTS: dict[str, dict[str, Any]] = {
    "architect": {
        "title": "Архитектор сообщества", "emoji": "🏗",
        "role": "Проектирует и развивает структуру: какие разделы молчат, какие перегружены, чего не хватает.",
        "tools": ["аналитика разделов", "конфигурация структуры", "интересы участников"],
        "quality": "Каждое предложение опирается на цифры активности за 30 дней.",
        "every_hours": 168},
    "manager": {
        "title": "Менеджер сообщества", "emoji": "🧭",
        "role": "Следит за здоровьем сообщества: приток, отток, заполненность профилей, еженедельная сводка.",
        "tools": ["участники", "аналитика", "дайджесты"],
        "quality": "Сводка — только из реальных событий периода; пустой период не публикуется.",
        "every_hours": 24},
    "chief_editor": {
        "title": "Главный редактор", "emoji": "✍️",
        "role": "Ведёт контент-план и готовит черновики в молчащие разделы. Публикует только после согласования.",
        "tools": ["контент-план", "черновики", "стиль и редакционная политика"],
        "quality": "Не больше одного черновика на раздел в неделю; без выдуманных фактов и цифр.",
        "every_hours": 24},
    "industry_analyst": {
        "title": "Отраслевой аналитик", "emoji": "📡",
        "role": "Читает источники (RSS) и готовит обзор новостей отрасли со ссылками.",
        "tools": ["источники новостей", "проверка фактов"],
        "quality": "У каждой новости — ссылка на источник; нет источников — нет обзора.",
        "every_hours": 24},
    "knowledge_curator": {
        "title": "Куратор знаний", "emoji": "🧠",
        "role": "Готовит локальные предложения; тексты ждут локальной модели, материалы утверждает владелец.",
        "tools": ["коллективный разум", "база знаний"],
        "quality": "Знание без ссылки на исходное сообщение не принимается.",
        "every_hours": 12},
    "business_coordinator": {
        "title": "Бизнес-координатор", "emoji": "🤝",
        "role": "Находит совпадения «нужно ↔ умею» и предлагает знакомства — только открытым к знакомствам.",
        "tools": ["граф сообщества", "подбор возможностей", "знакомства по согласию"],
        "quality": "У каждой рекомендации — причина; одна пара не предлагается дважды.",
        "every_hours": 24},
    "marketplace_manager": {
        "title": "Менеджер биржи", "emoji": "🛒",
        "role": "Следит за очередью модерации заявок и закрывает устаревшие объявления.",
        "tools": ["биржа заявок"],
        "quality": "Заявка не ждёт решения дольше суток; объявления старше 30 дней — на закрытие.",
        "every_hours": 12},
    "moderator": {
        "title": "Модератор", "emoji": "🛡",
        "role": "Разбирает журнал модерации и предупреждений, предлагает настройки охраны.",
        "tools": ["журнал модерации", "охрана чатов"],
        "quality": "Изменение настроек — только при повторяющемся нарушении, с цифрами.",
        "every_hours": 24},
    "growth_strategist": {
        "title": "Стратег роста", "emoji": "📈",
        "role": "Предлагает шаги роста на основе ценности для участников и фиксирует метрики для проверки эффекта.",
        "tools": ["аналитика", "граф", "итоги знакомств", "база знаний"],
        "quality": "Каждое предложение — с исходной метрикой и целью, чтобы через 2 недели проверить эффект.",
        "every_hours": 168},
}

KIND_LABELS = {
    "note": "Наблюдение", "draft": "Черновик материала", "news": "Обзор новостей",
    "kb_candidate": "Знание из обсуждения", "kb_review": "Обновить материал базы",
    "kb_conflict": "Противоречие в базе", "intro": "Знакомство", "listing_close": "Закрыть объявление",
    "listing_pending": "Заявка ждёт решения", "moderation": "Настройка охраны", "digest": "Сводка",
    "growth": "Шаг роста",
}
# Что агент может применить сам при автономности «авто»: только внутреннее.
SAFE_AUTO = {"draft", "news", "kb_review", "digest", "note"}
STATUSES = {"proposed": "Предложено", "applied": "Применено", "rejected": "Отклонено", "failed": "Ошибка"}


# ── Хранение ─────────────────────────────────────────────────────────────────

async def agents_state(pool: asyncpg.Pool, community_id: int) -> list[dict[str, Any]]:
    agent_rows, count_rows = await asyncio.gather(
        pool.fetch("SELECT * FROM cb_agents WHERE community_id=$1", community_id),
        pool.fetch(
            "SELECT agent_key, status, COUNT(*) AS n FROM cb_agent_actions "
            "WHERE community_id=$1 GROUP BY 1, 2", community_id))
    rows = {r["agent_key"]: dict(r) for r in agent_rows}
    counts = {(r["agent_key"], r["status"]): int(r["n"]) for r in count_rows}
    out = []
    for key, a in AGENTS.items():
        r = rows.get(key) or {}
        settings = r.get("settings") or {}
        if isinstance(settings, str):
            try:
                settings = json.loads(settings)
            except ValueError:
                settings = {}
        last = r.get("last_run_at")
        autonomy = r.get("autonomy") or DEFAULT_AUTONOMY.get(key, "review")
        if key == "knowledge_curator" and autonomy == "auto":
            autonomy = "review"  # legacy auto was never consent to external processing
        out.append({"key": key, **{k: a[k] for k in ("title", "emoji", "role", "tools", "quality")},
                    "enabled": r.get("enabled", True), "autonomy": autonomy, "autonomy_label": AUTONOMY.get(autonomy),
                    "every_hours": r.get("every_hours", a["every_hours"]), "settings": settings,
                    "last_run_at": last.isoformat() if isinstance(last, datetime) else None,
                    "last_result": r.get("last_result", ""),
                    "proposed": counts.get((key, "proposed"), 0), "applied": counts.get((key, "applied"), 0),
                    "rejected": counts.get((key, "rejected"), 0)})
    return out


async def configure(pool: asyncpg.Pool, community_id: int, key: str, data: dict[str, Any]) -> None:
    if key not in AGENTS:
        raise ValueError("Неизвестный агент")
    autonomy = data.get("autonomy") if data.get("autonomy") in AUTONOMY else None
    if key == "knowledge_curator" and autonomy == "auto":
        raise ValueError("Авторешения куратора недоступны без локальной модели и разрешённого источника. Выберите проверку владельцем.")
    try:
        every = max(1, min(int(data.get("every_hours") or AGENTS[key]["every_hours"]), 720))
    except (TypeError, ValueError):
        every = AGENTS[key]["every_hours"]
    await pool.execute(
        """INSERT INTO cb_agents(community_id, agent_key, enabled, autonomy, every_hours)
           VALUES($1,$2,$3,COALESCE($4,$6),$5)
           ON CONFLICT (community_id, agent_key) DO UPDATE SET
             enabled=EXCLUDED.enabled, autonomy=COALESCE($4, cb_agents.autonomy), every_hours=EXCLUDED.every_hours""",
        community_id, key, bool(data.get("enabled", True)), autonomy, every,
        DEFAULT_AUTONOMY.get(key, "review"))


async def propose(pool: asyncpg.Pool, community_id: int, agent: str, kind: str, title: str, *,
                  body: str = "", payload: Optional[dict[str, Any]] = None,
                  dedup_key: Optional[str] = None) -> Optional[int]:
    """Положить предложение в журнал. Повтор с тем же ключом — None."""
    return await pool.fetchval(
        """INSERT INTO cb_agent_actions(community_id, agent_key, kind, title, body, payload, dedup_key)
           VALUES($1,$2,$3,$4,$5,$6::jsonb,$7)
           ON CONFLICT (community_id, agent_key, dedup_key) WHERE dedup_key IS NOT NULL DO NOTHING
           RETURNING id""",
        community_id, agent, kind, title[:300], body[:4000], json.dumps(payload or {}, ensure_ascii=False, default=str),
        dedup_key)


def action_out(r: Any) -> dict[str, Any]:
    d = dict(r)
    if isinstance(d.get("payload"), str):
        try:
            d["payload"] = json.loads(d["payload"])
        except ValueError:
            d["payload"] = {}
    for k, v in list(d.items()):
        if isinstance(v, datetime):
            d[k] = v.isoformat()
    a = AGENTS.get(d.get("agent_key"), {})
    d["agent"] = f"{a.get('emoji', '')} {a.get('title', d.get('agent_key'))}".strip()
    d["kind_label"] = KIND_LABELS.get(d.get("kind"), d.get("kind"))
    d["status_label"] = STATUSES.get(d.get("status"), d.get("status"))
    d["can_apply"] = d.get("status") == "proposed" and d.get("kind") != "note"
    return d


async def list_actions(pool: asyncpg.Pool, community_id: int, *, status: str = "", agent: str = "",
                       limit: int = 100) -> dict[str, Any]:
    w, args = ["community_id=$1", "agent_key <> '_brain_import_progress'"], [community_id]
    if status in STATUSES:
        args.append(status)
        w.append(f"status=${len(args)}")
    if agent in AGENTS:
        args.append(agent)
        w.append(f"agent_key=${len(args)}")
    where = " AND ".join(w)
    page_args = [*args, max(1, min(int(limit), 300))]
    total, rows = await asyncio.gather(
        pool.fetchval(f"SELECT COUNT(*) FROM cb_agent_actions WHERE {where}", *args),
        pool.fetch(f"SELECT * FROM cb_agent_actions WHERE {where} "
                   f"ORDER BY created_at DESC, id DESC LIMIT ${len(page_args)}", *page_args))
    total = int(total or 0)
    return {"items": [action_out(r) for r in rows], "total": total}


# ── Агенты ───────────────────────────────────────────────────────────────────

def _week() -> str:
    y, w, _ = datetime.now(timezone.utc).isocalendar()
    return f"{y}-W{w:02d}"


def _day() -> str:
    return datetime.now(timezone.utc).date().isoformat()


async def _stats(pool: asyncpg.Pool, com: dict[str, Any], days: int = 30) -> dict[str, Any]:
    from services import community_builder as cb
    from services import community_society as soc
    return await soc.analytics(pool, com["id"], com["config"], await cb.section_threads(pool, com["id"]), days=days)


async def _architect(pool, com) -> int:
    from services import community_ai as cai
    st = await _stats(pool, com)
    n = 0
    for s in st["inactive_sections"]:
        if await propose(pool, com["id"], "architect", "note",
                         f"Раздел «{s['title']}» молчит 30 дней",
                         body="Варианты: стартовая тема для обсуждения от редактора, объединение с соседним "
                              "разделом или скрытие. Решение — в редакторе структуры.",
                         payload={"section_key": s["key"], "messages_30d": 0},
                         dedup_key=f"silent:{s['key']}:{_week()}"):
            n += 1
    for tip in cai.structure_suggestions(st, com["config"]):
        if await propose(pool, com["id"], "architect", "note", tip[:200], body=tip,
                         dedup_key=f"tip:{abs(hash(tip)) % 10**9}:{_week()}"):
            n += 1
    return n


async def _manager(pool, com) -> int:
    st = await _stats(pool, com, days=7)
    m = st["members"] or {}
    n = 0
    members, profiles = int(m.get("members") or 0), int(m.get("profiles") or 0)
    if members >= 5 and profiles < members * 0.5:
        if await propose(pool, com["id"], "manager", "draft",
                         "Напомнить заполнить профиль /me",
                         body=f"Профиль заполнили {profiles} из {members}. Без профиля участника не найдут через "
                              "/find и не предложат ему партнёров. Предлагаю черновик напоминания в общий раздел.",
                         payload={"draft_kind": "post", "section_key": "",
                                  "topic": "зачем заполнить профиль /me: поиск специалистов, подбор партнёров, знакомства"},
                         dedup_key=f"profiles:{_week()}"):
            n += 1
    joins = sum(d["joins"] for d in st["daily"])
    leaves = sum(d["leaves"] for d in st["daily"])
    if leaves > max(3, joins):
        if await propose(pool, com["id"], "manager", "note", f"Отток за неделю больше притока: −{leaves} / +{joins}",
                         body="Стоит посмотреть, что изменилось: правила, модерация, частота публикаций.",
                         payload={"joins": joins, "leaves": leaves}, dedup_key=f"churn:{_week()}"):
            n += 1
    if await propose(pool, com["id"], "manager", "digest", "Еженедельная сводка сообщества",
                     body="Сводка собирается из реальных событий недели: новые участники, заявки биржи, "
                          "материалы базы. Пустую неделю агент не публикует.",
                     payload={"period": "weekly"}, dedup_key=f"digest:{_week()}"):
        n += 1
    return n


async def _chief_editor(pool, com) -> int:
    from services import community_ai as cai
    st = await _stats(pool, com)
    plan = await cai.content_plan(pool, com, st, days=3)
    n = 0
    for p in plan:
        if await propose(pool, com["id"], "chief_editor", "draft",
                         f"{p['kind_label']} в «{p['section']}»" + (f": {p['topic']}" if p.get("topic") else ""),
                         body="Пункт контент-плана на " + p["date"] + ". При применении готовится черновик — "
                              "публикация только после вашего согласования.",
                         payload={"draft_kind": p["kind"], "section_key": p["section_key"], "topic": p.get("topic", ""), "kb_article_id": p.get("kb_article_id")},
                         dedup_key=f"plan:{p['section_key']}:{_week()}"):
            n += 1
    return n


async def _industry_analyst(pool, com) -> int:
    from services import community_ai as cai
    if not await cai.list_sources(pool, com["id"]):
        await propose(pool, com["id"], "industry_analyst", "note", "Нет источников новостей",
                      body="Добавьте RSS-ленты отраслевых изданий во вкладке «ИИ-менеджер» — без них обзор не готовится.",
                      dedup_key="no-sources")
        return 0
    return 1 if await propose(pool, com["id"], "industry_analyst", "news", "Обзор новостей отрасли",
                              body="Обзор по свежим материалам источников, со ссылками. Готовится черновиком.",
                              payload={"draft_kind": "news", "section_key": ""}, dedup_key=f"news:{_day()}") else 0


async def _knowledge_curator(pool, com) -> int:
    from services import community_ai as cai
    from services import community_brain as brain
    n = 0
    # Raw discussion/archive bodies stay in their existing storage; there is
    # no verified local model yet, and an external fallback is prohibited.
    from services import ai_gateway
    from services import community_brain_import as bi
    if ai_gateway.local_model_available():
        # Both extractors independently use the local-only gateway boundary.
        for c in await brain.extract(pool, com):
            src = c.get("sources") or []
            if await propose(pool, com["id"], "knowledge_curator", "kb_candidate", c["title"], body=c["body"],
                             payload=c, dedup_key="kb:" + ",".join(str(v["message_id"]) for v in src)[:200]):
                n += 1
        n += len(await bi.extract_imported(pool, com))
    for a in await cai.stale_kb(pool, com["id"]):
        if await propose(pool, com["id"], "knowledge_curator", "kb_review", f"Обновить «{a['title']}»",
                         body="Материал не пересматривался больше 90 дней. При применении готовится черновик обновления.",
                         payload={"kb_article_id": a["id"]}, dedup_key=f"stale:{a['id']}:{_week()}"):
            n += 1
    # Local lexical overlap is a hint for human review, not a model verdict.
    for pair in await brain.conflict_pairs(pool, com["id"], limit=3):
        a, b = pair["a"], pair["b"]
        payload = {"a_id": a["id"], "b_id": b["id"]}
        if await propose(pool, com["id"], "knowledge_curator", "kb_conflict", f"«{a['title']}» ↔ «{b['title']}»",
                         body="Возможное пересечение тем; проверьте материалы вручную.",
                         payload=payload, dedup_key=f"conflict:{a['id']}:{b['id']}"):
            n += 1
    return n


async def _business_coordinator(pool, com) -> int:
    from services import community_opportunities as opp
    n = 0
    open_pairs = {(r["from_tg"], r["to_tg"]) for r in await pool.fetch(
        "SELECT from_tg, to_tg FROM cb_intros WHERE community_id=$1", com["id"])}
    for m in await opp.match_needs(pool, com["id"], viewer="member", limit=30):
        if (m["seeker_id"], m["candidate_id"]) in open_pairs or not m["seeker_id"]:
            continue
        if await propose(pool, com["id"], "business_coordinator", "intro",
                         f"Познакомить: {m['seeker'] or 'участник'} → {m['candidate']}", body=m["why"],
                         payload=m, dedup_key=f"intro:{m['seeker_id']}:{m['candidate_id']}"):
            n += 1
        if n >= 10:
            break
    return n


async def _marketplace_manager(pool, com) -> int:
    n = 0
    for r in await pool.fetch(
            """SELECT id, title FROM cb_listings WHERE community_id=$1 AND status='pending'
               AND created_at < now() - interval '24 hours' ORDER BY created_at LIMIT 20""", com["id"]):
        if await propose(pool, com["id"], "marketplace_manager", "listing_pending",
                         f"Заявка «{r['title'][:80]}» ждёт решения больше суток",
                         body="Одобрите или отклоните её во вкладке «Маркетплейс».",
                         payload={"listing_id": r["id"]}, dedup_key=f"pending:{r['id']}"):
            n += 1
    for r in await pool.fetch(
            """SELECT id, title FROM cb_listings WHERE community_id=$1 AND status='published'
               AND updated_at < now() - interval '30 days' ORDER BY updated_at LIMIT 20""", com["id"]):
        if await propose(pool, com["id"], "marketplace_manager", "listing_close",
                         f"Закрыть устаревшее объявление «{r['title'][:80]}»",
                         body="Опубликовано больше 30 дней назад. Закрытое объявление уходит из подбора и графа.",
                         payload={"listing_id": r["id"]}, dedup_key=f"close:{r['id']}"):
            n += 1
    # Биржа: споры ждут решения администрации, сданные работы — подтверждения заказчика.
    for r in await pool.fetch(
            """SELECT o.id, o.title, d.reason FROM cb_orders o JOIN cb_disputes d ON d.order_id=o.id
               WHERE o.community_id=$1 AND o.status='disputed' ORDER BY d.created_at LIMIT 20""", com["id"]):
        if await propose(pool, com["id"], "marketplace_manager", "note",
                         f"Спор по заказу №{r['id']} «{r['title'][:60]}» ждёт решения",
                         body=("Причина: " + (r["reason"] or "не указана"))[:500]
                              + "\nРешите его во вкладке «Биржа»: история заказа там же.",
                         payload={"order_id": r["id"]}, dedup_key=f"dispute:{r['id']}"):
            n += 1
    for r in await pool.fetch(
            """SELECT id, title FROM cb_orders WHERE community_id=$1 AND status='delivered'
               AND updated_at < now() - interval '7 days' ORDER BY updated_at LIMIT 20""", com["id"]):
        if await propose(pool, com["id"], "marketplace_manager", "note",
                         f"Заказ №{r['id']} «{r['title'][:60]}» сдан неделю назад и не подтверждён",
                         body="Заказчик не подтвердил выполнение и не открыл спор. Стоит уточнить у сторон.",
                         payload={"order_id": r["id"]}, dedup_key=f"stale_delivered:{r['id']}"):
            n += 1
    return n


async def _moderator(pool, com) -> int:
    rows = await pool.fetch(
        """SELECT action, COUNT(*) AS n FROM cb_mod_log WHERE community_id=$1
           AND created_at > now() - interval '7 days' GROUP BY action""", com["id"])
    counts = {r["action"]: int(r["n"]) for r in rows}
    mod = (com.get("config") or {}).get("moderation") or {}
    n = 0
    spam = sum(v for k, v in counts.items() if "spam" in k or "reject" in k)
    if spam >= 5 and not mod.get("captcha"):
        if await propose(pool, com["id"], "moderator", "moderation", "Включить капчу для новичков",
                         body=f"За неделю {spam} отклонённых/спам-действий. Капча отсекает ботов на входе.",
                         payload={"set": {"captcha": True}}, dedup_key=f"captcha:{_week()}"):
            n += 1
    if counts:
        await propose(pool, com["id"], "moderator", "note", "Модерация за неделю",
                      body=", ".join(f"{k}: {v}" for k, v in sorted(counts.items())), payload=counts,
                      dedup_key=f"modweek:{_week()}")
    return n


async def _growth_strategist(pool, com) -> int:
    from services import community_opportunities as opp
    st = await _stats(pool, com)
    m = st["members"] or {}
    intro = await opp.outcome_stats(pool, com["id"])
    members = int(m.get("members") or 0)
    active = int(m.get("active_7d") or 0)
    n = 0
    baseline = {"members": members, "active_7d": active, "profiles": int(m.get("profiles") or 0),
                "intros_accepted": intro.get("accepted") or 0, "measured_at": _day()}
    if members and active < members * 0.2:
        if await propose(pool, com["id"], "growth_strategist", "growth",
                         "Поднять долю активных: еженедельная тема-обсуждение в самом живом разделе",
                         body=f"Активны за неделю {active} из {members}. Цель — 25% через 2 недели. "
                              "Метрика зафиксирована, эффект проверит следующий прогон.",
                         payload={"baseline": baseline, "metric": "active_7d", "target": round(members * 0.25)},
                         dedup_key=f"active:{_week()}"):
            n += 1
    if (intro.get("total") or 0) == 0 and members >= 10:
        if await propose(pool, com["id"], "growth_strategist", "growth",
                         "Запустить знакомства: напомнить про «Ищу/Предлагаю» и /match",
                         body="Знакомств ещё не было. Ценность сообщества — деловые связи; без заполненных "
                              "потребностей подбор пуст.", payload={"baseline": baseline, "metric": "intros_accepted"},
                         dedup_key=f"intros:{_week()}"):
            n += 1
    # Проверка эффекта прошлых шагов: сравнить метрику с зафиксированной.
    for r in await pool.fetch(
            """SELECT id, payload FROM cb_agent_actions WHERE community_id=$1 AND agent_key='growth_strategist'
               AND kind='growth' AND status='applied' AND decided_at < now() - interval '14 days'
               AND result NOT LIKE 'Эффект:%%'""", com["id"]):
        p = r["payload"] if isinstance(r["payload"], dict) else json.loads(r["payload"] or "{}")
        metric, base = p.get("metric"), (p.get("baseline") or {})
        now_v = {"active_7d": active, "members": members, "intros_accepted": intro.get("accepted") or 0}.get(metric)
        if metric and now_v is not None:
            await pool.execute("UPDATE cb_agent_actions SET result=$2 WHERE id=$1", r["id"],
                               f"Эффект: {metric} было {base.get(metric)}, стало {now_v}")
    return n


RUNNERS: dict[str, Callable[[asyncpg.Pool, dict[str, Any]], Awaitable[int]]] = {
    "architect": _architect, "manager": _manager, "chief_editor": _chief_editor,
    "industry_analyst": _industry_analyst, "knowledge_curator": _knowledge_curator,
    "business_coordinator": _business_coordinator, "marketplace_manager": _marketplace_manager,
    "moderator": _moderator, "growth_strategist": _growth_strategist,
}


async def run_agent(pool: asyncpg.Pool, com: dict[str, Any], key: str) -> dict[str, Any]:
    if key not in RUNNERS:
        raise ValueError("Неизвестный агент")
    try:
        n = await RUNNERS[key](pool, com)
        result = f"новых предложений: {n}"
        if key == "knowledge_curator":
            result += "; тексты ожидают локальной модели, внешняя передача запрещена"
    except Exception:  # noqa: BLE001 — агент не должен ронять соседей
        # Ошибка может содержать закрытый текст, ссылку или секрет. Число
        # записей не известно: часть предложений могла сохраниться до сбоя.
        log.warning("community agent %s: run unconfirmed", key)
        n, result = None, "Ошибка запуска: число новых предложений не подтверждено; автоисполнение пропущено."
    await pool.execute(
        """INSERT INTO cb_agents(community_id, agent_key, last_run_at, last_result, autonomy)
           VALUES($1,$2,now(),$3,$4)
           ON CONFLICT (community_id, agent_key) DO UPDATE SET last_run_at=now(), last_result=EXCLUDED.last_result""",
        com["id"], key, result, DEFAULT_AUTONOMY.get(key, "review"))
    if n is None:
        # Neighbouring agents remain independent. A failed pass cannot admit
        # old or partially prepared proposals into the automatic action path.
        return {"new": None, "auto_applied": 0, "result": result, "ok": False}
    auto = 0
    st = await pool.fetchrow("SELECT autonomy FROM cb_agents WHERE community_id=$1 AND agent_key=$2", com["id"], key)
    if key != "knowledge_curator" and st and st["autonomy"] == "auto":
        for r in await pool.fetch(
                "SELECT id, kind FROM cb_agent_actions WHERE community_id=$1 AND agent_key=$2 AND status='proposed'",
                com["id"], key):
            if r["kind"] in SAFE_AUTO and r["kind"] != "note":
                res = await apply_action(pool, com, r["id"], actor="агент (авто)")
                auto += 1 if res and res.get("status") == "applied" else 0
    return {"new": n, "auto_applied": auto, "result": result}


# ── Применение ───────────────────────────────────────────────────────────────

async def _apply_kb_candidate(pool: asyncpg.Pool, community_id: int, action_id: int,
                              actor: str, knowledge_only: bool) -> Optional[dict[str, Any]]:
    """Commit the decision, material, attribution and receipt as one database write."""
    from services import community_brain as brain

    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """UPDATE cb_agent_actions SET status='applied', decided_at=now(), decided_by=$3
               WHERE id=$1 AND community_id=$2 AND status='proposed' AND kind='kb_candidate'
                 AND (NOT $4::boolean OR agent_key='knowledge_curator') RETURNING *""",
            action_id, community_id, actor, knowledge_only)
        if not row:
            return None
        a = action_out(row)
        art = await brain.save_candidate(conn, community_id, a["payload"] or {})
        result = f"материал базы знаний №{art['id']}"
        await conn.execute("UPDATE cb_agent_actions SET result=$3 WHERE id=$1 AND community_id=$2",
                           action_id, community_id, result)
    return {**a, "status": "applied", "result": result}


_ACTION_OUTCOME_UNKNOWN = "Не удалось подтвердить результат действия. Проверьте состояние перед повтором."
_DRAFT_REFUSALS = {
    "Нет доступных источников: добавьте RSS-ленты в настройках ИИ-менеджера",
    "ИИ не ответил: локальная модель недоступна или не дала ответ; внешняя передача запрещена",
}


class _ActionRefused(Exception):
    """Only fixed local messages are eligible for owner-visible refusal."""


def _draft_refusal(d: dict) -> _ActionRefused:
    reason = d.get("error")
    return _ActionRefused(reason if isinstance(reason, str) and reason in _DRAFT_REFUSALS
                          else _ACTION_OUTCOME_UNKNOWN)


async def apply_action(pool: asyncpg.Pool, com: dict[str, Any], action_id: int, *,
                       actor: str = "владелец", knowledge_only: bool = False) -> Optional[dict[str, Any]]:
    """Применить предложение. Захват строки — условным UPDATE до действия:
    второе нажатие (или авто-прогон параллельно) ничего не повторит."""
    if knowledge_only:
        return await _apply_kb_candidate(pool, com["id"], action_id, actor, True)

    from services import community_ai as cai
    from services import community_builder as cb
    from services import community_opportunities as opp
    from services import operation_bus

    # The old single-card endpoint must not bypass the atomic KB path.
    row = await pool.fetchrow(
        """UPDATE cb_agent_actions SET status='applied', decided_at=now(), decided_by=$3
           WHERE id=$1 AND community_id=$2 AND status='proposed' AND kind <> 'kb_candidate' RETURNING *""",
        action_id, com["id"], actor)
    if not row:
        return await _apply_kb_candidate(pool, com["id"], action_id, actor, False)
    a = action_out(row)
    p = a["payload"] or {}
    kind = a["kind"]
    result = "принято к сведению"
    try:
        if kind in ("draft", "news"):
            d = await cai.generate_draft(pool, com, p.get("draft_kind") or ("news" if kind == "news" else "post"),
                                         section_key=p.get("section_key") or "", topic=p.get("topic") or "",
                                         kb_article_id=p.get("kb_article_id"), created_by="agent:" + a["agent_key"])
            if d.get("error"):
                raise _draft_refusal(d)
            result = f"черновик №{d['id']} на согласовании"
        elif kind == "kb_review":
            d = await cai.generate_draft(pool, com, "kb_update", kb_article_id=int(p["kb_article_id"]),
                                         created_by="agent:" + a["agent_key"])
            if d.get("error"):
                raise _draft_refusal(d)
            result = f"черновик обновления №{d['id']} на согласовании"
        elif kind == "digest":
            d = await cai.build_digest(pool, com, p.get("period") or "weekly")
            result = f"дайджест №{d['id']} на согласовании" if d else "за период нет событий — сводка не нужна"
        elif kind == "intro":
            intro = await opp.create_intro(pool, com["id"], from_tg=int(p["seeker_id"]), to_tg=int(p["candidate_id"]),
                                           reason=f"{p.get('seeker') or 'Участник'} ищет «{p.get('need')}». {p.get('why', '')}",
                                           origin="engine", entity_id=p.get("need_id"))
            try:
                await operation_bus.submit(pool, com["owner_id"], "community_publish",
                                           {"community_id": com["id"], "target": "intro", "id": intro["id"]},
                                           total_items=1)
            except PermissionError:
                await opp.mark_undeliverable(pool, intro["id"])
                raise _ActionRefused("тариф не включает знакомства")
            result = "запрос знакомства отправляется адресату"
        elif kind == "listing_close":
            r = await pool.execute("UPDATE cb_listings SET status='closed', updated_at=now() "
                                   "WHERE id=$1 AND community_id=$2 AND status='published'",
                                   int(p["listing_id"]), com["id"])
            result = "объявление закрыто" if r.endswith(" 1") else "объявление уже не опубликовано"
        elif kind == "moderation":
            cfg = dict(com["config"])
            cfg["moderation"] = {**(cfg.get("moderation") or {}), **(p.get("set") or {})}
            cfg = await cb.save_config(pool, com["owner_id"], com["id"], cfg)
            await cb.apply_moderation(pool, com["owner_id"], int(com["tg_chat_id"]), cfg, title=com.get("title") or "")
            result = "настройки охраны обновлены"
        elif kind == "growth":
            result = "шаг принят; эффект будет проверен через 14 дней"
    except Exception as exc:  # noqa: BLE001
        log.warning("community agent action: result unconfirmed")
        result = _ACTION_OUTCOME_UNKNOWN
        if (type(exc) is _ActionRefused and len(exc.args) == 1 and isinstance(exc.args[0], str)
                and exc.args[0] in _DRAFT_REFUSALS | {"тариф не включает знакомства"}):
            result = exc.args[0]
        await pool.execute("UPDATE cb_agent_actions SET status='failed', result=$2 WHERE id=$1 AND community_id=$3",
                           action_id, result, com["id"])
        return {**a, "status": "failed", "result": result}
    await pool.execute("UPDATE cb_agent_actions SET result=$2 WHERE id=$1", action_id, result)
    return {**a, "status": "applied", "result": result}


async def reject_action(pool: asyncpg.Pool, community_id: int, action_id: int, *, actor: str = "владелец") -> bool:
    r = await pool.execute("UPDATE cb_agent_actions SET status='rejected', decided_at=now(), decided_by=$3 "
                           "WHERE id=$1 AND community_id=$2 AND status='proposed'", action_id, community_id, actor)
    return r.endswith(" 1")


# ── Планировщик ──────────────────────────────────────────────────────────────

# Пока есть неразобранное знание, куратор работает на каждом тике (цикл идёт
# раз в ~10 минут), а не раз в every_hours: большой архив должен вычёрпываться
# непрерывно, а не по одной пачке в полсуток.


async def tick(pool: asyncpg.Pool) -> dict[str, int]:
    """Запустить агентов, у кого подошёл срок. Агенты с автономностью
    «только по кнопке» по расписанию не ходят. По одному, последовательно.

    Куратор обнаруживает ожидающие источники и создаёт локальные предложения.
    Без проверенной локальной модели тексты не передаются и не отмечаются
    обработанными; неразобранный архив не создаёт частых повторов."""
    from services import community_builder as cb
    from services import community_brain as brain
    await brain.purge(pool)
    from services import community_relay
    await community_relay.purge(pool)
    ran = 0
    for c in await pool.fetch(
            """SELECT id, owner_id FROM cb_communities c WHERE status IN ('deployed','partial')
               OR (status='draft' AND EXISTS (
                 SELECT 1 FROM cb_brain_sources s JOIN cb_brain_imported i ON i.source_id=s.id
                 WHERE s.community_id=c.id AND i.processed_at IS NULL))"""):
        com = await cb.get_community(pool, c["owner_id"], c["id"])
        if not com:
            continue
        draining = await pool.fetchval(
            """SELECT EXISTS(SELECT 1 FROM cb_brain_sources s JOIN cb_brain_imported i ON i.source_id=s.id
                              WHERE s.community_id=$1 AND i.processed_at IS NULL)
                   OR EXISTS(SELECT 1 FROM cb_brain_messages WHERE community_id=$1 AND processed_at IS NULL)
""",
            c["id"])
        states = {r["agent_key"]: r for r in await pool.fetch("SELECT * FROM cb_agents WHERE community_id=$1", c["id"])}
        for key, a in AGENTS.items():
            if com["status"] == "draft" and key != "knowledge_curator":
                continue
            s = states.get(key)

            if key == "knowledge_curator":
                # Куратору явная строка настроек не нужна: он работает всегда,
                # когда есть что разбирать, — а не ждёт, пока его включат руками.
                # Явный выбор владельца «выключен» или «только по кнопке»
                # уважается.
                if s is not None and (not s["enabled"] or s["autonomy"] == "manual"):
                    continue
                if s is None:
                    if not draining:
                        continue   # пусто и владелец не включал — не жжём токены вхолостую
                    await pool.execute(
                        """INSERT INTO cb_agents(community_id, agent_key, enabled, autonomy, every_hours)
                           VALUES($1,'knowledge_curator',TRUE,'review',$2)
                           ON CONFLICT (community_id, agent_key) DO NOTHING""",
                        c["id"], a["every_hours"])
                    s = await pool.fetchrow(
                        "SELECT * FROM cb_agents WHERE community_id=$1 AND agent_key=$2", c["id"], key)
                    if not s:
                        continue
                # Без локального процессора придерживаемся обычного расписания.
                claim_minutes = s["every_hours"] * 60  # no hot retries without a local processor
                if s["last_run_at"] is not None and \
                        s["last_run_at"] >= datetime.now(timezone.utc) - timedelta(minutes=claim_minutes):
                    continue
                # Срок занимается атомарно: два процесса-исполнителя не запустят
                # разбор дважды.
                if not await pool.fetchval(
                        """UPDATE cb_agents SET last_run_at=now(), last_result='Разбор запущен'
                           WHERE community_id=$1 AND agent_key=$2 AND enabled AND autonomy<>'manual'
                             AND (last_run_at IS NULL OR last_run_at < now() - ($3 * interval '1 minute'))
                           RETURNING community_id""", c["id"], key, claim_minutes):
                    continue
                await run_agent(pool, com, key)
                ran += 1
                continue

            if not s or not s["enabled"] or s["autonomy"] == "manual":
                continue   # остальные агенты включаются владельцем явно
            due = s["last_run_at"] is None or \
                s["last_run_at"] < datetime.now(timezone.utc) - timedelta(hours=s["every_hours"])
            if due:
                await run_agent(pool, com, key)
                ran += 1
    return {"ran": ran}

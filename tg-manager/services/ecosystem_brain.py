"""Ecosystem Brain — central intelligence for Infragram ecosystems.

Computes ecosystem-wide metrics:
  - Health Score (account, proxy, operation health)
  - Pressure Score (load, density, congestion)
  - Risk Assessment (operational, infrastructure, account, proxy, recovery)
  - Drift Detection (deviation from templates)
  - Memory (operation history, changes, errors)

Usage:
    from services.ecosystem_brain import (
        compute_ecosystem_health, compute_pressure, assess_risk
    )

    health = await compute_ecosystem_health(pool, owner_id)
    print(f"Overall health: {health.overall}")
"""

from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass, field
from typing import Optional

import asyncpg

from services.logger import log_exc_swallow

log = logging.getLogger(__name__)


# ── Dataclasses ───────────────────────────────────────────────────────────────


@dataclass
class EcosystemHealth:
    health_score: float = 1.0  # 0.0–1.0
    stability_score: float = 1.0
    reliability_score: float = 1.0
    recovery_score: float = 1.0
    growth_score: float = 0.0
    account_count: int = 0
    healthy_accounts: int = 0
    active_proxies: int = 0
    healthy_proxies: int = 0
    recent_op_success_rate: float = 1.0
    restrictions_count: int = 0
    # Умолчания здесь — 1.0, то есть «всё отлично». Пока сбой расчёта гасился
    # молча, это читалось как здоровая экосистема: один упавший запрос — и
    # владельцу показывали 100% стабильности при мёртвых аккаунтах. Флаг
    # поднимается в `compute_health`, если расчёт прервался, и экран обязан
    # сказать, что часть показателей не посчитана, а не выдавать умолчания за
    # измерение.
    partial: bool = False

    @property
    def overall(self) -> float:
        return round(
            self.health_score * 0.35
            + self.stability_score * 0.25
            + self.reliability_score * 0.25
            + self.recovery_score * 0.15,
            3,
        )

    @property
    def grade(self) -> str:
        s = self.overall
        if s >= 0.85:
            return "🟢 Отличное"
        if s >= 0.65:
            return "🟡 Хорошее"
        if s >= 0.40:
            return "🟠 Ослабленное"
        return "🔴 Критическое"


@dataclass
class EcosystemPressure:
    score: int = 0  # 0–100
    account_load: float = 0.0
    operation_density: float = 0.0
    cooldown_ratio: float = 0.0
    active_tasks: int = 0
    overloaded_accounts: int = 0
    overloaded_proxies: int = 0

    @property
    def level(self) -> str:
        if self.score >= 85:
            return "🔴 Критическое"
        if self.score >= 70:
            return "🟠 Высокое"
        if self.score >= 40:
            return "🟡 Умеренное"
        return "🟢 Низкое"

    @property
    def emoji(self) -> str:
        if self.score >= 85:
            return "🔴"
        if self.score >= 70:
            return "🟠"
        if self.score >= 40:
            return "🟡"
        return "🟢"


@dataclass
class EcosystemRisk:
    operational_risk: float = 0.0  # 0.0–1.0
    infrastructure_risk: float = 0.0
    account_risk: float = 0.0
    proxy_risk: float = 0.0
    recovery_risk: float = 0.0
    reasons: list[str] = field(default_factory=list)

    @property
    def overall(self) -> float:
        return round(
            self.operational_risk * 0.30
            + self.infrastructure_risk * 0.25
            + self.account_risk * 0.25
            + self.proxy_risk * 0.10
            + self.recovery_risk * 0.10,
            3,
        )

    @property
    def level(self) -> str:
        s = self.overall
        if s >= 0.75:
            return "critical"
        if s >= 0.50:
            return "high"
        if s >= 0.25:
            return "medium"
        return "low"

    @property
    def level_label(self) -> str:
        labels = {
            "critical": "🚨 Критический",
            "high": "🔴 Высокий",
            "medium": "🟡 Средний",
            "low": "🟢 Низкий",
        }
        return labels.get(self.level, "🟢 Низкий")


@dataclass
class EcosystemDrift:
    drift_type: str
    object_type: Optional[str]
    object_id: Optional[int]
    description: str
    suggested_fix: Optional[str] = None
    auto_fixable: bool = False


@dataclass
class EcosystemSnapshot:
    ecosystem_id: int
    name: str
    ecosystem_type: str
    status: str
    health: EcosystemHealth
    pressure: EcosystemPressure
    risk: EcosystemRisk
    drifts: list[EcosystemDrift] = field(default_factory=list)
    member_counts: dict[str, int] = field(default_factory=dict)
    recent_events: int = 0


# ── DB helpers ────────────────────────────────────────────────────────────────


async def create_ecosystem(
    pool: asyncpg.Pool,
    owner_id: int,
    name: str,
    description: str = "",
    ecosystem_type: str = "custom",
    region: Optional[str] = None,
) -> int:
    """Создаёт новую экосистему. Возвращает id."""
    row = await pool.fetchrow(
        """INSERT INTO ecosystems (owner_id, name, description, ecosystem_type, region)
           VALUES ($1, $2, $3, $4, $5)
           RETURNING id""",
        owner_id,
        name,
        description,
        ecosystem_type,
        region,
    )
    return row["id"]


async def get_ecosystem(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int
) -> Optional[dict]:
    return await pool.fetchrow(
        "SELECT * FROM ecosystems WHERE id=$1 AND owner_id=$2",
        ecosystem_id,
        owner_id,
    )


async def list_ecosystems(
    pool: asyncpg.Pool, owner_id: int, status: str = "active"
) -> list[dict]:
    return await pool.fetch(
        """SELECT e.*,
                  (SELECT COUNT(*) FROM ecosystem_members m WHERE m.ecosystem_id=e.id) AS member_count
           FROM ecosystems e
           WHERE e.owner_id=$1 AND e.status=$2
           ORDER BY e.updated_at DESC""",
        owner_id,
        status,
    )


# Где лежит объект каждого рода и какая колонка хранит его владельца. Нужно,
# чтобы в экосистему нельзя было записать ЧУЖОЙ объект.
_MEMBER_OWNERSHIP = {
    "account": ("tg_accounts", "id", "owner_id"),
    "bot": ("managed_bots", "bot_id", "added_by"),
    "channel": ("managed_channels", "channel_id", "owner_id"),
    "group": ("managed_channels", "channel_id", "owner_id"),
}


async def object_belongs_to_someone_else(
    pool: asyncpg.Pool, owner_id: int, object_type: str, object_id: int
) -> bool:
    """Существует ли объект и принадлежит ли он не этому владельцу.

    Проверка именно «не чужое», а не «точно моё». Объекты часто добавляются в
    экосистему в тот же момент, когда создаются, и строка о них может ещё не
    лежать в базе — такой случай пропускаем. А вот существующий объект чужого
    владельца — это попытка присвоения, и её мы отбиваем.

    Зачем. Доступ к каналам, ботам и аккаунтам выдаётся в том числе «через
    экосистему»: объект виден, если он в экосистеме, которой владеет
    спрашивающий ИЛИ в которой лежит хоть один его объект. Значит, дописав
    чужой id в СВОЮ экосистему, посторонний получал чужой канал в свой список
    — а для ботов это ещё и расшифрованный токен.
    """
    spec = _MEMBER_OWNERSHIP.get((object_type or "").strip().lower())
    if not spec:
        return False
    table, id_col, owner_col = spec
    row = await pool.fetchrow(
        f"SELECT EXISTS(SELECT 1 FROM {table} WHERE {id_col}=$1) AS found, "
        f"       EXISTS(SELECT 1 FROM {table} WHERE {id_col}=$1 AND {owner_col}=$2) AS mine",
        int(object_id), int(owner_id),
    )
    if not row:
        return False
    return bool(row["found"]) and not bool(row["mine"])


async def add_member(
    pool: asyncpg.Pool,
    ecosystem_id: int,
    owner_id: int,
    object_type: str,
    object_id: int,
    role: str = "member",
) -> bool:
    """Добавляет объект в экосистему. True если добавлен, False если уже был.

    Чужой объект не добавляется никогда: экосистема раздаёт доступ, и запись в
    неё чужого id — это способ выдать себе права на чужое.
    """
    try:
        if await object_belongs_to_someone_else(pool, owner_id, object_type, object_id):
            log.warning(
                "ecosystem: попытка добавить чужой объект в экосистему "
                "eco=%s owner=%s %s#%s", ecosystem_id, owner_id, object_type, object_id,
            )
            # Это не опечатка пользователя: id объекта приходит из
            # callback_data, руками его не введёшь. Отказ остаётся в журнале.
            from database.db import record_manual_action

            await record_manual_action(
                pool, owner_id, "ecosystem_foreign_object_refused",
                target=f"eco:{ecosystem_id} {object_type}:{object_id}",
                result="refused",
            )
            return False
    except Exception as e:
        # Не смогли проверить — не добавляем: это гейт доступа, а не удобство.
        log.warning("ecosystem: проверка владения не удалась eco=%s: %s", ecosystem_id, e)
        return False
    try:
        await pool.execute(
            """INSERT INTO ecosystem_members (ecosystem_id, owner_id, object_type, object_id, role)
               VALUES ($1, $2, $3, $4, $5)
               ON CONFLICT (ecosystem_id, object_type, object_id) DO NOTHING""",
            ecosystem_id,
            owner_id,
            object_type,
            object_id,
            role,
        )
        return True
    except Exception as e:
        log.warning("ecosystem: add_member failed eco=%d: %s", ecosystem_id, e)
        return False


async def remove_member(
    pool: asyncpg.Pool,
    ecosystem_id: int,
    owner_id: int,
    object_type: str,
    object_id: int,
) -> None:
    await pool.execute(
        """DELETE FROM ecosystem_members
           WHERE ecosystem_id=$1 AND owner_id=$2
             AND object_type=$3 AND object_id=$4""",
        ecosystem_id,
        owner_id,
        object_type,
        object_id,
    )


async def get_members(
    pool: asyncpg.Pool, ecosystem_id: int, object_type: Optional[str] = None
) -> list[dict]:
    if object_type:
        return await pool.fetch(
            "SELECT * FROM ecosystem_members WHERE ecosystem_id=$1 AND object_type=$2 ORDER BY added_at",
            ecosystem_id,
            object_type,
        )
    return await pool.fetch(
        "SELECT * FROM ecosystem_members WHERE ecosystem_id=$1 ORDER BY object_type, added_at",
        ecosystem_id,
    )


async def record_event(
    pool: asyncpg.Pool,
    ecosystem_id: int,
    owner_id: int,
    event_type: str,
    title: str,
    severity: str = "info",
    details: Optional[dict] = None,
    object_type: Optional[str] = None,
    object_id: Optional[int] = None,
) -> None:
    try:
        await pool.execute(
            """INSERT INTO ecosystem_events
               (ecosystem_id, owner_id, event_type, severity, title, details, object_type, object_id)
               VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8)""",
            ecosystem_id,
            owner_id,
            event_type,
            severity,
            title,
            __import__("json").dumps(details or {}, ensure_ascii=False),
            object_type,
            object_id,
        )
    except Exception as e:
        log.debug("ecosystem record_event: %s", e)


async def delete_ecosystem(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int
) -> None:
    await pool.execute(
        "UPDATE ecosystems SET status='archived', updated_at=NOW() WHERE id=$1 AND owner_id=$2",
        ecosystem_id,
        owner_id,
    )


# ── Health computation ────────────────────────────────────────────────────────


async def compute_health(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int
) -> EcosystemHealth:
    """Вычисляет здоровье экосистемы из состояния её участников."""
    h = EcosystemHealth()
    try:
        # Accounts: health from tg_accounts + cooldown state
        acc_rows = await pool.fetch(
            """SELECT a.trust_score, a.is_active,
                      a.cooldown_until, a.flood_count_7d,
                      COALESCE(ah.health_score, 0.7) AS h_score
               FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               LEFT JOIN (
                   SELECT DISTINCT ON (account_id) account_id, health_score
                   FROM account_health_history ORDER BY account_id, recorded_at DESC
               ) ah ON ah.account_id=a.id
               WHERE m.ecosystem_id=$1 AND m.object_type='account' AND a.is_active=TRUE""",
            ecosystem_id,
        )
        h.account_count = len(acc_rows)
        if acc_rows:
            import datetime as _dt

            healthy = 0
            for r in acc_rows:
                cd = r["cooldown_until"]
                in_cd = (
                    cd
                    and (
                        cd.replace(tzinfo=None)
                        if hasattr(cd, "tzinfo") and cd.tzinfo
                        else cd
                    )
                    > _dt.datetime.utcnow()
                )
                restricted = (r["flood_count_7d"] or 0) > 3
                if not in_cd and not restricted:
                    healthy += 1
            h.healthy_accounts = healthy
            # numeric-колонки приходят из asyncpg как Decimal, а Decimal * float
            # бросает TypeError: на проде (13.12.2026) это обрывало расчёт
            # здоровья экосистемы целиком, и экран показывал умолчания.
            avg_trust = sum(float(r["trust_score"] or 0.5) for r in acc_rows) / len(acc_rows)
            avg_health = sum(float(r["h_score"] or 0.7) for r in acc_rows) / len(acc_rows)
            ready_ratio = healthy / len(acc_rows)
            h.health_score = round(
                avg_trust * 0.4 + avg_health * 0.35 + ready_ratio * 0.25, 3
            )
            # Аккаунты, не готовые к работе: кулдаун или >3 флудвейтов
            # за неделю. Имя поля историческое, журнал ограничений
            # (restriction_events) здесь не читается — экран обязан
            # называть это тем, что посчитано.
            h.restrictions_count = len(acc_rows) - healthy

        # Proxies: ratio active/total
        proxy_rows = await pool.fetch(
            """SELECT p.is_active, COALESCE(p.is_alive, TRUE) AS ok
               FROM ecosystem_members m
               JOIN user_proxies p ON p.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='proxy'""",
            ecosystem_id,
        )
        h.active_proxies = len(proxy_rows)
        if proxy_rows:
            h.healthy_proxies = sum(1 for r in proxy_rows if r["is_active"] and r["ok"])
            proxy_ratio = h.healthy_proxies / len(proxy_rows)
        else:
            proxy_ratio = 1.0  # no proxies = not counted as risk

        # Успешность операций за 7 дней. Запрос считает операции ВЛАДЕЛЬЦА, а не
        # экосистемы: в operation_queue нет ecosystem_id, привязать операцию к
        # экосистеме нечем. Раньше здесь стоял `owner_id=$2` при двух
        # аргументах — $1 не упоминался, Postgres не мог вывести его тип, и
        # запрос падал КАЖДЫЙ раз. Падение гасил общий `except` ниже, поэтому
        # всё, что считается после этой строки (надёжность, восстановление,
        # рост, стабильность), оставалось на умолчаниях 1.0 — экран показывал
        # владельцу 100% здоровья у любой экосистемы.
        op_row = await pool.fetchrow(
            """SELECT
                   COUNT(*) FILTER (WHERE status='done') AS done,
                   COUNT(*) AS total
               FROM operation_queue
               WHERE owner_id=$1
                 AND created_at > NOW() - INTERVAL '7 days'
                 AND status IN ('done', 'failed')""",
            owner_id,
        )
        if op_row and (op_row["total"] or 0) > 0:
            h.recent_op_success_rate = round((op_row["done"] or 0) / op_row["total"], 3)

        # Stability: based on variance of success rate and account churn
        h.stability_score = round(
            h.recent_op_success_rate * 0.5 + proxy_ratio * 0.3 + h.health_score * 0.2, 3
        )

        # Reliability: infra_memory for member accounts
        mem_rows = await pool.fetch(
            # В infra_memory_accounts нет ни success_rate, ни total_ops —
            # там счётчики successes/failures, и доля считается из них.
            """SELECT im.successes::float
                      / NULLIF(im.successes + im.failures, 0) AS success_rate
               FROM infra_memory_accounts im
               JOIN ecosystem_members m ON m.object_id=im.account_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND im.successes + im.failures >= 5""",
            ecosystem_id,
        )
        if mem_rows:
            avg_mem_rate = sum(float(r["success_rate"] or 0) for r in mem_rows) / len(mem_rows)
            h.reliability_score = round(avg_mem_rate, 3)
        else:
            h.reliability_score = h.health_score

        # Recovery: accounts with low cooldown history
        long_cd = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND a.cooldown_until > NOW() + INTERVAL '12 hours'""",
                ecosystem_id,
            )
            or 0
        )
        if h.account_count > 0:
            h.recovery_score = round(1.0 - min(long_cd / h.account_count, 1.0), 3)

        # Growth: new members in last 7 days / total
        new_members = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM ecosystem_members WHERE ecosystem_id=$1 AND added_at > NOW()-INTERVAL '7 days'",
                ecosystem_id,
            )
            or 0
        )
        total_members = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM ecosystem_members WHERE ecosystem_id=$1",
                ecosystem_id,
            )
            or 1
        )
        h.growth_score = round(min(new_members / max(total_members, 1), 1.0), 3)

    except Exception as e:
        # Не debug: сбой здесь означает, что часть показателей осталась на
        # умолчаниях 1.0, и экран без этого флага врёт владельцу.
        h.partial = True
        log.warning("compute_health eco=%d прерван: %s", ecosystem_id, e)

    return h


# ── Pressure computation ──────────────────────────────────────────────────────


async def compute_pressure(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int
) -> EcosystemPressure:
    p = EcosystemPressure()
    try:
        # Active operations for this owner
        active_ops = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND status='running'",
                owner_id,
            )
            or 0
        )
        p.active_tasks = active_ops

        # Cooldown ratio in ecosystem accounts
        acc_total = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account' AND a.is_active=TRUE""",
                ecosystem_id,
            )
            or 0
        )
        acc_cd = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND a.cooldown_until > NOW()""",
                ecosystem_id,
            )
            or 0
        )
        if acc_total > 0:
            p.cooldown_ratio = round(acc_cd / acc_total, 3)

        # Overloaded accounts (flood_count_7d > 5)
        p.overloaded_accounts = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND COALESCE(a.flood_count_7d, 0) > 5""",
                ecosystem_id,
            )
            or 0
        )

        # Overloaded proxies (need proxy_quality_log if available)
        p.overloaded_proxies = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN user_proxies pr ON pr.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='proxy'
                 AND pr.is_active=FALSE""",
                ecosystem_id,
            )
            or 0
        )

        # Operation density: ops last 24h / member account count
        ops_24h = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM operation_queue
               WHERE owner_id=$1 AND created_at > NOW()-INTERVAL '24 hours'""",
                owner_id,
            )
            or 0
        )
        p.operation_density = round(ops_24h / max(acc_total, 1), 2)

        # Score computation
        cooldown_component = p.cooldown_ratio * 40
        overload_component = min(p.overloaded_accounts / max(acc_total, 1), 1.0) * 25
        task_component = min(active_ops / 5, 1.0) * 20
        density_component = min(p.operation_density / 3, 1.0) * 15

        p.score = int(
            min(
                cooldown_component
                + overload_component
                + task_component
                + density_component,
                100,
            )
        )
        p.account_load = round(cooldown_component / 40, 3) if acc_total else 0.0

    except Exception as e:
        log.debug("compute_pressure eco=%d: %s", ecosystem_id, e)

    return p


# ── Risk computation ──────────────────────────────────────────────────────────


async def compute_risk(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int
) -> EcosystemRisk:
    r = EcosystemRisk()
    try:
        # Account risk: low trust + restrictions
        acc_rows = await pool.fetch(
            """SELECT a.trust_score, a.flood_count_7d,
                      a.cooldown_until > NOW() AS in_cooldown
               FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account' AND a.is_active""",
            ecosystem_id,
        )
        if acc_rows:
            low_trust = sum(1 for a in acc_rows if (a["trust_score"] or 0.5) < 0.4)
            in_cd = sum(1 for a in acc_rows if a["in_cooldown"])
            r.account_risk = round(
                (low_trust / len(acc_rows)) * 0.6 + (in_cd / len(acc_rows)) * 0.4,
                3,
            )
            if low_trust > 0:
                r.reasons.append(f"Аккаунтов с низким доверием: {low_trust}")
            if in_cd > 0:
                r.reasons.append(f"На кулдауне: {in_cd}/{len(acc_rows)} аккаунтов")

        # Operational risk: recent failure rate
        op_row = await pool.fetchrow(
            """SELECT
                   COUNT(*) FILTER (WHERE status='done') AS done,
                   COUNT(*) FILTER (WHERE status='failed') AS failed
               FROM operation_queue
               WHERE owner_id=$1 AND created_at > NOW()-INTERVAL '7 days'
                 AND status IN ('done', 'failed')""",
            owner_id,
        )
        if op_row:
            total = (op_row["done"] or 0) + (op_row["failed"] or 0)
            if total > 0:
                fail_rate = (op_row["failed"] or 0) / total
                r.operational_risk = round(fail_rate, 3)
                if fail_rate > 0.3:
                    r.reasons.append(
                        f"Высокий процент ошибок операций: {fail_rate:.0%}"
                    )

        # Infrastructure risk: pressure
        p = await compute_pressure(pool, ecosystem_id, owner_id)
        r.infrastructure_risk = round(p.score / 100, 3)
        if p.score >= 70:
            r.reasons.append(f"Высокий риск бана: {p.score}")

        # Proxy risk
        proxy_total = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN user_proxies pr ON pr.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='proxy'""",
                ecosystem_id,
            )
            or 0
        )
        proxy_bad = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN user_proxies pr ON pr.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='proxy' AND pr.is_active=FALSE""",
                ecosystem_id,
            )
            or 0
        )
        if proxy_total > 0:
            r.proxy_risk = round(proxy_bad / proxy_total, 3)
            if r.proxy_risk > 0.5:
                r.reasons.append(f"Проблемные прокси: {proxy_bad}/{proxy_total}")

        # Recovery risk: long cooldowns
        long_cd = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND a.cooldown_until > NOW()+INTERVAL '24 hours'""",
                ecosystem_id,
            )
            or 0
        )
        total_accs = len(acc_rows) if acc_rows else 1
        r.recovery_risk = round(min(long_cd / total_accs, 1.0), 3)
        if long_cd > 0:
            r.reasons.append(f"Длительный кулдаун (>24ч): {long_cd} аккаунтов")

    except Exception as e:
        log.debug("compute_risk eco=%d: %s", ecosystem_id, e)

    return r


# ── Drift detection ───────────────────────────────────────────────────────────


async def detect_drift(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int
) -> list[EcosystemDrift]:
    """Обнаруживает отклонения внутри экосистемы."""
    drifts: list[EcosystemDrift] = []
    try:
        # 1. Аккаунты без прокси в экосистемах где у других аккаунтов прокси есть
        acc_with_proxy = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND a.proxy_id IS NOT NULL""",
                ecosystem_id,
            )
            or 0
        )
        acc_without_proxy = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND a.proxy_id IS NULL AND a.is_active""",
                ecosystem_id,
            )
            or 0
        )
        if acc_with_proxy > 0 and acc_without_proxy > 0:
            drifts.append(
                EcosystemDrift(
                    drift_type="resource_gap",
                    object_type="account",
                    object_id=None,
                    description=f"{acc_without_proxy} аккаунтов без прокси, хотя в экосистеме использование прокси активно",
                    suggested_fix="Назначить прокси всем аккаунтам экосистемы",
                    auto_fixable=False,
                )
            )

        # 2. Аккаунты с trust < 0.3 в активной экосистеме
        low_trust_accs = await pool.fetch(
            """SELECT a.id, COALESCE(a.first_name, a.phone, 'id'||a.id::text) AS label,
                      a.trust_score
               FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND a.is_active AND COALESCE(a.trust_score, 0.5) < 0.3""",
            ecosystem_id,
        )
        for a in low_trust_accs[:3]:
            drifts.append(
                EcosystemDrift(
                    drift_type="config_deviation",
                    object_type="account",
                    object_id=a["id"],
                    description=f"Аккаунт {a['label']} доверие {a['trust_score']:.2f} — крайне низкое",
                    suggested_fix="Заменить аккаунт или назначить прогрев",
                    auto_fixable=False,
                )
            )

        # 3. Экосистема без аккаунтов
        acc_count = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members
               WHERE ecosystem_id=$1 AND object_type='account'""",
                ecosystem_id,
            )
            or 0
        )
        if acc_count == 0:
            drifts.append(
                EcosystemDrift(
                    drift_type="resource_gap",
                    object_type="account",
                    object_id=None,
                    description="Экосистема не содержит ни одного аккаунта",
                    suggested_fix="Добавить хотя бы один активный аккаунт",
                    auto_fixable=False,
                )
            )

        # 4. Заблокированные аккаунты в экосистеме
        banned_accs = await pool.fetch(
            """SELECT a.id, COALESCE(a.first_name, a.phone, 'id'||a.id::text) AS label
               FROM ecosystem_members m
               JOIN tg_accounts a ON a.id=m.object_id
               WHERE m.ecosystem_id=$1 AND m.object_type='account'
                 AND a.acc_status = 'banned'""",
            ecosystem_id,
        )
        for ba in banned_accs[:3]:
            drifts.append(
                EcosystemDrift(
                    drift_type="account_banned",
                    object_type="account",
                    object_id=ba["id"],
                    description=f"Аккаунт {ba['label']} заблокирован (banned)",
                    suggested_fix="Удалить аккаунт из экосистемы или заменить его",
                    auto_fixable=False,
                )
            )

        # 5. Экосистема без операций 7+ дней (застой)
        last_event = await pool.fetchval(
            """SELECT MAX(occurred_at) FROM ecosystem_events
               WHERE ecosystem_id=$1""",
            ecosystem_id,
        )
        from datetime import datetime as _dt_now, timezone as _tz

        if (
            last_event is None
            or (_dt_now.now(tz=_tz.utc) - last_event.astimezone(_tz.utc)).days >= 7
        ):
            drifts.append(
                EcosystemDrift(
                    drift_type="inactivity",
                    object_type=None,
                    object_id=None,
                    description="Нет активности в экосистеме более 7 дней",
                    suggested_fix="Запустите операцию или обновите статус экосистемы",
                    auto_fixable=False,
                )
            )

        # 6. Высокий cooldown ratio (>= 60% аккаунтов на cooldown)
        if acc_count > 0:
            cooling_count = (
                await pool.fetchval(
                    """SELECT COUNT(*) FROM ecosystem_members m
                   JOIN tg_accounts a ON a.id=m.object_id
                   WHERE m.ecosystem_id=$1 AND m.object_type='account'
                     AND a.is_active AND a.cooldown_until > NOW()""",
                    ecosystem_id,
                )
                or 0
            )
            cooldown_ratio = cooling_count / acc_count
            if cooldown_ratio >= 0.6:
                drifts.append(
                    EcosystemDrift(
                        drift_type="resource_pressure",
                        object_type="account",
                        object_id=None,
                        description=f"{cooling_count}/{acc_count} аккаунтов на cooldown ({cooldown_ratio:.0%})",
                        suggested_fix="Снизьте интенсивность операций или добавьте новые аккаунты",
                        auto_fixable=False,
                    )
                )

        # 7. Экосистема без каналов/групп и без ботов (пустая структура)
        channel_count = (
            await pool.fetchval(
                """SELECT COUNT(*) FROM ecosystem_members
               WHERE ecosystem_id=$1 AND object_type IN ('channel', 'group', 'bot')""",
                ecosystem_id,
            )
            or 0
        )
        if acc_count > 0 and channel_count == 0:
            drifts.append(
                EcosystemDrift(
                    drift_type="resource_gap",
                    object_type=None,
                    object_id=None,
                    description="В экосистеме нет каналов, групп или ботов",
                    suggested_fix="Добавьте каналы/группы/боты или запустите Global Presence",
                    auto_fixable=False,
                )
            )

        # Save all detected drifts to ecosystem_drift_log
        for d in drifts:
            try:
                await pool.execute(
                    """INSERT INTO ecosystem_drift_log
                       (ecosystem_id, owner_id, drift_type, object_type, object_id, description, suggested_fix, auto_fixable)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                       ON CONFLICT DO NOTHING""",
                    ecosystem_id,
                    owner_id,
                    d.drift_type,
                    d.object_type,
                    d.object_id,
                    d.description,
                    d.suggested_fix,
                    d.auto_fixable,
                )
            except Exception as e:
                log_exc_swallow(log, "detect_drift")

    except Exception as e:
        log.debug("detect_drift eco=%d: %s", ecosystem_id, e)

    return drifts


# ── Full snapshot ─────────────────────────────────────────────────────────────


async def get_snapshot(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int
) -> Optional[EcosystemSnapshot]:
    eco = await get_ecosystem(pool, ecosystem_id, owner_id)
    if not eco:
        return None

    health, pressure, risk, drifts = await asyncio.gather(
        compute_health(pool, ecosystem_id, owner_id),
        compute_pressure(pool, ecosystem_id, owner_id),
        compute_risk(pool, ecosystem_id, owner_id),
        detect_drift(pool, ecosystem_id, owner_id),
        return_exceptions=True,
    )

    if isinstance(health, asyncio.CancelledError):
        raise health
    if isinstance(health, BaseException):
        health = EcosystemHealth(partial=True)
    if isinstance(pressure, asyncio.CancelledError):
        raise pressure
    if isinstance(pressure, BaseException):
        pressure = EcosystemPressure()
    if isinstance(risk, asyncio.CancelledError):
        raise risk
    if isinstance(risk, BaseException):
        risk = EcosystemRisk()
    if isinstance(drifts, asyncio.CancelledError):
        raise drifts
    if isinstance(drifts, BaseException):
        drifts = []

    # Member counts by type
    counts_rows = await pool.fetch(
        """SELECT object_type, COUNT(*) AS cnt
           FROM ecosystem_members WHERE ecosystem_id=$1 GROUP BY object_type""",
        ecosystem_id,
    )
    member_counts = {r["object_type"]: r["cnt"] for r in counts_rows}

    # Recent events count
    recent_events = (
        await pool.fetchval(
            "SELECT COUNT(*) FROM ecosystem_events WHERE ecosystem_id=$1 AND occurred_at > NOW()-INTERVAL '7 days'",
            ecosystem_id,
        )
        or 0
    )

    # Cache scores in DB
    try:
        await pool.execute(
            """UPDATE ecosystems SET
               health_score=$3, stability_score=$4, reliability_score=$5,
               recovery_score=$6, growth_score=$7, pressure_score=$8,
               risk_level=$9, updated_at=NOW()
               WHERE id=$1 AND owner_id=$2""",
            ecosystem_id,
            owner_id,
            health.health_score,
            health.stability_score,
            health.reliability_score,
            health.recovery_score,
            health.growth_score,
            pressure.score,
            risk.level,
        )
    except Exception as e:
        log_exc_swallow(log, "get_snapshot")

    return EcosystemSnapshot(
        ecosystem_id=ecosystem_id,
        name=eco["name"],
        ecosystem_type=eco["ecosystem_type"],
        status=eco["status"],
        health=health,
        pressure=pressure,
        risk=risk,
        drifts=drifts,
        member_counts=member_counts,
        recent_events=recent_events,
    )


# ── Auto-discover members ─────────────────────────────────────────────────────


async def auto_discover_members(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int
) -> dict[str, int]:
    """Автоматически привязывает объекты к экосистеме через кластер или пулы.

    Возвращает словарь {object_type: добавлено_штук}.
    """
    eco = await get_ecosystem(pool, ecosystem_id, owner_id)
    if not eco:
        return {}

    added: dict[str, int] = {}

    try:
        # Accounts: по region если задан, иначе все активные без экосистемы
        if eco["region"]:
            acc_rows = await pool.fetch(
                """SELECT id FROM tg_accounts
                   WHERE owner_id=$1 AND is_active=TRUE
                     AND NOT EXISTS (
                         SELECT 1 FROM ecosystem_members em
                         WHERE em.object_type='account' AND em.object_id=tg_accounts.id
                     )
                   LIMIT 20""",
                owner_id,
            )
        else:
            acc_rows = await pool.fetch(
                """SELECT id FROM tg_accounts
                   WHERE owner_id=$1 AND is_active=TRUE
                     AND NOT EXISTS (
                         SELECT 1 FROM ecosystem_members em
                         WHERE em.object_type='account' AND em.object_id=tg_accounts.id
                     )
                   ORDER BY COALESCE(trust_score, 0.5) DESC
                   LIMIT 10""",
                owner_id,
            )
        n = 0
        for r in acc_rows:
            ok = await add_member(pool, ecosystem_id, owner_id, "account", r["id"])
            if ok:
                n += 1
        if n:
            added["account"] = n

        # Channels
        ch_rows = await pool.fetch(
            "SELECT DISTINCT channel_id AS id FROM managed_channels WHERE owner_id=$1 LIMIT 20",
            owner_id,
        )
        n = 0
        for r in ch_rows:
            ok = await add_member(pool, ecosystem_id, owner_id, "channel", r["id"])
            if ok:
                n += 1
        if n:
            added["channel"] = n

        # Bots
        bot_rows = await pool.fetch(
            "SELECT bot_id AS id FROM managed_bots WHERE added_by=$1 AND is_active LIMIT 10",
            owner_id,
        )
        n = 0
        for r in bot_rows:
            ok = await add_member(pool, ecosystem_id, owner_id, "bot", r["id"])
            if ok:
                n += 1
        if n:
            added["bot"] = n

    except Exception as e:
        log.debug("auto_discover eco=%d: %s", ecosystem_id, e)

    return added


# ── Format helpers ────────────────────────────────────────────────────────────


def format_snapshot(snap: EcosystemSnapshot) -> str:
    """Форматирует полный снимок экосистемы для Telegram HTML."""
    type_labels = {
        "custom": "Пользовательская",
        "regional": "Региональная",
        "global_presence": "Глобальное присутствие",
        "media_network": "Медиасеть",
        "strike_network": "Strike-сеть",
    }
    eco_type = type_labels.get(snap.ecosystem_type, snap.ecosystem_type)

    members_str = (
        " | ".join(
            f"{_type_icon(t)} {c}" for t, c in snap.member_counts.items() if c > 0
        )
        or "—"
    )

    lines = [
        f"🌐 <b>{html.escape(snap.name)}</b>",
        f"<i>{eco_type}</i>  •  {members_str}",
        "",
        "📊 <b>Здоровье</b>",
        f"  {snap.health.grade} ({snap.health.overall:.0%})",
        f"  Аккаунтов: {snap.health.healthy_accounts}/{snap.health.account_count} готовы",
        f"  Успешность операций: {snap.health.recent_op_success_rate:.0%}",
        "",
        f"⚡ <b>Риск бана</b>  {snap.pressure.emoji} {snap.pressure.score}/100",
        f"  {snap.pressure.level}",
    ]
    if snap.pressure.active_tasks:
        lines.append(f"  Активных задач: {snap.pressure.active_tasks}")
    if snap.pressure.overloaded_accounts:
        lines.append(f"  Перегруженных аккаунтов: {snap.pressure.overloaded_accounts}")

    lines += [
        "",
        f"⚠️ <b>Риск</b>  {snap.risk.level_label}",
    ]
    for reason in snap.risk.reasons[:3]:
        lines.append(f"  • {html.escape(reason)}")

    if snap.drifts:
        lines.append(f"\n🔀 <b>Дрейф</b>  {len(snap.drifts)} проблем")
        for d in snap.drifts[:2]:
            lines.append(f"  • {html.escape(d.description[:80])}")

    if snap.recent_events:
        lines.append(f"\n📋 Событий за 7 дней: {snap.recent_events}")

    return "\n".join(lines)


def _type_icon(object_type: str) -> str:
    return {
        "account": "📱",
        "channel": "📡",
        "group": "👥",
        "bot": "🤖",
        "proxy": "🌐",
    }.get(object_type, "•")


def format_health_bar(score: float, width: int = 8) -> str:
    filled = round(score * width)
    return "█" * filled + "░" * (width - filled)


def format_risk_reasons(risk: EcosystemRisk) -> str:
    if not risk.reasons:
        return "Критических проблем нет"
    return "\n".join(f"• {html.escape(r)}" for r in risk.reasons[:5])


# ── DNA Templates ─────────────────────────────────────────────────────────────


async def create_dna(
    pool: asyncpg.Pool,
    owner_id: int,
    name: str,
    dna_type: str,
    description: str = "",
    template_data: Optional[dict] = None,
    is_public: bool = False,
) -> int:
    """Создаёт DNA-шаблон. Возвращает id."""
    import json as _json

    row = await pool.fetchrow(
        """INSERT INTO ecosystem_dna (owner_id, name, dna_type, description, template_data, is_public)
           VALUES ($1, $2, $3, $4, $5::jsonb, $6) RETURNING id""",
        owner_id,
        name,
        dna_type,
        description,
        _json.dumps(template_data or {}, ensure_ascii=False),
        is_public,
    )
    return row["id"]


async def list_dna(pool: asyncpg.Pool, owner_id: int) -> list[dict]:
    """Список DNA-шаблонов владельца (+ публичные)."""
    rows = await pool.fetch(
        """SELECT * FROM ecosystem_dna
           WHERE owner_id=$1 OR is_public=TRUE
           ORDER BY created_at DESC""",
        owner_id,
    )
    return [dict(r) for r in rows]


async def get_dna(pool: asyncpg.Pool, dna_id: int, owner_id: int) -> Optional[dict]:
    row = await pool.fetchrow(
        "SELECT * FROM ecosystem_dna WHERE id=$1 AND (owner_id=$2 OR is_public=TRUE)",
        dna_id,
        owner_id,
    )
    return dict(row) if row else None


async def delete_dna(pool: asyncpg.Pool, dna_id: int, owner_id: int) -> None:
    await pool.execute(
        "DELETE FROM ecosystem_dna WHERE id=$1 AND owner_id=$2",
        dna_id,
        owner_id,
    )


async def capture_dna_from_ecosystem(
    pool: asyncpg.Pool,
    ecosystem_id: int,
    owner_id: int,
    name: str,
    dna_type: str = "custom",
) -> int:
    """Снимает DNA-слепок с текущего состояния экосистемы. Возвращает dna_id.

    dna_type: "custom" | "regional" | "publishing" | "visibility"
    """
    eco = await get_ecosystem(pool, ecosystem_id, owner_id)
    if not eco:
        raise ValueError(f"Ecosystem {ecosystem_id} not found")

    counts_rows = await pool.fetch(
        """SELECT object_type, COUNT(*) AS cnt
           FROM ecosystem_members WHERE ecosystem_id=$1 GROUP BY object_type""",
        ecosystem_id,
    )
    member_counts = {r["object_type"]: r["cnt"] for r in counts_rows}

    import json as _json

    meta = eco.get("meta") or {}
    if isinstance(meta, str):
        try:
            meta = _json.loads(meta)
        except Exception:
            meta = {}

    template_data: dict = {
        "ecosystem_type": eco["ecosystem_type"],
        "description": eco.get("description", ""),
        "region": eco.get("region"),
        "member_counts": member_counts,
        "meta": meta,
        "source_ecosystem_id": ecosystem_id,
    }

    # Type-specific enrichment
    if dna_type == "regional":
        template_data["region_detail"] = eco.get("region") or ""
        try:
            geo_rows = await pool.fetch(
                "SELECT DISTINCT geo_selection->>'geo_preset' AS geo_preset "
                "FROM global_presence_plans "
                "WHERE ecosystem_id=$1 AND geo_selection->>'geo_preset' IS NOT NULL LIMIT 5",
                ecosystem_id,
            )
            if geo_rows:
                template_data["geo_presets"] = [r["geo_preset"] for r in geo_rows]
        except Exception as e:
            log_exc_swallow(log, "auto_remove_dead_channels: delete operation")

    elif dna_type == "publishing":
        try:
            chan_rows = await pool.fetch(
                "SELECT em.object_id FROM ecosystem_members em "
                "WHERE em.ecosystem_id=$1 AND em.object_type='channel' LIMIT 10",
                ecosystem_id,
            )
            tpl_rows = await pool.fetch(
                "SELECT id, title FROM post_templates WHERE owner_id=$1 LIMIT 5",
                owner_id,
            )
            template_data["publishing_channels"] = [r["object_id"] for r in chan_rows]
            template_data["templates"] = [
                {"id": r["id"], "title": r["title"]} for r in tpl_rows
            ]
        except Exception as e:
            log_exc_swallow(log, "clone_ecosystem")

    elif dna_type == "visibility":
        try:
            health = await compute_health(pool, ecosystem_id, owner_id)
            template_data["health_snapshot"] = {
                "health_score": round(health.health_score, 3),
                "stability_score": round(health.stability_score, 3),
                "account_count": health.account_count,
                "healthy_accounts": health.healthy_accounts,
            }
        except Exception as e:
            log_exc_swallow(log, "capture_dna_from_ecosystem")

    actual_type = (
        dna_type
        if dna_type in ("regional", "publishing", "visibility", "custom")
        else "custom"
    )
    return await create_dna(
        pool,
        owner_id,
        name,
        actual_type,
        description=f"Снято с экосистемы: {eco['name']}",
        template_data=template_data,
    )


async def apply_dna_to_ecosystem(
    pool: asyncpg.Pool,
    dna_id: int,
    ecosystem_id: int,
    owner_id: int,
) -> dict:
    """Применяет DNA-шаблон к экосистеме (тип, регион, описание).
    Возвращает словарь с тем что было изменено."""
    dna = await get_dna(pool, dna_id, owner_id)
    if not dna:
        raise ValueError(f"DNA {dna_id} not found")

    import json as _json

    td = dna.get("template_data") or {}
    if isinstance(td, str):
        try:
            td = _json.loads(td)
        except Exception:
            td = {}

    changes: dict[str, str] = {}

    eco_type = td.get("ecosystem_type")
    region = td.get("region")

    if eco_type:
        await pool.execute(
            "UPDATE ecosystems SET ecosystem_type=$1, updated_at=now() WHERE id=$2 AND owner_id=$3",
            eco_type,
            ecosystem_id,
            owner_id,
        )
        changes["ecosystem_type"] = eco_type

    if region:
        await pool.execute(
            "UPDATE ecosystems SET region=$1, updated_at=now() WHERE id=$2 AND owner_id=$3",
            region,
            ecosystem_id,
            owner_id,
        )
        changes["region"] = region

    # Link dna_id to ecosystem
    await pool.execute(
        "UPDATE ecosystems SET dna_id=$1, updated_at=now() WHERE id=$2 AND owner_id=$3",
        dna_id,
        ecosystem_id,
        owner_id,
    )
    changes["dna_id"] = str(dna_id)

    await record_event(
        pool,
        ecosystem_id,
        owner_id,
        "dna_applied",
        f"Применена DNA: {dna['name']}",
        severity="info",
        details={"dna_id": dna_id, "changes": changes},
    )
    return changes


# ── Clone ─────────────────────────────────────────────────────────────────────


async def clone_ecosystem(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int, new_name: str
) -> int:
    """Клонирует экосистему: создаёт новую с теми же настройками и составом.
    Возвращает id новой экосистемы."""
    eco = await get_ecosystem(pool, ecosystem_id, owner_id)
    if not eco:
        raise ValueError(f"Ecosystem {ecosystem_id} not found")

    new_id = await create_ecosystem(
        pool,
        owner_id,
        new_name,
        description=f"Клон: {eco.get('description', '')}",
        ecosystem_type=eco["ecosystem_type"],
        region=eco.get("region"),
    )

    # Copy all members
    members = await get_members(pool, ecosystem_id)
    for m in members:
        try:
            await add_member(
                pool,
                new_id,
                owner_id,
                m["object_type"],
                m["object_id"],
                m.get("role", "member"),
            )
        except Exception as e:
            log_exc_swallow(log, "capture_dna_from_ecosystem")

    await record_event(
        pool,
        new_id,
        owner_id,
        "cloned",
        f"Клонирована из экосистемы #{ecosystem_id}: {eco['name']}",
        severity="info",
        details={"source_ecosystem_id": ecosystem_id},
    )
    return new_id


# ── Sync scores ───────────────────────────────────────────────────────────────


# ── Раздробленность инфраструктуры (ТЗ 27.05, раздел 11) ─────────────────────

_FRAG_SQL = """
WITH eco AS (
    SELECT id FROM ecosystems WHERE owner_id=$1 AND COALESCE(status, 'active') <> 'archived'
), mem AS (
    SELECT em.ecosystem_id, em.object_type, em.object_id
    FROM ecosystem_members em JOIN eco ON eco.id = em.ecosystem_id
    WHERE em.owner_id=$1
)
SELECT
    (SELECT COUNT(*) FROM eco) AS ecosystems,
    (SELECT COUNT(DISTINCT mc.channel_id) FROM managed_channels mc
      WHERE mc.owner_id=$1 AND NOT EXISTS (
        SELECT 1 FROM mem WHERE mem.object_type IN ('channel', 'group')
          AND mem.object_id = mc.channel_id)) AS loose_channels,
    (SELECT COUNT(*) FROM managed_bots mb
      WHERE mb.added_by=$1 AND mb.is_active AND NOT EXISTS (
        SELECT 1 FROM mem WHERE mem.object_type = 'bot' AND mem.object_id = mb.bot_id)) AS loose_bots,
    (SELECT COUNT(*) FROM tg_accounts a
      WHERE a.owner_id=$1 AND a.is_active AND NOT EXISTS (
        SELECT 1 FROM mem WHERE mem.object_type = 'account' AND mem.object_id = a.id)) AS loose_accounts,
    (SELECT COUNT(DISTINCT mc.channel_id) FROM managed_channels mc
       JOIN mem ch ON ch.object_type IN ('channel', 'group') AND ch.object_id = mc.channel_id
       JOIN mem ac ON ac.object_type = 'account' AND ac.object_id = mc.acc_id
      WHERE mc.owner_id=$1 AND ac.ecosystem_id <> ch.ecosystem_id
        AND NOT EXISTS (SELECT 1 FROM mem same WHERE same.object_type = 'account'
                          AND same.object_id = mc.acc_id
                          AND same.ecosystem_id = ch.ecosystem_id)) AS split_channels
"""


async def fragmentation(pool: asyncpg.Pool, owner_id: int) -> dict[str, int]:
    """Где инфраструктура владельца раздроблена (ТЗ 27.05, раздел 11:
    «infrastructure fragmentation», «where fragmentation exists»).

    Два факта, оба только чтением:
      * ресурсы вне экосистем — каналы и группы, боты и живые аккаунты, которые
        не входят ни в одну экосистему владельца. Массовое действие «по
        экосистеме» их не возьмёт, а здоровье и давление экосистем их не видят;
      * разорванные связи — канал в одной экосистеме, а его аккаунт-админ
        только в другой: тронь одну экосистему, и просядет вторая.
    Пока экосистем нет, раздробленности нет (нечего дробить): вернётся нули.
    """
    row = await pool.fetchrow(_FRAG_SQL, owner_id)
    out = {k: int((row or {}).get(k) or 0) for k in
           ("ecosystems", "loose_channels", "loose_bots", "loose_accounts", "split_channels")}
    if not out["ecosystems"]:
        return {k: 0 for k in out}
    return out


async def sync_ecosystem_scores(
    pool: asyncpg.Pool,
    ecosystem_id: int,
    owner_id: int,
) -> dict:
    """Пересчитывает и сохраняет health/pressure/risk/growth в строке экосистемы.
    Возвращает обновлённые значения."""
    health, pressure, risk = await asyncio.gather(
        compute_health(pool, ecosystem_id, owner_id),
        compute_pressure(pool, ecosystem_id, owner_id),
        compute_risk(pool, ecosystem_id, owner_id),
        return_exceptions=True,
    )

    if isinstance(health, asyncio.CancelledError):
        raise health
    if isinstance(health, BaseException):
        health = EcosystemHealth(partial=True)
    if isinstance(pressure, asyncio.CancelledError):
        raise pressure
    if isinstance(pressure, BaseException):
        pressure = EcosystemPressure()
    if isinstance(risk, asyncio.CancelledError):
        raise risk
    if isinstance(risk, BaseException):
        risk = EcosystemRisk()

    await pool.execute(
        """UPDATE ecosystems SET
               health_score      = $1,
               stability_score   = $2,
               reliability_score = $3,
               recovery_score    = $4,
               growth_score      = $5,
               pressure_score    = $6,
               risk_level        = $7,
               updated_at        = now()
           WHERE id=$8 AND owner_id=$9""",
        health.health_score,
        health.stability_score,
        health.reliability_score,
        health.recovery_score,
        health.growth_score,
        pressure.score,
        risk.level,
        ecosystem_id,
        owner_id,
    )

    await record_event(
        pool,
        ecosystem_id,
        owner_id,
        "scores_synced",
        "Метрики экосистемы синхронизированы",
        severity="info",
        details={
            "health": round(health.overall, 3),
            "pressure": pressure.score,
            "risk": risk.level,
        },
    )

    return {
        "health": round(health.overall, 3),
        "pressure": pressure.score,
        "risk_level": risk.level,
        "stability": round(health.stability_score, 3),
        "reliability": round(health.reliability_score, 3),
    }


# ── Member Sync Engine ────────────────────────────────────────────────────────


def _proxy_label(row, oid) -> str:
    """Как назвать прокси в отчёте синхронизации — через общую дверь показа.

    Раньше здесь стояло `row["proxy_url"]` прямо из базы, а колонка хранится
    ЗАШИФРОВАННОЙ (token_vault): в отчёте стоял кусок шифротекста «ENC:8f2a…»,
    то есть владелец не мог отличить один свой прокси от другого — и это при
    том, что расшифрованный адрес нёс бы логин и пароль, которым в отчёте
    делать нечего. `proxy_hygiene.proxy_display` решает оба: свой ярлык, иначе
    адрес без логина-пароля.
    """
    from services.proxy_hygiene import proxy_display

    try:
        if not (row.get("label") or row["proxy_url"]):
            # `proxy_display` отдаёт здесь «без названия» — для карточки прокси
            # это верно, а в отчёте о составе так назвались бы ВСЕ такие
            # строки, и владелец не отличил бы их друг от друга.
            return f"proxy#{oid}"
        return proxy_display(row["proxy_url"], row.get("label")) or f"proxy#{oid}"
    except Exception:  # отчёт не должен падать из-за подписи одной строки
        return f"proxy#{oid}"


async def sync_ecosystem_members(
    pool: asyncpg.Pool,
    ecosystem_id: int,
    owner_id: int,
) -> dict:
    """Проверяет актуальность участников экосистемы по данным БД.

    Для каждого типа объектов сверяет текущее состояние:
    - account: is_active, is_banned, trust_score
    - proxy: is_active, fail_count
    - channel/group/bot: существование в соответствующей таблице

    Возвращает diff: {"stale": [...], "ok": [...], "removed": int}
    """
    members = await get_members(pool, ecosystem_id)
    stale: list[dict] = []
    ok_count = 0
    removed_count = 0

    # Один запрос на ТИП объекта, а не на участника. Раньше цикл делал fetchrow
    # на каждого участника плюс отдельный DELETE на каждого выпавшего:
    # экосистема на триста аккаунтов — это триста обращений к базе подряд,
    # и всё это внутри запроса владельца.
    #
    # Сбой выборки типа НЕ означает «участников больше нет»: при пустой карте
    # цикл удалил бы из экосистемы всех. Поэтому тип с упавшей выборкой
    # пропускается целиком (fail-open) — лучше несинхронизированный отчёт, чем
    # вычищенная по ошибке базы экосистема.
    _by_type: dict[str, list[int]] = {}
    for _m in members:
        try:
            _by_type.setdefault(_m["object_type"], []).append(int(_m["object_id"]))
        except (TypeError, ValueError):
            continue

    _accounts: dict[int, dict] = {}
    _proxies: dict[int, dict] = {}
    _alive_channels: set[int] = set()
    _alive_bots: set[int] = set()
    _failed_types: set[str] = set()

    async def _prefetch(types: tuple[str, ...], sql: str, sink) -> None:
        ids = sorted({i for t in types for i in _by_type.get(t, [])})
        if not ids:
            return
        try:
            for r in await pool.fetch(sql, ids, owner_id):
                sink(r)
        except Exception as e:
            _failed_types.update(types)
            log.warning("sync_members eco=%d: выборка %s не удалась (%s) — "
                        "участники этих типов пропущены, ничего не удаляем",
                        ecosystem_id, "/".join(types), e)

    await _prefetch(
        ("account",),
        "SELECT id, is_active, acc_status, trust_score, "
        "COALESCE(first_name, phone, 'id'||id::text) AS label "
        "FROM tg_accounts WHERE id = ANY($1::bigint[]) AND owner_id=$2",
        lambda r: _accounts.__setitem__(int(r["id"]), dict(r)),
    )
    await _prefetch(
        ("proxy",),
        "SELECT id, is_active, is_alive, proxy_url, label FROM user_proxies "
        "WHERE id = ANY($1::bigint[]) AND owner_id=$2",
        lambda r: _proxies.__setitem__(int(r["id"]), dict(r)),
    )
    # Каналы живут в двух таблицах (managed_channels по channel_id и
    # tg_channels по id) — объединение, как и было в поштучной проверке.
    await _prefetch(
        ("channel", "group"),
        "SELECT channel_id AS oid FROM managed_channels "
        "WHERE channel_id = ANY($1::bigint[]) AND owner_id=$2",
        lambda r: _alive_channels.add(int(r["oid"])),
    )
    await _prefetch(
        ("channel", "group"),
        "SELECT id AS oid FROM tg_channels WHERE id = ANY($1::bigint[]) AND owner_id=$2",
        lambda r: _alive_channels.add(int(r["oid"])),
    )
    await _prefetch(
        ("bot",),
        "SELECT bot_id AS oid FROM managed_bots "
        "WHERE bot_id = ANY($1::bigint[]) AND added_by=$2",
        lambda r: _alive_bots.add(int(r["oid"])),
    )

    # Удаления копятся и уходят одним запросом на тип.
    to_delete: dict[str, list[int]] = {}

    for m in members:
        otype = m["object_type"]
        oid = m["object_id"]
        if otype in _failed_types:
            continue

        try:
            if otype == "account":
                row = _accounts.get(int(oid))
                if not row:
                    removed_count += 1
                    to_delete.setdefault(otype, []).append(int(oid))
                elif row["acc_status"] == "banned":
                    stale.append(
                        {
                            "type": otype,
                            "id": oid,
                            "label": row["label"],
                            "issue": "заблокирован",
                        }
                    )
                elif not row["is_active"]:
                    stale.append(
                        {
                            "type": otype,
                            "id": oid,
                            "label": row["label"],
                            "issue": "неактивен",
                        }
                    )
                elif (row["trust_score"] or 0.5) < 0.25:
                    stale.append(
                        {
                            "type": otype,
                            "id": oid,
                            "label": row["label"],
                            "issue": f"доверие {row['trust_score']:.2f} — критически низкое",
                        }
                    )
                else:
                    ok_count += 1

            elif otype == "proxy":
                row = _proxies.get(int(oid))
                if not row:
                    removed_count += 1
                    to_delete.setdefault(otype, []).append(int(oid))
                elif not row["is_active"]:
                    stale.append(
                        {
                            "type": otype,
                            "id": oid,
                            "label": _proxy_label(row, oid),
                            "issue": "прокси неактивен",
                        }
                    )
                elif row["is_alive"] is False:
                    stale.append(
                        {
                            "type": otype,
                            "id": oid,
                            "label": _proxy_label(row, oid),
                            "issue": "прокси недоступен (is_alive=False)",
                        }
                    )
                else:
                    ok_count += 1

            elif otype in ("channel", "group"):
                # Канал может лежать в managed_channels (по channel_id) или в
                # tg_channels (по id) — выше собрано объединение обеих таблиц,
                # как и было в поштучной проверке.
                if int(oid) not in _alive_channels:
                    removed_count += 1
                    to_delete.setdefault(otype, []).append(int(oid))
                else:
                    ok_count += 1

            elif otype == "bot":
                if int(oid) not in _alive_bots:
                    removed_count += 1
                    to_delete.setdefault(otype, []).append(int(oid))
                else:
                    ok_count += 1
            else:
                ok_count += 1

        except Exception as e:
            log.debug("sync_members eco=%d obj=%s/%d: %s", ecosystem_id, otype, oid, e)

    for _otype, _ids in to_delete.items():
        try:
            await pool.execute(
                "DELETE FROM ecosystem_members WHERE ecosystem_id=$1 AND object_type=$2 "
                "AND object_id = ANY($3::bigint[])",
                ecosystem_id, _otype, _ids,
            )
        except Exception as e:
            # Не удалилось — не врать в отчёте, что удалено.
            removed_count -= len(_ids)
            log.warning("sync_members eco=%d: удаление %s×%d не удалось: %s",
                        ecosystem_id, _otype, len(_ids), e)

    await record_event(
        pool,
        ecosystem_id,
        owner_id,
        "sync",
        f"Синхронизация: OK={ok_count}, устаревших={len(stale)}, удалено={removed_count}",
        severity="info" if not stale else "warning",
        details={"ok": ok_count, "stale": len(stale), "removed": removed_count},
    )
    return {"ok": ok_count, "stale": stale, "removed": removed_count}


# ── Ecosystem Recommendations ─────────────────────────────────────────────────


async def generate_recommendations(
    pool: asyncpg.Pool,
    ecosystem_id: int,
    owner_id: int,
) -> list[dict]:
    """Генерирует список конкретных рекомендаций для экосистемы.

    Каждая рекомендация: {"priority": "high"|"medium"|"low", "icon": str,
                           "title": str, "action": str}
    """
    recs: list[dict] = []
    try:
        health, pressure, risk = await asyncio.gather(
            compute_health(pool, ecosystem_id, owner_id),
            compute_pressure(pool, ecosystem_id, owner_id),
            compute_risk(pool, ecosystem_id, owner_id),
            return_exceptions=True,
        )
        if isinstance(health, asyncio.CancelledError):
            raise health
        if isinstance(health, BaseException):
            health = EcosystemHealth(partial=True)
        if isinstance(pressure, asyncio.CancelledError):
            raise pressure
        if isinstance(pressure, BaseException):
            pressure = EcosystemPressure()
        if isinstance(risk, asyncio.CancelledError):
            raise risk
        if isinstance(risk, BaseException):
            risk = EcosystemRisk()

        counts_rows = await pool.fetch(
            "SELECT object_type, COUNT(*) AS cnt FROM ecosystem_members WHERE ecosystem_id=$1 GROUP BY object_type",
            ecosystem_id,
        )
        counts = {r["object_type"]: r["cnt"] for r in counts_rows}
        acc_count = counts.get("account", 0)
        channel_count = counts.get("channel", 0) + counts.get("group", 0)
        proxy_count = counts.get("proxy", 0)

        # Health recommendations
        if health.overall < 0.35:
            recs.append(
                {
                    "priority": "high",
                    "icon": "🔴",
                    "title": f"Критическое здоровье ({int(health.overall * 100)}%)",
                    "action": "Замените или восстановите проблемные аккаунты",
                }
            )
        elif health.overall < 0.6:
            recs.append(
                {
                    "priority": "medium",
                    "icon": "🟡",
                    "title": f"Здоровье ниже нормы ({int(health.overall * 100)}%)",
                    "action": "Запустите прогрев аккаунтов или добавьте новые",
                }
            )

        # Pressure recommendations
        if pressure.score >= 80:
            recs.append(
                {
                    "priority": "high",
                    "icon": "⚡",
                    "title": f"Критический риск бана ({pressure.score}/100)",
                    "action": "Снизьте интенсивность операций или добавьте аккаунты",
                }
            )
        elif pressure.score >= 60:
            recs.append(
                {
                    "priority": "medium",
                    "icon": "⚡",
                    "title": f"Повышенный риск бана ({pressure.score}/100)",
                    "action": "Распределите операции на большее число аккаунтов",
                }
            )

        # Risk recommendations
        if risk.level == "critical":
            reason = risk.reasons[0] if risk.reasons else "Множественные факторы"
            recs.append(
                {
                    "priority": "high",
                    "icon": "🚨",
                    "title": f"Критический риск: {reason}",
                    "action": "Приостановите операции до устранения причин риска",
                }
            )

        # Structure recommendations
        if acc_count == 0:
            recs.append(
                {
                    "priority": "high",
                    "icon": "📱",
                    "title": "Нет аккаунтов в экосистеме",
                    "action": "Добавьте активные аккаунты через 👥 Участники",
                }
            )
        elif acc_count < 3:
            recs.append(
                {
                    "priority": "medium",
                    "icon": "📱",
                    "title": f"Мало аккаунтов ({acc_count})",
                    "action": "Добавьте аккаунты для устойчивости операций",
                }
            )

        if proxy_count == 0 and acc_count > 0:
            recs.append(
                {
                    "priority": "medium",
                    "icon": "🌐",
                    "title": "Аккаунты без прокси",
                    "action": "Назначьте прокси для снижения риска блокировок",
                }
            )

        if channel_count == 0 and acc_count > 0:
            recs.append(
                {
                    "priority": "low",
                    "icon": "📡",
                    "title": "Нет каналов или групп в экосистеме",
                    "action": "Создайте каналы через Channel Factory или запустите Global Presence",
                }
            )

        if health.growth_score < 0.1 and acc_count > 0:
            recs.append(
                {
                    "priority": "low",
                    "icon": "📈",
                    "title": "Нулевой рост экосистемы",
                    "action": "Запустите операции — публикации, вступления, DM-кампанию",
                }
            )

        if not recs:
            recs.append(
                {
                    "priority": "low",
                    "icon": "✅",
                    "title": "Экосистема в хорошем состоянии",
                    "action": "Продолжайте текущую стратегию",
                }
            )

    except Exception as e:
        log.debug("generate_recommendations eco=%d: %s", ecosystem_id, e)

    # Sort: high → medium → low
    _order = {"high": 0, "medium": 1, "low": 2}
    recs.sort(key=lambda r: _order.get(r["priority"], 3))


# ── Auto-Management (автоуправление экосистемами) ───────────────────────────
# Автоматическое обнаружение связей, добавление каналов, балансировка контента.
#
# auto_discover_members ЗДЕСЬ БЫЛ ВТОРОЙ РАЗ определён (дубль имени тенил
# первую версию выше, строка ~1009, — Python молча берёт последнее
# объявление). Обе версии делали похожее, но с НЕСОВМЕСТИМЫМ форматом
# ответа: первая — {object_type: count} (например {"channel": 5, "bot": 2}),
# эта — {"added": N, "skipped": M, "total": K}. Все РЕАЛЬНЫЕ вызывающие
# (services/mini_app_api.py:ecosystem_auto_discover,
# bot/handlers/ecosystems.py — 3 места) читают результат по object_type
# (`added[t]`, `sum(v for v in added.values())`) — то есть рассчитаны на
# ПЕРВУЮ версию, а получали (из-за тени) ВТОРУЮ. На проде это означало: бот
# всегда писал «объекты добавлены вручную» после авто-обнаружения, даже
# когда объекты реально добавились, а мини-апп считал total суммированием
# added+skipped+total вместо реального числа добавленных. Дубль удалён,
# вызывающие снова получают ожидаемый формат.


async def balance_content(pool: asyncpg.Pool, ecosystem_id: int, owner_id: int) -> dict:
    """Analyze content distribution across ecosystem members.
    
    Returns {balanced: bool, distribution: dict, recommendations: list}
    """
    try:
        # Get member activity data
        members = await pool.fetch(
            # Колонки last_activity_at у участника нет: время присоединения —
            # единственная отметка времени в ecosystem_members.
            """SELECT m.object_id, m.object_type, m.added_at AS last_activity
               FROM ecosystem_members m
               WHERE m.ecosystem_id=$1""",
            ecosystem_id,
        )
        
        if not members:
            return {"balanced": True, "distribution": {}, "recommendations": []}
        
        # Analyze activity distribution
        from datetime import datetime, timezone
        now = datetime.now(tz=timezone.utc)
        active_count = 0
        inactive_count = 0
        
        for m in members:
            if m["last_activity"] and (now - m["last_activity"]).days < 7:
                active_count += 1
            else:
                inactive_count += 1
        
        total = len(members)
        active_ratio = active_count / total if total > 0 else 0
        
        recommendations = []
        if active_ratio < 0.3:
            recommendations.append({
                "type": "boost_activity",
                "message": f"Только {active_ratio:.0%} участников активны за неделю",
                "action": "Запустите публикации или DM-кампанию",
            })
        
        if inactive_count > active_count:
            recommendations.append({
                "type": "prune_inactive",
                "message": f"{inactive_count} неактивных участников",
                "action": "Рассмотрите удаление неактивных элементов",
            })
        
        return {
            "balanced": active_ratio >= 0.5,
            "distribution": {"active": active_count, "inactive": inactive_count, "total": total},
            "recommendations": recommendations,
        }
    except Exception as e:
        log.warning("balance_content failed for eco=%d: %s", ecosystem_id, e)
        return {"balanced": True, "distribution": {}, "recommendations": []}


# ── Channel Relationship Discovery ────────────────────────────────────────────


async def discover_channel_relationships(pool: asyncpg.Pool, owner_id: int) -> list[dict]:
    channels = await pool.fetch(
        """SELECT DISTINCT channel_id, COALESCE(title, username, channel_id::text) AS label
           FROM managed_channels WHERE owner_id=$1""",
        owner_id,
    )
    if len(channels) < 2:
        return []

    channel_ids = [r["channel_id"] for r in channels]
    channel_labels = {r["channel_id"]: r["label"] for r in channels}

    memberships = await pool.fetch(
        """SELECT user_id, channel_id
           FROM channel_members
           WHERE channel_id = ANY($1)
             AND user_id IN (
                 SELECT user_id FROM channel_members
                 WHERE channel_id = ANY($1)
                 GROUP BY user_id
                 HAVING COUNT(DISTINCT channel_id) >= 2
             )""",
        channel_ids,
    )

    shared_users: dict[tuple[int, int], int] = {}
    for uid, cids in _group_users_by_subs(memberships).items():
        for i in range(len(cids)):
            for j in range(i + 1, len(cids)):
                pair = (min(cids[i], cids[j]), max(cids[i], cids[j]))
                shared_users[pair] = shared_users.get(pair, 0) + 1

    results: list[dict] = []
    for (ch_a, ch_b), count in sorted(shared_users.items(), key=lambda x: -x[1]):
        results.append({
            "channel_a": ch_a,
            "channel_b": ch_b,
            "label_a": channel_labels.get(ch_a, str(ch_a)),
            "label_b": channel_labels.get(ch_b, str(ch_b)),
            "shared_subscribers": count,
        })

    return results


def _group_users_by_subs(memberships: list[dict]) -> dict[int, list[int]]:
    user_to_channels: dict[int, list[int]] = {}
    for row in memberships:
        user_to_channels.setdefault(row["user_id"], []).append(row["channel_id"])
    return user_to_channels


# ── Audience Overlap Analysis ─────────────────────────────────────────────────


async def analyze_audience_overlap(pool: asyncpg.Pool, channel_ids: list[int]) -> dict:
    if len(channel_ids) < 2:
        return {"pairs": [], "total_subscribers": 0, "unique_subscribers": 0}

    memberships = await pool.fetch(
        """SELECT user_id, channel_id
           FROM channel_members
           WHERE channel_id = ANY($1)""",
        channel_ids,
    )

    subs_by_channel: dict[int, set[int]] = {}
    for row in memberships:
        subs_by_channel.setdefault(row["channel_id"], set()).add(row["user_id"])

    all_users: set[int] = set()
    for s in subs_by_channel.values():
        all_users |= s

    pairs: list[dict] = []
    for i in range(len(channel_ids)):
        for j in range(i + 1, len(channel_ids)):
            ch_a = channel_ids[i]
            ch_b = channel_ids[j]
            set_a = subs_by_channel.get(ch_a, set())
            set_b = subs_by_channel.get(ch_b, set())
            intersection = set_a & set_b
            union = set_a | set_b
            overlap_pct = len(intersection) / len(union) * 100 if union else 0.0
            pairs.append({
                "channel_a": ch_a,
                "channel_b": ch_b,
                "shared": len(intersection),
                "overlap_pct": round(overlap_pct, 1),
            })

    pairs.sort(key=lambda p: -p["shared"])

    return {
        "pairs": pairs,
        "total_subscribers": sum(len(s) for s in subs_by_channel.values()),
        "unique_subscribers": len(all_users),
    }


# ── Ecosystem Recommendations (global) ───────────────────────────────────────


async def get_ecosystem_recommendations(pool: asyncpg.Pool, owner_id: int) -> list[dict]:
    """Что сделать с экосистемами: текст + куда за этим идти.

    Раньше возвращались просто строки, и совет «проверьте аккаунты и прокси»
    оставался текстом, по которому нельзя нажать. Теперь каждый совет несёт
    стабильный ключ экрана (`go`), а мини-апп знает, куда он ведёт
    (ECO_REC_GO в index.html). Ключ пустой — вести некуда, это просто итог.
    """
    recs: list[dict] = []

    def add(text: str, go: str = "") -> None:
        recs.append({"text": text, "go": go})

    eco_count = await pool.fetchval(
        "SELECT COUNT(*) FROM ecosystems WHERE owner_id=$1 AND status='active'",
        owner_id,
    ) or 0
    if eco_count == 0:
        add("Создайте первую экосистему для управления ресурсами", "eco_create")
        return recs

    acc_count = await pool.fetchval(
        """SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE""",
        owner_id,
    ) or 0
    if acc_count == 0:
        add("Добавьте активные аккаунты — без них экосистема не работает", "accounts")

    ch_count = await pool.fetchval(
        "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1",
        owner_id,
    ) or 0
    if ch_count > 0 and acc_count < 3:
        add(f"У вас {ch_count} каналов, но только {acc_count} аккаунтов — добавьте больше",
            "accounts")

    ops_7d = await pool.fetchval(
        """SELECT COUNT(*) FROM operation_queue
           WHERE owner_id=$1 AND created_at > NOW()-INTERVAL '7 days'""",
        owner_id,
    ) or 0
    if ops_7d == 0 and acc_count > 0:
        add("Нет операций за неделю — запустите публикации или рассылки", "op_create")

    failed_7d = await pool.fetchval(
        """SELECT COUNT(*) FROM operation_queue
           WHERE owner_id=$1 AND status='failed'
             AND created_at > NOW()-INTERVAL '7 days'""",
        owner_id,
    ) or 0
    if failed_7d > 3:
        add(f"{failed_7d} ошибок за неделю — проверьте аккаунты и прокси", "ops_failed")

    frozen_accs = await pool.fetchval(
        """SELECT COUNT(*) FROM tg_accounts
           WHERE owner_id=$1 AND is_active=TRUE
             AND cooldown_until > NOW()+INTERVAL '12 hours'""",
        owner_id,
    ) or 0
    if frozen_accs > 0:
        add(f"{frozen_accs} аккаунтов на длительном кулдауне — рассмотрите замену",
            "accounts_cooldown")

    channels_no_subs = await pool.fetchval(
        """SELECT COUNT(*) FROM managed_channels mc
           WHERE mc.owner_id=$1
             AND NOT EXISTS (
                 SELECT 1 FROM channel_members cm
                 WHERE cm.channel_id=mc.channel_id
             )""",
        owner_id,
    ) or 0
    if channels_no_subs > 0:
        add(f"{channels_no_subs} каналов без подписчиков — продвигайте или удалите", "channels")

    if not recs:
        add("Экосистема в хорошем состоянии — продолжайте в том же духе")

    return recs


# ── Auto-Management ───────────────────────────────────────────────────────────

async def auto_add_channels(pool: asyncpg.Pool, owner_id: int, ecosystem_id: int,
                            recent_days: int = 7) -> dict:
    """Авто-добавить недавно заведённые каналы владельца в экосистему (4B).

    ВАЖНО: канонический источник членов-каналов — managed_channels.channel_id,
    а членство хранится в ecosystem_members (object_type='channel'), что читает
    get_members и весь UI. Прежняя версия писала в ecosystem_channels — таблицу,
    которую НИКТО кроме мёртвых auto_*-функций не читает → фича была фиктивной.
    Здесь используем реальный путь через add_member (owner-scoped, идемпотентно).
    """
    candidates = await pool.fetch(
        """SELECT DISTINCT mc.channel_id
           FROM managed_channels mc
           WHERE mc.owner_id = $1
             AND mc.added_at > NOW() - ($3 || ' days')::INTERVAL
             AND NOT EXISTS (
                 SELECT 1 FROM ecosystem_members em
                 WHERE em.ecosystem_id = $2
                   AND em.object_type = 'channel'
                   AND em.object_id = mc.channel_id
             )""",
        owner_id, ecosystem_id, recent_days,
    )
    added = 0
    for ch in candidates:
        if await add_member(pool, ecosystem_id, owner_id, "channel", ch["channel_id"]):
            added += 1
    return {"added": added, "total_new": len(candidates)}


# ── Auto-Management (opt-in) — Tier-1 4B ──────────────────────────────────────
# Флаг включения хранится в ecosystems.meta.auto_manage (без миграции схемы).
# По умолчанию ВЫКЛ → нулевое изменение поведения, пока владелец не включит.
_AUTO_MANAGE_INTERVAL = 6 * 3600  # раз в 6 часов


async def set_auto_manage(
    pool: asyncpg.Pool, ecosystem_id: int, owner_id: int, enabled: bool
) -> bool:
    """Включить/выключить авто-управление экосистемой. Owner-scoped.

    Возвращает True если экосистема найдена и обновлена (принадлежит владельцу)."""
    res = await pool.execute(
        "UPDATE ecosystems "
        "SET meta = jsonb_set(COALESCE(meta, '{}'::jsonb), '{auto_manage}', to_jsonb($3::bool)), "
        "    updated_at = now() "
        "WHERE id = $1 AND owner_id = $2",
        ecosystem_id, owner_id, enabled,
    )
    try:
        return int(str(res).split()[-1]) > 0
    except (ValueError, IndexError):
        return False


async def is_auto_manage_enabled(pool: asyncpg.Pool, ecosystem_id: int, owner_id: int) -> bool:
    """Проверить, включено ли авто-управление (owner-scoped)."""
    row = await pool.fetchrow(
        "SELECT COALESCE(meta->>'auto_manage', '') AS am "
        "FROM ecosystems WHERE id=$1 AND owner_id=$2",
        ecosystem_id, owner_id,
    )
    return bool(row) and row["am"] == "true"


async def run_auto_management(pool: asyncpg.Pool, bot) -> None:
    """Фоновый цикл авто-управления экосистемами (opt-in, Tier-1 4B).

    In-memory state: нет — источник истины в БД, безопасно между воркерами.
    Раз в 6ч для экосистем с meta.auto_manage=true добавляет недавно заведённые
    каналы владельца (auto_add_channels, канонический путь ecosystem_members).
    Удаление мёртвых каналов и автопостинг сознательно НЕ включены: managed_channels
    не имеет надёжного сигнала активности, а автопостинг создаёт операции — это
    отдельное решение по объёму (см. AUDIT_LEDGER)."""
    log.info("ecosystem auto_management: loop started (interval=6h, opt-in)")
    await asyncio.sleep(300)  # дать боту прогреться перед первым проходом
    while True:
        try:
            ecos = await pool.fetch(
                "SELECT id, owner_id, name FROM ecosystems "
                "WHERE status='active' AND COALESCE(meta->>'auto_manage','')='true'"
            )
            for e in ecos:
                try:
                    res = await auto_add_channels(pool, e["owner_id"], e["id"])
                    if res.get("added"):
                        log.info(
                            "auto_management: eco=%d owner=%d +%d новых каналов",
                            e["id"], e["owner_id"], res["added"],
                        )
                    # Удаление мёртвых каналов (по сигналу last_post_at, консервативно:
                    # NULL — не трогаем). Теперь разблокировано реальным сигналом.
                    rem = await auto_remove_dead_channels(pool, e["id"])
                    if rem.get("removed"):
                        log.info(
                            "auto_management: eco=%d owner=%d −%d мёртвых каналов",
                            e["id"], e["owner_id"], rem["removed"],
                        )
                except Exception as ie:
                    log_exc_swallow(log, f"auto_management eco={e['id']}: {ie}")
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            log.warning("auto_management loop error: %s", ex, exc_info=True)
        await asyncio.sleep(_AUTO_MANAGE_INTERVAL)


async def auto_remove_dead_channels(pool: asyncpg.Pool, ecosystem_id: int, inactive_days: int = 30) -> dict:
    """Удалить из экосистемы каналы без публикаций дольше inactive_days.

    Сигнал активности — managed_channels.last_post_at (проставляется при реальной
    публикации в op_worker._exec_mass_publish). Канал БЕЗ единой публикации
    (last_post_at IS NULL) НЕ трогаем — «неизвестно» ≠ «мёртвый» (мог быть добавлен
    только что). Удаляем лишь те, у кого была активность, но давно. Членство —
    каноническая ecosystem_members (object_type='channel'), а не мёртвая
    ecosystem_channels."""
    dead = await pool.fetch(
        """SELECT em.object_id AS channel_id
           FROM ecosystem_members em
           JOIN managed_channels mc ON mc.channel_id = em.object_id
           WHERE em.ecosystem_id=$1 AND em.object_type='channel'
             AND mc.last_post_at IS NOT NULL
             AND mc.last_post_at < NOW() - ($2 || ' days')::INTERVAL""",
        ecosystem_id, inactive_days,
    )
    removed = 0
    for d in dead:
        try:
            await pool.execute(
                "DELETE FROM ecosystem_members "
                "WHERE ecosystem_id=$1 AND object_type='channel' AND object_id=$2",
                ecosystem_id, d["channel_id"],
            )
            removed += 1
        except Exception:
            log_exc_swallow(log, "auto_remove_dead_channels")
    return {"removed": removed, "total_dead": len(dead)}


async def auto_post_scheduling(pool: asyncpg.Pool, ecosystem_id: int) -> dict:
    # ПРИМЕЧАНИЕ: функция пока не вызывается (dead code). Источник каналов —
    # канонический managed_channels.channel_id через ecosystem_members
    # (object_type='channel'), а НЕ мёртвая ecosystem_channels (см. AUDIT_LEDGER).
    # operation_queue НЕ имеет колонки target — mass_publish хранит цели в
    # params.channel_ids (jsonb-массив), проверяем через containment.
    channels = await pool.fetch(
        """SELECT DISTINCT mc.channel_id AS id, mc.username
           FROM managed_channels mc
           JOIN ecosystem_members em
             ON em.object_id = mc.channel_id AND em.object_type='channel'
           WHERE em.ecosystem_id=$1""",
        ecosystem_id,
    )
    scheduled = 0
    for ch in channels:
        existing = await pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue "
            "WHERE op_type='mass_publish' AND status IN ('pending','running') "
            "AND params->'channel_ids' @> to_jsonb($1::bigint)",
            int(ch["id"]),
        )
        if existing == 0:
            scheduled += 1
    return {"channels_ready": len(channels), "scheduled": scheduled}

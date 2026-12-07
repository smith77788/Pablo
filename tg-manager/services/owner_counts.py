"""Числа флота и очереди, одинаковые в боте и в мини-аппе.

Жалоба 07.12.2026: «бот и мини-апп показывают разные данные». Проверка
показала, что это не одна ошибка, а один класс: каждый экран бота считал
«активные аккаунты» и «операции» своим запросом, а мини-апп — общим
условием двери выбора (`mini_app_api.ACTIVE_ACC_SQL`). Владелец с 52
аккаунтами, из которых 20 под спам-блоком и 5 на кулдауне, читал в боте
«Активных: 52», а в приложении «Активные 27» — и оба числа выдавались за
одно и то же.

Что расходилось:

  • «активные» в боте = `is_active` (включён владельцем): туда попадали
    забаненные, с отозванной сессией, без сессии и на кулдауне — то есть
    аккаунты, которых не возьмёт ни одна операция;
  • «забанено/ограничено» — свой список статусов на каждом экране
    (`banned, spamblock, deactivated`, где-то ещё несуществующий
    `restricted`), без `frozen`, `deleted` и отозванных сессий;
  • очередь в боте видела только `pending`/`running`: операции на паузе,
    отложенные и ждущие подтверждения не существовали;
  • «ошибок за 24ч» считались по времени СОЗДАНИЯ, в мини-аппе — по времени
    ЗАВЕРШЕНИЯ; в `/ops` «ошибок» — вовсе за всё время.

Здесь — одно место для этих чисел. Условие «готов к работе» не
переписывается: берётся `ACTIVE_ACC_SQL` (то же, что у двери выбора
`resource_selector` и у чипа «Активные» в приложении), набор мёртвых
статусов — из `account_status`, набор живых статусов операции — из
`op_status`. `is_ready` — то же условие для одной строки, для списков бота,
где строки уже прочитаны.
"""
from __future__ import annotations

from datetime import datetime, timezone

from services import account_status as _st
from services import op_status


def ready_sql() -> str:
    """Условие «аккаунт возьмёт операция» — единственная копия в мини-апп-API."""
    from services.mini_app_api import ACTIVE_ACC_SQL
    return ACTIVE_ACC_SQL


def _has_session(acc) -> bool:
    # Как `session_str IS NOT NULL` в ACTIVE_ACC_SQL (колонка NOT NULL, так
    # что пустая строка — единственный вид «нет сессии»). Списки бота читают
    # строку сессии сами или готовый признак `has_session`.
    if "session_str" in _keys(acc):
        return bool(acc.get("session_str"))
    return bool(acc.get("has_session"))


def _keys(acc):
    try:
        return acc.keys()
    except AttributeError:
        return ()


def is_cooling(acc, now: datetime | None = None) -> bool:
    until = acc.get("cooldown_until")
    if not until:
        return False
    now = now or datetime.now(timezone.utc)
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return until > now


def is_ready(acc, now: datetime | None = None) -> bool:
    """`ACTIVE_ACC_SQL` для уже прочитанной строки `tg_accounts`."""
    return (bool(acc.get("is_active"))
            and _has_session(acc)
            and not _st.is_dead(acc.get("acc_status"))
            and not is_cooling(acc, now))


def display_status(acc, now: datetime | None = None) -> str:
    """Статус строки для экрана бота — тот же, что видит приложение.

    В отличие от `account_manager.effective_account_status` отозванную
    сессию НЕ выдаёт за «active»: операции такой аккаунт не берут, и
    приложение называет его «сессия отозвана». И кулдаун виден здесь, а не
    только в отдельном поле: «✅ Активен» на аккаунте, который ещё сутки ждёт
    флуд-лимит, — то самое «в боте активен, в приложении на паузе».
    """
    if not acc.get("is_active"):
        return "archived"
    status = str(acc.get("acc_status") or "active").strip().lower()
    if _st.is_dead(status):
        return status
    if not _has_session(acc):
        return "no_session"
    if is_cooling(acc, now):
        return "cooldown"
    return status if status != "ok" else "active"


def accounts_sql() -> str:
    """Один запрос — все числа флота владельца ($1 = owner_id)."""
    dead = _st.sql_dead_list()
    lost = _st.sql_status_list(_st.LOST_STATUSES)
    restricted = _st.sql_status_list(_st.RESTRICTED_STATUSES)
    session = _st.sql_status_list(_st.SESSION_STATUSES)
    live = f"is_active AND COALESCE(acc_status,'active') NOT IN ({dead})"
    return f"""SELECT COUNT(*) AS total,
       COUNT(*) FILTER (WHERE {ready_sql()}) AS ready,
       COUNT(*) FILTER (WHERE {live} AND cooldown_until > now()) AS cooldown,
       COUNT(*) FILTER (WHERE is_active AND acc_status IN ({restricted})) AS restricted,
       COUNT(*) FILTER (WHERE is_active AND acc_status IN ({session})) AS session_expired,
       COUNT(*) FILTER (WHERE acc_status IN ({lost})) AS lost,
       COUNT(*) FILTER (WHERE NOT is_active
                        AND COALESCE(acc_status,'active') NOT IN ({lost})) AS off
FROM tg_accounts WHERE owner_id=$1"""


ACCOUNT_KEYS = ("total", "ready", "cooldown", "restricted",
                "session_expired", "lost", "off")


async def accounts(pool, owner_id: int) -> dict[str, int]:
    row = await pool.fetchrow(accounts_sql(), int(owner_id))
    return {k: int((row[k] if row else 0) or 0) for k in ACCOUNT_KEYS}


def operations_sql() -> str:
    """Очередь владельца ($1 = owner_id): сейчас и итоги за сутки.

    «Сейчас» — все живые статусы модели (`op_status.IN_FLIGHT`), как на
    главной приложения. Итоги — по времени ЗАВЕРШЕНИЯ: операция, созданная
    позавчера и упавшая час назад, — ошибка этих суток.
    """
    live = op_status.sql_in_flight_list()
    return f"""SELECT
       COUNT(*) FILTER (WHERE status='running') AS running,
       COUNT(*) FILTER (WHERE status='pending') AS pending,
       COUNT(*) FILTER (WHERE status IN ('pending','scheduled','waiting_approval')) AS queued,
       COUNT(*) FILTER (WHERE status='paused') AS paused,
       COUNT(*) FILTER (WHERE status='done'
                        AND finished_at > now() - INTERVAL '24 hours') AS done_24h,
       COUNT(*) FILTER (WHERE status='partial'
                        AND finished_at > now() - INTERVAL '24 hours') AS partial_24h,
       COUNT(*) FILTER (WHERE status='failed'
                        AND finished_at > now() - INTERVAL '24 hours') AS failed_24h,
       COUNT(*) FILTER (WHERE status IN {live}) AS in_flight
FROM operation_queue WHERE owner_id=$1"""


OPERATION_KEYS = ("running", "pending", "queued", "paused", "done_24h", "partial_24h",
                  "failed_24h", "in_flight")


async def operations(pool, owner_id: int) -> dict[str, int]:
    row = await pool.fetchrow(operations_sql(), int(owner_id))
    return {k: int((row[k] if row else 0) or 0) for k in OPERATION_KEYS}

"""Что уйдёт вместе с аккаунтом — и что с этим станет.

РАЗРЫВ. Удаление аккаунта стирало строку `tg_accounts`, и на этом считалось
сделанным. Но на аккаунт ссылаются живые вещи БЕЗ внешнего ключа: перехваты
слов, ИИ-менеджеры, планы прогрева, участие в сообществах. После удаления они
оставались «активными», указывая на аккаунт, которого нет: перехват больше
ничего не ловил, менеджер не мог ответить — и ни одно место об этом не
говорило. Владелец видел зелёный статус и ждал лидов.

Здесь два ответа:

* `preview` — что именно потеряется, ДО удаления и без единой правки: экран
  обязан показать последствия, прежде чем просить подтверждение;
* `teardown` — честная уборка в той же транзакции, что и удаление: живое
  останавливается с причиной словами, а история остаётся историей.

История (разговоры, журналы действий, здоровье) НЕ стирается: это сведения о
том, что было, и они нужны владельцу после удаления не меньше. Но и молчать о
ней нельзя — `preview` называет её отдельной строкой.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

REASON = "Аккаунт удалён — работать нечем"

# Что останавливается при удалении: таблица, как остановить, как назвать.
# Порядок — порядок показа владельцу.
_LIVE = (
    ("keyword_watchers", "перехват слов", "перехвата слов", "перехватов слов"),
    ("persona_profiles", "ИИ-собеседник", "ИИ-собеседника", "ИИ-собеседников"),
    ("bot_sales_personas", "ИИ-менеджер продаж", "ИИ-менеджера продаж",
     "ИИ-менеджеров продаж"),
    ("account_warmup_plans", "план прогрева", "плана прогрева", "планов прогрева"),
)
# Что остаётся историей и не трогается.
_HISTORY = (
    ("inbox_messages", "сообщение во «Входящих»", "сообщения во «Входящих»",
     "сообщений во «Входящих»"),
    ("operation_audit", "запись в журнале действий", "записи в журнале действий",
     "записей в журнале действий"),
)


def plural(n: int, one: str, few: str, many: str) -> str:
    """Русское склонение числа. ЧИСТАЯ."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def lines(counts: dict) -> list[str]:
    """Последствия словами, по одной строке на вид. ЧИСТАЯ.

    Нулей в списке нет: строка «0 перехватов» ничего не сообщает, а место
    занимает, и среди нулей теряется то единственное, что вправду потеряется.
    """
    out = []
    for table, one, few, many in _LIVE:
        n = int(counts.get(table) or 0)
        if n:
            out.append(f"⏹ Остановится {n} {plural(n, one, few, many)}")
    for table, one, few, many in _HISTORY:
        n = int(counts.get(table) or 0)
        if n:
            out.append(f"📚 Останется историей: {n} {plural(n, one, few, many)}")
    return out


async def preview(pool, owner_id: int, account_id: int) -> dict:
    """Что потеряется при удалении аккаунта. Ничего не меняет."""
    counts: dict[str, int] = {}
    for table, *_ in _LIVE + _HISTORY:
        try:
            counts[table] = int(await pool.fetchval(
                f"SELECT COUNT(*) FROM {table} WHERE owner_id=$1 AND account_id=$2",
                int(owner_id), int(account_id)) or 0)
        except Exception:
            # Нечитаемая таблица — не «ноль»: ноль здесь значит «ничего не
            # потеряется», а это другое утверждение. Вид просто не называем.
            log.warning("account_teardown: %s не посчитана owner=%s acc=%s",
                        table, owner_id, account_id, exc_info=True)
    return {"counts": counts, "lines": lines(counts)}


async def teardown(conn, owner_id: int, account_id: int) -> dict:
    """Остановить живое, что держалось на аккаунте. Зовётся в транзакции удаления.

    Возвращает, сколько чего остановлено, — это и есть отчёт владельцу.
    """
    uid, acc = int(owner_id), int(account_id)
    stopped: dict[str, int] = {}

    async def _count(status: str) -> int:
        try:
            return int(str(status).split()[-1])
        except (ValueError, IndexError):
            return 0

    stopped["keyword_watchers"] = await _count(await conn.execute(
        "UPDATE keyword_watchers SET status='paused', last_error=$3 "
        "WHERE owner_id=$1 AND account_id=$2 AND status <> 'paused'", uid, acc, REASON))
    stopped["persona_profiles"] = await _count(await conn.execute(
        "UPDATE persona_profiles SET is_active=FALSE "
        "WHERE owner_id=$1 AND account_id=$2 AND is_active", uid, acc))
    stopped["bot_sales_personas"] = await _count(await conn.execute(
        "UPDATE bot_sales_personas SET is_active=FALSE "
        "WHERE owner_id=$1 AND account_id=$2 AND is_active", uid, acc))
    stopped["account_warmup_plans"] = await _count(await conn.execute(
        "UPDATE account_warmup_plans SET status='stopped' "
        "WHERE owner_id=$1 AND account_id=$2 AND status='active'", uid, acc))
    return stopped

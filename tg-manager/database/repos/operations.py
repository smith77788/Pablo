"""Репозиторий операций: статистика, история, постановка с одобрением.

Вынесено из `database/db.py` без изменения поведения: тела функций те же,
`db.py` реэкспортирует каждое имя, поэтому `db.enqueue_op_with_approval(...)`
работает как раньше. Постановка в очередь по-прежнему только через
`services.operation_bus.submit`.
"""
from __future__ import annotations

import logging

import asyncpg

# Имя логгера прежнее: фильтры и разбор журнала завязаны на "database.db".
log = logging.getLogger("database.db")


async def get_operation_stats(pool: asyncpg.Pool, owner_id: int, op_id: int) -> dict:
    """Получить полную статистику выполненной операции.
    
    НЕ ИСПОЛЬЗУЕТСЯ: вызовов нет ни в боте, ни в мини-аппе. Запрос был написан
    по несуществующей колонке `updated_at` и исправлен на настоящую схему —
    иначе первый же вызов после подключения упал бы.
    """
    op = await pool.fetchrow(
        # updated_at в operation_queue нет — запрос падал, и статистика операции
        # не открывалась вовсе. Ближайшее по смыслу — момент завершения.
        "SELECT id, op_type, status, total_items, done_items, params, created_at, "
        "finished_at, started_at "
        "FROM operation_queue WHERE id=$1 AND owner_id=$2",
        op_id,
        owner_id,
    )
    if not op:
        return {}

    logs = await pool.fetch(
        "SELECT step_num, target, status, message FROM operation_log "
        "WHERE op_id=$1 ORDER BY step_num",
        op_id,
    )

    errors = [l for l in logs if l["status"] != "ok"]
    success_count = len([l for l in logs if l["status"] == "ok"])

    return {
        "id": op["id"],
        "type": op["op_type"],
        "status": op["status"],
        "total": op["total_items"],
        "done": op["done_items"],
        "success": success_count,
        "errors": len(errors),
        "created_at": op["created_at"],
        # Имя поля в ответе оставляем прежним, значение берём из finished_at.
        # Длительность считаем от СТАРТА, а не от постановки в очередь: операция
        # может пролежать в очереди часы, и «выполнялась 4 часа» — это неправда.
        "updated_at": op["finished_at"],
        "duration_seconds": (
            (op["finished_at"] - (op["started_at"] or op["created_at"])).total_seconds()
            if op["finished_at"] else 0
        ),
        "error_details": errors[:10],  # top 10 errors
    }


async def get_user_operation_history(
    pool: asyncpg.Pool, owner_id: int, limit: int = 20
) -> list[dict]:
    """Получить историю операций пользователя."""
    rows = await pool.fetch(
        "SELECT id, op_type, status, total_items, done_items, created_at "
        "FROM operation_queue WHERE owner_id=$1 "
        "ORDER BY created_at DESC LIMIT $2",
        owner_id,
        limit,
    )
    return [dict(r) for r in rows]


async def count_operation_errors(pool: asyncpg.Pool, op_id: int) -> int:
    """Сколько ошибок в логе операции."""
    count = await pool.fetchval(
        "SELECT COUNT(*) FROM operation_log WHERE op_id=$1 AND status != 'ok'",
        op_id,
    )
    return count or 0


async def _cancel_op_that_lost_its_gate(
    pool: asyncpg.Pool, op_id: int, owner_id: int
) -> None:
    """Отменить операцию, которой не удалось поставить гейт подтверждения.

    Отмена идёт дверью шины (`operation_bus.cancel`): она же допишет итог и
    объявит исход, иначе владелец увидел бы «Отменено» без единой цифры.
    `allow` расширен до всех нетерминальных состояний: ноль строк на гейте
    значит, что поллер мог успеть перевести операцию в 'running', — именно её и
    надо успеть отменить.

    Своих исключений наружу не пускает: вызывающий всё равно поднимает ошибку,
    и потерять её, упав здесь, значило бы промолчать о главном.
    """
    try:
        from services import op_status as _ost
        from services import operation_bus as _obus

        await _obus.cancel(pool, op_id, owner_id,
                           allow=tuple(sorted(_ost.IN_FLIGHT)))
    except Exception as cancel_exc:
        log.error(
            "enqueue_op_with_approval: гейт не встал и ОТМЕНИТЬ операцию %s "
            "тоже не удалось (%s) — она может уйти в работу без подтверждения",
            op_id, cancel_exc,
        )


async def enqueue_op_with_approval(
    pool: asyncpg.Pool,
    owner_id: int,
    op_type: str,
    params: dict,
    total_items: int,
    threshold: int = 20,
) -> int:
    """Поставить операцию; при total_items > threshold — с ожиданием подтверждения.

    Постановка идёт ЧЕРЕЗ ШИНУ (`operation_bus.submit`), а не прямым INSERT.
    Прямая запись была здесь с самого начала и обходила разом всё, что шина
    делает по дороге: гейт тарифа, предохранитель Ban Weather, окно
    идемпотентности (двойной тап кнопки давал ДВЕ операции) и проверку, что
    op_type вообще существует в реестре. Вызывающих у функции не было, то есть
    дыра ещё не выстрелила, но лежала готовой к употреблению, а храповик
    `tests/test_no_raw_queue_inserts.py` смотрел только в `bot/` и `services/`
    и её не видел. Теперь смотрит и сюда.

    Ожидание подтверждения проставляется вторым шагом, поверх уже поставленной
    операции: воркер берёт из очереди только 'pending', поэтому до подтверждения
    она не исполняется.
    """
    from services import operation_bus as _obus

    op_id = int(await _obus.submit(
        pool, owner_id, op_type, params if isinstance(params, dict) else {},
        total_items=total_items,
    ))
    if total_items > threshold:
        # ГЕЙТ ПАДАЕТ ЗАКРЫТЫМ. Между двумя шагами операция уже в очереди и уже
        # 'pending', то есть готова к исполнению. Если второй шаг не доехал —
        # блип к БД или ноль строк потому, что поллер успел её подхватить, —
        # крупная операция уходит в работу БЕЗ решения владельца. Из двух
        # направлений отказа это опасное, поэтому не сумев поставить гейт, мы
        # операцию отменяем и поднимаем ошибку: отказ владелец переживёт, а
        # несогласованную рассылку по реальным аккаунтам — нет.
        _gate: str | None = None
        _why: Exception | None = None
        try:
            _gate = await pool.execute(
                "UPDATE operation_queue "
                "   SET requires_approval=TRUE, status='waiting_approval' "
                " WHERE id=$1 AND status='pending'",
                op_id,
            )
        except Exception as gate_exc:
            _why = gate_exc
        # Ноль строк значит, что строка уже не 'pending': её либо подхватил
        # поллер, либо закрыл кто-то другой. Первое — ровно тот случай, от
        # которого гейт и защищает, поэтому ноль строк тоже отказ, а не успех.
        _stood = _why is None and str(_gate or "").strip().rsplit(" ", 1)[-1] != "0"
        if not _stood:
            await _cancel_op_that_lost_its_gate(pool, op_id, owner_id)
            raise RuntimeError(
                f"Операция #{op_id} не поставлена на подтверждение"
                + (f" ({_why})" if _why else " (строка уже не ожидает запуска)")
                + " и отменена, чтобы не уйти в работу без подтверждения"
            ) from _why
    return op_id


async def get_pending_approvals(pool: asyncpg.Pool, owner_id: int) -> list:
    return await pool.fetch(
        """SELECT id, op_type, total_items, created_at
           FROM operation_queue
           WHERE owner_id=$1 AND status='waiting_approval'
           ORDER BY created_at DESC LIMIT 10""",
        owner_id,
    )

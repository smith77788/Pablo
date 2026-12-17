"""Единый контракт квитанции действия — `ActionReceipt`.

До шины у каждого мутирующего пути была своя квитанция со своей формой:
`factory_launch_receipts` отдавал `op_id` и `resource_count`,
`bulk_contact_receipts` — `result` JSONB, `workspace_create_receipts` —
`workspace_id`, а пути без таблицы отвечали словарём «как получилось». Экран и
бот разбирали каждую форму отдельно, и «повтор по тому же номеру запроса»
означал для каждого пути своё.

`ActionReceipt` — одна форма ответа на ЛЮБУЮ мутирующую команду, в том числе
на отказ. Отказ — это тоже квитанция: в ней названа стадия конвейера, на
которой команда остановилась, и причина по-русски (владелец не читает
по-английски). Квитанция никогда не содержит секретов: только дайджест
полезной нагрузки и результат, который вернул исполнитель.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Mapping
from uuid import UUID


class Stage(str, enum.Enum):
    """Стадия конвейера, на которой команда остановилась или завершилась."""

    AUTHZ = "authz"
    VALIDATION = "validation"
    PREFLIGHT = "preflight"
    IDEMPOTENCY = "idempotency"
    EXECUTION = "execution"
    DONE = "done"


class ReceiptStatus(str, enum.Enum):
    """Итог команды.

    * ``done`` — исполнено сейчас;
    * ``replayed`` — тот же номер запроса с тем же содержимым уже исполнялся,
      возвращён прежний итог, второго исполнения НЕ было;
    * ``rejected`` — остановлено до исполнения (права, проверка, предполётная
      проверка, конфликт номера запроса); побочных эффектов не было;
    * ``failed`` — исполнение начиналось и оборвалось. Побочные эффекты
      возможны, поэтому повтор по тому же номеру запроса не исполняет команду
      снова, а возвращает эту же квитанцию.
    """

    DONE = "done"
    REPLAYED = "replayed"
    REJECTED = "rejected"
    FAILED = "failed"


# Статусы, которые хранилище квитанций держит за номером запроса. ``rejected``
# не хранится: отказ до исполнения ничего не изменил, и тот же номер запроса
# после исправления ввода обязан пройти.
STORED_STATUSES = frozenset({ReceiptStatus.DONE, ReceiptStatus.FAILED})


@dataclass(frozen=True)
class ActionReceipt:
    action: str
    owner_id: int
    status: ReceiptStatus
    stage: Stage
    request_id: UUID | None = None
    payload_sha256: str | None = None
    result: Mapping[str, Any] = field(default_factory=dict)
    message: str = ""
    op_id: int | None = None
    # Машинная причина отказа (например, "not_found"): транспорт по ней
    # выбирает код ответа, текст для владельца — в ``message``.
    reason: str = ""
    # Исключение, на котором оборвалось исполнение (только ``failed``, только
    # в памяти процесса). В квитанцию для экрана и в базу НЕ попадает: текст
    # исключения может нести данные. Нужен тонким входам старых функций,
    # которые обязаны поднимать прежние исключения (`failure()`).
    cause: BaseException | None = field(default=None, compare=False, repr=False)

    def failure(self) -> BaseException | None:
        """Исключение исполнителя для ``failed``, иначе ``None``."""
        return self.cause if self.status is ReceiptStatus.FAILED else None

    @property
    def ok(self) -> bool:
        """Изменение состоялось (сейчас или в прошлый раз по этому номеру)."""
        return self.status in (ReceiptStatus.DONE, ReceiptStatus.REPLAYED)

    @property
    def replayed(self) -> bool:
        return self.status is ReceiptStatus.REPLAYED

    def as_replay(self) -> "ActionReceipt":
        """Та же квитанция, отданная повторно по тому же номеру запроса."""
        if self.status is ReceiptStatus.DONE:
            return _replace(self, status=ReceiptStatus.REPLAYED)
        return self

    def to_dict(self) -> dict[str, Any]:
        """Форма для ответа ручки и для журнала. Ключи стабильны."""
        out: dict[str, Any] = {
            "ok": self.ok,
            "action": self.action,
            "status": self.status.value,
            "stage": self.stage.value,
            "replayed": self.replayed,
            "result": dict(self.result),
        }
        if self.request_id is not None:
            out["request_id"] = str(self.request_id)
        if self.message:
            out["error" if not self.ok else "message"] = self.message
        if self.op_id is not None:
            out["op_id"] = self.op_id
        if self.reason:
            out["reason"] = self.reason
        return out

    def legacy_response(self) -> dict[str, Any]:
        """Ответ в прежней форме ручки: ``{"ok": …, **result}`` / ``{"ok": False, "error": …}``.

        Нужен для Strangler Fig: ручка, переведённая на шину, отвечает экрану
        ровно тем же, что отвечала раньше, и экран не трогается в том же коммите.
        """
        if self.ok:
            out = {"ok": True, **dict(self.result)}
            if self.replayed:
                out["replayed"] = True
            return out
        return {"ok": False, "error": self.message or "Действие не выполнено"}


def _replace(r: ActionReceipt, **changes: Any) -> ActionReceipt:
    from dataclasses import replace

    return replace(r, **changes)


def rejected(action: str, owner_id: int, stage: Stage, message: str,
             request_id: UUID | None = None, reason: str = "") -> ActionReceipt:
    return ActionReceipt(action=action, owner_id=owner_id,
                         status=ReceiptStatus.REJECTED, stage=stage,
                         request_id=request_id, message=message, reason=reason)

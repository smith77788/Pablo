"""Квитанция → код ответа HTTP. Один словарь для всех ручек на шине."""
from __future__ import annotations

from core.commands.receipt import ActionReceipt, ReceiptStatus, Stage

_BY_REASON = {"not_found": 404, "forbidden": 403, "bad_request": 400, "conflict": 409}


def http_status(receipt: ActionReceipt) -> int:
    if receipt.ok:
        return 200
    if receipt.reason in _BY_REASON:
        return _BY_REASON[receipt.reason]
    if receipt.status is ReceiptStatus.FAILED:
        return 500
    if receipt.stage is Stage.AUTHZ:
        return 403
    if receipt.stage is Stage.IDEMPOTENCY:
        return 409
    return 400

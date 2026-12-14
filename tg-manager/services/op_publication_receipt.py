"""Read-only publication evidence from Global Presence creation receipts."""

import re

GEO_CHANNEL_OPERATIONS = frozenset({"global_presence_channel", "global_presence_group"})
_PREFIX = re.compile(
    r"^channel_id=([1-9][0-9]{0,18}) \| название из (?:ответа Telegram|запроса)(?: \| |$)"
)
_TARGET = re.compile(r"gp_target_id=([1-9][0-9]{0,18})\Z")
_USERNAME = re.compile(r"recorded_username=([A-Za-z0-9_]{1,32})\Z")
_MAX_ID = "9223372036854775807"


def _receipt_id(value: str) -> str | None:
    return value if len(value) < len(_MAX_ID) or value <= _MAX_ID else None


def publication_receipt(op_type: str | None, status: str | None, message: str | None) -> dict | None:
    """A created resource is not proof of a public address or search visibility."""
    if op_type not in GEO_CHANNEL_OPERATIONS or (status or "").lower() != "ok" or not message:
        return None
    matched = _PREFIX.match(message)
    if not matched or not (channel_id := _receipt_id(matched[1])):
        return None
    fields = message[matched.end():].split(" | ")
    # An error is adverse evidence, even if other fields are present.
    error = any(field.startswith("username_err=") for field in fields)
    targets = [m[1] for field in fields if (m := _TARGET.fullmatch(field))]
    names = [m[1] for field in fields if (m := _USERNAME.fullmatch(field))]
    target = _receipt_id(targets[0]) if len(targets) == 1 else None
    username = names[0] if len(names) == 1 and not error else None
    if error:
        state = "unconfirmed"
        label = "Публичный адрес не подтверждён"
    elif username:
        state = "recorded"
        label = f"Записан @{username}; доступ не проверен"
    else:
        state = "unknown"
        label = "Нет данных о публичном адресе"
    return {"channel_id": channel_id, "target_id": target, "username": username,
            "state": state, "label": label}


def publication_evidence(op_type: str | None, status: str | None, message: str | None) -> dict | None:
    """Decorate successful journal rows without crediting unrecognized receipts."""
    if op_type not in GEO_CHANNEL_OPERATIONS or (status or "").lower() != "ok":
        return None
    receipt = publication_receipt(op_type, status, message)
    if receipt is not None:
        return receipt
    return {"channel_id": None, "target_id": None, "username": None, "state": "missing_receipt",
            "label": "Нет чека создания и данных о публичном адресе"}

"""Справочник кодов итога по цели операции (R3).

Журнал операции (`operation_log`) хранит `status` и свободный текст
`message`. По тексту нельзя отличить «аккаунт не найден» от «закрыл
приглашения» и пустить в повтор только тех, кому есть смысл пробовать снова.
Код итога — короткое значение из этого справочника, оно пишется в
`operation_log.outcome` (schema_v442).

Ошибки Telethon сводятся к коду здесь, в одном месте: по имени класса
исключения, без импорта telethon (модуль нужен и веб-роли, и тестам без
клиента).

У старых строк `outcome` пустой; код для них выводится из `status`
(`infer_from_status`, а в SQL — `sql_outcome`).
"""
from __future__ import annotations

from typing import NamedTuple


class Outcome(NamedTuple):
    code: str
    label: str
    # Есть ли смысл ставить цель в повтор: пауза Telegram проходит, а
    # «не найден» или «уже в чате» повтор не исправит.
    retryable: bool


OK = "ok"
ALREADY_MEMBER = "already_member"
NOT_FOUND = "not_found"
PRIVACY_RESTRICTED = "privacy_restricted"
TARGET_BANNED = "target_banned"
PEER_FLOOD = "peer_flood"
FLOOD_WAIT = "flood_wait"
SKIPPED_DEDUP = "skipped_dedup"
SKIPPED_OPT_OUT = "skipped_opt_out"
ERROR = "error"

CATALOGUE: tuple[Outcome, ...] = (
    Outcome(OK, "Готово", False),
    Outcome(ALREADY_MEMBER, "Уже в чате", False),
    Outcome(NOT_FOUND, "Не найден", False),
    Outcome(PRIVACY_RESTRICTED, "Закрыл приглашения в настройках", False),
    Outcome(TARGET_BANNED, "Заблокирован в чате", False),
    Outcome(PEER_FLOOD, "Telegram ограничил аккаунт (PeerFlood)", True),
    Outcome(FLOOD_WAIT, "Пауза Telegram (FloodWait)", True),
    Outcome(SKIPPED_DEDUP, "Пропущен: уже обрабатывали", False),
    Outcome(SKIPPED_OPT_OUT, "Пропущен: отписался", False),
    Outcome(ERROR, "Ошибка", True),
)

BY_CODE: dict[str, Outcome] = {o.code: o for o in CATALOGUE}
CODES: tuple[str, ...] = tuple(o.code for o in CATALOGUE)
RETRYABLE: tuple[str, ...] = tuple(o.code for o in CATALOGUE if o.retryable)

# Имя класса ошибки Telethon → код. Имена, а не классы: импорт telethon здесь
# не нужен, а подклассы с другими именами ловит проход по MRO.
_ERROR_NAMES: dict[str, str] = {
    "UserAlreadyParticipantError": ALREADY_MEMBER,
    "UsernameNotOccupiedError": NOT_FOUND,
    "UsernameInvalidError": NOT_FOUND,
    "PeerIdInvalidError": NOT_FOUND,
    "UserIdInvalidError": NOT_FOUND,
    "InputUserDeactivatedError": NOT_FOUND,
    "UserDeactivatedError": NOT_FOUND,
    "UserPrivacyRestrictedError": PRIVACY_RESTRICTED,
    "UserNotMutualContactError": PRIVACY_RESTRICTED,
    "UserChannelsTooMuchError": PRIVACY_RESTRICTED,
    "UserBannedInChannelError": TARGET_BANNED,
    "UserKickedError": TARGET_BANNED,
    "PeerFloodError": PEER_FLOOD,
    "FloodWaitError": FLOOD_WAIT,
    "SlowModeWaitError": FLOOD_WAIT,
    "FloodPremiumWaitError": FLOOD_WAIT,
}

# Значения operation_log.status → код для строк без outcome. Строки-события
# (started, info) — не итог по цели, кода у них нет.
_STATUS_CODES: dict[str, str | None] = {
    "ok": OK,
    "skip": SKIPPED_DEDUP,
    "skipped": SKIPPED_DEDUP,
    "flood": FLOOD_WAIT,
    "error": ERROR,
    "failed": ERROR,
    "fail": ERROR,
    "timeout": ERROR,
    "retry": ERROR,
    "started": None,
    "info": None,
}


def classify_exception(exc: BaseException) -> str:
    """Свести ошибку (обычно Telethon) к коду итога."""
    for cls in type(exc).__mro__:
        code = _ERROR_NAMES.get(cls.__name__)
        if code:
            return code
    return ERROR


def infer_from_status(status: str | None) -> str | None:
    """Код для строки журнала без outcome. None — строка не итог по цели."""
    key = (status or "").strip().lower()
    if key in _STATUS_CODES:
        return _STATUS_CODES[key]
    return ERROR if key else None


def label(code: str | None) -> str:
    o = BY_CODE.get(code or "")
    return o.label if o else ""


def is_retryable(code: str | None) -> bool:
    o = BY_CODE.get(code or "")
    return bool(o and o.retryable)


def parse_codes(raw: str | list | tuple | None) -> tuple[str, ...] | None:
    """Разобрать список кодов из запроса. None — во входе есть неизвестный код.

    Пустой вход даёт пустой кортеж (фильтра нет)."""
    if raw is None:
        return ()
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    out: list[str] = []
    for item in items:
        code = str(item or "").strip().lower()
        if not code:
            continue
        if code not in BY_CODE:
            return None
        if code not in out:
            out.append(code)
    return tuple(out)


def sql_outcome(prefix: str = "") -> str:
    """SQL-выражение кода итога строки журнала (сохранённый или выведенный).

    `prefix` — алиас таблицы с точкой, например "log.". Только фиксированный
    текст: значения из запроса сюда не попадают.
    """
    if prefix and not (prefix.endswith(".") and prefix[:-1].isidentifier()):
        raise ValueError("prefix должен быть алиасом таблицы с точкой")
    whens = []
    for status, code in _STATUS_CODES.items():
        value = f"'{code}'" if code else "NULL"
        whens.append(f"WHEN '{status}' THEN {value}")
    return (f"COALESCE({prefix}outcome, CASE lower(btrim(coalesce({prefix}status,''))) "
            f"{' '.join(whens)} WHEN '' THEN NULL ELSE '{ERROR}' END)")

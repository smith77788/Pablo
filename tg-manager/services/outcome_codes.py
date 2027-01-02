"""Справочник кодов итога по цели операции (R3).

Журнал операции (`operation_log`) хранит `status` и свободный текст
`message`. По тексту нельзя отличить «аккаунт не найден» от «закрыл
приглашения» и пустить в повтор только тех, кому есть смысл пробовать снова.
Код итога — короткое значение из этого справочника, оно пишется в
`operation_log.outcome` (schema_v442).

Ошибки Telethon сводятся к коду здесь, в одном месте: по имени класса
исключения, без импорта telethon (модуль нужен и веб-роли, и тестам без
клиента).

У строк без `outcome` (старых и записанных исполнителями, которые код не
пишут) код выводится из `status`, а у ошибки — из метки в тексте
(`infer`, а в SQL — `sql_outcome`).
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
# Вступление в закрытый чат по заявке: заявка подана и ждёт администратора.
# Это не сбой, и повторять нельзя — каждая попытка ещё одна заявка.
JOIN_REQUESTED = "join_requested"
NOT_FOUND = "not_found"
PRIVACY_RESTRICTED = "privacy_restricted"
TARGET_BANNED = "target_banned"
PEER_FLOOD = "peer_flood"
FLOOD_WAIT = "flood_wait"
SKIPPED_DEDUP = "skipped_dedup"
SKIPPED_OPT_OUT = "skipped_opt_out"
# Инвайт: цель помечена перед отправкой, а прогон оборвался до ответа Telegram.
# Звать её снова нельзя (могла быть приглашена), и «уже приглашён» — неправда.
OUTCOME_UNKNOWN = "outcome_unknown"
# Рассылка ботом: подписчик ушёл. Повтор не поможет — бот ему не напишет.
BOT_BLOCKED = "bot_blocked"
USER_DEACTIVATED = "user_deactivated"
BOT_NOT_STARTED = "bot_not_started"
# Прогрев в чатах (S1): итог одного хода сессии. Ход — не цель из списка, а
# попытка сказать слово в чате; пропуск называет, почему слова не было.
# В повтор не ставятся: следующий ход сделает сам диспетчер прогрева.
NOT_DUE = "not_due"
NO_SPEAKER = "no_speaker"
SESSION_STOPPED = "session_stopped"
CHAT_UNREACHABLE = "chat_unreachable"
NOTHING_TO_SAY = "nothing_to_say"
WRITE_FORBIDDEN = "write_forbidden"
# Сетка контента (S1): доставка отложена (аккаунт занят, в карантине) или
# сетка/цель выключены владельцем. В повтор не ставятся: отложенную доставку
# цикл возьмёт сам, а выключенную включает владелец.
DEFERRED = "deferred"
DISABLED = "disabled"
ERROR = "error"

CATALOGUE: tuple[Outcome, ...] = (
    Outcome(OK, "Готово", False),
    Outcome(ALREADY_MEMBER, "Уже в чате", False),
    Outcome(JOIN_REQUESTED, "Заявка подана, ждёт одобрения администратора", False),
    Outcome(NOT_FOUND, "Не найден", False),
    Outcome(PRIVACY_RESTRICTED, "Закрыл приглашения в настройках", False),
    Outcome(TARGET_BANNED, "Заблокирован в чате", False),
    Outcome(PEER_FLOOD, "Telegram ограничил аккаунт (PeerFlood)", True),
    Outcome(FLOOD_WAIT, "Пауза Telegram (FloodWait)", True),
    Outcome(SKIPPED_DEDUP, "Пропущен: уже обрабатывали", False),
    Outcome(SKIPPED_OPT_OUT, "Пропущен: отписался", False),
    Outcome(OUTCOME_UNKNOWN, "Исход неизвестен: прогон оборвался, повторно не зовём", False),
    Outcome(BOT_BLOCKED, "Заблокировал бота", False),
    Outcome(USER_DEACTIVATED, "Удалил аккаунт", False),
    Outcome(BOT_NOT_STARTED, "Не запускал бота", False),
    Outcome(NOT_DUE, "Пропуск: не время (часы работы, суточный лимит, сон персон, темп)", False),
    Outcome(NO_SPEAKER, "Пропуск: ни один аккаунт не может говорить", False),
    Outcome(SESSION_STOPPED, "Сессия остановлена автостопом", False),
    Outcome(CHAT_UNREACHABLE, "Не удалось войти в чат", False),
    Outcome(NOTHING_TO_SAY, "Пропуск: отвечать не на что или ответ не сложился", False),
    Outcome(WRITE_FORBIDDEN, "Чат не даёт аккаунту писать", False),
    Outcome(DEFERRED, "Отложено: аккаунт занят или отдыхает", False),
    Outcome(DISABLED, "Выключено владельцем", False),
    Outcome(ERROR, "Ошибка", True),
)

# Цель, до которой операция не дошла (остановлена, отменена, оборвалась):
# в журнале по ней нет ни одной строки с итогом. Это не итог строки журнала,
# а разница «список целей минус журнал», поэтому кода нет в CATALOGUE и в
# фильтре журнала; он есть только у повтора (operation_bus.collect_untouched_targets).
UNTOUCHED = "untouched"
UNTOUCHED_OUTCOME = Outcome(UNTOUCHED, "Без итога: до цели не дошли", True)

BY_CODE: dict[str, Outcome] = {o.code: o for o in CATALOGUE}
CODES: tuple[str, ...] = tuple(o.code for o in CATALOGUE)
RETRYABLE: tuple[str, ...] = tuple(o.code for o in CATALOGUE if o.retryable)

# Имя класса ошибки Telethon → код. Имена, а не классы: импорт telethon здесь
# не нужен, а подклассы с другими именами ловит проход по MRO.
_ERROR_NAMES: dict[str, str] = {
    "UserAlreadyParticipantError": ALREADY_MEMBER,
    "InviteRequestSentError": JOIN_REQUESTED,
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

# Текст ошибки → код, для строк с ошибкой без outcome. Исполнители пишут в
# журнал человеческий текст, и в него почти всегда попадает имя ошибки
# Telethon, RPC-код или её стандартная английская фраза. Здесь только такие
# метки — однозначные, без догадок по русскому тексту; первое совпадение
# решает. Одна таблица и для Python (`classify_message`), и для SQL
# (`sql_outcome`): правда о коде строки одна. Шаблоны — общее подмножество
# регулярных выражений Python и Postgres (без \d, \b и флагов).
_MESSAGE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("USER_ALREADY_PARTICIPANT|UserAlreadyParticipant|already a participant", ALREADY_MEMBER),
    ("INVITE_REQUEST_SENT|InviteRequestSent", JOIN_REQUESTED),
    # «peer flood», «flood wait 30s», «privacy restricted», «not mutual
    # contact», «missing_invitee» — метки самого инвайтера
    # (mass_inviter_engine), а не догадки по тексту: без них отказы массового
    # инвайта читались как общая «Ошибка».
    ("PEER_FLOOD|PeerFlood|peer flood", PEER_FLOOD),
    ("FLOOD_WAIT|FloodWait|FLOOD_PREMIUM_WAIT|FloodPremiumWait|SLOWMODE_WAIT|SlowModeWait"
     "|A wait of [0-9]+ seconds|Too Many Requests: retry after|flood wait [0-9]+", FLOOD_WAIT),
    ("USER_PRIVACY_RESTRICTED|UserPrivacyRestricted|privacy settings|privacy restricted"
     "|USER_NOT_MUTUAL_CONTACT|UserNotMutualContact|not mutual contact"
     "|USER_CHANNELS_TOO_MUCH|UserChannelsTooMuch|missing_invitee", PRIVACY_RESTRICTED),
    ("USER_BANNED_IN_CHANNEL|UserBannedInChannel|USER_KICKED|UserKicked", TARGET_BANNED),
    ("USERNAME_NOT_OCCUPIED|UsernameNotOccupied|USERNAME_INVALID|UsernameInvalid"
     "|PEER_ID_INVALID|PeerIdInvalid|USER_ID_INVALID|UserIdInvalid"
     "|USER_DEACTIVATED|UserDeactivated|InputUserDeactivated"
     "|No user has .* as username|Cannot find any entity", NOT_FOUND),
)

# Корзина отказа массового инвайта (mass_inviter_engine.FAIL_*) → код итога.
# Инвайтер пишет в журнал подпись корзины (FAIL_LABELS) — русский текст с
# эмодзи, который `classify_message` намеренно не разбирает. Поэтому код такой
# строки исполнитель пишет сам, по корзине (`invite_kind_code`). Корзины,
# которым нет точного кода (права чата, бан самого инвайтера, «прочее»),
# остаются «Ошибкой»: их стоит повторить другим аккаунтом или после правки.
# Новая корзина без решения здесь роняет tests/test_invite_outcome_codes.py.
INVITE_KIND_CODES: dict[str, str] = {
    "privacy": PRIVACY_RESTRICTED,
    "not_mutual": PRIVACY_RESTRICTED,
    "too_many_chats": PRIVACY_RESTRICTED,
    "dead": NOT_FOUND,
    "banned_in_chat": TARGET_BANNED,
    "blocked": ERROR,
    "flood": FLOOD_WAIT,
    "perm": ERROR,
    "already_in": ALREADY_MEMBER,
    "chat_full": ERROR,
    "restricted": ERROR,
    "is_bot": ERROR,
    "self_ban": ERROR,
    "other": ERROR,
}


def invite_kind_code(message: str | None, labels: dict[str, str]) -> str:
    """Код строки-отказа инвайта: по подписи корзины, иначе по метке в тексте.

    `labels` — mass_inviter_engine.FAIL_LABELS (корзина → подпись); модуль
    инвайтера сюда не импортируется, справочник нужен и веб-роли.
    """
    text = (message or "").strip()
    for kind, label in labels.items():
        if text == label:
            return INVITE_KIND_CODES.get(kind, ERROR)
    return classify_message(text)


# Значения operation_log.status → код для строк без outcome. Строки-события
# (started, info) — не итог по цели, кода у них нет.
_STATUS_CODES: dict[str, str | None] = {
    "ok": OK,
    # Проверка на запрещённый контент нашла нарушение: проверка прошла,
    # находка — её результат, а не сбой; повтор её не изменит.
    "flagged": OK,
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


def classify_message(message: str | None) -> str:
    """Код ошибки по тексту строки журнала; без метки — общий «error»."""
    import re

    text = message or ""
    for pattern, code in _MESSAGE_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return code
    return ERROR


def infer(status: str | None, message: str | None = None) -> str | None:
    """Код строки журнала без outcome: по статусу, у ошибки — и по тексту."""
    code = infer_from_status(status)
    return classify_message(message) if code == ERROR else code


def infer_from_status(status: str | None) -> str | None:
    """Код для строки журнала без outcome. None — строка не итог по цели."""
    key = (status or "").strip().lower()
    if key in _STATUS_CODES:
        return _STATUS_CODES[key]
    return ERROR if key else None


def label(code: str | None) -> str:
    o = BY_CODE.get(code or "") or (UNTOUCHED_OUTCOME if code == UNTOUCHED else None)
    return o.label if o else ""


def is_retryable(code: str | None) -> bool:
    o = BY_CODE.get(code or "")
    return bool(o and o.retryable)


def parse_retry_codes(raw: str | list | tuple | None) -> tuple[str, ...] | None:
    """Коды для повтора: справочник плюс «без итога» (UNTOUCHED)."""
    return parse_codes(raw, extra=(UNTOUCHED,))


def parse_codes(raw: str | list | tuple | None,
                extra: tuple[str, ...] = ()) -> tuple[str, ...] | None:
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
        if code not in BY_CODE and code not in extra:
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
    by_text = " ".join(
        f"WHEN {prefix}message ~* '{pattern}' THEN '{code}'"
        for pattern, code in _MESSAGE_PATTERNS)
    error = f"CASE {by_text} ELSE '{ERROR}' END"
    # Статусы-ошибки и незнакомые статусы уходят в ELSE: там одна копия
    # разбора текста, а не по копии на каждый статус ошибки.
    whens = []
    for status, code in _STATUS_CODES.items():
        if code != ERROR:
            whens.append(f"WHEN '{status}' THEN {f"'{code}'" if code else 'NULL'}")
    return (f"COALESCE({prefix}outcome, CASE lower(btrim(coalesce({prefix}status,''))) "
            f"{' '.join(whens)} WHEN '' THEN NULL ELSE {error} END)")

"""Допуск аккаунта к операции: что можно делать аккаунту в его состоянии.

ЗАЧЕМ. Раньше состояние аккаунта решало всё разом: спам-блок, заморозка и
карантин риск-пульса выводили аккаунт из ВСЕХ операций, хотя Telegram
ограничивает такой аккаунт только в части действий. Аккаунт со спам-блоком
нельзя пускать писать незнакомым в ЛС и приглашать людей, но смотреть посты,
ставить реакции, вступать в чаты и выходить из них он может — и именно эти
действия ему и полезны: живая безопасная активность помогает выйти из
ограничения. Флот, где половина аккаунтов «ограничена», простаивал целиком.

МОДЕЛЬ. Два словаря и одна таблица:

* классы операций — по тому, ЧТО операция делает в Telegram (просмотр,
  реакция, вступление, сообщение в группе, ЛС, инвайт…), а не по экрану,
  с которого её запустили;
* состояния аккаунта — по тому, что о нём знает продукт (спам-блок, карантин,
  прогрев, заморозка, пауза, мёртвая сессия…). У аккаунта их может быть
  несколько сразу; допуск — ПЕРЕСЕЧЕНИЕ: операция разрешена, только если её
  разрешает каждое из состояний;
* таблица «состояние → разрешённые классы» (`_ALLOWED`).

Неизвестный класс (`None`) — прежнее поведение без изменений: мёртвые,
спам-блок, заморозка и карантин не берутся, прогрев берётся. Так исполнители,
ещё не размеченные классом, не меняют поведения молча.

Таблица опирается на то, как ведёт себя Telegram:

* спам-блок (@SpamBot «аккаунт ограничен») — нельзя писать в ЛС тем, у кого
  нет вашего номера, и приглашать их в группы и каналы. Чтение, реакции,
  вступление, выход, старт ботов, свой профиль и посты в своих каналах
  работают. Писать в группах можно, если Telegram не закрыл аккаунту ещё и
  публичные группы — это отдельный признак (см. «публичные группы закрыты»);
* заморозка (frozen) — режим «только чтение»: почти все пишущие методы
  отвечают FROZEN_METHOD_INVALID;
* карантин риск-пульса — у аккаунта было серьёзное ограничение за последние
  дни. Пока он «отлёживается», допустимы только самые тихие действия;
* прогрев — молодой аккаунт копит историю. Рискованные действия ему рано
  (режим задаёт `WARMING_OPS_MODE`, по умолчанию — только безопасное);
* пауза Telegram (FloodWait) — прямое «подождите»: игнорировать её значит
  эскалировать до спам-блока, поэтому пауза не разрешает ничего, операция
  ждёт её конца (так было и раньше).
"""
from __future__ import annotations

import logging
import os
from typing import Iterable, Optional

from services import account_status as _acc_status

log = logging.getLogger(__name__)


# ── Классы операций ─────────────────────────────────────────────────────────
OP_READ = "read"                    # просмотр, парсинг, поиск, просмотр сторис
OP_REACT = "react"                  # реакции
OP_JOIN = "join"                    # вступление в чат/канал
OP_LEAVE = "leave"                  # выход из чата/канала
OP_CLEANUP = "cleanup"              # чистка своих диалогов и контактов
OP_BOT_START = "bot_start"          # /start в боте
OP_PROFILE = "profile"              # свой профиль: имя, фото, описание
OP_CHANNEL_POST = "channel_post"    # пост в СВОЙ канал/группу (аккаунт — админ)
OP_GROUP_MESSAGE = "group_message"  # сообщение/комментарий в группе
OP_DM = "dm"                        # личные сообщения
OP_INVITE = "invite"                # приглашение людей в чат
OP_CONTACTS = "contacts"            # импорт контактов, проверка номеров
OP_CREATE = "create"                # создание каналов, групп, ботов
OP_REPORT = "report"                # жалобы

# Порядок — от самого тихого к самому рискованному: так и показываем владельцу.
OP_CLASSES: dict[str, dict] = {
    OP_READ: {"label": "просмотр и чтение", "risk": "safe"},
    OP_REACT: {"label": "реакции", "risk": "safe"},
    OP_LEAVE: {"label": "выход из чатов", "risk": "safe"},
    OP_CLEANUP: {"label": "чистка диалогов и контактов", "risk": "safe"},
    OP_JOIN: {"label": "вступление в чаты и каналы", "risk": "safe"},
    OP_BOT_START: {"label": "старт ботов", "risk": "safe"},
    OP_PROFILE: {"label": "изменение своего профиля", "risk": "safe"},
    OP_CHANNEL_POST: {"label": "посты в своих каналах", "risk": "moderate"},
    OP_GROUP_MESSAGE: {"label": "сообщения и комментарии в группах", "risk": "moderate"},
    OP_CREATE: {"label": "создание каналов, групп и ботов", "risk": "risky"},
    OP_DM: {"label": "личные сообщения", "risk": "risky"},
    OP_INVITE: {"label": "приглашения в чаты", "risk": "risky"},
    OP_CONTACTS: {"label": "импорт контактов и проверка номеров", "risk": "risky"},
    OP_REPORT: {"label": "жалобы", "risk": "risky"},
}
ALL_OPS = frozenset(OP_CLASSES)
SAFE_OPS = frozenset(c for c, v in OP_CLASSES.items() if v["risk"] == "safe")


def op_label(op_class: Optional[str]) -> str:
    return OP_CLASSES.get(str(op_class or ""), {}).get("label") or "эта операция"


# Тип операции очереди (`operation_queue.op_type`) → класс. Не попавший сюда
# тип — `None`, то есть прежнее поведение.
OP_TYPE_CLASS: dict[str, str] = {
    "boost_views": OP_READ,
    "boost_stories": OP_READ,
    "niche_scan": OP_READ,
    "compliance_scan": OP_READ,
    "gift_scan": OP_READ,
    "ad_intel_scan": OP_READ,
    "boost_reactions": OP_REACT,
    "bulk_join": OP_JOIN,
    "channel_add": OP_JOIN,
    "boost_subscribers": OP_JOIN,
    "bulk_leave": OP_LEAVE,
    "leave_all_chats": OP_LEAVE,
    "read_all_dialogs": OP_READ,
    "delete_private_dialogs": OP_CLEANUP,
    "delete_contacts": OP_CLEANUP,
    "boost_bot_starts": OP_BOT_START,
    "bulk_update_profile": OP_PROFILE,
    "bulk_set_profile": OP_PROFILE,
    "bulk_post_to_channel": OP_CHANNEL_POST,
    "ai_comment": OP_GROUP_MESSAGE,
    "niche_presence": OP_GROUP_MESSAGE,
    "mass_publish": OP_CHANNEL_POST,
    "bulk_dm_adhoc": OP_DM,
    "mass_invite": OP_INVITE,
    "direct_invite": OP_INVITE,
    "phone_check": OP_CONTACTS,
    "bulk_create_channels": OP_CREATE,
    "bulk_create_channels_multi": OP_CREATE,
    "bot_factory": OP_CREATE,
    "bot_factory_multi": OP_CREATE,
    "strike": OP_REPORT,
    "mass_report": OP_REPORT,
    "report_peer": OP_REPORT,
}

# `action_type` единой двери выбора (`resource_selector.select_all_active`) →
# класс. `default` сюда намеренно не входит: это «не размечено».
ACTION_TYPE_CLASS: dict[str, str] = {
    "read": OP_READ,
    "parse": OP_READ,
    "react": OP_REACT,
    "join": OP_JOIN,
    "leave": OP_LEAVE,
    "comment": OP_GROUP_MESSAGE,
    "message": OP_GROUP_MESSAGE,
    "mass_publish": OP_CHANNEL_POST,
    "dm": OP_DM,
    "dm_campaign": OP_DM,
    "invite": OP_INVITE,
    "create_channel": OP_CREATE,
    "create_bot": OP_CREATE,
    "strike": OP_REPORT,
}


def op_class_for(kind: Optional[str]) -> Optional[str]:
    """Класс по типу операции, `action_type` или самому классу; иначе None."""
    k = str(kind or "").strip().lower()
    if not k:
        return None
    if k in OP_CLASSES:
        return k
    return OP_TYPE_CLASS.get(k) or ACTION_TYPE_CLASS.get(k)


# ── Состояния аккаунта ──────────────────────────────────────────────────────
C_HEALTHY = "healthy"
C_WARMING = "warming"
C_COOLDOWN = "cooldown"
C_QUARANTINE = "quarantine"
C_SPAMBLOCK = "spamblock"
C_GROUPS_LIMITED = "groups_limited"
C_FROZEN = "frozen"
C_DEAD = "dead"

CONDITION_LABEL = {
    C_HEALTHY: "здоров",
    C_WARMING: "на прогреве",
    C_COOLDOWN: "пауза аккаунта",
    C_QUARANTINE: "карантин",
    C_SPAMBLOCK: "спам-блок",
    C_GROUPS_LIMITED: "публичные группы закрыты",
    C_FROZEN: "заморожен",
    C_DEAD: "не работает",
}

# Почему состояние закрывает операцию — одной фразой для владельца.
CONDITION_WHY = {
    C_WARMING: "аккаунт на прогреве — рискованные действия ему пока рано",
    C_COOLDOWN: "действует пауза аккаунта, источник не подтверждён",
    C_QUARANTINE: ("недавно было ограничение — пока аккаунт «отлёживается», "
                   "только тихие действия"),
    C_SPAMBLOCK: ("спам-блок: Telegram не даёт писать незнакомым в ЛС, "
                  "приглашать людей, импортировать контакты и создавать каналы"),
    C_GROUPS_LIMITED: "Telegram закрыл аккаунту сообщения в публичных группах",
    C_FROZEN: "аккаунт заморожен Telegram — доступно только чтение",
    C_DEAD: "аккаунт не работает",
}

# Режим прогрева: что разрешено аккаунтам на прогреве.
#   safe   — только безопасное (по умолчанию);
#   groups — плюс сообщения в группах;
#   full   — всё, как до появления допуска.
WARMING_MODES = ("safe", "groups", "full")


def warming_mode() -> str:
    mode = str(os.getenv("WARMING_OPS_MODE", "safe") or "safe").strip().lower()
    return mode if mode in WARMING_MODES else "safe"


def _warming_allowed() -> frozenset:
    mode = warming_mode()
    if mode == "full":
        return ALL_OPS
    base = SAFE_OPS | {OP_CHANNEL_POST}
    if mode == "groups":
        base = base | {OP_GROUP_MESSAGE}
    return frozenset(base)


def _allowed_for(condition: str) -> frozenset:
    if condition == C_HEALTHY:
        return ALL_OPS
    if condition == C_WARMING:
        return _warming_allowed()
    if condition == C_QUARANTINE:
        return frozenset({OP_READ, OP_REACT, OP_JOIN, OP_LEAVE, OP_CLEANUP})
    if condition == C_SPAMBLOCK:
        return frozenset(SAFE_OPS | {OP_CHANNEL_POST, OP_GROUP_MESSAGE})
    if condition == C_GROUPS_LIMITED:
        return frozenset(ALL_OPS - {OP_GROUP_MESSAGE})
    if condition == C_FROZEN:
        return frozenset({OP_READ})
    # пауза, мёртвая сессия, бан и всё неизвестное — ничего
    return frozenset()


def conditions_of(acc_status: Optional[str], *, is_active: bool = True,
                  has_session: bool = True, cooldown: bool = False,
                  quarantined: bool = False,
                  groups_limited: bool = False) -> list[str]:
    """Состояния аккаунта по тому, что о нём известно. Пустых не бывает."""
    st = str(acc_status or "active").strip().lower()
    out: list[str] = []
    if not is_active or not has_session or st in (
            _acc_status.LOST_STATUSES | _acc_status.SESSION_STATUSES
            | _acc_status.EFFECTIVE_EXTRA_STATUSES):
        out.append(C_DEAD)
    elif st == "frozen":
        out.append(C_FROZEN)
    elif st == "spamblock":
        out.append(C_SPAMBLOCK)
        if groups_limited:
            out.append(C_GROUPS_LIMITED)
    elif st == "warming":
        out.append(C_WARMING)
    elif st in _acc_status.DEAD_STATUSES:  # новый мёртвый статус словаря
        out.append(C_DEAD)
    if quarantined and C_DEAD not in out:
        out.append(C_QUARANTINE)
    if cooldown and C_DEAD not in out:
        out.append(C_COOLDOWN)
    return out or [C_HEALTHY]


def check(conditions: Iterable[str], op_class: Optional[str]) -> tuple[bool, str]:
    """Можно ли аккаунту в этих состояниях операцию класса `op_class`.

    Возвращает (да/нет, причина отказа по-русски). `op_class=None` — прежнее
    поведение: работают только здоровые и прогреваемые.
    """
    conds = list(conditions) or [C_HEALTHY]
    if op_class is None:
        for c in conds:
            if c not in (C_HEALTHY, C_WARMING):
                return False, CONDITION_WHY.get(c, "аккаунт не годится")
        return True, ""
    for c in conds:
        if op_class not in _allowed_for(c):
            return False, CONDITION_WHY.get(c, "аккаунт не годится")
    return True, ""


def allowed_ops(conditions: Iterable[str]) -> list[str]:
    conds = list(conditions) or [C_HEALTHY]
    return [op for op in OP_CLASSES if all(op in _allowed_for(c) for c in conds)]


def describe(conditions: Iterable[str]) -> dict:
    """Что можно этому аккаунту — для карточки в боте и мини-аппе."""
    conds = list(conditions) or [C_HEALTHY]
    can = allowed_ops(conds)
    cannot = [op for op in OP_CLASSES if op not in can]
    limited = conds != [C_HEALTHY]
    if not limited:
        note = "Аккаунт здоров: доступны все операции."
    elif not can:
        note = ("Сейчас аккаунт не берётся ни в одну операцию: "
                + "; ".join(CONDITION_WHY.get(c, c) for c in conds if c != C_HEALTHY) + ".")
    else:
        note = ("Аккаунт работает только в безопасных операциях — они не ведут "
                "к новым ограничениям. Остальные операции его пропускают.")
    return {
        "conditions": [{"code": c, "label": CONDITION_LABEL.get(c, c),
                        "why": CONDITION_WHY.get(c, "")} for c in conds],
        "limited": limited,
        "can": [{"code": op, "label": OP_CLASSES[op]["label"]} for op in can],
        "cannot": [{"code": op, "label": OP_CLASSES[op]["label"],
                    "why": check(conds, op)[1]} for op in cannot],
        "note": note,
    }


def describe_text(conditions: Iterable[str]) -> str:
    """То же для бота (HTML не используется — текст безопасен для вставки)."""
    d = describe(conditions)
    if not d["limited"]:
        return "✅ Доступны все операции"
    lines = []
    if d["can"]:
        lines.append("✅ Можно: " + ", ".join(x["label"] for x in d["can"]))
    if d["cannot"]:
        lines.append("⛔ Нельзя: " + ", ".join(x["label"] for x in d["cannot"]))
    reasons = [c["why"] for c in d["conditions"] if c["why"]]
    if reasons:
        lines.append("ℹ️ " + "; ".join(reasons))
    return "\n".join(lines)


# ── Для единой двери выбора ─────────────────────────────────────────────────

def admissible_statuses(op_class: Optional[str]) -> frozenset:
    """Какие «мёртвые» статусы словаря эта операция всё-таки берёт."""
    if op_class is None:
        return frozenset()
    out = set()
    if op_class in _allowed_for(C_SPAMBLOCK):
        out.add("spamblock")
    if op_class in _allowed_for(C_FROZEN):
        out.add("frozen")
    return frozenset(out)


def blocks_warming(op_class: Optional[str]) -> bool:
    return op_class is not None and op_class not in _allowed_for(C_WARMING)


def quarantine_allows(op_class: Optional[str]) -> bool:
    return op_class is not None and op_class in _allowed_for(C_QUARANTINE)


def sql_excluded_statuses(op_class: Optional[str]) -> str:
    """Список статусов для `NOT IN (...)` под операцию этого класса.

    Литералы — только из словаря статусов и `warming`, не пользовательский ввод.
    Список никогда не пуст: потерянные аккаунты и отозванные сессии не берёт
    ни один класс.
    """
    excluded = set(_acc_status.DEAD_STATUSES) - set(admissible_statuses(op_class))
    if blocks_warming(op_class):
        excluded.add("warming")
    return ", ".join(f"'{s}'" for s in sorted(excluded))


# ── «Публичные группы закрыты» ──────────────────────────────────────────────
# Спам-блок бывает двух видов: обычный (нельзя писать незнакомым в ЛС) и
# расширенный — когда Telegram запрещает ещё и сообщения в публичных группах.
# Различаем по двум сигналам: тексту @SpamBot и ошибке USER_BANNED_IN_CHANNEL
# («You're banned from sending messages in supergroups/channels»), которую
# Telegram отдаёт ограниченному аккаунту при попытке написать в группу.
# Признак пишется в `restriction_events` с типом, который НЕ уводит аккаунт в
# карантин (в нём нет ban/block/restrict, severity — warning).
GROUPS_LIMITED_EVENT = "group_send_limited"
GROUPS_LIMITED_DAYS = 30

_PUBLIC_GROUP_MARKERS = (
    "public group", "public chats", "supergroup",
    "публичн", "публічн", "публічн", "общедоступн",
    "öffentliche gruppe", "öffentlichen gruppe",
    "groupes publics", "groupe public",
    "gruppi pubblici", "gruppo pubblico",
    "grupos públicos", "grupo público",
    "grup publiczn", "publicznych grup", "publiczne grup",
    "herkese açık grup", "genel grup",
)


def spambot_limits_public_groups(reply_text: Optional[str]) -> bool:
    """Ответ @SpamBot говорит, что закрыты и публичные группы."""
    t = str(reply_text or "").lower()
    return any(m in t for m in _PUBLIC_GROUP_MARKERS)


def is_public_groups_ban_error(err: object) -> bool:
    """Ошибка отправки — запрет писать в группы на уровне аккаунта."""
    t = str(err or "")
    tl = t.lower()
    return ("UserBannedInChannel" in t or "USER_BANNED_IN_CHANNEL" in t
            or "banned from sending messages in supergroups" in tl)


async def record_groups_limited(pool, owner_id: int, account_id: int,
                                *, source: str) -> bool:
    """Запомнить, что аккаунту закрыты публичные группы. Fail-open."""
    try:
        from services import infra_memory as _im

        return await _im.record_account_restriction(
            pool, owner_id, account_id, GROUPS_LIMITED_EVENT,
            severity="warning", details={"source": source},
            dedup_minutes=24 * 60)
    except Exception:
        log.debug("account_clearance: признак закрытых групп не записан", exc_info=True)
        return False


async def groups_limited_accounts(pool, account_ids, *, strict: bool = False) -> set[int]:
    """Свежие ограничения групп. При допуске к отправке используйте strict=True."""
    try:
        ids = sorted({int(a) for a in account_ids if a})
    except (TypeError, ValueError):
        return set()
    if not pool or not ids:
        return set()
    try:
        rows = await pool.fetch(
            "SELECT DISTINCT re.account_id FROM restriction_events re "
            "JOIN tg_accounts a ON a.id = re.account_id "
            "WHERE re.account_id = ANY($1::bigint[]) AND re.event_type = $2 "
            "AND re.created_at > NOW() - make_interval(days => $3) "
            "AND (a.risk_cleared_at IS NULL OR re.created_at > a.risk_cleared_at)",
            ids, GROUPS_LIMITED_EVENT, int(GROUPS_LIMITED_DAYS))
    except Exception:
        if strict:
            raise
        log.debug("account_clearance: признак закрытых групп не прочитан", exc_info=True)
        return set()
    out: set[int] = set()
    for r in rows or ():
        try:
            out.add(int(r["account_id"]))
        except (TypeError, ValueError, KeyError):
            continue
    return out


async def conditions_for_accounts(pool, rows, *, strict: bool = False) -> dict[int, list[str]]:
    """Состояния для строк `tg_accounts` (нужны id, acc_status, is_active,
    cooldown_until; session_str/has_session — по возможности). Два запроса на
    весь список: карантин и закрытые группы. strict не скрывает сбой чтения."""
    from datetime import datetime, timezone

    rows = list(rows or ())
    ids = []
    for r in rows:
        try:
            ids.append(int(r["id"]))
        except (TypeError, ValueError, KeyError):
            continue
    quar: set[int] = set()
    try:
        from services import infra_memory as _im

        if strict:
            quar = await _im.quarantined_accounts(pool, ids, strict=True)
        else:
            quar = await _im.quarantined_accounts(pool, ids)
    except Exception:
        if strict:
            raise
        quar = set()
    if strict:
        glim = await groups_limited_accounts(pool, ids, strict=True)
    else:
        glim = await groups_limited_accounts(pool, ids)
    now = datetime.now(timezone.utc)
    out: dict[int, list[str]] = {}
    for r in rows:
        try:
            rid = int(r["id"])
        except (TypeError, ValueError, KeyError):
            continue
        d = dict(r)
        cd = d.get("cooldown_until")
        on_cd = False
        if cd is not None:
            try:
                cd_aware = cd if cd.tzinfo else cd.replace(tzinfo=timezone.utc)
                on_cd = cd_aware > now
            except Exception:
                on_cd = False
        has_session = d.get("has_session")
        if has_session is None and "session_str" in d:
            has_session = bool(d.get("session_str"))
        out[rid] = conditions_of(
            d.get("acc_status"),
            is_active=bool(d.get("is_active", True)),
            has_session=True if has_session is None else bool(has_session),
            cooldown=on_cd, quarantined=rid in quar,
            groups_limited=rid in glim)
    return out


def _plural_acc(n: int) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return "аккаунт"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "аккаунта"
    return "аккаунтов"


async def explain_unavailable(pool, owner_id: int, op_class: str | None,
                              include_ids=None, *,
                              distinguish_unconfirmed: bool = False) -> str | None:
    """Сводка подтверждённых ограничений, не решение о допуске к работе.

    При distinguish_unconfirmed=True для владельца None означает, что снимок
    не удалось подтвердить; пустая строка — нет подтверждённой причины.
    Пустой успешно прочитанный срез имеет отдельное пояснение.
    Без этого режима (и для жалоб) сохраняется прежний строковый контракт.
    """
    precise = False
    try:
        owner_id = int(owner_id)
        precise = distinguish_unconfirmed and owner_id > 0 and op_class != OP_REPORT
        if precise:
            from services.fleet_doctor import HAS_SESSION_SQL

            has_session_sql = HAS_SESSION_SQL
        else:
            has_session_sql = "(session_str IS NOT NULL)"
        if include_ids is not None:
            account_ids = [int(i) for i in include_ids]
            if not account_ids:
                return "Для операции не выбраны аккаунты." if precise else ""
            rows = await pool.fetch(
                "SELECT id, COALESCE(acc_status,'active') AS acc_status, is_active, "
                f"cooldown_until, {has_session_sql} AS has_session "
                "FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])",
                owner_id, account_ids)
        else:
            rows = await pool.fetch(
                "SELECT id, COALESCE(acc_status,'active') AS acc_status, is_active, "
                f"cooldown_until, {has_session_sql} AS has_session "
                "FROM tg_accounts WHERE owner_id=$1", owner_id)
    except Exception:
        log.debug("account_clearance: аккаунты для объяснения не прочитаны", exc_info=True)
        return None if precise else ""
    if not rows:
        if not precise:
            return ""
        if include_ids is not None:
            return "Выбранные аккаунты не найдены в вашем флоте."
        return "В вашем флоте нет аккаунтов."
    if precise:
        try:
            conds = await conditions_for_accounts(pool, rows, strict=True)
        except Exception:
            log.debug("account_clearance: снимок ограничений не подтверждён", exc_info=True)
            return None
    else:
        conds = await conditions_for_accounts(pool, rows)
    without_session = {
        row["id"] for row in rows
        if precise and row["is_active"] and row["has_session"] is False
    }
    counts: dict[str, int] = {}
    for account_id, cs in conds.items():
        ok, why = check(cs, op_class)
        if ok:
            continue
        if account_id in without_session:
            why = "нет сохранённой сессии"
        counts[why] = counts.get(why, 0) + 1
    if not counts:
        return ""
    parts = [f"{n} {_plural_acc(n)} — {why}"
             for why, n in sorted(counts.items(), key=lambda kv: -kv[1])]
    head = f"Для операции «{op_label(op_class)}» сейчас не подходит:" if op_class \
        else "Сейчас не подходит:"
    return head + "\n" + "\n".join("• " + p for p in parts)

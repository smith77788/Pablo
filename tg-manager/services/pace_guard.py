"""Предохранитель темпа: лимиты действий на аккаунт по виду действия.

ЗАЧЕМ. Опрос владельца (01.12.2026): «частые баны при операциях», «нет
защиты от слишком частых действий», «не хватает настроек по модулям». Защита
до этого была реактивной: Telegram отвечал FloodWait или PEER_FLOOD — и только
тогда аккаунт вставал на паузу. Упреждающий лимит был один — суточный бюджет
(`account_budget`): одно число на всю платформу, без счёта в час, без
минимального интервала, без разбивки по видам, а инвайты и ЛС он не считал
вовсе. Исполнитель, который сам выдерживал паузы между целями, был защищён;
путь, который паузы не держал (кнопка, фоновый цикл, новый модуль), шёл так
быстро, как отвечал Telegram, пока Telegram его не останавливал.

ГДЕ СТОИТ. На двери к Telegram (`account_manager._wrap_client_flood_floor`):
через неё идёт любой запрос любого пути, поэтому лимит не зависит от того,
не забыл ли модуль о темпе. Запрос узнаётся по имени класса — модуль без
сети и без Telethon.

ТРИ ЛИМИТА на аккаунт и вид действия (`KINDS`):

  • минимальный интервал между действиями;
  • потолок в час (скользящее окно);
  • потолок в сутки (скользящее окно 24 ч).

ЧТО ДЕЛАЕТ НА ЛИМИТЕ. Короткий остаток интервала (до `INLINE_WAIT_MAX_S`)
дверь просто выжидает — запрос уходит чуть позже, вызывающий этого не
замечает. Всё, что дольше (потолок часа или суток), — отказ до Telegram той же
`FloodWaitError` с честным остатком: каждый исполнитель уже умеет на неё
отвечать (пауза аккаунта, переход к следующему). Такая пауза помечена как
НАША (`self_imposed`): `flood_engine` ставит её аккаунту в базу с понятной
причиной, но не засчитывает в серию флудов и не роняет доверие — Telegram
ничего не отвечал, и наказывать аккаунт за собственную осторожность нельзя.

ГДЕ ДЕЙСТВУЕТ. Внутри операций — все виды. Мимо операций (кнопка в боте или
мини-аппе, ответ клиенту из CRM) — только массовые виды: инвайты,
вступления, импорт контактов, создание каналов. Переписка человека
руками не тормозится: её темп задаёт он сам, и ответ тому, кто написал
первым, Telegram за спам не считает.

ОБЩИЕ ОКНА. Окна живут в памяти (дверь синхронна, пула у неё нет), а
`flush_and_pull` раз в несколько секунд пишет свои действия в
`account_pace_events` и дочитывает чужие — так второй процесс и процесс после
деплоя видят то, что аккаунт уже сделал.

ЖАЛОБЫ И STRIKE СЮДА НЕ ВХОДЯТ — по решению владельца (07.12.2026) этот
модуль их не трогает: запросы жалоб он не узнаёт и не считает.

ЧЕГО НЕ ОБЕЩАЕТ. Лимит не гарантирует отсутствие банов: у Telegram свои
сигналы (жалобы получателей, возраст и история аккаунта, прокси). Он убирает
самую частую причину, которую продукт контролирует сам, — слишком частые
однотипные действия с одного аккаунта.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
from collections import deque
from typing import Any, Iterable

log = logging.getLogger(__name__)

# ── Виды действий ───────────────────────────────────────────────────────────

# Порядок — порядок строк на экране.
KINDS: tuple[str, ...] = (
    "invite", "join", "dm", "post", "reaction", "contacts", "create",
)

KIND_LABELS: dict[str, str] = {
    "invite": "Инвайты",
    "join": "Вступления",
    "dm": "Личные сообщения",
    "post": "Сообщения в группы и каналы",
    "reaction": "Реакции",
    "contacts": "Импорт контактов",
    "create": "Создание каналов и групп",
}

_REQUEST_KIND: dict[str, str] = {
    "InviteToChannelRequest": "invite", "AddChatUserRequest": "invite",
    "JoinChannelRequest": "join", "ImportChatInviteRequest": "join",
    "SendReactionRequest": "reaction",
    "ImportContactsRequest": "contacts",
    "CreateChannelRequest": "create", "CreateChatRequest": "create",
}
# Отправка сообщения: личка человеку — «dm», остальное — «post».
_SEND_REQUESTS = frozenset({
    "SendMessageRequest", "SendMediaRequest", "SendMultiMediaRequest",
    "ForwardMessagesRequest",
})
# Служебные боты Telegram: фабрика ботов пишет @BotFather десятки сообщений
# подряд, апелляция идёт через @SpamBot — это не рассылка людям.
_SERVICE_BOTS = frozenset({93372553, 178220800})
# Боты, которых аккаунты уже видели (флаг bot у User из ответа Telegram).
# Сообщение боту (/start буста, «Открыть бота» в жалобах, проверка «жив ли
# бот») — не личка человеку: интервал ЛС 25 с превращал залп /start в
# «соединение не отвечает». Флаг bot у пользователя Telegram не меняется.
_BOT_IDS: set[int] = set()
_BOT_IDS_MAX = 50000
# Мимо операций держим только эти виды (см. докстринг модуля).
_DIRECT_KINDS = frozenset({"invite", "join", "contacts", "create"})

# ── Профили ─────────────────────────────────────────────────────────────────
#
# (минимальный интервал, сек; потолок в час; потолок в сутки). 0 — без лимита.
# Ориентиры — консервативная практика работы с живыми аккаунтами; «Обычный»
# совпадает с потолками, которые продукт уже держал в отдельных местах
# (инвайт: потолок 50 в сутки у `flood_engine.progressive_cap`).
PRESETS: dict[str, dict[str, tuple[int, int, int]]] = {
    "careful": {
        "invite": (30, 10, 25), "join": (60, 6, 20), "dm": (45, 12, 30),
        "post": (15, 30, 150), "reaction": (3, 60, 300),
        "contacts": (60, 5, 15), "create": (300, 2, 4),
    },
    "balanced": {
        "invite": (20, 20, 50), "join": (30, 10, 35), "dm": (25, 20, 60),
        "post": (8, 60, 300), "reaction": (2, 120, 600),
        "contacts": (30, 10, 30), "create": (180, 3, 8),
    },
    "bold": {
        "invite": (10, 35, 80), "join": (15, 20, 60), "dm": (12, 40, 120),
        "post": (4, 120, 600), "reaction": (1, 240, 1200),
        "contacts": (15, 20, 60), "create": (90, 5, 12),
    },
}
PRESET_LABELS: dict[str, str] = {
    "careful": "Осторожный",
    "balanced": "Обычный",
    "bold": "Смелый",
    "off": "Выключен",
}
DEFAULT_PRESET = "balanced"

# Границы ручной правки: (минимальный интервал, в час, в сутки).
_BOUNDS = (3600, 5000, 50000)
_FIELDS = ("min_interval_s", "per_hour", "per_day")

# Остаток интервала, который дверь выжидает сама. Дольше — отказ с паузой:
# держать запрос на двери минутами нельзя (отмена операции и аренда
# аккаунта ждали бы вместе с ним).
INLINE_WAIT_MAX_S = 30.0
# Сколько живёт отметка «эта пауза — наша» (её читает flood_engine у того же
# исполнителя сразу после отказа).
_SELF_IMPOSED_TTL_S = 120.0
_DAY_S = 86400.0
_HOUR_S = 3600.0


# ── Политика ────────────────────────────────────────────────────────────────

def _clamp_int(v: Any, hi: int) -> int | None:
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return max(0, min(hi, n))


def normalize_overrides(raw: Any) -> dict[str, dict[str, int]]:
    """Правки владельца в чистом виде: только известные виды и поля, в границах.

    jsonb из базы приходит строкой — разбираем здесь, а не у вызывающих."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, int]] = {}
    for kind, vals in raw.items():
        if kind not in KINDS or not isinstance(vals, dict):
            continue
        clean = {}
        for i, f in enumerate(_FIELDS):
            if f in vals and vals[f] is not None and vals[f] != "":
                n = _clamp_int(vals[f], _BOUNDS[i])
                if n is not None:
                    clean[f] = n
        if clean:
            out[kind] = clean
    return out


def resolve_limits(preset: str | None, overrides: Any = None) -> dict[str, dict[str, int]]:
    """Итоговые лимиты по видам: профиль + правки. 0 — без лимита."""
    preset = preset if preset in PRESETS or preset == "off" else DEFAULT_PRESET
    base = PRESETS.get(preset)
    ov = normalize_overrides(overrides)
    out: dict[str, dict[str, int]] = {}
    for kind in KINDS:
        if base is None:
            row = {"min_interval_s": 0, "per_hour": 0, "per_day": 0}
        else:
            mi, ph, pd = base[kind]
            row = {"min_interval_s": mi, "per_hour": ph, "per_day": pd}
        row.update(ov.get(kind, {}))
        out[kind] = row
    return out


# owner_id → (preset, overrides). Читается из базы циклом обмена.
_POLICIES: dict[int, tuple[str, dict]] = {}
_LIMITS_CACHE: dict[int, dict[str, dict[str, int]]] = {}
_DEFAULT_LIMITS = resolve_limits(DEFAULT_PRESET)


def set_policy(owner_id: int, preset: str | None, overrides: Any = None) -> None:
    oid = int(owner_id)
    preset = preset if preset in PRESETS or preset == "off" else DEFAULT_PRESET
    ov = normalize_overrides(overrides)
    _POLICIES[oid] = (preset, ov)
    _LIMITS_CACHE[oid] = resolve_limits(preset, ov)


def limits_for_owner(owner_id: int | None) -> dict[str, dict[str, int]]:
    if owner_id is None:
        return _DEFAULT_LIMITS
    return _LIMITS_CACHE.get(int(owner_id), _DEFAULT_LIMITS)


def _owner_of(account_id: int) -> int | None:
    try:
        from services import account_manager as _am
        return (_am._ACC_TRANSPORT.get(int(account_id)) or {}).get("owner_id")
    except Exception:
        return None


# ── Окна ────────────────────────────────────────────────────────────────────

# (аккаунт, вид) → отметки времени действий (time.time()), старые слева.
_WINDOWS: dict[tuple[int, str], deque] = {}
# (аккаунт, вид) → не раньше какого момента следующее действие.
_NEXT_AT: dict[tuple[int, str], float] = {}
# Действия, ещё не записанные в базу: (аккаунт, вид, время).
_UNSAVED: list[tuple[int, str, float]] = []
_UNSAVED_MAX = 50000
# Аккаунт → (до какого monotonic отметка жива, секунды паузы, причина).
_SELF_IMPOSED: dict[int, tuple[float, float, str]] = {}


def _prune(dq: deque, now: float) -> None:
    edge = now - _DAY_S
    while dq and dq[0] <= edge:
        dq.popleft()


def note_bots(result) -> None:
    """Запомнить ботов из ответа Telegram (users[] / User / список User)."""
    users = getattr(result, "users", None)
    if users is None:
        users = result if isinstance(result, (list, tuple)) else [result]
    for u in users or ():
        if type(u).__name__ == "User" and getattr(u, "bot", False):
            uid = getattr(u, "id", None)
            if isinstance(uid, int) and len(_BOT_IDS) < _BOT_IDS_MAX:
                _BOT_IDS.add(uid)


def kinds_of(request, *, to_a_person=None) -> list[str]:
    """Виды действий в запросе (одном или пачке). Пустой список — не считаем."""
    items = request if isinstance(request, (list, tuple)) else [request]
    out: list[str] = []
    for r in items:
        if r is None:
            continue
        name = type(r).__name__
        kind = _REQUEST_KIND.get(name)
        if kind is None and name in _SEND_REQUESTS:
            peer = getattr(r, "peer", None)
            if peer is None:
                peer = getattr(r, "to_peer", None)
            pname = type(peer).__name__
            if pname in ("InputPeerSelf", "NoneType"):
                continue  # «Избранное» — не действие наружу
            uid = getattr(peer, "user_id", None)
            if uid in _SERVICE_BOTS:
                continue  # переписка с @BotFather/@SpamBot — служебная
            if uid is not None and uid in _BOT_IDS:
                continue  # сообщение боту — не рассылка людям
            person = to_a_person(r) if to_a_person else pname in (
                "InputPeerUser", "InputUser", "PeerUser")
            kind = "dm" if person else "post"
        if kind:
            # Пачка людей одним запросом (InviteToChannelRequest с N
            # пользователями) — это N приглашённых для потолков часа и суток:
            # Telegram считает людей, а не нажатия кнопки.
            n = 1
            if name == "InviteToChannelRequest":
                n = max(1, len(getattr(r, "users", None) or ()))
            out.extend([kind] * n)
    return out


# ── Батч как одно действие ──────────────────────────────────────────────────
#
# Владелец (16.12.2026): «размер батча — сколько людей приглашается за один
# раз, как в Telegram, где выбираешь 30 человек и жмёшь одну кнопку. Между
# людьми одного батча задержки быть не должно». Интервал вида — это пауза
# МЕЖДУ батчами: первый запрос батча выжидает его как обычно, а пока батч
# открыт (`batch_slot`), остальные его запросы интервал не ждут. Потолки часа
# и суток считаются по людям и действуют и внутри батча.
_BATCH: contextvars.ContextVar[frozenset] = contextvars.ContextVar(
    "pace_guard_batch", default=frozenset())


class batch_slot:
    """Пока открыт — интервал вида для этого аккаунта уже выдержан.

    Работает по контексту asyncio: видят его запросы этой задачи и задач,
    созданных из неё (`asyncio.wait_for` в том числе), и больше никто."""

    def __init__(self, account_id, kind: str = "invite"):
        try:
            self._key = (int(account_id), kind)
        except (TypeError, ValueError):
            self._key = None
        self._token = None

    def __enter__(self):
        if self._key is not None:
            self._token = _BATCH.set(_BATCH.get() | {self._key})
        return self

    def __exit__(self, *exc):
        if self._token is not None:
            _BATCH.reset(self._token)
            self._token = None
        return False


def in_batch(account_id, kind: str) -> bool:
    try:
        return (int(account_id), kind) in _BATCH.get()
    except (TypeError, ValueError):
        return False


def _wait_for(aid: int, kind: str, lim: dict[str, int], now: float) -> tuple[float, str]:
    """Сколько ждать до разрешённого действия этого вида и почему (0 — можно)."""
    key = (aid, kind)
    dq = _WINDOWS.get(key)
    if dq:
        _prune(dq, now)
    waits: list[tuple[float, str]] = []
    label = KIND_LABELS.get(kind, kind).lower()
    per_day = int(lim.get("per_day") or 0)
    per_hour = int(lim.get("per_hour") or 0)
    if per_day > 0 and dq and len(dq) >= per_day:
        waits.append((dq[len(dq) - per_day] + _DAY_S - now,
                      f"суточный лимит: {label} — {per_day} в сутки"))
    if per_hour > 0 and dq:
        in_hour = [t for t in dq if t > now - _HOUR_S]
        if len(in_hour) >= per_hour:
            waits.append((in_hour[len(in_hour) - per_hour] + _HOUR_S - now,
                          f"лимит в час: {label} — {per_hour} в час"))
    nxt = _NEXT_AT.get(key, 0.0)
    if nxt > now and key not in _BATCH.get():
        waits.append((nxt - now, f"интервал: {label} — не чаще раза в "
                                 f"{int(lim.get('min_interval_s') or 0)} с"))
    if not waits:
        return 0.0, ""
    return max(waits, key=lambda w: w[0])


def check(account_id, request, *, in_operation: bool = True,
          to_a_person=None, now: float | None = None) -> tuple[float, str, list[str]]:
    """Сколько ждать перед этим запросом, причина и виды, которые он несёт.

    (0, "", kinds) — можно отправлять; потом обязательно `note_sent`."""
    try:
        aid = int(account_id)
    except (TypeError, ValueError):
        return 0.0, "", []
    kinds = kinds_of(request, to_a_person=to_a_person)
    if not in_operation:
        kinds = [k for k in kinds if k in _DIRECT_KINDS]
    if not kinds:
        return 0.0, "", []
    now = time.time() if now is None else now
    limits = limits_for_owner(_owner_of(aid))
    best = (0.0, "")
    # Пачка из N однотипных действий — это N действий: проверяем, что влезет вся.
    for kind in set(kinds):
        need = kinds.count(kind)
        lim = limits.get(kind) or {}
        w, why = _wait_for(aid, kind, lim, now)
        if need > 1 and w <= 0:
            dq = _WINDOWS.get((aid, kind)) or ()
            ph, pd = int(lim.get("per_hour") or 0), int(lim.get("per_day") or 0)
            in_hour = sum(1 for t in dq if t > now - _HOUR_S)
            # Батч крупнее самого потолка не влез бы никогда: такой батч
            # проходит, когда окно пустое, иначе ждёт, пока оно опустеет.
            # Резать батч предохранитель не вправе — размер задал владелец.
            if (ph and in_hour and in_hour + need > ph) or \
                    (pd and dq and len(dq) + need > pd):
                w, why = _HOUR_S, f"пачка из {need} не влезает в лимит: " \
                                  f"{KIND_LABELS.get(kind, kind).lower()}"
        if w > best[0]:
            best = (w, why)
    return best[0], best[1], kinds


def note_sent(account_id, kinds: Iterable[str], *, now: float | None = None) -> None:
    """Действие ушло к Telegram — посчитать в окна и поставить интервал."""
    try:
        aid = int(account_id)
    except (TypeError, ValueError):
        return
    now = time.time() if now is None else now
    limits = limits_for_owner(_owner_of(aid))
    for kind in kinds:
        key = (aid, kind)
        dq = _WINDOWS.setdefault(key, deque())
        dq.append(now)
        _prune(dq, now)
        mi = float((limits.get(kind) or {}).get("min_interval_s") or 0)
        if mi > 0:
            _NEXT_AT[key] = now + mi
        if len(_UNSAVED) < _UNSAVED_MAX:
            _UNSAVED.append((aid, kind, now))


def mark_self_imposed(account_id, seconds: float, reason: str) -> None:
    try:
        aid = int(account_id)
    except (TypeError, ValueError):
        return
    _SELF_IMPOSED[aid] = (time.monotonic() + _SELF_IMPOSED_TTL_S, float(seconds), reason)


def clear_self_imposed(account_id) -> None:
    try:
        _SELF_IMPOSED.pop(int(account_id), None)
    except (TypeError, ValueError):
        pass


def self_imposed(account_id, seconds: float | None = None) -> str | None:
    """Причина, если пауза аккаунта только что выписана предохранителем.

    `seconds` — пауза, которую пишет вызывающий: совпадает с нашей (с допуском
    на округление) — значит это наш отказ, а не настоящий FloodWait Telegram."""
    try:
        aid = int(account_id)
    except (TypeError, ValueError):
        return None
    rec = _SELF_IMPOSED.get(aid)
    if not rec:
        return None
    alive_until, secs, reason = rec
    if time.monotonic() > alive_until:
        _SELF_IMPOSED.pop(aid, None)
        return None
    if seconds is not None:
        try:
            if abs(float(seconds) - secs) > max(3.0, secs * 0.1):
                return None
        except (TypeError, ValueError):
            return None
    return reason


def refusal_text(reason: str, seconds: float) -> str:
    """Причина паузы по-русски для статуса аккаунта."""
    mins = max(1, int(round(seconds / 60.0)))
    when = f"{mins} мин" if mins < 120 else f"{round(mins / 60)} ч"
    return f"Предохранитель темпа: {reason}; пауза ≈ {when}"


def make_flood_error(request, seconds: float):
    """FloodWaitError с остатком — каждый исполнитель уже умеет на неё отвечать."""
    secs = int(seconds) + 1
    try:
        from telethon.errors import FloodWaitError
        try:
            err = FloodWaitError(request=request, capture=secs)
        except TypeError:
            err = FloodWaitError(f"A wait of {secs} seconds is required")
    except Exception:  # без telethon (тесты, лёгкие процессы)
        class FloodWaitError(Exception):  # noqa: N818 — имя ловят по строке
            pass
        err = FloodWaitError(f"A wait of {secs} seconds is required")
    err.seconds = secs
    err.infragram_pace_guard = True
    return err


async def guard(account_id, request, *, in_operation: bool, to_a_person=None) -> list[str]:
    """Дверь: выждать короткий интервал или отказать паузой. Вернуть виды
    действий запроса (их надо отметить `note_sent` перед отправкой)."""
    wait, why, kinds = check(account_id, request, in_operation=in_operation,
                             to_a_person=to_a_person)
    if not kinds:
        return []
    if wait > INLINE_WAIT_MAX_S:
        mark_self_imposed(account_id, int(wait) + 1, why)
        _metric("refused", kinds[0])
        log.info("acc=%s: предохранитель темпа — %s, пауза %.0f с",
                 account_id, why, wait)
        raise make_flood_error(request, wait)
    if wait > 0:
        _metric("waited", kinds[0])
        await asyncio.sleep(wait)
        # Пока ждали, мог отработать сосед по тому же аккаунту.
        wait2, why2, _ = check(account_id, request, in_operation=in_operation,
                               to_a_person=to_a_person)
        if wait2 > INLINE_WAIT_MAX_S:
            mark_self_imposed(account_id, int(wait2) + 1, why2)
            raise make_flood_error(request, wait2)
        if wait2 > 0:
            await asyncio.sleep(wait2)
    return kinds


def _metric(kind: str, action: str) -> None:
    try:
        from services import metrics as _m
        _m.inc("infragram_pace_guard_total", {"kind": kind, "action": action})
    except Exception:
        pass


# ── Сводка для экрана ───────────────────────────────────────────────────────

def usage(account_id: int, limits: dict[str, dict[str, int]],
          now: float | None = None) -> dict[str, dict]:
    """Расход лимитов аккаунта по видам (из окон этого процесса)."""
    now = time.time() if now is None else now
    aid = int(account_id)
    out = {}
    for kind in KINDS:
        dq = _WINDOWS.get((aid, kind))
        if dq:
            _prune(dq, now)
        day = len(dq) if dq else 0
        hour = sum(1 for t in dq if t > now - _HOUR_S) if dq else 0
        if not day:
            continue
        wait, why = _wait_for(aid, kind, limits.get(kind) or {}, now)
        out[kind] = {"hour": hour, "day": day,
                     "next_in_s": int(wait) if wait > 0 else 0,
                     "why": why}
    return out


# ── Обмен с базой ───────────────────────────────────────────────────────────

_last_seen_id = 0
_hydrated = False


def _merge(aid: int, kind: str, ts: float, now: float) -> None:
    if ts <= now - _DAY_S or kind not in KINDS:
        return
    dq = _WINDOWS.setdefault((int(aid), kind), deque())
    # Вставка по времени: чужие строки приходят с опозданием на круг обмена.
    if not dq or dq[-1] <= ts:
        dq.append(ts)
    else:
        items = sorted(list(dq) + [ts])
        dq.clear()
        dq.extend(items)


async def load_policies(pool) -> int:
    rows = await pool.fetch("SELECT owner_id, preset, overrides FROM account_pace_policy")
    seen = set()
    for r in rows:
        set_policy(int(r["owner_id"]), r["preset"], r["overrides"])
        seen.add(int(r["owner_id"]))
    for oid in [o for o in _POLICIES if o not in seen]:
        _POLICIES.pop(oid, None)
        _LIMITS_CACHE.pop(oid, None)
    return len(rows)


def _default_worker() -> str:
    import os
    import socket
    return f"{socket.gethostname()}:{os.getpid()}"


_WORKER_ID = _default_worker()


async def flush_and_pull(pool, worker_id: str = "") -> int:
    """Записать свои действия и дочитать чужие. Возвращает число записанных.

    Сбой записи возвращает действия в очередь: потерянная строка — это
    аккаунт, который после деплоя выглядит свежим и снова получает полный
    лимит. Имя процесса у строк есть всегда: по нему свои строки не
    перечитываются как чужие (иначе каждое действие считалось бы дважды)."""
    global _last_seen_id, _hydrated
    wid = worker_id or _WORKER_ID
    items = list(_UNSAVED)
    del _UNSAVED[:len(items)]
    if items:
        try:
            await pool.execute(
                """INSERT INTO account_pace_events (account_id, kind, at, worker_id)
                   SELECT t.aid, t.kind, to_timestamp(t.ts), $4
                     FROM unnest($1::bigint[], $2::text[], $3::float8[])
                          AS t(aid, kind, ts)""",
                [i[0] for i in items], [i[1] for i in items],
                [float(i[2]) for i in items], wid)
        except BaseException:
            _UNSAVED[:0] = items
            raise
    now = time.time()
    if not _hydrated:
        # Первый круг процесса: всё за сутки, включая строки прошлой жизни
        # этого же процесса (до деплоя), кроме того, что уже в окнах.
        rows = await pool.fetch(
            """SELECT id, account_id, kind, EXTRACT(EPOCH FROM at) AS ts, worker_id
                 FROM account_pace_events
                WHERE at > NOW() - INTERVAL '24 hours'
                ORDER BY id""")
        for r in rows:
            if r["worker_id"] != wid:
                _merge(int(r["account_id"]), r["kind"], float(r["ts"]), now)
            _last_seen_id = max(_last_seen_id, int(r["id"]))
        _hydrated = True
    else:
        rows = await pool.fetch(
            """SELECT id, account_id, kind, EXTRACT(EPOCH FROM at) AS ts
                 FROM account_pace_events
                WHERE id > $1 AND worker_id IS DISTINCT FROM $2
                  AND at > NOW() - INTERVAL '24 hours'
                ORDER BY id LIMIT 20000""", _last_seen_id, wid)
        for r in rows:
            _merge(int(r["account_id"]), r["kind"], float(r["ts"]), now)
            _last_seen_id = max(_last_seen_id, int(r["id"]))
    return len(items)


async def prune(pool) -> None:
    await pool.execute(
        "DELETE FROM account_pace_events WHERE at < NOW() - INTERVAL '2 days'")


_POLICY_EVERY_S = 30.0
_PRUNE_EVERY_S = 3600.0
_last_policy_at = 0.0
_last_prune_at = 0.0


async def sync(pool, worker_id: str = "") -> int:
    """Круг обмена с базой (зовёт pacing_store): политики владельцев раз в
    полминуты, свои действия и чужие каждый круг, уборка хвоста раз в час."""
    global _last_policy_at, _last_prune_at
    mono = time.monotonic()
    if mono - _last_policy_at >= _POLICY_EVERY_S:
        await load_policies(pool)
        _last_policy_at = mono
    n = await flush_and_pull(pool, worker_id)
    if mono - _last_prune_at >= _PRUNE_EVERY_S:
        await prune(pool)
        _last_prune_at = mono
    return n


# ── Политика в базе ─────────────────────────────────────────────────────────

async def get_policy(pool, owner_id: int) -> dict:
    row = await pool.fetchrow(
        "SELECT preset, overrides FROM account_pace_policy WHERE owner_id=$1",
        int(owner_id))
    preset = (row["preset"] if row else None) or DEFAULT_PRESET
    if preset not in PRESETS and preset != "off":
        preset = DEFAULT_PRESET
    ov = normalize_overrides(row["overrides"] if row else {})
    return {"preset": preset, "overrides": ov,
            "limits": resolve_limits(preset, ov)}


async def save_policy(pool, owner_id: int, preset: str | None = None,
                      overrides: Any = None, *, reset_overrides: bool = False) -> dict:
    """Сохранить профиль и/или правки. Смена профиля без правок сбрасывает
    правки: владелец, выбравший «Осторожный», ждёт осторожных чисел, а не
    своих старых поверх них."""
    cur = await get_policy(pool, owner_id)
    new_preset = cur["preset"]
    if preset is not None:
        if preset not in PRESETS and preset != "off":
            raise ValueError("Неизвестный профиль темпа")
        new_preset = preset
    if overrides is not None:
        ov = normalize_overrides(overrides)
        merged = {} if reset_overrides else dict(cur["overrides"])
        for k, v in ov.items():
            merged[k] = {**merged.get(k, {}), **v}
        # Значение, совпавшее с профилем, — не правка.
        base = resolve_limits(new_preset)
        for k in list(merged):
            merged[k] = {f: n for f, n in merged[k].items() if base[k][f] != n}
            if not merged[k]:
                merged.pop(k)
    elif preset is not None:
        merged = {}
    else:
        merged = cur["overrides"]
    await pool.execute(
        """INSERT INTO account_pace_policy (owner_id, preset, overrides, updated_at)
           VALUES ($1, $2, $3::jsonb, NOW())
           ON CONFLICT (owner_id) DO UPDATE
              SET preset = EXCLUDED.preset, overrides = EXCLUDED.overrides,
                  updated_at = NOW()""",
        int(owner_id), new_preset, json.dumps(merged))
    set_policy(int(owner_id), new_preset, merged)
    return await get_policy(pool, owner_id)


async def usage_from_db(pool, owner_id: int) -> dict[int, dict[str, dict]]:
    """Расход по аккаунтам владельца из общей таблицы: экран мини-аппа живёт в
    веб-процессе, а действия делает воркер, поэтому память тут не годится."""
    rows = await pool.fetch(
        """SELECT e.account_id, e.kind,
                  COUNT(*) FILTER (WHERE e.at > NOW() - INTERVAL '1 hour') AS hour,
                  COUNT(*) AS day,
                  EXTRACT(EPOCH FROM MAX(e.at)) AS last_ts,
                  EXTRACT(EPOCH FROM MIN(e.at)) AS first_ts
             FROM account_pace_events e
             JOIN tg_accounts a ON a.id = e.account_id AND a.owner_id = $1
            WHERE e.at > NOW() - INTERVAL '24 hours'
            GROUP BY e.account_id, e.kind""", int(owner_id))
    out: dict[int, dict[str, dict]] = {}
    for r in rows:
        out.setdefault(int(r["account_id"]), {})[r["kind"]] = {
            "hour": int(r["hour"]), "day": int(r["day"]),
            "last_ts": float(r["last_ts"]) if r["last_ts"] is not None else None,
        }
    return out


def _reset_for_tests() -> None:
    global _last_seen_id, _hydrated, _last_policy_at, _last_prune_at
    _last_policy_at = _last_prune_at = 0.0
    _WINDOWS.clear()
    _NEXT_AT.clear()
    _UNSAVED.clear()
    _SELF_IMPOSED.clear()
    _POLICIES.clear()
    _LIMITS_CACHE.clear()
    _last_seen_id = 0
    _hydrated = False

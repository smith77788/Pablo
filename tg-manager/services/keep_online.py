"""«Держать в сети»: аккаунты флота видны «в сети» по режимам владельца.

ЗАЧЕМ. До этого модуля аккаунт был «в сети» только пока на нём шла операция:
подключение открывалось под дело и закрывалось через две минуты простоя
(services/shared_sessions), а статус в Telegram гас через пять минут после
последнего действия. Владелец видел флот «был(а) недавно» почти всегда и не
мог это изменить ничем.

РЕЖИМЫ (флажки на аккаунт, сочетаются):
  • always  — круглосуточно;
  • day     — днём, 9:00–18:00 по местному времени аккаунта;
  • evening — вечером, 18:00–24:00;
  • mixed   — смешанный: заходы в случайное время на случайный срок, от
              нескольких секунд до нескольких десятков минут, и так постоянно.
Границы окон у каждого аккаунта сдвинуты на свои ±20 минут: флот, который
весь разом выходит в сеть ровно в 9:00, — подпись фермы, а не людей.
Местное время — по стране прокси аккаунта, без прокси — по поясу владельца.

КАК. Один цикл в процессе (тот же, где op_worker: общее подключение живёт в
процессе). Аккаунт, которому сейчас нужно быть в сети, берёт ОБЩЕЕ подключение
(операции и прогрев идут через него же, не мешая) и шлёт
account.updateStatus(offline=False) раз в 2,5–4 минуты — так делает
официальный клиент, а Telegram гасит статус через 5 минут тишины. Когда окно
закрылось или заход «смешанного» кончился — updateStatus(offline=True), как
закрытое приложение. Вне окон «дневного»/«вечернего» подключение отпускается;
у «смешанного» между заходами — держится (приложение в фоне), чтобы не
переподключаться десятки раз в час.

ОГРАНИЧЕНИЯ (против флуда и риска для аккаунта):
  • не трогаем аккаунт выключенный, мёртвый (бан, спам-блок, отозванная
    сессия), на флуд-паузе (cooldown_until) и в карантине infra_memory;
  • FloodWait от Telegram → пауза на его срок, записанная в пульс аккаунта
    (flood_engine.note_flood), как у любого действия;
  • новые подключения — не чаще одного в 4–10 секунд на весь флот;
  • не больше KEEP_ONLINE_MAX_PER_OWNER аккаунтов у владельца (по умолчанию 100);
  • нужен общий режим подключений (/fleet_parallel, по умолчанию включён): без
    него удержание блокировало бы сессию для операций; и один процесс-
    исполнитель (при OP_SHARDED_EXECUTOR=1 удержание выключено);
  • держатель «мягкий»: отдельному подключению (проверка здоровья и т. п.) он
    уступает сессию сразу (shared_sessions.yield_soft) и возвращается позже.

ПЕРЕПОДКЛЮЧЕНИЕ И ТРЕВОГА. Упавшее подключение берётся заново с нарастающей
паузой (1, 2, 4… до 15 минут). Три сбоя подряд — одно сообщение владельцу
(«не держится в сети» с причиной); вернулся — состояние в карточке снова
«в сети». Состояние и причина пишутся в tg_accounts.keep_online_state/_note.

ОТКАТ. Снять флажки у аккаунтов (карточка или массово) — держатель отпустит
подключения на ближайшем круге. Аварийно: KEEP_ONLINE_DISABLED=1.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from datetime import datetime, timezone
from typing import Any, Iterable

log = logging.getLogger(__name__)

# ── Режимы ───────────────────────────────────────────────────────────────────

MODES: dict[str, str] = {
    "always": "Круглосуточно",
    "day": "Днём (9–18)",
    "evening": "Вечером (18–24)",
    "mixed": "Смешанный",
}
MODE_HINTS: dict[str, str] = {
    "always": "в сети всё время",
    "day": "в сети с 9:00 до 18:00 по местному времени",
    "evening": "в сети с 18:00 до полуночи по местному времени",
    "mixed": "заходит в случайное время на случайный срок — от секунд до десятков минут",
}
# Окна в минутах от полуночи по местному времени: [начало, конец).
WINDOWS: dict[str, tuple[int, int]] = {
    "day": (9 * 60, 18 * 60),
    "evening": (18 * 60, 24 * 60),
}
EDGE_JITTER_MIN = 20

STATES: dict[str, str] = {
    "online": "🟢 В сети",
    "waiting": "🌙 Вне окна",
    "idle": "⏳ Ждёт захода",
    "connecting": "🔄 Подключается",
    "paused": "⏸ На паузе",
    "error": "⚠️ Не держится в сети",
}

# ── Темп ─────────────────────────────────────────────────────────────────────

PING_MIN_S = 150.0          # официальный клиент обновляет статус раз в ~3,5 мин,
PING_MAX_S = 230.0          # Telegram гасит «в сети» через 5 минут тишины
MIXED_GAP_MIN_S = 3 * 60.0  # пауза между заходами «смешанного»
MIXED_GAP_MAX_S = 45 * 60.0
MIXED_BURST_MIN_S = 5.0     # заход: от нескольких секунд…
MIXED_BURST_MAX_S = 40 * 60.0  # …до нескольких десятков минут
CONNECT_GAP_MIN_S = 4.0     # новые подключения по флоту — не чаще
CONNECT_GAP_MAX_S = 10.0
YIELD_PAUSE_S = 180.0       # уступил сессию — вернуться не раньше
TICK_S = 5.0
STEP_PARALLEL = 8
REFRESH_S = 30.0
QUARANTINE_TTL_S = 600.0
ALERT_AFTER_FAILS = 3
SEEN_WRITE_S = 300.0        # отметку «был в сети» пишем не чаще
_TG_TIMEOUT = 30.0


def max_per_owner() -> int:
    """Сколько аккаунтов одного владельца держится одновременно (1…500)."""
    from config import env_text
    try:
        v = int(env_text("KEEP_ONLINE_MAX_PER_OWNER", "") or 100)
    except ValueError:
        v = 100
    return max(1, min(500, v))


def disabled() -> bool:
    """Аварийный выключатель KEEP_ONLINE_DISABLED=1 (читается на каждом круге)."""
    from config import env_text
    return env_text("KEEP_ONLINE_DISABLED", "").strip().lower() in ("1", "true", "yes", "on")


def normalize_modes(raw: Any) -> list[str] | None:
    """Список режимов из запроса/базы в каноническом порядке. None — неверный ввод.

    Принимает список строк; неизвестный режим — ошибка, а не молчаливый
    пропуск: владелец должен увидеть, что выбор не принят. ЧИСТАЯ.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [p for p in raw.replace(",", " ").split() if p]
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return None
    picked = set()
    for item in raw:
        if not isinstance(item, str) or item.strip().lower() not in MODES:
            return None
        picked.add(item.strip().lower())
    return [m for m in MODES if m in picked]


def modes_label(modes: Iterable[str]) -> str:
    ms = [m for m in MODES if m in set(modes or ())]
    return ", ".join(MODES[m].lower() for m in ms) if ms else "выключено"


def edge_shift_min(account_id: int) -> int:
    """Свой сдвиг границ окна аккаунта, −20…+20 минут, стабильный. ЧИСТАЯ."""
    h = hashlib.sha256(f"keep_online:{int(account_id)}".encode()).digest()
    return int.from_bytes(h[:2], "big") % (2 * EDGE_JITTER_MIN + 1) - EDGE_JITTER_MIN


def in_window(modes: Iterable[str], local_minute: int, account_id: int) -> bool:
    """Нужно ли аккаунту быть в сети по окнам (без «смешанного»). ЧИСТАЯ.

    local_minute — минута от местной полуночи (0…1439).
    """
    ms = set(modes or ())
    if "always" in ms:
        return True
    shift = edge_shift_min(account_id)
    m = int(local_minute) % 1440
    for name, (start, end) in WINDOWS.items():
        if name not in ms:
            continue
        s = (start + shift) % 1440
        e = (end + shift) % 1440
        if s < e:
            if s <= m < e:
                return True
        elif m >= s or m < e:
            return True
    return False


def mixed_burst_seconds(rng: random.Random) -> float:
    """Длина захода «смешанного»: логравномерно от 5 секунд до 40 минут.

    Логравномерно — чтобы коротких «глянул и вышел» было много, а долгих
    сидений мало, как у людей; равномерное давало бы почти одни долгие. ЧИСТАЯ.
    """
    import math
    lo, hi = math.log(MIXED_BURST_MIN_S), math.log(MIXED_BURST_MAX_S)
    return float(math.exp(rng.uniform(lo, hi)))


def mixed_gap_seconds(rng: random.Random) -> float:
    return float(rng.uniform(MIXED_GAP_MIN_S, MIXED_GAP_MAX_S))


def ping_interval(rng: random.Random) -> float:
    return float(rng.uniform(PING_MIN_S, PING_MAX_S))


def describe(row: Any) -> dict:
    """Состояние «держать в сети» для карточки (бот и мини-апп). ЧИСТАЯ.

    row — строка tg_accounts (или dict) с колонками keep_online_*.
    """
    get = (row.get if hasattr(row, "get") else (lambda k, d=None: d))
    modes = normalize_modes(list(get("keep_online_modes") or [])) or []
    state = get("keep_online_state") or ""
    seen = get("keep_online_seen_at")
    if not modes:
        state_title = "Выключено"
        state = "off"
    else:
        state_title = STATES.get(state, "⏳ Скоро подключится")
    return {
        "modes": modes,
        "enabled": bool(modes),
        "label": modes_label(modes),
        "state": state or "pending",
        "state_title": state_title,
        "note": (get("keep_online_note") or "") if modes else "",
        "seen_at": seen.isoformat() if hasattr(seen, "isoformat") else None,
        "choices": [{"key": k, "title": v, "hint": MODE_HINTS[k]} for k, v in MODES.items()],
    }


# ── Запись выбора владельца ──────────────────────────────────────────────────

async def set_modes(pool, owner_id: int, account_ids: list[int], modes: list[str]) -> int:
    """Записать режимы выбранным аккаунтам владельца. Возвращает число изменённых.

    Владелец берётся в самом запросе: чужой id в списке молча не пройдёт.
    Сброс состояния — чтобы карточка не показывала «в сети» от прошлого выбора.
    """
    ids = sorted({int(i) for i in account_ids if int(i) > 0})
    if not ids:
        return 0
    res = await pool.execute(
        """UPDATE tg_accounts
              SET keep_online_modes = $3::text[],
                  keep_online_state = CASE WHEN cardinality($3::text[]) = 0 THEN NULL
                                           ELSE keep_online_state END,
                  keep_online_note  = CASE WHEN cardinality($3::text[]) = 0 THEN NULL
                                           ELSE keep_online_note END
            WHERE owner_id = $1 AND id = ANY($2::bigint[])""",
        int(owner_id), ids, list(modes))
    try:
        return int(str(res).split()[-1])
    except (ValueError, IndexError):
        return 0


SCOPES = ("ids", "all", "pool", "project")


async def resolve_scope(pool, owner_id: int, scope: str, value: Any = None) -> list[int]:
    """Аккаунты владельца под выбор: список, весь флот, пул или проект.

    Мёртвые (бан, отозванная сессия) в «весь флот», пул и проект не входят:
    держать их в сети нечем. Явный список берётся как есть (свои — проверит
    запись). Потолок — max_per_owner()+, чтобы не тащить чужой порядок величин.
    """
    from services import account_status as _st
    limit = 2000
    if scope == "ids":
        raw = value if isinstance(value, list) else []
        return sorted({int(x) for x in raw if type(x) is int and 0 < x < 2**63})[:limit]
    name = str(value or "").strip()
    if scope == "all":
        rows = await pool.fetch(
            "SELECT id, acc_status FROM tg_accounts WHERE owner_id = $1 ORDER BY id LIMIT 2000",
            int(owner_id))
    elif scope == "pool" and name:
        rows = await pool.fetch(
            "SELECT id, acc_status FROM tg_accounts WHERE owner_id = $1 AND pool = $2 "
            "ORDER BY id LIMIT 2000", int(owner_id), name)
    elif scope == "project" and name:
        rows = await pool.fetch(
            "SELECT id, acc_status FROM tg_accounts WHERE owner_id = $1 AND project = $2 "
            "ORDER BY id LIMIT 2000", int(owner_id), name)
    else:
        return []
    return [int(r["id"]) for r in rows if not _st.is_dead(r["acc_status"])]


async def groups(pool, owner_id: int) -> dict:
    """Пулы и проекты владельца с числом аккаунтов — для выбора «кому включить»."""
    pools = await pool.fetch(
        "SELECT pool AS name, COUNT(*) AS n FROM tg_accounts "
        "WHERE owner_id=$1 AND COALESCE(pool,'') <> '' GROUP BY pool ORDER BY pool LIMIT 100",
        int(owner_id))
    projects = await pool.fetch(
        "SELECT project AS name, COUNT(*) AS n FROM tg_accounts "
        "WHERE owner_id=$1 AND COALESCE(project,'') <> '' GROUP BY project ORDER BY project LIMIT 100",
        int(owner_id))
    return {
        "pools": [{"name": r["name"], "count": int(r["n"])} for r in pools],
        "projects": [{"name": r["name"], "count": int(r["n"])} for r in projects],
    }


# ── Держатель ────────────────────────────────────────────────────────────────

def _metric(name: str, value: float = 1.0, **labels) -> None:
    try:
        from services import metrics as _m
        _m.inc(name, {k: str(v) for k, v in labels.items() if v is not None}, value)
    except Exception:
        pass


class _Acc:
    """Состояние одного аккаунта в памяти цикла."""

    __slots__ = ("id", "owner_id", "client", "key", "online", "next_ping",
                 "burst_until", "next_burst", "fails", "retry_at", "yielded_until",
                 "alerted", "state", "note", "written", "seen_written", "token")

    def __init__(self, acc_id: int, owner_id: int) -> None:
        self.id = acc_id
        self.owner_id = owner_id
        self.client: Any = None
        self.key = ""
        self.online = False
        self.next_ping = 0.0
        self.burst_until = 0.0
        self.next_burst = 0.0
        self.fails = 0
        self.retry_at = 0.0
        self.yielded_until = 0.0
        self.alerted = False
        self.state = ""
        self.note = ""
        self.written: tuple[str, str] | None = None
        self.seen_written = 0.0
        self.token = 0


class Keeper:
    """Цикл «держать в сети». Время и Telegram подменяются в тестах."""

    def __init__(self, pool, bot=None, *, clock=time.monotonic, rng: random.Random | None = None,
                 sleep=asyncio.sleep) -> None:
        self.pool = pool
        self.bot = bot
        self.clock = clock
        self.rng = rng or random.Random()
        self.sleep = sleep
        self.accs: dict[int, _Acc] = {}
        self.rows: dict[int, dict] = {}
        self.read_at = -1e18
        self.next_connect_at = 0.0
        self._quarantine: dict[int, tuple[float, bool]] = {}
        self._owner_tz: dict[int, tuple[float, Any]] = {}
        self._tokens = 0

    # -- чтение из базы --
    async def refresh(self) -> None:
        from services import account_status as _st
        from database import db as _db
        # Общая выборка аккаунта под Telethon: устройство, прокси и релей —
        # те же, что у операций, иначе держатель выходил бы в Telegram другим
        # человеком (tests/test_no_new_adhoc_account_selects.py).
        rows = await self.pool.fetch(_db.telethon_accounts_query(
            "a.keep_online_modes <> '{}' ORDER BY a.owner_id, a.id",
            extra_cols="a.is_active, a.cooldown_until, a.keep_online_modes, a.keep_online_state"))
        policies: dict[int, Any] = {}
        per_owner: dict[int, int] = {}
        cap = max_per_owner()
        fresh: dict[int, dict] = {}
        for r in rows:
            d = dict(r)
            d["alive"] = not _st.is_dead(d.get("acc_status"))
            owner = int(d["owner_id"])
            if owner not in policies:
                try:
                    policies[owner] = await _db.get_proxy_policy(self.pool, owner)
                except Exception:
                    policies[owner] = None
            if policies[owner] is not None:
                d["proxy_policy"] = policies[owner]
            n = per_owner.get(int(d["owner_id"]), 0) + 1
            per_owner[int(d["owner_id"])] = n
            d["over_cap"] = n > cap
            fresh[int(d["id"])] = d
        self.rows = fresh
        self.read_at = self.clock()

    async def _quarantined(self, acc_id: int) -> bool:
        now = self.clock()
        hit = self._quarantine.get(acc_id)
        if hit and now - hit[0] < QUARANTINE_TTL_S:
            return hit[1]
        try:
            from services import infra_memory
            q = bool(await infra_memory.is_account_quarantined(self.pool, acc_id))
        except Exception:
            q = False
        self._quarantine[acc_id] = (now, q)
        return q

    async def _local_minute(self, row: dict, now_utc: datetime) -> int:
        tz = None
        try:
            from services import geo_tempo
            name = geo_tempo.timezone_for(row.get("geo_country"))
            if name:
                tz = geo_tempo._zoneinfo(name)
        except Exception:
            tz = None
        if tz is None:
            owner = int(row["owner_id"])
            hit = self._owner_tz.get(owner)
            if hit and self.clock() - hit[0] < 3600:
                tz = hit[1]
            else:
                try:
                    from services.crm_promises import owner_tz
                    tz = await owner_tz(self.pool, owner)
                except Exception:
                    tz = timezone.utc
                self._owner_tz[owner] = (self.clock(), tz)
        local = now_utc.astimezone(tz)
        return local.hour * 60 + local.minute

    # -- решения --
    def _pause_reason(self, row: dict) -> str | None:
        if row.get("over_cap"):
            return f"больше {max_per_owner()} аккаунтов в режиме — этот ждёт своей очереди"
        if not row.get("is_active", True):
            return "аккаунт выключен для работы"
        if not row.get("alive", True):
            return "аккаунт недоступен: бан, спам-блок или отозванная сессия"
        if not row.get("session_str"):
            return "нет сессии"
        cd = row.get("cooldown_until")
        if cd is not None:
            if cd.tzinfo is None:
                cd = cd.replace(tzinfo=timezone.utc)
            if cd > datetime.now(timezone.utc):
                return "флуд-пауза Telegram — вернётся сам после неё"
        try:
            from services import replica_guard
            if replica_guard.sharded_executor():
                # Операции этого аккаунта может взять ДРУГОЙ процесс со своим
                # подключением — удержание здесь дало бы два живых подключения
                # одной сессии (AUTH_KEY_DUPLICATED).
                return "несколько процессов-исполнителей: удержание выключено"
        except Exception:
            pass
        try:
            from services import shared_sessions
            if not shared_sessions.enabled(int(row["owner_id"])):
                return "выключен общий режим подключений (/fleet_parallel)"
        except Exception:
            pass
        return None

    def _want_online(self, a: _Acc, modes: list[str], local_minute: int) -> tuple[bool, bool]:
        """(быть в сети сейчас, держать подключение между заходами)."""
        now = self.clock()
        if in_window(modes, local_minute, a.id):
            return True, True
        if "mixed" not in modes:
            return False, False
        if now < a.burst_until:
            return True, True
        if a.next_burst <= 0.0:
            # Первый заход — не сразу у всех: случайная доля обычной паузы.
            a.next_burst = now + self.rng.uniform(5.0, MIXED_GAP_MAX_S / 3)
        if now >= a.next_burst:
            a.burst_until = now + mixed_burst_seconds(self.rng)
            a.next_burst = a.burst_until + mixed_gap_seconds(self.rng)
            return True, True
        return False, True

    # -- Telegram --
    async def _connect(self, a: _Acc, row: dict) -> bool:
        from services import account_manager as am
        from services import shared_sessions
        dev = {k: v for k, v in row.items() if k not in ("session_str", "over_cap", "alive")}
        client = am._make_client(row["session_str"], dev, low_risk=True)
        if not isinstance(client, shared_sessions.SharedClient):
            # Общий режим выключился между чтением и коннектом: держать
            # отдельное подключение нельзя — оно заперло бы сессию для операций.
            raise RuntimeError("выключен общий режим подключений")
        await am._connect_and_track(client, dev, "keep_online")
        a.client = client
        a.key = object.__getattribute__(client, "_sc_key")
        self._tokens += 1
        a.token = self._tokens

        async def _on_yield(acc=a, held=client):
            if acc.client is held:
                acc.client = None
                acc.online = False
                acc.yielded_until = self.clock() + YIELD_PAUSE_S
                acc.state, acc.note = "idle", "уступил сессию проверке — вернётся через пару минут"
                _metric("infragram_keep_online_yields_total", 1)
            await held.disconnect()

        shared_sessions.register_soft(a.key, a.token, _on_yield)
        return True

    async def _drop(self, a: _Acc) -> None:
        client, a.client = a.client, None
        a.online = False
        if client is None:
            return
        try:
            from services import shared_sessions
            shared_sessions.unregister_soft(a.key, a.token)
        except Exception:
            pass
        try:
            await client.disconnect()
        except Exception:
            log.debug("keep_online: отключение acc=%s не удалось", a.id, exc_info=True)

    async def _status(self, a: _Acc, offline: bool) -> None:
        from telethon.tl.functions.account import UpdateStatusRequest
        await asyncio.wait_for(a.client(UpdateStatusRequest(offline=offline)), timeout=_TG_TIMEOUT)

    def _connected(self, a: _Acc) -> bool:
        try:
            return bool(a.client is not None and a.client.is_connected())
        except Exception:
            return False

    async def _fail(self, a: _Acc, row: dict, note: str) -> None:
        await self._drop(a)
        a.fails += 1
        a.retry_at = self.clock() + min(900.0, 60.0 * (2 ** (a.fails - 1)))
        a.state, a.note = "error", note
        _metric("infragram_keep_online_drops_total", 1)
        if a.fails >= ALERT_AFTER_FAILS and not a.alerted:
            a.alerted = True
            await self._alert(row, note)

    async def _alert(self, row: dict, note: str) -> None:
        if self.bot is None:
            return
        label = (f"@{row['username']}" if row.get("username")
                 else row.get("first_name") or row.get("phone") or f"#{row['id']}")
        text = (f"⚠️ Аккаунт {label} не держится в сети: {note}.\n"
                "Infragram переподключает его сам; состояние — в карточке аккаунта.")
        try:
            from database import db as _db
            await _db.notify_if_enabled(
                self.pool, self.bot, int(row["owner_id"]), "restriction", text,
                dedup_key=f"keep_online_down:{row['id']}",
                link={"fn": "openAccount", "arg": int(row["id"])},
                project={"account_id": int(row["id"])})
        except Exception:
            log.debug("keep_online: тревога не ушла acc=%s", row.get("id"), exc_info=True)

    # -- один аккаунт за круг --
    async def step(self, a: _Acc, row: dict, now_utc: datetime) -> None:
        from telethon.errors import FloodWaitError
        now = self.clock()
        modes = normalize_modes(list(row.get("keep_online_modes") or [])) or []
        reason = self._pause_reason(row)
        if reason is None and await self._quarantined(a.id):
            reason = "карантин после ограничения Telegram — аккаунт отлёживается"
        if reason is not None:
            if a.online and self._connected(a):
                try:
                    await self._status(a, True)
                except Exception:
                    pass
            await self._drop(a)
            a.state, a.note = "paused", reason
            return
        want, hold = self._want_online(a, modes, await self._local_minute(row, now_utc))
        if not want:
            if a.online and self._connected(a):
                try:
                    await self._status(a, True)
                except FloodWaitError as e:
                    await self._note_flood(a, row, e)
                    return
                except Exception:
                    pass
            a.online = False
            if not hold:
                await self._drop(a)
                a.state, a.note = "waiting", "по выбранным режимам сейчас не в сети"
            else:
                a.state, a.note = "idle", "между случайными заходами"
            return
        if now < a.yielded_until or now < a.retry_at:
            return
        if not self._connected(a):
            if a.client is not None:
                await self._drop(a)
                _metric("infragram_keep_online_reconnects_total", 1)
            if now < self.next_connect_at:
                a.state = a.state or "connecting"
                return
            self.next_connect_at = now + self.rng.uniform(CONNECT_GAP_MIN_S, CONNECT_GAP_MAX_S)
            a.state, a.note = "connecting", ""
            try:
                await self._connect(a, row)
            except FloodWaitError as e:
                await self._note_flood(a, row, e)
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self._fail(a, row, _reason_ru(e))
                return
            a.online = False
        if a.online and now < a.next_ping:
            return
        try:
            await self._status(a, False)
        except FloodWaitError as e:
            await self._note_flood(a, row, e)
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            await self._fail(a, row, _reason_ru(e))
            return
        a.online = True
        a.fails = 0
        a.alerted = False
        a.state, a.note = "online", ""
        nxt = now + ping_interval(self.rng)
        if a.burst_until > now and not in_window(modes, await self._local_minute(row, now_utc), a.id):
            nxt = min(nxt, a.burst_until)
        a.next_ping = nxt
        _metric("infragram_keep_online_pings_total", 1)
        if now - a.seen_written >= SEEN_WRITE_S:
            a.seen_written = now
            try:
                await self.pool.execute(
                    "UPDATE tg_accounts SET keep_online_seen_at = NOW() WHERE id = $1", a.id)
            except Exception:
                log.debug("keep_online: seen_at acc=%s", a.id, exc_info=True)

    async def _note_flood(self, a: _Acc, row: dict, e: BaseException) -> None:
        secs = int(getattr(e, "seconds", 0) or 0)
        try:
            from services import flood_engine as _fe
            secs = int(await _fe.note_flood(self.pool, a.id, e, "keep_online") or secs)
        except Exception:
            log.debug("keep_online: note_flood acc=%s", a.id, exc_info=True)
        await self._drop(a)
        a.retry_at = self.clock() + max(60.0, float(secs))
        a.state, a.note = "paused", f"Telegram попросил паузу на {max(1, secs // 60)} мин"
        _metric("infragram_keep_online_floods_total", 1)

    async def _persist(self) -> None:
        for a in self.accs.values():
            cur = (a.state, a.note)
            if not a.state or cur == a.written:
                continue
            try:
                await self.pool.execute(
                    "UPDATE tg_accounts SET keep_online_state=$2, keep_online_note=$3 "
                    "WHERE id=$1 AND keep_online_modes <> '{}'",
                    a.id, a.state, (a.note or None))
                a.written = cur
            except Exception:
                log.debug("keep_online: состояние acc=%s не записано", a.id, exc_info=True)

    async def tick(self) -> None:
        if self.clock() - self.read_at >= REFRESH_S:
            await self.refresh()
        # Сняли флажки / удалили аккаунт — отпустить подключение.
        for acc_id in [i for i in self.accs if i not in self.rows]:
            a = self.accs.pop(acc_id)
            if a.online and self._connected(a):
                try:
                    await self._status(a, True)
                except Exception:
                    pass
            await self._drop(a)
        now_utc = datetime.now(timezone.utc)
        # Шаги аккаунтов — параллельно, но не все разом: один повисший запрос
        # не должен держать остальной флот без отметки «в сети».
        gate = asyncio.Semaphore(STEP_PARALLEL)

        async def _one(acc_id: int, row: dict) -> None:
            a = self.accs.get(acc_id)
            if a is None:
                a = self.accs[acc_id] = _Acc(acc_id, int(row["owner_id"]))
            async with gate:
                try:
                    await self.step(a, row, now_utc)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("keep_online: шаг acc=%s", acc_id)

        await asyncio.gather(*(_one(i, r) for i, r in list(self.rows.items())))
        await self._persist()

    async def close(self) -> None:
        for a in list(self.accs.values()):
            await self._drop(a)
        self.accs.clear()


def _reason_ru(e: BaseException) -> str:
    name = type(e).__name__
    if "AuthKey" in name or "Unauthorized" in name or "SessionRevoked" in name:
        return "сессия отозвана или недействительна — нужна переавторизация"
    if "Deactivated" in name or "Banned" in name:
        return "аккаунт заблокирован Telegram"
    if "SessionBusy" in name:
        return "сессию держит другое подключение"
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "Telegram не ответил вовремя"
    if isinstance(e, (ConnectionError, OSError)):
        return "нет связи с Telegram"
    msg = str(e).strip()
    if msg and any("а" <= ch <= "я" for ch in msg.lower()):
        return msg[:160]
    return "сбой подключения"


async def run(pool, bot=None) -> None:
    """Фоновый цикл (main.py)."""
    keeper = Keeper(pool, bot)
    log.info("keep_online: держатель присутствия запущен")
    try:
        while True:
            if disabled():
                await keeper.close()
            else:
                try:
                    await keeper.tick()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("keep_online: круг не удался")
            await asyncio.sleep(TICK_S)
    finally:
        await keeper.close()


__all__ = [
    "MODES", "STATES", "Keeper", "describe", "edge_shift_min", "groups", "in_window",
    "mixed_burst_seconds", "normalize_modes", "resolve_scope", "run", "set_modes",
]

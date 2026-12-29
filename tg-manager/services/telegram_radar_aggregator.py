"""Telegram Behavior Radar — агрегатор сдвигов в реакциях Telegram (Zero-PII).

Что считает. Только ответы САМОГО Telegram на действия аккаунтов флота, в
текущем окне (24 часа или 7 дней) против нормы — остатка последних 30 дней:

  • доля действий, на которые Telegram ответил защитной паузой (FloodWait) или
    ограничением (PeerFlood), по категориям действий — журнал целей операции
    `operation_log` с кодом итога (schema_v442, services/outcome_codes);
  • длительность защитных пауз — `account_flood_log` (пишет только
    flood_engine.record_flood; паузы НАШЕГО предохранителя темпа туда не
    попадают, см. flood_engine._pace_self_imposed);
  • порог естественного темпа — та же доля в зависимости от интервала с
    предыдущего действия того же аккаунта;
  • профили — возраст аккаунта (reg_check_cache.reg_date), прогрев
    (tg_accounts.warmup_level), страна номера (по коду), и санкции Telegram на
    аккаунт за окно (`account_status_events`: спам-блок, заморозка, бан);
  • часы мягкости и строгости по МСК;
  • сбои на стороне серверов Telegram (внутренние ошибки и таймауты, имена
    из services/telethon_guard) в журнале целей.

Чего НЕ считает. Нагрузку, очереди, задержки и объёмы Infragram. Объёмы нужны
только как пороги достоверности и в снимок не передаются.

Анонимность (P0). SQL возвращает только групповые счётчики: ни id, ни номера,
ни текста. Номер телефона разбирается на страну ВНУТРИ запроса (по префиксам),
в Python он не приходит. Каждая группа проходит k-анонимность: не меньше
MIN_OWNERS разных владельцев флота (и MIN_ACCOUNTS аккаунтов для профилей),
иначе группа выбрасывается — сводка по всем клиентам не должна выдавать
поведение одного клиента.

Чистая часть (`build_snapshot`) отделена от запросов и тестируется без базы.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from services import account_status
from services import outcome_codes as oc
from services import telegram_radar_snapshot as S

log = logging.getLogger(__name__)

BASELINE_DAYS = 30
WINDOW_SPAN = {"24h": timedelta(hours=24), "7d": timedelta(days=7)}

# Итоги, которые выдал Telegram: он принял действие или отказал по правилу.
# «Пропущен», «не время», «отложено», «исход неизвестен» и общая «ошибка» —
# наши решения или наши сбои, в радар они не идут.
ANSWERED_CODES: tuple[str, ...] = (
    oc.OK, oc.ALREADY_MEMBER, oc.JOIN_REQUESTED, oc.NOT_FOUND, oc.PRIVACY_RESTRICTED,
    oc.TARGET_BANNED, oc.PEER_FLOOD, oc.FLOOD_WAIT, oc.BOT_BLOCKED, oc.USER_DEACTIVATED,
    oc.BOT_NOT_STARTED, oc.CHAT_UNREACHABLE, oc.WRITE_FORBIDDEN,
)
# Telegram сам притормозил аккаунт: пауза или ограничение.
RESTRAINT_CODES: tuple[str, ...] = (oc.FLOOD_WAIT, oc.PEER_FLOOD)
# Санкции Telegram на аккаунт (account_status_events.new_status): словарь
# мёртвых статусов без двух, которые выставляет не Telegram за поведение:
# session_expired (сессию мог отозвать сам владелец) и deleted (аккаунт убрали
# из Infragram).
SANCTION_STATUSES: tuple[str, ...] = tuple(sorted(
    account_status.DEAD_STATUSES - {"session_expired", "deleted"}))
# Сбой на стороне серверов Telegram: внутренняя ошибка или его таймаут. Имена —
# из services/telethon_guard._TRANSIENT_NAMES и стандартные тексты RPC 500/503.
# Шаблон — общее подмножество регулярных выражений Python и Postgres.
SERVER_FAILURE_PATTERN = (
    "RPC_CALL_FAIL|RpcCallFail|RPC_MCGET_FAIL|RpcMcgetFail|ServerError"
    "|Internal server error|INTERNAL_SERVER_ERROR|HISTORY_GET_FAILED|HistoryGetFailed"
    "|CHAT_GET_FAILED|ChatGetFailed|TimedOutError|WORKER_BUSY|MSG_WAIT_FAILED"
    "|Telegram is having internal issues")

# Пороги достоверности.
MIN_OWNERS = 3            # k-анонимность по клиентам флота
MIN_ACCOUNTS = 10         # для профилей аккаунтов
MIN_ACCOUNTS_SANCTIONS = 30
MIN_TOTAL = 200           # действий в окне для сводки вообще
MIN_GROUP = 50            # действий в категории или профиле
MIN_HOUR = 30             # действий в часе
MIN_BUCKET = 30           # действий в интервале темпа
MIN_PAUSES = 20           # пауз для средней длительности
Z_SIGNIFICANT = 2.0
MIN_DELTA_PP = 0.5
MIN_RELATIVE = 0.15       # 15 % от нормы — меньше читатель не почувствует
PAUSE_SHIFT_PCT = 20.0
# Порог «естественного темпа»: интервал, начиная с которого сдерживание не
# выше фонового уровня Telegram (доля на самых длинных интервалах) больше чем
# в COMFORT_FACTOR раз и не больше чем на COMFORT_MARGIN_PP пунктов.
COMFORT_FACTOR = 1.3
COMFORT_MARGIN_PP = 1.0
LONG_PAUSE_S = 300
LOYALTY_SPAN_H = 3
STATEMENT_TIMEOUT_MS = 60_000


@dataclass(frozen=True)
class Thresholds:
    min_owners: int = MIN_OWNERS
    min_accounts: int = MIN_ACCOUNTS
    min_total: int = MIN_TOTAL
    min_group: int = MIN_GROUP


def window_bounds(kind: str, end: datetime) -> S.RadarWindow:
    if kind not in WINDOW_SPAN:
        raise ValueError(f"неизвестное окно: {kind}")
    end = end.astimezone(timezone.utc)
    cur_start = end - WINDOW_SPAN[kind]
    base_start = end - timedelta(days=BASELINE_DAYS)
    return S.RadarWindow(
        kind=kind, current_start=cur_start, current_end=end,
        baseline_start=base_start, baseline_end=cur_start,
        baseline_days=max(1, int(round((cur_start - base_start).total_seconds() / 86400))))


# ── SQL ───────────────────────────────────────────────────────────────────────
# $1 начало окна, $2 конец окна, $3 начало нормы. Норма — [$3, $1), окно — [$1, $2).
_BASE = f"""
SELECT q.op_type, q.owner_id, l.acc_id, l.id AS row_id, l.created_at,
       (l.created_at >= $1) AS is_cur,
       {oc.sql_outcome('l.')} AS code,
       COALESCE(l.message ~* '{SERVER_FAILURE_PATTERN}', false) AS server_fail
  FROM operation_log l
  JOIN operation_queue q ON q.id = l.op_id
 WHERE l.created_at >= $3 AND l.created_at < $2
"""

_OP_TYPES_SQL = """
SELECT DISTINCT q.op_type
  FROM operation_queue q
 WHERE q.created_at >= $1::timestamptz - interval '3 days'
"""

_FLOOD_ACTIONS_SQL = """
SELECT DISTINCT COALESCE(NULLIF(f.action_type, 'default'), NULLIF(f.operation, ''), 'default') AS action
  FROM account_flood_log f
 WHERE f.created_at >= $1::timestamptz
"""

# $4 коды ответа Telegram, $5 коды сдерживания, $6/$7 соответствие op_type → категория.
ACTIONS_SQL = f"""
WITH base AS ({_BASE}),
cat AS (SELECT m.op_type, m.category FROM unnest($6::text[], $7::text[]) AS m(op_type, category)),
ans AS (
  SELECT b.is_cur, c.category, b.owner_id, b.code, b.server_fail
    FROM base b JOIN cat c ON c.op_type = b.op_type
   WHERE b.code = ANY($4::text[]) OR (b.code = 'error' AND b.server_fail)
)
SELECT is_cur, category,
       count(*) FILTER (WHERE code = ANY($4::text[])) AS answered,
       count(*) FILTER (WHERE code = ANY($5::text[])) AS restrained,
       count(*) FILTER (WHERE code = 'error' AND server_fail) AS server_failed,
       count(DISTINCT owner_id) AS owners
  FROM ans
 GROUP BY GROUPING SETS ((is_cur, category), (is_cur))
"""

HOURS_SQL = f"""
WITH base AS ({_BASE}),
cat AS (SELECT m.op_type FROM unnest($6::text[]) AS m(op_type)),
ans AS (
  SELECT b.is_cur, b.owner_id, b.code, b.server_fail,
         extract(hour FROM b.created_at AT TIME ZONE 'Europe/Moscow')::int AS hour
    FROM base b JOIN cat c ON c.op_type = b.op_type
   WHERE b.code = ANY($4::text[]) OR (b.code = 'error' AND b.server_fail)
)
SELECT is_cur, hour,
       count(*) FILTER (WHERE code = ANY($4::text[])) AS answered,
       count(*) FILTER (WHERE code = ANY($5::text[])) AS restrained,
       count(*) FILTER (WHERE code = 'error' AND server_fail) AS server_failed,
       count(DISTINCT owner_id) AS owners
  FROM ans
 GROUP BY is_cur, hour
"""

# $6 границы интервалов (секунды), $7 потолок интервала, $8 op_type в радаре.
PACE_SQL = f"""
WITH base AS ({_BASE}),
ans AS (
  SELECT b.acc_id, b.owner_id, b.created_at, b.row_id, b.is_cur, b.code
    FROM base b
   WHERE b.acc_id IS NOT NULL AND b.code = ANY($4::text[])
     AND b.op_type = ANY($8::text[])
),
seq AS (
  SELECT is_cur, owner_id, code,
         EXTRACT(EPOCH FROM created_at - lag(created_at)
                 OVER (PARTITION BY acc_id ORDER BY created_at, row_id))::float8 AS gap
    FROM ans
)
SELECT is_cur, width_bucket(gap, $6::float8[]) AS bucket,
       count(*) AS answered,
       count(*) FILTER (WHERE code = ANY($5::text[])) AS restrained,
       count(DISTINCT owner_id) AS owners
  FROM seq
 WHERE gap IS NOT NULL AND gap >= 0 AND gap < $7
 GROUP BY is_cur, bucket
"""

# $6/$7 префиксы кодов стран → ISO2, $8 санкции, $9 op_type в радаре.
# Номер в результат не попадает: из него в запросе остаётся только страна.
SEGMENTS_SQL = f"""
WITH base AS ({_BASE}),
ans AS (
  SELECT b.acc_id, b.owner_id, b.is_cur, b.code
    FROM base b
   WHERE b.acc_id IS NOT NULL AND b.code = ANY($4::text[])
     AND b.op_type = ANY($9::text[])
),
codes AS (SELECT c.prefix, c.iso FROM unnest($6::text[], $7::text[]) AS c(prefix, iso)),
prof AS (
  SELECT a.id AS acc_id,
         CASE WHEN r.reg_date IS NULL THEN 'unknown'
              WHEN r.reg_date > $2::timestamptz - interval '30 days' THEN 'fresh'
              WHEN r.reg_date > $2::timestamptz - interval '180 days' THEN 'young'
              WHEN r.reg_date > $2::timestamptz - interval '365 days' THEN 'mature'
              ELSE 'aged' END AS age,
         CASE WHEN COALESCE(a.warmup_level, '') = '' THEN 'none'
              WHEN a.warmup_level = 'light' THEN 'light'
              ELSE 'deep' END AS warm,
         COALESCE((SELECT codes.iso FROM codes
                    WHERE regexp_replace(COALESCE(a.phone, ''), '[^0-9]', '', 'g')
                          LIKE codes.prefix || '%'
                    ORDER BY length(codes.prefix) DESC LIMIT 1), 'other') AS region
    FROM tg_accounts a
    LEFT JOIN reg_check_cache r ON r.entity_id = a.tg_user_id AND r.entity_type = 'user'
   WHERE a.id IN (SELECT DISTINCT acc_id FROM ans)
),
sanc AS (
  SELECT DISTINCT e.acc_id, (e.created_at >= $1) AS is_cur
    FROM account_status_events e
   WHERE e.created_at >= $3 AND e.created_at < $2
     AND e.new_status = ANY($8::text[])
     AND e.old_status IS DISTINCT FROM e.new_status
)
SELECT x.is_cur,
       CASE WHEN GROUPING(p.age) = 0 THEN 'account_age'
            WHEN GROUPING(p.warm) = 0 THEN 'warmup'
            ELSE 'phone_region' END AS dimension,
       COALESCE(p.age, p.warm, p.region) AS key,
       count(*) AS answered,
       count(*) FILTER (WHERE x.code = ANY($5::text[])) AS restrained,
       count(DISTINCT x.acc_id) AS accounts,
       count(DISTINCT x.owner_id) AS owners,
       count(DISTINCT x.acc_id) FILTER (WHERE s.acc_id IS NOT NULL) AS sanctioned
  FROM ans x
  JOIN prof p ON p.acc_id = x.acc_id
  LEFT JOIN sanc s ON s.acc_id = x.acc_id AND s.is_cur = x.is_cur
 GROUP BY GROUPING SETS ((x.is_cur, p.age), (x.is_cur, p.warm), (x.is_cur, p.region))
"""

# $4/$5 соответствие метки паузы → категория.
PAUSES_SQL = """
WITH cat AS (SELECT m.action, m.category FROM unnest($4::text[], $5::text[]) AS m(action, category)),
p AS (
  SELECT (f.created_at >= $1) AS is_cur, c.category, f.flood_seconds, acc.owner_id
    FROM account_flood_log f
    JOIN tg_accounts acc ON acc.id = f.account_id
    JOIN cat c ON c.action = COALESCE(NULLIF(f.action_type, 'default'), NULLIF(f.operation, ''), 'default')
   WHERE f.created_at >= $3 AND f.created_at < $2 AND f.flood_seconds > 0
)
SELECT is_cur, category,
       count(*) AS n,
       avg(flood_seconds)::float8 AS avg_s,
       count(*) FILTER (WHERE flood_seconds > $6) AS long_n,
       count(DISTINCT owner_id) AS owners
  FROM p
 GROUP BY GROUPING SETS ((is_cur, category), (is_cur))
"""


def _calling_codes() -> list[tuple[str, str]]:
    try:
        from services.account_manager import _CALLING_CODES
        return list(_CALLING_CODES)
    except Exception:
        log.debug("telegram_radar: коды стран не загрузились", exc_info=True)
        return []


def _category_map(names: Iterable[str]) -> tuple[list[str], list[str]]:
    keys, cats = [], []
    for name in sorted({str(n) for n in names if n}):
        cat = S.action_category(name)
        if cat:
            keys.append(name)
            cats.append(cat)
    return keys, cats


# ── Инструменты Детектива ─────────────────────────────────────────────────────
# Безопасный SQL-инструмент: текст запроса фиксирован (значения — только
# параметрами), запрос идёт в читающей транзакции с потолком времени, а
# результат проходит белый список колонок — групповые счётчики и ключи групп.
# Инструмент, вернувший что-то кроме них (например, id), отвергается целиком.
SAFE_COLUMNS = frozenset({
    "is_cur", "category", "answered", "restrained", "server_failed", "owners",
    "hour", "bucket", "dimension", "key", "accounts", "sanctioned", "n", "avg_s", "long_n",
})


class UnsafeToolOutput(ValueError):
    """Инструмент вернул колонку вне белого списка."""


@dataclass(frozen=True)
class ToolContext:
    win: S.RadarWindow
    op_keys: list[str]
    op_cats: list[str]
    flood_keys: list[str]
    flood_cats: list[str]
    prefixes: list[tuple[str, str]]


@dataclass(frozen=True)
class SqlTool:
    name: str
    purpose: str
    sql: str
    args: object        # Callable[[ToolContext], tuple]


def _w(ctx: ToolContext) -> tuple:
    return (ctx.win.current_start, ctx.win.current_end, ctx.win.baseline_start,
            list(ANSWERED_CODES), list(RESTRAINT_CODES))


TOOLS: tuple[SqlTool, ...] = (
    SqlTool("action_restraint",
            "доля пауз и ограничений Telegram по категориям действий и сбои его серверов",
            ACTIONS_SQL, lambda c: _w(c) + (c.op_keys, c.op_cats)),
    SqlTool("daily_rhythm", "реакции Telegram по часам суток (МСК)",
            HOURS_SQL, lambda c: _w(c) + (c.op_keys,)),
    SqlTool("pace_thresholds", "реакции Telegram в зависимости от интервала между действиями",
            PACE_SQL, lambda c: _w(c) + ([float(b) for b in S.PACE_BOUNDS_S],
                                         float(S.PACE_BOUNDS_S[-1]), c.op_keys)),
    SqlTool("account_profiles", "реакции и санкции Telegram по возрасту, прогреву и стране номера",
            SEGMENTS_SQL, lambda c: _w(c) + ([p for p, _ in c.prefixes],
                                             [i for _, i in c.prefixes],
                                             list(SANCTION_STATUSES), c.op_keys)),
    SqlTool("pause_lengths", "длительность защитных пауз Telegram по категориям",
            PAUSES_SQL, lambda c: (c.win.current_start, c.win.current_end,
                                   c.win.baseline_start, c.flood_keys, c.flood_cats,
                                   LONG_PAUSE_S)),
)
TOOL_FIELDS = {"action_restraint": "actions", "daily_rhythm": "hours",
               "pace_thresholds": "pace", "account_profiles": "segments",
               "pause_lengths": "pauses"}


def safe_rows(tool: str, rows) -> list[dict]:
    out = [dict(r) for r in rows]
    for r in out:
        extra = set(r) - SAFE_COLUMNS
        if extra:
            raise UnsafeToolOutput(f"{tool}: колонки вне белого списка: {sorted(extra)}")
    return out


async def run_tools(pool, win: S.RadarWindow) -> tuple[dict[str, list[dict]], dict[str, int]]:
    """Прогнать все инструменты. (строки по полю build_snapshot, мс по инструменту)."""
    import time
    prefixes = sorted(_calling_codes(), key=lambda c: -len(c[0]))
    rows: dict[str, list[dict]] = {}
    timings: dict[str, int] = {}
    async with pool.acquire() as conn:
        async with conn.transaction(readonly=True):
            await conn.execute(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}")
            op_types = [r["op_type"] for r in await conn.fetch(_OP_TYPES_SQL, win.baseline_start)]
            op_keys, op_cats = _category_map(op_types)
            flood = [r["action"] for r in await conn.fetch(_FLOOD_ACTIONS_SQL, win.baseline_start)]
            fl_keys, fl_cats = _category_map(flood)
            ctx = ToolContext(win, op_keys, op_cats, fl_keys, fl_cats, prefixes)
            for tool in TOOLS:
                t0 = time.monotonic()
                raw = await conn.fetch(tool.sql, *tool.args(ctx))
                rows[TOOL_FIELDS[tool.name]] = safe_rows(tool.name, raw)
                timings[tool.name] = int((time.monotonic() - t0) * 1000)
    return rows, timings


async def collect(pool, kind: str, end: datetime, *,
                  thresholds: Thresholds = Thresholds()) -> S.TelegramBehaviorShiftSnapshot:
    """Снимок по базе (все инструменты Детектива разом)."""
    win = window_bounds(kind, end)
    rows, _timings = await run_tools(pool, win)
    return build_snapshot(win, thresholds=thresholds, **rows)


# ── Чистая часть ──────────────────────────────────────────────────────────────
def _pct(part: float, whole: float) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def _z(r1: int, n1: int, r2: int, n2: int) -> float:
    if not n1 or not n2:
        return 0.0
    p = (r1 + r2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    return ((r1 / n1) - (r2 / n2)) / se if se else 0.0


def share_shift(cur: Optional[dict], base: Optional[dict], *,
                num: str = "restrained", den: str = "answered",
                min_n: int = MIN_GROUP) -> Optional[S.ShareShift]:
    if not cur or int(cur.get(den) or 0) < min_n:
        return None
    r1, n1 = int(cur.get(num) or 0), int(cur[den])
    p1 = _pct(r1, n1)
    if not base or int(base.get(den) or 0) < min_n:
        return S.ShareShift(current_pct=p1)
    r2, n2 = int(base.get(num) or 0), int(base[den])
    p2 = _pct(r2, n2)
    delta = round(p1 - p2, 1)
    z = _z(r1, n1, r2, n2)
    rel = abs(delta) / p2 if p2 else (1.0 if delta else 0.0)
    direction = "stable"
    if abs(z) >= Z_SIGNIFICANT and abs(delta) >= MIN_DELTA_PP and rel >= MIN_RELATIVE:
        direction = "stricter" if delta > 0 else "softer"
    return S.ShareShift(current_pct=p1, baseline_pct=p2, delta_pp=delta, direction=direction)


def pause_shift(cur: Optional[dict], base: Optional[dict]) -> Optional[S.PauseShift]:
    if not cur or int(cur.get("n") or 0) < MIN_PAUSES:
        return None
    n1 = int(cur["n"])
    avg1 = int(round(float(cur.get("avg_s") or 0)))
    long_pct = _pct(int(cur.get("long_n") or 0), n1)
    if not base or int(base.get("n") or 0) < MIN_PAUSES or not float(base.get("avg_s") or 0):
        return S.PauseShift(current_avg_s=avg1, long_share_pct=long_pct)
    avg2 = int(round(float(base["avg_s"])))
    change = round(100.0 * (avg1 - avg2) / avg2, 1) if avg2 else None
    direction = "stable"
    if change is not None and change >= PAUSE_SHIFT_PCT:
        direction = "stricter"
    elif change is not None and change <= -PAUSE_SHIFT_PCT:
        direction = "softer"
    return S.PauseShift(current_avg_s=avg1, baseline_avg_s=avg2, change_pct=change,
                        long_share_pct=long_pct, direction=direction)


def _k_ok(row: Optional[dict], th: Thresholds, *, accounts: bool = False) -> bool:
    if not row or int(row.get("owners") or 0) < th.min_owners:
        return False
    return not accounts or int(row.get("accounts") or 0) >= th.min_accounts


def _split(rows: list[dict], key: str) -> tuple[dict, dict]:
    cur, base = {}, {}
    for r in rows:
        (cur if r.get("is_cur") else base)[r.get(key)] = r
    return cur, base


def comfort_gap(buckets: dict[int, dict], th: Thresholds) -> Optional[tuple[int, float, Optional[float]]]:
    """(порог, доля прошедших без пауз от порога, доля сдерживания ниже порога).

    Фон — сдерживание на двух самых длинных интервалах с выборкой: так Telegram
    реагирует на спокойный темп. Порог — нижняя граница самого короткого
    интервала, начиная с которого каждый интервал держится у фона (не выше
    фона × COMFORT_FACTOR и не выше фона + COMFORT_MARGIN_PP)."""
    bounds = S.PACE_BOUNDS_S
    usable = {i: b for i, b in buckets.items()
              if 1 <= i < len(bounds) and int(b.get("answered") or 0) >= MIN_BUCKET
              and _k_ok(b, th)}
    if len(usable) < 3:
        return None
    order = sorted(usable)
    calm = [usable[j] for j in order[-2:]]
    floor = _pct(sum(int(t["restrained"]) for t in calm), sum(int(t["answered"]) for t in calm))
    limit = min(floor * COMFORT_FACTOR, floor + COMFORT_MARGIN_PP) if floor else COMFORT_MARGIN_PP
    limit = max(limit, floor)
    chosen = None
    for idx in order:
        tail = [usable[j] for j in order if j >= idx]
        if all(_pct(int(t["restrained"]), int(t["answered"])) <= limit for t in tail):
            chosen = idx
            break
    if chosen is None or chosen == order[0]:
        # Telegram не различает темп (или ниже порога нет данных): порога нет.
        return None
    tail = [usable[j] for j in order if j >= chosen]
    head = [usable[j] for j in order if j < chosen]
    t_r, t_n = sum(int(t["restrained"]) for t in tail), sum(int(t["answered"]) for t in tail)
    h_r, h_n = sum(int(t["restrained"]) for t in head), sum(int(t["answered"]) for t in head)
    rushed = _pct(h_r, h_n) if h_n >= MIN_BUCKET else None
    return bounds[chosen - 1], round(100.0 - _pct(t_r, t_n), 1), rushed


def loyalty_window(hours: dict[int, dict]) -> Optional[tuple[S.HourWindow, S.HourWindow]]:
    ok = {h: r for h, r in hours.items()
          if h is not None and int(r.get("answered") or 0) >= MIN_HOUR}
    if len(ok) < 18:
        return None
    spans = []
    for start in range(24):
        hs = [(start + i) % 24 for i in range(LOYALTY_SPAN_H)]
        if not all(h in ok for h in hs):
            continue
        r = sum(int(ok[h]["restrained"]) for h in hs)
        n = sum(int(ok[h]["answered"]) for h in hs)
        spans.append((_pct(r, n), start))
    if len(spans) < 2:
        return None
    soft = min(spans)
    strict = max(spans)
    if soft[0] >= strict[0]:
        return None

    def mk(s):
        return S.HourWindow(start_hour=s[1], end_hour=(s[1] + LOYALTY_SPAN_H) % 24,
                            restraint_pct=s[0])
    return mk(soft), mk(strict)


def _ratio_pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b <= 0:
        return None
    return round(100.0 * (a - b) / b, 1)


def build_snapshot(win: S.RadarWindow, *, actions: list[dict], hours: list[dict],
                   pace: list[dict], segments: list[dict], pauses: list[dict],
                   thresholds: Thresholds = Thresholds()) -> S.TelegramBehaviorShiftSnapshot:
    th = thresholds
    missing: list[str] = []

    # Итог и категории.
    totals = [r for r in actions if r.get("category") is None]
    tot_cur, tot_base = _split(totals, "is_cur")
    tot_cur, tot_base = tot_cur.get(True), tot_base.get(False)
    if not _k_ok(tot_cur, th):
        tot_cur = None
    if not _k_ok(tot_base, th):
        tot_base = None
    overall = share_shift(tot_cur, tot_base, min_n=th.min_total)
    enough = overall is not None
    if overall is None:
        overall = S.ShareShift(current_pct=0.0)
    if tot_base is None or overall.baseline_pct is None:
        missing.append("baseline")

    by_cat = [r for r in actions if r.get("category") is not None]
    cat_cur, cat_base = _split(by_cat, "category")
    p_rows = [r for r in pauses if r.get("category") is not None]
    p_cur, p_base = _split(p_rows, "category")
    p_tot_cur, p_tot_base = _split([r for r in pauses if r.get("category") is None], "is_cur")
    action_shifts: list[S.ActionShift] = []
    for cat in S.CATEGORY_LABELS:
        c, b = cat_cur.get(cat), cat_base.get(cat)
        if not _k_ok(c, th):
            continue
        rs = share_shift(c, b if _k_ok(b, th) else None, min_n=th.min_group)
        if rs is None:
            continue
        pc, pb = p_cur.get(cat), p_base.get(cat)
        ps = pause_shift(pc if _k_ok(pc, th) else None, pb if _k_ok(pb, th) else None)
        action_shifts.append(S.ActionShift(category=cat, label=S.CATEGORY_LABELS[cat],
                                           restraint=rs, pause=ps))
    if not action_shifts:
        missing.append("actions")
    pc, pb = p_tot_cur.get(True), p_tot_base.get(False)
    overall_pause = pause_shift(pc if _k_ok(pc, th) else None, pb if _k_ok(pb, th) else None)

    # Темп.
    pace_cur, pace_base = _split(pace, "bucket")
    pace_cur = {k: v for k, v in pace_cur.items() if k is not None}
    pace_base = {k: v for k, v in pace_base.items() if k is not None}
    gc, gb = comfort_gap(pace_cur, th), comfort_gap(pace_base, th)
    pace_model = None
    if gc:
        direction = "stable"
        if gb and gc[0] > gb[0]:
            direction = "stricter"
        elif gb and gc[0] < gb[0]:
            direction = "softer"
        pace_model = S.PaceComfort(current_gap_s=gc[0], baseline_gap_s=gb[0] if gb else None,
                                   current_pass_pct=gc[1], rushed_restraint_pct=gc[2],
                                   rushed_below_s=gc[0] if gc[2] is not None else None,
                                   direction=direction)
    else:
        missing.append("pace")

    # Профили.
    seg_models: list[S.SegmentShift] = []
    seg_index: dict[tuple[str, str], S.SegmentShift] = {}
    grouped: dict[tuple[str, str], dict[bool, dict]] = {}
    for r in segments:
        dim, key = r.get("dimension"), r.get("key")
        if dim not in S.SEGMENT_LABELS or key not in S.SEGMENT_LABELS[dim]:
            continue        # «неизвестно» и страны без подписи в сводку не идут
        grouped.setdefault((dim, key), {})[bool(r.get("is_cur"))] = r
    for (dim, key), sides in grouped.items():
        c, b = sides.get(True), sides.get(False)
        if not _k_ok(c, th, accounts=True):
            continue
        b = b if _k_ok(b, th, accounts=True) else None
        rs = share_shift(c, b, min_n=th.min_group)
        if rs is None:
            continue

        def per_1000(row):
            if not row or int(row.get("accounts") or 0) < MIN_ACCOUNTS_SANCTIONS:
                return None
            return round(1000.0 * int(row.get("sanctioned") or 0) / int(row["accounts"]), 1)
        seg = S.SegmentShift(dimension=dim, key=key, label=S.SEGMENT_LABELS[dim][key],
                             restraint=rs, sanctions_per_1000=per_1000(c),
                             sanctions_per_1000_baseline=per_1000(b))
        seg_models.append(seg)
        seg_index[(dim, key)] = seg
    seg_models.sort(key=lambda s: (list(S.SEGMENT_LABELS).index(s.dimension), s.key))
    if not seg_models:
        missing.append("profiles")
    contrast = None
    fresh, aged = seg_index.get(("account_age", "fresh")), seg_index.get(("account_age", "aged"))
    if fresh and aged:
        f_vs_a = _ratio_pct(fresh.restraint.current_pct, aged.restraint.current_pct)
        if f_vs_a is not None:
            none_w, deep_w = seg_index.get(("warmup", "none")), seg_index.get(("warmup", "deep"))
            contrast = S.ProfileContrast(
                fresh_vs_aged_pct=f_vs_a,
                baseline_fresh_vs_aged_pct=_ratio_pct(fresh.restraint.baseline_pct,
                                                      aged.restraint.baseline_pct),
                no_warmup_vs_deep_pct=(_ratio_pct(none_w.restraint.current_pct,
                                                  deep_w.restraint.current_pct)
                                       if none_w and deep_w else None))

    # Часы.
    h_cur, h_base = {}, {}
    for r in hours:
        if not _k_ok(r, th):
            continue
        (h_cur if r.get("is_cur") else h_base)[r.get("hour")] = r
    lw, lb = loyalty_window(h_cur), loyalty_window(h_base)
    loyalty = (S.LoyaltyWindows(softest=lw[0], strictest=lw[1],
                                baseline_softest=lb[0] if lb else None) if lw else None)
    if loyalty is None:
        missing.append("hours")

    # Сбои Telegram.
    anomalies = None
    if tot_cur:
        def fail_row(row):
            if not row:
                return None
            return {"restrained": int(row.get("server_failed") or 0),
                    "answered": int(row.get("answered") or 0) + int(row.get("server_failed") or 0)}
        fc, fb = fail_row(tot_cur), fail_row(tot_base)
        fs = share_shift(fc, fb, min_n=th.min_total)
        if fs is not None:
            base_share = (fb["restrained"] / fb["answered"]) if fb and fb["answered"] else 0.0
            spike = bool(fs.baseline_pct is not None and fs.current_pct >= 1.0
                         and fs.current_pct >= 2 * (fs.baseline_pct or 0)
                         and _z(fc["restrained"], fc["answered"], fb["restrained"], fb["answered"]) >= 3)
            spike_hours = sorted(
                int(h) for h, r in h_cur.items()
                if h is not None and int(r.get("server_failed") or 0) >= 5
                and (int(r["answered"]) + int(r["server_failed"])) > 0
                and (lambda share: share >= 0.01 and share >= 3 * base_share)(
                    int(r["server_failed"]) / (int(r["answered"]) + int(r["server_failed"]))))
            anomalies = S.TelegramAnomalies(server_failure_pct=fs.current_pct,
                                            baseline_server_failure_pct=fs.baseline_pct,
                                            spike=spike, spike_hours=spike_hours)
    if anomalies is None:
        missing.append("anomalies")

    return S.TelegramBehaviorShiftSnapshot(
        window=win, overall=overall, overall_pause=overall_pause, actions=action_shifts,
        pace=pace_model, segments=seg_models, profile_contrast=contrast, loyalty=loyalty,
        anomalies=anomalies, coverage=S.Coverage(enough_data=enough, missing=missing))


"""Ферма отлёжки: каналы, группы и боты, которые система создаёт, ведёт и выдаёт.

ЗАЧЕМ. Свежий ресурс в Telegram стоит мало: пустой канал без истории и
активности получатель видит сразу, а антиспам — тем более. Ферма создаёт
ресурсы пачками с флота, ведёт их ежедневными публикациями и живой
активностью, а по заказу «N штук возрастом от X дней — на эти аккаунты» сама
делит готовые ресурсы между получателями и передаёт владельца, вводя пароль
2FA, разнося передачи во времени и обходя потолки Telegram.

Модуль — доменная часть: статусы, готовность, пресеты, деление заказа,
учёт и выборки. Обращения к Telegram — в `resource_farm_tg`, исполнители
очереди — в `resource_farm_ops`, фоновый цикл — в `resource_farm_runner`.

КРИТЕРИЙ ГОТОВНОСТИ (решение владельца): ресурс готов к передаче, когда ему
не меньше 21 дня и публикации идут ежедневно. Достижение 21 дня НЕ
останавливает публикации — меняется только статус. «Ежедневно» считается
по последнему 21-дневному окну: посты были минимум в 19 днях из 21 (сбой
Telegram в один-два дня не обнуляет три недели работы) и последний пост не
старше 36 часов.
"""
from __future__ import annotations

import io
import logging
import math
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from services.security import safe_csv_writer

log = logging.getLogger(__name__)

KINDS = ("channel", "group", "bot")
KIND_LABELS = {"channel": "Канал", "group": "Группа", "bot": "Бот"}
KIND_LABELS_PLURAL = {"channel": "каналы", "group": "группы", "bot": "боты"}

STATUSES = ("creating", "warming", "ready", "reserved", "transferring",
            "transferred", "confirmed", "failed")
STATUS_LABELS = {
    "creating": "Создаётся",
    "warming": "Отлёживается",
    "ready": "Срок выдержан",
    "reserved": "В заказе",
    "transferring": "Передаётся",
    "transferred": "Передан",
    "confirmed": "Получение подтверждено",
    "failed": "Ошибка",
}
# Статусы, в которых ресурс ещё наш и ведётся: публикации и активность идут.
TENDED_STATUSES = ("warming", "ready", "reserved")

ITEM_STATUS_LABELS = {
    "planned": "В очереди",
    "awaiting_join": "Ждёт вступления получателя",
    "transferring": "Передаётся",
    "transferred": "Передан, ждёт подтверждения",
    "confirmed": "Получение подтверждено",
    "failed": "Ошибка",
    "released": "Снят с заказа",
}
ORDER_STATUS_LABELS = {
    "running": "Выполняется",
    "paused": "На паузе",
    "stopped": "Остановлен",
    "done": "Выполнен",
    "cancelled": "Отменён",
}

READY_MIN_DAYS = 21
READY_WINDOW_DAYS = 21
READY_MIN_POST_DAYS = 19
READY_MAX_SILENCE_H = 36

# ── Пресеты отлёжки ──────────────────────────────────────────────────────────
# posts — диапазон постов в сутки; window — окно публикаций по UTC (9–23 по
# Киеву/Москве); join/react — сколько действий живости флота в сутки на ресурс.
PRESETS: dict[str, dict[str, Any]] = {
    "slow": {"label": "Медленный", "posts": (1, 1), "window": (6, 20)},
    "medium": {"label": "Средний", "posts": (1, 2), "window": (6, 20)},
    "fast": {"label": "Быстрый", "posts": (2, 3), "window": (5, 21)},
}
# Первые дни ресурс публикует не чаще раза в сутки: свежий канал с залпом
# постов — сигнатура фабрики.
RAMP_DAYS = 3

ACTIVITY_LEVELS: dict[str, dict[str, Any]] = {
    "off": {"label": "Выключена", "members": (0, 0), "joins_day": 0, "views": 0.0,
            "react": 0.0, "chat_msgs": (0, 0)},
    "low": {"label": "Низкая", "members": (3, 8), "joins_day": 1, "views": 0.5,
            "react": 0.15, "chat_msgs": (1, 2)},
    "normal": {"label": "Обычная", "members": (6, 15), "joins_day": 2, "views": 0.7,
               "react": 0.25, "chat_msgs": (2, 4)},
    "high": {"label": "Высокая", "members": (12, 30), "joins_day": 3, "views": 0.9,
             "react": 0.35, "chat_msgs": (3, 6)},
}

# ── Темп передач ─────────────────────────────────────────────────────────────
# Три оси: отправитель, получатель и весь флот владельца. Плюс суточные
# потолки. Паузы — с разбросом, без ровной сетки.
PACES: dict[str, dict[str, Any]] = {
    "careful": {"label": "Бережный", "sender_gap_s": (900, 1800), "recipient_gap_s": (1200, 2400),
                "fleet_gap_s": (120, 300), "sender_day": 8, "recipient_day": 10},
    "normal": {"label": "Обычный", "sender_gap_s": (420, 900), "recipient_gap_s": (600, 1200),
               "fleet_gap_s": (45, 120), "sender_day": 15, "recipient_day": 20},
    "fast": {"label": "Быстрый", "sender_gap_s": (180, 420), "recipient_gap_s": (240, 600),
             "fleet_gap_s": (15, 45), "sender_day": 25, "recipient_day": 40},
}
# Первые передачи заказа — пробные: если все они упали не по времени, заказ
# встаёт на паузу с причиной, а не сжигает остальные.
CANARY_SIZE = 3

# Telegram: участник может состоять не более чем в 500 каналах и группах
# (Premium — 1000). Запас на чужие подписки получателя.
DEFAULT_RECIPIENT_CAP = 450
# BotFather: 20 ботов на Premium-аккаунт, 10 — без Premium (указание
# владельца 07.12.2026). Отказ BotFather раньше этого предела тоже помечает
# аккаунт исчерпанным.
BOTFATHER_MAX_BOTS = 20
BOTFATHER_MAX_BOTS_FREE = 10


def bot_limit(is_premium: bool | None) -> int:
    return BOTFATHER_MAX_BOTS if is_premium else BOTFATHER_MAX_BOTS_FREE

DEFAULT_DAILY_CAP = 25


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def age_days(created_at: Optional[datetime], now: Optional[datetime] = None) -> int:
    created_at = _aware(created_at)
    if created_at is None:
        return 0
    now = now or now_utc()
    return max(0, (now - created_at).days)


# ── Готовность ───────────────────────────────────────────────────────────────

def readiness(age: int, post_days_window: int, hours_since_post: Optional[float],
              kind: str = "channel") -> tuple[int, bool]:
    """Оценка готовности 0–100 и признак «готов к передаче».

    Половина оценки — возраст (линейно до 21 дня), половина — регулярность
    публикаций в окне последних дней. Готовность — строгое правило владельца,
    а не порог оценки: 21 день И ежедневные публикации.
    """
    age = max(0, int(age))
    window = min(READY_WINDOW_DAYS, max(1, age))
    regular = min(1.0, post_days_window / window) if window else 0.0
    fresh = hours_since_post is not None and hours_since_post <= READY_MAX_SILENCE_H
    age_part = min(1.0, age / READY_MIN_DAYS)
    score = int(round(50 * age_part + 50 * regular * (1.0 if fresh else 0.6)))
    need_days = READY_MIN_POST_DAYS if age >= READY_WINDOW_DAYS else math.ceil(window * 0.9)
    ready = age >= READY_MIN_DAYS and post_days_window >= need_days and fresh
    return max(0, min(100, score)), ready


# ── Расписание постов ────────────────────────────────────────────────────────

def posts_per_day(preset: str, age: int, rng: random.Random | None = None) -> int:
    rng = rng or random
    lo, hi = PRESETS.get(preset, PRESETS["medium"])["posts"]
    if age < RAMP_DAYS:
        return 1
    return rng.randint(lo, hi)


def next_post_at(preset: str, after: datetime, age: int,
                 rng: random.Random | None = None) -> datetime:
    """Следующий слот публикации: интервал сутки/N с разбросом, внутри окна."""
    rng = rng or random
    after = _aware(after) or now_utc()
    per_day = max(1, posts_per_day(preset, age, rng))
    gap_h = 24.0 / per_day
    t = after + timedelta(hours=gap_h * rng.uniform(0.7, 1.3))
    return fit_window(preset, t, rng)


def fit_window(preset: str, t: datetime, rng: random.Random | None = None) -> datetime:
    """Сдвинуть время в дневное окно пресета (ночью ресурсы не публикуют)."""
    rng = rng or random
    w0, w1 = PRESETS.get(preset, PRESETS["medium"])["window"]
    if w0 <= t.hour < w1:
        return t
    base = t.replace(hour=w0, minute=0, second=0, microsecond=0)
    if t.hour >= w1:
        base += timedelta(days=1)
    return base + timedelta(minutes=rng.randint(0, 150))


def first_post_at(preset: str, created: datetime, rng: random.Random | None = None) -> datetime:
    """Первый пост — через 1–6 часов после создания, не в ту же минуту."""
    rng = rng or random
    return fit_window(preset, _aware(created) + timedelta(minutes=rng.randint(60, 360)), rng)


# ── Отложенные публикации ────────────────────────────────────────────────────
# Профиль с schedule_days > 0 не входит в сессию на каждый пост: отлёжка один
# раз ставит посты в отложенные Telegram на schedule_days вперёд, и Telegram
# выпускает их сам (services/tg_scheduled). Запас пополняется, когда до
# последнего поставленного поста остаётся меньше SCHEDULE_REFILL_H часов.
SCHEDULE_MAX_DAYS = 60
SCHEDULE_REFILL_H = 24


def clamp_schedule_days(value: Any) -> int:
    try:
        return max(0, min(SCHEDULE_MAX_DAYS, int(value or 0)))
    except (TypeError, ValueError):
        return 0


def plan_schedule(preset: str, created_at: datetime, start: datetime, until: datetime, *,
                  limit: int, rng: random.Random | None = None) -> list[datetime]:
    """Слоты отложенных постов от `start` до `until` — тем же темпом, что живые.

    Цепочка та же, что у `next_post_at`: интервал сутки/N с разбросом, окно
    пресета, первые RAMP_DAYS суток — не чаще раза в день (возраст считается на
    момент каждого слота). Не больше `limit` слотов: потолок Telegram — 100
    отложенных в чате.
    """
    rng = rng or random
    start = _aware(start) or now_utc()
    until = _aware(until) or start
    out: list[datetime] = []
    t = fit_window(preset, start, rng)
    while t <= until and len(out) < max(0, int(limit)):
        out.append(t)
        t = next_post_at(preset, t, age_days(created_at, t), rng)
    return out


def schedule_refill_at(last_slot: datetime) -> datetime:
    """Когда отлёжке вернуться и пополнить запас отложенных постов."""
    return _aware(last_slot) - timedelta(hours=SCHEDULE_REFILL_H)


# ── Получатели и деление заказа ──────────────────────────────────────────────

_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")


def parse_recipients(text: str | Iterable[str]) -> tuple[list[str], list[str]]:
    """Ссылки/@ники/ники → (корректные ники без @, без повторов; отбракованные)."""
    if isinstance(text, str):
        parts = re.split(r"[\s,;]+", text)
    else:
        parts = [str(p) for p in text]
    good: list[str] = []
    bad: list[str] = []
    seen: set[str] = set()
    for raw in parts:
        p = (raw or "").strip()
        if not p:
            continue
        p = re.sub(r"^(https?://)?(www\.)?(t\.me|telegram\.me)/", "", p, flags=re.I)
        p = p.lstrip("@").split("?")[0].strip("/")
        if not _USERNAME_RE.match(p):
            bad.append(raw.strip())
            continue
        key = p.lower()
        if key in seen:
            continue
        seen.add(key)
        good.append(p)
    return good, bad


def split_evenly(quantity: int, n_recipients: int, cap: int = DEFAULT_RECIPIENT_CAP) -> list[int]:
    """Поровну: 500 на 100 → по 5; 7 на 3 → 3, 2, 2. Каждый не больше cap."""
    if n_recipients <= 0 or quantity <= 0:
        return []
    base, extra = divmod(quantity, n_recipients)
    quotas = [base + (1 if i < extra else 0) for i in range(n_recipients)]
    return [min(q, cap) for q in quotas]


def rebalance(quotas: dict[int, int], received: dict[int, int], full: set[int],
              cap: int = DEFAULT_RECIPIENT_CAP) -> dict[int, int]:
    """Остаток заполненных получателей раздать остальным — по одному самым пустым.

    quotas — сколько каждому положено, received — сколько уже назначено/отдано.
    Заполненному оставляем ровно полученное.
    """
    out = dict(quotas)
    spare = 0
    for rid in full:
        if rid in out:
            spare += max(0, out[rid] - received.get(rid, 0))
            out[rid] = received.get(rid, 0)
    open_ids = [r for r in out if r not in full]
    while spare > 0 and open_ids:
        open_ids.sort(key=lambda r: (out[r], r))
        rid = open_ids[0]
        if out[rid] >= cap:
            open_ids.pop(0)
            continue
        out[rid] += 1
        spare -= 1
    return out


def pick_gap(pace: str, axis: str, rng: random.Random | None = None) -> float:
    rng = rng or random
    lo, hi = PACES.get(pace, PACES["careful"])[f"{axis}_gap_s"]
    return rng.uniform(lo, hi)


def next_cap(learned: Optional[int], daily_cap: int, *, flood: bool) -> int:
    """Выученный суточный потолок аккаунта: −40% на флуде, +1 за успешный день."""
    cur = learned if learned else daily_cap
    if flood:
        return max(1, int(cur * 0.6))
    return min(daily_cap, cur + 1)


# ── Выборки и учёт ───────────────────────────────────────────────────────────

SORTS = {
    "created_desc": "r.created_at DESC",
    "created_asc": "r.created_at ASC",
    "age_desc": "r.created_at ASC",
    "age_asc": "r.created_at DESC",
    "readiness_desc": "r.readiness DESC, r.created_at ASC",
    "status": "r.status, r.created_at ASC",
    "last_post_desc": "r.last_post_at DESC NULLS LAST",
}


async def list_resources(pool, owner_id: int, *, kind: str = "", status: str = "",
                         min_age: int = 0, max_age: int = 0, acc_id: int = 0,
                         q: str = "", sort: str = "created_desc",
                         limit: int = 100, offset: int = 0) -> dict:
    conds = ["r.owner_id=$1", "r.status <> 'creating'"]
    args: list[Any] = [owner_id]
    if kind in KINDS:
        args.append(kind)
        conds.append(f"r.kind=${len(args)}")
    if status in STATUSES:
        args.append(status)
        conds.append(f"r.status=${len(args)}")
    if min_age > 0:
        args.append(now_utc() - timedelta(days=int(min_age)))
        conds.append(f"r.created_at <= ${len(args)}")
    if max_age > 0:
        args.append(now_utc() - timedelta(days=int(max_age)))
        conds.append(f"r.created_at >= ${len(args)}")
    if acc_id:
        args.append(int(acc_id))
        conds.append(f"r.creator_acc_id=${len(args)}")
    if q:
        args.append(f"%{q.strip()[:64]}%")
        conds.append(f"(r.title ILIKE ${len(args)} OR COALESCE(r.username,'') ILIKE ${len(args)} "
                     f"OR COALESCE(r.bot_username,'') ILIKE ${len(args)} "
                     f"OR COALESCE(r.recipient,'') ILIKE ${len(args)})")
    where = " AND ".join(conds)
    order = SORTS.get(sort, SORTS["created_desc"])
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    total = await pool.fetchval(f"SELECT count(*) FROM farm_resources r WHERE {where}", *args)
    rows = await pool.fetch(
        f"""SELECT r.id, r.kind, r.status, r.title, r.username, r.bot_username, r.tg_id,
                   r.creator_acc_id, r.backup_acc_id, r.created_at, r.ready_at,
                   r.last_post_at, r.next_post_at, r.posts_total, r.readiness,
                   r.recipient, r.order_id, r.transferred_at, r.confirmed_at,
                   r.last_error, r.invite_link,
                   cardinality(r.member_acc_ids) AS members, r.target_members,
                   a.phone AS creator_phone, a.username AS creator_username
              FROM farm_resources r
              LEFT JOIN tg_accounts a ON a.id = r.creator_acc_id AND a.owner_id = r.owner_id
             WHERE {where}
             ORDER BY {order}, r.id
             LIMIT {limit} OFFSET {offset}""", *args)
    now = now_utc()
    items = []
    for r in rows:
        d = dict(r)
        d["resource_id_text"] = str(d["id"])
        d["age_days"] = age_days(d["created_at"], now)
        d["kind_label"] = KIND_LABELS.get(d["kind"], d["kind"])
        d["status_label"] = STATUS_LABELS.get(d["status"], d["status"])
        for k in ("created_at", "ready_at", "last_post_at", "next_post_at",
                  "transferred_at", "confirmed_at"):
            d[k] = d[k].isoformat() if d.get(k) else None
        items.append(d)
    return {"total": int(total or 0), "items": items, "limit": limit, "offset": offset}


async def summary(pool, owner_id: int) -> dict:
    rows = await pool.fetch(
        """SELECT kind, status, count(*) AS n,
                  count(*) FILTER (WHERE created_at <= now() - interval '30 days') AS m1,
                  count(*) FILTER (WHERE created_at <= now() - interval '365 days') AS y1
             FROM farm_resources WHERE owner_id=$1 AND status <> 'creating'
            GROUP BY kind, status""", owner_id)
    by_kind: dict[str, dict[str, int]] = {k: {s: 0 for s in STATUSES} for k in KINDS}
    ready_age = {k: {"m1": 0, "y1": 0} for k in KINDS}
    for r in rows:
        by_kind.setdefault(r["kind"], {})[r["status"]] = int(r["n"])
        if r["status"] == "ready":
            ready_age[r["kind"]]["m1"] += int(r["m1"])
            ready_age[r["kind"]]["y1"] += int(r["y1"])
    totals = {s: sum(by_kind[k].get(s, 0) for k in KINDS) for s in STATUSES}
    return {"by_kind": by_kind, "totals": totals, "ready_age": ready_age,
            "labels": STATUS_LABELS, "kind_labels": KIND_LABELS}


async def export_csv(pool, owner_id: int, **filters) -> str:
    data = await list_resources(pool, owner_id, limit=500, **filters)
    buf = io.StringIO()
    # Через общую дверь: название ресурса и ник получателя — чужой текст, и
    # «=HYPERLINK(…)» в нём становится формулой Excel (services/security.py,
    # стережёт tests/test_csv_exports_neutralize_formulas.py).
    w = safe_csv_writer(buf, delimiter=";")
    w.writerow(["ID", "Тип", "Статус", "Название", "Ссылка", "Создан", "Возраст, дн.",
                "Готовность", "Постов", "Последний пост", "Получатель", "Передан"])
    for r in data["items"]:
        link = ""
        if r.get("username"):
            link = f"https://t.me/{r['username']}"
        elif r.get("bot_username"):
            link = f"https://t.me/{r['bot_username']}"
        elif r.get("invite_link"):
            link = r["invite_link"]
        w.writerow([r["id"], r["kind_label"], r["status_label"], r["title"], link,
                    (r["created_at"] or "")[:10], r["age_days"], r["readiness"],
                    r["posts_total"], (r["last_post_at"] or "")[:16],
                    r.get("recipient") or "", (r.get("transferred_at") or "")[:16]])
    return buf.getvalue()


async def refresh_readiness(pool, owner_id: Optional[int] = None) -> int:
    """Пересчитать оценку и перевести warming → ready по правилу владельца.

    Статус меняется в одну сторону: готовый ресурс не «откатывается», публикации
    у него продолжаются. Боты считают днями активности их же журнал (пост бота
    в канал-хозяин или живая проверка).
    """
    args: list[Any] = [READY_WINDOW_DAYS]
    owner_cond = ""
    if owner_id is not None:
        args.append(owner_id)
        owner_cond = f"AND r.owner_id=${len(args)}"
    rows = await pool.fetch(
        f"""SELECT r.id, r.kind, r.status, r.created_at, r.last_post_at,
                   (SELECT count(DISTINCT (l.posted_at AT TIME ZONE 'UTC')::date)
                      FROM farm_post_log l
                     WHERE l.resource_id=r.id AND l.ok
                       AND l.posted_at >= now() - make_interval(days => $1)
                       AND l.posted_at <= now()) AS post_days,
                   (SELECT max(l.posted_at) FROM farm_post_log l
                     WHERE l.resource_id=r.id AND l.ok AND l.posted_at <= now()) AS last_out
              FROM farm_resources r
             WHERE r.status IN ('warming','ready','reserved') {owner_cond}""", *args)
    now = now_utc()
    changed = 0
    for r in rows:
        # Отложенный пост пишется в журнал заранее, с временем выхода в
        # будущем: в регулярность и «последний пост» он идёт, только когда
        # это время прошло (Telegram его выпустил). last_post_at ресурса
        # догоняется отсюда же — экран показывает настоящий последний пост.
        last = _aware(r["last_post_at"])
        out_at = _aware(r.get("last_out"))
        if out_at and (last is None or out_at > last):
            last = out_at
            await pool.execute(
                "UPDATE farm_resources SET last_post_at=$2 WHERE id=$1 "
                "AND (last_post_at IS NULL OR last_post_at < $2)", r["id"], out_at)
        hours = (now - last).total_seconds() / 3600 if last else None
        score, ready = readiness(age_days(r["created_at"], now), int(r["post_days"] or 0),
                                 hours, r["kind"])
        if r["status"] == "warming" and ready:
            await pool.execute(
                "UPDATE farm_resources SET status='ready', ready_at=now(), readiness=$2, "
                "updated_at=now() WHERE id=$1 AND status='warming'", r["id"], score)
            changed += 1
        else:
            await pool.execute(
                "UPDATE farm_resources SET readiness=$2 WHERE id=$1 AND readiness<>$2",
                r["id"], score)
    return changed


# ── Профили и заготовки ──────────────────────────────────────────────────────

async def save_profile(pool, owner_id: int, data: dict) -> dict:
    """Создать профиль или изменить присланные поля; остальные остаются как были.

    Неизвестное значение — отказ с причиной, а не тихая замена. Каждая правка — версия
    (services/resource_lifecycle/profiles.py); `base_rev` защищает от правки поверх чужой.
    """
    from services.resource_lifecycle import profiles
    from services.resource_lifecycle.store import LifecycleError
    pid = data.get("id")
    if pid not in (None, "", 0):
        # Мусор в теле запроса — это ответ владельцу, а не ошибка сервера.
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return {"ok": False, "error": "Неверный номер профиля"}
    try:
        saved = await profiles.save(pool, owner_id, pid or None, data)
    except LifecycleError as e:
        return {"ok": False, "error": str(e), "status": e.status, "conflicts": e.conflicts}
    return {"ok": True, "profile": _jsonable(saved["row"]), "rev": saved["rev"], "merged": saved["merged"]}


async def list_profiles(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        """SELECT p.*, (SELECT count(*) FROM farm_templates t WHERE t.profile_id=p.id) AS templates_n,
                  (SELECT count(*) FROM farm_resources r WHERE r.profile_id=p.id
                      AND r.status IN ('warming','ready','reserved')) AS resources_n
             FROM farm_profiles p WHERE p.owner_id=$1 ORDER BY p.id""", owner_id)
    return [_jsonable(dict(r)) for r in rows]


async def get_profile(pool, owner_id: int, profile_id: int) -> Optional[dict]:
    row = await pool.fetchrow(
        "SELECT * FROM farm_profiles WHERE id=$1 AND owner_id=$2", profile_id, owner_id)
    if not row:
        return None
    d = _jsonable(dict(row))
    d["templates"] = [r["body"] for r in await pool.fetch(
        "SELECT body FROM farm_templates WHERE profile_id=$1 AND owner_id=$2 ORDER BY id",
        profile_id, owner_id)]
    d["rev"] = int(await pool.fetchval(
        "SELECT COALESCE(max(rev),0) FROM rl_revisions WHERE owner_id=$1 AND origin='farm_profile' AND ref=$2",
        owner_id, profile_id))
    return d


async def delete_profile(pool, owner_id: int, profile_id: int) -> bool:
    """Удалить профиль, который ничего не ведёт. Занятый удаляется только с заменой: `profiles.remove`."""
    from services.resource_lifecycle import profiles
    from services.resource_lifecycle.store import LifecycleError
    try:
        await profiles.remove(pool, owner_id, profile_id)
    except LifecycleError:
        return False
    return True


# ── Задания на создание ──────────────────────────────────────────────────────

async def create_job(pool, owner_id: int, data: dict) -> dict:
    kind = data.get("kind")
    if kind not in KINDS:
        return {"ok": False, "error": "Выберите тип: канал, группа или бот"}
    try:
        requested = int(data.get("count") or 0)
    except (TypeError, ValueError):
        requested = 0
    if requested < 1 or requested > 5000:
        return {"ok": False, "error": "Количество — от 1 до 5000"}
    try:
        daily_cap = max(1, min(200, int(data.get("daily_cap") or DEFAULT_DAILY_CAP)))
        concurrency = max(1, min(50, int(data.get("concurrency") or 5)))
    except (TypeError, ValueError):
        return {"ok": False, "error": "Предел в сутки и параллельность — числа"}
    if kind == "bot":
        daily_cap = min(daily_cap, BOTFATHER_MAX_BOTS)
    acc_ids = []
    for a in data.get("account_ids") or []:
        try:
            acc_ids.append(int(a))
        except (TypeError, ValueError):
            continue
    if acc_ids:
        owned = await pool.fetch(
            "SELECT id FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])",
            owner_id, acc_ids)
        acc_ids = [int(r["id"]) for r in owned]
        if not acc_ids:
            return {"ok": False, "error": "Выбранные аккаунты не найдены"}
    profile_id = data.get("profile_id")
    if profile_id:
        if not await pool.fetchval("SELECT 1 FROM farm_profiles WHERE id=$1 AND owner_id=$2",
                                   int(profile_id), owner_id):
            return {"ok": False, "error": "Профиль не найден"}
        profile_id = int(profile_id)
    else:
        profile_id = None
    row = await pool.fetchrow(
        """INSERT INTO farm_create_jobs(owner_id, kind, requested, profile_id, account_ids,
                  title_base, daily_cap, concurrency, make_public, with_discussion, with_avatar)
           VALUES($1,$2,$3,$4,$5::bigint[],$6,$7,$8,$9,$10,$11) RETURNING *""",
        owner_id, kind, requested, profile_id, acc_ids,
        str(data.get("title_base") or "").strip()[:60], daily_cap, concurrency,
        bool(data.get("make_public")), bool(data.get("with_discussion")) and kind == "channel",
        data.get("with_avatar", True) is not False)
    return {"ok": True, "job": _jsonable(dict(row))}


async def list_jobs(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        """SELECT j.*,
                  (SELECT count(*) FROM farm_resources r WHERE r.job_id=j.id
                     AND r.status NOT IN ('creating','failed')) AS made,
                  (SELECT count(*) FROM farm_resources r WHERE r.job_id=j.id
                     AND r.status='failed') AS failed
             FROM farm_create_jobs j WHERE j.owner_id=$1
            ORDER BY j.id DESC LIMIT 50""", owner_id)
    return [_jsonable({k: v for k, v in r.items() if k != "review_id"}) for r in rows]


async def set_job_status(pool, owner_id: int, job_id: int, status: str) -> bool:
    if status not in ("active", "paused", "cancelled"):
        return False
    res = await pool.execute(
        "UPDATE farm_create_jobs SET status=$3, updated_at=now() "
        "WHERE id=$1 AND owner_id=$2 AND status NOT IN ('done','cancelled')",
        job_id, owner_id, status)
    return str(res).endswith(" 1")


# ── Заказы на выдачу ─────────────────────────────────────────────────────────

async def create_order(pool, owner_id: int, data: dict) -> dict:
    kind = data.get("kind")
    if kind not in KINDS:
        return {"ok": False, "error": "Выберите тип ресурсов"}
    try:
        quantity = int(data.get("quantity") or 0)
        min_age = int(data.get("min_age_days") or READY_MIN_DAYS)
        cap = int(data.get("per_recipient_cap") or DEFAULT_RECIPIENT_CAP)
    except (TypeError, ValueError):
        return {"ok": False, "error": "Количество, возраст и предел — числа"}
    if quantity < 1 or quantity > 20000:
        return {"ok": False, "error": "Количество — от 1 до 20000"}
    min_age = max(READY_MIN_DAYS, min_age)
    cap = max(1, min(cap, 1000 if kind != "bot" else 10000))
    pace = data.get("pace") if data.get("pace") in PACES else "careful"
    recipients, bad = parse_recipients(data.get("recipients") or "")
    if not recipients:
        return {"ok": False, "error": "Укажите хотя бы одного получателя (@ник или ссылка t.me)",
                "bad": bad}
    quotas = split_evenly(quantity, len(recipients), cap)
    if sum(quotas) < quantity:
        return {"ok": False, "error": (
            f"{len(recipients)} получателей по {cap} — это максимум {len(recipients) * cap}. "
            "Добавьте получателей или поднимите предел на получателя.")}
    async with pool.acquire() as conn:
        async with conn.transaction():
            order = await conn.fetchrow(
                """INSERT INTO farm_orders(owner_id, kind, quantity, min_age_days, pace,
                          per_recipient_cap, auto_fill, only_ready)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING *""",
                owner_id, kind, quantity, min_age, pace, cap, data.get("auto_fill", True) is not False,
                data.get("only_ready") is True)
            for uname, q in zip(recipients, quotas):
                await conn.execute(
                    "INSERT INTO farm_order_recipients(order_id, owner_id, username, quota) "
                    "VALUES($1,$2,$3,$4)", order["id"], owner_id, uname, q)
    filled = await fill_order(pool, owner_id, int(order["id"]))
    return {"ok": True, "order": _jsonable(dict(order)), "reserved": filled, "bad": bad,
            "per_recipient": quotas[:1] + quotas[-1:] if quotas else []}


async def fill_order(pool, owner_id: int, order_id: int) -> int:
    """Подобрать готовые ресурсы подходящего возраста и назначить получателям.

    Берём самые МОЛОДЫЕ из подходящих: старые ресурсы остаются для заказов
    «от года». Назначение — тому, у кого больше всего недобора, по одному;
    атомарно с переводом ресурса в 'reserved' (условный UPDATE — ресурс не
    уйдёт в два заказа).
    """
    order = await pool.fetchrow(
        "SELECT * FROM farm_orders WHERE id=$1 AND owner_id=$2", order_id, owner_id)
    if not order or order["status"] not in ("running", "paused"):
        return 0
    recips = await pool.fetch(
        """SELECT rc.id, rc.quota, rc.is_full,
                  (SELECT count(*) FROM farm_order_items i WHERE i.recipient_id=rc.id
                      AND i.status IN ('planned','awaiting_join','transferring','transferred','confirmed')) AS assigned
             FROM farm_order_recipients rc WHERE rc.order_id=$1""", order_id)
    need = {int(r["id"]): int(r["quota"]) - int(r["assigned"]) for r in recips if not r["is_full"]}
    need = {k: v for k, v in need.items() if v > 0}
    total_need = sum(need.values())
    if total_need <= 0:
        return 0
    cutoff = now_utc() - timedelta(days=int(order["min_age_days"]))
    if order["only_ready"]:
        from services.resource_lifecycle import handover
        cands = await handover.pick(pool, owner_id, order["kind"], cutoff, total_need)
    else:
        cands = [r["id"] for r in await pool.fetch(
            """SELECT id FROM farm_resources
                WHERE owner_id=$1 AND kind=$2 AND status='ready' AND created_at <= $3
                ORDER BY created_at DESC, id LIMIT $4""",
            owner_id, order["kind"], cutoff, total_need)]
    reserved = 0
    for c in cands:
        rid = max(need, key=lambda k: (need[k], -k)) if need else None
        if rid is None:
            break
        async with pool.acquire() as conn:
            async with conn.transaction():
                ok = await conn.fetchval(
                    "UPDATE farm_resources SET status='reserved', order_id=$2, updated_at=now() "
                    "WHERE id=$1 AND status='ready' RETURNING id", c, order_id)
                if not ok:
                    continue
                await conn.execute(
                    "INSERT INTO farm_order_items(order_id, owner_id, resource_id, recipient_id) "
                    "VALUES($1,$2,$3,$4)", order_id, owner_id, c, rid)
        reserved += 1
        need[rid] -= 1
        if need[rid] <= 0:
            del need[rid]
    return reserved


async def order_progress(pool, owner_id: int, order_id: int) -> Optional[dict]:
    order = await pool.fetchrow(
        "SELECT * FROM farm_orders WHERE id=$1 AND owner_id=$2", order_id, owner_id)
    if not order:
        return None
    counts = {r["status"]: int(r["n"]) for r in await pool.fetch(
        "SELECT status, count(*) AS n FROM farm_order_items WHERE order_id=$1 GROUP BY status",
        order_id)}
    recips = await pool.fetch(
        """SELECT rc.id, rc.username, rc.quota, rc.is_full, rc.last_received_at,
                  count(i.id) FILTER (WHERE i.status IN ('transferred','confirmed')) AS received,
                  count(i.id) FILTER (WHERE i.status='confirmed') AS confirmed,
                  count(i.id) FILTER (WHERE i.status IN ('planned','awaiting_join','transferring')) AS pending
             FROM farm_order_recipients rc
             LEFT JOIN farm_order_items i ON i.recipient_id=rc.id
            WHERE rc.order_id=$1 GROUP BY rc.id ORDER BY rc.id""", order_id)
    waiting = await pool.fetch(
        """SELECT i.id, i.invite_link, i.error, rc.username, r.title
             FROM farm_order_items i
             JOIN farm_order_recipients rc ON rc.id=i.recipient_id
             JOIN farm_resources r ON r.id=i.resource_id
            WHERE i.order_id=$1 AND i.status='awaiting_join' ORDER BY rc.username, i.id LIMIT 300""",
        order_id)
    d = _jsonable(dict(order))
    d["status_label"] = ORDER_STATUS_LABELS.get(d["status"], d["status"])
    d["counts"] = counts
    d["item_labels"] = ITEM_STATUS_LABELS
    d["recipients"] = [_jsonable(dict(r)) for r in recips]
    d["awaiting_join"] = [dict(r) for r in waiting]
    assigned = sum(v for k, v in counts.items() if k != "released" and k != "failed")
    d["shortfall"] = max(0, int(order["quantity"]) - assigned)
    if d["shortfall"] and order["only_ready"] and order["status"] in ("running", "paused"):
        from services.resource_lifecycle import handover
        d["held"] = await handover.held(pool, owner_id, order["kind"],
                                        now_utc() - timedelta(days=int(order["min_age_days"])))
    return d


async def list_orders(pool, owner_id: int) -> list[dict]:
    rows = await pool.fetch(
        """SELECT o.*,
                  count(i.id) FILTER (WHERE i.status IN ('transferred','confirmed')) AS done_n,
                  count(i.id) FILTER (WHERE i.status='confirmed') AS confirmed_n,
                  count(i.id) FILTER (WHERE i.status='failed') AS failed_n,
                  count(i.id) FILTER (WHERE i.status IN ('planned','awaiting_join','transferring')) AS pending_n,
                  (SELECT count(*) FROM farm_order_recipients rc WHERE rc.order_id=o.id) AS recipients_n
             FROM farm_orders o
             LEFT JOIN farm_order_items i ON i.order_id=o.id
            WHERE o.owner_id=$1 GROUP BY o.id ORDER BY o.id DESC LIMIT 50""", owner_id)
    out = []
    for r in rows:
        d = _jsonable(dict(r))
        d["status_label"] = ORDER_STATUS_LABELS.get(d["status"], d["status"])
        out.append(d)
    return out


async def set_order_status(pool, owner_id: int, order_id: int, status: str) -> bool:
    if status not in ("running", "paused", "cancelled"):
        return False
    async with pool.acquire() as conn:
        async with conn.transaction():
            res = await conn.execute(
                "UPDATE farm_orders SET status=$3, stop_reason=NULL, updated_at=now() "
                "WHERE id=$1 AND owner_id=$2 AND status NOT IN ('done','cancelled')",
                order_id, owner_id, status)
            if not str(res).endswith(" 1"):
                return False
            if status == "cancelled":
                # Невыданные ресурсы возвращаются на ферму готовыми; начатые
                # передачи ('transferring') не трогаем — их исход сверит исполнитель.
                await conn.execute(
                    """UPDATE farm_resources r SET status='ready', order_id=NULL, updated_at=now()
                         FROM farm_order_items i
                        WHERE i.order_id=$1 AND i.resource_id=r.id
                          AND i.status IN ('planned','awaiting_join') AND r.status='reserved'""",
                    order_id)
                await conn.execute(
                    "UPDATE farm_order_items SET status='released' "
                    "WHERE order_id=$1 AND status IN ('planned','awaiting_join')", order_id)
    return True


async def confirm_items(pool, owner_id: int, *, item_ids: list[int] | None = None,
                        order_id: int | None = None, recipient_id: int | None = None) -> int:
    """Ручное подтверждение получения: по позициям, по получателю или по заказу."""
    conds = ["i.owner_id=$1", "i.status='transferred'"]
    args: list[Any] = [owner_id]
    if item_ids:
        args.append([int(x) for x in item_ids])
        conds.append(f"i.id = ANY(${len(args)}::bigint[])")
    if order_id:
        args.append(int(order_id))
        conds.append(f"i.order_id=${len(args)}")
    if recipient_id:
        args.append(int(recipient_id))
        conds.append(f"i.recipient_id=${len(args)}")
    if len(args) == 1:
        return 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            rows = await conn.fetch(
                f"UPDATE farm_order_items i SET status='confirmed', confirmed_at=now() "
                f"WHERE {' AND '.join(conds)} RETURNING i.resource_id", *args)
            ids = [int(r["resource_id"]) for r in rows]
            if ids:
                await conn.execute(
                    "UPDATE farm_resources SET status='confirmed', confirmed_at=now(), updated_at=now() "
                    "WHERE owner_id=$1 AND id = ANY($2::bigint[]) AND status='transferred'",
                    owner_id, ids)
    return len(ids)


def _jsonable(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        if k == "bot_token_enc":
            continue
        if isinstance(v, datetime):
            out[k] = v.isoformat()
        elif hasattr(v, "isoformat"):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


# ── Контент ──────────────────────────────────────────────────────────────────

_SPIN_RE = re.compile(r"\{([^{}]+)\}")


def spin(text: str, rng: random.Random | None = None) -> str:
    """{вариант1|вариант2} → случайный вариант (вложенность раскрывается)."""
    rng = rng or random
    for _ in range(20):
        new = _SPIN_RE.sub(lambda m: rng.choice(m.group(1).split("|")), text)
        if new == text:
            break
        text = new
    return text


def choose_source(ai_share: int, have_templates: bool, rng: random.Random | None = None) -> str:
    rng = rng or random
    if ai_share <= 0:
        return "template" if have_templates else "none"
    if not have_templates:
        return "ai"
    return "ai" if rng.random() * 100 < ai_share else "template"


# Пост фермы — одна фраза (решение владельца 25.12.2026). Ферма ведёт сотни
# каналов на бесплатном ИИ с дневной долей (services/llm_share): длинный пост
# на 300–700 символов стоил впятеро больше токенов, а Groq упирается именно в
# токены в сутки. Одна живая фраза держит канал живым и тратит долю экономно.
# 29.12.2026 владелец: «ограничь постов количество в 50 символов» — пост ИИ
# фермы не длиннее 50 символов (fit_ai_post обрезает по слову).
FARM_POST_MAX_CHARS = 50
FARM_POST_MIN_CHARS = 15
# Потолок токенов — не длина поста, а запас: Groq отдаёт рассуждающую модель
# (gpt-oss-20b), которая сперва тратит токены на рассуждение. При потолке 120
# после выкладки 25.12 она стала возвращать пустой ответ на каждый пост фермы,
# а запрос при этом списывался с доли фермы. Длину держит промпт (одна фраза)
# и обрезка, а платят за потраченные токены, не за потолок.
FARM_POST_MAX_TOKENS = 500


def fit_ai_post(text: str, limit: int = FARM_POST_MAX_CHARS) -> str:
    """Пост ИИ фермы не длиннее limit символов, обрезка по слову. ЧИСТАЯ."""
    text = " ".join((text or "").split()).strip().strip('"«»')
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut and text[limit] not in " ":
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:—-")


def ai_post_prompt(profile: dict, title: str, recent: list[str]) -> tuple[str, str]:
    from services.resource_lifecycle.genome import LANGUAGES
    language = LANGUAGES.get(profile.get("language") or "ru", LANGUAGES["ru"])
    where = language.lower().removesuffix("ий") + "ом"
    system = (
        f"Ты ведёшь Telegram-канал. Напиши пост одной живой фразой на {where} языке, "
        f"до {FARM_POST_MAX_CHARS} символов, без хэштегов, без ссылок и без упоминаний ИИ. "
        "Верни только эту фразу.")
    topic = (profile.get("topic") or "").strip() or title
    extra = (profile.get("ai_prompt") or "").strip()
    avoid = "\n".join(f"- {r[:80]}" for r in recent[:5])
    prompt = f"Канал: «{title}». Тема: {topic}."
    if extra:
        prompt += f"\nПожелания автора: {extra}"
    if avoid:
        prompt += f"\nНе повторяй эти недавние посты:\n{avoid}"
    return system, prompt


def farm_title_input(requested: int, base: str, profile_topic: str = "") -> tuple[str, str]:
    """Share the displayed naming intent with the worker without generating anything."""
    title = (base or "").strip()[:60]
    if title:
        return ("exact" if requested == 1 else "example"), title
    topic = (profile_topic or "").strip()
    return ("profile_topic", topic) if topic else ("default", "")


async def gen_titles(topic: str, n: int, base: str = "", *, owner_id: int | None = None,
                     kind: str = "channel") -> list[tuple[str, str]]:
    """Уникальные названия и описания под тему. ИИ, с запасным генератором."""
    out: list[tuple[str, str]] = []
    if topic or base:
        try:
            from services import ai_gateway
            what = {"channel": "Telegram-каналов", "group": "Telegram-чатов",
                    "bot": "Telegram-ботов"}[kind]
            txt = await ai_gateway.complete(
                f"Придумай {min(n, 40)} разных коротких названий для {what} на тему «{topic or base}». "
                "Для каждого — описание до 120 символов. Формат строк: Название | Описание. "
                "Без нумерации, без кавычек.",
                system="Ты — нейминг-редактор. Только список, по-русски.",
                owner_id=owner_id, max_tokens=1500)
            for line in (txt or "").splitlines():
                if "|" not in line:
                    continue
                t, a = line.split("|", 1)
                t = re.sub(r"^[\s\d.\-•*)]+", "", t).strip().strip('"«»')[:64]
                if 3 <= len(t):
                    out.append((t, a.strip()[:250]))
        except Exception:
            log.warning("resource_farm.gen_titles: ИИ не ответил — запасной генератор", exc_info=True)
    rng = random.Random()
    words = ["Заметки", "Дневник", "Обзор", "Лента", "Клуб", "Полка", "Мастерская",
             "Пространство", "Сводка", "Записки", "Компас", "Маяк"]
    stem = (base or topic or "Канал").strip()[:40]
    while len(out) < n:
        out.append((f"{stem} · {rng.choice(words)} {rng.randint(10, 999)}", ""))
    rng.shuffle(out)
    return out[:n]


def bot_username_candidates(title: str, rng: random.Random | None = None, *, compact: bool = False) -> list[str]:
    rng = rng or random
    translit = str.maketrans({
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
        "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
        "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c",
        "ч": "ch", "ш": "sh", "щ": "sh", "ы": "y", "э": "e", "ю": "yu", "я": "ya"})
    stem = re.sub(r"[^a-z0-9]", "", title.lower().translate(translit))[:18] or "helper"
    if not stem[0].isalpha():
        stem = "b" + stem
    suffix = "bot" if compact else "_bot"
    return [f"{stem}{rng.randint(100, 99999)}{suffix}" for _ in range(4)]


# ── Как идёт отлёжка ─────────────────────────────────────────────────────────
#
# РАЗРЫВ, который это закрывает: ферма наполняет ресурсы по расписанию, и
# каждый слот пишется в `farm_post_log` с исходом (ok=TRUE — пост ушёл,
# ok=FALSE с причиной — не ушёл, NULL — слот занят и ещё не решён). Этого
# журнала не читал ни один маршрут мини-аппа: экран показывал, что ресурсы
# «отлёживаются», а постов в них могло не быть вовсе. Пустой канал Telegram
# считает свежим, то есть вся отлёжка в этом случае впустую.

#: Коды отказов постинга фермы — словами владельца.
POST_ERROR_RU = {
    "flood": "Telegram попросил подождать",
    "forbidden": "аккаунту запрещено писать в этот ресурс",
    "no_text": "нечего публиковать — нет текста",
    "no_account": "ресурсу не назначен аккаунт",
    "session": "сессия аккаунта не открылась",
}


def post_error_words(error: str) -> str:
    """Причина отказа по-русски; незнакомую показываем как есть, не пряча."""
    raw = (error or "").strip()
    if not raw:
        return "причина не записана"
    low = raw.lower()
    for key, words in POST_ERROR_RU.items():
        if key in low:
            return words
    return raw[:160]


def posting_words(d: dict) -> str:
    """Одна строка о том, как идёт наполнение ресурсов."""
    posted = int(d.get("posted") or 0)
    failed = int(d.get("failed") or 0)
    waiting = int(d.get("waiting") or 0)
    if not (posted or failed or waiting):
        return ("за это окно ферма не публиковала ничего — ресурсы просто "
                "лежат, а Telegram считает пустой ресурс свежим")
    bits = [f"ушло постов {posted}"]
    if failed:
        bits.append(f"не ушло {failed}")
    if waiting:
        bits.append(f"занятых слотов без исхода {waiting}")
    if d.get("silent_resources"):
        bits.append(f"ресурсов без единого поста {int(d['silent_resources'])}")
    return "; ".join(bits)


async def posting_health(pool, owner_id: int, *, days: int = 7,
                         limit: int = 20) -> dict:
    """Исходы наполнения ресурсов фермы за окно владельца."""
    days = max(1, min(int(days or 7), 365))
    limit = max(1, min(int(limit or 20), 100))
    row = await pool.fetchrow(
        "SELECT count(*) FILTER (WHERE ok IS TRUE)  AS posted, "
        "       count(*) FILTER (WHERE ok IS FALSE) AS failed, "
        "       count(*) FILTER (WHERE ok IS NULL)  AS waiting, "
        "       max(posted_at) AS last_post "
        "  FROM farm_post_log WHERE owner_id=$1 "
        "   AND created_at > now() - make_interval(days => $2)",
        int(owner_id), days)
    # Ресурсы в отлёжке, в которых не было НИ ОДНОГО поста: именно они
    # выглядят выдержанными, не будучи ими.
    silent = int(await pool.fetchval(
        "SELECT count(*) FROM farm_resources r WHERE r.owner_id=$1 "
        # Ровно те статусы, в которых ресурс ещё наш и его ведут
        # (TENDED_STATUSES): «отлёживается», «срок выдержан», «в заказе».
        "AND r.status = ANY($2::text[]) "
        "AND NOT EXISTS (SELECT 1 FROM farm_post_log l "
        "                 WHERE l.resource_id=r.id AND l.ok IS TRUE)",
        int(owner_id), list(TENDED_STATUSES)) or 0)
    fails = await pool.fetch(
        "SELECT l.id, l.resource_id, l.slot_at, l.error, r.title, r.kind "
        "  FROM farm_post_log l LEFT JOIN farm_resources r ON r.id = l.resource_id "
        " WHERE l.owner_id=$1 AND l.ok IS FALSE "
        "   AND l.created_at > now() - make_interval(days => $2) "
        " ORDER BY l.slot_at DESC LIMIT $3",
        int(owner_id), days, limit)
    failed_total = int(await pool.fetchval(
        "SELECT count(*) FROM farm_post_log WHERE owner_id=$1 AND ok IS FALSE "
        "AND created_at > now() - make_interval(days => $2)",
        int(owner_id), days) or 0)
    out = {
        "days": days,
        "posted": int(row["posted"] or 0) if row else 0,
        "failed": int(row["failed"] or 0) if row else 0,
        "waiting": int(row["waiting"] or 0) if row else 0,
        "last_post": (row["last_post"].isoformat()
                      if row and row["last_post"] else None),
        "silent_resources": silent,
        "failures": [{
            "id": int(f["id"]), "resource_id": int(f["resource_id"]),
            "title": f["title"] or f"#{int(f['resource_id'])}",
            "kind": f["kind"] or "",
            "slot_at": f["slot_at"].isoformat() if f["slot_at"] else None,
            "words": post_error_words(f["error"]),
        } for f in (fails or [])],
        "failed_total": failed_total,
        "note": ("Отлёжка считается по ВОЗРАСТУ ресурса, а наполнение идёт "
                 "отдельно: ресурс может быть «готов» и при этом пустым."),
    }
    out["words"] = posting_words(out)
    return out

"""База согласий: импорт людей, давших согласие на приглашение, и сверка.

Зачем. Кампания «пригласить N тысяч согласившихся» раньше начиналась с того,
что список уходил в инвайтер как любая другая аудитория: система не знала, кто
из людей согласие давал, где и когда, и не могла показать честный срок. Здесь:

* разбор файла владельца в строки «человек + источник согласия + дата»;
  строка с явным «нет» в колонке согласия в базу не попадает;
* сверка с подписчиками ботов владельца: им приглашение уходит ботом
  (Bot API, без нагрузки на аккаунты флота), остальных добавляет флот;
* прогноз по дням для флота по тем же суточным лимитам аккаунтов, что держит
  инвайтер (`flood_engine.progressive_cap`). Прогноз ничего не ускоряет:
  он показывает, сколько дней займёт база при безопасном темпе.

Отказ («Отписаться», ручная отметка) живёт в `contact_opt_out` и побеждает
согласие: такой человек не считается ни в бот, ни во флот.
"""
from __future__ import annotations

import datetime as _dt
import logging
import math
import re
import uuid

from services import document_reader as _dr
from services.contact_opt_out import normalize_target

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 25 * 1024 * 1024

# Telegram разрешает админам добавить в КАНАЛ напрямую только первых 200
# подписчиков; дальше — только по ссылке или заявке. В группу (супергруппу)
# добавлять можно и дальше, в рамках суточных лимитов аккаунтов.
CHANNEL_DIRECT_ADD_CAP = 200

_TARGET_HEADERS = {
    "username", "user", "nick", "nickname", "login", "telegram", "tg", "ник",
    "юзернейм", "логин", "телеграм", "id", "user_id", "userid", "tg_id",
    "telegram_id", "uid", "phone", "phone_number", "mobile", "телефон", "номер",
}
_CONSENT_HEADERS = {
    "consent", "opt_in", "optin", "agreed", "agree", "permission", "согласие",
    "согласен", "разрешение", "подписка",
}
_SOURCE_HEADERS = {"source", "consent_source", "channel", "origin", "источник",
                   "источник_согласия", "откуда"}
_DATE_HEADERS = {"consented_at", "consent_date", "date", "дата",
                 "дата_согласия", "opt_in_date", "agreed_at"}

_YES = {"1", "да", "yes", "y", "true", "+", "✓", "✔", "ok", "согласен",
        "согласна", "есть", "opt-in", "optin"}
_NO = {"0", "нет", "no", "n", "false", "-", "—", "✗", "отказ", "отписан",
       "opt-out", "optout"}


def _phone_fix(cell: str) -> str:
    """Номер — к единому виду инвайтера (8XXXXXXXXXX → +7XXXXXXXXXX), иначе
    «8 916 …» из файла стал бы «+8916…» — чужой страной и мимо отказов."""
    v = (cell or "").strip()
    digits = re.sub(r"\D", "", v)
    if len(digits) >= 11 and re.fullmatch(r"[\d\s+()\-]+", v):
        from services.contacts_hub.file_import import norm_phone
        return norm_phone(v) or v
    return v


def _norm_header(h: str) -> str:
    return re.sub(r"[\s\-]+", "_", str(h or "").strip().lower()).strip("_")


def consent_value(raw: str) -> bool | None:
    """Ячейка колонки согласия → True/False/None (не понятно).

    Дата в колонке согласия — это и есть отметка согласия."""
    v = str(raw or "").strip().lower()
    if not v:
        return False
    if v in _YES:
        return True
    if v in _NO:
        return False
    if parse_date(v) is not None:
        return True
    return None


def parse_date(raw: str) -> _dt.datetime | None:
    v = str(raw or "").strip()
    if not v:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%d.%m.%Y", "%d.%m.%Y %H:%M", "%d/%m/%Y"):
        try:
            d = _dt.datetime.strptime(v[:19], fmt)
            return d.replace(tzinfo=_dt.timezone.utc)
        except ValueError:
            continue
    return None


def _columns(header: list[str]) -> dict | None:
    """Номера колонок цели/согласия/источника/даты по заголовку, иначе None."""
    cols = {"target": [], "consent": None, "source": None, "date": None}
    for j, h in enumerate(header):
        n = _norm_header(h)
        if n in _TARGET_HEADERS:
            cols["target"].append(j)
        elif n in _CONSENT_HEADERS and cols["consent"] is None:
            cols["consent"] = j
        elif n in _SOURCE_HEADERS and cols["source"] is None:
            cols["source"] = j
        elif n in _DATE_HEADERS and cols["date"] is None:
            cols["date"] = j
    return cols if cols["target"] else None


def parse_rows(table: list[list[str]], default_source: str | None) -> dict:
    """Таблица → {"rows": [...], "no_consent": n, "unclear": n, "no_source": n,
    "bad_target": n}.

    Без колонки согласия строка принимается, только если владелец указал
    источник для всего файла (default_source): так он подтверждает согласие
    всего списка одним действием и это видно в базе. Без колонки источника
    берётся тот же default_source; строка без источника не принимается.
    """
    out = {"rows": [], "no_consent": 0, "unclear": 0, "no_source": 0,
           "bad_target": 0, "header_found": False}
    start, cols = 0, None
    for i, row in enumerate(table[:10]):
        c = _columns([str(x) for x in row])
        if c:
            start, cols = i + 1, c
            out["header_found"] = True
            break
    seen: set[str] = set()
    for row in table[start:]:
        cells = [str(x or "").strip() for x in row]
        if not any(cells):
            continue
        tgt_cells = ([cells[j] for j in cols["target"] if j < len(cells)]
                     if cols else cells[:1])
        target = None
        for cell in tgt_cells:
            target = normalize_target(_phone_fix(cell))
            if target:
                break
        if not target:
            out["bad_target"] += 1
            continue
        if cols and cols["consent"] is not None:
            cv = consent_value(cells[cols["consent"]] if cols["consent"] < len(cells) else "")
            if cv is False:
                out["no_consent"] += 1
                continue
            if cv is None:
                out["unclear"] += 1
                continue
        elif not default_source:
            out["no_source"] += 1
            continue
        source = ""
        if cols and cols["source"] is not None and cols["source"] < len(cells):
            source = cells[cols["source"]]
        source = (source or default_source or "").strip()[:200]
        if not source:
            out["no_source"] += 1
            continue
        when = None
        if cols and cols["date"] is not None and cols["date"] < len(cells):
            when = parse_date(cells[cols["date"]])
        if when is None and cols and cols["consent"] is not None:
            when = parse_date(cells[cols["consent"]])
        if target in seen:
            continue
        seen.add(target)
        out["rows"].append({"target": target, "source": source, "consented_at": when})
    return out


def parse_file(filename: str, data: bytes, default_source: str | None) -> dict:
    """Файл владельца (csv/xlsx/ods/json/sqlite/текст, в т.ч. в zip) → разбор.

    Бросает ValueError с понятным текстом на пустой/большой/битый файл."""
    if not data:
        raise ValueError("файл пустой")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"файл слишком большой (>{MAX_FILE_BYTES // (1024 * 1024)} МБ)")
    tables: list[list[list[str]]] = []
    try:
        for member, blob in _dr.iter_documents(filename, data):
            if _dr.kind(member, blob) in ("text", "vcf"):
                text = _dr.decode_text(blob)
                rows = _dr.csv_rows(text)
                if not any(len(r) > 1 for r in rows[:20]):
                    rows = [[ln] for ln in text.splitlines()]
                tables.append(rows)
            else:
                tables.extend(_dr.read_document(member, blob)["tables"])
    except _dr.Unsupported as e:
        raise ValueError(str(e))
    except Exception as e:
        log.warning("consent_base: не разобрал %s: %s", filename, type(e).__name__)
        raise ValueError("не удалось прочитать файл (формат не поддержан или повреждён)")
    total = {"rows": [], "no_consent": 0, "unclear": 0, "no_source": 0,
             "bad_target": 0, "header_found": False}
    seen: set[str] = set()
    for t in tables:
        part = parse_rows(t, default_source)
        for k in ("no_consent", "unclear", "no_source", "bad_target"):
            total[k] += part[k]
        total["header_found"] = total["header_found"] or part["header_found"]
        for r in part["rows"]:
            if r["target"] not in seen:
                seen.add(r["target"])
                total["rows"].append(r)
    return total


async def import_rows(pool, owner_id: int, rows: list[dict]) -> dict:
    """Записать согласия. Повторный импорт того же человека обновляет источник
    и дату (свежий импорт — свежее подтверждение). → {batch_id, saved}."""
    batch_id = uuid.uuid4().hex[:12]
    if not rows:
        return {"batch_id": batch_id, "saved": 0}
    data = [(int(owner_id), r["target"], r["source"], r.get("consented_at"), batch_id)
            for r in rows]
    async with pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO consent_contacts(owner_id, target, source, consented_at, batch_id) "
            "VALUES($1,$2,$3,$4,$5) "
            "ON CONFLICT (owner_id, target) DO UPDATE SET source=EXCLUDED.source, "
            "consented_at=COALESCE(EXCLUDED.consented_at, consent_contacts.consented_at), "
            "batch_id=EXCLUDED.batch_id, imported_at=now()",
            data)
    return {"batch_id": batch_id, "saved": len(data)}


def split_by_channel(targets: list[str], bot_ids: set[int], bot_usernames: set[str],
                     opted_out: set[str]) -> dict:
    """Чистая сверка: кому — ботом, кому — флотом, кто отказался.

    Бот может написать только тому, кто сам его запускал: совпадение по
    Telegram id или @username с подписчиками ботов владельца. Телефон с
    подписчиком бота не сопоставить — такой человек уходит флоту."""
    via_bot, via_fleet, refused = [], [], []
    for t in targets:
        if t in opted_out:
            refused.append(t)
        elif (t.isdigit() and int(t) in bot_ids) or (t.startswith("@") and t in bot_usernames):
            via_bot.append(t)
        else:
            via_fleet.append(t)
    return {"via_bot": via_bot, "via_fleet": via_fleet, "opted_out": refused}


def fleet_forecast(remaining: int, daily_caps: list[int], target_kind: str = "group",
                   already_added_to_channel: int = 0) -> dict:
    """Сколько дней флот будет добавлять `remaining` человек в безопасном темпе.

    daily_caps — суточные лимиты живых аккаунтов (по возрасту и доверию). Для
    канала прямое добавление ограничено Telegram первыми 200 подписчиками —
    остальным нужна ссылка или заявка, и это честно возвращается как
    `blocked_by_channel_cap`, а не растягивается на дни.
    """
    capacity = sum(max(0, int(c)) for c in daily_caps)
    addable = max(0, int(remaining))
    blocked = 0
    if target_kind == "channel":
        room = max(0, CHANNEL_DIRECT_ADD_CAP - int(already_added_to_channel))
        blocked = max(0, addable - room)
        addable = min(addable, room)
    days = math.ceil(addable / capacity) if capacity and addable else (0 if not addable else None)
    return {"daily_capacity": capacity, "addable": addable, "days": days,
            "blocked_by_channel_cap": blocked, "accounts": len(daily_caps)}


async def fleet_daily_caps(pool, owner_id: int) -> list[int]:
    """Суточные лимиты инвайта живых аккаунтов владельца (как у инвайтера)."""
    from services.flood_engine import progressive_cap
    rows = await pool.fetch(
        "SELECT added_at, trust_score FROM tg_accounts "
        "WHERE owner_id=$1 AND COALESCE(is_active, TRUE) "
        "AND COALESCE(acc_status, 'active') IN ('active', 'warming')",
        int(owner_id))
    now = _dt.datetime.now(_dt.timezone.utc)
    caps = []
    for r in rows:
        age = None
        if r["added_at"] is not None:
            added = r["added_at"]
            if added.tzinfo is None:
                added = added.replace(tzinfo=_dt.timezone.utc)
            age = (now - added).total_seconds() / 3600.0
        caps.append(progressive_cap(age, r["trust_score"]))
    return caps


async def bot_reachable(pool, owner_id: int, targets: list[str]) -> tuple[set[int], set[str]]:
    """Кому из `targets` может написать бот владельца: (id, «@ник»).

    Для `split_by_channel` важно только, есть ли цель среди подписчиков, —
    поэтому из базы берутся ТОЛЬКО совпавшие строки. Раньше в процесс ехали
    все подписчики всех ботов владельца (на 1,5 млн подписчиков — секунда
    запроса и столько же разбора на каждом открытии сводки согласий), чтобы
    сверить с ними базу в сотни строк.
    """
    ids = sorted({int(t) for t in targets
                  if t.isdigit() and len(t) <= 18})          # в bigint влезает
    names = sorted({t[1:].lower() for t in targets if t.startswith("@") and len(t) > 1})
    if not ids and not names:
        return set(), set()
    rows = await pool.fetch(
        "SELECT bu.user_id, lower(bu.username) AS username FROM bot_users bu "
        "WHERE bu.bot_id = ANY(ARRAY(SELECT bot_id FROM managed_bots "
        "                            WHERE added_by=$1 AND is_active=TRUE)) "
        "AND bu.is_active=TRUE "
        "AND (bu.user_id = ANY($2::bigint[]) OR lower(bu.username) = ANY($3::text[]))",
        int(owner_id), ids, names)
    return ({int(r["user_id"]) for r in rows},
            {"@" + r["username"] for r in rows if r["username"]})


async def reconcile(pool, owner_id: int, target_kind: str = "group") -> dict:
    """Сводка по базе владельца: бот / флот / отказ + прогноз флота по дням."""
    from services import contact_opt_out
    targets = [r["target"] for r in await pool.fetch(
        "SELECT target FROM consent_contacts WHERE owner_id=$1", int(owner_id))]
    bot_ids, bot_unames = await bot_reachable(pool, owner_id, targets)
    opted = await contact_opt_out.load_opted_out(pool, owner_id)
    split = split_by_channel(targets, bot_ids, bot_unames, opted)
    caps = await fleet_daily_caps(pool, owner_id)
    return {
        "total": len(targets),
        "via_bot": len(split["via_bot"]),
        "via_fleet": len(split["via_fleet"]),
        "opted_out": len(split["opted_out"]),
        "fleet": fleet_forecast(len(split["via_fleet"]), caps, target_kind),
    }


async def import_from_bot(pool, owner_id: int, bot_id: int) -> dict:
    """Подписчики бота владельца → база согласий.

    Для бота, у которого вход возможен только через принятие правил
    (бот-авторизатор): каждый его подписчик это согласие дал. Источник —
    «правила бота @имя», дата — первый вход в бота. Заблокировавшие бота и
    помеченные подозрительными не берутся. → {saved, bot}."""
    bot = await pool.fetchrow(
        "SELECT username FROM managed_bots WHERE bot_id=$1 AND added_by=$2",
        int(bot_id), int(owner_id))
    if not bot:
        raise ValueError("Бот не найден среди ваших подключённых ботов")
    source = "правила бота @" + str(bot["username"] or bot_id)
    batch_id = uuid.uuid4().hex[:12]
    status = await pool.execute(
        "INSERT INTO consent_contacts(owner_id, target, source, consented_at, batch_id) "
        "SELECT $1, bu.user_id::text, $3, bu.first_seen, $4 FROM bot_users bu "
        "WHERE bu.bot_id=$2 AND bu.is_active=TRUE "
        "AND COALESCE(bu.is_blocked, FALSE)=FALSE AND COALESCE(bu.suspect, FALSE)=FALSE "
        "ON CONFLICT (owner_id, target) DO UPDATE SET source=EXCLUDED.source, "
        "consented_at=COALESCE(consent_contacts.consented_at, EXCLUDED.consented_at), "
        "batch_id=EXCLUDED.batch_id, imported_at=now()",
        int(owner_id), int(bot_id), source, batch_id)
    try:
        saved = int(str(status).rsplit(" ", 1)[-1])
    except (TypeError, ValueError):
        saved = 0
    return {"saved": saved, "bot": bot["username"] or str(bot_id), "batch_id": batch_id}

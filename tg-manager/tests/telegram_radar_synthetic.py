"""Синтетический флот для тестов Telegram Behavior Radar.

Детерминированный генератор (random.Random с зерном): четыре владельца,
шестьдесят аккаунтов разного возраста, прогрева и страны номера, и 30 дней
действий с ответами Telegram. Поведение «Telegram» задано явно, чтобы тест
проверял, что агрегатор находит именно заложенные сдвиги:

  • сообщения: в норме сдерживание ~3 %, в последнюю неделю ~7 % (строже),
    защитная пауза в норме ~40 с, теперь ~75 с;
  • вступления: в норме ~6 %, теперь ~2 % (мягче);
  • приглашения: ~5 % и там и там (без сдвига);
  • темп: интервал короче порога резко повышает сдерживание; порог в норме
    30 с, в последнюю неделю 60 с;
  • часы по МСК: утро 6–9 мягче всего, вечер 19–22 строже всего;
  • свежие аккаунты без прогрева сдерживаются чаще и чаще получают спам-блок;
  • серверные сбои Telegram — редкие, без всплеска.

Номера, id и тексты здесь выдуманы; в снимок они попасть не должны — это и
проверяют тесты (номера с узнаваемым префиксом 99911…).
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

OWNERS = (990001, 990002, 990003, 990004)
ACCOUNT_BASE_ID = 9_100_000
TG_USER_BASE = 7_700_000_000
OP_BASE_ID = 8_800_000
PHONE_PREFIXES = (("7", "RU"), ("998", "UZ"), ("62", "ID"))
OP_TYPES = {"messages": "mass_dm", "joins": "mass_join", "invites": "mass_invite"}
FLOOD_ACTION = {"messages": "publish", "joins": "join", "invites": "invite"}

# Сдерживание по категории: (норма, последняя неделя).
_BASE_RATE = {"messages": (0.03, 0.07), "joins": (0.06, 0.02), "invites": (0.05, 0.05)}
_GAPS = (5, 15, 20, 45, 45, 90, 90, 90, 240, 240, 240, 900, 900)
_PAUSE_S = {"messages": (40, 75), "joins": (30, 30), "invites": (60, 60)}


def accounts() -> list[dict]:
    rng = random.Random(11)
    out = []
    for i in range(60):
        prefix, _iso = PHONE_PREFIXES[i % 3]
        fresh = i % 4 == 0
        warm = None if (fresh or i % 5 == 1) else ("deep" if i % 2 else "light")
        out.append({
            "id": ACCOUNT_BASE_ID + i,
            "owner_id": OWNERS[(i // 3) % 4],
            "phone": f"+{prefix}99911{i:04d}",
            "tg_user_id": TG_USER_BASE + i,
            "warmup_level": warm,
            "age_days": rng.randint(3, 25) if fresh else rng.randint(400, 1500),
        })
    return out


def _restraint_p(cat: str, cur: bool, gap: float, hour_msk: int, acc: dict) -> float:
    p = _BASE_RATE[cat][1 if cur else 0]
    threshold = 60 if cur else 30
    if gap < threshold:
        p += 0.15
    if 6 <= hour_msk < 9:
        p *= 0.4
    elif 19 <= hour_msk < 22:
        p *= 1.8
    if acc["age_days"] < 30:
        p *= 1.6
    if acc["warmup_level"] is None:
        p *= 1.2
    return min(p, 0.95)


def generate(end: datetime) -> dict[str, list[dict]]:
    """Строки таблиц: tg_accounts, reg_check_cache, operation_queue,
    operation_log, account_flood_log, account_status_events."""
    end = end.astimezone(timezone.utc)
    rng = random.Random(42)
    accs = accounts()
    week_start = end - timedelta(days=7)
    queue, log, flood, status = [], [], [], []
    op_ids: dict[tuple[int, str, int], int] = {}
    log_id = 1
    for day in range(30):
        day_start = end - timedelta(days=30 - day)
        for acc in accs:
            t = day_start + timedelta(minutes=rng.randint(0, 1380))
            for _ in range(14):
                cat = rng.choice(list(OP_TYPES))
                gap = rng.choice(_GAPS)
                t = t + timedelta(seconds=gap + rng.randint(0, 3))
                if t >= end:
                    break
                cur = t >= week_start
                hour_msk = (t + timedelta(hours=3)).hour
                key = (acc["owner_id"], cat, day)
                if key not in op_ids:
                    op_ids[key] = OP_BASE_ID + len(op_ids)
                    queue.append({"id": op_ids[key], "owner_id": acc["owner_id"],
                                  "op_type": OP_TYPES[cat], "status": "done",
                                  "created_at": day_start})
                roll = rng.random()
                p = _restraint_p(cat, cur, gap, hour_msk, acc)
                server_fail = rng.random() < 0.002
                if server_fail:
                    status_, outcome, msg = "error", None, "RPC_CALL_FAIL (caused by GetHistoryRequest)"
                elif roll < p:
                    if rng.random() < 0.85:
                        status_, outcome, msg = "error", "flood_wait", "A wait of 40 seconds is required"
                        secs = max(1, int(rng.gauss(_PAUSE_S[cat][1 if cur else 0], 8)))
                        flood.append({"account_id": acc["id"], "flood_seconds": secs,
                                      "action_type": FLOOD_ACTION[cat], "created_at": t})
                    else:
                        status_, outcome, msg = "error", "peer_flood", "PEER_FLOOD"
                elif roll < p + 0.05:
                    status_, outcome, msg = "error", "privacy_restricted", "privacy settings"
                else:
                    status_, outcome, msg = "ok", "ok", "готово"
                log.append({"id": log_id, "op_id": op_ids[key], "step_num": log_id,
                            "target": f"@target_user_{log_id}", "status": status_,
                            "message": msg, "outcome": outcome, "acc_id": acc["id"],
                            "created_at": t})
                log_id += 1
            # Санкции: свежие без прогрева в последнюю неделю чаще.
            fresh = acc["age_days"] < 30
            chance = (0.012 if fresh else 0.002) * (1.5 if day >= 23 else 1.0)
            if rng.random() < chance:
                status.append({"acc_id": acc["id"], "owner_id": acc["owner_id"],
                               "old_status": "active", "new_status": "spamblock",
                               "created_at": day_start + timedelta(hours=12)})
    reg = [{"entity_id": a["tg_user_id"], "entity_type": "user",
            "reg_date": end - timedelta(days=a["age_days"])} for a in accs]
    return {"tg_accounts": accs, "reg_check_cache": reg, "operation_queue": queue,
            "operation_log": log, "account_flood_log": flood, "account_status_events": status}


def sql_inserts(data: dict[str, list[dict]]) -> str:
    """Тот же набор текстом INSERT — для ручной проверки через psql."""
    def lit(v):
        if v is None:
            return "NULL"
        if isinstance(v, datetime):
            return f"'{v.isoformat()}'::timestamptz"
        if isinstance(v, (int, float)):
            return str(v)
        return "'" + str(v).replace("'", "''") + "'"
    out = []
    for a in data["tg_accounts"]:
        out.append("INSERT INTO tg_accounts(id, owner_id, phone, session_str, tg_user_id, "
                   f"warmup_level) VALUES ({a['id']}, {a['owner_id']}, {lit(a['phone'])}, "
                   f"'synthetic', {a['tg_user_id']}, {lit(a['warmup_level'])});")
    for table in ("reg_check_cache", "operation_queue", "operation_log", "account_flood_log",
                  "account_status_events"):
        for row in data[table]:
            cols = ", ".join(row)
            vals = ", ".join(lit(v) for v in row.values())
            out.append(f"INSERT INTO {table}({cols}) VALUES ({vals});")
    return "\n".join(out)

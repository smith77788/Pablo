"""Контрольная группа: приносит ли умение CRM деньги на самом деле.

ЗАЧЕМ. Подсказки и напоминания CRM добавлялись по одному, и ни про одно
нельзя было сказать, зарабатывает ли оно. Здесь — правило «сначала доказать»:
каждое автоматическое умение по части клиентов (по умолчанию 10%, настройка
crm_settings.holdout_pct) не срабатывает, и CRM сравнивает выигранные сделки
у тех, кому умение помогало, и у контрольной группы. То, что не зарабатывает,
видно в цифрах, и его можно убрать, а не копить кнопки.

ПРАВИЛА.
* Группа клиента постоянна для пары «умение + клиент» (хеш), а не случайна
  при каждом обходе: иначе контроль перемешивается с остальными.
* Запись делается в обеих группах в момент, когда умение могло сработать:
  без этого сравнивать не с кем.
* Контроль не получает только то, что помогает бизнесу реагировать. То, что
  защищает клиента (сверка ответа до отправки), группы не имеет.
* Без 30 клиентов в каждой группе вывода нет: «данных пока мало».
* Это отчёт: деньги не считаются к оплате и никуда не уходят.
"""
from __future__ import annotations

import hashlib
import logging
import math

log = logging.getLogger(__name__)

MIN_PER_ARM = 30
WINDOW_DAYS = 30
FEATURE_LABELS = {"reply_timer": "Подсказка «клиент ждёт ответа»",
                  "repeat_due": "Строка «пора повторить покупку»"}


def arm(owner_id: int, feature: str, user_id: int, pct: int) -> str:
    """'off' — клиент в контрольной группе. ЧИСТАЯ и постоянная."""
    if pct <= 0:
        return "on"
    h = hashlib.sha256(f"{feature}:{int(owner_id)}:{int(user_id)}".encode()).digest()
    return "off" if int.from_bytes(h[:4], "big") % 100 < int(pct) else "on"


async def split(pool, owner_id: int, feature: str, user_ids: list[int], pct: int) -> set[int]:
    """Записать, что умение могло сработать, и вернуть тех, по кому оно срабатывает."""
    if not user_ids:
        return set()
    arms = {int(u): arm(owner_id, feature, int(u), pct) for u in user_ids}
    try:
        await pool.execute(
            "INSERT INTO crm_holdout_exposure (owner_id, feature, telegram_user_id, arm) "
            "SELECT $1, $2, x.u, x.a FROM unnest($3::bigint[], $4::text[]) AS x(u, a) "
            "ON CONFLICT (owner_id, feature, telegram_user_id) DO NOTHING",
            int(owner_id), feature, list(arms), list(arms.values()))
    except Exception:
        # Записать не вышло — умение работает для всех: потерять помощь клиенту
        # хуже, чем потерять точку в отчёте.
        log.warning("crm_holdout: запись owner=%s feature=%s не удалась", owner_id, feature)
        return set(arms)
    return {u for u, a in arms.items() if a == "on"}


# Исход: сделка клиента перешла в «Выиграно» в течение WINDOW_DAYS после того,
# как умение впервые могло по нему сработать (настоящий переход, не накат истории).
REPORT_SQL = f"""
SELECT e.feature, e.arm, COUNT(*) AS clients,
       COUNT(*) FILTER (WHERE w.won_at IS NOT NULL) AS won
  FROM crm_holdout_exposure e
  LEFT JOIN unified_contacts uc ON uc.owner_id = e.owner_id AND uc.telegram_user_id = e.telegram_user_id
  LEFT JOIN contact_crm cc ON cc.owner_id = e.owner_id AND cc.contact_id = uc.id
  LEFT JOIN LATERAL (
        SELECT MIN(h.changed_at) AS won_at FROM crm_stage_history h
         WHERE h.owner_id = e.owner_id AND h.deal_kind = 'contact' AND h.deal_key = uc.id::text
           AND h.to_stage = 'won' AND NOT COALESCE(h.backfilled, FALSE)
           AND h.changed_at BETWEEN e.first_at AND e.first_at + INTERVAL '{WINDOW_DAYS} days') w ON TRUE
 WHERE e.owner_id = $1 AND e.first_at < NOW() - INTERVAL '{WINDOW_DAYS} days'
 GROUP BY e.feature, e.arm
"""


# Деньги — ОТДЕЛЬНЫМ запросом и ПО ВАЛЮТАМ. Раньше выигранные сделки
# складывались одной суммой, а подписывалась она самой частой валютой
# (`MODE() WITHIN GROUP`): 100 USD и 5 000 RUB превращались в «5 100 RUB».
# Это не округление, а неправда о деньгах — и ровно то, что в этом продукте
# запрещено («суммы сделок складываются ПО ВАЛЮТАМ»). Счёт клиентов валюту не
# делит: группа одна, в какой бы валюте ни была сделка.
MONEY_SQL = REPORT_SQL.replace(
    "COUNT(*) AS clients,\n       COUNT(*) FILTER (WHERE w.won_at IS NOT NULL) AS won",
    "COALESCE(NULLIF(cc.currency, ''), '?') AS currency,\n"
    "       COUNT(*) AS won, COALESCE(SUM(cc.deal_value), 0) AS value",
).replace(
    " GROUP BY e.feature, e.arm",
    # Группируем ПО ТОМУ ЖЕ выражению, что и показываем: NULL и пустая строка
    # иначе дадут две строки с ключом «?», и вторая затрёт первую — деньги
    # просто пропали бы из отчёта.
    "   AND w.won_at IS NOT NULL\n GROUP BY e.feature, e.arm, COALESCE(NULLIF(cc.currency, ''), '?')",
)


def verdict(on: dict, off: dict) -> dict:
    """Сравнение групп одного умения. ЧИСТАЯ.

    Доля выигравших в каждой группе, разница в процентных пунктах, уверенность
    по двустороннему z-критерию для двух долей и прибавка в деньгах:
    разница долей × клиенты с умением × средний чек выигравших с умением."""
    n1, w1 = int(on.get("clients") or 0), int(on.get("won") or 0)
    n0, w0 = int(off.get("clients") or 0), int(off.get("won") or 0)
    out = {"clients_on": n1, "clients_off": n0, "enough": n1 >= MIN_PER_ARM and n0 >= MIN_PER_ARM}
    if not out["enough"]:
        return out
    p1, p0 = w1 / n1, w0 / n0
    p = (w1 + w0) / (n1 + n0)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n0)) if 0 < p < 1 else 0.0
    z = (p1 - p0) / se if se else 0.0
    conf = math.erf(abs(z) / math.sqrt(2))
    # Прибавка — в КАЖДОЙ валюте своя: разница долей × клиенты с умением ×
    # средний чек выигравших В ЭТОЙ валюте (деньги валюты делятся на всех
    # выигравших группы, потому что доли считаются по людям, а не по валютам).
    money = {cur: float(v or 0) for cur, v in (on.get("by_currency") or {}).items()}
    extra = {cur: round((p1 - p0) * n1 * (v / w1)) for cur, v in money.items()} if w1 else {}
    out.update({"rate_on": round(p1 * 100, 1), "rate_off": round(p0 * 100, 1),
                "lift_pp": round((p1 - p0) * 100, 1), "confidence": round(conf * 100),
                "extra_by_currency": {c: n for c, n in extra.items() if n}})
    out["proven"] = out["lift_pp"] > 0 and out["confidence"] >= 90
    out["useless"] = out["lift_pp"] <= 0 and out["confidence"] >= 90
    return out


async def report(pool, owner_id: int) -> list[dict]:
    """Польза каждого умения: [{feature, label, ...verdict}]."""
    by: dict[str, dict] = {}
    for r in await pool.fetch(REPORT_SQL, int(owner_id)):
        by.setdefault(r["feature"], {})[r["arm"]] = dict(r)
    try:
        for r in await pool.fetch(MONEY_SQL, int(owner_id)):
            arm_row = by.get(r["feature"], {}).get(r["arm"])
            if arm_row is None:
                continue
            arm_row.setdefault("by_currency", {})[str(r["currency"])] = float(r["value"] or 0)
    except Exception:
        # Без денег отчёт остаётся отчётом: доли и уверенность считаются без них.
        log.warning("crm_holdout: деньги по валютам не прочитаны owner=%s", owner_id,
                    exc_info=True)
    return [{"feature": f, "label": FEATURE_LABELS.get(f, f), **verdict(a.get("on", {}), a.get("off", {}))}
            for f, a in sorted(by.items())]


def report_line(v: dict) -> str:
    """Строка отчёта для человека. ЧИСТАЯ."""
    if not v.get("enough"):
        return (f"{v['label']}: данных пока мало ({v['clients_on']} с подсказкой, "
                f"{v['clients_off']} без; нужно по {MIN_PER_ARM})")
    money = ""
    extra = v.get("extra_by_currency") or {}
    if extra:
        # Каждая валюта — своим числом. Складывать их в одно нельзя: курса у
        # отчёта нет, а выдумывать его — значит соврать о деньгах.
        parts = [f"{n:+,}".replace(",", " ") + f" {cur}"
                 for cur, n in sorted(extra.items(), key=lambda kv: -abs(kv[1]))]
        money = f", ≈ {' · '.join(parts)} за {WINDOW_DAYS} дн."
    tail = " — польза доказана" if v.get("proven") else (" — пользы не видно" if v.get("useless") else "")
    return (f"{v['label']}: выигрывают {v['rate_on']}% против {v['rate_off']}% без неё"
            f" ({v['lift_pp']:+} п.п., уверенность {v['confidence']}%){money}{tail}")

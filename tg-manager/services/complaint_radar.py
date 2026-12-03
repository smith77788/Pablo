"""Радар жалоб: опережающая защита от банов по доле блоков.

Почему это другой подход. Паузы, лимиты и прокси бьют по СКОРОСТИ, а Telegram
банит в основном по ЖАЛОБАМ и блокировкам получателей: аккаунт, которого часто
блокируют и на которого жалуются, помечается задолго до того, как мы увидим бан.
Блок получателя — опережающий сигнал: он виден в журнале отправок (`blocked`,
`peer_flood`) за часы до того, как Telegram реально выключит аккаунт.

Радар считает по каждому аккаунту долю неблагоприятных исходов на недавнем окне
отправок и отводит «горящий» аккаунт из ротации ДО бана — на сутки, пока флот
не остынет. Мы не видим жалобу напрямую, но видим её след: получатель, который
нас заблокировал (`blocked`), и метку Telegram за рассылку (`peer_flood`).

Источник — operation_audit (по каждой отправке: owner, account, result, время).
Новых данных и обращений к Telegram API не нужно: всё уже в базе.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# Окно наблюдения: сутки. Короче — шумит на малом числе отправок; длиннее —
# медленно реагирует на свежую волну.
WINDOW_HOURS = 24
# Минимум отправок, ниже которого доля блоков — это шум, а не сигнал. На пяти
# письмах один блок даёт «20%», и честный аккаунт отвёлся бы зря.
MIN_SAMPLE = 15
# Пороги доли неблагоприятных исходов (блок + peer_flood) на окне.
REST_RATE = 10.0    # ≥ этого — отвести из ротации до завтра
WATCH_RATE = 5.0    # ≥ этого — под наблюдением (замедлить/предупредить)
# Абсолютный предохранитель: две метки peer_flood за окно — Telegram уже
# действует против аккаунта, доля тут не важна.
PEER_FLOOD_REST = 2

# Исходы отправки, которые считаем неблагоприятными. 'flood' — обычная пауза
# темпа, не жалоба, поэтому в знаменатель идёт, а в «блоки» — нет.
_ADVERSE = ("blocked", "peer_flood")
# Исходы, которые вообще считаем «состоявшейся попыткой» (знаменатель). skip/
# unresolved — получатель недостижим, это не про здоровье аккаунта.
_ATTEMPT = ("sent", "blocked", "peer_flood", "flood")


def classify(sent: int, blocked: int, peer_flood: int, flood: int) -> dict:
    """Чистая логика вердикта по счётчикам — тестируется без базы."""
    attempts = int(sent) + int(blocked) + int(peer_flood) + int(flood)
    adverse = int(blocked) + int(peer_flood)
    rate = (adverse / attempts * 100.0) if attempts else 0.0
    rate = round(rate, 1)
    if peer_flood >= PEER_FLOOD_REST:
        verdict = "rest"
    elif attempts < MIN_SAMPLE:
        # Мало данных — не трогаем аккаунт, но честно говорим, что не знаем.
        verdict = "new" if attempts == 0 else "thin"
    elif rate >= REST_RATE:
        verdict = "rest"
    elif rate >= WATCH_RATE:
        verdict = "watch"
    else:
        verdict = "ok"
    return {
        "sent": int(sent),
        "blocked": int(blocked),
        "peer_flood": int(peer_flood),
        "attempts": attempts,
        "adverse": adverse,
        "rate": rate,
        "verdict": verdict,
    }


def reason_ru(info: dict) -> str:
    """Короткая причина для журнала и экрана — почему аккаунт отведён/под взглядом."""
    v = info.get("verdict")
    if v == "rest" and info.get("peer_flood", 0) >= PEER_FLOOD_REST:
        return (f"Telegram пометил аккаунт за рассылку {info['peer_flood']} раза за сутки — "
                "отведён до завтра, иначе бан")
    if v == "rest":
        return (f"доля блоков {info['rate']}% за сутки ({info['adverse']} из {info['attempts']}) — "
                "отведён до завтра, чтобы не словить бан")
    if v == "watch":
        return (f"доля блоков {info['rate']}% за сутки — под наблюдением, "
                "темп снижен")
    return ""


async def account_signals(pool, owner_id: int, account_ids,
                          window_hours: int = WINDOW_HOURS) -> dict[int, dict]:
    """Вердикт радара по каждому аккаунту владельца из журнала отправок.

    Сбой чтения — пустой словарь (аккаунты считаются «неизвестными», радар не
    трогает их): защита не имеет права сама стать причиной простоя флота.
    """
    ids = [int(a) for a in (account_ids or [])]
    if not ids:
        return {}
    counts: dict[int, dict] = {}
    try:
        rows = await pool.fetch(
            """SELECT account_id,
                      COUNT(*) FILTER (WHERE result='sent')       AS sent,
                      COUNT(*) FILTER (WHERE result='blocked')    AS blocked,
                      COUNT(*) FILTER (WHERE result='peer_flood') AS peer_flood,
                      COUNT(*) FILTER (WHERE result='flood')      AS flood
                 FROM operation_audit
                WHERE owner_id=$1 AND action='dm'
                  AND account_id = ANY($2::bigint[])
                  AND occurred_at >= now() - make_interval(hours => $3)
                GROUP BY account_id""",
            int(owner_id), ids, int(window_hours))
    except Exception:
        log.warning("complaint_radar: журнал отправок не прочитался owner=%s", owner_id,
                    exc_info=True)
        return {}
    for r in rows:
        aid = int(r["account_id"])
        counts[aid] = classify(r["sent"] or 0, r["blocked"] or 0,
                               r["peer_flood"] or 0, r["flood"] or 0)
    # Аккаунты без строк в журнале — новые для радара (ни одной отправки в окне).
    for aid in ids:
        counts.setdefault(aid, classify(0, 0, 0, 0))
    return counts


async def accounts_to_rest(pool, owner_id: int, account_ids,
                           window_hours: int = WINDOW_HOURS) -> set[int]:
    """Какие аккаунты радар отводит из ротации прямо сейчас (verdict='rest')."""
    sig = await account_signals(pool, owner_id, account_ids, window_hours)
    return {aid for aid, info in sig.items() if info.get("verdict") == "rest"}

"""Поведенческая маскировка: рассылка — малая доля реалистичной активности.

Почему это другой подход. Telegram банит по поведенческому следу: аккаунт,
который ТОЛЬКО рассылает и больше ничего не делает, вычисляется как спам-бот
мгновенно — живой человек читает, реагирует, сидит в чатах, а рассылка у него
малая часть дня. Паузы и лимиты этого не меняют: замедленная чистая рассылка —
всё равно чистая рассылка.

Маскировка смотрит на след аккаунта в журнале операций: есть ли у него органика
(прогрев — чтение, реакции, присутствие; action='warmup') рядом с рассылкой
(action in dm/join/pub). Аккаунт, у которого за неделю есть рассылка и НОЛЬ
органики, «засвечен» — это чистый спам-профиль. Движок двигает такие аккаунты в
конец ротации, чтобы рассылка шла прежде всего с тех, у кого есть прикрытие, а
засвеченные успевали набрать органику (их догревает штатный прогрев).

Меряем по ДНЯМ, а не по строкам: прогрев пишет один итог за день, а рассылка —
строку на сообщение; сравнивать их числом строк нечестно. Считаем, в скольких
днях у аккаунта была органика и в скольких — рассылка.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

WINDOW_DAYS = 7
# Ниже этого числа дней рассылки судить рано: один-два дня — не профиль.
MIN_OUTREACH_DAYS = 3
# Доля дней с органикой к дням рассылки, ниже которой прикрытие «тонкое».
THIN_COVER = 0.34

_OUTREACH = ("dm", "join", "pub")
_ORGANIC = ("warmup",)


def classify(organic_days: int, outreach_days: int) -> dict:
    """Чистая логика вердикта по числу дней — тестируется без базы."""
    organic_days = int(organic_days)
    outreach_days = int(outreach_days)
    cover = (organic_days / outreach_days) if outreach_days else 1.0
    if outreach_days < MIN_OUTREACH_DAYS:
        verdict = "thin_data"
    elif organic_days == 0:
        verdict = "exposed"
    elif cover < THIN_COVER:
        verdict = "low_cover"
    else:
        verdict = "ok"
    return {
        "organic_days": organic_days,
        "outreach_days": outreach_days,
        "cover": round(cover, 2),
        "verdict": verdict,
    }


def reason_ru(info: dict) -> str:
    v = info.get("verdict")
    if v == "exposed":
        return ("за неделю только рассылка и ноль органики — чистый спам-профиль, "
                "двинут в конец очереди; дайте ему прогрев")
    if v == "low_cover":
        return (f"органики мало ({info['organic_days']} дн. против "
                f"{info['outreach_days']} дн. рассылки) — прикрытие тонкое")
    return ""


async def account_exposure(pool, owner_id: int, account_ids,
                           window_days: int = WINDOW_DAYS) -> dict[int, dict]:
    """Вердикт маскировки по каждому аккаунту из журнала операций.

    Сбой чтения — пустой словарь (аккаунты «неизвестны», маскировка их не
    трогает): защита не должна сама стать причиной простоя.
    """
    ids = [int(a) for a in (account_ids or [])]
    if not ids:
        return {}
    out: dict[int, dict] = {}
    try:
        rows = await pool.fetch(
            """SELECT account_id,
                      COUNT(DISTINCT date_trunc('day', occurred_at))
                          FILTER (WHERE action = ANY($4::text[])) AS organic_days,
                      COUNT(DISTINCT date_trunc('day', occurred_at))
                          FILTER (WHERE action = ANY($5::text[])) AS outreach_days
                 FROM operation_audit
                WHERE owner_id=$1 AND account_id = ANY($2::bigint[])
                  AND occurred_at >= now() - make_interval(days => $3)
                GROUP BY account_id""",
            int(owner_id), ids, int(window_days), list(_ORGANIC), list(_OUTREACH))
    except Exception:
        log.warning("behavioral_camouflage: журнал не прочитался owner=%s", owner_id,
                    exc_info=True)
        return {}
    for r in rows:
        out[int(r["account_id"])] = classify(r["organic_days"] or 0,
                                             r["outreach_days"] or 0)
    for aid in ids:
        out.setdefault(aid, classify(0, 0))
    return out


async def exposed_accounts(pool, owner_id: int, account_ids,
                           window_days: int = WINDOW_DAYS) -> set[int]:
    """Аккаунты с чистым спам-профилем (verdict='exposed') — их двигаем в конец."""
    exp = await account_exposure(pool, owner_id, account_ids, window_days)
    return {aid for aid, info in exp.items() if info.get("verdict") == "exposed"}


def order_covered_first(acc_cycle: list, exposed: set[int]) -> list:
    """Двинуть засвеченные аккаунты в конец ротации, порядок внутри сохранив.

    Устойчиво: прикрытые остаются как были (их очередь уже выставлена выше —
    тёплые, возраст, история), засвеченные уходят в хвост единым блоком.
    """
    if not exposed:
        return acc_cycle
    covered = [a for a in acc_cycle if int(a["id"]) not in exposed]
    exp = [a for a in acc_cycle if int(a["id"]) in exposed]
    return covered + exp

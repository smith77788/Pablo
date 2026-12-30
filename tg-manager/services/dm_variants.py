"""A/B-варианты текста рассылки: два-три текста вместо одного.

ЧТО БЫЛО. Текст кампании был один, и узнать, что сработало бы лучше, было
нечем. BACKLOG (пункт 3) держал варианты отложенными из-за отсутствия метрики
исхода: выбирать победителя не по чему. Метрика появилась
(``services/campaign_replies.py`` — честный процент ответов), и варианты стали
осмысленными.

КАК УСТРОЕНО.
* Варианты лежат в ``dm_campaigns.params["variants"]`` как ДОПОЛНИТЕЛЬНЫЕ
  тексты: первый вариант — это сам ``text_template``, чтобы кампания с одним
  текстом осталась ровно такой, как была.
* Кому какой вариант — решает остаток от id получателя, а не случай. Один и
  тот же человек при перезапуске кампании получит тот же вариант: иначе он
  увидел бы два разных письма от нас, а сравнение смешало бы варианты.
* Победитель объявляется только тогда, когда он есть: оба варианта измерены не
  меньше чем MIN_EACH раз и расходятся не меньше чем на MIN_GAP процентных
  пунктов. Иначе — «разницы пока не видно», а не «победил A».
"""
from __future__ import annotations

MAX_VARIANTS = 3          # сам текст + два варианта
MIN_EACH = 20             # измеримых отправок на вариант
MIN_GAP = 5.0             # процентных пунктов между лучшим и вторым

LETTERS = ("A", "B", "C")


def clean(raw, *, max_len: int = 4096) -> list[str]:
    """Чужой список приводим к делу: строки, без пустых, не длиннее текста."""
    out: list[str] = []
    for item in (raw if isinstance(raw, (list, tuple)) else []):
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text and text not in out:
            out.append(text[:max_len])
        if len(out) >= MAX_VARIANTS - 1:
            break
    return out


def texts(template: str, params) -> list[str]:
    """Все тексты кампании: сам шаблон и варианты из params."""
    base = [template] if isinstance(template, str) and template.strip() else []
    extra = clean((params or {}).get("variants") if isinstance(params, dict) else None)
    return base + [t for t in extra if t != template]


def pick(user_id, count: int) -> int:
    """Номер варианта для этого человека: по остатку, а не случайно."""
    if count <= 1:
        return 0
    try:
        return abs(int(user_id)) % int(count)
    except (TypeError, ValueError):
        return 0


def forced(params, count: int) -> int | None:
    """Номер варианта, на который кампанию перевели вручную. None — нет.

    Победителя A/B нельзя «оставить», переписав сам текст кампании: номера
    вариантов в журнале отправок тогда поменяли бы смысл, и отчёт смешал бы
    старый B с новым A. Поэтому тексты остаются на месте, а в params живёт
    номер того, которым теперь пишут всем: журнал читается как раньше.
    """
    if not isinstance(params, dict):
        return None
    raw = params.get("force_variant")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        i = int(raw)
    except (TypeError, ValueError):
        return None
    return i if 0 <= i < int(count or 0) else None


def label(i: int) -> str:
    return LETTERS[i] if 0 <= i < len(LETTERS) else str(int(i) + 1)


def compare(rows) -> list[dict]:
    """Строки вида {variant, measured, replied} → сравнение с долями.

    Отправки без номера варианта (до появления A/B) считаются вариантом A:
    они и были единственным текстом.
    """
    from services.campaign_replies import share

    acc: dict[int, dict] = {}
    for r in rows or []:
        i = int(r.get("variant") or 0)
        cur = acc.setdefault(i, {"variant": i, "label": label(i),
                                 "measured": 0, "replied": 0, "sent": 0})
        cur["measured"] += int(r.get("measured") or 0)
        cur["replied"] += int(r.get("replied") or 0)
        cur["sent"] += int(r.get("sent") or 0)
    out = sorted(acc.values(), key=lambda x: x["variant"])
    for cur in out:
        cur["share"] = share(cur["replied"], cur["measured"])
    return out


def winner(items) -> int | None:
    """Номер победителя или None, когда победителя ещё нет.

    None — это ответ, а не отсутствие ответа: объявить победу по трём ответам
    значит выбрать шум.
    """
    ranked = [x for x in (items or [])
              if x.get("share") is not None and int(x.get("measured") or 0) >= MIN_EACH]
    if len(ranked) < 2:
        return None
    ranked.sort(key=lambda x: (-float(x["share"]), x["variant"]))
    if float(ranked[0]["share"]) - float(ranked[1]["share"]) < MIN_GAP:
        return None
    return int(ranked[0]["variant"])


def verdict(items) -> str:
    """Словами: кто победил или почему сказать пока нечего."""
    if not items or len(items) < 2:
        return ""
    win = winner(items)
    if win is None:
        thin = [x for x in items if int(x.get("measured") or 0) < MIN_EACH]
        if thin:
            return (f"Разницы пока не видно: нужно хотя бы по {MIN_EACH} измеримых "
                    "отправок на вариант.")
        return (f"Разницы пока не видно: варианты расходятся меньше чем на "
                f"{MIN_GAP:g} процентных пункта.")
    best = next(x for x in items if int(x["variant"]) == win)
    return (f"Лучше отвечают на вариант {best['label']}: {best['share']}% "
            f"против остальных.")

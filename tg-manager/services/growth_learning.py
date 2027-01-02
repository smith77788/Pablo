"""Агент роста учится на исходах своих публикаций.

Раньше каждый запуск начинал с нуля: запросы, которые ни разу не привели ни к
одной публикации (Telegram находит по ним закрытые или чужие по теме группы),
пробовались снова, а о судьбе поста — живёт ли он или его удалили админы через
час — система не узнавала никогда. Здесь — чистая часть обучения:

* `keyword_stats` — по журналу `niche_growth_targets`: сколько раз группа по
  этому запросу была взята в работу, сколько дало живую публикацию, сколько
  постов удалили;
* `order_keywords` — запросы с доказанно нулевой отдачей отсеиваются,
  остальные идут по убыванию отдачи; новые (без истории) — посередине.

Проверка судьбы поста (жив ли, просмотры) — `check_posts_due` в op_worker,
через аккаунт, который публиковал.
"""
from __future__ import annotations

from typing import Iterable

# Сколько попыток по запросу без единой живой публикации достаточно, чтобы
# перестать его пробовать. Меньше — шум одной неудачи, больше — повторы впустую.
DEAD_KEYWORD_TRIES = 3
# Меньше этого запросы не режутся: без запросов поиск не найдёт ничего.
MIN_KEYWORDS = 3
# Через сколько часов после публикации смотреть, жив ли пост.
CHECK_AFTER_HOURS = 6
CHECK_BATCH = 10


def _kw(k) -> str:
    return " ".join(str(k or "").lower().split())


def keyword_stats(rows: Iterable[dict]) -> dict[str, dict]:
    """{запрос: {tries, good, deleted}} из строк журнала.

    good — публикация прошла и пост не удалён (или ещё не проверялся);
    deleted — публикация прошла, но пост потом исчез (удалили админы — сигнал
    спама в этой нише по этому запросу)."""
    out: dict[str, dict] = {}
    for r in rows:
        k = _kw(r.get("keyword"))
        if not k:
            continue
        st = out.setdefault(k, {"tries": 0, "good": 0, "deleted": 0})
        st["tries"] += 1
        if r.get("outcome") == "posted":
            if r.get("alive") is False:
                st["deleted"] += 1
            else:
                st["good"] += 1
    return out


def yield_summary(stats: dict[str, dict]) -> dict:
    """Общий итог обучения роста — вход для ОРГАНИЗМА.

    order_keywords переупорядочивает запросы локально; здесь — сводка по всем:
    сколько запросов выдохлись (≥DEAD_KEYWORD_TRIES попыток без живой
    публикации), общая доля живых публикаций и сколько постов удалили (сигнал
    спама в нише). По ней организм видит, ЖИВ ли рост в целом, а не только
    тасует запросы. Чистая функция — тестируется без БД."""
    total = len(stats)
    tries = sum(int(s.get("tries", 0) or 0) for s in stats.values())
    good = sum(int(s.get("good", 0) or 0) for s in stats.values())
    deleted = sum(int(s.get("deleted", 0) or 0) for s in stats.values())
    dead = sum(1 for s in stats.values()
               if int(s.get("tries", 0) or 0) >= DEAD_KEYWORD_TRIES and not s.get("good"))
    rate = round(good / tries, 3) if tries else None
    return {"keywords": total, "dead_keywords": dead, "tries": tries,
            "good": good, "deleted": deleted, "yield_rate": rate}


def yield_is_low(summary: dict) -> bool:
    """Отдача роста обвалилась: есть достаточно попыток, но почти нет живых
    публикаций, ИЛИ почти все запросы выдохлись. Порог консервативный — это
    сигнал «ниша/запросы не работают», а не единичная неудача (её гасит
    апостериор keyword_score). Чистая функция."""
    tries = int(summary.get("tries") or 0)
    rate = summary.get("yield_rate")
    dead = int(summary.get("dead_keywords") or 0)
    kw = int(summary.get("keywords") or 0)
    # Достаточно попыток и живых публикаций почти нет.
    if tries >= 8 and rate is not None and rate < 0.1:
        return True
    # Запросов было чем работать, но выдохлись почти все (осталось < MIN_KEYWORDS),
    # и общая отдача низкая.
    if kw >= MIN_KEYWORDS and dead >= (kw - MIN_KEYWORDS + 1) and (rate or 0.0) < 0.15:
        return True
    return False


def keyword_score(st: dict | None) -> float:
    """Доля хороших исходов с априорной половиной (новый запрос = 0.5)."""
    if not st:
        return 0.5
    return (st["good"] + 0.5) / (st["tries"] + 1.0)


def order_keywords(keywords: list[str], stats: dict[str, dict]) -> tuple[list[str], list[str]]:
    """(порядок запросов, отсеянные). Отсеиваются запросы с ≥ DEAD_KEYWORD_TRIES
    попыток и ни одной живой публикации — но так, чтобы осталось не меньше
    MIN_KEYWORDS (лучшие из отсеянных возвращаются)."""
    kws = [k for k in keywords if _kw(k)]
    dead = [k for k in kws
            if (stats.get(_kw(k)) or {}).get("tries", 0) >= DEAD_KEYWORD_TRIES
            and not (stats.get(_kw(k)) or {}).get("good")]
    alive = [k for k in kws if k not in dead]
    if len(alive) < MIN_KEYWORDS:
        back = sorted(dead, key=lambda k: keyword_score(stats.get(_kw(k))), reverse=True)
        need = MIN_KEYWORDS - len(alive)
        alive += back[:need]
        dead = back[need:]
    alive.sort(key=lambda k: keyword_score(stats.get(_kw(k))), reverse=True)
    return alive, dead


# ── Повтор в доказанных группах ──────────────────────────────────────────────
#
# Раньше группа отрабатывалась один раз навсегда: даже там, где пост живёт
# неделями и набирает просмотры (админы не против, аудитория читает), второго
# поста не было никогда, и охват каждого запуска держался только на новых, то
# есть непроверенных группах. Доказанная группа — пост прошёл, проверка через
# CHECK_AFTER_HOURS нашла его живым и с просмотрами. Повтор — не раньше чем
# через REPOST_AFTER_DAYS и не больше REPOST_SHARE запуска, остальное — разведка.
REPOST_AFTER_DAYS = 14
REPOST_SHARE = 0.5


def repost_slots(max_groups: int) -> int:
    """Сколько мест запуска можно отдать повтору (остальное — новым группам)."""
    return max(0, int(int(max_groups or 0) * REPOST_SHARE))

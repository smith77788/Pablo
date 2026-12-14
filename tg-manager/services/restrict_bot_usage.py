"""Restrict Bot Usage (RBU) — заморозка неподтверждённых подписчиков при всплеске.

АТАКА. Ферма на голом MTProto (Telethon/Pyrogram/модифицированный TDLib) шлёт
одному боту пачку `/start` и уходит, не открывая Mini App, не рендеря UI и не
нажимая кнопок. Публичный бот по Bot API не может ни отказать в `/start`, ни
убрать кнопку «Запустить», ни отфильтровать новый user_id — проверено по
документации (core.telegram.org/bots/api). Значит бороться надо не за доставку
`/start`, а за ВЫГОДУ от него.

ИДЕЯ. Пока на бота идёт всплеск (детектор — `services/flood_guard`, то же
скользящее окно скорости), подписчик, ещё не доказанный как живой человек,
получает «заморозку»: бот ему не отвечает (включая реакцию на `/start`) и не
отдаёт ни одной ссылки. Как только человек подтверждён — заморозка снимается
навсегда; как только всплеск кончился — RBU снова никого не трогает.

ДОКАЗАТЕЛЬСТВО ЧЕЛОВЕКА. Осмысленное действие, которого голый MTProto-клиент не
делает: обычное сообщение (не `/start`). Открытие Mini App с подписанным
`initData` — ещё более сильный сигнал, его метит вызывающий слой через
`mark_proven`. Один раз доказанный — `proven_human=TRUE` в `bot_users`, и RBU
его больше не касается ни в этот всплеск, ни в следующий.

ГРАНИЦА. Это ЧИСТО защитная мера: бот отказывает в обслуживании подозрительному
И НИЧЕГО не делает с чужой инфраструктурой. Никаких ответных атак, бомб,
деанонимизации или рассылки жалоб — только отказ обслуживать на своей стороне.
Молчание (а не тяжёлый ответ) заодно не ловит `429 FloodWait` от Telegram.

Чистые функции (`decide`, `strip_links`) тестируются напрямую; путь с БД
(`mark_proven`, `is_proven`, `gate`) — на живом Postgres, как у flood_guard.
"""
from __future__ import annotations

import logging
import re

from services import metrics

log = logging.getLogger(__name__)

# Процесс-локальный кэш доказанных людей: раз человек подтверждён, не ходим в
# базу на каждое его сообщение. Потеря при рестарте безвредна — истина в
# bot_users.proven_human, кэш лишь экономит чтения в горячем окне всплеска.
_proven_cache: set[tuple[int, int]] = set()
_PROVEN_CACHE_MAX = 200_000


# ── Чистое решение ────────────────────────────────────────────────────────────
def decide(*, enabled: bool, attack: bool, proven: bool,
           blank_description: bool = False) -> dict:
    """Что бот может делать для этого подписчика прямо сейчас. ЧИСТАЯ.

    Возвращает:
      frozen            — подписчик заморожен (бот не реагирует ни на что);
      answer_start      — можно ли отвечать на /start;
      send_links        — можно ли отдавать ссылки (диплинки/промо/воронки);
      blank_description — надо ли держать описание бота пустым (глобальный флаг,
                          имеет смысл только пока идёт всплеск).

    Заморозка наступает ТОЛЬКО когда RBU включён, идёт всплеск и человек ещё не
    доказан. Доказанный человек не трогается никогда; вне всплеска — тоже.
    """
    frozen = bool(enabled) and bool(attack) and not bool(proven)
    return {
        "frozen": frozen,
        "answer_start": not frozen,
        "send_links": not frozen,
        "blank_description": bool(enabled) and bool(attack) and bool(blank_description),
    }


# ── Вырезание ссылок из исходящего текста ─────────────────────────────────────
# Для «мягкого» режима, когда боту всё же разрешено ответить неподтверждённому,
# но отдавать ссылки ему нельзя. Покрывает http(s)-ссылки, t.me/@username и
# markdown/HTML-ссылки — оставляя видимый текст ссылки, а не URL.
_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")
_HTML_A = re.compile(r"<a\b[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_URL = re.compile(r"(?:https?://|tg://|www\.|t\.me/|telegram\.me/)\S+", re.IGNORECASE)
_BARE_USERNAME = re.compile(r"(?<![\w@/])@[A-Za-z]\w{3,}")


def strip_links(text: str | None) -> str:
    """Убрать из текста все ссылки, оставив читаемую подпись. ЧИСТАЯ.

    `[Канал](https://t.me/x)` → `Канал`; `<a href=…>Тут</a>` → `Тут`;
    голый `https://…`, `t.me/…`, `@username` → вырезаются. Пустой ввод → ''.
    """
    if not text:
        return ""
    s = _MD_LINK.sub(r"\1", text)
    s = _HTML_A.sub(r"\1", s)
    s = _URL.sub("", s)
    s = _BARE_USERNAME.sub("", s)
    # схлопнуть дыры, оставшиеся от вырезанных ссылок
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r" *\n", "\n", s)
    return s.strip()


# ── Отметка «доказанный человек» (БД + кэш) ───────────────────────────────────
async def is_proven(pool, bot_id: int, user_id: int) -> bool:
    """Подтверждён ли подписчик как живой человек. Fail-open при сбое БД: не
    знаем — считаем доказанным (отказать живому хуже, чем пропустить фейк)."""
    key = (int(bot_id), int(user_id))
    if key in _proven_cache:
        return True
    if pool is None:
        return True
    try:
        val = await pool.fetchval(
            "SELECT COALESCE(proven_human, FALSE) FROM bot_users "
            "WHERE bot_id=$1 AND user_id=$2", bot_id, user_id) is True
    except Exception:
        log.debug("rbu.is_proven: read failed bot=%s user=%s", bot_id, user_id)
        return True
    if val:
        _remember_proven(key)
    return val


async def mark_proven(pool, bot_id: int, user_id: int) -> None:
    """Отметить подписчика доказанным человеком (идемпотентно). Кэш — сразу,
    чтобы повторные сообщения не ходили в базу. Сбой записи не ломает обработку
    апдейта — метка best-effort, её поставит следующее человеческое действие."""
    key = (int(bot_id), int(user_id))
    if key in _proven_cache:
        return
    _remember_proven(key)
    if pool is None:
        return
    try:
        await pool.execute(
            "UPDATE bot_users SET proven_human=TRUE, proven_at=now() "
            "WHERE bot_id=$1 AND user_id=$2 AND proven_human=FALSE",
            bot_id, user_id)
    except Exception:
        log.debug("rbu.mark_proven: write failed bot=%s user=%s", bot_id, user_id)


def _remember_proven(key: tuple[int, int]) -> None:
    if len(_proven_cache) >= _PROVEN_CACHE_MAX:
        _proven_cache.clear()
    _proven_cache.add(key)


def forget_proven(bot_id: int | None = None, user_id: int | None = None) -> None:
    """Сбросить кэш доказанных (для тестов/после ручного снятия отметки)."""
    if bot_id is None:
        _proven_cache.clear()
    else:
        _proven_cache.discard((int(bot_id), int(user_id or 0)))


# ── Высокоуровневый вход: заморозить ли этот апдейт ───────────────────────────
async def gate(pool, bot_id: int, user_id: int, *, is_human_action: bool) -> dict:
    """Решение по входящему апдейту от подписчика. Возвращает решение `decide`.

    `is_human_action` — апдейт сам по себе доказывает человека (обычное
    сообщение, не /start): тогда сначала метим подписчика доказанным, и он
    проходит. RBU читает свой конфиг и признак всплеска из flood_guard; если
    RBU выключен или всплеска нет — мгновенно нейтральное решение без лишних
    чтений. Fail-open: любой сбой → не заморожен (поллер не роняем, живого не
    режем)."""
    neutral = {"frozen": False, "answer_start": True, "send_links": True,
               "blank_description": False}
    try:
        from services import flood_guard as fg
        cfg = await fg.get_config(pool, bot_id)
        if not cfg.get("rbu_enabled"):
            return neutral
        attack = fg.surge_active(bot_id, cfg.get("threshold_per_min") or 0)
        if not attack:
            return neutral
        if is_human_action:
            await mark_proven(pool, bot_id, user_id)
            proven = True
        else:
            proven = await is_proven(pool, bot_id, user_id)
        d = decide(enabled=True, attack=True, proven=proven,
                   blank_description=bool(cfg.get("rbu_blank_description")))
        if d["frozen"]:
            metrics.inc("infragram_rbu_frozen_total")
        return d
    except Exception:
        log.warning("rbu.gate failed bot=%s user=%s", bot_id, user_id, exc_info=False)
        return neutral

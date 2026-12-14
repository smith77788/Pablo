"""Блокировка НАШИХ каналов и ботов самим Telegram: признаки, статус, волна.

Разрыв, который это закрывает. Telegram время от времени блокирует ресурсы
пачками: канал у подписчиков показывается как «Этот канал недоступен, так как
нарушал правила Telegram». Система этого не видела. Сверка каналов
(`drift_detector`) считала канал живым, если GetFullChannel ответил, — а
заблокированный канал отвечает: Telegram отдаёт его карточку, только с флагом
`restricted` и причиной `restriction_reason` (platform="all", reason="terms").
Флаг никто не читал, и забаненный канал оставался «в работе»: в него шли
автопосты и рассылки, а владелец узнавал о бане от подписчиков.

Здесь только решения — без сети и без базы, чтобы их можно было проверить
тестами целиком:

  • `block_verdict` — заблокирован ли ресурс Telegram по снятым признакам;
    отличает полную блокировку от ограничения на отдельной платформе
    (ios/android — канал жив для остальных) и не путает её ни с паузой
    владельца, ни с временной сетевой ошибкой (их сюда не передают вовсе:
    вердикт выносится только по ответу Telegram о самом ресурсе);
  • `decide_wave` — когда много ресурсов упало за короткое окно, это не
    единичная поломка, а волна банов или сбой Telegram: одно сводное
    уведомление вместо десятков одиночных;
  • тексты для владельца и подписи для интерфейса.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

# ── Волна ────────────────────────────────────────────────────────────────────
# Окно, в котором падения считаются «разом». Сверка каналов идёт кругами по
# 200 строк раз в несколько часов, и волна банов попадает в один круг; час —
# с запасом на то, что круг растянется по нескольким аккаунтам.
WAVE_WINDOW_MINUTES = 60
# Сколько упавших ресурсов в окне — уже волна. Один-два — обычная поломка, о
# ней скажет одиночное уведомление; от трёх — закономерность.
WAVE_MIN_RESOURCES = 3
# После сводного уведомления следующее — только если волна заметно выросла
# (ещё на WAVE_MIN_RESOURCES), иначе длинная волна превратится в поток.
WAVE_REPEAT_HOURS = 6

# Платформы, на которых блокировка значит «ресурса нет ни для кого».
_ALL_PLATFORMS = ("all", "")

_REASON_RU = {
    "terms": "нарушение правил Telegram",
    "porn": "порнографический контент",
    "copyright": "нарушение авторских прав",
    "spam": "спам",
    "child_abuse": "жестокое обращение с детьми",
    "violence": "насилие",
    "illegal_drugs": "запрещённые вещества",
    "personal_details": "раскрытие личных данных",
    "fake": "мошенничество",
    "scam": "мошенничество",
}

_PLATFORM_RU = {
    "ios": "iOS",
    "android": "Android",
    "wp": "Windows Phone",
    "web": "веб-версия",
}


def _norm_reasons(reasons: Any) -> list[dict]:
    """Причины в виде [{platform, reason, text}] из словарей или объектов Telethon."""
    out: list[dict] = []
    for item in reasons or []:
        if item is None:
            continue
        if isinstance(item, dict):
            get = item.get
        else:
            def get(key, default="", _i=item):
                return getattr(_i, key, default)
        out.append({
            "platform": str(get("platform", "") or "").strip().lower(),
            "reason": str(get("reason", "") or "").strip().lower(),
            "text": str(get("text", "") or "").strip(),
        })
    return out


def reason_ru(reasons: Any) -> str:
    """Причина блокировки по-русски, одной строкой.

    Код причины переводим сами: текст Telegram приходит на английском
    («This channel can't be displayed because it violated Telegram's Terms of
    Service»), а владелец английского не читает.
    """
    parts: list[str] = []
    for r in _norm_reasons(reasons):
        label = _REASON_RU.get(r["reason"])
        if not label:
            label = (f"ограничение Telegram ({r['reason']})" if r["reason"]
                     else "ограничение Telegram")
        if r["platform"] not in _ALL_PLATFORMS:
            label += f" — только {_PLATFORM_RU.get(r['platform'], r['platform'])}"
        parts.append(label)
    return "; ".join(dict.fromkeys(parts)) or "ограничение Telegram"


def block_verdict(restricted: Any, reasons: Any) -> dict:
    """Заблокирован ли ресурс Telegram. Чистая функция.

    Возвращает {blocked: bool, partial: bool, reason: str}.

    blocked — ресурс закрыт для всех: флаг restricted и хотя бы одна причина
    на всех платформах (или причин нет вовсе — Telegram закрыл молча).
    partial — ограничение только на отдельных платформах (например, канал
    скрыт в iOS): для остальных он работает, из работы его не убираем.
    """
    if not restricted:
        return {"blocked": False, "partial": False, "reason": ""}
    rs = _norm_reasons(reasons)
    full = (not rs) or any(r["platform"] in _ALL_PLATFORMS for r in rs)
    return {"blocked": bool(full), "partial": not full, "reason": reason_ru(rs)}


def decide_wave(total: int, *, last_total: int | None = None,
                last_age_hours: float | None = None) -> bool:
    """Пора ли сказать владельцу «упало N ресурсов разом».

    total — сколько ресурсов стало недоступно за окно WAVE_WINDOW_MINUTES.
    last_total/last_age_hours — прошлое сводное уведомление (None — не было).
    """
    total = int(total or 0)
    if total < WAVE_MIN_RESOURCES:
        return False
    if last_total is None or last_age_hours is None:
        return True
    if last_age_hours >= WAVE_REPEAT_HOURS:
        return True
    # Та же волна ещё идёт: напоминаем, только если она заметно выросла.
    return total - int(last_total or 0) >= WAVE_MIN_RESOURCES


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _esc(text: Any) -> str:
    return (str(text or "").replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def build_wave_alert(*, blocked_channels: int, lost_channels: int,
                     dead_bots: int, names: Iterable[str] = ()) -> str:
    """Сводное уведомление о волне. HTML (как остальные уведомления бота)."""
    total = int(blocked_channels) + int(lost_channels) + int(dead_bots)
    lines = []
    if blocked_channels:
        lines.append(f"⛔️ {blocked_channels} "
                     f"{_plural(blocked_channels, 'канал заблокирован', 'канала заблокированы', 'каналов заблокированы')}"
                     " Telegram")
    if lost_channels:
        lines.append(f"🚪 {lost_channels} "
                     f"{_plural(lost_channels, 'канал стал недоступен', 'канала стали недоступны', 'каналов стали недоступны')}"
                     " (удалён или потерян доступ)")
    if dead_bots:
        lines.append(f"🤖 {dead_bots} "
                     f"{_plural(dead_bots, 'бот перестал', 'бота перестали', 'ботов перестали')}"
                     " отвечать: Telegram не принимает токен")
    sample = [n for n in names if n][:8]
    tail = ""
    if sample:
        tail = "\n\nСреди них: " + ", ".join(_esc(n) for n in sample)
        if total > len(sample):
            tail += f" и ещё {total - len(sample)}"
    return (
        f"🚨 <b>Упало {total} "
        f"{_plural(total, 'ресурс', 'ресурса', 'ресурсов')} разом</b>\n\n"
        + "\n".join(lines)
        + tail
        + f"\n\nЗа последний час — это похоже на волну блокировок или сбой "
          f"Telegram, а не на поломку одного ресурса. Заблокированные ресурсы "
          f"выведены из автопостинга и рассылок, данные и подписчики сохранены. "
          f"Если это сбой Telegram, ресурсы вернутся в работу сами при "
          f"следующей проверке.\n\n"
          f"Список — в мини-аппе: «Каналы и боты». Заблокированный канал можно "
          f"заменить новым кнопкой «🔁 Заменить канал» в его карточке — "
          f"по одному и только по вашему нажатию."
    )


def build_channel_alert(name: str, reason: str) -> str:
    """Одиночное уведомление о заблокированном канале."""
    return (
        f"⛔️ <b>Канал заблокирован Telegram</b>\n\n"
        f"<b>{_esc(name)}</b> — Telegram закрыл его для подписчиков.\n"
        f"Причина: {_esc(reason or 'ограничение Telegram')}.\n\n"
        f"Канал выведен из автопостинга и рассылок, данные сохранены. "
        f"Если Telegram снимет блокировку, канал вернётся в работу сам при "
        f"следующей проверке.\n\n"
        f"Нужна замена — в мини-аппе откройте канал и нажмите «🔁 Заменить канал»: "
        f"создастся новый с тем же названием и описанием, ведение перейдёт к нему. "
        f"Без вашего нажатия ничего не создаётся."
    )


def build_unblock_alert(name: str) -> str:
    return (
        f"✅ <b>Канал снова доступен</b>\n\n"
        f"<b>{_esc(name)}</b> — Telegram больше не закрывает его. Канал "
        f"возвращён в работу."
    )


def describe_block(row: dict, now: datetime | None = None) -> dict | None:
    """Метка «заблокирован Telegram» для интерфейса. None — ресурс не заблокирован."""
    at = row.get("tg_blocked_at")
    if not at:
        return None
    now = now or datetime.now(timezone.utc)
    if isinstance(at, datetime):
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        when = at.isoformat()
        mins = max(0, int((now - at).total_seconds() // 60))
    else:
        when, mins = str(at), None
    return {
        "label": "⛔️ Заблокирован Telegram",
        "reason": row.get("tg_block_reason") or "ограничение Telegram",
        "since": when,
        "minutes": mins,
        # channel_id канала-замены (кнопка «Заменить канал»), None — не заменён.
        "replaced_by": (str(row["tg_replaced_by"]) if row.get("tg_replaced_by")
                        else None),
    }


def describe_limits(row: dict) -> list[dict]:
    """Ограничения слабее полной блокировки — для метки в интерфейсе.

    Ресурс с ними работает и из работы не выводится, но владелец должен знать:
    часть аудитории канала не видит (платформа) или не находит в поиске.
    """
    out: list[dict] = []
    if row.get("tg_partial_reason"):
        out.append({"label": "⚠️ Ограничен на части устройств",
                    "reason": str(row["tg_partial_reason"])})
    at = row.get("tg_search_hidden_at")
    if at:
        out.append({"label": "🕶 Скрыт из поиска Telegram",
                    "reason": "по ссылке открывается, в глобальном поиске не находится",
                    "since": at.isoformat() if hasattr(at, "isoformat") else str(at)})
    return out

"""Объяснение итога по причинам, а не пересказ журнала.

Три вопроса владельца: почему такой итог, кто внёс ошибку, что делать. Ответ
на первый — «решающие записи»: событие решающее, если без него итог был бы
другим. Это считается пересчётом журнала без этого события, а не угадывается
по тексту ошибки.
"""
from __future__ import annotations

from services.direct_invite.belief import STATUSES, Belief, fold, next_question
from services.direct_invite.contract import DOOR_TEXT
from services.direct_invite.ledger import Event

# Код отказа → (кто внёс, что случилось, что может сделать владелец)
CODES: dict[str, tuple[str, str, str]] = {
    "privacy": ("person", "Настройки приватности человека не разрешают добавлять его в чаты",
                "Отправьте человеку ссылку-приглашение"),
    "premium": ("person", "Этого человека может добавить только аккаунт с Telegram Premium",
                "Отправьте человеку ссылку-приглашение"),
    "premium_pm": ("person", "Приватность человека закрывает и приглашения, и сообщения без Premium",
                   "Попросите человека вступить самому"),
    "not_mutual": ("person", "Человек не во взаимных контактах, Telegram не разрешает его вернуть",
                   "Отправьте человеку ссылку-приглашение"),
    "too_many_chats": ("person", "Человек состоит в предельном числе чатов",
                       "Попросите его выйти из лишнего чата"),
    "kicked": ("chat", "Человека раньше исключили из этого чата", "Снимите блокировку в настройках чата"),
    "blocked": ("person", "Человек заблокировал аккаунт", "Больше не приглашайте его"),
    "gone": ("person", "Такого аккаунта в Telegram больше нет", "Уточните у человека новый @username"),
    "bot": ("person", "Это бот: ботов добавляют только администраторами", "Назначьте его в настройках чата"),
    "chat_full": ("chat", "В чате предельное число участников", "Освободите место в чате"),
    "rejected": ("telegram", "Telegram отклонил приглашение без подробностей", "Проверьте позже"),
    "no_rights": ("account", "У аккаунта нет права добавлять участников",
                  "Дайте ему право «Добавление участников» и запустите снова"),
    "no_access": ("account", "Аккаунт не видит этот чат", "Добавьте аккаунт в чат администратором"),
    "peer_flood": ("account", "Telegram ограничил аккаунт за приглашения",
                   "Не приглашайте с него, пока ограничение не снимут"),
    "flood_wait": ("account", "Telegram попросил аккаунт подождать", "Запустите после паузы"),
    "rest": ("account", "Аккаунт под ограничением Telegram, работать им сейчас нельзя",
             "Дождитесь конца ограничения и повторите"),
    "session": ("account", "Аккаунт вышел из сессии", "Подключите аккаунт заново"),
    "pace": ("infragram", "Сработал ваш предохранитель темпа, запрос не отправлен", "Запустите после паузы"),
    "unresolved": ("person", "Не удалось найти человека по этому имени", "Проверьте @username"),
    "basic_chat": ("chat", "Это обычная группа, Telegram не показывает по ней участие и журнал",
                   "Превратите её в супергруппу в настройках Telegram"),
    "network": ("network", "Связь с Telegram оборвалась", "Нажмите «Проверить» через пару минут"),
    "busy": ("infragram", "Аккаунт занят другой операцией", "Запустите, когда она закончится"),
    "stopped": ("infragram", "Исполнение прервалось, ответ не дождались", "Нажмите «Проверить»"),
}
COMPONENTS = {"person": "Настройки человека", "chat": "Чат", "account": "Аккаунт", "telegram": "Telegram",
              "network": "Связь", "infragram": "Infragram", "owner": "Вы"}
QUESTIONS = {"probe": "Проверить, в чате ли человек", "log": "Прочитать журнал действий чата"}
_FATE = {"unapplied": "запрос не дошёл", "refused": "Telegram отказал",
         "added": "человек добавлен и вышел", "redundant": "человек уже был в чате"}


def pivots(events: list[Event]) -> list[int]:
    """Номера решающих записей: без любой из них итог был бы другим."""
    base = fold(events)
    out = []
    for i, e in enumerate(events):
        if e.kind in ("compiled", "queued"):
            continue
        other = fold(events[:i] + events[i + 1:])
        if (other.status, other.fates) != (base.status, base.fates):
            out.append(e.seq)
    return out


def conflict_core(events: list[Event]) -> list[int]:
    """Наименьший (по включению) набор записей, которые вместе исключают всё."""
    if fold(events).fates:
        return []
    core = list(events)
    for e in events:
        less = [x for x in core if x.seq != e.seq]
        if not fold(less).fates:
            core = less
    return [e.seq for e in core]


def _last(events: list[Event], *kinds: str) -> Event | None:
    return next((e for e in reversed(events) if e.kind in kinds), None)


def line(e: Event) -> str:
    """Одна запись журнала человеческими словами."""
    b = e.body
    code = CODES.get(b.get("code") or b.get("error") or "")
    if e.kind == "compiled":
        return "Приглашение собрано. Менять его нельзя, можно только отозвать"
    if e.kind == "queued":
        return "Поставлено на проверку" if b.get("mode") == "check" else "Поставлено в очередь на отправку"
    if e.kind == "guard":
        return "Не отправлено. " + "; ".join(DOOR_TEXT[c][0] for c in b["codes"])
    if e.kind == "probe":
        return "Telegram подтвердил: человек в чате" if b["member"] else "Telegram ответил: человека в чате нет"
    if e.kind == "dispatch":
        return "Начали отправку приглашения"
    if e.kind == "log":
        if b.get("invited_at") is not None:
            return "В журнале чата записано: человека добавил ваш аккаунт"
        if not b.get("calibrated"):
            return "В журнале чата нет ни одного приглашения. Это ничего не доказывает"
        return "В журнале чата есть другие приглашения, а этого нет"
    if e.kind == "answer":
        return {"accepted": "Telegram принял приглашение", "already": "Telegram ответил: человек уже в чате",
                "lost": "Ответ Telegram не получен"}.get(b["kind"], code[1] if code else "Telegram отказал")
    if e.kind == "fault":
        return (code[1] if code else "Сбой") + (". Приглашение не отправлялось"
                                                if b.get("during") in ("preprobe", "clock") else "")
    if e.kind == "withdraw":
        return "Вы отозвали приглашение"
    if e.kind == "owner_repeat":
        return "Вы разрешили отправить ещё раз: " + str(b.get("note") or "")
    return e.kind


def explain(events: list[Event], now: int) -> dict:
    """Итог для экрана: заголовок, причина, виновник, чего не хватает, что дальше."""
    b = fold(events)
    status, why, component, missing, step = b.status, "", "", "", ""
    answer, fault = _last(events, "answer"), _last(events, "fault")
    sent = _last(events, "dispatch")
    if sent and answer and answer.seq < sent.seq:
        answer = None
    if fault and any(e.seq > fault.seq and e.kind in ("probe", "answer", "log", "dispatch") for e in events):
        fault = None
    code = CODES.get(b.code)

    if status == "confirmed":
        why = "Вступил после вашего приглашения, до него в чате не был"
        if any(e.kind == "log" and e.body.get("invited_at") is not None for e in events):
            why = "Журнал чата подтверждает: человека добавил ваш аккаунт"
    elif status == "already":
        why = "Человек был в чате ещё до приглашения. Отправлять ничего не пришлось" if not b.sent \
            else "Дата вступления раньше приглашения"
    elif status == "present":
        if "added" in b.fates:
            why = "Человек в чате, но кто его добавил, не доказано"
            missing = "Записи о приглашении в журнале чата"
        else:
            why = "Человек в чате, но вступил не по этому приглашению"
    elif status == "left":
        why = "Приглашение сработало, но сейчас человека в чате нет"
        component = "person"
        step = "Снова приглашайте, только если он сам попросит"
    elif status == "conflict":
        component, why = "telegram", "Записи исключают друг друга"
        step = "Посмотрите отмеченные записи и проверьте человека в самом чате"
    elif status == "unknown":
        lost = answer is None or answer.body["kind"] == "lost"
        component = ("infragram" if answer is None else "network") if lost else "telegram"
        why = ("Приглашение отправлялось, но ответа нет" if lost
               else "Telegram принял приглашение, но участие ещё не проверено")
        if b.member is False:
            why += ". Сейчас человека в чате нет"
            missing = "Одно из двух: " + " или ".join(
                _FATE[f] for f in ("unapplied", "added", "refused", "redundant") if f in b.fates) \
                if len(b.fates) == 2 else "Возможно: " + ", ".join(
                _FATE[f] for f in ("unapplied", "added", "refused", "redundant") if f in b.fates)
        else:
            missing = "Проверка, в чате ли человек"
    elif status == "blocked":
        component = "infragram"
        why = "; ".join(DOOR_TEXT[c][0] for c in b.blocked)
        step = DOOR_TEXT[b.blocked[0]][1]
    elif status == "planned":
        why = "Ещё ничего не отправлялось"
    elif status == "withdrawn":
        component, why = "owner", "Вы отозвали приглашение до отправки"
    if code and status in ("refused", "not_applied"):
        component, why, step = code
    elif status == "not_applied":
        why = why or "Журнал чата показывает, что приглашение не сработало"
    if fault and status in ("planned", "not_applied", "unknown", "present"):
        hit = CODES.get(fault.body.get("error") or "")
        if hit and status == "planned":
            component, why, step = hit[0], hit[1] + ". Приглашение не отправлялось", hit[2]
        elif hit:
            missing = (missing + ". " if missing else "") + "Последняя проверка не удалась: " + hit[1].lower()
    question = next_question(b, now)
    if question and not step:
        step = QUESTIONS[question]
    return {
        "status": status, "label": STATUSES[status], "why": why,
        "component": component, "component_label": COMPONENTS.get(component, ""),
        "missing": missing, "step": step, "question": question,
        "as_of": b.member_at, "pivots": conflict_core(events) if status == "conflict" else pivots(events),
        "possible": sorted(b.fates), "actions": actions(b, question),
    }


def actions(b: Belief, question: str | None) -> list[str]:
    """Что владельцу действительно доступно. Экран других кнопок не рисует."""
    out = []
    if b.may_send:
        out.append("send")
    if question:
        out.append("check")
    if b.sent and not b.may_send and not b.member and not b.withdrawn:
        out.append("repeat")       # потребует слов владельца, почему это не навязчиво
    if not b.withdrawn and not b.settled:
        out.append("withdraw")
    return out

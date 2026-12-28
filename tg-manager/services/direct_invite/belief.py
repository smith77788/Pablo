"""Что мы знаем об итоге: множество ещё возможных миров вместо поля «статус».

Судьба запроса — одна из четырёх:

    unapplied  Telegram запрос не выполнил, человека он не коснулся
    refused    Telegram рассмотрел именно этого человека и не добавил
    added      человека добавил наш запрос
    redundant  запрос выполнен, но человек уже был в чате

До отправки возможна только unapplied. Запись «отправляю» делает возможными все
четыре. Дальше каждое наблюдение может лишь ВЫЧЕРКНУТЬ невозможное. Отсюда всё
остальное, без отдельных правил:

    неизвестно     осталось больше одной судьбы. Не ошибка и не успех
    противоречие   не осталось ни одной: источники исключают друг друга
    повтор         разрешён, только если во ВСЕХ оставшихся мирах человека
                   приглашение не коснулось (unapplied или refused)
    что проверить  наблюдение, которое сильнее всего сузит оставшееся

Молчание ничего не вычёркивает, если источник не доказал, что умеет говорить
(см. `_log`): отсутствие подтверждения — не доказанный отказ.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from services.direct_invite.ledger import Event

UNAPPLIED, REFUSED, ADDED, REDUNDANT = "unapplied", "refused", "added", "redundant"
ALL = frozenset({UNAPPLIED, REFUSED, ADDED, REDUNDANT})

# Миры, в которых человек ничего не заметил: повтор его не потревожит второй раз.
UNTOUCHED = frozenset({UNAPPLIED, REFUSED})

# Сколько ждать, прежде чем считать, что сервер уже не выполнит запоздавший запрос.
SETTLE_S = 120
# Журнал чата хранится ограниченно; старше — его молчание ничего не значит.
LOG_KEEPS_S = 47 * 3600
# Проверка «ещё не в чате» перед отправкой годится, пока она свежая.
PREPROBE_FRESH_S = 120
# Сколько секунд ответ «в чате / не в чате» избавляет от повторного вопроса.
MEMBER_FRESH_S = 60

# Ответ Telegram → какие судьбы он оставляет. lost ничего не вычёркивает.
ANSWER_KEEPS = {
    "accepted": frozenset({ADDED, REDUNDANT}),
    # «Уже участник» может вернуть и внутренний повтор клиента после НАШЕГО же добавления.
    "already": frozenset({ADDED, REDUNDANT}),
    "missing": frozenset({REFUSED}),
    "refused": frozenset({REFUSED}),
    "account": frozenset({UNAPPLIED}),
    "lost": ALL,
}

STATUSES = {
    "planned": "Готово к отправке", "blocked": "Остановлено проверкой", "withdrawn": "Отозвано",
    "confirmed": "В чате, добавили вы", "already": "Уже был в чате", "present": "В чате",
    "refused": "Telegram не добавил", "not_applied": "Не добавлен", "left": "Вышел из чата",
    "unknown": "Неизвестно", "conflict": "Данные расходятся",
}
# Общие с Гео-сетью имена состояний (services/geo_os/twin.py), чтобы сводки складывались.
SHARED_STATE = {
    "planned": "planned", "blocked": "planned", "withdrawn": "planned", "not_applied": "planned",
    "confirmed": "confirmed", "already": "confirmed", "present": "confirmed",
    "refused": "missing", "left": "missing", "unknown": "unknown", "conflict": "unknown",
}


@dataclass
class Belief:
    fates: frozenset = frozenset({UNAPPLIED})
    member: bool | None = None
    member_at: int | None = None
    sent: int = 0                    # сколько раз запрос мог уйти
    sent_at: int | None = None       # наши часы
    server_at: int | None = None     # часы Telegram в тот же момент
    pre_absent: bool = False         # прямо перед отправкой человека в чате не было
    answered: bool = False
    withdrawn: bool = False
    blocked: tuple = ()
    owner_repeat: bool = False
    code: str = ""                   # уточнение отказа
    trail: list = field(default_factory=list)   # (seq, вычеркнутые судьбы)

    @property
    def status(self) -> str:
        if not self.fates:
            return "conflict"
        if not self.sent:
            if self.member:
                return "already"
            return "withdrawn" if self.withdrawn else "blocked" if self.blocked else "planned"
        if self.member:
            if self.fates == {ADDED}:
                return "confirmed"
            return "already" if self.fates == {REDUNDANT} else "present"
        if self.fates == {REFUSED}:
            return "refused"
        if self.fates <= UNTOUCHED:
            return "withdrawn" if self.withdrawn else "blocked" if self.blocked else "not_applied"
        if self.member is False and self.fates <= {ADDED, REDUNDANT}:
            return "left"
        return "unknown"

    @property
    def settled(self) -> bool:
        """Дальше узнавать нечего. Отказ сам по себе не говорит, в чате ли человек:
        он мог вступить по ссылке, поэтому нужен ещё ответ об участии."""
        if self.status == "refused":
            return self.member is not None
        return self.status in ("confirmed", "already", "left", "withdrawn")

    @property
    def may_send(self) -> bool:
        if self.withdrawn or self.member or not self.fates:
            return False
        return (self.fates <= UNTOUCHED and UNAPPLIED in self.fates) or self.owner_repeat


def _keep(b: Belief, seq: int, keep: frozenset) -> None:
    gone = b.fates - keep
    if gone:
        b.trail.append((seq, tuple(sorted(gone))))
        b.fates = b.fates - gone


def _probe(b: Belief, e: Event) -> None:
    b.member, b.member_at = bool(e.body["member"]), e.at
    if not b.sent:
        b.pre_absent = not b.member
        return
    joined = e.body.get("joined_at")
    if not b.member or joined is None or b.server_at is None:
        return
    if joined < b.server_at:
        _keep(b, e.seq, ALL - {ADDED})        # вступил раньше нашего запроса
    elif b.pre_absent:
        _keep(b, e.seq, ALL - {REDUNDANT})    # до запроса не было, вступил после


def _log(b: Belief, e: Event) -> None:
    """Журнал чата — единственный источник, который называет, КТО добавил."""
    if not b.sent or b.server_at is None:
        return
    if e.body.get("invited_at") is not None:
        if e.body["invited_at"] >= b.server_at:
            _keep(b, e.seq, frozenset({ADDED}))
        return
    # Записи нет. Это довод, только если журнал: показал хоть одно приглашение
    # (значит, пишет их), достаёт до момента отправки и прочитан не слишком рано.
    if e.body.get("calibrated") and e.body.get("covers") and e.at - (b.sent_at or 0) >= SETTLE_S:
        # Человек вообще не упомянут — значит, и сам он между проверкой и запросом не вступал.
        own_way = b.pre_absent and not e.body.get("person_seen")
        _keep(b, e.seq, UNTOUCHED if own_way else ALL - {ADDED})


def fold(events: list[Event]) -> Belief:
    b = Belief()
    for e in events:
        if e.kind == "dispatch":
            fresh = b.pre_absent and b.member_at is not None and e.at - b.member_at <= PREPROBE_FRESH_S
            b.fates, b.sent, b.sent_at = ALL, b.sent + 1, e.at
            b.server_at, b.pre_absent = e.body.get("server_at"), fresh
            b.member = b.member_at = None
            b.answered = b.owner_repeat = False
            b.blocked, b.code, b.trail = (), "", []
        elif e.kind == "answer":
            b.answered, b.code = True, e.body.get("code") or ""
            _keep(b, e.seq, ANSWER_KEEPS[e.body["kind"]])
        elif e.kind == "probe":
            _probe(b, e)
        elif e.kind == "log":
            _log(b, e)
        elif e.kind == "guard":
            b.blocked = tuple(e.body["codes"])
        elif e.kind == "queued":
            b.blocked = ()
        elif e.kind == "withdraw":
            b.withdrawn = True
        elif e.kind == "owner_repeat":
            b.owner_repeat = True
        # compiled, fault: на знание об итоге не влияют
    return b


# ── что проверить дальше ────────────────────────────────────────────────────

def _worlds(b: Belief, now: int) -> list[tuple[str, bool]]:
    # Участие, в отличие от судьбы запроса, меняется: старый ответ его не решает.
    known = b.member is not None and now - (b.member_at or 0) <= MEMBER_FRESH_S
    members = (b.member,) if known else (True, False)
    return [(f, m) for f in sorted(b.fates) for m in members]


def _answer_of(question: str, world: tuple[str, bool], b: Belief) -> str:
    fate, member = world
    if question == "log":
        return "invited" if fate == ADDED else "silent"
    if not member:
        return "out"
    if b.server_at is None:
        return "in"
    return "in_before" if fate == REDUNDANT else "in_after"


def next_question(b: Belief, now: int) -> str | None:
    """probe | log | None. Выбирается вопрос с наименьшим ожидаемым остатком миров."""
    if not b.sent or b.settled or not b.fates:
        return None
    worlds = _worlds(b, now)
    best, best_left = None, float(len(worlds))
    for q in ("probe", "log"):       # при равной пользе — дешёвый первым
        if q == "log" and (b.server_at is None or now - (b.sent_at or 0) > LOG_KEEPS_S):
            continue
        cells: dict[str, int] = {}
        for w in worlds:
            a = _answer_of(q, w, b)
            cells[a] = cells.get(a, 0) + 1
        left = sum(n * n for n in cells.values()) / len(worlds)
        if left < best_left:
            best, best_left = q, left
    return best

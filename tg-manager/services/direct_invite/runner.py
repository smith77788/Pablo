"""Исполнение одного контракта. Порядок записи и сети — единственное, что здесь решается.

    условия → проверка «ещё не в чате» → запись «отправляю» → запрос → ответ → сверка

Право отправить — это выигранная запись «отправляю»: номер в журнале занимает
один исполнитель, второй получает LedgerRaced и уходит. Отдельной блокировки
нет, поэтому нечему протухнуть после падения. Запись не подтверждена — запроса
не будет. Ответ не записан — в журнале останется «отправляю» без ответа, и это
честное «неизвестно»: следующий запуск пойдёт сверять, а не отправлять.

`tg` — services.direct_invite.telegram.Port или twin.World: методы одни и те же.
"""
from __future__ import annotations

from typing import Awaitable, Callable, NamedTuple

from services.direct_invite.belief import Belief, fold, next_question


class Outcome(NamedTuple):
    belief: Belief
    halt: str = ""      # аккаунту дальше нельзя: остальные приглашения не трогаем


async def reconcile(ledger, tg, clock: Callable[[], int]) -> Belief:
    """Сузить неизвестность чтением. Ничего не отправляет ни при каких данных."""
    asked: set[str] = set()
    while True:
        b = fold(ledger.events)
        q = next_question(b, clock())
        if q in asked:            # тот же вопрос подряд нового не даст
            q = next((x for x in ("probe", "log") if x not in asked), None) if not b.settled else None
        if q is None or (q == "log" and b.server_at is None):
            return b
        asked.add(q)
        seen = await (tg.probe() if q == "probe" else tg.read_log(b.server_at))
        kind = "fault" if "error" in seen else q
        await ledger.append(kind, clock(), {**seen, "during": q} if kind == "fault" else seen)


async def run(ledger, tg, clock: Callable[[], int], *,
              door: Callable[[], Awaitable[list[str]]],
              cancelled: Callable[[], Awaitable[bool]]) -> Outcome:
    b = fold(ledger.events)
    if not b.may_send:
        return Outcome(await reconcile(ledger, tg, clock) if b.sent and not b.settled else b)
    if await cancelled():
        return Outcome(b)
    codes = await door()
    if codes:
        await ledger.append("guard", clock(), {"codes": list(codes)})
        return Outcome(fold(ledger.events))

    before = await tg.probe()
    if "error" in before:
        await ledger.append("fault", clock(), {**before, "during": "preprobe"})
        return Outcome(fold(ledger.events), before.get("halt", ""))
    await ledger.append("probe", clock(), before)
    if before["member"]:
        return Outcome(fold(ledger.events))
    server = await tg.server_time()
    if "error" in server:
        await ledger.append("fault", clock(), {**server, "during": "clock"})
        return Outcome(fold(ledger.events), server.get("halt", ""))
    # Пока шли проверки, владелец мог отозвать приглашение, а журнал — вырасти.
    if await cancelled() or not fold(ledger.events).may_send:
        return Outcome(fold(ledger.events))

    # Не подтвердилась запись — LedgerLost уходит наверх, запроса не было.
    await ledger.append("dispatch", clock(), {"server_at": server["server_at"]})
    answer = await tg.invite()
    await ledger.append("answer", clock(), answer)
    if answer["kind"] == "account":
        return Outcome(fold(ledger.events), answer.get("code") or "account")
    return Outcome(await reconcile(ledger, tg, clock))

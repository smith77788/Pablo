"""Компилятор намерения: черновик и факты → неизменяемый контракт или список причин.

Контракт отвечает на вопросы, на которые «набор параметров» не отвечал: кого,
куда, от чьего имени, почему этот человек ждёт приглашения и чем будет
подтверждён результат. Правка невозможна: другой текст — другой отпечаток.
Чистая функция: в базу и сеть не ходит, факты приносит store.
"""
from __future__ import annotations

from typing import NamedTuple

from services.contact_opt_out import normalize_target
from services.direct_invite.ledger import digest

VERSION = 1
MAX_PEOPLE = 20             # приглашения конкретным людям, а не рассылка
STALE_CONSENT_S = 180 * 86400
NOTE_MAX = 300


class Problem(NamedTuple):
    code: str
    level: str              # error — контракт не собран, warn — владелец должен знать
    text: str
    fix: str


# Условия, которые проверяются ещё раз прямо перед отправкой: между сборкой и
# запуском человек мог отказаться, а аккаунт — попасть под ограничение.
DOOR_TEXT = {
    "opted_out": ("Человек есть в списке «не приглашать»",
                  "Уберите его из списка, только если он сам об этом попросил"),
    "consent_gone": ("Согласия этого человека больше нет в базе согласий",
                     "Уточните у человека и соберите приглашение заново"),
    "account_off": ("Аккаунт выключен или вышел из сессии", "Подключите аккаунт заново"),
    "account_rest": ("Аккаунт под ограничением Telegram",
                     "Дождитесь конца ограничения. Другим аккаунтом приглашение само не уйдёт"),
    "channel_gone": ("Этого чата больше нет в вашем каталоге", "Обновите список каналов и чатов"),
}


def door_problems(facts: dict, *, consent_from_base: bool) -> list[Problem]:
    """Что мешает отправить приглашение прямо сейчас."""
    acc, channel, codes = facts.get("account"), facts.get("channel"), []
    if facts.get("opted_out"):
        codes.append("opted_out")
    if consent_from_base and not facts.get("consent"):
        codes.append("consent_gone")
    if not acc or not acc["active"]:
        codes.append("account_off")
    elif acc["resting"]:
        codes.append("account_rest")
    if not channel:
        codes.append("channel_gone")
    return [Problem(c, "error", *DOOR_TEXT[c]) for c in codes]


def compile_one(draft: dict, facts: dict, now: int) -> tuple[dict | None, list[Problem]]:
    """draft: person, consent_note, renewed. facts: owner_id, account, channel,
    opted_out, consent, prior (прошлое приглашение другой дверью), open (живой контракт)."""
    problems: list[Problem] = []
    person = normalize_target(str(draft.get("person") or ""))
    if person is None:
        return None, [Problem("person_unclear", "error", "Не понять, кого пригласить",
                              "Укажите @username, id или телефон с плюсом")]
    if person.startswith("+"):
        return None, [Problem("person_phone", "error", "По номеру телефона пригласить напрямую нельзя",
                              "Попросите у человека @username")]
    consent = facts.get("consent")
    note = str(draft.get("consent_note") or "").strip()[:NOTE_MAX]
    problems += door_problems(facts, consent_from_base=False)
    if consent:
        basis = {"from": "base", "source": consent["source"], "at": consent["at"], "note": note}
    elif note:
        basis = {"from": "owner", "source": "Слова владельца", "at": now, "note": note}
    else:
        basis = None
        problems.append(Problem("no_consent", "error", "Не указано, почему человек ждёт приглашения",
                                "Напишите, где и когда он согласился"))
    if basis and basis["at"] and now - basis["at"] > STALE_CONSENT_S:
        problems.append(Problem("consent_old", "warn", "Согласию больше полугода",
                                "Спросите человека ещё раз, прежде чем приглашать"))
    renewed = bool(draft.get("renewed"))
    if facts.get("prior") and not renewed:
        problems.append(Problem("prior_invite", "error", "Этого человека сюда уже приглашали",
                                "Отметьте «просит пригласить снова», если он сам попросил"))
    if facts.get("open"):
        problems.append(Problem("already_open", "error", "На этого человека уже есть приглашение в этот чат",
                                "Откройте его в списке: там видно, чем оно закончилось"))
    channel = facts.get("channel")
    if channel and channel.get("creator_only"):
        problems.append(Problem("weak_rights", "warn", "Аккаунт может не иметь права приглашать",
                                "Проверьте, что он администратор с правом «Добавление участников»"))
    if any(p.level == "error" for p in problems):
        return None, problems
    acc = facts["account"]
    return {
        "v": VERSION, "owner_id": int(facts["owner_id"]), "goal": "member", "person": person,
        "account": {"id": int(acc["id"]), "name": acc["name"]},
        "channel": {"id": int(channel["id"]), "title": channel["title"], "username": channel["username"]},
        "consent": basis, "renewed": renewed, "compiled_at": int(now),
        "witnesses": ["participant", "admin_log"],
    }, problems


def contract_digest(contract: dict) -> str:
    return digest(contract)


def intent_key(owner_id: int, channel_id: int, person: str) -> str:
    """Одно намерение: этот владелец, этот чат, этот человек."""
    return digest([int(owner_id), int(channel_id), person])
